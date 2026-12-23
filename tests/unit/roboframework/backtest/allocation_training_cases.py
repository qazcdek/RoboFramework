"""PyTorch를 가져오는 GRPO 학습 고리 테스트. 이름이 test_로 시작하지 않아 test_allocation_training이 새 프로세스에서만 돌린다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    PastMarketData,
    PortfolioSpec,
    TrainingRound,
    best_round,
    estimate_rewards,
    run_allocation,
    should_stop,
    train_allocation,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import AllocationPolicy, GrpoRule, GrpoSettings

UP = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
DOWN = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
DAYS = 100
TRAINING_END = 59
VALIDATION = (65, 79)
EVALUATION_START = 85


def _world(market_data: Callable, strategy: Callable, *, crash: int | None = None) -> tuple:
    """날마다 1% 오르는 종목만 담는 포트폴리오, 1% 내리는 종목만 담는 포트폴리오, 현금만 두는 포트폴리오.

    포트폴리오가 둘이면 바퀴의 절반쯤은 하나만 뽑혀(내리는 것만 있으면 현금이 답) 배우는 것이 흔들린다.
    crash를 주면 그 전에는 둘 다 오르고(1%, 0.5%) 그날부터 둘 다 1% 내린다(학습에서 배운 것이 검증에서 틀림).
    """
    rising, falling, high, low = [], [], 10_000.0, 10_000.0
    for day in range(DAYS):
        first, second = (0.01, -0.01) if crash is None else (0.01, 0.005) if day < crash else (-0.01, -0.01)
        rising.append((round(high), round(high * (1 + first))))
        falling.append((round(low), round(low * (1 + second))))
        high, low = high * (1 + first), low * (1 + second)
    data = market_data({UP: rising, DOWN: falling})

    def holding(instrument: Instrument) -> Callable:
        return lambda settings: [strategy(lambda market: {instrument: "1"})]

    specs = [
        PortfolioSpec(name="up", make=holding(UP)),
        PortfolioSpec(name="down", make=holding(DOWN)),
        PortfolioSpec(name="still", make=lambda settings: [strategy(lambda market: {})]),
    ]
    return data, specs


def _policy(**changes: object) -> AllocationPolicy:
    values = {"group_size": 4, "learning_rate": 0.01} | changes
    return AllocationPolicy(GrpoSettings(**values), seed=1, device="cpu")  # type: ignore[arg-type]


def _train(data: object, specs: list, policy: AllocationPolicy, **options: object) -> tuple[TrainingRound, ...]:
    arguments = {
        "data": PastMarketData(data, data.days[VALIDATION[1]]),
        "portfolios": specs,
        "policy": policy,
        "start": data.days[1],
        "end": data.days[TRAINING_END],
        "validation_start": data.days[VALIDATION[0]],
        "validation_end": data.days[VALIDATION[1]],
        "rounds": 3,
        "seed": 7,
        "initial_cash": Decimal(10**8),
        "cost_model": ZeroCostModel(),
        "market_index": None,
    } | options
    return train_allocation(**arguments)


def _evaluate(data: object, specs: list, policy: AllocationPolicy) -> float:
    """검증 구간 뒤의 날들의 보상의 평균(학습한 정책의 가장 그럴듯한 결정으로 굴림)."""
    result = run_allocation(
        data=PastMarketData(data, data.days[-1]),
        portfolios=specs,
        rule=GrpoRule(policy),
        start=data.days[1],
        end=data.days[-1],
        initial_cash=Decimal(10**8),
        cost_model=ZeroCostModel(),
        market_index=None,
        keep_history=False,
    )
    lines = [line for line in result.lines if line.day >= data.days[EVALUATION_START]]
    return estimate_rewards(lines)["reward"]["mean"]


def _without_time(rounds: tuple[TrainingRound, ...]) -> list[TrainingRound]:
    return [replace(item, seconds=0.0) for item in rounds]


class TestTraining:
    """바퀴가 돌고 기록되며, 같은 씨앗이면 같고, 저장한 것에서 이어 가며, 분명한 상황에서 배운다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    def test_rounds_are_recorded_and_repeat(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        called = []
        policy = _policy()
        rounds = _train(
            data, specs, policy, episode_days=20, on_round=lambda found, trained: called.append((found, trained))
        )
        assert [item.number for item in rounds] == [1, 2, 3]
        assert [found for found, _ in called] == list(rounds)
        assert all(trained is policy for _, trained in called)
        for item in rounds:
            assert item.decision_count >= 3
            assert set(item.portfolios) <= {"up", "down", "still"} and len(item.portfolios) >= 2
            # 에피소드는 학습 구간 안의 연속한 20거래일이다.
            first, last = data.days.index(item.start), data.days.index(item.end)
            assert 1 <= first and last <= TRAINING_END and last - first == 19
            assert item.seconds >= 0 and 0 <= item.clipped_share <= 1
            assert item.validation_reward == item.validation_reward and item.validation_error >= 0
            assert TrainingRound.from_document(item.to_document()) == item
        assert len({item.start for item in rounds}) > 1
        _check_best(rounds)
        again = _policy()
        assert _without_time(_train(data, specs, again, episode_days=20)) == _without_time(rounds)
        assert again.to_files() == policy.to_files()
        # 학습 구간이 에피소드보다 짧으면 학습 구간 전체다.
        whole = _train(data, specs, _policy(), rounds=1)
        assert (whole[0].start, whole[0].end) == (data.days[1], data.days[TRAINING_END])
        with pytest.raises(ValueError, match="validation"):
            _train(data, specs, _policy(), validation_start=data.days[TRAINING_END])

    def test_training_resumes_from_the_saved_round(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        saved = {}

        def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
            saved[found.number] = (found, trained.to_files())

        whole = _train(data, specs, _policy(), episode_days=30, on_round=keep)
        first, files = saved[1]
        resumed = _train(
            data, specs, AllocationPolicy.from_files(files, device="cpu"), history=(first,), episode_days=30
        )
        assert [item.number for item in resumed] == [1, 2, 3]
        assert resumed[0] == first
        # 바퀴의 난수는 번호로 정하므로 이어 간 바퀴도 같은 날과 포트폴리오를 뽑는다.
        assert [(item.start, item.end, item.portfolios) for item in resumed] == [
            (item.start, item.end, item.portfolios) for item in whole
        ]
        # 다 끝낸 기록을 주면 더 돌지 않는다.
        assert _train(data, specs, _policy(), history=whole) == whole
        with pytest.raises(ValueError, match="rounds"):
            _train(data, specs, _policy(), rounds=0)
        # 다른 씨앗으로 배운 바퀴는 이어 가지 않는다.
        with pytest.raises(ValueError, match="seed 7"):
            _train(data, specs, AllocationPolicy.from_files(files, device="cpu"), history=(first,), seed=8)

    def test_every_round_takes_at_least_two_portfolios(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data, specs = _world(market_data, strategy)
        two = specs[:2]
        rounds = _train(data, two, _policy(), rounds=6)
        assert all(sorted(item.portfolios) == ["down", "up"] for item in rounds)
        assert all(item.seed == 7 for item in rounds)
        # 셋이면 둘이나 셋이다. 하나뿐이면 그 하나다.
        assert all(len(item.portfolios) >= 2 for item in _train(data, specs, _policy(), rounds=6))
        assert all(item.portfolios == ("up",) for item in _train(data, specs[:1], _policy(), rounds=2))

    def test_learning_beats_the_first_policy(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        first = _evaluate(data, specs, _policy(group_size=8, learning_rate=0.003))
        policy = _policy(group_size=8, learning_rate=0.003)
        _train(data, specs, policy, rounds=8, patience=100)
        trained = _evaluate(data, specs, policy)
        # 오르는 포트폴리오에 맡기면 하루 보상이 약 0.0098이다. 처음 정책은 셋에 고르게 나눠 0 근처다.
        assert trained > first + 0.005


def _check_best(rounds: tuple[TrainingRound, ...]) -> None:
    """첫 바퀴는 최선이고, 그 뒤는 최선의 검증 보상 + 오차를 넘을 때만 최선이다."""
    best = None
    for item in rounds:
        expected = best is None or item.validation_reward > best.validation_reward + best.validation_error
        assert item.is_best == expected
        if expected:
            best = item


class TestChoosing:
    """검증 구간으로 최선 정책을 고르고 멈추며, 배운 정책은 포트폴리오 수가 달라도 굴린다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    def test_the_best_policy_stays_when_validation_gets_worse(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 학습 구간에서는 둘 다 오르고 검증 구간에서는 둘 다 내린다. 더 배워도 검증 보상이 나아지지 않는다.
        data, specs = _world(market_data, strategy, crash=TRAINING_END + 3)
        saved = {}

        def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
            if found.is_best:
                saved["best"] = (found, trained.to_files())

        policy = _policy(group_size=8, learning_rate=0.003)
        rounds = _train(data, specs, policy, rounds=12, patience=3, on_round=keep)
        _check_best(rounds)
        best = best_round(rounds)
        assert best is not None and saved["best"][0] == best
        later = rounds[best.number :]
        assert not any(item.is_best for item in later)
        assert min(item.validation_reward for item in later) < best.validation_reward
        # 최선이 3바퀴 동안 바뀌지 않아 12바퀴 전에 멈춘다.
        assert len(rounds) == best.number + 3 < 12
        assert should_stop(rounds, 3)
        # 최선 정책은 그 바퀴 뒤의 것이고, 더 배운 마지막 정책과 다르다.
        assert saved["best"][1] != policy.to_files()

    def test_a_policy_trained_on_three_runs_five(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        policy = _policy(group_size=8, learning_rate=0.003)
        _train(data, specs, policy, rounds=4, patience=100)

        def holding(instrument: Instrument) -> Callable:
            return lambda settings: [strategy(lambda market: {instrument: "1"})]

        five = [
            *specs,
            PortfolioSpec(name="up_too", make=holding(UP)),
            PortfolioSpec(name="down_too", make=holding(DOWN)),
        ]
        result = run_allocation(
            data=PastMarketData(data, data.days[-1]),
            portfolios=five,
            rule=GrpoRule(policy),
            start=data.days[1],
            end=data.days[-1],
            initial_cash=Decimal(10**8),
            cost_model=ZeroCostModel(),
            market_index=None,
            keep_history=False,
        )
        assert result.decisions and all(len(item.decision.weights) == 5 for item in result.decisions)
        assert set(result.lines[-1].weights) == {spec.name for spec in five}
        # 둘씩 같은 포트폴리오는 같은 입력이라 같은 몫을 받는다(Deep Sets는 순서와 이름을 보지 않음).
        last = result.decisions[-1].decision.weights
        assert abs(float(last["up"]) - float(last["up_too"])) < 1e-9
