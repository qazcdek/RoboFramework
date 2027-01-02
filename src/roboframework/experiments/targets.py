"""모의 매매가 장 시작 전에 부를 그날의 목표 비중을 만들고 파일로 둔다.

@doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
"""

from __future__ import annotations

import enum
import json
import multiprocessing
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import ROUND_FLOOR, Decimal
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.backtest import (
    DailyMarketData,
    LiveTargets,
    MissingAdjustedError,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    TrainingHistory,
    make_live_targets,
)
from roboframework.backtest.predictions import PredictedDay, refuse_tool_columns
from roboframework.market import AssetClass, Currency, Instrument, Market, require_aware
from roboframework.models import (
    Experiment,
    TargetWeights,
    experiment_from_json,
    experiment_to_json,
)
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE
from roboframework.storage.files import StorageError

from .allocation import AllocationSetting, is_allocation_document
from .exploration_slot import AccountDays, AccountDaysBook, ExplorationBook
from .full_history import (
    FullHistory,
    LengthBook,
    LengthRecord,
    compared_days,
    last_rank_correlation,
    read_target,
    require_eligible,
    run_due_checks,
)
from .grpo import POLICY_FOLDER, fold_folder
from .journal import Attempt, AttemptStatus, ExperimentJournal, early_data_message, quarter_at
from .live_allocation import (
    DEFAULT_RETRAIN_DAYS,
    DEFAULT_ROLL_START,
    InputsUnavailable,
    LiveAllocation,
    PolicyUnusable,
    allocation_parts,
    load_policy,
    policy_fingerprint,
)
from .live_pointer import (
    LivePointer,
    LivePrediction,
    PointerKind,
    read_live_pilot,
    read_live_policy,
    read_live_pointer,
    require_pilot_target,
)
from .policy_pointer import PointedPolicy, PointerUnusable, read_policy_pointer
from .runner import _describe, _work
from .trading_days import MARKET_HOLIDAYS_VARIABLE, CalendarUnknown, TradingCalendar

if TYPE_CHECKING:
    from roboframework.trading.soft_live_evidence import SoftLiveEvidence

type LoadQuotes = Callable[[date], DailyMarketData]
type ReadIndexDays = Callable[[date], Sequence[date]]

_FORMAT = "roboframework.daily-targets"
_FORMAT_VERSION = 1
_HOLDINGS_FORMAT_VERSION = 2
# 운용 정책의 목표에서 버리는 자리. make_live_targets와 같다.
_STEP = Decimal("1E-12")
# 정책 없이 쓸 수 있는 3층의 규칙. 견주어 고르지 않고 미리 정한 하나다.
_SIMPLE_RULE = "equal_weight"
# 1층이 "없음"인 목표 파일의 chosen_by이고, targets의 --attempt에 주는 값이다.
# @doc: knowledge/semantic/design/Experiments.md#563-1층이-없음인-날의-현금-목표
NO_LAYER1 = "none"
# 가리키는 파일로 만든 목표의 allocation.source와 chosen_by.
_DEPLOYED = "deployed"
_BY_POINTER = "policy"
# 목표 파일의 account에 적는 계좌의 이름: 모의와 실전. 칸이 없는 파일은 모의의 것이다.
# @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
ACCOUNTS = ("paper", "live")
_UNNAMED = "paper"
_LIVE = "live"
# @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
ADJUSTED_COVERAGE = Decimal("0.99")


