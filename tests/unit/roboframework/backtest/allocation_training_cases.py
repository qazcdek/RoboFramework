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
    estimate_rewards,
    run_allocation,
    train_allocation,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import AllocationPolicy, GrpoRule, GrpoSettings

UP = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
DOWN = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
DAYS = 80
TRAINING_END = 59
EVALUATION_START = 65


def _world(market_data: Callable, strategy: Callable) -> tuple:
    """날마다 1% 오르는 종목만 담는 포트폴리오, 1% 내리는 종목만 담는 포트폴리오, 현금만 두는 포트폴리오.

    포트폴리오가 둘이면 바퀴의 절반쯤은 하나만 뽑혀(내리는 것만 있으면 현금이 답) 배우는 것이 흔들린다.
    """
    rising, falling, high, low = [], [], 10_000.0, 10_000.0
    for _ in range(DAYS):
        rising.append((round(high), round(high * 1.01)))
        falling.append((round(low), round(low * 0.99)))
        high, low = high * 1.01, low * 0.99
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
        "data": PastMarketData(data, data.days[TRAINING_END]),
        "portfolios": specs,
        "policy": policy,
        "start": data.days[1],
        "end": data.days[TRAINING_END],
        "rounds": 3,
        "seed": 7,
        "initial_cash": Decimal(10**8),
        "cost_model": ZeroCostModel(),
        "market_index": None,
    } | options
    return train_allocation(**arguments)


def _evaluate(data: object, specs: list, policy: AllocationPolicy) -> float:
    """학습 구간 뒤의 날들의 보상의 평균(학습한 정책의 가장 그럴듯한 결정으로 굴림)."""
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
        rounds = _train(data, specs, policy, on_round=lambda found, trained: called.append((found, trained)))
        assert [item.number for item in rounds] == [1, 2, 3]
        assert [found for found, _ in called] == list(rounds)
        assert all(trained is policy for _, trained in called)
        for item in rounds:
            assert item.decision_count >= 10
            assert set(item.portfolios) <= {"up", "down", "still"} and len(item.portfolios) >= 2
            assert data.days[1] <= item.start <= data.days[5]
            assert item.seconds >= 0 and 0 <= item.clipped_share <= 1
            assert TrainingRound.from_document(item.to_document()) == item
        again = _policy()
        assert _without_time(_train(data, specs, again)) == _without_time(rounds)
        assert again.to_files() == policy.to_files()

    def test_training_resumes_from_the_saved_round(self, market_data: Callable, strategy: Callable) -> None:
        data, specs = _world(market_data, strategy)
        saved = {}

        def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
            saved[found.number] = (found, trained.to_files())

        whole = _train(data, specs, _policy(), on_round=keep)
        first, files = saved[1]
        resumed = _train(data, specs, AllocationPolicy.from_files(files, device="cpu"), history=(first,))
        assert [item.number for item in resumed] == [1, 2, 3]
        assert resumed[0] == first
        # 바퀴의 난수는 번호로 정하므로 이어 간 바퀴도 같은 날과 포트폴리오를 뽑는다.
        assert [(item.start, item.portfolios) for item in resumed] == [
            (item.start, item.portfolios) for item in whole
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
