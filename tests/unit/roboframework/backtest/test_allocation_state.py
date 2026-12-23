"""운용 층의 시장 상태 셋과 놀람: 손으로 계산한 값, 모르면 None, 그날 뒤를 읽지 않음.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
import statistics
from collections.abc import Callable
from datetime import date, timedelta
from fractions import Fraction

import pytest

from roboframework.backtest import PastMarketData, measure_market_state, measure_surprise
from roboframework.market import AssetClass, Instrument, Market

X = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
Y = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
Z = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)


def _walk(count: int, seed: int, start: int = 10_000) -> list[int]:
    generator = random.Random(seed)
    values, value = [], start
    for _ in range(count):
        value = max(100, round(value * (1 + generator.gauss(0, 0.02))))
        values.append(value)
    return values


class TestMarketState:
    """지수 변동성, 장기 추세, 평균 상관.

    @doc: knowledge/semantic/design/Backtest.md#6151-시장-상태와-놀람
    """

    def test_index_values_by_hand(self, market_data: Callable) -> None:
        index = _walk(130, 7)
        data = market_data({X: [(100, 100)] * 130}, named={"KOSPI200": index})
        state = measure_market_state(PastMarketData(data, data.days[-1]), correlation_days=3, rank_days=3)
        returns = [after / before - 1 for before, after in zip(index, index[1:])]
        recent = returns[-20:]
        assert state.index_volatility == pytest.approx(math.sqrt(252 / 20 * sum(r * r for r in recent)))
        expected = math.log(index[-1] / statistics.fmean(index[-120:])) / (
            statistics.stdev(returns[-120:]) * math.sqrt(120)
        )
        assert state.trend == pytest.approx(expected)

    def test_unknown_values_are_none(self, market_data: Callable) -> None:
        index = _walk(130, 7)
        index[-5] = None
        data = market_data({X: [(100, 100)] * 130}, named={"KOSPI200": index})
        state = measure_market_state(PastMarketData(data, data.days[-1]))
        # 지수가 하루 비고, 종목은 하나뿐이라 상관을 낼 수 없다.
        assert (state.index_volatility, state.trend, state.average_correlation) == (None, None, None)
        short = market_data({X: [(100, 100)] * 30, Y: [(100, 100)] * 30}, named={"KOSPI200": [100] * 30})
        state = measure_market_state(PastMarketData(short, short.days[-1]))
        assert state.index_volatility is None and state.trend is None
        missing = market_data({X: [(100, 100)] * 130})
        assert measure_market_state(PastMarketData(missing, missing.days[-1])).index_volatility is None
        assert measure_market_state(PastMarketData(missing, missing.days[-1]), index=None).trend is None

    def test_average_correlation_of_two_stocks_is_their_correlation(self, market_data: Callable) -> None:
        first, second = _walk(80, 1), _walk(80, 2)
        # Z는 거래대금이 가장 작아 순위 종목 둘에 들지 않는다.
        prices = {
            X: [(value, value) for value in first],
            Y: [(value, value) for value in second],
            Z: [(1, value // 1000 + 1) for value in _walk(80, 3)],
        }
        data = market_data(prices)
        state = measure_market_state(PastMarketData(data, data.days[-1]), index=None, rank_size=2)
        paths = [
            [after / before - 1 for before, after in zip(values[-61:], values[-60:])]
            for values in (first, second)
        ]
        assert state.average_correlation == pytest.approx(statistics.correlation(*paths))

    def test_split_keeps_returns_and_later_days_are_not_read(self, market_data: Callable) -> None:
        first, second = _walk(80, 1), _walk(80, 2)
        halved = [value if day < 70 else value // 2 for day, value in enumerate(first)]
        plain = market_data({X: [(v, v) for v in first], Y: [(v, v) for v in second]})
        split = market_data(
            {X: [(v, v) for v in halved], Y: [(v, v) for v in second]},
            factors={(X, 70): Fraction(2)},
        )
        values = [
            measure_market_state(PastMarketData(data, data.days[-1]), index=None).average_correlation
            for data in (plain, split)
        ]
        assert values[0] == pytest.approx(values[1], abs=1e-3)
        # 그날 뒤의 시세를 바꿔도 그날의 값은 같다.
        changed = market_data({X: [(v, v) for v in first[:75] + [1] * 5], Y: [(v, v) for v in second]})
        day = plain.days[74]
        assert measure_market_state(PastMarketData(plain, day), index=None) == measure_market_state(
            PastMarketData(changed, day), index=None
        )
        with pytest.raises(TypeError, match="PastMarketData"):
            measure_market_state(plain)
        with pytest.raises(ValueError, match="volatility_days"):
            measure_market_state(PastMarketData(plain, day), volatility_days=0)


def test_surprise_by_hand() -> None:
    """날마다 net_return − 전날의 premium_per_day의 평균과 표본 표준편차.

    @doc: knowledge/semantic/design/Backtest.md#6151-시장-상태와-놀람
    """
    days = [date(2024, 1, 2) + timedelta(days=offset) for offset in range(5)]
    lines = [
        {"day": day.isoformat(), "holdings": {"000001": 0.5, "000002": 0.25}, "net_return": value}
        for day, value in zip(days, (0.01, 0.02, -0.01, 0.0, 0.03))
    ]
    predictions = {
        days[0]: {X: 0.05, Y: 0.02},
        days[1]: {X: 0.01},
        # days[2]에는 예측이 없어 그 다음 날은 뺀다.
        days[3]: {Z: 0.04},  # 담은 종목의 예측이 없다.
    }
    found = measure_surprise(lines, predictions, horizon_days=5)
    # 전날의 전망: (0.5 × 0.05 + 0.25 × 0.02) ÷ 0.75 ÷ 5 = 0.008, 0.01 ÷ 5 = 0.002.
    values = [0.02 - 0.008, -0.01 - 0.002]
    assert found == pytest.approx((statistics.fmean(values), statistics.stdev(values)))
    assert measure_surprise(lines, predictions, horizon_days=5, days=1) is None
    assert measure_surprise(lines, None, horizon_days=5) is None