class RefusalReason(enum.StrEnum):
    """목표를 내지 않은 까닭.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    STALE_CALENDAR = "stale_calendar"
    STALE_QUOTES = "stale_quotes"
    STALE_ADJUSTED = "stale_adjusted"
    UNKNOWN_CALENDAR = "unknown_calendar"
    NO_ATTEMPT = "no_attempt"
    CANNOT_RERUN = "cannot_rerun"
    NO_POLICY = "no_policy"
    NO_INPUTS = "no_inputs"
    NO_LEDGER = "no_ledger"
    FAILED = "failed"

    @property
    def is_stale(self) -> bool:
        """시세가 갱신되지 않아 낸 것이면 참."""
        return self in (
            RefusalReason.STALE_CALENDAR,
            RefusalReason.STALE_QUOTES,
            RefusalReason.STALE_ADJUSTED,
        )


class TargetsRefused(Exception):
    """목표를 내지 않는다. 주문하지 않는 쪽이다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def __init__(self, reason: RefusalReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason

    def __reduce__(self) -> tuple[object, ...]:
        # 새 프로세스에서 부른 쪽으로 넘길 수 있게 한다.
        return (TargetsRefused, (self.reason, str(self)))


@dataclass(frozen=True, slots=True, kw_only=True)
class ChosenAttempt:
    """목표를 낼 시도와 고른 방법.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    attempt: Attempt
    experiment: Experiment
    chosen_by: str
    ranking_quarter: str | None


def choose_attempt(
    journal: ExperimentJournal,
    settings: ResearchSettings,
    day: date,
    number: int | None = None,
    *,
    allows_early_data: bool = False,
) -> ChosenAttempt:
    """순위 1위나 고른 번호의 시도. 쓸 수 없으면 TargetsRefused.

    allows_early_data는 2020년 앞의 날을 쓴 시도도 번호로 고르게 한다. 부르는 쪽이 1층 합격을 본다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    if number is None:
        attempt, quarter = _top_attempt(journal, settings, day)
        chosen_by = "ranking"
    else:
        attempt, quarter = _numbered_attempt(journal, settings, number, allows_early_data), None
        chosen_by = "user"
    if attempt.members or attempt.is_portfolio_trial or attempt.is_allocation_trial:
        raise TargetsRefused(
            RefusalReason.CANNOT_RERUN,
            f"attempt {attempt.number} is not one experiment and cannot be trained again",
        )
    experiment = experiment_from_json(json.dumps(attempt.experiment))
    try:
        refuse_tool_columns(experiment, "for targets or a saved model")
    except ValueError as error:
        raise TargetsRefused(RefusalReason.CANNOT_RERUN, f"attempt {attempt.number}: {error}") from None
    if not experiment.is_tradable:
        raise TargetsRefused(
            RefusalReason.CANNOT_RERUN, f"attempt {attempt.number} predicts something not tradable"
        )
    return ChosenAttempt(
        attempt=attempt, experiment=experiment, chosen_by=chosen_by, ranking_quarter=quarter
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ChosenPolicy:
    """목표를 정할 운용 시도의 정책: 시도 번호, 운용 설정, 구간, 파일, 지문, 정책이 배운 예측 시도.

    배우지 않는 단순한 규칙이면 구간부터 뒤가 모두 None이다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """

    trial: int
    setting: AllocationSetting
    fold: int | None = None
    files: Mapping[str, bytes] | None = None
    fingerprint: str | None = None
    learned_on: Mapping[str, object] | None = None
    # 운용 시도가 배운 설정의 policy_id. 탐색 자리가 포트폴리오를 바꿔도 그대로다.
    base_id: str = ""
    # 가리키는 파일로 고른 정책이면 목표 파일에 적을 deployed 칸.
    deployed: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if not self.base_id:
            object.__setattr__(self, "base_id", self.setting.policy_id)


def choose_policy(
    allocations: ExperimentJournal,
    number: int,
    *,
    journal: ExperimentJournal | None = None,
    allows_equal_weight: bool = False,
) -> ChosenPolicy:
    """운용 시도 number의 마지막 구간의 최선 정책. 쓸 수 없으면 TargetsRefused(no_policy).

    allows_equal_weight면 배우지 않는 equal_weight 규칙의 시도도 받는다. journal(예측 시도의 기록)을 주면 정책이
    에이전트의 코드가 계산한 열에서 배우지 않았는지 본다. 매매와 묶음의 견줌은 꼭 준다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError(f"number must be int, got {type(number).__name__}")
    if number not in {attempt.number for attempt in allocations.attempts()}:
        raise TargetsRefused(RefusalReason.NO_POLICY, f"no allocation attempt with the number {number}")
    attempt = allocations.read(number)
    if attempt.status is not AttemptStatus.SUCCEEDED or attempt.result is None:
        raise TargetsRefused(RefusalReason.NO_POLICY, f"allocation attempt {number} did not succeed")
    document = attempt.experiment
    if not is_allocation_document(document):
        raise TargetsRefused(RefusalReason.NO_POLICY, f"attempt {number} is not an allocation attempt")
    try:
        setting = AllocationSetting.from_document(document["setting"])
        if allows_equal_weight and setting.rule == _SIMPLE_RULE:
            return ChosenPolicy(trial=number, setting=setting)
        source = document["predictions"]
        learned_on = {
            "attempt": int(source["number"]),
            "experiment_id": str(source["experiment_id"]),
            "settings_id": attempt.settings_id,
        }
        folds = attempt.result["allocation"]["folds"]
        fold = int(folds[-1]["number"])
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise TargetsRefused(
            RefusalReason.NO_POLICY, f"allocation attempt {number} has no trained folds: {error!r}"
        ) from None
    if setting.rule != "grpo":
        raise TargetsRefused(
            RefusalReason.NO_POLICY, f"allocation attempt {number} uses {setting.rule}, not a trained policy"
        )
    if journal is not None:
        _refuse_learned_columns(journal, number, learned_on)
    place = fold_folder(allocations.finished_folder(number), fold) / POLICY_FOLDER
    try:
        files = {name: (place / name).read_bytes() for name in (POLICY_FILE, WEIGHTS_FILE)}
    except OSError as error:
        raise TargetsRefused(
            RefusalReason.NO_POLICY, f"the policy of fold {fold} of allocation attempt {number} is missing: {error}"
        ) from None
    return ChosenPolicy(
        trial=number,
        setting=setting,
        fold=fold,
        files=files,
        fingerprint=policy_fingerprint(files),
        learned_on=learned_on,
    )


def _refuse_learned_columns(journal: ExperimentJournal, number: int, learned_on: Mapping[str, object]) -> None:
    """정책이 배운 예측 시도나 그 구성원이 에이전트의 코드가 계산한 열을 읽었거나, 읽었는지 모르면 TargetsRefused."""
    known = {attempt.number for attempt in journal.attempts()}
    waiting, seen = [learned_on["attempt"]], set()
    while waiting:
        item = waiting.pop()
        if item in seen:
            continue
        seen.add(item)
        try:
            if item not in known:
                raise ValueError("it is not in the journal")
            attempt = journal.read(item)  # type: ignore[arg-type]
            if item == learned_on["attempt"] and attempt.experiment_id != learned_on["experiment_id"]:
                raise ValueError("it is another experiment")
            if attempt.members:
                waiting.extend(attempt.members)
                continue
            refuse_tool_columns(experiment_from_json(json.dumps(attempt.experiment)), "to learn a policy that trades")
        except (LookupError, StorageError, TypeError, ValueError) as error:
            raise TargetsRefused(
                RefusalReason.NO_POLICY, f"the policy of allocation attempt {number} learned from attempt {item}: {error}"
            ) from None


def find_close_day(
    day: date,
    index_days: Sequence[date],
    quote_days: Sequence[date],
    close: date | None = None,
    *,
    calendar: TradingCalendar | None = None,
) -> date:
    """결정하는 날. 직전 거래일의 KOSPI 종가나 시세가 없거나 달력이 모르면 TargetsRefused.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    before = sorted(item for item in index_days if item < day)
    if close is not None:
        if close >= day or close not in before:
            raise ValueError(f"--close {close} must be a day with a KOSPI close before {day}")
    else:
        expected = _previous_trading_day(day, calendar)
        if before and before[-1] > expected:
            # 휴장일 파일에 쉬는 날로 적힌 날에 장이 열렸다. 종가를 더 모을 일이 아니다.
            raise TargetsRefused(
                RefusalReason.STALE_CALENDAR,
                f"KOSPI has a close on {before[-1]}, but the market holidays file makes {expected} "
                f"the trading day before {day}; fix {before[-1]} in the market holidays file",
            )
        if not before or before[-1] != expected:
            last = before[-1] if before else None
            raise TargetsRefused(
                RefusalReason.STALE_CALENDAR,
                f"no KOSPI close on {expected}, the trading day before {day} "
                f"(last KOSPI close: {last}); collect index closes",
            )
    found = close or before[-1]
    last = max((item for item in quote_days if item <= found), default=None)
    if last != found:
        raise TargetsRefused(
            RefusalReason.STALE_QUOTES,
            f"the prices of {found} are not stored yet (last stored day: {last})",
        )
    return found


def check_adjusted_coverage(data: DailyMarketData, close_day: date) -> None:
    """결정하는 날에 거래된 종목 가운데 수정주가가 있는 것이 99%보다 적으면 TargetsRefused.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    # 수정주가가 없는 날은 거래가 없던 날로 보이므로 시세 묶음의 표시로 센다. 표시가 없으면 모른다.
    missing = getattr(data, "missing_adjusted", None)
    if missing is None:
        raise TargetsRefused(
            RefusalReason.FAILED,
            f"the market data ({type(data).__name__}) does not tell which adjusted prices are missing",
        )
    present = sum(1 for quote in data.quotes(close_day).values() if quote.bar is not None)
    absent = sum(1 for days in missing.values() if close_day in days)
    expected = present + absent
    if present < ADJUSTED_COVERAGE * expected:
        raise TargetsRefused(
            RefusalReason.STALE_ADJUSTED,
            f"the adjusted prices of {close_day} are stored for {present} of the {expected} "
            f"traded stocks, fewer than {ADJUSTED_COVERAGE:%}; collect adjusted prices",
        )


def _open_quotes(load_data: LoadQuotes, close_day: date) -> DailyMarketData:
    """결정하는 날까지의 시세. 그날의 수정주가가 통째로 없으면 TargetsRefused."""
    try:
        return load_data(close_day)
    except MissingAdjustedError as missing:
        # 지수 종가나 금리가 빠진 것(MissingMarketDataError)은 잡지 않고 실패로 둔다.
        if close_day not in missing.days:
            raise
        earlier = [day.isoformat() for day in missing.days if day != close_day]
        shown = ", ".join(earlier[-5:]) + (f" and {len(earlier) - 5} more" if len(earlier) > 5 else "")
        also = f"; no adjusted price is stored on the earlier days {shown} either" if earlier else ""
        raise TargetsRefused(
            RefusalReason.STALE_ADJUSTED,
            f"the adjusted prices of {close_day} are stored for 0 traded stocks{also}; "
            "collect adjusted prices",
        ) from None


def _previous_trading_day(day: date, calendar: TradingCalendar | None) -> date:
    """주문할 날의 직전 거래일. 달력이 없거나 그해를 모르면 짐작하지 않고 거부한다."""
    if calendar is None:
        raise TargetsRefused(
            RefusalReason.UNKNOWN_CALENDAR,
            f"no trading calendar is given, so the trading day before {day} is unknown; "
            f"give the market holidays file ({MARKET_HOLIDAYS_VARIABLE})",
        )
    try:
        return calendar.previous_trading_day(day)
    except CalendarUnknown as unknown:
        raise TargetsRefused(
            RefusalReason.UNKNOWN_CALENDAR, f"the trading day before {day} is unknown: {unknown}"
        ) from None


class TargetsBook:
    """주문할 날마다 목표 파일 하나를 둔다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    @property
    def directory(self) -> Path:
        """목표 폴더."""
        return self._directory

    def path(self, day: date) -> Path:
        """그날 파일의 경로."""
        return self._directory / f"{day.isoformat()}.json"

    def read(self, day: date) -> dict[str, object] | None:
        """그날 파일의 내용. 없으면 None."""
        path = self.path(day)
        if not path.exists():
            return None
        if not path.is_file():
            raise ValueError(f"{path} is not a regular file")
        content = json.loads(path.read_text(encoding="utf-8"))
        version = content.get("format_version") if isinstance(content, dict) else None
        if (
            type(version) is not int
            or version not in (_FORMAT_VERSION, _HOLDINGS_FORMAT_VERSION)
            or content.get("format") != _FORMAT
            or (version == _HOLDINGS_FORMAT_VERSION and content.get("account") != "paper")
        ):
            raise ValueError(f"{path} is not a daily targets file")
        return content

    def _files(self) -> list[Path]:
        """날짜 이름의 목표 파일. 이른 날부터다. 보통 파일이 아니면 뺀다. 파이프를 열면 멈추기 때문이다."""
        return sorted(path for path in self._directory.glob("????-??-??.json") if path.is_file())

    def write(self, day: date, document: Mapping[str, object]) -> None:
        """다 쓴 뒤 바꿔 넣는다. 이미 있으면 ValueError."""
        path = self.path(day)
        if path.exists():
            raise ValueError(f"{path} already exists")
        self._directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        # 앞서 멈춘 쓰기가 남긴 것은 지우고 새 파일로만 연다. 그 이름의 링크를 따라 다른 파일을 덮지 않는다.
        temporary.unlink(missing_ok=True)
        with temporary.open("x", encoding="utf-8") as writer:
            writer.write(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, path)


def make_daily_targets(
    *,
    journal: ExperimentJournal,
    settings: ResearchSettings,
    book: TargetsBook,
    day: date,
    load_data: LoadQuotes,
    index_days: ReadIndexDays,
    number: int | None = None,
    close: date | None = None,
    clock: Callable[[], datetime] | None = None,
    allocations: ExperimentJournal | None = None,
    allocation: int | None = None,
    roll_start: date | None = None,
    retrain_days: int = DEFAULT_RETRAIN_DAYS,
    models_dir: str | os.PathLike[str] | None = None,
    calendar: TradingCalendar | None = None,
    full_history: FullHistory | None = None,
    cash_only: bool = False,
    policy_pointer: str | os.PathLike[str] | None = None,
    account: str | None = None,
    live_pointer: str | os.PathLike[str] | None = None,
    live_ledger: str | os.PathLike[str] | None = None,
    paper_holdings_file: Path | None = None,
    apply_paper_holdings: bool = False,
) -> dict[str, object]:
    """그날 목표를 만들어 파일로 두고 내용을 돌려준다. 이미 있으면 그것을 돌려준다.

    allocation(운용 시도 번호)을 주면 그 시도의 정책이나 단순한 규칙으로 포트폴리오의 비중과 현금을 정한다.
    full_history를 주면 1층에 합격한 number의 설정을 2016년부터의 모든 날로 다시 배워 쓴다.
    cash_only면 1층이 "없음"이라 종목 없이 현금 1의 목표를 낸다.
    policy_pointer(live 폴더)를 주면 그 가리키는 파일이 1층과 굴리기의 첫날, 다시 배운 정책을 정한다.
    account(paper, live)를 주면 어느 계좌의 목표인지 파일에 적는다.
    live_pointer(실전의 폴더)를 주면 그 가리키는 파일만으로 실전 계좌의 목표를 만든다. live_ledger(실전 장부의 폴더)가 꼭 있어야 한다.
    live_ledger를 주면 모의도 장부의 마지막 length 줄을 따른다.
    paper_holdings_file은 모의 보유 종목을 별도로 예측한다. apply_paper_holdings는 그 예측을 목표에도 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    @doc: knowledge/semantic/design/Experiments.md#563-1층이-없음인-날의-현금-목표
    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    if account is not None and account not in ACCOUNTS:
        raise ValueError(f"the account must be one of {', '.join(ACCOUNTS)}, got {account!r}")
    if paper_holdings_file is not None and (account == _LIVE or live_pointer is not None):
        raise ValueError("paper holdings can only be used for paper targets")
    if apply_paper_holdings and (
        account != "paper" or paper_holdings_file is None or cash_only or live_pointer is not None
    ):
        raise ValueError("applying paper holdings requires an explicit paper account, a holdings file, and a forecast")
    ledger, live, pilot = None, None, None
    if live_pointer is not None:
        if cash_only or account not in (None, _LIVE) or any(
            item is not None for item in (number, allocation, roll_start, policy_pointer, close)
        ):  # fmt: skip
            raise ValueError(
                "the live pointer alone fixes the targets of the live account; give no attempt number, allocation "
                "attempt, roll start, cash only, policy pointer, close or paper account"
            )
        if allocations is None or live_ledger is None:
            raise ValueError("the live pointer needs the allocation journal and the live ledger")
        account = _LIVE
        ledger = _read_ledger(live_ledger)
        if ledger.problem is not None:
            raise TargetsRefused(RefusalReason.NO_LEDGER, f"the live ledger cannot be read: {ledger.problem}")
        try:
            live = read_live_pointer(live_pointer)
        except PointerUnusable as unusable:
            raise TargetsRefused(RefusalReason.NO_POLICY, str(unusable)) from None
        if live.prediction is None:
            cash_only, full_history = True, None
        else:
            number, roll_start = live.prediction.attempt, live.prediction.roll_start
            if live.pilot is not None:
                pilot = _read_live_pilot(live_pointer, live)
                _require_pilot_ledger(live_ledger, live, pilot, day)
            if not live.prediction.full_history:
                full_history = None
            elif full_history is None:
                raise ValueError("the live pointer learns from the full history; give the two ledgers")
    elif account == _LIVE:
        raise ValueError("the targets of the live account are made only from its own pointer (live_pointer)")
    if cash_only and not (number is None and allocation is None and full_history is None):
        raise ValueError(
            "the targets without a first layer hold only cash; give no attempt number, allocation attempt or full history"
        )
    pointed = None
    if policy_pointer is not None:
        if cash_only or not (number is None and allocation is None and roll_start is None):
            raise ValueError(
                "the policy pointer fixes the first layer, the policy and the start of the roll; "
                "give no attempt number, allocation attempt, roll start or cash only"
            )
        if allocations is None:
            raise ValueError("the policy pointer needs the allocation journal")
        try:
            pointed = read_policy_pointer(policy_pointer, allocations, day, account)
        except PointerUnusable as unusable:
            raise TargetsRefused(RefusalReason.NO_POLICY, str(unusable)) from None
        number, roll_start = pointed.attempt, pointed.roll_start
    roll_start = roll_start or DEFAULT_ROLL_START
    if full_history is not None and number is None:
        raise ValueError("the full history needs the number of the accepted attempt")
    _require_own_folder(book, day, account or _UNNAMED)
    saved = book.read(day)
    if saved is not None:
        if apply_paper_holdings != (saved["format_version"] == _HOLDINGS_FORMAT_VERSION):
            raise ValueError(f"the saved targets of {day} were made with a different paper holdings mode")
        missing = [name for name in ("attempt", "settings_id", "close_day", "chosen_by") if name not in saved]
        if missing:
            raise ValueError(
                f"the targets of {day} do not say how they were made (no {', '.join(missing)}); "
                f"move {book.path(day)} away to make them again"
            )
        if live is not None and saved.get("pointer") != live.to_document():
            raise ValueError(
                f"the targets of {day} were made with another live pointer; "
                f"move {book.path(day)} away to make them again"
            )
        if pilot is not None:
            assert live is not None
            require_pilot_target(live, pilot, saved)
        if not cash_only and saved["chosen_by"] == NO_LAYER1:
            # 그대로 돌려주면 "없음"을 푼 날에 보유를 모두 파는 목표가 성공으로 보인다.
            raise ValueError(
                f"the targets of {day} hold only cash (made with no first layer), but cash only was not asked for; "
                f"move {book.path(day)} away to make them again"
            )
        wanted = {
            "attempt": number,
            "settings_id": settings.id,
            "close_day": None if close is None else close.isoformat(),
        }
        for name, value in wanted.items():
            if value is not None and saved[name] != value:
                raise ValueError(
                    f"the targets of {day} were made with {name} {saved[name]}, not {value}; "
                    f"move {book.path(day)} away to make them again"
                )
        made = saved.get("allocation") or {}
        if pointed is not None:
            _require_made_with(pointed, made, day, book)
        made_with = "of a policy pointer" if made.get("source") == _DEPLOYED else made.get("trial")
        if allocation is not None and made_with != allocation:
            raise ValueError(
                f"the targets of {day} were made with allocation attempt {made_with}, not {allocation}; "
                f"move {book.path(day)} away to make them again"
            )
        if full_history is not None and "full_history" not in saved:
            raise ValueError(
                f"the targets of {day} were made without the full history; "
                f"move {book.path(day)} away to make them again"
            )
        if cash_only and saved["chosen_by"] != NO_LAYER1:
            raise ValueError(
                f"the targets of {day} were made with attempt {saved['attempt']}, not with cash only; "
                f"move {book.path(day)} away to make them again"
            )
        return saved
    named: dict[str, object] = {} if account is None else {"account": account}
    if live is not None:
        named["pointer"] = live.to_document()
    elif live_ledger is not None:
        # 실전의 탈로 모의가 멈추지 않는다. 모르면 적고 앞 목표의 길이를 잇는다.
        ledger = _read_ledger(live_ledger)
        if ledger.problem is not None:
            named["ledger"] = "unknown"
    if cash_only:
        close_day = _calendar_close(day, list(index_days(day)), close, calendar)
        document = _cash_document(
            day, close_day, settings, _created(clock)
        )
        if paper_holdings_file is not None:
            document["held_predictions"] = _HeldStocks(close_day, "model_disabled").report(None)
        document |= named
        book.write(day, document)
        return document
    policy = None
    if live is not None:
        assert live_pointer is not None and allocations is not None
        if pilot is None:
            chosen, policy = choose_live(
                live_pointer, live, day, journal=journal, allocations=allocations, settings=settings
            )
        else:
            chosen, policy = _choose_live_pilot(live, pilot, day, settings)
    else:
        chosen = choose_attempt(journal, settings, day, number, allows_early_data=full_history is not None)
    if pointed is not None:
        chosen = _pointed_attempt(chosen, pointed)
    lengths = None
    if full_history is not None:
        lengths = _open_lengths(full_history, chosen, settings, book)
        if ledger is not None and not lengths.record.is_reverted:
            reverted_by = _reverted_by(ledger, book, day, chosen.attempt.experiment_id)
            lengths = replace(lengths, reverted_by=reverted_by)
    if pointed is not None:
        assert allocations is not None
        policy = _explored(_pointed_policy(pointed), allocations)
        _require_after_holdout(chosen.attempt, roll_start, warm_start_for=day if pointed.holdout_warm_start else None)
    if allocation is not None:
        if allocations is None:
            raise ValueError("an allocation attempt needs the allocation journal")
        policy = _explored(choose_policy(allocations, allocation, journal=journal, allows_equal_weight=True), allocations)
        _require_after_holdout(chosen.attempt, roll_start)
    if apply_paper_holdings and policy is None:
        raise TargetsRefused(RefusalReason.NO_POLICY, "applying paper holdings requires a layer 3 allocation")
    # 시세는 새 프로세스에서 연다. 여기서는 KOSPI 종가로 결정하는 날만 정한다.
    close_day = _calendar_close(day, list(index_days(day)), close, calendar)
    holdings = None if paper_holdings_file is None else _read_held_stocks(paper_holdings_file, close_day)
    if apply_paper_holdings and (holdings is None or holdings.status != "ok"):
        status = "unavailable" if holdings is None else holdings.status
        raise TargetsRefused(RefusalReason.NO_INPUTS, f"paper holdings for {close_day} are {status}")
    if policy is None:
        work = partial(
            _make_in_process,
            load_data,
            day,
            close_day,
            experiment_to_json(chosen.experiment),
            settings.to_json(),
            lengths,
            holdings,
        )
    else:
        if pilot is None:
            trial_count = journal.count()
        else:
            candidate = pilot.manifest["candidate"]
            trial_count, retrain_days, models_dir = candidate["prediction_trial_count"], candidate["retrain_days"], None
        work = partial(
            _allocate_in_process,
            load_data,
            day,
            close_day,
            experiment_to_json(chosen.experiment),
            settings.to_json(),
            json.dumps(policy.setting.to_document()),
            None if policy.files is None else dict(policy.files),
            experiment_id=chosen.attempt.experiment_id,
            roll_start=roll_start,
            retrain_days=retrain_days,
            trial_count=trial_count,
            models_dir=None if models_dir is None else str(models_dir),
            lengths=lengths,
            holdings=holdings,
            apply_paper_holdings=apply_paper_holdings,
        )
    outcome = _run_process(work)
    if isinstance(outcome, TargetsRefused):
        raise outcome
    if not isinstance(outcome, dict):
        raise TargetsRefused(RefusalReason.FAILED, str(getattr(outcome, "error", outcome)))
    if policy is not None:
        explored = _save_days(book, outcome)
        outcome = {
            **outcome,
            "allocation": {
                "trial": policy.trial,
                "rule": policy.setting.rule,
                "fold": policy.fold,
                "fingerprint": policy.fingerprint,
                "learned_on": None if policy.learned_on is None else dict(policy.learned_on),
                "rule_setting": _rule_setting(policy),
                "choices": policy.setting.choices(),
                **({} if policy.setting.trial is None else {"choices_without_trial": policy.setting.without_trial().choices()}),
                **outcome["allocation"],
                **explored,
                **({"holdout_warm_start": True} if pointed is not None and pointed.holdout_warm_start else {}),
                **({} if policy.deployed is None else {"source": _DEPLOYED, "deployed": dict(policy.deployed)}),
                **({} if pilot is None else {"source": "soft_pilot", "soft_live_evidence": pilot.id}),
            },
        }
    if lengths is not None:
        outcome = _save_lengths(book, day, chosen, lengths, outcome)
    document = _document(day, chosen, settings, outcome, _created(clock)) | named
    if pilot is not None:
        assert live is not None
        _require_pilot_ledger(live_ledger, live, pilot, day)
        require_pilot_target(live, pilot, document)
    book.write(day, document)
    return document


def _require_own_folder(book: TargetsBook, day: date, account: str) -> None:
    """목표 폴더에 다른 계좌의 목표가 하루라도 있으면 ValueError. 읽을 수 없는 파일은 실전만 거절한다."""
    for path in sorted(book._files(), key=lambda path: path != book.path(day)):
        try:
            owner = json.loads(path.read_text(encoding="utf-8")).get("account", _UNNAMED)
        except (AttributeError, OSError, RecursionError, ValueError) as error:
            if account == _LIVE:
                raise ValueError(f"cannot tell which account the targets in {path} are for: {error!r}; move it away") from None
            continue
        if owner != account:
            raise ValueError(
                f"the targets of {path.stem} are for the account {owner}, not {account}; "
                f"each account needs its own targets folder"
            )


def _require_made_with(pointed: PointedPolicy, made: Mapping[str, object], day: date, book: TargetsBook) -> None:
    """그날 파일이 지금 가리키는 정책과 굴리기의 첫날로 만든 것이 아니면 ValueError. 1층의 번호는 부른 쪽이 본다."""
    wanted = {"source": _DEPLOYED, "fingerprint": pointed.fingerprint, "roll_start": pointed.roll_start.isoformat()}
    if made.get("holdout_warm_start", False) != pointed.holdout_warm_start:
        raise ValueError(f"the targets of {day} were made with a different holdout warm start mode")
    for name, value in wanted.items():
        if made.get(name) != value:
            raise ValueError(
                f"the targets of {day} were made with {name} {made.get(name)}, but the policy pointer has {value}; "
                f"move {book.path(day)} away to make them again"
            )


def choose_live(
    folder: str | os.PathLike[str],
    pointer: LivePointer,
    day: date,
    *,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
    settings: ResearchSettings,
) -> tuple[ChosenAttempt, ChosenPolicy]:
    """실전의 가리키는 파일이 정한 1층의 시도와 3층의 정책. 서로 맞지 않거나 쓸 수 없으면 TargetsRefused, 현금이면 ValueError.

    모의의 탐색 자리는 따르지 않는다. 모든 날로 다시 배울 자격은 부르는 쪽이 본다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    first = pointer.prediction
    if first is None:
        raise ValueError("the live pointer holds only cash")
    if pointer.kind is PointerKind.PILOT:
        return _choose_live_pilot(pointer, _read_live_pilot(folder, pointer), day, settings)
    chosen = choose_attempt(journal, settings, day, first.attempt, allows_early_data=first.full_history)
    chosen = _pointed_attempt(chosen, first)
    if pointer.kind is PointerKind.POLICY:
        try:
            found = read_live_policy(folder, pointer, allocations, day)
        except PointerUnusable as unusable:
            raise TargetsRefused(RefusalReason.NO_POLICY, str(unusable)) from None
        policy = ChosenPolicy(
            trial=found.trial,
            setting=found.deployed.setting,
            files=found.deployed.files,
            fingerprint=policy_fingerprint(found.deployed.files),
            learned_on=_learned_on(first),
            deployed=found.shown,
        )
    else:
        assert pointer.rule is not None
        policy = choose_policy(allocations, pointer.rule.allocation_trial, journal=journal, allows_equal_weight=True)
        if (policy.setting.rule, policy.setting.id) != (pointer.rule.name, pointer.rule.setting_id):
            raise TargetsRefused(
                RefusalReason.NO_POLICY,
                f"allocation attempt {policy.trial} has another rule or setting than the live pointer says",
            )
    if policy.setting.trial is not None:
        raise TargetsRefused(
            RefusalReason.NO_POLICY,
            f"the setting holds the candidate {policy.setting.trial} that is still on trial in the paper account",
        )
    _require_after_holdout(chosen.attempt, first.roll_start)
    return chosen, policy


def _read_live_pilot(folder: str | os.PathLike[str], pointer: LivePointer) -> SoftLiveEvidence:
    try:
        return read_live_pilot(folder, pointer)
    except PointerUnusable as unusable:
        raise TargetsRefused(RefusalReason.NO_POLICY, str(unusable)) from None


def _choose_live_pilot(
    pointer: LivePointer, evidence: SoftLiveEvidence, day: date, settings: ResearchSettings,
) -> tuple[ChosenAttempt, ChosenPolicy]:
    first = pointer.prediction
    assert first is not None
    candidate = evidence.manifest["candidate"]
    if day <= date.fromisoformat(evidence.manifest["sessions"][-1]["day"]):
        raise TargetsRefused(RefusalReason.NO_POLICY, "the live pilot starts after its last paper session")
    chosen = choose_attempt(ExperimentJournal(evidence.folder / "journal"), settings, day, first.attempt)
    chosen = _pointed_attempt(chosen, first)
    _require_after_holdout(chosen.attempt, first.roll_start)
    return chosen, ChosenPolicy(
        trial=candidate["trial"], setting=AllocationSetting.from_document(candidate["setting"]),
        fold=candidate["fold"], files=evidence.policy, fingerprint=candidate["policy_fingerprint"],
        learned_on=_learned_on(first),
    )


def _require_pilot_ledger(
    folder: str | os.PathLike[str], pointer: LivePointer, evidence: SoftLiveEvidence, day: date,
) -> None:
    from roboframework.trading.live_ledger import LiveLedgerError, read_ledger

    try:
        current = read_ledger(Path(folder)).current
    except (LiveLedgerError, OSError, ValueError) as error:
        raise TargetsRefused(RefusalReason.NO_LEDGER, f"the live pilot ledger cannot be read: {error}") from None
    first = pointer.prediction
    assert first is not None
    if (
        current is None or current.bundle is None or current.first_day > day
        or current.pilot != evidence.manifest["pilot"] or not current.is_pointer(pointer.to_document())
        or (current.bundle.experiment_id, current.bundle.rule, current.bundle.trial)
        != (first.experiment_id, "grpo", evidence.manifest["candidate"]["trial"])
    ):
        raise TargetsRefused(RefusalReason.NO_LEDGER, "the live pilot has no matching entered ledger change")


@dataclass(frozen=True, slots=True, kw_only=True)
class _Ledger:
    """실전 장부에서 읽은 마지막 length 줄(1층의 실험과 쓰이는 첫날). 읽지 못했으면 problem이 있다."""

    experiment_id: str | None = None
    first_day: date | None = None
    problem: str | None = None


def _read_ledger(folder: str | os.PathLike[str]) -> _Ledger:
    try:
        # trading도 이 패키지를 함수 안에서 가져온다. 장부를 준 때만 가져와 서로 물리지 않게 한다.
        from roboframework.trading.live_ledger import read_ledger

        line = read_ledger(Path(folder)).tested_length
    except Exception as error:  # noqa: BLE001 - 무엇이 틀렸든 모름이다. 실전은 쉬고 모의는 잇는다
        return _Ledger(problem=_describe(error))
    return _Ledger() if line is None else _Ledger(experiment_id=line.experiment_id, first_day=line.first_day)


def _reverted_by(ledger: _Ledger, book: TargetsBook, day: date, experiment_id: str) -> str | None:
    """장부의 줄이나 이 1층으로 낸 앞 목표가 시험한 길이를 쓰게 하면 그 이름. 긴 길이로 돌아가는 길은 없다."""
    if ledger.experiment_id == experiment_id and ledger.first_day is not None and ledger.first_day <= day:
        return "ledger"
    for path in reversed(book._files()):
        if path.stem >= day.isoformat():
            continue
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
            if before["experiment_id"] != experiment_id:
                continue
            used = before["full_history"]["used"]
        except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
            continue
        return "previous_targets" if used == "tested" else None
    return None


def _learned_on(first: PointedPolicy | LivePrediction) -> dict[str, object]:
    return {"attempt": first.attempt, "experiment_id": first.experiment_id, "settings_id": first.settings_id}


def _pointed_attempt(chosen: ChosenAttempt, pointed: PointedPolicy | LivePrediction) -> ChosenAttempt:
    """굳힌 번호의 시도가 가리키는 파일이 적은 실험과 연구 설정의 것인지 본다."""
    if (chosen.attempt.experiment_id, chosen.attempt.settings_id) != (pointed.experiment_id, pointed.settings_id):
        raise TargetsRefused(
            RefusalReason.NO_ATTEMPT,
            f"attempt {pointed.attempt} is another experiment or has other research settings than the policy pointer says",
        )
    return replace(chosen, chosen_by=_BY_POINTER)


def _pointed_policy(pointed: PointedPolicy) -> ChosenPolicy:
    return ChosenPolicy(
        trial=pointed.trial,
        setting=pointed.setting,
        files=pointed.files,
        fingerprint=pointed.fingerprint,
        learned_on=_learned_on(pointed),
        deployed=pointed.shown,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Lengths:
    """새 프로세스에 넘기는, 모든 날로 다시 배울 때의 것: 긴 시세를 여는 함수, 배우기 시작하는 날, 지금까지의 기록.

    reverted_by는 기록 말고 시험한 길이로 돌아가게 한 것의 이름이다.
    """

    load_data: LoadQuotes
    first_day: date
    record: LengthRecord
    reverted_by: str | None = None


def _open_lengths(
    full: FullHistory, chosen: ChosenAttempt, settings: ResearchSettings, book: TargetsBook
) -> _Lengths:
    """1층의 자격을 보고 두 길이의 기록을 읽는다. 어느 쪽이든 모르면 목표를 내지 않는다."""
    try:
        require_eligible(full, chosen.experiment, settings)
    except (OSError, StorageError, ValueError) as error:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, str(error)) from None
    try:
        # 읽지 못하면 이미 시험한 길이로 돌아갔는지 알 수 없다.
        record = LengthBook(book.directory).read(chosen.experiment.id)
    except (OSError, ValueError) as error:
        raise TargetsRefused(RefusalReason.FAILED, str(error)) from None
    return _Lengths(load_data=full.load_data, first_day=full.first_day, record=record)


def _with_lengths(
    data: DailyMarketData,
    close_day: date,
    settings: ResearchSettings,
    lengths: _Lengths | None,
    make: Callable[[TrainingHistory | None], tuple[dict[str, object], PredictionTable]],
) -> dict[str, object]:
    """make로 목표를 만든다. lengths가 있으면 긴 모델로 만들고, 견주는 동안 시험한 길이의 목표도 함께 적는다."""
    if lengths is None:
        return make(None)[0]
    record, problems = lengths.record, []
    if lengths.reverted_by is None:
        try:
            record = run_due_checks(data, record, settings)
        except Exception as error:  # noqa: BLE001 - 견줌은 기록이라, 실패해도 그날의 목표는 낸다. 다음 날 다시 한다
            problems.append(_describe(error))
    early = tested = None
    is_reverted = record.is_reverted or lengths.reverted_by is not None
    if is_reverted:
        parts, _ = make(None)
    else:
        history = _open_quotes(lengths.load_data, close_day)
        early = getattr(history, "early_data", None)
        # 한 번 감싼 시세를 함께 써, 구간마다 다시 읽지 않는다.
        history = PastMarketData(history, close_day)
        parts, table = make(TrainingHistory(data=history, first_day=lengths.first_day))
        if record.is_comparing:
            try:
                other, other_table = make(None)
                tested = {"target": other["target"], "rank_correlation": last_rank_correlation(table, other_table)}
            except Exception as error:  # noqa: BLE001 - 견줄 목표를 못 내도 매매할 목표는 낸다
                problems.append(_describe(error))
    return parts | {
        "full_history": {
            "used": "tested" if is_reverted else "full",
            **({} if lengths.reverted_by is None else {"reverted_by": lengths.reverted_by}),
            "first_day": lengths.first_day.isoformat(),
            "early_data": None if early is None else early.to_document(),
            "compared_days": len(compared_days(record, data.trading_days())),
            "checks": [check.to_document() for check in record.checks],
            "tested": tested,
            "problem": "; ".join(problems) or None,
        }
    }


def _save_lengths(
    book: TargetsBook, day: date, chosen: ChosenAttempt, lengths: _Lengths, outcome: dict[str, object]
) -> dict[str, object]:
    """그날의 두 목표와 새로 끝낸 견줌을 기록에 더한다. 쓰지 못해도 목표를 막지 않고 까닭만 적는다."""
    found: dict = outcome["full_history"]  # type: ignore[assignment]
    record = lengths.record.with_checks(found["checks"])
    if found["tested"] is not None:
        pair = (read_target(outcome["target"]), read_target(found["tested"]["target"]))  # type: ignore[arg-type]
        record = replace(record, days={**record.days, day: pair})
    if record == lengths.record:
        return outcome
    try:
        LengthBook(book.directory).write(chosen.experiment.id, record)
    except (OSError, ValueError) as error:
        problem = "; ".join(item for item in (found["problem"], _describe(error)) if item)
        return outcome | {"full_history": {**found, "problem": problem}}
    return outcome


def _save_days(book: TargetsBook, outcome: dict[str, object]) -> dict[str, object]:
    """두 계좌의 날들을 목표 폴더에 쓰고 목표 파일의 exploration 칸을 만든다. 후보가 없으면 빈 값이다.

    두 계좌의 수익은 목표 파일에 적지 않는다. 쓰지 못해도 목표를 막지 않고 까닭만 적는다. 날들은 날마다 들어온 날부터
    새로 셈하므로 다음 날 다시 다 찬다.
    """
    found = outcome.pop("exploration", None)
    if not isinstance(found, dict):
        return {}
    accounts, problem = found.pop("accounts"), found.pop("problem")
    if accounts is not None:
        try:
            AccountDaysBook(book.directory).write(AccountDays.from_document(accounts))
        except (OSError, ValueError) as error:
            problem = _describe(error)
    return {"exploration": {**found, "days_saved": problem is None, "days_problem": problem}}


def _rule_setting(policy: ChosenPolicy) -> dict[str, object]:
    """3층의 규칙이나 정책의 설정. 운용 시도의 번호가 달라도 설정이 같으면 같은 값이다."""
    setting, learned = policy.setting, policy.learned_on
    return {
        "rule": setting.rule,
        "values": dict(setting.values),
        "rebalance_days": setting.rebalance_days,
        "settings_days": setting.settings_days,
        "setting_id": None if learned is None else policy.base_id,
        "predictions": None if learned is None else learned["experiment_id"],
    }


def _explored(policy: ChosenPolicy, allocations: ExperimentJournal) -> ChosenPolicy:
    """탐색 자리의 장부가 있으면 그 지금 설정으로 바꾼다. 없으면 배포된 시도의 설정 그대로다."""
    try:
        slot = ExplorationBook(allocations.directory).read()
    except (OSError, ValueError) as error:
        raise TargetsRefused(RefusalReason.NO_POLICY, f"the exploration slot cannot be read: {error}") from None
    # 줄에 서 있기만 하면 매일의 목표는 장부와 관계없다.
    if slot is None or slot.running == slot.base:
        return policy
    if slot.base != policy.setting:
        raise TargetsRefused(
            RefusalReason.NO_POLICY,
            f"the exploration slot was made for another setting than allocation attempt {policy.trial}",
        )
    return replace(policy, setting=slot.running)


def _require_after_holdout(attempt: Attempt, roll_start: date, *, warm_start_for: date | None = None) -> None:
    """예열을 승인한 모의 정책은 홀드아웃 뒤의 주문일이나 평가일을 위해 홀드아웃의 이력을 쓸 수 있다."""
    try:
        split = attempt.result["split"]
        end = date.fromisoformat(split["holdout_end"])
    except (KeyError, TypeError, ValueError):
        raise TargetsRefused(
            RefusalReason.NO_INPUTS, f"attempt {attempt.number} has no holdout boundary to roll after"
        ) from None
    if roll_start > end:
        return
    if warm_start_for is not None and warm_start_for > end:
        try:
            start = date.fromisoformat(split["holdout_start"])
        except (KeyError, TypeError, ValueError):
            raise TargetsRefused(
                RefusalReason.NO_INPUTS, f"attempt {attempt.number} has no holdout start for operational history"
            ) from None
        if start <= roll_start:
            return
    raise TargetsRefused(
        RefusalReason.NO_INPUTS,
        f"the roll starts on {roll_start}, inside the holdout of attempt {attempt.number} "
        f"that ends on {end}",
    )


def _calendar_close(
    day: date, index_days: Sequence[date], close: date | None, calendar: TradingCalendar | None
) -> date:
    """KOSPI 종가와 거래일 달력으로 결정하는 날을 정한다. 시세는 아직 보지 않는다."""
    before = sorted(item for item in index_days if item < day)
    found = close or (before[-1] if before else None)
    # 시세의 거래일을 결정하는 날 하나로 두어 달력만 검사한다.
    return find_close_day(day, index_days, [found] if found else [], close, calendar=calendar)


@dataclass(frozen=True, slots=True)
class _HeldStocks:
    close_day: date
    status: str
    as_of: datetime | None = None
    stocks: tuple[Instrument, ...] = ()

    def report(self, forecast: PredictedDay | None) -> dict[str, object]:
        scores = {} if forecast is None else forecast.predictions
        status = "forecast_failed" if self.stocks and forecast is None else self.status
        missing = "supplemental_prediction_error" if status == "forecast_failed" else "no_close_or_features"
        return {
            "status": status,
            "close_day": self.close_day.isoformat(),
            "as_of": None if self.as_of is None else self.as_of.isoformat(),
            "universe": "base_plus_held",
            "stocks": [
                {"symbol": item.symbol, "status": "predicted", "prediction": scores[item]}
                if item in scores else {"symbol": item.symbol, "status": "unavailable", "reason": missing}
                for item in self.stocks
            ],
        }


def _read_held_stocks(path: Path, close_day: date) -> _HeldStocks:
    from roboframework.trading.paper_holdings import read_paper_holdings

    try:
        snapshot = read_paper_holdings(path)
    except (OSError, ValueError):
        return _HeldStocks(close_day, "invalid")
    if snapshot is None:
        return _HeldStocks(close_day, "unavailable")
    if snapshot.as_of.astimezone(Market.KR.timezone).date() != close_day:
        return _HeldStocks(close_day, "stale", as_of=snapshot.as_of)
    instruments = tuple(
        Instrument(market=Market.KR, asset_class=AssetClass.STOCK, symbol=symbol)
        for symbol in snapshot.stocks
    )
    return _HeldStocks(close_day, "ok", snapshot.as_of, instruments)


def _make_in_process(
    load_data: LoadQuotes,
    day: date,
    close_day: date,
    experiment: str,
    settings: str,
    lengths: _Lengths | None = None,
    holdings: _HeldStocks | None = None,
) -> dict[str, object] | TargetsRefused:
    """시세를 열어 그날 원주가가 있는지 보고 목표를 낸다. 읽기 전용 매핑은 넘길 수 없어 글로 바꾼다."""
    try:
        data = _open_quotes(load_data, close_day)
        find_close_day(day, [close_day], data.trading_days(), close_day)
        check_adjusted_coverage(data, close_day)
        research = ResearchSettings.from_json(settings)

        def make(history: TrainingHistory | None) -> tuple[dict[str, object], PredictionTable]:
            found = make_live_targets(
                data=data,
                close_day=close_day,
                experiment=experiment_from_json(experiment),
                settings=research,
                history=history,
                held_stocks=() if holdings is None else holdings.stocks,
            )
            parts = _live_parts(found)
            if holdings is not None:
                parts["held_predictions"] = holdings.report(found.held_predictions)
            return parts, found.predictions

        return _with_lengths(data, close_day, research, lengths, make)
    except TargetsRefused as refused:
        return refused


def _allocate_in_process(
    load_data: LoadQuotes,
    day: date,
    close_day: date,
    experiment: str,
    settings: str,
    setting: str,
    files: dict[str, bytes] | None,
    *,
    experiment_id: str,
    roll_start: date,
    retrain_days: int,
    trial_count: int,
    models_dir: str | None,
    lengths: _Lengths | None = None,
    holdings: _HeldStocks | None = None,
    apply_paper_holdings: bool = False,
) -> dict[str, object] | TargetsRefused:
    """정책을 읽고 시세를 열어 굴린 뒤 그날의 목표를 글로 낸다. 정책이나 입력이 없으면 거부를 돌려준다."""
    chosen = AllocationSetting.from_document(json.loads(setting))
    try:
        rule = chosen.build_rule() if files is None else load_policy(files, chosen)
    except PolicyUnusable as unusable:
        return TargetsRefused(RefusalReason.NO_POLICY, str(unusable))
    try:
        data = _open_quotes(load_data, close_day)
        find_close_day(day, [close_day], data.trading_days(), close_day)
        check_adjusted_coverage(data, close_day)
        research = ResearchSettings.from_json(settings)

        def make(history: TrainingHistory | None) -> tuple[dict[str, object], PredictionTable]:
            found = allocation_parts(
                data=data,
                close_day=close_day,
                experiment=experiment_from_json(experiment),
                experiment_id=experiment_id,
                settings=research,
                setting=chosen,
                rule=rule,
                roll_start=roll_start,
                retrain_days=retrain_days,
                trial_count=trial_count,
                models_dir=models_dir,
                history=history,
                held_stocks=() if holdings is None else holdings.stocks,
                apply_held_stocks=apply_paper_holdings,
            )
            review = frozenset()
            if apply_paper_holdings:
                assert holdings is not None
                scores = {} if found.held_predictions is None else found.held_predictions.predictions
                review = frozenset(item for item in holdings.stocks if item not in scores)
            parts = _allocation_parts(found, chosen, review=review)
            if holdings is not None:
                parts["held_predictions"] = holdings.report(found.held_predictions)
                if apply_paper_holdings:
                    parts["format_version"] = _HOLDINGS_FORMAT_VERSION
                    parts["holdings_review"] = {
                        "known": [item.symbol for item in holdings.stocks],
                        "review": sorted(item.symbol for item in review),
                    }
            return parts, found.predictions

        return _with_lengths(data, close_day, research, lengths, make)
    except TargetsRefused as refused:
        return refused
    except InputsUnavailable as missing:
        return TargetsRefused(RefusalReason.NO_INPUTS, str(missing))


def _allocation_parts(
    found: LiveAllocation, setting: AllocationSetting, *, review: frozenset[Instrument] = frozenset()
) -> dict[str, object]:
    result = found.day
    decision = result.last_decision.decision
    parts = {
        "close_day": found.close_day.isoformat(),
        "target": _weights(_floored(result.target, excluded=review)),
        "tranches": [
            {
                "portfolio": name,
                "choice_day": choice.isoformat(),
                "chooses_today": chooses,
                **_weights(target),
            }
            for name in sorted(result.tranches)
            for choice, (target, chooses) in zip(found.choice_days[name], result.tranches[name], strict=True)
        ],
        "predictions": _predictions(found.predictions),
        "allocation": {
            "roll_start": found.roll_start.isoformat(),
            "first_decision_day": result.first_decision_day.isoformat(),
            "retrain_days": found.retrain_days,
            "rebalances_today": result.decided,
            "last_rebalance_day": result.last_decision.day.isoformat(),
            "weights": {name: _plain(value) for name, value in sorted(result.weights.items())},
            "cash": _plain(result.cash_weight),
            "policy_weights": {name: _plain(value) for name, value in sorted(decision.weights.items())},
            "policy_cash": _plain(decision.cash),
            "settings": {name: dict(values) for name, values in sorted(result.settings.items())},
            "backtest_trades": result.trades,
            "trial_count": found.trial_count,
            "missing_inputs": list(found.missing_inputs),
        },
    }
    if setting.trial is not None and setting.exploration is not None:
        parts["exploration"] = {
            "trial": setting.trial,
            "entered_on": setting.exploration.entered_on.isoformat(),  # type: ignore[union-attr]
            "accounts": None if found.accounts is None else found.accounts.to_document(),
            "problem": found.accounts_problem,
        }
    return parts


def _floored(target: TargetWeights, *, excluded: frozenset[Instrument] = frozenset()) -> TargetWeights:
    """비중의 10⁻¹²보다 작은 자리를 버리고 남은 것을 원화 현금에 둔다(make_live_targets와 같은 자리)."""
    weights = {
        item: weight.quantize(_STEP, rounding=ROUND_FLOOR)
        for item, weight in target.weights.items()
        if item not in excluded
    }
    weights = {item: weight for item, weight in weights.items() if weight > 0}
    return TargetWeights(
        as_of=target.as_of,
        weights=weights,
        cash={Currency.KRW: 1 - sum(weights.values(), Decimal(0))},
    )


def _run_process(work: Callable[[], object]) -> object:
    """새 프로세스에서 일을 하고 결과나 오류를 받는다."""
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_work, args=(sender, work))
    try:
        process.start()
        sender.close()
        try:
            outcome = receiver.recv()
        except EOFError:
            process.join()
            raise TargetsRefused(
                RefusalReason.FAILED,
                f"the process ended without a result, exit code {process.exitcode}",
            ) from None
        process.join()
        return outcome
    except KeyboardInterrupt:
        process.terminate()
        raise
    except TargetsRefused:
        raise
    except Exception as problem:
        raise TargetsRefused(RefusalReason.FAILED, _describe(problem)) from problem
    finally:
        receiver.close()


def _top_attempt(
    journal: ExperimentJournal, settings: ResearchSettings, day: date
) -> tuple[Attempt, str]:
    moment = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
    quarter = quarter_at(moment)
    quarters = sorted(
        {
            attempt.quarter
            for attempt in journal.attempts()
            if attempt.settings_id == settings.id and attempt.quarter <= quarter
        },
        reverse=True,
    )
    for found in quarters:
        ranked = journal.ranking(settings.id, found).attempts
        if ranked:
            return ranked[0], found
    raise TargetsRefused(
        RefusalReason.NO_ATTEMPT,
        f"no attempt is ranked for the research settings {settings.id[:12]} up to {quarter}",
    )


def _numbered_attempt(
    journal: ExperimentJournal, settings: ResearchSettings, number: int, allows_early_data: bool
) -> Attempt:
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError(f"number must be int, got {type(number).__name__}")
    if number not in {attempt.number for attempt in journal.attempts()}:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, f"no attempt with the number {number}")
    attempt = journal.read(number)
    if attempt.status is not AttemptStatus.SUCCEEDED:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, f"attempt {number} did not succeed")
    if attempt.settings_id != settings.id:
        raise TargetsRefused(
            RefusalReason.NO_ATTEMPT, f"attempt {number} was run with other research settings"
        )
    if attempt.early_data is not None and not allows_early_data:
        raise TargetsRefused(RefusalReason.NO_ATTEMPT, early_data_message(attempt, "for the day's targets"))
    return attempt


