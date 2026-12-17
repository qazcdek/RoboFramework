"""몫으로 나눈 매매: 고르는 날, 한 몫만 바뀜, 합치기, 첫날, 나누어떨어지지 않는 값.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    ModelStrategy,
    PredictionTable,
    TrancheSchedule,
    run_backtest,
    run_tranches,
    run_walk_forward,
)

NAME = "fake_prediction"
COSTS = RateCostModel(
    buy_fee_rate=Decimal("0.001"), sell_fee_rate=Decimal("0.001"), sell_tax_rate=Decimal("0.002")
)


def test_schedule_chooses_one_tranche_at_a_time() -> None:
    """20일에 네 몫이면 5일마다 하나씩이고, 물려받는 날은 모두 20일 안이다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    schedule = TrancheSchedule(horizon_days=20, count=4)
    assert (schedule.step_days, schedule.holding_days) == (5, 20)
    assert schedule.offsets == (0, 5, 10, 15)
    days = range(200)
    assert schedule.choice_days(days[:101]) == [85, 90, 95, 100]
    assert schedule.choice_days(days[:105]) == [85, 90, 95, 100]
    assert schedule.choice_days(days[:106]) == [90, 95, 100, 105]
    for stop in range(21, 60):
        assert min(schedule.choice_days(days[:stop])) >= stop - 20
    uneven = TrancheSchedule(horizon_days=63, count=4)
    assert (uneven.step_days, uneven.holding_days, uneven.offsets) == (15, 60, (0, 15, 30, 45))
    assert TrancheSchedule(horizon_days=20, count=1).choice_days(days[:105]) == [100]
    with pytest.raises(ValueError, match="cannot be split"):
        TrancheSchedule(horizon_days=3, count=4)
    with pytest.raises(ValueError, match="no choice"):
        schedule.choice_days(days[:15])


@pytest.fixture
def source(market_data: Callable, random_walk: Callable) -> object:
    """여덟 종목의 90일 시세. 한 종목은 매매하는 날에 쉰다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    prices = random_walk(8, 90)
    prices[list(prices)[3]][46:48] = [None, None]
    return market_data(prices)


@pytest.fixture
def strategies(source: object, fake_policy: Callable) -> Callable[..., list[ModelStrategy]]:
    """날마다 순위가 바뀌는 예측으로 두 종목씩 사는 몫들을 만드는 함수.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    items = list(source.prices)
    table = PredictionTable(
        prediction_name=NAME,
        days={
            day: {item: float((number * 3 + position) % 8) for number, item in enumerate(items)}
            for position, day in enumerate(source.days)
        },
    )

    def make(schedule: TrancheSchedule) -> list[ModelStrategy]:
        return [
            ModelStrategy(
                predictions=table,
                policy=fake_policy(),
                rebalance_days=schedule.holding_days,
                offset=offset,
            )
            for offset in schedule.offsets
        ]

    return make


def _arguments(source: object, cash: int = 100_000_000) -> dict[str, object]:
    return {
        "data": source,
        "start": source.days[32],
        "end": source.days[-1],
        "initial_cash": Decimal(cash),
        "cost_model": COSTS,
    }


def test_merged_result_is_the_sum_of_separate_accounts(
    source: object, strategies: Callable
) -> None:
    """몫마다 따로 돌린 것의 합과 같고, 고르는 날의 다음 날에만 한 몫이 매매한다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    parts = strategies(TrancheSchedule(horizon_days=20, count=4))
    merged = run_tranches(strategies=parts, **_arguments(source))
    alone = [
        run_backtest(strategy=part, **_arguments(source, 25_000_000))
        for part in strategies(TrancheSchedule(horizon_days=20, count=4))
    ]

    assert merged.initial_equity == 100_000_000
    assert merged.total_cost == sum(one.total_cost for one in alone) > 0
    for number, record in enumerate(merged.records):
        same = [one.records[number] for one in alone]
        for name in ("equity", "cash", "buy_amount", "sell_amount"):
            assert getattr(record, name) == sum(getattr(item, name) for item in same)
        assert sum(record.weights.values()) + record.cash / record.equity == pytest.approx(1)
        for item, weight in record.weights.items():
            held = sum(one.weights.get(item, Decimal(0)) * one.equity for one in same)
            assert float(weight) == pytest.approx(float(held / record.equity))
    items = set().union(*(one.holdings for one in alone))
    assert dict(merged.holdings) == {
        item: sum(one.holdings.get(item, 0) for one in alone) for item in items
    }
    assert merged.halted == {
        day: frozenset().union(*(one.halted.get(day, frozenset()) for one in alone))
        for day in sorted(set().union(*(one.halted for one in alone)))
    }

    # 첫날에는 네 몫이 모두 사고, 그 뒤에는 5일마다 그 차례의 몫만 사고판다.
    traded = [source.days.index(day) for day in merged.trades]
    assert traded == [32, *range(36, 90, 5)]
    assert float(merged.records[0].cash / merged.records[0].equity) < 0.02
    for number, position in enumerate(range(36, 90, 5)):
        day = source.days[position]
        # 35일째는 나머지가 15인 넷째 몫의 차례다.
        turn = (3 + number) % 4
        assert [day in one.trades for one in alone] == [part == turn for part in range(4)]
        assert merged.trades[day] == alone[turn].trades[day]


def test_one_tranche_is_the_undivided_strategy(source: object, strategies: Callable) -> None:
    """몫이 하나면 나누지 않은 것과 완전히 같다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    whole = strategies(TrancheSchedule(horizon_days=20, count=1))
    (undivided,) = strategies(TrancheSchedule(horizon_days=20, count=1))
    assert run_tranches(strategies=whole, **_arguments(source)) == run_backtest(
        strategy=undivided, **_arguments(source)
    )


def test_cash_that_does_not_divide_is_kept(source: object, strategies: Callable) -> None:
    """나누고 남은 돈도 잃지 않고, 너무 적은 돈이나 빈 목록은 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    parts = strategies(TrancheSchedule(horizon_days=21, count=3))
    result = run_tranches(strategies=parts, **_arguments(source, 100_000_001))
    assert result.initial_equity == 100_000_001
    with pytest.raises(ValueError, match="too small"):
        run_tranches(strategies=parts, **_arguments(source, 2))
    with pytest.raises(ValueError, match="must not be empty"):
        run_tranches(strategies=[], **_arguments(source))
    with pytest.raises(TypeError, match="Strategy"):
        run_tranches(strategies=[None], **_arguments(source))


def test_walk_forward_and_references_use_tranches(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """실험과 견줄 기준이 날마다 한 몫씩 고르고, 예측은 몫의 수와 관계없이 같다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, 280))

    def call(count: int) -> object:
        return run_walk_forward(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(),
            settings=settings(tranche_count=count),
        )

    one, four = call(1), call(4)
    for day in one.returns:
        assert one.predictions.on(day) == four.predictions.on(day)
    # 5일을 네 몫으로 나누면 날마다 한 몫씩 고른다.
    assert four.comparison.choice_count == 40 + 3
    assert len(four.comparison.backtest.trades) == 40
    assert len(one.comparison.backtest.trades) <= 9
    low = four.comparison.references.low_volatility.metrics
    assert low.average_holdings >= 3
    assert low != one.comparison.references.low_volatility.metrics
    assert four.comparison.references.kospi.metrics == one.comparison.references.kospi.metrics
    assert four.folds[0].validation.selection.pair_count > (
        one.folds[0].validation.selection.pair_count
    )
    with pytest.raises(ValueError, match="cannot be split"):
        call(6)
