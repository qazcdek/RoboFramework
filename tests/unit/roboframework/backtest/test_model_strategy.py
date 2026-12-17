"""예측 표로 고르는 전략: 고르는 날, 매매하는 날, 빈 날과 빠진 날, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    ModelStrategy,
    PastMarketData,
    PredictionTable,
    run_backtest,
)
from roboframework.market import Currency

NAME = "fake_prediction"


@pytest.fixture
def source(market_data: Callable, random_walk: Callable) -> object:
    """네 종목의 60일 시세.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return market_data(random_walk(4, 60))


def _table(source: object, days: list[int]) -> PredictionTable:
    """고르는 날마다 예측이 가장 높은 종목이 바뀌는 표."""
    items = list(source.prices)
    return PredictionTable(
        prediction_name=NAME,
        days={
            source.days[day]: {
                item: float((number + day // 10) % 4) for number, item in enumerate(items)
            }
            for day in days
        },
    )


def test_choice_comes_from_the_last_choice_day(source: object, fake_policy: Callable) -> None:
    """고르는 날의 예측 전체를 정책에 넘기고, 다른 날에는 시각만 바꾼다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    policy = fake_policy()
    table = _table(source, [20, 30])
    strategy = ModelStrategy(predictions=table, policy=policy, rebalance_days=10)
    items = list(source.prices)

    for position in range(20, 31):
        market = PastMarketData(source, source.days[position])
        target = strategy.decide(market)
        chosen = 30 if position == 30 else 20
        assert target.as_of == market.as_of
        observation, forecast = policy.calls[-1]
        assert observation.features.keys() == set(items)
        assert {i: p.value for i, p in forecast.predictions.items()} == table.on(
            source.days[chosen]
        )
        assert strategy.trades_after(market) is (position % 10 == 0)
        best = {item for item in items if table.on(source.days[chosen])[item] >= 2}
        assert target.weights.keys() == best


def test_backtest_trades_only_after_choosing(source: object, fake_policy: Callable) -> None:
    """첫날과 고르는 날의 다음 날에만 매매하고, 통계량을 위해 시세를 더 읽지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    result = run_backtest(
        data=source,
        strategy=ModelStrategy(
            predictions=_table(source, [20, 30, 40, 50]), policy=fake_policy(), rebalance_days=10
        ),
        start=source.days[25],
        end=source.days[55],
        initial_cash=Decimal(10_000_000),
        cost_model=ZeroCostModel(),
    )
    assert [source.days.index(day) for day in result.trades] == [25, 31, 41, 51]
    assert min(source.requested) == source.days[24]


def test_days_without_a_universe_are_cash(source: object, fake_policy: Callable) -> None:
    """종목군이 없던 날은 모두 현금이고, 표에 없는 날은 오류다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    strategy = ModelStrategy(
        predictions=PredictionTable(prediction_name=NAME, days={source.days[0]: {}}),
        policy=fake_policy(),
        rebalance_days=10,
    )
    target = strategy.decide(PastMarketData(source, source.days[5]))
    assert (target.weights, target.cash) == ({}, {Currency.KRW: Decimal(1)})
    with pytest.raises(ValueError, match="no prediction"):
        strategy.decide(PastMarketData(source, source.days[10]))


def test_invalid_arguments_are_rejected(source: object, fake_policy: Callable) -> None:
    """타입, 주기, 예측 이름, 통계량이 필요한 정책을 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    arguments = {"predictions": _table(source, [0]), "policy": fake_policy(), "rebalance_days": 5}
    for change, error in (
        ({"predictions": {}}, TypeError),
        ({"policy": None}, TypeError),
        ({"rebalance_days": 0}, ValueError),
        ({"rebalance_days": True}, TypeError),
        ({"policy": fake_policy("other")}, ValueError),
        ({"policy": fake_policy(features=("volatility",))}, ValueError),
    ):
        with pytest.raises(error):
            ModelStrategy(**(arguments | change))


def test_table_checks_and_fingerprint(source: object) -> None:
    """지문은 종목 순서와 관계없고 값 하나만 달라도 바뀐다. 틀린 표는 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#64-predictiontable
    """
    first, second = list(source.prices)[:2]
    day = source.days[0]

    def table(rows: dict, name: str = NAME) -> PredictionTable:
        return PredictionTable(prediction_name=name, days=rows)

    base = table({day: {first: 0.1, second: 0.2}})
    assert base.fingerprint == table({day: {second: 0.2, first: 0.1}}).fingerprint
    for other in (
        table({day: {first: 0.1, second: 0.2000000000000001}}),
        table({day + timedelta(days=1): {first: 0.1, second: 0.2}}),
        table({day: {first: 0.1, second: 0.2}}, "other"),
    ):
        assert other.fingerprint != base.fingerprint
    for rows, error in (
        ([], TypeError),
        ({day: {first: 1}}, TypeError),
        ({day: {"000001": 1.0}}, TypeError),
        ({day: {first: float("nan")}}, ValueError),
        ({source.days[1]: {}, day: {}}, ValueError),
    ):
        with pytest.raises(error):
            table(rows)