def _created(clock: Callable[[], datetime] | None) -> datetime:
    return require_aware((clock or (lambda: datetime.now(UTC)))(), "clock")


def _cash_document(day: date, close_day: date, settings: ResearchSettings, created_at: datetime) -> dict[str, object]:
    """1층이 "없음"인 날의 목표 파일. 다른 목표와 같은 키이고 종목 없이 현금 1이다."""
    return {
        "format": _FORMAT, "format_version": _FORMAT_VERSION, "day": day.isoformat(), "attempt": None,
        "experiment_id": None, "settings_id": settings.id, "chosen_by": NO_LAYER1, "ranking_quarter": None,
        "created_at": created_at.astimezone(UTC).isoformat(), "close_day": close_day.isoformat(),
        "target": {"weights": [], "cash": "1"}, "tranches": [],
        "predictions": {"prediction_name": None, "days": {}},
    }  # fmt: skip


def _document(
    day: date,
    chosen: ChosenAttempt,
    settings: ResearchSettings,
    parts: Mapping[str, object],
    created_at: datetime,
) -> dict[str, object]:
    return {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "day": day.isoformat(),
        "attempt": chosen.attempt.number,
        "experiment_id": chosen.attempt.experiment_id,
        "settings_id": settings.id,
        "chosen_by": chosen.chosen_by,
        "ranking_quarter": chosen.ranking_quarter,
        "created_at": created_at.astimezone(UTC).isoformat(),
        **parts,
    }


