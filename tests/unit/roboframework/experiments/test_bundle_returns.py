"""두 묶음의 같은 날 순수익을 견주는 셈, 거절, 남긴 답, 명령.

@doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
"""

import functools
import importlib.util
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from roboframework.backtest import MissingAdjustedError, StoredDailyMarketData
from roboframework.experiments import AllocationSetting, AllocationTrial, ExperimentJournal, PortfolioChoice, Proposal, bundle_returns, cli, targets
from roboframework.experiments.bundle_returns import (
    BundleReturns,
    ComparisonRefused,
    ReturnComparison,
    ReturnSources,
    compare_bundles,
)
from roboframework.experiments.candidates import Bundle, read_bundle
from roboframework.experiments.cli import _provisional_days, _stored_quotes, main
from roboframework.experiments.exploration import Exploration, PortfolioLine
from roboframework.experiments.exploration_slot import ExplorationBook, ExplorationSlot, QueuedPortfolio
from roboframework.experiments.full_history import FullHistory
from roboframework.experiments.policy_test import PolicyTestRequest
from roboframework.experiments.portfolio_choice import choice_from_resolved
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import RawDailyBarStore

from .test_live_allocation import (  # noqa: F401 - world는 픽스처다
    PORTFOLIOS,
    ROLL,
    STARTED,
    World,
    _EveryDay,
    _setting,
    world,
)

pytestmark = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")

MONTH = date(2024, 8, 1)
# 견주는 첫날. 앞의 거래일들로 굴리기가 시작된다(첫 결정 8월 5일, 계좌의 첫날 8월 6일).
USED_FROM = date(2024, 8, 25)
DAYS = tuple(USED_FROM + timedelta(days=number) for number in range(7))
LAST_ORDER = date(2024, 9, 1)


def _sources(world: World, **changes: object) -> ReturnSources:  # noqa: F811
    arguments = {
        "journal": world.journal, "allocations": world.allocations, "settings": world.settings,
        "load_data": functools.partial(_stored_quotes, world.data_dir),
        "provisional_days": functools.partial(_provisional_days, world.data_dir),
        "calendar": _EveryDay(), "answers": world.folder / "returns", "roll_start": ROLL, "retrain_days": 10,
        "apart": (world.folder / "targets", world.folder / "models"),
    }  # fmt: skip
    return ReturnSources(**(arguments | changes))  # type: ignore[arg-type]


def _simple(world: World, portfolios: dict = PORTFOLIOS) -> int:  # noqa: F811
    """같은 몫을 주는 규칙의 운용 시도."""
    trial = AllocationTrial(
        number=world.attempt, experiment_id="0" * 64, setting=AllocationSetting(rule="equal_weight", portfolios=portfolios)
    )
    number = world.allocations.begin(Proposal(experiment=trial, reason="t", proposed_by="t"), world.settings, STARTED)
    result = {"comparison": None, "folds": [], "allocation": {"folds": []}}
    world.allocations.finish(number, finished_at=STARTED, seconds=1.0, result=result)
    return number


def _bundle(world: World, trial: int) -> Bundle:  # noqa: F811
    """운용 시도의 설정으로 낸 목표 파일을 읽은 것과 같은 묶음(굴리지 않고 만든다)."""
    policy = targets.choose_policy(world.allocations, trial, allows_equal_weight=True)
    return read_bundle(
        {
            "format": "roboframework.daily-targets", "format_version": 1, "day": "2024-08-31", "attempt": world.attempt,
            "experiment_id": world.journal.read(world.attempt).experiment_id, "settings_id": world.settings.id,
            "chosen_by": "user", "ranking_quarter": None, "close_day": "2024-08-30", "created_at": STARTED.isoformat(),
            "target": {"weights": [], "cash": "1"}, "tranches": [], "predictions": {"prediction_name": "x", "days": {}},
            "allocation": {
                "trial": trial, "rule": policy.setting.rule, "weights": dict.fromkeys(policy.setting.portfolios, "0"),
                "choices": policy.setting.choices(), "rule_setting": targets._rule_setting(policy),
            },
        }
    )  # fmt: skip


