"""두 구간 시험과 운용할 정책: 학습이 보는 날, 예측이 배운 날의 거부, 앞쪽 자료가 없을 때, 본 횟수,
구간마다 따로 나온 성적, 통과한 설정과 다르면 만들지 않음, 모든 구간에서도 워크포워드 예측.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import json
import shutil
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.backtest import (
    ForwardPredictions,
    HoldoutAlreadyUsedError,
    HoldoutLedger,
    LearnedTooLate,
    PastMarketData,
    PortfolioSpec,
    PredictionTable,
    ResearchSettings,
    TrainingRound,
    plan_policy_periods,
    split_holdout,
)
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
    policy_test,
)
from roboframework.experiments.policy_test import (
    DEPLOY_FILE,
    EARLY_ONLY_FILE,
    LOOKS_FILE,
    TEST_FILE,
    UNTOUCHED_NOTE,
    EarlyTestUnavailable,
    PolicyMismatch,
    PolicyTestRequest,
    TrainedPolicy,
    build_deploy_policy,
    prediction_spans,
    run_policy_command,
    run_policy_test,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    experiment_from_json,
)
from tests.unit.roboframework.backtest.conftest import FakeMarketData, FakeStrategy

UP = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
DOWN = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
NOW = datetime(2024, 7, 10, 3, tzinfo=UTC)
SETTING = AllocationSetting(
    rule="grpo",
    values={"rounds": "5", "validation_days": "40"},
    portfolios={"top": PortfolioChoice(strategy="market_wide")},
    seed=7,
    # 굴릴 때 결정마다 앞의 날을 모두 다시 재므로 결정을 줄인다.
    rebalance_days=10,
)
# 상장폐지 종목까지 채운 2020년 앞의 자료와, 살아남은 종목뿐인 자료의 EarlyData 표시.
FULL = {
    "start": "2019-08-01", "backfill_first_day": "2019-08-01", "survivors_only": False,
    "accepted_survivors_only": False, "delisted_count": 12,
}  # fmt: skip
# 명령의 몸통은 진짜 포트폴리오 명세(make_allocation_specs)로 굴린다.
REAL = AllocationSetting(
    rule="grpo",
    values={"rounds": "5", "validation_days": "40"},
    portfolios={"market_wide": PortfolioChoice(strategy="market_wide")},
    seed=7,
    # 굴릴 때 결정마다 앞의 날을 모두 다시 재므로 결정을 줄인다.
    rebalance_days=10,
)
SURVIVORS = FULL | {"survivors_only": True, "accepted_survivors_only": True, "delisted_count": 0}


def _weekdays(first: date, last: date) -> list[date]:
    days, day = [], first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _is_open(day: date) -> bool:
    """가짜 거래일. 2020년은 목요일(과 1월 1일), 2021년부터는 화요일과 목요일만 열어 굴릴 날을 줄인다."""
    if day.year < 2020 or day == date(2020, 1, 1):
        return True
    return day.weekday() == 3 or (day.year > 2020 and day.weekday() == 1)


class _Data(FakeMarketData):
    """2019년 8월부터 2024년 6월까지의 _is_open인 평일에, 오르는 종목과 내리는 종목. KOSPI200은 흔들린다."""

    def __init__(self, first: date = date(2019, 8, 1), closed: tuple[date, ...] = ()) -> None:
        days = [day for day in _weekdays(first, date(2024, 6, 28)) if _is_open(day) and day not in closed]
        rising, falling, high, low = [], [], 10_000.0, 10_000.0
        for _ in days:
            rising.append((round(high), round(high * 1.001)))
            falling.append((round(low), round(low * 0.999)))
            high, low = high * 1.001, low * 0.999
        kospi = [round(300 * (1.01 if number % 3 else 0.985) ** (number % 40)) for number in range(len(days))]
        super().__init__({UP: rising, DOWN: falling}, named={"KOSPI200": kospi})
        self.days = tuple(days)
        # 되풀이해 읽는 날의 시세를 한 번만 만든다.
        self.quotes = functools.cache(self.quotes)  # type: ignore[method-assign]
        self.risk_free_rate = functools.cache(self.risk_free_rate)  # type: ignore[method-assign]


class _Whole(AllocationRule):
    """첫 포트폴리오에 모두 맡기는 규칙(진짜 명세로 굴리는 명령의 몸통에서 배운 정책 대신)."""

    @property
    def name(self) -> str:
        return "whole"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        first = min(inputs.portfolios)
        weights = {name: Decimal(1 if name == first else 0) for name in inputs.portfolios}
        return AllocationDecision(weights=weights, cash=Decimal(0), settings={})


class _Favorite(AllocationRule):
    """오르는 포트폴리오에 모두 맡기는 규칙(배운 정책 대신)."""

    @property
    def name(self) -> str:
        return "favorite"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        weights = {name: Decimal(1 if name == "up" else 0) for name in inputs.portfolios}
        return AllocationDecision(weights=weights, cash=Decimal(0), settings={})


def _round(number: int, *, start: date, end: date, seed: int, is_best: bool) -> TrainingRound:
    return TrainingRound(
        number=number, seed=seed, start=start, end=end, portfolios=("up", "down"), decision_count=1, loss=0.0,
        kl=0.0, entropy=0.0, clipped_share=0.0, reward=0.0, rule_reward=0.0, path_reward=0.0,
        validation_reward=0.0, validation_error=0.0, is_best=is_best, seconds=0.0,
    )  # fmt: skip


class _Trainer:
    """train_policy 대신: 받은 인자를 기록하고, 씨앗마다 최선 바퀴(7은 2번, 8은 3번)를 낸다."""

    def __init__(self, rule: AllocationRule | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.rule = rule or _Favorite()

    def __call__(self, **options: Any) -> TrainedPolicy:
        self.calls.append(options)
        best = {7: 2, 8: 3}.get(options["seed"], options["rounds"])
        count = options["rounds"] if options["validation"] is None else best + 1
        rounds = tuple(
            _round(number, start=options["start"], end=options["end"], seed=options["seed"],
                   is_best=number == best or options["validation"] is None)
            for number in range(1, count + 1)
        )  # fmt: skip
        return TrainedPolicy(rounds=rounds, files={"policy.json": b"{}"}, rule=self.rule)


def _specs(table: PredictionTable, model_days: Any) -> list[PortfolioSpec]:
    return [
        PortfolioSpec(name="up", make=lambda settings: [FakeStrategy(lambda market: {UP: "1"})]),
        PortfolioSpec(name="down", make=lambda settings: [FakeStrategy(lambda market: {DOWN: "1"})]),
    ]


def _forward(days: list[date], trained: Any) -> ForwardPredictions:
    model_days = {day: trained(number) for number, day in enumerate(days)}
    return ForwardPredictions(
        predictions=PredictionTable(prediction_name="p", days={day: {UP: 0.01, DOWN: -0.01} for day in days}),
        model_days=model_days,
    )


class World:
    """가짜 시세와 기간, 예측, 장부.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, root: Path, research: ResearchSettings, *, first: date = date(2019, 8, 1)) -> None:
        self.root = root
        self.data = _Data(first)
        self.days = list(self.data.days)
        self.split = split_holdout(self.days, as_of=NOW.date(), gap_days=60)
        self.research = dataclasses.replace(research, fill_model="triangular", fill_seeds=2)
        self.periods = plan_policy_periods(
            self.days, split=self.split, horizon_days=5, reward_days=0, validation_days=40, least_training_days=10
        )
        self.ledger = HoldoutLedger(root / "holdout", limit=3)
        self.trainer = _Trainer()
        self.result: dict[str, Any] = {}

    def walk(self, first: date, last: date) -> ForwardPredictions:
        """그날보다 5거래일 앞에서 끝난 학습의 예측."""
        span = [day for day in self.days if first <= day <= last]
        return _forward(span, lambda number: self.days[self.days.index(span[number]) - 5])

    def early(self) -> ForwardPredictions:
        """2019년 10월에 끝난 학습 하나로 낸 앞 시험의 예측. 굴리기의 첫날보다 5거래일 앞(앞당긴 예측일)부터다."""
        early_span, _ = prediction_spans(self.days, self.periods, 5)
        assert early_span is not None
        first = early_span[0]
        trained = self.days[self.days.index(first) - 5]
        return _forward([day for day in self.days if first <= day <= early_span[1]], lambda n: trained)

    def later(self) -> ForwardPredictions:
        """학습과 뒤 시험의 예측. 학습 구간 첫날보다 5거래일 앞부터다."""
        _, later_span = prediction_spans(self.days, self.periods, 5)
        return self.walk(*later_span)

    def test(self, **changes: Any) -> dict[str, Any]:
        options = {
            "data": self.data, "periods": self.periods, "split": self.split, "early_predictions": self.early(),
            "predictions": self.later(), "answer_days": 5, "horizon_days": 5,
            "request": PolicyTestRequest(setting=SETTING, seed_count=2), "research": self.research,
            "make_specs": _specs, "benchmark": {}, "folder": self.root / "tests" / "one", "ledger": self.ledger,
            "test_id": "a" * 64, "selection_trials": 17, "train": self.trainer, "clock": lambda: NOW,
            "early_data": FULL,
        } | changes  # fmt: skip
        return run_policy_test(**options)


