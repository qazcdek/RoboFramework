"""탐색 자리: 설정의 모양과 ID, 들어온 날부터만 맡기기, 두 계좌의 날, 줄과 자리, 판단, 파일.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
from collections.abc import Callable
from dataclasses import replace
import dataclasses
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path

import pytest

from roboframework.backtest import AccountLine, ResearchSettings, StoredDailyMarketData
from roboframework.experiments import (
    AllocationSetting,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
    Proposal,
)
from roboframework.experiments.exploration import BEFORE_LOCKED_TEST, Exploration, PortfolioLine
from roboframework.experiments.exploration_slot import (
    AccountDays,
    AccountDaysBook,
    ExplorationBook,
    ExplorationSlot,
    QueuedPortfolio,
    compare_accounts,
)

BASE = {
    "low_volatility": PortfolioChoice(strategy="low_volatility", parameters={"slots": 3}),
    "market_wide": PortfolioChoice(strategy="market_wide"),
    "top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3}),
}
# 탐색 자리의 칸이 생기기 전의 문서로 셈한 BASE의 ID.
OLD_ID = "cb55a52f2aaf35afca22a1240d5e8f6a00dda7cba8e2cea6f3b919307db6ef62"
NEW = PortfolioChoice(strategy="top_inverse_volatility", parameters={"slots": 3, "cap": "0.5"})
TODAY = date(2024, 5, 1)
DAYS = [TODAY + timedelta(days=offset) for offset in range(300)]
NOW = datetime(2024, 10, 10, 3, tzinfo=UTC)


def _line(passed_on: date = date(2024, 4, 1)) -> PortfolioLine:
    return PortfolioLine(
        passed_on=passed_on, chosen_on=date(2024, 3, 1), review_id="a" * 64, review_version=1, trial_count=7
    )


def _queued(name: str, passed_on: date = date(2024, 4, 1)) -> QueuedPortfolio:
    return QueuedPortfolio(name=name, portfolio=NEW, line=_line(passed_on), queued_on=passed_on)


def _setting(**changes: object) -> AllocationSetting:
    return AllocationSetting(**({"rule": "equal_weight", "portfolios": BASE} | changes))


def _slot(*queue: QueuedPortfolio) -> ExplorationSlot:
    slot = ExplorationSlot(base=_setting(), running=_setting())
    for item in queue:
        slot = slot.add(item, TODAY)
    return slot


def _accounts(
    count: int, difference: float = 0.0, *, held: str = "1", trial: str = "new", entered_on: date = TODAY
) -> AccountDays:
    first = DAYS.index(entered_on)
    missing = 100 * (1 - Decimal(held))
    return AccountDays(
        trial=trial,
        entered_on=entered_on,
        days=tuple(DAYS[first : first + count]),
        with_trial=tuple(difference + (0.001 if number % 2 else -0.001) for number in range(count)),
        without_trial=(0.0,) * count,
        watched=tuple((Decimal(100), missing) if number % 5 == 0 else None for number in range(count)),
    )


def _far(_: QueuedPortfolio) -> float:
    return 0.3


class TestSetting:
    """후보가 없으면 설정의 파일과 ID가 그대로이고, 뺀 쪽은 들어오기 앞의 설정이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def test_a_setting_without_a_candidate_is_unchanged(self) -> None:
        setting = _setting()
        assert "exploration" not in setting.to_document()
        assert setting.id == OLD_ID
        # 거래일과 오늘을 주어도 감싸지 않는다.
        assert type(setting.build_rule(DAYS, lambda: TODAY)) is type(setting.build_rule())

    def test_document_round_trip_and_without_trial(self) -> None:
        entered = _slot(_queued("new")).enter(TODAY, _far).running
        document = json.loads(json.dumps(entered.to_document()))
        assert AllocationSetting.from_document(document) == entered
        assert document["exploration"]["lines"]["new"]["entered_on"] == "2024-05-01"
        assert entered.id != OLD_ID
        assert entered.without_trial() == _setting() and entered.without_trial().id == OLD_ID

    def test_bad_explorations(self) -> None:
        line = replace(_line(), entered_on=TODAY)
        with pytest.raises(ValueError, match="unknown portfolios"):
            _setting(exploration=Exploration(lines={"other": line}))
        with pytest.raises(ValueError, match="entered_on"):
            Exploration(lines={"new": _line()}, trial="new")
        with pytest.raises(ValueError, match="at most 4"):
            _setting(
                portfolios=BASE | {"new": NEW, "more": NEW},
                exploration=Exploration(lines={"new": line}, trial="new"),
            )
        with pytest.raises(ValueError, match="keys"):
            PortfolioLine.from_document({"passed_on": "2024-01-01"})