def _live_parts(targets: LiveTargets) -> dict[str, object]:
    return {
        "close_day": targets.close_day.isoformat(),
        "target": _weights(targets.target),
        "tranches": [
            {
                "choice_day": item.choice_day.isoformat(),
                "chooses_today": item.chooses_today,
                **_weights(item.target),
            }
            for item in targets.tranches
        ],
        "predictions": _predictions(targets.predictions),
    }


def _predictions(table: PredictionTable) -> dict[str, object]:
    return {
        "prediction_name": table.prediction_name,
        "days": {
            choice.isoformat(): [
                {**_instrument(item), "prediction": value}
                for item, value in sorted(table.on(choice).items(), key=lambda pair: pair[0].symbol)
            ]
            for choice in table.days
        },
    }


def _weights(target: TargetWeights) -> dict[str, object]:
    return {
        "weights": [
            {**_instrument(item), "weight": _plain(weight)}
            for item, weight in sorted(target.weights.items(), key=lambda pair: pair[0].symbol)
            if weight > 0
        ],
        "cash": _plain(sum(target.cash.values(), Decimal(0))),
    }


def _instrument(item: Instrument) -> dict[str, str]:
    return {"market": item.market.value, "asset_class": item.asset_class.value, "symbol": item.symbol}


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"
