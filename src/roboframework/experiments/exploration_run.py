"""탐색 자리의 일: 통과한 전략을 줄에 세우고, 사람이 들이고, 판단을 정하고, 거둔다.

@doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
"""

import json
import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.backtest import DailyMarketData, PastMarketData, ResearchSettings
from roboframework.backtest.gate_measure import excess_mean, measure_strategies
from roboframework.backtest.metrics import excess_correlation
from roboframework.backtest.strategy_comparison import make_portfolio_strategies
from roboframework.market import Market
from roboframework.models import experiment_from_json
from roboframework.models.exploration_slot import LOOKBACK_DAYS

from .acceptance import PORTFOLIO_CRITERIA, AcceptanceCriteria
from .allocation import AllocationSetting, is_allocation_document
from .choosing import DEFAULT_REFERENCE
from .confirmation import ConfirmationLedger, PortfolioConfirmationAttempt
from .exploration import MAX_PORTFOLIOS, PortfolioLine
from .exploration_slot import (
    AccountDaysBook,
    ExplorationBook,
    ExplorationSlot,
    QueuedPortfolio,
    leaving_portfolio,
)
from .journal import AttemptStatus, ExperimentJournal
from .portfolio_choice import PortfolioChoice
from .trading_days import CalendarUnknown, MarketHolidays

# 2층의 잠근 시험과 비용 견딤을 재는 명령이 생기기 전에 줄에 선 후보의 표시.
# @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
BEFORE_LOCKED_TEST = "관문 4·5 전"
_TARGETS_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")


def open_slot(allocations: ExperimentJournal, number: int) -> ExplorationSlot:
    """운용 시도 number로 매일의 목표를 낼 때의 탐색 자리. 장부가 없으면 빈 자리다.

    줄에 서 있기만 하면 다른 운용 시도로 바꿔도 줄을 그대로 옮긴다. 시험 중이거나 남긴 것이 있으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    base = _base_setting(allocations, number)
    slot = ExplorationBook(allocations.directory).read()
    if slot is None:
        return ExplorationSlot(base=base, running=base)
    if slot.base == base:
        return slot
    if slot.running == slot.base:
        return replace(slot, base=base, running=base)
    raise ValueError(f"the exploration slot was made for another setting than allocation attempt {number}")


def used_names(slot: ExplorationSlot) -> list[str]:
    """줄에 있거나 한 번이라도 줄에 섰거나 자리에 있던 이름. 새 후보가 다시 쓰지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    return sorted({*(item.name for item in slot.queue), *(item.name for item in slot.events), *slot.running.run_portfolios})