class TestSlot:
    """줄의 차례, 닮은 후보, 나갈 것, 시험되지 못함, 판단, 거두기.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def test_the_first_passed_enters_and_similar_ones_are_removed(self) -> None:
        slot = _slot(
            _queued("late", date(2024, 4, 9)), _queued("same", date(2024, 4, 2)), _queued("early", date(2024, 4, 3))
        )
        asked = []

        def correlate(item: QueuedPortfolio) -> float:
            asked.append(item.name)
            return 0.95 if item.name == "same" else 0.2

        found = slot.enter(TODAY, correlate)
        # 차례가 오지 않은 후보의 상관은 재지 않는다.
        assert asked == ["same", "early"]
        assert found.running.trial == "early" and set(found.running.portfolios) == {*BASE, "early"}
        assert [item.name for item in found.queue] == ["late"]
        assert [(item.name, item.kind) for item in found.events[-2:]] == [("same", "removed"), ("early", "entered")]
        assert "0.95" in found.events[-2].reason
        # 시험 중이면 아무도 들어오지 않는다.
        assert found.enter(TODAY, correlate) is found

    def test_the_least_allocated_leaves_when_full_and_comes_back(self) -> None:
        kept = _slot(_queued("new")).enter(TODAY, _far).settle(_accounts(252, 0.001))
        assert kept.running.trial is None and kept.events[-1].kind == "kept"
        later = DAYS[260]
        slot = kept.add(_queued("second", date(2025, 1, 2)), later)
        with pytest.raises(ValueError, match="shares"):
            slot.enter(later, _far)
        shares = {name: [Decimal("0.3")] * 126 for name in BASE} | {"new": [Decimal("0.1")] * 126}
        full = slot.enter(later, _far, shares=shares)
        assert set(full.running.portfolios) == {*BASE, "second"}
        assert full.running.exploration.left == "new"
        assert set(full.running.run_portfolios) == {*BASE, "new", "second"}
        assert full.running.without_trial() == kept.running
        assert AllocationSetting.from_document(full.running.to_document()) == full.running
        assert full.settle(_accounts(40, trial="second", entered_on=later)) is full
        back = full.withdraw(later, "stopped by the user")
        assert back.running == kept.running and back.queue == ()
        assert "new" not in full.withdraw(later, "stop", fallen=["new"]).running.portfolios

    def test_judgment_drops_a_harmful_candidate(self) -> None:
        slot = _slot(_queued("new")).enter(TODAY, _far)
        assert slot.settle(_accounts(251, -0.01)) is slot
        found = slot.settle(_accounts(252, -0.01))
        assert found.running == _setting() and found.events[-1].kind == "dropped"
        assert found.queue == ()

    def test_an_untested_candidate_waits_once_more(self) -> None:
        slot = _slot(_queued("new")).enter(TODAY, _far)
        assert slot.settle(_accounts(59, held="0.4")) is slot
        assert slot.settle(_accounts(60, held="0.5")) is slot
        first = slot.settle(_accounts(60, held="0.4"))
        assert first.running == _setting() and first.events[-1].kind == "untested"
        (waiting,) = first.queue
        assert waiting.retried and waiting.queued_on == DAYS[59] and waiting.line.entered_on is None
        again = first.enter(DAYS[60], _far)
        second = again.settle(_accounts(60, held="0.4", entered_on=DAYS[60]))
        assert second.queue == () and second.running == _setting()
        assert "second time" in second.events[-1].reason

    def test_accepted_candidates_enter_before_provisional_ones(self) -> None:
        early, late = _queued("early"), _queued("late", date(2024, 4, 20))
        marked = dataclasses.replace(early, line=dataclasses.replace(early.line, provisional="1층 미합격, 관문 4·5 전"))
        assert marked.line.is_before_locked_test and marked.line.marked(BEFORE_LOCKED_TEST, False).provisional == "1층 미합격"
        slot = _slot(marked, late)
        assert [item.name for item in slot.waiting] == ["late", "early"]
        # 합격한 날의 차례에 선다. 1층 미합격만 남은 표시는 차례를 바꾸지 않는다.
        accepted = slot.accept("early", date(2024, 4, 25), "1층 미합격")
        assert [item.name for item in accepted.waiting] == ["late", "early"]
        assert accepted.waiting[1].line.passed_on == accepted.waiting[1].queued_on == date(2024, 4, 25)
        assert slot.accept("early", date(2024, 4, 10), None).waiting[0].name == "early"
        rejected = slot.reject("early", TODAY, "failed gate 4 (m)")
        assert [item.name for item in rejected.queue] == ["late"]
        assert rejected.last_event("early", "accepted") is None and rejected.last_event("early").kind == "rejected"

    def test_a_result_that_comes_during_the_test_decides_the_second_wait(self) -> None:
        marked = dataclasses.replace(_queued("new"), line=dataclasses.replace(_line(), provisional="관문 4·5 전"))
        running = _slot(marked).enter(TODAY, _far)
        (waiting,) = running.accept("new", TODAY, None).settle(_accounts(60, held="0.4")).queue
        assert waiting.line.provisional is None and waiting.line.passed_on == TODAY

    @pytest.mark.parametrize(("days", "held"), [(60, "0.4"), (252, "1"), (10, "1")])
    def test_a_rejected_candidate_is_never_kept(self, days: int, held: str) -> None:
        running = _slot(_queued("new")).enter(TODAY, _far)
        if days == 252:
            assert running.settle(_accounts(252, held=held)).events[-1].kind == "kept"
        rejected = running.reject("new", TODAY, "failed gate 5 (cost)")
        with pytest.raises(ValueError, match=r"failed gate 5 \(cost\)\); withdraw it"):
            rejected.settle(_accounts(days, held=held))
        assert rejected.withdraw(TODAY, "failed").running == _setting()

    def test_a_similar_accepted_candidate_is_removed_when_a_provisional_one_enters(self) -> None:
        # 지난 후보가 먼저 차례가 오지만, 잠정 후보가 줄에는 먼저 섰다.
        early = _queued("early")
        early = dataclasses.replace(early, line=early.line.marked(BEFORE_LOCKED_TEST, True))
        slot = _slot(early, _queued("passed", date(2024, 4, 20))).enter(
            TODAY, lambda item: 0.95 if item.name == "passed" else 0.1
        )
        assert slot.running.trial == "early" and slot.queue == ()
        assert [(item.name, item.kind) for item in slot.events[-2:]] == [("passed", "removed"), ("early", "entered")]
        assert "0.9500" in slot.events[-2].reason

    def test_accounts_of_another_candidate_are_refused(self) -> None:
        slot = _slot(_queued("new")).enter(TODAY, _far)
        with pytest.raises(ValueError, match="the accounts are of"):
            slot.settle(_accounts(252, trial="other"))


def _account_line(day: date, value: float) -> AccountLine:
    return AccountLine(
        day=day, equity=Decimal(1), daily_return=value, risk_free=0.0, reward=0.0, cost=Decimal(0),
        cost_before_netting=Decimal(0), saved_cost=Decimal(0), weights={}, cash_weight=Decimal(1), decided=False,
    )  # fmt: skip


def test_accounts_must_have_the_same_trading_days() -> None:
    """한쪽에만 있는 날이나 빠진 거래일이 있으면 차이를 내지 않고 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    ours = [_account_line(day, 0.02) for day in DAYS[:10]]
    theirs = [_account_line(day, 0.01) for day in DAYS[:10]]
    compare = partial(compare_accounts, trial="new", entered_on=DAYS[3], trading_days=DAYS)
    found = compare(ours, theirs)
    assert found.days == tuple(DAYS[3:10]) and found.differences == pytest.approx([0.01] * 7)
    # 거래일이 아닌 날에 들어왔으면 그 뒤 첫 거래일부터 센다.
    holiday = [day for day in DAYS if day != DAYS[3]]
    shifted = compare(ours[:3] + ours[4:], theirs[:3] + theirs[4:], trading_days=holiday)
    assert shifted.days == tuple(DAYS[4:10]) and shifted.entered_on == DAYS[3]
    for left, right in ((ours, theirs[:-1]), (ours, theirs[:5] + theirs[6:]), (ours[:5] + ours[6:], theirs)):
        with pytest.raises(ValueError, match="same trading days"):
            compare(left, right)
    with pytest.raises(ValueError, match="miss trading days"):
        compare(ours[:5] + ours[6:], theirs[:5] + theirs[6:])
    with pytest.raises(ValueError, match="miss trading days"):
        compare(ours[4:], theirs[4:])


