"""탐색 자리의 일: 통과한 전략을 줄에 세우고, 사람이 들이고, 판단을 정하고, 거둔다.

@doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
"""

import json
import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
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
from .confirmation import ConfirmationLedger, PortfolioConfirmationAttempt, read_passed_portfolio
from .exploration import BEFORE_LOCKED_TEST, MAX_PORTFOLIOS, PREDICTIONS_CHANGED, PortfolioLine
from .exploration_slot import (
    AccountDaysBook,
    ExplorationBook,
    ExplorationSlot,
    QueuedPortfolio,
    leaving_portfolio,
)
from .journal import AttemptStatus, ExperimentJournal
from .portfolio_choice import PortfolioChoice
from .locked_run import TestedCandidate
from .trading_days import CalendarUnknown, MarketHolidays

_TARGETS_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")
# 잠근 시험과 그 결과를 옮기는 데 쓰는, 2층 확인 기록의 신청의 칸.
_TESTED_KEYS = {
    "name", "choice", "resolved", "existing", "predictions", "rules_version", "chosen_on", "trial_count", "provisional",
    "rebalance_days",
}  # fmt: skip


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
    tested: TestedCandidate | None = None,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> bool:
    """2층 확인을 지금 판으로 통과한 후보를 기다리는 줄에 세우고 참을 돌려준다.

    이미 줄에 섰던 이름이면 again(사람이 다시 세움)일 때만 세우고, 아니면 아무것도 하지 않고 거짓이다. 관문 4·5를
    지난 적이 없으면 줄의 provisional에 적는다. 지나지 못한 후보는 다시 세우지 않는다. 지난 후보를 다시 세울 때는
    잠근 시험의 결과 tested를 주어야 한다(가장 새 기록의 표시와 합격한 날을 쓴다).

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    found = read_passed_portfolio(ledger_directory, candidate, criteria=criteria)
    name = _name(found)
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        if name in slot.running.run_portfolios or any(item.name == name for item in slot.queue):
            if again:
                raise ValueError(f"{name} is already waiting or running")
            return False
        rejected = slot.rejection(name)
        if rejected is not None:
            if again:
                raise ValueError(f"{name} does not wait again: {rejected}")
            return False
        if not again and slot.last_event(name, "queued") is not None:
            return False
        is_accepted = slot.last_event(name, "accepted") is not None
        if is_accepted and tested is None:
            raise ValueError(f"{name} passed its locked test; give the holdout ledger too (--holdout-dir)")
        if tested is not None and (not is_accepted or tested.failure is not None):
            raise ValueError(f"the locked test of {name} is not in the slot yet; run holdout-portfolio again first")
        line = _line(found, tested, predictions_in_use(allocations, number), ledger_directory, criteria)
        queued = _queued(found, line, queued_on=today if again else line.passed_on)
        reason = "passed the layer 2 confirmation" + (", queued again by the user" if again else "")
        book.write(slot.add(queued, today, reason))
    return True


def queue_tested(
    allocations: ExperimentJournal,
    number: int,
    ledger_directory: str | os.PathLike[str],
    candidate: str,
    tested: TestedCandidate,
    *,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> str:
    """잠근 시험의 결과를 탐색 자리에 옮긴다. 지났으면 줄에서 2층 합격으로 바꾸고, 못 지났으면 줄에서 빼고 까닭을 적는다.

    그 뒤의 모습을 돌려준다: waiting(줄에 있음), removed(줄에 없음), testing(시험 중), kept(남기로 한 뒤). 뒤의 둘은 이미
    들어와 있어 자리는 그대로다. 같은 결과로 다시 불러도 한 번만 적는다. 줄에 선 적이 없으면(확인 뒤 죽음) 지난 후보는
    이때 세운다. 같은 이름의 다른 후보가 줄이나 자리에 있으면 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    found = read_passed_portfolio(ledger_directory, candidate, criteria=criteria)
    name = _name(found)
    book = ExplorationBook(allocations.directory)
    with book.lock():
        slot = open_slot(allocations, number)
        _require_same(slot, name, candidate)
        if slot.last_event(name, "accepted", "rejected") is None:
            slot = _with_result(slot, found, tested, predictions_in_use(allocations, number), ledger_directory, criteria)
            book.write(slot)
    if name in slot.running.portfolios:
        return "testing" if slot.running.trial == name else "kept"
    return "waiting" if any(item.name == name for item in slot.queue) else "removed"


