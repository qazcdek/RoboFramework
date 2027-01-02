"""거래일 수로 모의 검증의 증거를 모으고 읽는다.

@doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
"""

import enum
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.broker import AccountMode, AccountSnapshot
from roboframework.market import Currency, Market, require_aware
from roboframework.services.market_days import MarketCalendar
from roboframework.services.paper_check import _aware_at, _close, _receipts, _result_file, _targets
from roboframework.services.trading import AFTER_CLOSE_DELAY, DEADLINE_AFTER_OPEN, ORDER_DELAY
from roboframework.storage.daily_bars import DailyBarError, RawDailyBarStore
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cash_check import check_cash
from roboframework.trading.journal import OrderJournal, view_records
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_permit import read_own_file, write_own_file
from roboframework.trading.reconcile import reconcile
from roboframework.trading.runner import RunStatus, _only_paper_snapshot_failure

if TYPE_CHECKING:
    from roboframework.trading.bundle_month import Bundle, MonthSources

_KST = Market.KR.timezone
_PLAN_FORMAT = "roboframework.paper-pilot-plan"
_CLOSE_FORMAT = "roboframework.paper-pilot-close"
_PLAN_FIELDS = {
    "format", "start", "registered_at", "tier", "experiment_id", "trial",
    "fingerprint", "benchmark", "days", "research_allocations", "research_gate",
}
_CLOSE_FIELDS = {"format", "day", "at", "journal_sha256", "target_sha256", "equity"}
_SHA = re.compile("[0-9a-f]{64}")


class Tier(enum.StrEnum):
    """모의 검증 거래일 수를 정하는 경로.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """

    SOFT = "soft"
    STRICT = "strict"

    @property
    def sessions(self) -> int:
        return 20 if self is Tier.SOFT else 5


@dataclass(frozen=True, slots=True, kw_only=True)
class PilotPlan:
    """첫 검증일에 앞서 등록한 후보와 성과 문턱.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """

    start: date
    registered_at: datetime
    tier: Tier
    experiment_id: str
    trial: int
    fingerprint: str
    benchmark: Decimal | None
    registered_days: tuple[date, ...] = ()
    research_allocations: Path | None = None
    research_gate: str | None = None

    def __post_init__(self) -> None:
        if self.start <= require_aware(self.registered_at, "registered_at").astimezone(_KST).date():
            raise ValueError("register a paper pilot before its first trading day")
        if not isinstance(self.tier, Tier):
            raise ValueError("unknown pilot tier")
        _fingerprint(self.experiment_id)
        _fingerprint(self.fingerprint)
        if type(self.trial) is not int or self.trial < 1:
            raise ValueError("invalid allocation trial")
        if self.tier is Tier.SOFT:
            if self.benchmark is None or not self.benchmark.is_finite() or self.benchmark <= -1:
                raise ValueError("a soft pilot needs a finite benchmark above -1")
            if self.research_allocations is None or not self.research_allocations.is_absolute():
                raise ValueError("a soft pilot needs an absolute research allocation journal")
            if self.research_gate is not None:
                _fingerprint(self.research_gate)
        elif self.benchmark is not None or self.research_allocations is not None or self.research_gate is not None:
            raise ValueError("a strict pilot has no performance threshold or research origin")

    @property
    def id(self) -> str:
        return _digest(self.to_document())

    def to_document(self) -> dict[str, Any]:
        return {
            "format": _PLAN_FORMAT,
            "start": self.start.isoformat(),
            "registered_at": self.registered_at.isoformat(),
            "tier": self.tier.value,
            "experiment_id": self.experiment_id,
            "trial": self.trial,
            "fingerprint": self.fingerprint,
            "benchmark": None if self.benchmark is None else str(self.benchmark),
            "days": [day.isoformat() for day in self.registered_days],
            "research_allocations": None if self.research_allocations is None else str(self.research_allocations),
            "research_gate": self.research_gate,
        }

    def days(self, calendar: MarketCalendar) -> tuple[date, ...]:
        """등록일을 첫 거래일로 포함해, 건너뛰지 않은 거래일을 돌려준다."""
        if not calendar.is_trading_day(self.start):
            raise ValueError("the first pilot day must be a trading day")
        found = []
        day = self.start
        for _ in range(60):
            if calendar.is_trading_day(day):
                found.append(day)
                if len(found) == self.tier.sessions:
                    days = tuple(found)
                    if self.registered_days and self.registered_days != days:
                        raise ValueError("the trading calendar changed after pilot registration")
                    return days
            day += timedelta(days=1)
        raise ValueError("cannot find the pilot's trading days")


