"""모델과 정책을 묶은 전략: 종목군 전체, 고르는 날, 미래 차단, 다시 쓰기, 빈 종목군.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import ModelStrategy, PastMarketData, run_backtest
from roboframework.features import RISK_FREE_FEATURE, DailySeries, compute_features
from roboframework.market import Currency
from roboframework.models import TargetWeights

DAYS = 190


@pytest.fixture
def decide(fake_model: Callable, fake_policy: Callable) -> Callable[..., TargetWeights]:
    """새 전략으로 시세의 한 날을 결정하는 함수.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """

    def run(source: object, position: int, rebalance_days: int = 20) -> TargetWeights:
        strategy = ModelStrategy(
            model=fake_model(), policy=fake_policy(), rebalance_days=rebalance_days
        )
        return strategy.decide(PastMarketData(source, source.days[position]))

    return run


def _plain_features(source: object, position: int) -> dict:
    """전략을 거치지 않고 전체 시세로 계산한 그날의 통계량."""
    day = source.days[position]
    series = {
        instrument: DailySeries(
            days=source.days,
            closes=[Decimal(close) for _, close in prices],
            volumes=[Decimal(1000)] * len(prices),
            share_factors=[source.quotes(source.days[0])[instrument].share_factor] * len(prices),
        )
        for instrument, prices in source.prices.items()
    }
    rates = {day: source.risk_free_rate(day)}
    return compute_features(source.days, series, [day], rates=rates)[day]


def test_whole_universe_goes_into_one_observation(
    market_data: Callable, random_walk: Callable, fake_model: Callable, fake_policy: Callable
) -> None:
    """종목군을 거르지 않고 모델과 정책에 같은 통계량으로 넘긴다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    # 종목군이 200개로 잘리는 것까지 보려고 205종목을 쓴다.
    source = market_data(random_walk(205, 161))
    model, policy = fake_model(), fake_policy()
    ModelStrategy(model=model, policy=policy).decide(PastMarketData(source, source.days[160]))

    (observation,) = model.observations
    expected = _plain_features(source, 160)
    assert next(iter(expected.values()))[RISK_FREE_FEATURE] == pytest.approx(0.035 * 28 / 365)
    assert len(expected) == 200
    assert observation.features == expected
    assert list(observation.features) == list(expected)
    ((seen, forecast),) = policy.calls
    assert seen is observation
    assert forecast.predictions.keys() == expected.keys()


def test_choice_is_kept_until_the_next_rebalance_day(
    market_data: Callable, random_walk: Callable, fake_model: Callable, fake_policy: Callable
) -> None:
    """번호가 주기의 배수인 날에만 고르고, 다른 날은 시각만 바꿔 낸다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    source = market_data(random_walk(8, DAYS))
    model = fake_model()
    strategy = ModelStrategy(model=model, policy=fake_policy(), rebalance_days=20)
    whole = PastMarketData(source, source.days[-1])

    targets = []
    for position in range(145, 185):
        market = PastMarketData(whole, source.days[position])
        targets.append(strategy.decide(market))
        assert targets[-1].as_of == market.as_of
    chosen = [observation.as_of.date() for observation in model.observations]
    assert chosen == [source.days[position] for position in (140, 160, 180)]
    assert len({tuple(target.weights.items()) for target in targets[15:35]}) == 1


def test_later_prices_do_not_change_the_decision(
    market_data: Callable, random_walk: Callable, decide: Callable
) -> None:
    """다음 날 뒤의 시세를 바꿔도, 앞서 읽어 보관했어도 그날의 결정이 같다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    original, changed = random_walk(8, DAYS), random_walk(8, DAYS)
    other = random_walk(8, DAYS, seed=2)
    for instrument in changed:
        changed[instrument][161:] = other[instrument][161:]
    first, second = market_data(original), market_data(changed)
    assert decide(first, 160) == decide(second, 160)
    assert decide(first, 160, 1) != decide(first, 180, 1)

    whole = PastMarketData(second, second.days[-1])
    whole.daily_series()
    past = PastMarketData(whole, second.days[160])
    past_only = PastMarketData(first, first.days[160])
    assert past.daily_series() == past_only.daily_series()


