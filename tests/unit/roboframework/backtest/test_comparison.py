"""기준 바구니, 시장 영향을 뺀 성과, 실력 없는 실험이 넘지 못하는 우연의 기준.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
import statistics
from collections.abc import Callable
from datetime import date, timedelta
from itertools import pairwise

import pytest

from roboframework.backtest import adjusted_sharpe, chance_threshold, run_benchmark
from roboframework.market import AssetClass, Instrument, Market

DAYS = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(252)]


def _dated(values: list[float]) -> dict[date, float]:
    return dict(zip(DAYS, values, strict=False))


def test_benchmark_is_the_equal_weight_of_stocks(
    market_data: Callable, random_walk: Callable
) -> None:
    """ETF를 빼고 같은 비중으로 사서 20거래일마다 다시 맞춘 수익률이다.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    prices = random_walk(3, 60)
    etf = Instrument(market=Market.KR, symbol="900000", asset_class=AssetClass.ETF)
    rising = [(1000 * (day + 1), 1000 * (day + 1)) for day in range(60)]
    source = market_data(prices | {etf: rising})
    found = run_benchmark(source, source.days[25], source.days[50])

    # 25일째 시가에 처음 사고, 40일째에 다시 골라 41일째 시가에 맞춘다.
    value, shares, expected = 1.0, {}, []
    for position in range(25, 51):
        before = value
        if position in (25, 41):
            opening = sum(shares[i] * prices[i][position][0] for i in shares) if shares else value
            shares = {i: opening / 3 / series[position][0] for i, series in prices.items()}
        value = sum(shares[i] * prices[i][position][1] for i in prices)
        expected.append(value / before - 1)
    assert list(found) == list(source.days[25:51])
    assert list(found.values()) == pytest.approx(expected, abs=1e-8)


def test_benchmark_keeps_the_largest_two_hundred(market_data: Callable) -> None:
    """거래대금이 큰 200종목만 담고, 그날 거래가 없던 종목은 빼며, 뒤의 시세를 보지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    prices = {}
    for number in range(203):
        item = Instrument(
            market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
        )
        # 값이 작은 앞의 두 종목만 오르고, 가장 큰 종목은 고르는 날에 거래가 없다.
        base = 1000 + number
        rise = 2 if number < 2 else 1
        prices[item] = [(base, base)] * 3 + [(base, base * rise)]
    prices[item][0] = None
    source = market_data(prices)
    found = run_benchmark(source, source.days[1], source.days[3])
    assert list(found.values()) == pytest.approx([0, 0, 0], abs=1e-8)


def test_market_movement_is_removed() -> None:
    """바구니를 따라 움직인 몫은 성과가 아니고, 현금만 들면 0이다.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    generator = random.Random(1)
    market = [generator.gauss(0.002, 0.01) for _ in DAYS]
    noise = [generator.gauss(0, 0.005) for _ in DAYS]
    base = adjusted_sharpe(_dated(noise), _dated(market))
    mixed = [0.6 * a + b for a, b in zip(market, noise, strict=True)]
    assert adjusted_sharpe(_dated(mixed), _dated(market)) == pytest.approx(base)
    better = [value + 0.001 for value in mixed]
    assert adjusted_sharpe(_dated(better), _dated(market)) > base + 1
    assert adjusted_sharpe(_dated([0.0] * 252), _dated(market)) == 0

    # 손으로 푼 예: x = -1, 0, 1, 2이고 y = 1, 1, 2, 4이면 α = 1.5, β = 1, 나머지 제곱합은 1이다.
    by_hand = adjusted_sharpe(
        _dated([1.0, 1.0, 2.0, 4.0]), _dated([-1.0, 0.0, 1.0, 2.0]), annualization=1
    )
    assert by_hand == pytest.approx(1.5 / (1 / 2) ** 0.5)

    # 바구니가 움직이지 않으면 보통의 평균 ÷ 흩어진 정도다.
    still = adjusted_sharpe(_dated([0.1, 0.2, 0.3]), _dated([0.0] * 3), annualization=1)
    assert still == pytest.approx(0.2 / 0.02**0.5)
    with pytest.raises(ValueError, match="same days"):
        adjusted_sharpe(_dated([0.1] * 3), _dated([0.1] * 4))
    with pytest.raises(ValueError, match="at least 3"):
        adjusted_sharpe(_dated([0.1] * 2), _dated([0.1] * 2))


def test_threshold_grows_with_trials() -> None:
    """설계에 적은 값이고, 시도끼리 많이 다르면 높아지되 비슷하다고 낮아지지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    found = [round(chance_threshold(count, []), 2) for count in (1, 20, 100, 1000)]
    assert found == [1.64, 2.8, 3.28, 3.88]
    assert chance_threshold(20, [0.1, 0.1001]) == chance_threshold(20, [])
    assert chance_threshold(20, [0.0, 4.0]) == pytest.approx(
        chance_threshold(20, []) * statistics.stdev([0.0, 4.0])
    )
    with pytest.raises(ValueError):
        chance_threshold(0, [])


@pytest.mark.parametrize("drift", [-0.0015, 0.0, 0.0015])
def test_unskilled_experiments_rarely_beat_chance(drift: float) -> None:
    """난수로 고른 실험 20개 가운데 가장 좋은 것이 기준을 넘는 비율이 10%를 넘지 않는다.

    @doc: knowledge/semantic/design/Models.md#1111-필요한-변경과-만드는-순서
    """
    repeats, trials, stocks, held = 100, 20, 40, 8
    generator = random.Random(7)
    beaten = 0
    for _ in range(repeats):
        returns = []
        for _ in DAYS:
            move = generator.gauss(drift, 0.01)
            returns.append([move + generator.gauss(0, 0.02) for _ in range(stocks)])
        benchmark = _dated([statistics.fmean(row) for row in returns])
        scores = []
        for _ in range(trials):
            # 실험마다 주식을 드는 몫도 다르다.
            share = generator.uniform(0.3, 1) / held
            own: list[float] = []
            for first, stop in pairwise(range(0, 252 + 21, 21)):
                picked = generator.sample(range(stocks), held)
                own += [share * sum([row[i] for i in picked]) for row in returns[first:stop]]
            scores.append(adjusted_sharpe(_dated(own), benchmark))
        beaten += max(scores) > chance_threshold(trials, scores)
    assert beaten / repeats <= 0.1