def test_files_round_trip(tmp_path: Path) -> None:
    """장부와 두 계좌의 날은 바꿔치기로 쓰고, 파일이 없으면 None이다. 시도의 수에 들지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    book = ExplorationBook(tmp_path)
    days = AccountDaysBook(tmp_path)
    assert book.read() is None and days.read() is None
    slot = _slot(_queued("new"), _queued("more", date(2024, 4, 5))).enter(TODAY, _far)
    book.write(slot)
    days.write(_accounts(70))
    assert book.read() == slot and days.read() == _accounts(70)
    # 같은 후보의 더 짧은 날들이나 먼저 들어온 후보의 것으로 덮지 않는다. 다음 후보의 것은 바꾼다.
    days.write(_accounts(60))
    days.write(_accounts(0))
    assert days.read() == _accounts(70)
    later = _accounts(1, trial="more", entered_on=DAYS[80])
    days.write(later)
    days.write(_accounts(75))
    assert days.read() == later
    assert ExperimentJournal(tmp_path).count() == 0
    assert not [path for path in tmp_path.iterdir() if path.name.startswith(".")]
    book.slot_path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="not JSON"):
        book.read()


@pytest.mark.usefixtures("in_process")
def test_the_two_accounts_split_only_after_the_entry(
    tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
) -> None:
    """실제로 돌린 두 계좌는 들어온 날까지 같고, 그 뒤 후보는 15~25%를 받는다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    runner = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=settings,
        load_data=partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        allocations=ExperimentJournal(tmp_path / "allocations"),
    )
    source = runner.run(Proposal(experiment=experiment(), reason="test", proposed_by="test"))
    assert source.error is None
    plain = runner.allocate(source.number, _setting(), reason="test", proposed_by="test")
    journal = ExperimentJournal(tmp_path / "allocations")
    before = journal.read_lines(plain.number)
    entered_on = date.fromisoformat(before[len(before) // 2]["day"])
    entered = _slot(_queued("new")).enter(entered_on, _far).running
    tested = runner.allocate(source.number, entered, reason="test", proposed_by="test")
    assert tested.error is None
    lines = journal.read_lines(tested.number)
    assert [line["day"] for line in lines] == [line["day"] for line in before]
    number = [line["day"] for line in lines].index(entered_on.isoformat())
    # 들어온 날의 줄까지(그날 장 마감부터 정한다) 두 계좌는 같다.
    assert [line["equity"] for line in lines[: number + 1]] == [line["equity"] for line in before[: number + 1]]
    assert all(Decimal(line["weights"]["new"]) == 0 for line in lines[: number + 1])
    decided = [line for line in lines[number + 1 :] if line["decided"]]
    assert decided and all(Decimal("0.12") < Decimal(line["weights"]["new"]) < Decimal("0.30") for line in decided)
    accounts = AccountDays.from_document(tested.result["allocation"]["exploration_days"])
    assert accounts.without_trial == tuple(line["daily_return"] for line in before[number:])
    assert accounts.with_trial == tuple(line["daily_return"] for line in lines[number:])
    assert any(item is not None and item[0] > 0 for item in accounts.watched)
    assert "exploration_days" not in plain.result["allocation"]