def test_later_rates_do_not_change_the_decision(
    market_data: Callable, random_walk: Callable, decide: Callable
) -> None:
    """고르는 날의 금리만 쓰고 그 뒤의 금리는 결정을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    prices = random_walk(8, DAYS)
    first = market_data(prices)
    later = market_data(prices, rates=["3.5"] * 161 + ["9"] * (DAYS - 161))
    same_day = market_data(prices, rates=["3.5"] * 160 + ["9"] * (DAYS - 160))

    assert decide(first, 160) == decide(later, 160)
    assert decide(first, 160).weights != decide(same_day, 160).weights


def test_backtest_trades_only_after_choosing(
    market_data: Callable, random_walk: Callable, fake_model: Callable, fake_policy: Callable
) -> None:
    """매매는 첫 거래일과 고르는 날의 다음 거래일에만 있다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    source = market_data(random_walk(8, DAYS))
    result = run_backtest(
        data=source,
        strategy=ModelStrategy(model=fake_model(), policy=fake_policy(), rebalance_days=15),
        start=source.days[145],
        end=source.days[-1],
        initial_cash=Decimal(10_000_000),
        cost_model=ZeroCostModel(),
    )
    # 고른 종목이 그대로면 고르는 날에도 매매가 없을 수 있다.
    allowed = {source.days[position] for position in (145, 151, 166, 181)}
    assert set(result.trades) <= allowed
    assert len(result.trades) >= 3


def test_same_object_gives_the_same_result_again(
    market_data: Callable, random_walk: Callable, fake_model: Callable, fake_policy: Callable
) -> None:
    """다른 기간이나 다른 시세에 쓴 뒤에도 결과가 새 객체와 같다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    source = market_data(random_walk(8, DAYS))
    other = market_data(random_walk(8, DAYS, seed=2))

    def run(strategy: ModelStrategy, data: object, first: int, last: int) -> object:
        return run_backtest(
            data=data,
            strategy=strategy,
            start=data.days[first],
            end=data.days[last],
            initial_cash=Decimal(10_000_000),
            cost_model=ZeroCostModel(),
        )

    def new() -> ModelStrategy:
        return ModelStrategy(model=fake_model(), policy=fake_policy())

    used = new()
    late = run(used, source, 165, 185)
    assert late.trades
    for data, first, last in ((other, 165, 185), (source, 150, 185), (source, 165, 185)):
        assert run(used, data, first, last) == run(new(), data, first, last)
    assert run(used, source, 165, 185) == late


def test_no_universe_means_all_cash(
    market_data: Callable, random_walk: Callable, fake_model: Callable, fake_policy: Callable
) -> None:
    """이력이 모자란 날은 모델과 정책을 부르지 않고 모두 원화 현금이다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    source = market_data(random_walk(3, DAYS))
    model, policy = fake_model(), fake_policy()
    strategy = ModelStrategy(model=model, policy=policy)

    for position in (0, 1, 100, 139):
        market = PastMarketData(source, source.days[position])
        expected = TargetWeights(as_of=market.as_of, weights={}, cash={Currency.KRW: Decimal(1)})
        assert strategy.decide(market) == expected
    assert not model.observations
    assert not policy.calls
    assert strategy.decide(PastMarketData(source, source.days[140])).weights


def test_invalid_arguments_are_rejected(fake_model: Callable, fake_policy: Callable) -> None:
    """타입, 주기, 예측 대상이 맞지 않으면 만들지 못한다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    for change, error in (
        ({"model": fake_policy()}, TypeError),
        ({"policy": fake_model()}, TypeError),
        ({"rebalance_days": 0}, ValueError),
        ({"rebalance_days": True}, TypeError),
        ({"policy": fake_policy("other_prediction")}, ValueError),
    ):
        with pytest.raises(error):
            ModelStrategy(**({"model": fake_model(), "policy": fake_policy()} | change))