def _fingerprint(value: object) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError("expected a SHA-256 fingerprint")
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _folder(paths: AccountPaths) -> Path:
    if paths.folder.is_symlink() or os.path.lexists(paths.account_file):
        raise ValueError("the pilot needs a dedicated paper account folder")
    folder = paths.folder / "paper-pilots"
    if folder.is_symlink():
        raise ValueError("paper-pilots is a link")
    return folder


def _verify_origin(plan: PilotPlan) -> dict[str, Any]:
    """완화 관문과 그 결과인 정확한 정책 파일을 읽어 본다."""
    from roboframework.experiments.journal import ExperimentJournal
    from roboframework.experiments.research_gate import verify_research_policy

    if plan.research_allocations is None:
        raise ValueError("research allocation journal is missing")
    found = verify_research_policy(ExperimentJournal(plan.research_allocations), plan.trial)
    if (found["prediction_experiment_id"], found["policy_fingerprint"]) != (plan.experiment_id, plan.fingerprint):
        raise ValueError("research policy is not the planned paper candidate")
    if plan.research_gate is not None and found["gate1_evidence"] != plan.research_gate:
        raise ValueError("research gate evidence changed since registration")
    return found


def register_plan(paths: AccountPaths, plan: PilotPlan, calendar: MarketCalendar) -> str:
    """같은 계좌의 기존 검증일과 겹치지 않는 모의 검증을 사전 등록한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    plan = replace(plan, registered_days=plan.days(calendar))
    if plan.tier is Tier.SOFT:
        plan = replace(plan, research_gate=_fingerprint(_verify_origin(plan)["gate1_evidence"]))
    folder = _folder(paths)
    with OrderJournal(paths.folder).lock():
        folder.mkdir(mode=0o700, exist_ok=True)
        days = set(plan.registered_days)
        for file in folder.glob("*.json"):
            if _SHA.fullmatch(file.stem) and not days.isdisjoint(read_plan(paths, file.stem).registered_days):
                raise ValueError("paper pilot dates overlap another pilot in this account")
        write_own_file(folder, f"{plan.id}.json", plan.to_document(), is_replacing=False)
    return plan.id


def read_plan(paths: AccountPaths, pilot_id: str) -> PilotPlan:
    """등록한 검증과 파일 이름의 지문을 대조한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    document = read_own_file(_folder(paths), f"{_fingerprint(pilot_id)}.json")
    if document is None or document.keys() != _PLAN_FIELDS or document["format"] != _PLAN_FORMAT:
        raise ValueError("paper pilot plan is missing or has an unexpected format")
    try:
        plan = PilotPlan(
            start=date.fromisoformat(document["start"]),
            registered_at=datetime.fromisoformat(document["registered_at"]),
            tier=Tier(document["tier"]),
            experiment_id=document["experiment_id"],
            trial=document["trial"],
            fingerprint=document["fingerprint"],
            benchmark=None if document["benchmark"] is None else Decimal(document["benchmark"]),
            registered_days=tuple(date.fromisoformat(day) for day in document["days"]),
            research_allocations=None if document["research_allocations"] is None else Path(document["research_allocations"]),
            research_gate=document["research_gate"],
        )
    except (TypeError, InvalidOperation, OverflowError) as error:
        raise ValueError("invalid paper pilot plan") from error
    if plan.id != pilot_id or len(plan.registered_days) != plan.tier.sessions:
        raise ValueError("paper pilot plan changed or is missing its frozen trading dates")
    if plan.tier is Tier.SOFT and plan.research_gate is None:
        raise ValueError("the soft pilot has no research gate evidence")
    return plan


