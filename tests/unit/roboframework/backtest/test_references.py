"""견줄 기준: KOSPI, 같은 비중, 변동성이 낮은 종목을 실험과 같은 날과 비용으로.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    BacktestResult,
    PastMarketData,
    TrancheSchedule,
    adjusted_sharpe,
    references,
    run_backtest,
    run_benchmark,
    run_tranches,
)
from roboframework.backtest.comparison import choose_largest
from roboframework.backtest.references import run_references
from roboframework.market import AssetClass, Instrument, Market

DAYS = 130


@pytest.fixture
def prices() -> dict[Instrument, list[tuple[int, int]]]:
    """번호가 클수록 많이 흔들리는 여섯 종목.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    result = {}
    for number in range(6):
        item = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        generator = random.Random(number)
        close, series = 100_000, []
        for _ in range(DAYS):
            opening = close
            close = round(close * (1 + generator.gauss(0.001, 0.005 * (number + 1))))
            series.append((opening, close))
        result[item] = series
    return result


def test_low_volatility_is_the_same_strategy_by_hand(
    prices: dict, market_data: Callable, strategy: Callable, settings: Callable
) -> None:
    """변동성이 가장 낮은 두 종목을 실험과 같은 비용으로 산 것과 같고, 같은 전략이면 상관이 1이다.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """
    source = market_data(prices, index=[1000 + day for day in range(DAYS)])
    data = PastMarketData(source, source.days[-1])
    fees = RateCostModel(
        buy_fee_rate=Decimal("0.001"),
        sell_fee_rate=Decimal("0.001"),
        sell_tax_rate=Decimal("0.002"),
    )
    chosen = settings(holding_count=2, cost_model=fees)
    start, end = source.days[90], source.days[-1]
    calmest = list(prices)[:2]

    def by_hand(days: int) -> object:
        own = strategy(lambda market: dict.fromkeys(calmest, "0.5"))
        own.trades_after = lambda market: (len(market.trading_days()) - 1) % days == 0
        return run_backtest(
            data=source,
            strategy=own,
            start=start,
            end=end,
            initial_cash=chosen.initial_cash,
            cost_model=fees,
        )

    benchmark = run_benchmark(data, start, end)
    backtest = by_hand(7)
    schedule = TrancheSchedule(horizon_days=7, count=1)
    found = run_references(data, chosen, backtest, schedule=schedule, benchmark=benchmark)

    low = found.low_volatility
    assert low.metrics == backtest.metrics != by_hand(20).metrics
    assert low.excess_correlation == pytest.approx(1)
    assert low.metrics.turnover > 0
    assert found.equal_weight.excess_correlation < 0.9
    assert found.equal_weight.metrics.average_holdings == 6
    assert found.kospi.total_return == pytest.approx(1129 / 1089 - 1)
    assert found.kospi.excess_correlation is None
    assert found.kospi.adjusted_sharpe == pytest.approx(
        adjusted_sharpe(
            {
                day: (1000 + source.days.index(day)) / (999 + source.days.index(day)) - 1
                for day in benchmark
            },
            benchmark,
        )
    )


def test_equal_weight_holds_everything_it_chose(
    market_data: Callable,
    random_walk: Callable,
    strategy: Callable,
    settings: Callable,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """종목이 바뀌고 거래가 멈춰도, 살 수 있는 200종목을 모두 담고 현금이 거의 없다.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """
    prices = random_walk(230, DAYS)
    for number, series in enumerate(prices.values()):
        # 열 종목 가운데 하나는 고르는 날과 사는 날이 낀 엿새를 저마다 다른 때에 쉰다.
        if number % 10 == 0:
            first = 66 + number // 4
            series[first : first + 6] = [None] * 6
    source = market_data(prices)
    data = PastMarketData(source, source.days[-1])
    start, end = source.days[70], source.days[-1]
    chosen = settings()
    assert chosen.skip_threshold == Decimal("0.005")
    idle = run_backtest(
        data=data,
        strategy=strategy(lambda market: {}),
        start=start,
        end=end,
        initial_cash=chosen.initial_cash,
        cost_model=chosen.cost_model,
    )
    runs: list[BacktestResult] = []

    def record(**arguments: object) -> BacktestResult:
        runs.append(run_tranches(**arguments))
        return runs[-1]

    monkeypatch.setattr(references, "run_tranches", record)
    found = run_references(
        data,
        chosen,
        idle,
        schedule=TrancheSchedule(horizon_days=5, count=1),
        benchmark=run_benchmark(data, start, end),
    )
    result = next(run for run in runs if run.metrics == found.equal_weight.metrics)

    universes, unavailable = [], 0
    for position in range(71, DAYS, 5):
        members = set(choose_largest(PastMarketData(source, source.days[position - 1])))
        assert len(members) == 200
        universes.append(members)
        open_today = {item for item in members if prices[item][position] is not None}
        unavailable += len(members - open_today)
        record_of_day = result.records[position - 70]
        assert open_today <= record_of_day.weights.keys()
        # 그날 거래가 없어 사지 못한 종목의 몫만 현금이다.
        missing = len(members - record_of_day.weights.keys())
        assert float(record_of_day.cash / record_of_day.equity) <= missing / 200 + 0.001
    assert len(universes[0] - universes[-1]) >= 10
    assert unavailable > 0
    assert found.equal_weight.metrics.average_cash_ratio < 0.005