def queue_passed(
    allocations: ExperimentJournal,
    number: int,
    ledger_directory: str | os.PathLike[str],
    candidate: str,
    *,
    today: date,
    again: bool = False,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> bool:
    """2층 확인을 지금 판으로 통과한 후보를 기다리는 줄에 세우고 참을 돌려준다.

    이미 줄에 섰던 이름이면 again(사람이 다시 세움)일 때만 세우고, 아니면 아무것도 하지 않고 거짓이다. 아직 관문
    4·5를 지나지 않았으므로 줄의 provisional에 적는다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    records = ConfirmationLedger(ledger_directory, record=PortfolioConfirmationAttempt).attempts()
    found = next((item for item in records if item.candidate_id == candidate), None)
    if found is None:
        raise ValueError(f"the layer 2 confirmation ledger has no candidate {candidate}")
    if not found.passed or not found.is_counted:  # type: ignore[attr-defined]
        raise ValueError(f"candidate {candidate} did not pass its confirmation")
    if found.criteria_version != criteria.version:
        raise ValueError(
            f"candidate {candidate} passed criteria version {found.criteria_version}, not {criteria.version}"
        )
    portfolio = found.portfolio  # type: ignore[attr-defined]
    name = portfolio["name"]
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        if name in slot.running.run_portfolios or any(item.name == name for item in slot.queue):
            if again:
                raise ValueError(f"{name} is already waiting or running")
            return False
        if not again and any(item.name == name and item.kind == "queued" for item in slot.events):
            return False
        marks = [portfolio["provisional"], BEFORE_LOCKED_TEST]
        line = PortfolioLine(
            passed_on=found.started_at.astimezone(Market.KR.timezone).date(),
            chosen_on=date.fromisoformat(portfolio["chosen_on"]),
            review_id=found.candidate_id,
            review_version=found.criteria_version,
            trial_count=portfolio["trial_count"],
            provisional=", ".join(item for item in marks if item),
        )
        queued = QueuedPortfolio(
            name=name,
            portfolio=PortfolioChoice.from_document(portfolio["choice"]),
            line=line,
            # 사람이 다시 세운 후보는 오늘 선 것으로 줄 끝에 선다.
            queued_on=today if again else line.passed_on,
        )
        reason = "passed the layer 2 confirmation" + (", queued again by the user" if again else "")
        book.write(slot.add(queued, today, reason))
    return True


def recent_shares(
    targets: str | os.PathLike[str], names: Collection[str]
) -> tuple[dict[str, list[Decimal | None]], dict[str, tuple[Decimal, ...]]]:
    """마지막 LOOKBACK_DAYS개 목표 파일에 적힌 포트폴리오마다의 맡긴 비중과, 앞 후보 때문에 나갔던 것의 뺀 쪽 비중.

    운용 정책으로 만들지 않은 목표 파일은 건너뛴다. 파일에 이름이 없는 날은 None이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    days: list[Mapping[str, object]] = []
    files = sorted(path for path in Path(targets).glob("*.json") if _TARGETS_FILE.fullmatch(path.name))
    for path in reversed(files):
        try:
            allocation = json.loads(path.read_text(encoding="utf-8")).get("allocation")
            if allocation is None:
                continue
            days.append({name: Decimal(value) for name, value in allocation["weights"].items()})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as error:
            raise ValueError(f"cannot read the shares of {path}: {error!r}") from error
        if len(days) == LOOKBACK_DAYS:
            break
    days.reverse()
    shares = {name: [day.get(name) for day in days] for name in names}
    fallback = {}
    saved = AccountDaysBook(targets).read()
    if saved is not None and saved.left is not None and saved.left_shares:
        fallback[saved.left] = saved.left_shares
    return shares, fallback  # type: ignore[return-value]


def leaving_now(setting: AllocationSetting, targets: str | os.PathLike[str]) -> str | None:
    """지금 새 후보가 들어오면 나갈 포트폴리오. 한도보다 적으면 None이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if len(setting.portfolios) < MAX_PORTFOLIOS:
        return None
    return leaving_portfolio(setting, *recent_shares(targets, setting.portfolios))


def max_similarity(
    journal: ExperimentJournal,
    data: DailyMarketData,
    settings: ResearchSettings,
    candidate: PortfolioChoice,
    existing: Mapping[str, PortfolioChoice],
    *,
    open_end: date,
    reference: int = DEFAULT_REFERENCE,
) -> float:
    """시도 33의 검증 구간에서 후보와 지금 포트폴리오를 저마다 혼자 돌린 초과수익 상관의 가장 큰 값.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if reference not in {item.number for item in journal.attempts()}:
        raise ValueError(f"the journal has no attempt {reference}")
    attempt = journal.read(reference)
    if attempt.settings_id != settings.id:
        raise ValueError(f"attempt {reference} was run with other research settings")
    whole = None if attempt.result is None else attempt.result.get("whole")
    if attempt.members or attempt.is_portfolio_trial or attempt.is_allocation_trial or not whole:
        raise ValueError(f"attempt {reference} has no validation period to compare on")
    start, end = date.fromisoformat(whole["start"]), date.fromisoformat(whole["end"])  # type: ignore[index]
    if end > open_end:
        raise ValueError(f"attempt {reference} ends on {end}, after the open period ends on {open_end}")
    experiment = experiment_from_json(json.dumps(attempt.experiment))
    table = journal.read_predictions(reference).table
    visible = PastMarketData(data, open_end)

    def excess(choice: PortfolioChoice) -> dict[date, float]:
        strategies = make_portfolio_strategies(
            table,
            experiment.horizon_days,
            settings,
            choice.build(experiment.horizon_days),
            is_calibrated=experiment.calibration is not None,
        )
        before = sum(day < start for day in visible.trading_days())
        if strategies[0].history_days > before:
            raise ValueError(f"{choice.strategy} needs {strategies[0].history_days} trading days before {start}")
        return excess_mean(measure_strategies(visible, strategies, settings=settings, start=start, end=end))

    own = excess(candidate)
    found = {name: excess_correlation(own, excess(choice)) for name, choice in existing.items()}
    unknown = sorted(name for name, value in found.items() if value is None)
    if unknown:
        raise ValueError(f"the excess correlation with {unknown} cannot be measured")
    return max(value for value in found.values() if value is not None)


def enter_candidate(
    allocations: ExperimentJournal,
    number: int,
    *,
    day: date,
    today: date,
    calendar: MarketHolidays,
    correlate: Callable[[PortfolioChoice, Mapping[str, PortfolioChoice]], float],
    targets: str | os.PathLike[str],
    accept_provisional: bool = False,
) -> ExplorationSlot:
    """줄의 첫 후보를 day에 들인다. 매일의 모의투자를 바꾸므로 사람이 부를 때만 쓴다.

    day가 거래일이 아니거나 지난 날이거나 달력이 그해를 모르거나, 시험 중이거나, 줄이 비었거나, 잠정인 후보를
    밝히지 않고 들이면 ValueError이고 아무것도 고치지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if day < today:
        raise ValueError(f"a candidate cannot enter on {day}, before today {today}")
    try:
        is_open = calendar.is_trading_day(day)
    except CalendarUnknown as unknown:
        raise ValueError(f"cannot tell whether {day} is a trading day: {unknown}") from None
    if not is_open:
        raise ValueError(f"{day} is not a trading day; give a trading day to enter on")
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        if slot.running.trial is not None:
            raise ValueError(f"{slot.running.trial} is still being tested")
        if not slot.queue:
            raise ValueError("no candidate is waiting")
        first = min(slot.queue, key=lambda item: (item.queued_on, item.name))
        # 상관은 오래 걸리므로 첫 후보는 재기 앞에 본다.
        _require_accepted(first.name, first.line, accept_provisional)
        shares = fallback = None
        if len(slot.running.portfolios) >= MAX_PORTFOLIOS:
            shares, fallback = recent_shares(targets, slot.running.portfolios)
        found = slot.enter(
            day,
            lambda item: correlate(item.portfolio, slot.running.portfolios),
            shares=shares,
            fallback=fallback,
        )
        entered = found.running.trial
        if entered is not None and found.running.exploration is not None:
            _require_accepted(entered, found.running.exploration.lines[entered], accept_provisional)
        book.write(found)
    return found


def settle_candidate(
    allocations: ExperimentJournal,
    number: int,
    *,
    targets: str | os.PathLike[str],
    fallen: Sequence[str] = (),
) -> tuple[ExplorationSlot, bool]:
    """목표 폴더의 두 계좌의 날들로 시험되지 못함과 남길지를 정하고, 자리와 바뀌었는지를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        _require_known(slot, fallen)
        accounts = AccountDaysBook(targets).read()
        if accounts is None:
            raise ValueError(f"{AccountDaysBook(targets).path} does not exist; make the targets of a day first")
        found = slot.settle(accounts, fallen=fallen)
        if found is not slot:
            book.write(found)
    return found, found is not slot


def withdraw_candidate(
    allocations: ExperimentJournal, number: int, *, today: date, reason: str, fallen: Sequence[str] = ()
) -> ExplorationSlot:
    """시험 중인 후보를 도중에 거둔다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if not reason.strip():
        raise ValueError("a reason is needed to withdraw a candidate")
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        _require_known(slot, fallen)
        found = slot.withdraw(today, reason, fallen=fallen)
        book.write(found)
    return found


def _require_accepted(name: str, line: PortfolioLine, accepted: bool) -> None:
    if line.provisional is not None and not accepted:
        raise ValueError(
            f"{name} is provisional ({line.provisional}); say that you accept it (--accept-provisional) to enter it"
        )


def _require_known(slot: ExplorationSlot, fallen: Sequence[str]) -> None:
    unknown = set(fallen) - set(slot.running.run_portfolios)
    if unknown:
        raise ValueError(f"{sorted(unknown)} are not running portfolios")


def _base_setting(allocations: ExperimentJournal, number: int) -> AllocationSetting:
    if number not in {item.number for item in allocations.attempts()}:
        raise ValueError(f"no allocation attempt with the number {number}")
    attempt = allocations.read(number)
    if attempt.status is not AttemptStatus.SUCCEEDED or not is_allocation_document(attempt.experiment):
        raise ValueError(f"attempt {number} is not a successful allocation attempt")
    return AllocationSetting.from_document(attempt.experiment["setting"])