def tracked(paths: AccountPaths, day: date, calendar: MarketCalendar) -> set[Tier]:
    """등록된 모의 검증 거래일이면 추가 대사를 한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    tiers = set()
    for file in _folder(paths).glob("*.json"):
        if _SHA.fullmatch(file.stem):
            plan = read_plan(paths, file.stem)
            if plan.start <= day <= plan.start + timedelta(days=60) and day in plan.days(calendar):
                tiers.add(plan.tier)
    return tiers


def _day_records(records: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    prefix = f"{day}-"
    return [
        row for row in records
        if row.get("day") == day.isoformat()
        or (isinstance(run := row.get("run"), str) and run.startswith(prefix))
    ]


def _account_close(snapshot: AccountSnapshot, data: Path | None, day: date) -> str | None:
    if data is None or any(balance.currency is not Currency.KRW for balance in snapshot.balances):
        return None
    try:
        prices = RawDailyBarStore(data).read_bars(Market.KR, day, day)
    except DailyBarError:
        return None
    balances = [balance for balance in snapshot.balances if balance.currency is Currency.KRW]
    if not balances:
        return None
    equity = sum((balance.cash for balance in balances), Decimal(0))
    for position in snapshot.positions:
        bars = prices.get(position.instrument, ())
        if position.instrument.currency is not Currency.KRW or len(bars) != 1 or bars[0].close <= 0:
            return None
        equity += position.quantity * position.instrument.multiplier * bars[0].close
    return str(equity) if equity.is_finite() and equity > 0 else None


def _target(paths: AccountPaths, day: date) -> tuple[dict[str, Any], str]:
    state = read_own_file(paths.service_days_dir, f"{day}.json")
    if state is None or state.get("account") not in (None, "paper") or state.get("day") != day.isoformat():
        raise ValueError("missing paper service state")
    path = paths.service_targets_dir / f"{day}.json"
    if path.is_symlink() or not path.resolve().is_relative_to(paths.folder.resolve()):
        raise ValueError("paper target copy is not local")
    status = state.get("targets")
    if not isinstance(status, dict) or _targets(status, path)["status"] != "passed":
        raise ValueError("paper target is missing or changed")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != status.get("sha256"):
        raise ValueError("paper target changed")
    target = json.loads(content)
    if target.get("account") not in (None, "paper") or target.get("day") != day.isoformat():
        raise ValueError("paper target is for another day or account")
    return state, content.decode()


def record_close(
    paths: AccountPaths,
    day: date,
    calendar: MarketCalendar,
    snapshot: AccountSnapshot,
    records: list[dict[str, Any]],
    *,
    data: Path | None,
) -> None:
    """장 마감 뒤 검증된 계좌와 목표·주문 기록의 짝을 적는다. 증권사 주문 대사 뒤에만 호출한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    at = snapshot.taken_at.astimezone(_KST)
    opening = datetime.combine(day, calendar.open_time(day), tzinfo=_KST)
    if snapshot.mode is not AccountMode.PAPER or at.date() != day or at < opening + AFTER_CLOSE_DELAY:
        raise ValueError("pilot evidence must come from a same-day paper snapshot after close")
    known = view_records(records)
    cash = check_cash(records, snapshot)
    if known.adopted_mode != "paper" or reconcile(known.known, snapshot):
        raise ValueError("could not reconcile the paper positions and open orders")
    if cash.problem is not None or cash.difference is None or abs(cash.difference) > cash.allowance:
        raise ValueError("could not reconcile paper cash")
    _, target_text = _target(paths, day)
    document = {
        "format": _CLOSE_FORMAT,
        "day": day.isoformat(),
        "at": at.isoformat(),
        "journal_sha256": _digest(_day_records(records, day)),
        "target_sha256": hashlib.sha256(target_text.encode()).hexdigest(),
        "equity": _account_close(snapshot, data, day),
    }
    write_own_file(_folder(paths), f"close-{day}.json", document, is_replacing=True)