def require_line(
    allocations: ExperimentJournal,
    number: int,
    ledger_directory: str | os.PathLike[str],
    candidate: str,
    *,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> None:
    """잠근 시험이 어떻게 끝나든 queue_tested가 결과를 옮길 수 있는지 미리 해 본다. 아니면 까닭을 적은 ValueError.

    읽기만 한다. 시험하지 않은 후보에만 부른다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    found = read_passed_portfolio(ledger_directory, candidate, criteria=criteria)
    name = _name(found)
    if missing := sorted(_TESTED_KEYS - found.portfolio.keys()):
        raise ValueError(f"the layer 2 confirmation record of {candidate} is broken: no {', '.join(missing)}")
    try:
        json.dumps(dict(found.portfolio), ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(
            f"the layer 2 confirmation record of {candidate} is broken: it has text that UTF-8 cannot carry"
        ) from error
    days = found.portfolio["rebalance_days"]
    if type(days) is not int or days < 1:
        raise ValueError(f"the layer 2 confirmation record of {candidate} is broken: rebalance_days is {days!r}")
    slot, predictions = open_slot(allocations, number), predictions_in_use(allocations, number)
    _require_same(slot, name, candidate)
    if (event := slot.last_event(name, "accepted", "rejected")) is not None:
        raise ValueError(
            f"the exploration slot already has a locked test of {name} ({event.kind} on {event.day}: {event.reason}), "
            "but the holdout ledger has none of this candidate"
        )
    now = datetime.now(UTC)
    # 줄의 표시는 가장 새 기록의 것이다. 시계가 어긋나 시험이 가장 새것이 아닌 때도 해 본다.
    for started_at, failure in ((now, None), (found.started_at, None), (now, "failed gate 4")):
        tested = TestedCandidate(
            started_at=started_at, day=now.astimezone(Market.KR.timezone).date(), failure=failure, provisional=None
        )
        ExplorationBook.require_writable(_with_result(slot, found, tested, predictions, ledger_directory, criteria))
    if not all(os.access(path, os.W_OK) for path in ExplorationBook(allocations.directory).written_paths):
        raise ValueError("the exploration slot cannot be written, so the result could not be moved to it")


def _name(found: PortfolioConfirmationAttempt) -> str:
    """확인 기록에 적힌 이름. 없거나 글이 아니면 ValueError."""
    name = found.portfolio.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"the layer 2 confirmation record of {found.candidate_id} is broken: its name is {name!r}")
    return name


def _with_result(
    slot: ExplorationSlot,
    found: PortfolioConfirmationAttempt,
    tested: TestedCandidate,
    predictions: str,
    directory: str | os.PathLike[str],
    criteria: AcceptanceCriteria,
) -> ExplorationSlot:
    """잠근 시험의 결과를 옮긴 탐색 자리. 적지 않는다."""
    name = _name(found)
    if tested.failure is not None:
        return slot.reject(name, tested.day, tested.failure)
    line = _line(found, tested, predictions, directory, criteria)
    queued = _queued(found, line, queued_on=line.passed_on)
    if name not in used_names(slot):
        slot = slot.add(queued, tested.day, "passed the layer 2 confirmation")
    return slot.accept(name, tested.day, line.provisional)


def predictions_in_use(allocations: ExperimentJournal, number: int) -> str:
    """운용 시도가 쓰는 예측의 실험 ID.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    return allocations.read(number).experiment["predictions"]["experiment_id"]  # type: ignore[index,return-value]


def _require_same(slot: ExplorationSlot, name: str, candidate: str) -> None:
    """줄이나 자리에 있는 name이 이 후보인지 본다. 처음부터 있던 포트폴리오는 줄(PortfolioLine)이 없어 다른 것이다."""
    lines = {} if slot.running.exploration is None else dict(slot.running.exploration.lines)
    lines |= {item.name: item.line for item in slot.queue}
    if name not in lines and name not in slot.running.run_portfolios:
        return
    if name not in lines or lines[name].review_id != candidate:
        raise ValueError(f"the {name} in the exploration slot is another candidate than {candidate}")


def _reviews(
    found: PortfolioConfirmationAttempt, directory: str | os.PathLike[str], criteria: AcceptanceCriteria
) -> list[PortfolioConfirmationAttempt]:
    """같은 전략의, 지금 판으로 지난 다시 보기들."""
    return [
        item
        for item in ConfirmationLedger(directory, record=PortfolioConfirmationAttempt).attempts()
        if isinstance(item, PortfolioConfirmationAttempt)
        and item.passed
        and not item.is_counted
        and item.criteria_version == criteria.version
        and item.portfolio["resolved"] == found.portfolio["resolved"]
    ]


def _is_changed(
    found: PortfolioConfirmationAttempt, reviews: Sequence[PortfolioConfirmationAttempt], predictions: str
) -> bool:
    """예측을 쓰는 후보인데 운용이 쓰는 예측으로 확인도 다시 보기도 지나지 않았으면 참(Portfolio.md 12.6)."""
    if not _uses_forecast(PortfolioChoice.from_document(found.portfolio["choice"])):
        return False
    return predictions not in {item.portfolio["predictions"] for item in (found, *reviews)}


def _uses_forecast(choice: PortfolioChoice) -> bool:
    # 예측을 쓰는지는 예측 기간과 관계없다.
    return choice.build(1).uses_forecast


def _line(
    found: PortfolioConfirmationAttempt,
    tested: TestedCandidate | None,
    predictions: str,
    directory: str | os.PathLike[str],
    criteria: AcceptanceCriteria,
) -> PortfolioLine:
    """확인, 다시 보기, 잠근 시험의 기록으로 만든 후보의 줄. 1층 미합격은 그 가운데 가장 새 기록의 것이다.

    기록에 칸이 없거나 형식이 틀리면 ValueError다.
    """
    try:
        return _make_line(found, tested, predictions, directory, criteria)
    except (KeyError, TypeError) as error:
        raise ValueError(
            f"a layer 2 confirmation or review record behind candidate {found.candidate_id} is broken: {error!r}"
        ) from error


def _make_line(
    found: PortfolioConfirmationAttempt,
    tested: TestedCandidate | None,
    predictions: str,
    directory: str | os.PathLike[str],
    criteria: AcceptanceCriteria,
) -> PortfolioLine:
    portfolio = found.portfolio
    reviews = _reviews(found, directory, criteria)
    marks = [(item.started_at, item.portfolio["provisional"]) for item in (found, *reviews)]
    if tested is not None:
        marks.append((tested.started_at, tested.provisional))
    line = PortfolioLine(
        passed_on=found.started_at.astimezone(Market.KR.timezone).date() if tested is None else tested.day,
        chosen_on=date.fromisoformat(portfolio["chosen_on"]),
        review_id=found.candidate_id,
        review_version=found.criteria_version,
        trial_count=portfolio["trial_count"],
        provisional=max(marks, key=lambda item: item[0])[1],
    )
    line = line.marked(PREDICTIONS_CHANGED, _is_changed(found, reviews, predictions))
    return line.marked(BEFORE_LOCKED_TEST, tested is None)


def _queued(found: PortfolioConfirmationAttempt, line: PortfolioLine, *, queued_on: date) -> QueuedPortfolio:
    return QueuedPortfolio(
        name=found.portfolio["name"],
        portfolio=PortfolioChoice.from_document(found.portfolio["choice"]),
        line=line,
        queued_on=queued_on,
    )


def _remarked(
    slot: ExplorationSlot, directory: str | os.PathLike[str], predictions: str, criteria: AcceptanceCriteria
) -> ExplorationSlot:
    """줄의 후보마다 예측 바뀜의 표시를 지금의 예측과 장부로 새로 한다. 줄에 선 뒤 운용의 예측이 바뀌었을 수 있다."""
    queue = []
    for item in slot.queue:
        if not _uses_forecast(item.portfolio):
            queue.append(item)
            continue
        try:
            # 이미 줄에 선 후보의 확인과 다시 보기는 그 줄을 만들 때의 판으로 읽는다.
            recorded = replace(criteria, version=min(item.line.review_version, criteria.version))
            found = read_passed_portfolio(directory, item.line.review_id, criteria=recorded)
            changed = _is_changed(found, _reviews(found, directory, recorded), predictions)
        except ValueError as error:
            # 들일 후보가 아니라 줄의 다른 후보 때문일 수 있어 이름을 말한다.
            raise ValueError(f"{item.name} in the queue cannot be checked: {error}") from error
        queue.append(replace(item, line=item.line.marked(PREDICTIONS_CHANGED, changed)))
    return replace(slot, queue=tuple(queue))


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
    confirmations: str | os.PathLike[str],
    accept_provisional: bool = False,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> ExplorationSlot:
    """줄의 첫 후보를 day에 들인다. 매일의 모의투자를 바꾸므로 사람이 부를 때만 쓴다.

    day가 거래일이 아니거나 지난 날이거나 달력이 그해를 모르거나, 시험 중이거나, 줄이 비었거나, 관문 4·5 전인 후보를
    밝히지 않고 들이면 ValueError이고 아무것도 고치지 않는다. confirmations는 2층 확인 장부의 폴더다.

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
        slot = _remarked(slot, confirmations, predictions_in_use(allocations, number), criteria)
        first = slot.waiting[0]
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
    if line.is_before_locked_test and not accepted:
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