@pytest.fixture
def world(tmp_path: Path, settings: ResearchSettings) -> World:
    """2019년 8월부터의 가짜 시세로 정한 두 구간 시험.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return World(tmp_path, settings)


@pytest.fixture(scope="module")
def finished(tmp_path_factory: pytest.TempPathFactory, research: ResearchSettings) -> World:
    """두 구간 시험을 한 번 마친 폴더와 그 결과(result), 학습의 부름. 읽기만 하고, 고치는 시험은 tested를 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    world = World(tmp_path_factory.mktemp("finished"), research)
    world.result = world.test()
    return world


@pytest.fixture
def tested(finished: World, tmp_path: Path, settings: ResearchSettings) -> World:
    """마친 시험의 복사본. 학습의 부름은 비어 있다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    shutil.copytree(finished.root, tmp_path, dirs_exist_ok=True)
    return World(tmp_path, settings)


class TestTwoPeriods:
    """학습은 2020년과 간격을 보지 않고, 앞과 뒤의 성적이 따로 나오며, 2020년을 본 횟수를 센다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    def test_training_sees_neither_2020_nor_the_gap_and_results_stay_apart(
        self, finished: World, tested: World
    ) -> None:
        found, world = finished.result, tested
        periods = world.periods
        assert [call["seed"] for call in finished.trainer.calls] == [7, 8]
        for call in finished.trainer.calls:
            assert call["start"] == periods.training[0] and call["start"] > date(2020, 12, 30)
            gap = world.days.index(call["start"]) - world.days.index(periods.early_test[1]) - 1
            assert gap >= periods.gap_days
            assert call["validation"] == periods.validation and call["end"] == periods.training[1]
            # 학습에는 검증 구간 끝까지만 보인다.
            assert isinstance(call["data"], PastMarketData) and call["data"].last_day == periods.validation[1]
        assert found["rounds"]["best"] == {"7": 2, "8": 3} and found["rounds"]["chosen"] == 2
        early, late = found["early"], found["late"]
        assert early["start"] == "2020-01-02" and early["end"] <= "2020-12-30"
        assert late["start"] == world.split.holdout_start.isoformat()
        for period in (early, late):
            assert set(period["by_cash"]) == {"10000000", "100000000"}
            for item in period["by_cash"].values():
                assert set(item["detail"]["results"]) == {"grpo", "equal_weight", "kospi200", "cash"}
                assert item["detail"]["results"]["grpo"]["max_drawdown"] <= 0
                assert {"calm", "turbulent"} <= set(item["detail"]["results"]["grpo"])
                assert set(item["by_seed"]) == {"7", "8"}
                assert item["grpo"]["mean_daily_return"] > item["equal_weight"]["mean_daily_return"]
        assert early["by_cash"] != late["by_cash"] and found["passed"] is True
        assert early["untouched"] is False and early["note"] == UNTOUCHED_NOTE
        assert early["looks"] == 1 and early["selection_trials"] == 17
        assert found["fills"] == {"kind": "triangular", "seeds": [0, 1]}
        assert found["early_data"] == FULL
        # 뒤 시험은 홀드아웃 장부의 한 번이다.
        assert late["holdout_attempt_count"] == 1 and world.ledger.attempts()[0].passed is True
        assert json.loads((world.root / "tests" / "one" / TEST_FILE).read_text(encoding="utf-8")) == found
        assert (world.root / "tests" / "one" / "seeds" / "7" / "policy" / "policy.json").exists()
        # 다시 부르면 굴리지 않고 쓴 결과를 낸다.
        assert world.test() == found and world.trainer.calls == []
        # 같은 시험 ID는 장부가 받지 않으므로 배우거나 2020년을 보기 전에 멈춘다.
        with pytest.raises(HoldoutAlreadyUsedError):
            world.test(folder=world.root / "tests" / "two")
        assert world.trainer.calls == []
        assert len((world.root / "tests" / LOOKS_FILE).read_text(encoding="utf-8").splitlines()) == 1
        # 다른 시험은 2020년을 다시 본 것으로 센다.
        third = world.test(folder=world.root / "tests" / "three", test_id="b" * 64)
        assert third["early"]["looks"] == 2 and third["late"]["holdout_attempt_count"] == 2

    def test_predictions_learned_after_2019_are_refused(self, world: World) -> None:
        early = world.early()
        later_day = [day for day in early.model_days if day.year == 2020][10]
        broken = ForwardPredictions(
            predictions=early.predictions, model_days={**early.model_days, later_day: date(2020, 1, 6)}
        )
        with pytest.raises(LearnedTooLate, match="after 2019-12-31"):
            world.test(early_predictions=broken)
        assert world.trainer.calls == [] and world.ledger.count() == 0
        # 학습과 뒤 시험의 예측이 그날의 자료로 배웠어도 멈춘다.
        later = world.later()
        day = world.periods.training[0]
        peeked = ForwardPredictions(predictions=later.predictions, model_days={**later.model_days, day: day})
        with pytest.raises(LearnedTooLate, match="before that day"):
            world.test(predictions=peeked)
        with pytest.raises(ValueError, match="needs predictions for 2020"):
            world.test(early_predictions=None)

    @pytest.mark.parametrize("broken", ["early", "late"])
    def test_a_test_that_dies_while_rolling_is_counted_and_closed(self, world: World, broken: str) -> None:
        # 2020년을 굴리기 앞에 장부에 적고, 앞이나 뒤 시험을 굴리다 실패하면 오류로 마친다.
        counts: list[int] = []

        def make_specs(table: PredictionTable, model_days: Any) -> list[PortfolioSpec]:
            period = "early" if min(table.days) < world.periods.training[0].replace(month=1, day=1) else "late"

            def make(settings: Any) -> list[FakeStrategy]:
                counts.append(world.ledger.count())
                if period == broken:
                    raise RuntimeError(f"the {period} test broke")
                return [FakeStrategy(lambda market: {UP: "1"})]

            return [PortfolioSpec(name="up", make=make), PortfolioSpec(name="down", make=make)]

        with pytest.raises(RuntimeError, match=f"the {broken} test broke"):
            world.test(make_specs=make_specs)
        assert counts and set(counts) == {1}
        (attempt,) = world.ledger.attempts()
        assert attempt.passed is None and attempt.error is not None and f"the {broken} test broke" in attempt.error
        assert not (world.root / "tests" / "one" / TEST_FILE).exists()
        # 실패한 것도 한 번이다. 다시 배우지도 굴리지도 않는다.
        with pytest.raises(HoldoutAlreadyUsedError):
            world.test()
        assert len(world.trainer.calls) == 2 and world.ledger.count() == 1

    def test_the_lead_prediction_days_are_checked_too(self, world: World) -> None:
        # 첫 결정은 굴리기의 첫날 앞의 고르는 날의 예측을 쓰므로, 그 앞당긴 날의 예측도 검사한다.
        later = world.later()
        lead = min(later.model_days)
        assert lead < world.periods.training[0]
        peeked = ForwardPredictions(predictions=later.predictions, model_days={**later.model_days, lead: lead})
        with pytest.raises(LearnedTooLate, match=f"prediction for {lead}"):
            world.test(predictions=peeked)
        missing = ForwardPredictions(
            predictions=later.predictions, model_days={d: m for d, m in later.model_days.items() if d != lead}
        )
        with pytest.raises(LearnedTooLate, match=f"no prediction for {lead}"):
            world.test(predictions=missing)
        early = world.early()
        early_lead = min(early.model_days)
        assert world.periods.early_run is not None and early_lead < world.periods.early_run[0]
        late_model = ForwardPredictions(
            predictions=early.predictions, model_days={**early.model_days, early_lead: date(2020, 1, 6)}
        )
        with pytest.raises(LearnedTooLate, match="after 2019-12-31"):
            world.test(early_predictions=late_model)
        assert world.trainer.calls == [] and world.ledger.count() == 0

    def test_without_an_early_test_nothing_is_trained_and_the_holdout_is_kept(self, world: World) -> None:
        periods = dataclasses.replace(
            world.periods, early_test=None, early_run=None, early_cutoff=None,
            early_reason="no --early-start was given",
        )  # fmt: skip
        for early_only in (False, True):
            with pytest.raises(EarlyTestUnavailable, match="no --early-start was given"):
                world.test(periods=periods, early_predictions=None, early_data=None, early_only=early_only)
        with pytest.raises(ValueError, match="EarlyData"):
            world.test(early_data=None)
        assert world.trainer.calls == [] and world.ledger.count() == 0
        assert not (world.root / "holdout").exists() and not (world.root / "tests").exists()

    def test_survivors_only_data_runs_only_the_early_test(self, world: World) -> None:
        with pytest.raises(EarlyTestUnavailable, match="only the survivors.*--early-only"):
            world.test(early_data=SURVIVORS)
        assert world.trainer.calls == [] and world.ledger.count() == 0
        # 앞 시험만: 홀드아웃의 예측 없이도 되고, 장부를 쓰지 않으며 뒤 시험을 하지 않는다.
        found = world.test(
            early_data=SURVIVORS, early_only=True,
            predictions=world.walk(min(world.later().model_days), world.periods.validation[1]),
        )  # fmt: skip
        assert found["early_only"] is True and found["passed"] is None and "late" not in found
        assert found["early_data"] == SURVIVORS and found["early"]["looks"] == 1
        assert found["early"]["passed"] is True and found["rounds"]["chosen"] == 2
        assert world.ledger.count() == 0 and not (world.root / "holdout").exists()
        folder = world.root / "tests" / "one"
        assert json.loads((folder / EARLY_ONLY_FILE).read_text(encoding="utf-8")) == found
        assert not (folder / TEST_FILE).exists()
        # 다시 부르면 쓴 결과를 낸다. 앞 시험만 한 것으로는 운용할 정책을 만들지 않는다.
        assert world.test(early_data=SURVIVORS, early_only=True) == found and len(world.trainer.calls) == 2
        with pytest.raises(PolicyMismatch, match="no two-period test"):
            TestDeploy().deploy(world)
        # 그 뒤 채운 자료로 하는 시험은 장부의 첫 번이다.
        assert world.test(folder=world.root / "tests" / "full")["late"]["holdout_attempt_count"] == 1