def record_order_incident(paths: AccountPaths, day: date, kinds: set[str], *, at: datetime) -> None:
    """나중에 다시 대사해도 지워지지 않을 중대한 오류의 종류를 남긴다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    serious = sorted(kinds & {"unknown_order", "mismatch", "decreased", "overfilled", "missing_order"})
    if serious:
        folder = _folder(paths)
        name = f"incident-{day}.json"
        if read_own_file(folder, name) is None:
            write_own_file(folder, name, {"at": at.isoformat(), "kinds": serious}, is_replacing=False)



def _paper_order_rows(rows: list[dict[str, Any]], day: date, run: str) -> list[dict[str, Any]]:
    """주문 전에 끝난 첫 계좌 읽기만 빼고 실제 회차의 줄을 확인한다."""
    attempts = [row for row in rows if "run" in row]
    if any(row["run"] != run for row in attempts):
        raise ValueError("a single completed paper round is required")
    recovery = [row for row in attempts if row["type"] == "run_started" and "recovered" in row]
    if not recovery:
        return rows
    if (
        len(recovery) != 1 or len(attempts) <= 4 or attempts[4] is not recovery[0]
        or recovery[0]["recovered"] is not True or not _only_paper_snapshot_failure(attempts[:4], day, run)
    ):
        raise ValueError("the paper recovery has no proven failure before any submission")
    ignored = {id(row) for row in attempts[:4]}
    return [row for row in rows if id(row) not in ignored]


def _completed_day(
    paths: AccountPaths, plan: PilotPlan, day: date, calendar: MarketCalendar, records: list[dict[str, Any]],
) -> dict[str, Any]:
    state, target_text = _target(paths, day)
    target = json.loads(target_text)
    allocation = target["allocation"]
    if (target["experiment_id"], allocation["trial"], allocation["fingerprint"]) != (
        plan.experiment_id, plan.trial, plan.fingerprint,
    ):
        raise ValueError("the evaluated candidate changed")
    if allocation.get("holdout_warm_start", False) is not False:
        raise ValueError("the pilot candidate used protected evaluation history")
    if plan.tier is Tier.SOFT:
        from roboframework.trading.paper_import import admitted_target

        admitted = admitted_target(paths, plan.id, day)
        if (
            target.get("account") != "paper"
            or plan.research_gate is None
            or allocation.get("paper_research_gate") != plan.research_gate
            or admitted is None
            or admitted[1] != state["targets"]["sha256"]
        ):
            raise ValueError("the used paper-only target differs from the admitted research preview")
    elif (target.get("full_history") or {}).get("used") != "full":
        raise ValueError("a strict pilot needs the qualified full-history model on every session")
    run_id = f"{day}-daily"
    rows = _day_records(records, day)
    order_rows = _paper_order_rows(rows, day, run_id)
    started = [row for row in order_rows if row.get("type") == "run_started"]
    ended = [row for row in order_rows if row.get("type") == "run_finished"]
    if len(started) != 1 or len(ended) != 1:
        raise ValueError("a single completed paper round is required")
    if started[0].get("target_sha256") != state["targets"]["sha256"]:
        raise ValueError("the order round did not record the verified paper target hash")
    if any(row.get("type") in ("error", "place_failed") for row in order_rows) or read_own_file(
        _folder(paths), f"incident-{day}.json",
    ) is not None:
        raise ValueError("the paper round contains an order incident")
    receipts = _receipts(order_rows, in_progress=False)
    order = state["order"]
    finished = _aware_at(ended[0]["at"])
    began = _aware_at(started[0]["at"])
    opening = datetime.combine(day, calendar.open_time(day), tzinfo=_KST)
    reported = _aware_at(order.get("at"))
    if (
        receipts["status"] != "passed"
        or order["status"] != "done" or type(order["exit_code"]) is not int or order["exit_code"] != 0
        or ended[0]["status"] != RunStatus.DONE or ended[0]["placed"] != receipts["accepted"]
        or began is None or finished is None or reported is None
        or began.date() != day or finished.date() != day or reported.date() != day
        or not opening + ORDER_DELAY <= began < opening + DEADLINE_AFTER_OPEN
        or not began <= finished <= reported
        or not paths.results_dir.resolve().is_relative_to(paths.folder.resolve())
        or _result_file(paths, run_id, order_rows, finished, reported)["status"] != "passed"
    ):
        raise ValueError("paper round results are incomplete or inconsistent")
    settlement = _close(state["after_close"], opening)
    if any(settlement[key]["status"] != "passed" for key in ("settlement", "fills")):
        raise ValueError("after-close settlement is incomplete")
    proof = read_own_file(_folder(paths), f"close-{day}.json")
    if proof is None or proof.keys() != _CLOSE_FIELDS or proof["format"] != _CLOSE_FORMAT:
        raise ValueError("independent after-close reconciliation is missing")
    proof_at = _aware_at(proof["at"])
    if (
        proof["day"] != day.isoformat() or proof_at is None or proof_at.date() != day
        or proof_at < opening + AFTER_CLOSE_DELAY or proof_at < finished
        or proof["journal_sha256"] != _digest(rows)
        or proof["target_sha256"] != hashlib.sha256(target_text.encode()).hexdigest()
    ):
        raise ValueError("after-close reconciliation does not match the source records")
    evidence = {
        "day": day.isoformat(),
        "target_sha256": proof["target_sha256"],
        "journal_sha256": proof["journal_sha256"],
        "close_sha256": _digest(proof),
        "settled_at": proof["at"],
    }
    return {"day": day.isoformat(), "equity": proof["equity"], "target": target, "evidence": evidence}


def evaluate_pilot(
    paths: AccountPaths, plan: PilotPlan, calendar: MarketCalendar, *, today: date,
) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    """연속 검증일을 다시 세어 모의 요건과 확인이 끝난 목표를 돌려준다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    report, completed = _evaluate_pilot(paths, plan, calendar, today=today)
    return report, tuple(row["target"] for row in completed)


