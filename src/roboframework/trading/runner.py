"""하루 주문 한 회: 맞춰 보기 → 계좌 상태 → 자금 배분 → 위험 관리 → 주문 → 기록.

@doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
"""

import contextlib
import enum
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from roboframework.allocation import Allocation, CostModel, allocate
from roboframework.broker import (
    AccountMode,
    AccountSnapshot,
    BrokerClient,
    BrokerError,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, require_decimal
from roboframework.models import TargetWeights
from roboframework.risk import AccountState, RiskDecision, RiskGate
from roboframework.trading.adjust import AdjustedTrades, OrderAdjust, adjust_trades
from roboframework.trading.auto_switch import AutoSwitch
from roboframework.trading.cash_check import CashCheck, check_cash
from roboframework.trading.fills import unknown_day_orders
from roboframework.trading.journal import JournalError, JournalLockedError, JournalView, OrderJournal
from roboframework.trading.reconcile import IssueKind, ReconcileIssue, extra_positions, reconcile
from roboframework.trading.records import (
    encode_decision,
    encode_instrument,
    encode_order,
    encode_request,
    encode_snapshot,
    encode_state,
)
from roboframework.trading.split import is_unsplittable, split_sells
from roboframework.trading.targets import HoldingsReview

if TYPE_CHECKING:
    from roboframework.trading.live_guard import LiveGuard

_SEOUL = ZoneInfo("Asia/Seoul")
_RUN_NAME = re.compile(r"[a-z0-9-]+")
_ZERO = Decimal(0)
_PAPER_LEDGER_LIMIT = "snapshot before: KisBrokerError: VTTC8434R failed: EGW00215"


class RunStatus(enum.StrEnum):
    """회차가 끝난 상태.

    @doc: knowledge/semantic/design/EngineTrading.md#61-결과
    """

    DONE = "done"
    ALREADY_RAN = "already_ran"
    LOCKED = "locked"
    JOURNAL_ERROR = "journal_error"
    NOT_ADOPTED = "not_adopted"
    INTERRUPTED = "interrupted"
    BROKER_ERROR = "broker_error"
    LIVE_ACCOUNT = "live_account"
    WRONG_ACCOUNT = "wrong_account"
    RECONCILE_STOPPED = "reconcile_stopped"
    ACCOUNT_ERROR = "account_error"
    ALLOCATION_ERROR = "allocation_error"
    HALTED = "halted"
    AUTO_OFF = "auto_off"
    PLACE_FAILED = "place_failed"
    CRASHED = "crashed"
    LIVE_REFUSED = "live_refused"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunResult:
    """회차의 결과. 알림은 부르는 쪽이 이것으로 보낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#61-결과
    """

    status: RunStatus
    run_id: str | None = None
    issues: tuple[ReconcileIssue, ...] = ()
    decisions: tuple[RiskDecision, ...] = ()
    orders: tuple[Order, ...] = ()
    message: str = ""
    dry_run: bool = False
    account: AccountState | None = None
    allocation: Allocation | None = None
    adjusted: AdjustedTrades | None = None
    unsplittable: frozenset[str] = frozenset()
    # 실전이 스스로 잠근 까닭. 모의에서는 늘 None이다.
    stopped: str | None = None
    # 증권사의 현금과 기록의 견줌. 시험 회차만 본다.
    cash: CashCheck | None = None
    # 이번에 조회한 모의 원화 D+2 예수금의 미수 금액.
    unpaid: Decimal = _ZERO
    review_holdings: frozenset[str] = frozenset()


# 실전이면 스스로 잠그는 끝(EngineLive.md 7.3).
_LOCKING = frozenset({
    RunStatus.JOURNAL_ERROR, RunStatus.WRONG_ACCOUNT, RunStatus.LIVE_ACCOUNT, RunStatus.INTERRUPTED,
    RunStatus.RECONCILE_STOPPED, RunStatus.PLACE_FAILED,
})  # fmt: skip


def _only_paper_snapshot_failure(rows: list[dict[str, Any]], day: date, run_id: str) -> bool:
    """첫 모의 계좌 읽기가 주문을 만들기 전에 알려진 제한으로 끝났는지 확인한다."""

    if len(rows) != 4 or any(row.get("run") != run_id for row in rows):
        return False
    started, first_error, stopped, finished = rows
    error = str(first_error.get("error", ""))
    return (
        started["type"] == "run_started" and started.get("day") == day.isoformat()
        and "recovered" not in started
        and first_error["type"] == "error"
        and (error == _PAPER_LEDGER_LIMIT or error.startswith(f"{_PAPER_LEDGER_LIMIT} "))
        and stopped["type"] == "error" and stopped.get("error") == "snapshot failed: KisBrokerError"
        and finished["type"] == "run_finished" and finished.get("status") == RunStatus.BROKER_ERROR
        and type(finished.get("placed")) is int and finished["placed"] == 0
    )


class _Stop(Exception):
    """회차를 멈추는 예상된 실패."""

    def __init__(self, status: RunStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _default_clock() -> datetime:
    return datetime.now(UTC)


def _equity(snapshot: AccountSnapshot, prices: Mapping[Instrument, Decimal]) -> Decimal:
    total = sum((b.cash for b in snapshot.balances if b.currency is Currency.KRW), _ZERO)
    for position in snapshot.positions:
        if position.instrument.currency is not Currency.KRW:
            continue
        price = prices.get(position.instrument)
        if price is None:
            raise _Stop(RunStatus.ACCOUNT_ERROR, f"no price for held {position.instrument.symbol}")
        total += position.quantity * price * position.instrument.multiplier
    return total


def _require_prices(prices: object) -> dict[Instrument, Decimal]:
    if not isinstance(prices, Mapping):
        raise TypeError(f"prices must be a mapping, got {type(prices).__name__}")
    checked = {}
    for instrument, price in prices.items():
        if not isinstance(instrument, Instrument):
            raise TypeError(f"price keys must be Instrument, got {type(instrument).__name__}")
        if require_decimal(price, f"price of {instrument.symbol}") <= 0:
            raise ValueError(f"price of {instrument.symbol} must be positive")
        checked[instrument] = price
    return checked


class OrderRunner:
    """계좌 하나의 주문 구성 요소.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """

    def __init__(
        self,
        *,
        broker: BrokerClient,
        gate: RiskGate,
        journal: OrderJournal,
        cost_model: CostModel,
        clock: Callable[[], datetime] = _default_clock,
        skip_threshold: Decimal = Decimal("0.005"),
        auto_switch: Callable[[], AutoSwitch] | None = None,
        account: AccountMode = AccountMode.PAPER,
        live: "LiveGuard | None" = None,
    ) -> None:
        for value, expected, name in (
            (broker, BrokerClient, "broker"),
            (gate, RiskGate, "gate"),
            (journal, OrderJournal, "journal"),
            (cost_model, CostModel, "cost_model"),
            (account, AccountMode, "account"),
        ):
            if not isinstance(value, expected):
                raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")
        self._broker = broker
        self._gate = gate
        self._journal = journal
        self._cost_model = cost_model
        self._clock = clock
        self._skip_threshold = require_decimal(skip_threshold, "skip_threshold")
        self._dry_run = False
        # 자동 투자 스위치를 읽는 함수. 없으면 늘 켜짐이다.
        self._auto_switch = auto_switch
        self._account = account
        if gate.account is not account:
            raise ValueError(f"the risk gate is for a {gate.account.value} account, not {account.value}")
        if account is AccountMode.LIVE and (live is None or auto_switch is None):
            raise ValueError("a live account needs the live guard and the auto switch")
        self._live = live if account is AccountMode.LIVE else None

    def _wrong_account(self, view: JournalView) -> str | None:
        # 증권사를 부르기 전에 안다. 모의가 실전 연결을 만난 것은 조회 자리의 LIVE_ACCOUNT가 맡는다.
        if self._account is AccountMode.LIVE and self._broker.mode is not AccountMode.LIVE:
            return f"the broker connects to a {self._broker.mode.value} account, not {self._account.value}"
        if view.adopted_mode not in (None, self._account.value):
            return f"the journal belongs to a {view.adopted_mode} account, not {self._account.value}"
        return None

    def _auto_off(self) -> bool:
        if self._auto_switch is None:
            return False
        return not self._auto_switch().enabled

    def _now(self) -> datetime:
        return self._clock()

    def _write(self, kind: str, **values: Any) -> None:
        # 시험 회차는 기록에 아무것도 남기지 않는다.
        if not self._dry_run:
            self._journal.append(kind, at=self._now(), **values)

    def adopt(
        self,
        *,
        prices: Mapping[Instrument, Decimal],
        baseline_equity: Decimal | None = None,
        note: str = "",
        confirm: Callable[[Instrument, Decimal, Decimal], bool] | None = None,
    ) -> AccountSnapshot:
        """지금 증권사 계좌를 기록이 아는 계좌로 받아들인다.

        실전이면 첫 받아들이기는 빈 계좌만 되고, 그 뒤에는 기록보다 많은 종목마다 confirm(종목, 지금 수량, 기록의 수량)에 묻는다.

        @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
        """
        checked = _require_prices(prices)
        if baseline_equity is not None and require_decimal(baseline_equity, "baseline_equity") <= 0:
            raise ValueError("baseline_equity must be positive")
        with self._journal.lock():
            view = self._journal.view()
            wrong = self._wrong_account(view)
            if wrong is None and self._live is not None:
                wrong = self._live.wrong_account()
            if wrong is not None:
                raise ValueError(wrong)
            snapshot = self._broker.snapshot()
            if snapshot.mode is not self._account:
                raise ValueError(f"refusing to adopt a {snapshot.mode.value} account")
            if snapshot.open_orders:
                raise ValueError("cannot adopt an account with open orders")
            try:
                equity = _equity(snapshot, checked)
            except _Stop as stop:
                raise ValueError(stop.message) from None
            if baseline_equity is None:
                baseline_equity = view.baseline_equity if view.adopted else equity
            if baseline_equity is None or baseline_equity <= 0:
                raise ValueError("baseline equity must be positive")
            if self._live is not None:
                self._confirm_live(view, snapshot, confirm)
                if not view.adopted:
                    self._live.record_account()
            self._write(
                "adopted",
                snapshot=encode_snapshot(snapshot),
                baseline_equity=str(baseline_equity),
                note=note,
            )
        return snapshot

    @staticmethod
    def _confirm_live(
        view: JournalView,
        snapshot: AccountSnapshot,
        confirm: Callable[[Instrument, Decimal, Decimal], bool] | None,
    ) -> None:
        if not view.adopted:
            if snapshot.positions:
                raise ValueError("the first adoption needs an empty live account; it holds stocks the engine would sell")
            return
        for instrument, held, recorded in extra_positions(view.known, snapshot):
            if confirm is None or confirm(instrument, held, recorded) is not True:
                raise ValueError(f"{instrument.symbol} was not confirmed to be sold")

    def record_transfer(self, amount: Decimal, *, note: str = "") -> None:
        """입출금을 남긴다. 입금은 양수, 출금은 음수다.

        @doc: knowledge/semantic/design/EngineTrading.md#52-입출금
        """
        record_transfer(self._journal, amount, at=self._now(), note=note)

    def run_once(
        self,
        *,
        target: TargetWeights,
        prices: Mapping[Instrument, Decimal],
        run_name: str = "daily",
        dry_run: bool = False,
        adjust: OrderAdjust | None = None,
        targets_sha256: str | None = None,
        recover_paper_snapshot: bool = False,
        holdings_review: HoldingsReview | None = None,
    ) -> RunResult:
        """한 회차를 돈다. 모르면 주문하지 않는다. dry_run이면 판정까지만 하고 쓰지 않는다.

        adjust가 있으면 자금 배분 뒤, 주문을 만들기 전에 매수를 줄이기만 한다(9.10).
        targets_sha256(목표 파일 전체의 해시)은 실전의 승인과 견주거나 모의 회차가 읽은 목표를 기록하는 데 쓴다.
        모의 회차 복구는 운영자가 같은 날의 원래 승인과 목표를 확인한 때만 요청한다.

        @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
        """
        if not isinstance(target, TargetWeights):
            raise TypeError(f"target must be TargetWeights, got {type(target).__name__}")
        checked = _require_prices(prices)
        if not isinstance(run_name, str) or not _RUN_NAME.fullmatch(run_name):
            raise ValueError(f"run_name must match [a-z0-9-]+, got {run_name!r}")
        if not isinstance(dry_run, bool):
            raise TypeError(f"dry_run must be bool, got {type(dry_run).__name__}")
        if adjust is not None and not isinstance(adjust, OrderAdjust):
            raise TypeError(f"adjust must be OrderAdjust, got {type(adjust).__name__}")
        if holdings_review is not None:
            if not isinstance(holdings_review, HoldingsReview):
                raise TypeError("holdings_review must be HoldingsReview")
            if self._account is not AccountMode.PAPER:
                raise ValueError("holdings review is only supported for paper orders")
            holdings_review.check_weights(target)
        if not isinstance(recover_paper_snapshot, bool):
            raise TypeError("recover_paper_snapshot must be bool")
        if recover_paper_snapshot and (
            self._account is not AccountMode.PAPER or self._broker.mode is not AccountMode.PAPER
            or run_name != "daily" or dry_run or adjust is not None
        ):
            raise ValueError("only the original paper daily order can recover its first snapshot")
        live = None
        if self._live is not None:
            if run_name != "daily" or adjust is not None:
                raise ValueError("a live run has the name daily and no adjust file")
            live = _LiveRun(self._live, targets_sha256, not any(target.weights.values()), dry_run)
        day = self._now().astimezone(_SEOUL).date()
        run_id = f"{day.isoformat()}-{run_name}"
        if adjust is not None and adjust.day != day:
            raise ValueError(f"adjust file is for {adjust.day.isoformat()}, not {day.isoformat()}")
        try:
            with self._journal.lock():
                self._dry_run = dry_run
                if live is None:
                    result = self._locked_run(
                        target, checked, run_name, run_id, day, adjust, None,
                        recovering=recover_paper_snapshot, holdings_review=holdings_review,
                        paper_target_sha256=targets_sha256,
                    )
                else:
                    result = self._guarded_run(target, checked, run_name, run_id, day, adjust, live)
        except JournalLockedError as error:
            result = RunResult(status=RunStatus.LOCKED, message=str(error))
        finally:
            self._dry_run = False
        return replace(result, dry_run=dry_run)

    def _guarded_run(
        self,
        target: TargetWeights,
        prices: dict[Instrument, Decimal],
        run_name: str,
        run_id: str,
        day: date,
        adjust: OrderAdjust | None,
        live: "_LiveRun",
    ) -> RunResult:
        """회차를 돌고, 실전의 진짜 회차에 이상이 있었으면 스스로 잠근다. 시험 회차는 잠그지 않는다."""
        if self._dry_run:
            result = self._locked_run(target, prices, run_name, run_id, day, adjust, live)
            locked = live.guard.stop.refusal()
            if locked is None:
                return result
            told = f"{locked}; no order goes out until live clear"
            return replace(result, message=f"{result.message}; {told}" if result.message else told)
        from roboframework.trading.live_guard import LivePermitError

        stop = live.guard.stop
        try:
            result = self._locked_run(target, prices, run_name, run_id, day, adjust, live)
        except BaseException as error:
            with contextlib.suppress(LivePermitError):  # 적지 못해도 미리 건 잠금이 남아 있다
                stop.lock(run_id, RunStatus.CRASHED.value, type(error).__name__, self._now())
            raise
        finally:
            stop.end_ordering()
        is_told = result.stopped is not None
        reason = result.stopped or (f"{result.status.value}: {result.message}" if result.status in _LOCKING else None)
        try:
            if reason is not None:
                stop.lock(run_id, result.status.value, result.stopped or result.message, self._now())
                if not is_told and stop.refusal() is None:
                    reason = None  # account.json이 없는 폴더라 잠그지 않았다. 잠겼다고 하지 않는다
            elif live.is_armed:
                stop.disarm(run_id)
        except LivePermitError as error:
            reason = f"{reason or 'the lock of this run stays'} ({error})"
        return replace(result, stopped=reason)

    def _locked_run(
        self,
        target: TargetWeights,
        prices: dict[Instrument, Decimal],
        run_name: str,
        run_id: str,
        day: date,
        adjust: OrderAdjust | None,
        live: "_LiveRun | None",
        *,
        recovering: bool = False,
        holdings_review: HoldingsReview | None = None,
        paper_target_sha256: str | None = None,
    ) -> RunResult:
        try:
            view = self._journal.view()
            if recovering and not self._paper_snapshot_failed_before_order(day, run_id):
                return RunResult(status=RunStatus.ALREADY_RAN, run_id=run_id, message="no recoverable paper snapshot")
        except JournalError as error:
            return RunResult(status=RunStatus.JOURNAL_ERROR, message=str(error))
        wrong = self._wrong_account(view)
        if wrong is not None:
            return RunResult(status=RunStatus.WRONG_ACCOUNT, message=wrong)
        if live is not None and live.guard.permit_refusal(day) is None:
            # 허가가 없는 것은 아래의 거절이 말한다.
            wrong = live.guard.wrong_account()
            if wrong is not None:
                return RunResult(status=RunStatus.WRONG_ACCOUNT, message=wrong)
        if run_id in view.runs and not recovering:
            return RunResult(status=RunStatus.ALREADY_RAN, run_id=run_id, message="run already started")
        if live is not None:
            # 실전은 이름과 상관없이 하루 한 회차다. 시험 회차는 그 한 번에 들지 않는다.
            earlier = next((run for run in view.runs if run.startswith(f"{day.isoformat()}-")), None)
            if earlier is not None and not self._dry_run:
                return RunResult(status=RunStatus.ALREADY_RAN, message=f"run {earlier} already started today")
            # 잠겨 있어도 시험 회차는 읽기만 하므로 돈다.
            refusal = (None if self._dry_run else live.guard.stop.refusal()) or live.refusal(self._now())
            if refusal is None:
                # 조회한 뒤에 모든 주문이 거부되면 그날의 한 번만 쓴다. 한도는 부르기 앞에 본다.
                refusal = self._gate.settings_problem()
            if refusal is not None:
                return RunResult(status=RunStatus.LIVE_REFUSED, message=refusal)
        if view.unfinished:
            return RunResult(
                status=RunStatus.INTERRUPTED,
                message=f"unfinished runs: {', '.join(view.unfinished)}",
            )
        if not view.adopted:
            return RunResult(status=RunStatus.NOT_ADOPTED, message="adopt the account first")
        origin = {} if paper_target_sha256 is None else {"target_sha256": paper_target_sha256}
        if live is not None and not self._dry_run:
            # 실전은 어느 번호의 주문 코드로 돌았는지 남긴다.
            from roboframework.trading.live_release import LIVE_RELEASE

            origin["release"] = LIVE_RELEASE
            # 끝나지 않으면 잠긴 채 남도록 먼저 적는다. 적지 못하면 시작하지 않는다.
            from roboframework.trading.live_guard import LivePermitError

            try:
                live.is_armed = live.guard.stop.arm(run_id, self._now(), is_ordering=True)
            except LivePermitError as error:
                return RunResult(status=RunStatus.LIVE_REFUSED, message=f"live trading cannot be locked first: {error}")
        if recovering:
            origin["recovered"] = True
        self._write("run_started", run=run_id, day=day.isoformat(), **origin)
        progress = _Progress(run_id, live, holdings_review)
        try:
            self._steps(progress, view, target, prices, run_name, day, adjust, recovering=recovering)
        except _Stop as stop:
            progress.status, progress.message = stop.status, stop.message
            self._write("error", run=run_id, error=stop.message)
        except BaseException as error:
            self._write("error", run=run_id, error=f"{type(error).__name__}: {error}")
            self._write("run_finished", run=run_id, status=RunStatus.CRASHED.value, placed=len(progress.orders))
            raise
        self._write("run_finished", run=run_id, status=progress.status.value, placed=len(progress.orders))
        return progress.result()

    def _paper_snapshot_failed_before_order(self, day: date, run_id: str) -> bool:
        prefix = f"{day.isoformat()}-"
        rows = [row for row in self._journal.records() if str(row.get("run", "")).startswith(prefix)]
        return _only_paper_snapshot_failure(rows, day, run_id)

    def _steps(
        self,
        progress: "_Progress",
        view: JournalView,
        target: TargetWeights,
        prices: dict[Instrument, Decimal],
        run_name: str,
        day: date,
        adjust: OrderAdjust | None,
        *,
        recovering: bool = False,
    ) -> None:
        run_id = progress.run_id
        switch = None if self._auto_switch is None else self._auto_switch()
        if switch is not None and not switch.enabled:
            # 계좌 조회도 하지 않고 그날을 끝낸다. 긴급 정지보다 먼저 본다.
            message = "auto trading is off; no orders today"
            if switch.problem:
                message += f": {switch.problem}"
            progress.status, progress.message = RunStatus.AUTO_OFF, message
            return
        snapshot = self._snapshot(run_id, "before", fail=True)
        if snapshot is None:
            raise _Stop(RunStatus.BROKER_ERROR, "snapshot failed")
        if snapshot.mode is not self._account:
            status = RunStatus.LIVE_ACCOUNT if snapshot.mode is AccountMode.LIVE else RunStatus.WRONG_ACCOUNT
            raise _Stop(status, f"refusing to trade a {snapshot.mode.value} account")
        if self._account is AccountMode.PAPER:
            progress.unpaid = next(
                (balance.cash.copy_abs() for balance in snapshot.balances if balance.currency is Currency.KRW and balance.cash < 0),
                _ZERO,
            )
        cash_found = self._check_cash(snapshot) if self._account is AccountMode.LIVE or self._dry_run else None
        if self._dry_run:
            progress.cash = cash_found
        progress.issues = reconcile(view.known, snapshot)
        if self._account is AccountMode.LIVE:
            if cash_found is None or cash_found.problem is not None:
                why = "cannot read journal for cash check" if cash_found is None else cash_found.problem
                progress.issues = (
                    *progress.issues,
                    ReconcileIssue(
                        kind=IssueKind.CASH_MISMATCH,
                        instrument=None,
                        detail=f"cannot verify live KRW cash: {why}",
                    ),
                )
            elif cash_found.exceeds_live_stop:
                progress.issues = (
                    *progress.issues,
                    ReconcileIssue(
                        kind=IssueKind.CASH_MISMATCH,
                        instrument=None,
                        detail=(
                            f"broker KRW cash {cash_found.actual}, recorded {cash_found.recorded} "
                            f"(diff {cash_found.difference}, limit {cash_found.live_stop_allowance})"
                        ),
                    ),
                )
        self._write(
            "reconciled",
            run=run_id,
            issues=[
                {
                    "kind": issue.kind.value,
                    "symbol": None if issue.instrument is None else issue.instrument.symbol,
                    "detail": issue.detail,
                }
                for issue in progress.issues
            ],
        )
        if progress.issues:
            raise _Stop(RunStatus.RECONCILE_STOPPED, f"{len(progress.issues)} reconcile issues")
        if self._account is AccountMode.LIVE or recovering:
            self._check_day_orders(day)
        state = self._account_state(view, snapshot, prices, day)
        self._write("account_state", run=run_id, state=encode_state(state))
        progress.account = state
        orders = self._orders(progress, snapshot, target, prices, run_name, day, run_id, adjust)
        limits = self._gate.limits()
        if limits is not None:
            orders = split_sells(orders, state, limits)
            progress.unsplittable = frozenset(
                order.client_order_id for order in orders if is_unsplittable(order, state, limits)
            )
        if progress.live is None:
            decisions = self._gate.review(state, orders)
        else:
            cap = progress.live.guard.account_cap()
            if cap is None:
                from roboframework.trading.live_guard import NO_PERMIT

                raise _Stop(RunStatus.LIVE_REFUSED, NO_PERMIT)
            decisions = self._gate.review(state, orders, account_cap=cap)
        progress.decisions = decisions
        if self._gate.is_halted():
            progress.status, progress.message = RunStatus.HALTED, "emergency halt is on"
            if progress.live is not None and (unseen := self._gate.live_halt().problem) is not None:
                progress.message = f"긴급 정지를 볼 수 없어 켜진 것으로 보고 주문하지 않았다: {unseen}"
        for decision in decisions:
            self._write(
                "decision",
                run=run_id,
                value=str(_order_value(decision.request, prices)),
                **encode_decision(decision),
            )
        if self._dry_run:
            return
        for decision in decisions:
            if decision.approved:
                self._place(progress, decision.request, prices)
        after = self._snapshot(run_id, "after", fail=False)
        if progress.live is not None:
            progress.stopped = self._trouble_after(progress, after, day)
            if progress.stopped is not None:
                self._write("error", run=run_id, error=progress.stopped)

    def _check_cash(self, snapshot: AccountSnapshot) -> CashCheck | None:
        try:
            return check_cash(self._journal.records(), snapshot)
        except JournalError:
            return None  # 방금 읽은 기록이다. 알리기만 하는 일로 회차를 멈추지 않는다

    def _trouble_after(self, progress: "_Progress", after: AccountSnapshot | None, day: date) -> str | None:
        """실전의 회차 뒤에 본 이상. 낸 주문을 그날의 판정과, 증권사의 오늘 주문을 기록과 견준다."""
        placed = [order.request for order in progress.orders]
        approved = [decision.request for decision in progress.decisions if decision.approved]
        if placed != approved[: len(placed)] or (progress.status is RunStatus.DONE and len(placed) != len(approved)):
            return "the placed orders are not the approved ones"
        if any(order.status is OrderStatus.REJECTED for order in progress.orders):
            return "the broker rejected an order"
        if after is None:
            return "the account after the orders is unknown"
        try:
            self._check_day_orders(day)
        except _Stop as stop:
            return f"after the orders: {stop.message}"
        return None

    def _check_day_orders(self, day: date) -> None:
        """증권사의 오늘 주문 가운데 기록에 없거나 거부 상태인 것이 있거나 다 읽지 못하면 멈춘다."""
        try:
            orders = self._broker.get_day_orders(day)
        except Exception as error:
            # 답이 예상 밖의 모양이라 난 오류도 모르는 것이다. 그대로 내면 결과 파일이 남지 않는다.
            raise _Stop(RunStatus.BROKER_ERROR, f"orders of the day are unknown: {type(error).__name__}") from None
        try:
            unknown = unknown_day_orders(self._journal.records(), orders, day)
        except (JournalError, KeyError, TypeError, ValueError, ArithmeticError) as error:
            raise _Stop(RunStatus.JOURNAL_ERROR, f"orders in the journal are unknown: {type(error).__name__}") from None
        if unknown:
            shown = ", ".join(order.order.order_id for order in unknown[:5])
            raise _Stop(RunStatus.RECONCILE_STOPPED, f"{len(unknown)} orders today are not in the journal: {shown}")
        rejected = [order.order.order_id for order in orders if order.order.status is OrderStatus.REJECTED]
        if rejected:
            shown = ", ".join(rejected[:5])
            raise _Stop(RunStatus.PLACE_FAILED, f"{len(rejected)} orders today were rejected by the broker: {shown}")

    def _snapshot(self, run_id: str, phase: str, *, fail: bool) -> AccountSnapshot | None:
        try:
            snapshot = self._broker.snapshot()
        except BrokerError as error:
            self._write("error", run=run_id, error=f"snapshot {phase}: {type(error).__name__}: {error}")
            if fail:
                raise _Stop(RunStatus.BROKER_ERROR, f"snapshot failed: {type(error).__name__}") from None
            return None
        self._write("snapshot", run=run_id, phase=phase, snapshot=encode_snapshot(snapshot))
        return snapshot

    def _account_state(
        self,
        view: JournalView,
        snapshot: AccountSnapshot,
        prices: dict[Instrument, Decimal],
        day: date,
    ) -> AccountState:
        equity = _equity(snapshot, prices)
        loss_base = view.loss_base(day)
        ordered_value, order_count = view.ordered_today(day)
        available = sum(
            (b.available for b in snapshot.balances if b.currency is Currency.KRW), _ZERO
        )
        try:
            return AccountState(
                cash=available,
                equity=equity,
                day_start_equity=_ZERO if loss_base is None else loss_base,
                baseline_equity=_ZERO if view.baseline_equity is None else view.baseline_equity,
                holdings={p.instrument: p.quantity for p in snapshot.positions},
                last_prices=prices,
                ordered_value_today=ordered_value,
                order_count_today=order_count,
            )
        except (TypeError, ValueError) as error:
            raise _Stop(RunStatus.ACCOUNT_ERROR, f"account state: {error}") from None

    def _orders(
        self,
        progress: "_Progress",
        snapshot: AccountSnapshot,
        target: TargetWeights,
        prices: dict[Instrument, Decimal],
        run_name: str,
        day: date,
        run_id: str,
        adjust: OrderAdjust | None,
    ) -> list[OrderRequest]:
        holdings = {
            p.instrument: int(p.quantity)
            for p in snapshot.positions
            if p.instrument.currency is Currency.KRW
            and p.instrument.asset_class in (AssetClass.STOCK, AssetClass.ETF)
        }
        cash = {b.currency: b.available for b in snapshot.balances}
        if progress.unpaid > 0:
            cash[Currency.KRW] = progress.unpaid.copy_negate()
        try:
            kept: frozenset[Instrument] = frozenset()
            if progress.holdings_review is not None:
                target, kept, progress.review_holdings = _protect_paper_holdings(
                    target, holdings, progress.holdings_review,
                )
            allocation = allocate(
                target=target,
                holdings=holdings,
                cash=cash,
                prices=prices,
                cost_model=self._cost_model.on(day),
                skip_threshold=self._skip_threshold,
                kept=kept,
            )
        except (TypeError, ValueError) as error:
            raise _Stop(RunStatus.ALLOCATION_ERROR, f"allocation: {error}") from None
        progress.allocation = allocation
        self._write(
            "allocation",
            run=run_id,
            trades=[
                {"instrument": encode_instrument(instrument), "quantity": quantity}
                for instrument, quantity in sorted(allocation.trades.items(), key=lambda i: i[0].symbol)
            ],
            total_cost=str(allocation.total_cost),
            unpaid=str(allocation.unpaid),
            **({"review_holdings": sorted(progress.review_holdings)} if progress.review_holdings else {}),
        )
        trades: Mapping[Instrument, int] = allocation.trades
        if adjust is not None:
            # 매수를 줄이기만 한다. 그 뒤의 판정, 긴급 정지, 스위치 확인은 그대로다.
            adjusted = adjust_trades(adjust, trades, prices)
            progress.adjusted = adjusted
            trades = adjusted.trades
            self._write(
                "adjusted",
                run=run_id,
                file_sha256=adjusted.file_sha256,
                changes=[
                    {"symbol": change.symbol, "before": change.before, "after": change.after}
                    for change in adjusted.changes
                ],
            )
        sells = sorted((i for i, q in trades.items() if q < 0), key=lambda i: i.symbol)
        buys = sorted((i for i, q in trades.items() if q > 0), key=lambda i: i.symbol)
        requests = []
        for number, instrument in enumerate([*sells, *buys], start=1):
            quantity = trades[instrument]
            requests.append(
                OrderRequest(
                    instrument=instrument,
                    side=OrderSide.BUY if quantity > 0 else OrderSide.SELL,
                    quantity=Decimal(abs(quantity)),
                    order_type=OrderType.MARKET,
                    client_order_id=f"{day:%Y%m%d}-{run_name}-{number:03d}",
                )
            )
        return requests

    def _place(
        self, progress: "_Progress", request: OrderRequest, prices: dict[Instrument, Decimal]
    ) -> None:
        if progress.status is not RunStatus.DONE:
            return
        if self._gate.is_halted():
            progress.status, progress.message = RunStatus.HALTED, "emergency halt turned on while placing"
            return
        if self._auto_off():
            progress.status, progress.message = RunStatus.AUTO_OFF, "auto trading turned off while placing"
            return
        refusal = None if progress.live is None else progress.live.refusal(self._now(), placing=request.side)
        if refusal is not None:
            progress.status, progress.message = RunStatus.LIVE_REFUSED, f"stopped while placing: {refusal}"
            return
        run_id = progress.run_id
        self._write(
            "submitting",
            run=run_id,
            request=encode_request(request),
            value=str(_order_value(request, prices)),
        )
        try:
            order = self._broker.place_order(request)
        except BrokerError as error:
            self._write(
                "place_failed",
                run=run_id,
                client_order_id=request.client_order_id,
                error=f"{type(error).__name__}: {error}",
            )
            progress.status = RunStatus.PLACE_FAILED
            progress.message = f"order {request.client_order_id} failed: {type(error).__name__}"
            return
        self._write("placed", run=run_id, client_order_id=request.client_order_id, order=encode_order(order))
        progress.orders.append(order)


def _protect_paper_holdings(
    target: TargetWeights, holdings: Mapping[Instrument, int], review: HoldingsReview,
) -> tuple[TargetWeights, frozenset[Instrument], frozenset[str]]:
    """시세·보유 자료의 검토가 필요한 국내 주식은 주문으로 바꾸지 않는다."""
    stocks = {
        instrument.symbol: instrument for instrument, quantity in holdings.items()
        if quantity > 0 and instrument.market is Market.KR and instrument.asset_class is AssetClass.STOCK
    }
    kept = frozenset(stocks[symbol] for symbol in (stocks.keys() - review.known) | (stocks.keys() & review.review))
    departed = {
        instrument: weight for instrument, weight in target.weights.items()
        if weight > 0 and instrument.market is Market.KR and instrument.asset_class is AssetClass.STOCK
        and instrument.symbol in review.known and instrument.symbol not in stocks
    }
    if departed:
        cash = dict(target.cash)
        cash[Currency.KRW] = cash.get(Currency.KRW, _ZERO) + sum(departed.values(), _ZERO)
        target = replace(target, weights={i: weight for i, weight in target.weights.items() if i not in departed}, cash=cash)
    return target, kept, frozenset(instrument.symbol for instrument in kept.union(departed))


def record_transfer(journal: OrderJournal, amount: Decimal, *, at: datetime, note: str = "") -> None:
    """입출금을 잠금 안에서 transfer 줄로 남긴다. 증권사를 부르지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#52-입출금
    """
    if require_decimal(amount, "amount") == 0:
        raise ValueError("amount must not be zero")
    if not isinstance(note, str):
        raise TypeError(f"note must be str, got {type(note).__name__}")
    with journal.lock():
        journal.append("transfer", at=at, amount=str(amount), note=note)


def _order_value(request: OrderRequest, prices: Mapping[Instrument, Decimal]) -> Decimal:
    price = request.limit_price if request.limit_price is not None else prices.get(request.instrument, _ZERO)
    return request.quantity * price * request.instrument.multiplier


@dataclass(slots=True)
class _LiveRun:
    guard: "LiveGuard"
    targets_sha256: str | None
    cash_only: bool
    dry_run: bool
    is_armed: bool = False

    def refusal(self, now: datetime, placing: OrderSide | None = None) -> str | None:
        return self.guard.refusal(
            now=now,
            targets_sha256=self.targets_sha256,
            cash_only=self.cash_only,
            dry_run=self.dry_run,
            placing=placing,
        ) or (None if placing is None else self.guard.stop.order_refusal())


class _Progress:
    def __init__(self, run_id: str, live: _LiveRun | None, holdings_review: HoldingsReview | None) -> None:
        self.live = live
        self.holdings_review = holdings_review
        self.run_id = run_id
        self.status = RunStatus.DONE
        self.message = ""
        self.issues: tuple[ReconcileIssue, ...] = ()
        self.decisions: tuple[RiskDecision, ...] = ()
        self.orders: list[Order] = []
        self.account: AccountState | None = None
        self.allocation: Allocation | None = None
        self.adjusted: AdjustedTrades | None = None
        self.unsplittable: frozenset[str] = frozenset()
        self.stopped: str | None = None
        self.cash: CashCheck | None = None
        self.unpaid = _ZERO
        self.review_holdings: frozenset[str] = frozenset()

    def result(self) -> RunResult:
        return RunResult(
            status=self.status,
            run_id=self.run_id,
            issues=self.issues,
            decisions=self.decisions,
            orders=tuple(self.orders),
            message=self.message,
            account=self.account,
            allocation=self.allocation,
            adjusted=self.adjusted,
            unsplittable=self.unsplittable,
            stopped=self.stopped,
            cash=self.cash,
            unpaid=self.unpaid,
            review_holdings=self.review_holdings,
        )