class TestDeploy:
    """통과한 설정 그대로만 모든 구간으로 다시 배우고, 그 예측도 날마다 그날 앞의 자료로만 나온다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    def deploy(self, world: World, **changes: Any) -> dict[str, Any]:
        options = {
            "data": world.data, "test_folder": world.root / "tests" / "one",
            "request": PolicyTestRequest(setting=SETTING, seed_count=2), "rounds": 2,
            "predictions": world.walk(world.days[world.days.index(date(2020, 1, 2)) - 5], world.days[-1]),
            "answer_days": 5, "horizon_days": 5, "research": world.research, "make_specs": _specs, "benchmark": {},
            "folder": world.root / "tests" / "one" / "deploy", "train": world.trainer, "clock": lambda: NOW,
        } | changes  # fmt: skip
        return build_deploy_policy(**options)

    def test_other_settings_build_nothing(self, tested: World) -> None:
        world = tested
        with pytest.raises(PolicyMismatch, match="no two-period test"):
            self.deploy(world, test_folder=world.root / "tests" / "none")
        other = AllocationSetting(
            rule="grpo", values={"rounds": "5", "validation_days": "40", "baseline": "B3"},
            portfolios=SETTING.portfolios, seed=7, rebalance_days=10,
        )  # fmt: skip
        for changes, message in (
            ({"request": PolicyTestRequest(setting=other, seed_count=2)}, "setting"),
            ({"request": PolicyTestRequest(setting=SETTING, seed_count=3)}, "seeds"),
            ({"request": PolicyTestRequest(setting=dataclasses.replace(SETTING, seed=1), seed_count=2)}, "seeds"),
            ({"rounds": 3}, "rounds 3 differ from the 2"),
            ({"research": dataclasses.replace(world.research, fill_seeds=3)}, "research settings"),
        ):
            with pytest.raises(PolicyMismatch, match=message):
                self.deploy(world, **changes)
        assert world.trainer.calls == []
        assert not (world.root / "tests" / "one" / "deploy" / DEPLOY_FILE).exists()

    def test_a_failed_or_survivors_only_test_builds_nothing(self, tested: World) -> None:
        world = tested
        path = world.root / "tests" / "one" / TEST_FILE
        passed = json.loads(path.read_text(encoding="utf-8"))
        for changes, message in (
            ({"passed": False, "why": "the late test did not beat equal weight"}, "did not pass"),
            # 옛 판처럼 살아남은 종목뿐인 자료로 홀드아웃까지 돈 시험이나, 표시가 없는 시험.
            ({"early_data": SURVIVORS}, "only the survivors.*fill the delisted stocks"),
            ({"early_data": None}, "does not record the data before 2020"),
        ):
            path.write_text(json.dumps(passed | changes), encoding="utf-8")
            with pytest.raises(PolicyMismatch, match=message):
                self.deploy(world)
        assert world.trainer.calls == []

    def test_all_periods_with_walk_forward_predictions(self, tested: World) -> None:
        world = tested
        found = self.deploy(world)
        calls = world.trainer.calls
        assert [call["seed"] for call in calls] == [7, 8]
        for call in calls:
            assert call["validation"] is None and call["rounds"] == 2
            assert call["start"] == date(2020, 1, 2) and call["end"] == world.days[-1]
        assert found["performance"] is None and "already seen" in found["note"]
        assert found["based_on"]["test_id"] == "a" * 64 and found["based_on"]["late_passed"] is True
        assert found["based_on"]["early_data"] == FULL
        assert found["policy"] == "seeds/7/policy" and found["rounds"] == 2
        divergence = found["divergence"]
        assert divergence["seeds"] == [7, 8] and divergence["max_weight_gap"] == 0
        assert (world.root / "tests" / "one" / "deploy" / DEPLOY_FILE).exists()
        # 모든 구간이라도 그날의 자료로 배운 예측이 있으면 만들지 않는다.
        walked = world.walk(world.days[world.days.index(date(2020, 1, 2)) - 5], world.days[-1])
        for day in (world.days[-3], min(walked.model_days)):
            peeked = ForwardPredictions(predictions=walked.predictions, model_days={**walked.model_days, day: day})
            with pytest.raises(LearnedTooLate, match=f"prediction for {day}"):
                self.deploy(world, predictions=peeked, folder=world.root / "other")
        assert not (world.root / "other").exists()


def test_commands_refuse_an_unusable_trial(
    tmp_path: Path, settings: ResearchSettings, capsys: pytest.CaptureFixture
) -> None:
    """policy-test와 deploy-policy는 쓸 수 없는 운용 시도면 시세를 읽기 전에 2로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    from roboframework.experiments.cli import main

    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    common = [
        "--journal-dir", str(tmp_path / "journal"), "--settings", str(tmp_path / "settings.json"),
        "--data-dir", str(tmp_path / "data"), "--holdout-dir", str(tmp_path / "holdout"),
    ]  # fmt: skip
    assert main(["policy-test", "1", *common]) == 2
    assert main(["policy-test", "1", "--early-only", *common]) == 2
    assert main(["deploy-policy", "1", "--rounds", "2", *common]) == 2
    assert capsys.readouterr().err.count("error:") == 3
    # 앞 시험만 돌려 보기는 시험에만 있다.
    with pytest.raises(SystemExit):
        main(["deploy-policy", "1", "--rounds", "2", "--early-only", *common])
    assert not (tmp_path / "holdout").exists()