def _evaluate_pilot(
    paths: AccountPaths, plan: PilotPlan, calendar: MarketCalendar, *, today: date,
) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    _folder(paths)
    records = OrderJournal(paths.folder).records()
    view = view_records(records)
    if view.adopted_mode != "paper":
        raise ValueError("the journal does not identify an adopted paper account")
    days = plan.days(calendar)
    origin = _verify_origin(plan) if plan.tier is Tier.SOFT else None
    completed = []
    problems = {}
    for day in days:
        if day > today:
            continue
        try:
            result = _completed_day(paths, plan, day, calendar, records)
            target = result["target"]
            if origin is not None and (target.get("attempt"), target.get("settings_id")) != (
                origin["prediction_attempt"], origin["settings_id"],
            ):
                raise ValueError("paper target inputs differ from the verified research inputs")
            if completed and _recipe(completed[0]["target"]) != _recipe(result["target"]):
                raise ValueError("the evaluated allocation or portfolio settings changed")
            completed.append(result)
        except (OSError, ValueError, KeyError, TypeError, LivePermitError) as error:
            problems[day.isoformat()] = str(error)
    passed = len(completed) == len(days)
    net = None
    performance = None
    if plan.tier is Tier.SOFT:
        performance = False
        if passed:
            flows = any(
                row["type"] in ("transfer", "adopted")
                and ((at := _aware_at(row.get("at"))) is None or days[0] <= at.date() <= days[-1])
                for row in records
            )
            try:
                before = _opening_equity(records, days[0])
                closing = [Decimal(row["equity"]) for row in completed]
                if not flows and before is not None and before > 0 and all(value.is_finite() and value > 0 for value in closing):
                    net = closing[-1] / before - 1
                    performance = net > plan.benchmark
            except (KeyError, TypeError, ArithmeticError):
                pass
    return {
        "pilot": plan.id, "tier": plan.tier.value,
        "first_day": days[0].isoformat(), "last_day": days[-1].isoformat(),
        "required_sessions": len(days),
        "verified_sessions": [row["day"] for row in completed],
        "problems": problems,
        "operations_passed": passed,
        "benchmark": None if plan.benchmark is None else str(plan.benchmark),
        "net_return": None if net is None else str(net),
        "performance_passed": performance,
        "paper_requirements_met": passed and performance is not False,
    }, tuple(completed)