def _closed(day: date) -> None:
    raise AssertionError("the prices are not opened")


def _refused(run: Callable[[], object]) -> tuple[str, str]:
    with pytest.raises(ComparisonRefused) as caught:
        run()
    return caught.value.reason.value, str(caught.value)


def test_the_accounts_are_those_of_the_morning_targets(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """아침마다의 목표가 굴린 계좌와 결정이 견줌의 것과 같고, 비율은 그 총자산의 변화다. 아침의 폴더에는 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    rolls: list = []

    def keep(parts: Callable, **given: object) -> object:
        rolls.append(parts(**given))
        return rolls[-1]

    for module in (targets, bundle_returns):
        monkeypatch.setattr(module, "allocation_parts", functools.partial(keep, module.allocation_parts))
    trial = world.trial(_setting())
    documents = [world.make(day, trial) for day in (date(2024, 8, 26), date(2024, 8, 31), LAST_ORDER)]
    mornings, rolls[:] = list(rolls), []
    before = {path: path.read_bytes() for name in ("targets", "models") for path in (world.folder / name).rglob("*") if path.is_file()}
    other = _simple(world)
    bundles = (read_bundle(documents[0]), _bundle(world, other))
    found = compare_bundles(_sources(world), *bundles, MONTH, used_from=USED_FROM)
    assert before == {
        path: path.read_bytes() for name in ("targets", "models") for path in (world.folder / name).rglob("*") if path.is_file()
    }
    same = next(item for item in rolls if item.day.lines[: len(mornings[0].day.lines)] == mornings[0].day.lines)
    for morning, document in zip(mornings, documents, strict=True):
        # 그날 아침까지의 계좌의 줄(총자산과 비중)과 정책의 결정이 모두 같다.
        count = len(morning.day.lines)
        assert morning.day.lines == same.day.lines[:count]
        assert [item.decision for item in morning.day.decisions] == [
            item.decision for item in same.day.decisions if item.day <= morning.close_day
        ]
        assert {name: Decimal(value) for name, value in document["allocation"]["weights"].items()} == morning.day.weights
    assert same.day.target == mornings[-1].day.target and same.day.weights == mornings[-1].day.weights
    lines = {line.day: line.equity for line in same.day.lines}
    assert found.days == DAYS
    assert found.first.equities == tuple(lines[day] for day in (USED_FROM - timedelta(days=1), *DAYS))
    # 순수익은 마지막 날 ÷ 첫날의 앞 거래일 − 1이고, 하루의 비율을 곱해 이은 것이다.
    assert found.first.net_return == float(Fraction(lines[DAYS[-1]]) / Fraction(lines[USED_FROM - timedelta(days=1)]) - 1)
    joined = 1.0
    for item in found.first.daily:
        joined *= 1 + item
    assert joined - 1 == pytest.approx(found.first.net_return, abs=1e-12) and any(found.first.daily)
    assert found.first.equities != found.second.equities
    assert found.second_is_larger == (found.second.net_return > found.first.net_return)


def test_a_bundle_against_itself_is_exactly_zero(world: World) -> None:  # noqa: F811
    """같은 묶음을 자기와 견주면 날마다의 차이가 정확히 0이고 앞의 것이 남는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    bundle = _bundle(world, world.trial(_setting()))
    found = compare_bundles(_sources(world), bundle, bundle, MONTH, used_from=USED_FROM)
    assert found.first == found.second and any(found.first.daily)
    assert found.luck_width == 0 and found.second_is_larger is False
    assert found.to_document()["difference"] == 0


def test_the_same_question_has_the_same_answer(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    """시도가 늘거나 시세를 열 수 없어도, 차례를 바꿔 물어도 남긴 답을 준다. 깨진 답은 덮지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    one, two = (_bundle(world, world.trial(_setting(), policy_seed=seed)) for seed in (1, 2))
    # 이름표만 다르고 뜻이 같은 묶음이다.
    named = replace(two, portfolios={f"x{name}": item for name, item in reversed(two.portfolios.items())})
    found = compare_bundles(_sources(world), one, two, MONTH, used_from=USED_FROM, clock=lambda: STARTED)
    assert (found.trial_count, found.created_at) == (1, STARTED)
    path, = (world.folder / "returns" / "2024-08").iterdir()
    assert ReturnComparison.from_document(json.loads(path.read_text(encoding="utf-8"))) in (found, found.swapped())

    monkeypatch.setattr(world.journal, "count", lambda: 99)
    sources = _sources(world, load_data=_closed)
    assert compare_bundles(sources, one, two, MONTH, used_from=USED_FROM) == found
    assert compare_bundles(sources, one, named, MONTH, used_from=USED_FROM) == found
    assert compare_bundles(sources, two, one, MONTH, used_from=USED_FROM) == found.swapped()
    assert found.swapped().second_is_larger is not found.second_is_larger
    # 다른 날의 물음은 다른 물음이라 시세를 연다.
    assert _refused(lambda: compare_bundles(sources, one, two, MONTH, used_from=DAYS[1]))[0] == "failed"
    # 기록이 없어져 묶음을 되돌리지 못해도 이미 낸 답은 그대로다. 새 물음에는 답하지 못한다.
    empty = tmp_path / "empty"
    lost = replace(sources, journal=ExperimentJournal(empty / "journal"), allocations=ExperimentJournal(empty / "allocations"))
    assert compare_bundles(lost, one, two, MONTH, used_from=USED_FROM) == found
    assert _refused(lambda: compare_bundles(lost, one, one, MONTH, used_from=USED_FROM))[0] == "unknown_bundle"
    # 이름의 앞 글자만 같은 다른 물음, 다른 묶음이나 날의 답, 총자산을 고친 답, 깨진 답은 쓰지도 덮지도 않는다.
    saved = json.loads(path.read_text(encoding="utf-8"))
    kept = ReturnComparison.from_document(saved)
    equities = [*saved["first"]["equities"][:-1], "1"]
    for text in (
        *(json.dumps(item.to_document()) for item in (
            replace(kept, question="0" * 64),
            replace(kept, first=replace(kept.first, identity=kept.second.identity)),
            replace(kept, second=replace(kept.second, identity={**kept.second.identity, "attempt": 9})),
            replace(kept, days=tuple(day - timedelta(days=1) for day in kept.days)),
        )),
        json.dumps(saved | {"first": saved["first"] | {"equities": equities}}),
        json.dumps({name: value for name, value in saved.items() if name != "sha256"}),
        "{}", "[" * 100_000,
    ):  # fmt: skip
        path.write_text(text, encoding="utf-8")
        assert _refused(lambda: compare_bundles(sources, one, two, MONTH, used_from=USED_FROM))[0] == "failed"
        assert path.read_text(encoding="utf-8") == text


def test_days_that_a_policy_learned_are_refused(world: World) -> None:  # noqa: F811
    """견주는 첫날이 어느 쪽이든 정책의 배운 끝보다 뒤가 아니면 거절하고, 배운 끝을 모르거나 홀드아웃 안이어도 같다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    sources = _sources(world, load_data=_closed)
    rule = _bundle(world, _simple(world))
    learned = _bundle(world, world.trial(_setting(), learned_to=USED_FROM))
    for pair in ((rule, learned), (learned, rule)):
        assert _refused(lambda pair=pair: compare_bundles(sources, *pair, MONTH, used_from=USED_FROM))[0] == "learned_days"
    # 하루 뒤부터면 배운 끝은 지난다(시세를 연다).
    assert _refused(lambda: compare_bundles(sources, rule, learned, MONTH, used_from=DAYS[1]))[0] == "failed"
    early = _sources(world, load_data=_closed, roll_start=ROLL - timedelta(days=1))
    assert _refused(lambda: compare_bundles(early, rule, rule, MONTH, used_from=USED_FROM))[0] == "learned_days"
    path = world.allocations.finished_folder(learned.trial) / "result.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["result"]["allocation"]["folds"][-1]["validation"]
    path.write_text(json.dumps(document), encoding="utf-8")
    fresh = _sources(world, load_data=_closed, allocations=type(world.allocations)(world.allocations.directory))
    assert _refused(lambda: compare_bundles(fresh, rule, learned, MONTH, used_from=DAYS[1]))[0] == "learned_days"
    assert not (world.folder / "returns" / "2024-08").exists()


class _Closed(_EveryDay):
    """8월 20일에 쉬는 달력."""

    def previous_trading_day(self, day: date) -> date:
        found = super().previous_trading_day(day)
        return found - timedelta(days=1) if found == date(2024, 8, 20) else found


def _no_adjusted(day: date) -> None:
    raise MissingAdjustedError("no adjusted price", [day])


def _short_adjusted(data_dir: Path, missing: date, day: date) -> StoredDailyMarketData:
    """missing의 거래된 열한 종목 가운데 하나의 수정주가가 없는 시세."""
    found = _stored_quotes(data_dir, day)
    found._missing_adjusted = {Instrument(market=Market.KR, symbol="999999", asset_class=AssetClass.STOCK): (missing,)}
    return found


def _one_provisional(day: date, start: date, end: date) -> list[date]:
    return [day] if start <= day <= end else []


def test_prices_that_are_missing_or_not_final_are_refused(world: World) -> None:  # noqa: F811
    """임시 원주가, 달력과 다른 시세, 끝나지 않은 달, 짧은 굴리기, 모자란 수정주가는 셈하지 않고 남기지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    rule = _bundle(world, _simple(world))

    def refused(used_from: date = USED_FROM, month: date = MONTH, **changes: object) -> str:
        return _refused(lambda: compare_bundles(_sources(world, **changes), rule, rule, month, used_from=used_from))[0]

    # 견주는 마지막 날과 굴리기의 첫날의 임시 값은 막고, 달이 끝난 뒤의 날은 보지 않는다.
    for day in (DAYS[-1], ROLL):
        assert refused(provisional_days=functools.partial(_one_provisional, day)) == "not_final"
    assert refused(provisional_days=functools.partial(_one_provisional, LAST_ORDER), load_data=_no_adjusted) == "missing_data"
    assert refused(calendar=_Closed()) == "missing_data"
    # 글이 어느 날이 어느 쪽에만 있는지 말한다. 시세에는 10월 7일까지만 있다.
    for month, changes, texts in (
        (MONTH, {"calendar": _Closed()}, ("2024-08-20 only in the prices",)),
        (date(2024, 10, 1), {}, ("2024-10-08 only in the calendar", "2024-10-12 only in the calendar and 19 more")),
    ):
        message = _refused(lambda month=month, changes=changes: compare_bundles(
            _sources(world, **changes), rule, rule, month, used_from=month.replace(day=25)
        ))[1]  # fmt: skip
        assert all(text in message for text in texts)
    # 굴리는 모든 날의 수정주가가 갖춰져야 한다.
    for day in (DAYS[3], ROLL):
        assert refused(load_data=functools.partial(_short_adjusted, world.data_dir, day)) == "missing_data"
    assert refused(date(2024, 10, 1), date(2024, 10, 1)) == "missing_data"
    # 계좌는 8월 6일에 시작하므로 7일부터 견줄 수 있다.
    assert refused(date(2024, 8, 6)) == refused(ROLL) == "missing_data"
    assert not (world.folder / "returns" / "2024-08").exists()
    assert compare_bundles(_sources(world), rule, rule, MONTH, used_from=date(2024, 8, 7)).days[0] == date(2024, 8, 7)
    with pytest.raises(ValueError, match="not in the month"):
        refused(date(2024, 9, 1))


def test_provisional_days_come_from_the_store(tmp_path: Path) -> None:
    """임시로 적힌 날만 준다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    item = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
    for day, source in ((date(2024, 8, 2), None), (date(2024, 8, 5), "kis")):
        RawDailyBarStore(tmp_path).replace_day(Market.KR, day, [], [item], listed_shares={item: 1}, provisional_source=source)
    assert _provisional_days(tmp_path, date(2024, 8, 1), date(2024, 8, 31)) == [date(2024, 8, 5)]
    assert _provisional_days(tmp_path, date(2024, 8, 6), date(2024, 8, 31)) == []


def test_a_bundle_that_the_records_do_not_have_is_refused(world: World) -> None:  # noqa: F811
    """값이 다르거나 모르는 묶음, 다른 실험, 없는 운용 시도, 1층이나 3층이 없는 묶음은 굴리지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    rule = _bundle(world, _simple(world))
    name = next(iter(rule.portfolios))
    wrong = (
        replace(rule, portfolios={**rule.portfolios, name: replace(rule.portfolios[name], parameters={"slots": "0"})}),
        replace(rule, portfolios=dict.fromkeys(rule.portfolios)),
        replace(rule, rule_setting=None),
        replace(rule, rule_setting={**rule.rule_setting, "rebalance_days": 6}),
        replace(rule, experiment_id="0" * 64),
        replace(rule, attempt=99),
        replace(rule, trial=99),
        replace(rule, trial=None),
        replace(rule, attempt=None, experiment_id=None),
        replace(rule, is_full_history=True),
    )
    for bundle in wrong:
        for pair in ((rule, bundle), (bundle, rule)):
            assert _refused(lambda pair=pair: compare_bundles(_sources(world), *pair, MONTH, used_from=USED_FROM))[0] == "unknown_bundle"


def test_the_side_without_the_candidate_on_trial_is_rolled(world: World) -> None:  # noqa: F811
    """탐색 자리가 시험 중이면 후보를 뺀 쪽을 굴린다. 후보를 남긴 뒤에는 지금 탐색 자리의 설정에서 찾는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    base = AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS)
    trial = _simple(world)
    plain = _bundle(world, trial)
    line = PortfolioLine(passed_on=ROLL, chosen_on=ROLL, review_id="b" * 64, review_version=1, trial_count=3)
    new = PortfolioChoice(strategy="low_volatility", parameters={"slots": 5})
    slot = ExplorationSlot(base=base, running=base).add(
        QueuedPortfolio(name="new", portfolio=new, line=line, queued_on=ROLL), date(2024, 8, 20)
    ).enter(date(2024, 8, 20), lambda _: 0.1)
    ExplorationBook(world.allocations.directory).write(slot)
    tested = read_bundle(world.make(date(2024, 8, 31), trial))
    assert tested.is_same(plain) is True
    found = compare_bundles(_sources(world), plain, tested, MONTH, used_from=USED_FROM)
    assert found.first == found.second
    answered = found

    def keep(slot: ExplorationSlot) -> tuple[ExplorationSlot, Bundle]:
        """시험 중인 후보를 남긴 자리와 그때의 묶음."""
        running = replace(slot.running, exploration=Exploration(lines=slot.running.exploration.lines))
        slot = replace(slot, running=running)
        ExplorationBook(world.allocations.directory).write(slot)
        return slot, replace(plain, portfolios=bundle_returns._bundle_portfolios(running.choices()))

    slot, one = keep(slot)
    other = PortfolioChoice(strategy="low_volatility", parameters={"slots": 2})
    portfolios = {name: item for name, item in slot.running.portfolios.items() if name != "market_wide"}
    slot = replace(slot, running=replace(slot.running, portfolios=portfolios)).add(
        QueuedPortfolio(name="other", portfolio=other, line=line, queued_on=ROLL), date(2024, 8, 21)
    ).enter(date(2024, 8, 21), lambda _: 0.1)
    slot, two = keep(slot)
    # 둘째 후보를 남긴 뒤에도 처음의 묶음, 첫째를 남긴 묶음, 지금 묶음이 모두 굴러간다.
    first = compare_bundles(_sources(world), plain, one, MONTH, used_from=USED_FROM)
    second = compare_bundles(_sources(world), one, two, MONTH, used_from=USED_FROM)
    assert len({item.equities for item in (*(first.first, first.second), second.second)}) == 3
    assert first.second == second.first
    assert compare_bundles(_sources(world), plain, tested, MONTH, used_from=USED_FROM) == answered


def test_a_choice_is_made_again_from_its_values() -> None:
    """푼 값에서 되만든 전략은 푼 값이 같다. 모르는 전략, 모자란 값, 뜻이 달라진 값은 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    for choice in (
        *PORTFOLIOS.values(),
        PortfolioChoice(strategy="slow_trade", parameters={"slots": 7, "cap": "0.30"}),
        PortfolioChoice(strategy="min_variance"),
    ):
        value = json.loads(json.dumps(choice.resolved()))
        assert choice_from_resolved(value).resolved() == value
    value = PORTFOLIOS["top"].resolved()
    for wrong in (
        {"strategy": "none"}, {"parameters": {}}, {"parameters": {"slots": "x"}}, {"parameters": None},
        {"settings": {**value["settings"], "speed": "1.0"}}, {"settings": {}}, {"strategy": ["x"]},
    ):  # fmt: skip
        with pytest.raises(ValueError):
            choice_from_resolved(value | wrong)


def test_every_policy_is_read_before_the_first_prediction(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """굴리는 프로세스는 두 정책(PyTorch)을 모두 읽은 뒤에 예측한다. XGBoost가 계산한 뒤에 PyTorch를 가져오면 죽는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    calls: list[str] = []

    def note(name: str, run: Callable, *given: object, **named: object) -> object:
        calls.append(name)
        return run(*given, **named)

    for name in ("load_policy", "allocation_parts"):
        monkeypatch.setattr(bundle_returns, name, functools.partial(note, name, getattr(bundle_returns, name)))
    # 시세를 여는 것이 굴리는 프로세스의 시작이다.
    monkeypatch.setattr(targets, "_open_quotes", functools.partial(note, "open", targets._open_quotes))
    one, two = (_bundle(world, world.trial(_setting(), policy_seed=seed)) for seed in (1, 2))
    compare_bundles(_sources(world), one, two, MONTH, used_from=USED_FROM)
    assert calls[calls.index("open") + 1 :] == ["load_policy"] * 2 + ["allocation_parts"] * 2


def test_a_broken_saved_model_is_named(world: World) -> None:  # noqa: F811
    """앞의 견줌이 남긴 1층 모델이 깨졌으면 시세가 모자란 것이 아니라 failed이고, 지울 폴더를 말한다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    rule = _bundle(world, _simple(world))
    compare_bundles(_sources(world), rule, rule, MONTH, used_from=USED_FROM)
    folder = sorted((world.folder / "returns" / "models" / "2024-08-31").iterdir())[-1]
    # 쓰다 끊긴 임시 폴더는 막지 않고, 다른 프로세스가 쓰는 것일 수 있어 지우지도 않는다.
    leftover = folder.with_name(f".{folder.name}.abc123.tmp")
    leftover.mkdir()
    (leftover / "half").write_text("{", encoding="utf-8")
    assert compare_bundles(_sources(world), rule, rule, MONTH, used_from=DAYS[2]).days == DAYS[2:]
    assert (leftover / "half").exists()
    for path in folder.rglob("*.json"):
        path.write_text("{", encoding="utf-8")
    reason, message = _refused(lambda: compare_bundles(_sources(world), rule, rule, MONTH, used_from=DAYS[1]))
    assert reason == "failed" and str(folder) in message


def test_a_model_of_the_full_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """모든 날로 배운 1층은 자격을 보고 긴 시세로 배운다. 자격이 없으면 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    rule = _bundle(world, _simple(world))
    full = FullHistory(
        load_data=functools.partial(_stored_quotes, world.data_dir), confirmation_directory=world.folder / "layer1",
        holdout_directory=world.folder / "holdout", first_day=date(2024, 1, 11),
    )  # fmt: skip
    sources, learned = _sources(world, full_history=full), replace(rule, is_full_history=True)

    def compare() -> ReturnComparison:
        return compare_bundles(sources, rule, learned, MONTH, used_from=USED_FROM)

    assert _refused(compare)[0] == "unknown_bundle"
    monkeypatch.setattr(bundle_returns, "require_eligible", lambda *_: None)
    found = compare()
    assert found.first.equities != found.second.equities
    assert (found.first.identity["full_history_from"], found.second.identity["full_history_from"]) == (None, "2024-01-11")
    names = [path.name.split("-", 1)[1] for path in (world.folder / "returns" / "models" / "2024-08-31").iterdir()]
    # 긴 쪽은 모두 같은 첫날(특성에 쓸 앞의 날 뒤)부터 배운다.
    assert sum(name[:10] == min(names)[:10] for name in names) == len(names) / 2


def test_a_policy_trained_again(world: World) -> None:  # noqa: F811
    """같은 설정을 다시 배운 정책의 폴더를 쓴다. 다른 설정, 다른 예측, 배운 날과 겹치는 달은 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    setting = _setting()
    first, other = (_bundle(world, world.trial(setting, policy_seed=seed)) for seed in (1, 2))
    folder = world.folder / "deploy"
    place = folder / "seeds" / "0" / "policy"
    place.mkdir(parents=True)
    for name, content in targets.choose_policy(world.allocations, other.trial).files.items():
        (place / name).write_bytes(content)

    def deploy(setting: AllocationSetting = setting, experiment_id: str = first.experiment_id, end: str = "2024-08-24") -> None:
        document = {
            "setting": setting.to_document(), "seeds": [0, 1], "policy": "seeds/0/policy", "training": {"end": end},
            "based_on": {"test_id": PolicyTestRequest(setting=setting, seed_count=2).id(experiment_id, world.settings.id)},
        }  # fmt: skip
        (folder / "deploy.json").write_text(json.dumps(document), encoding="utf-8")

    def compare(bundle: Bundle = first) -> ReturnComparison:
        return compare_bundles(_sources(world), bundle, bundle, MONTH, used_from=USED_FROM, second_policy=folder)

    assert _refused(compare)[0] == "unknown_bundle"
    for changes, reason in (
        ({"setting": _setting(4)}, "unknown_bundle"),
        ({"experiment_id": "0" * 64}, "unknown_bundle"),
        ({"end": USED_FROM.isoformat()}, "learned_days"),
    ):
        deploy(**changes)
        assert _refused(compare)[0] == reason
    deploy()
    assert _refused(lambda: compare(_bundle(world, _simple(world))))[0] == "unknown_bundle"
    found = compare()
    assert found.first.identity["policy"] == {"trial": first.trial}
    assert found.second.identity["policy"]["training_end"] == "2024-08-24"
    # 다시 배운 정책의 파일이 다른 시도의 것과 같으므로, 그 시도와 견준 것과 계좌가 같다.
    tried = compare_bundles(_sources(world), first, other, MONTH, used_from=USED_FROM)
    assert (tried.first.equities, tried.second.equities) == (found.first.equities, found.second.equities)
    (folder / "deploy.json").write_text("[" * 100_000, encoding="utf-8")
    assert _refused(compare)[0] == "unknown_bundle"


def test_the_answers_are_apart_from_the_morning(world: World) -> None:  # noqa: F811
    """답의 폴더가 아침의 폴더나 기록과 같거나 그 안이거나 그것을 품으면 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    for place in (world.folder / "targets", world.folder / "models" / "x", world.journal.directory, world.folder):
        with pytest.raises(ValueError, match="must be apart"):
            _sources(world, answers=place)


def test_a_tie_keeps_the_first() -> None:
    """크기는 총자산의 정확한 비로 견주고 비기면 앞의 것이다. 하루 차이의 흩어짐으로 우연의 폭을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    def made(one: str, two: str) -> ReturnComparison:
        sides = [BundleReturns(identity={}, equities=tuple(map(Decimal, item.split()))) for item in (one, two)]
        days = (date(2024, 8, 1), date(2024, 8, 2))
        return ReturnComparison(question="q", days=days, first=sides[0], second=sides[1], trial_count=1, created_at=STARTED)

    tie = made("100 110 120", "50 50 60")
    assert (tie.second_is_larger, tie.swapped().second_is_larger) == (False, False)
    assert tie.first.net_return == tie.second.net_return == 0.2
    assert tie.first.daily == pytest.approx((0.1, 1 / 11)) and tie.second.daily == (0.0, pytest.approx(0.2))
    # 하루 차이 −0.1과 0.109…의 표준편차 × √2는 두 수의 차이와 같다.
    assert tie.luck_width == pytest.approx(0.1 + 0.2 - 1 / 11)
    # float으로는 같아 보이는 차이도 가른다.
    assert made("100 100 100000000000000000000", "100 100 100000000000000000001").second_is_larger is True
    assert ReturnComparison.from_document(json.loads(json.dumps(tie.to_document()))) == tie
    for broken in (tie.to_document() | {"days": ["2024-08-01"]}, {}, [], tie.to_document() | {"first": {}}):
        with pytest.raises(ValueError):
            ReturnComparison.from_document(broken)


def test_only_the_command_line_uses_this_module() -> None:
    """experiments 안에서 이 모듈을 부르는 것은 명령줄뿐이다(두 세계의 벽).

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    folder = Path(bundle_returns.__file__).parent
    users = {path.name for path in folder.glob("*.py") if "bundle_returns" in path.read_text(encoding="utf-8")}
    assert users == {"cli.py"}


def test_the_command(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    """compare-returns는 답이 있으면 0, 셈할 수 없으면 까닭과 4, 인자가 틀리면 2다. 실제처럼 새 프로세스에서도 같다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    trial = world.trial(_setting())
    path = world.folder / "settings.json"
    path.write_text(world.settings.to_json(), encoding="utf-8")
    day = date(2024, 8, 31)
    world.make(day, trial)
    file = str(world.folder / "targets" / f"{day}.json")
    monkeypatch.undo()
    monkeypatch.setattr(cli, "_market_holidays", lambda _: _EveryDay())
    base = [
        "compare-returns", "--first", file, "--second", file, "--journal-dir", str(world.folder / "journal"),
        "--settings", str(path), "--data-dir", str(world.data_dir), "--roll-start", ROLL.isoformat(), "--retrain-days", "10",
        "--used-from", USED_FROM.isoformat(), "--month", "2024-08",
    ]  # fmt: skip
    answers = ["--answers-dir", str(world.folder / "returns")]
    assert main([*base, *answers]) == 0
    found = json.loads(capsys.readouterr().out)
    assert (found["difference"], found["second_is_larger"], found["days"][0]) == (0, False, USED_FROM.isoformat())
    assert main([*base, *answers, "--used-from", "2024-08-02"]) == 4
    refused = json.loads(capsys.readouterr().out)
    assert (refused["comparison"], refused["reason"]) == (None, "missing_data")
    assert main([*base, "--answers-dir", str(world.folder / "targets")]) == 2
    assert main([*base, *answers, "--holdout-dir", str(world.folder / "holdout")]) == 2
    assert main([*base, *answers, "--second", str(path)]) == 2
    (world.folder / "deep.json").write_text("[" * 100_000, encoding="utf-8")
    assert main([*base, *answers, "--second", str(world.folder / "deep.json")]) == 2