def _refuse() -> None:
    raise ValueError("not allowed")


class Command:
    """run_policy_command를 처음부터 끝까지 돌리는 기록, 시세, 가짜 예측과 학습.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(
        self, root: Path, research: ResearchSettings, experiment: Any, first: date = date(2019, 8, 1),
        closed: tuple[date, ...] = (),
    ) -> None:  # fmt: skip
        self.root = root
        self.closed = closed
        self.research = dataclasses.replace(research, gap_days=60, fill_model="triangular", fill_seeds=2)
        self.first = first
        made = experiment()
        self.answer_days = made.answer_days
        self.journal = ExperimentJournal(root / "journal")
        source = self.journal.begin(Proposal(experiment=made, reason="test", proposed_by="test"), self.research, NOW)
        days = list(_Data(first, closed).days)
        table = PredictionTable(prediction_name="p", days={day: {UP: 0.01, DOWN: -0.01} for day in days[-30:]})
        self.journal.save_predictions(source, table, {day: {UP: 0.001, DOWN: -0.001} for day in days[-30:]})
        self.journal.finish(
            source, finished_at=NOW, seconds=1.0,
            result={
                "comparison": {"adjusted_sharpe": 0.5}, "whole": {"start": days[-30].isoformat()},
                "folds": [{"validation_start": days[-30].isoformat(), "validation_end": days[-1].isoformat(),
                           "training_end": days[-40].isoformat()}],
                "prediction_fingerprint": table.fingerprint,
            },
        )  # fmt: skip
        self.allocations = ExperimentJournal(root / "allocations")
        trial = AllocationTrial(number=source, experiment_id=self.journal.read(source).experiment_id, setting=REAL)
        self.trial = self.allocations.begin(Proposal(experiment=trial, reason="test", proposed_by="test"), self.research, NOW)
        self.allocations.finish(
            self.trial, finished_at=NOW, seconds=1.0,
            result={"comparison": None, "whole": None, "folds": [], "allocation": {"rule": "grpo", "folds": []}},
        )  # fmt: skip
        self.trainer = _Trainer(_Whole())
        self.works: list[Any] = []
        self.loads = 0

    def load(self) -> _Data:
        self.loads += 1
        return _Data(self.first, self.closed)

    def run_in_process(self, work: Any) -> Any:
        """새 프로세스 대신: 예측의 일을 받아 그날보다 앞의 자료로 배운 것처럼 꾸민 예측을 낸다."""
        self.works.append(work)
        days = list(_Data(self.first, self.closed).days)
        lag = self.answer_days

        def walk(first: date, last: date) -> ForwardPredictions:
            span = [day for day in days if first <= day <= last]
            return _forward(span, lambda number: days[days.index(span[number]) - lag])

        horizon = experiment_from_json(work.args[1]).horizon_days
        if work.func is policy_test._predict_all:
            return walk(days[days.index(date(2020, 1, 2)) - horizon], days[-1])
        periods, last = work.args[2], work.args[4]
        # 진짜 예측과 같은 기간: 굴리기의 첫날보다 예측 기간만큼 앞에서 시작한다.
        early_span, later_span = prediction_spans(days, periods, horizon, last)
        trained = days[days.index(early_span[0]) - lag]
        early = _forward([day for day in days if early_span[0] <= day <= early_span[1]], lambda number: trained)
        return early, walk(*later_span)

    def run(self, **changes: Any) -> dict[str, Any]:
        options = {
            "allocations": self.allocations, "journal": self.journal, "settings": self.research,
            "load_data": self.load, "trial": self.trial, "seed_count": 2, "holdout_dir": self.root / "holdout",
            "folder": self.root / "policy_tests", "early_reason": None, "early_data": FULL,
            "clock": lambda: NOW, "train": self.trainer, "run_in_process": self.run_in_process,
        } | changes  # fmt: skip
        return run_policy_command(**options)


class TestCommand:
    """명령의 몸통(policy-test, --early-only, deploy-policy)을 가짜 시세로 처음부터 끝까지 돌린다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    @pytest.fixture
    def benchmarks(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[date, date]]:
        """run_benchmark를 부른 기간을 적는다(진짜 바구니를 그대로 굴린다)."""
        calls: list[tuple[date, date]] = []
        real = policy_test.run_benchmark

        def recorded(data: Any, start: date, end: date) -> Any:
            calls.append((start, end))
            return real(data, start, end)

        monkeypatch.setattr(policy_test, "run_benchmark", recorded)
        return calls

    def test_policy_test_and_deploy_policy_run_to_the_end(
        self, tmp_path: Path, settings: ResearchSettings, experiment: Any, benchmarks: list
    ) -> None:
        command = Command(tmp_path, settings, experiment)
        days = list(_Data().days)
        allowed: list[int] = []
        found = command.run(before_training=lambda: allowed.append(1))
        assert allowed == [1]
        assert set(found) >= {"early", "late", "rounds", "early_data"} and found["early_data"] == FULL
        # 바구니는 둘째 거래일 뒤의, 앞 시험을 굴리는 첫날부터 잰다.
        early_run_start = date.fromisoformat(found["periods"]["early_run"]["start"])
        assert benchmarks == [(early_run_start, days[-1])] and early_run_start > days[1]
        assert found["late"]["holdout_attempt_count"] == 1 and len(command.works) == 1
        # 끝난 시험은 예측하지 않고 그 결과를 낸다.
        assert command.run() == found and len(command.works) == 1
        # 배우지 못하게 막혀 있어도 끝난 시험은 그대로 보여 준다.
        assert command.run(before_training=_refuse) == found and len(command.works) == 1
        # 장부가 받지 않을 시험은 예측하기 전에 멈춘다.
        test_file = tmp_path / "policy_tests" / found["id"][:12] / TEST_FILE
        saved = json.loads(test_file.read_text(encoding="utf-8"))
        test_file.unlink()
        with pytest.raises(HoldoutAlreadyUsedError):
            command.run()
        assert len(command.works) == 1
        # 운용할 정책: 시험이 통과한 것으로 두고(가짜 규칙의 성적과 상관없이) 끝까지 만든다.
        test_file.write_text(json.dumps(saved | {"passed": True, "why": None}), encoding="utf-8")
        # 끝난 시험이 있어도 다시 배우는 일이므로, 막혀 있으면 시세를 읽기 앞에서 멈춘다.
        before = (command.loads, len(command.works), len(command.trainer.calls))
        with pytest.raises(ValueError, match="not allowed"):
            command.run(deploy=True, rounds=saved["rounds"]["chosen"], before_training=_refuse)
        assert (command.loads, len(command.works), len(command.trainer.calls)) == before
        assert not (test_file.parent / "deploy").exists()
        deployed = command.run(deploy=True, rounds=saved["rounds"]["chosen"])
        assert deployed["based_on"]["early_data"] == FULL and deployed["performance"] is None
        first_2020 = next(day for day in days if day >= date(2020, 1, 2))
        assert benchmarks[-1] == (first_2020, days[-1])
        assert command.works[-1].func is policy_test._predict_all

    def test_early_only_runs_to_the_end(
        self, tmp_path: Path, settings: ResearchSettings, experiment: Any, benchmarks: list
    ) -> None:
        command = Command(tmp_path, settings, experiment)
        found = command.run(early_data=SURVIVORS, early_only=True)
        assert found["early_only"] is True and found["passed"] is None and "late" not in found
        validation_end = date.fromisoformat(found["periods"]["validation"]["end"])
        assert benchmarks[0][1] == validation_end and command.works[0].args[4] == validation_end
        assert not (tmp_path / "holdout").exists()

    def test_stops_before_predicting(
        self, tmp_path: Path, settings: ResearchSettings, experiment: Any, benchmarks: list
    ) -> None:
        command = Command(tmp_path, settings, experiment)
        # 시세를 읽기 전에 알 수 있는 것: 앞 시험을 할 수 없음, 살아남은 종목뿐인 자료의 시험.
        with pytest.raises(EarlyTestUnavailable, match="no --early-start was given"):
            command.run(early_reason="no --early-start was given", early_data=None)
        with pytest.raises(EarlyTestUnavailable, match="only the survivors"):
            command.run(early_data=SURVIVORS)
        assert command.loads == 0 and command.works == []
        # 1월 1일이 쉬는 날이고 2020년 앞의 거래일이 워밍업만큼(60일)만 있으면 앞 시험이 시세의 첫날부터
        # 굴러야 해 첫 결정의 앞 거래일이 없다. 예측 앞에서 멈춘다.
        weekdays = _weekdays(date(2019, 1, 1), date(2019, 12, 31))
        short = Command(
            tmp_path / "short", settings, experiment, first=weekdays[-60], closed=(date(2020, 1, 1),)
        )
        with pytest.raises(ValueError, match="store one more trading day before it"):
            short.run()
        assert short.works == [] and benchmarks == [] and short.trainer.calls == []


def test_training_is_refused_before_anything_starts(
    tmp_path: Path, settings: ResearchSettings, experiment: Any
) -> None:
    """S64의 표시가 없으면 세 명령 모두 시세를 읽기 앞에서 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    command = Command(tmp_path, settings, experiment)
    for changes in ({}, {"early_only": True}, {"deploy": True, "rounds": 2}):
        with pytest.raises(ValueError, match="not allowed"):
            command.run(before_training=_refuse, **changes)
    assert command.loads == 0 and not command.works and not command.trainer.calls
    assert not (tmp_path / "holdout").exists() and not (tmp_path / "policy_tests").exists()