def _opening_equity(records: list[dict[str, Any]], day: date) -> Decimal | None:
    # 첫 회차에서 주문 전 계좌를 읽어 평가한 값이다. 손실 한도의 비교 기준일 수 있는 day_start_equity와 가른다.
    for row in records:
        if row["type"] == "account_state" and row.get("run") == f"{day}-daily":
            value = Decimal(row["state"]["equity"])
            return value if value.is_finite() else None
    return None


def _recipe(target: Mapping[str, Any]) -> tuple[Any, ...]:
    allocation = target["allocation"]
    return target.get("settings_id"), allocation.get("rule"), allocation.get("rule_setting"), allocation.get("choices")


def check_strict_entry(
    sources: "MonthSources", calendar: MarketCalendar, pilot_id: str, live: "Bundle | None",
    *, today: date, last_day: date,
) -> tuple[dict[str, Any], "Bundle"]:
    """기존 정식 자격을 현재 장부에서 다시 확인한 뒤 모의 목표를 돌려준다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading.bundle_month import (
        FIRST_NEEDS_REPLACEMENT, BundleChange, bundle_change, read_bundle, same_bundle, without_replacement,
    )

    plan = read_plan(sources.paths, pilot_id)
    if plan.tier is not Tier.STRICT:
        raise ValueError("this promotion route requires formal qualification and a strict paper pilot")
    result, targets = evaluate_pilot(sources.paths, plan, calendar, today=today)
    if not result["paper_requirements_met"] or last_day < plan.registered_days[-1]:
        raise ValueError("five verified paper trading sessions are required")
    _, target_text = _target(sources.paths, last_day)
    latest = json.loads(target_text)
    if (latest.get("full_history") or {}).get("used") != "full":
        raise ValueError("the current paper target does not use the qualified full-history model")
    if latest["allocation"].get("holdout_warm_start", False) is not False:
        raise ValueError("the current paper target used protected evaluation history")
    if (latest["experiment_id"], latest["allocation"]["trial"], latest["allocation"]["fingerprint"]) != (
        plan.experiment_id, plan.trial, plan.fingerprint,
    ):
        raise ValueError("the most recent paper target differs from the pilot candidate")
    bundle = read_bundle(latest, sources)
    if bundle.choices is None or bundle.setting is None or any(
        same_bundle(read_bundle(file, sources), bundle) is not True for file in targets
    ):
        raise ValueError("paper pilot bundle identity could not be verified")
    change = bundle_change(live, bundle)
    if change is None or change is BundleChange.NONE:
        raise ValueError("the proposed change is unknown or already active")
    qualifications = sources.qualify({today: latest}) or {}
    qualified = qualifications.get(today)
    if qualified is not None and change is BundleChange.FIRST and not FIRST_NEEDS_REPLACEMENT:
        qualified = without_replacement(qualified)
    if qualified is None or qualified.is_qualified is not True:
        raise ValueError("current formal qualification is missing or no longer met")
    return latest, bundle
