"""종목 사이의 순위가 든 식의 값 테스트.

@doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
"""

import math
import random
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import (
    DailySeries,
    PartChoice,
    StockHistory,
    compute_selected_features,
    parse_formula,
)
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar
from roboframework.market import AssetClass, Instrument, Market

type Bar = tuple[float, float] | None  # 종가와 거래량. 시가·고가·저가는 종가에서 만든다.
type Stock = tuple[list[Bar], dict[int, Fraction]]

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(220)]
# 순위가 안쪽, 바깥쪽, 겹쳐 든 식. 번호는 WorldQuant 101의 것이다.
FORMULAS = [
    "rank(returns)",
    "-correlation(rank(open), rank(volume), 10)",  # 3
    "-ts_rank(rank(low), 9)",  # 4
    # 15번. 종목이 적으면 3일 동안 순위가 같은 일이 잦아 상관의 기간을 늘렸다.
    "-sum(rank(correlation(rank(high), rank(volume), 8)), 3)",
    "rank(stddev(close, 20)) * correlation(high, volume, 10)",
    "min(rank(decay_linear(rank(open)+rank(low)-(rank(high)+rank(close)), 8)),"
    " ts_rank(decay_linear(correlation(ts_rank(close,8), ts_rank(mean(value,60),20), 8), 6), 2))",
    "rank(ts_max(returns,20)) * rank(volume/mean(volume,60))",
]


def _series(stock: Stock) -> DailySeries:
    bars, factors = stock

    def column(index: int, share: float = 1) -> list[Decimal | None]:
        return [None if bar is None else Decimal(str(bar[index] * share)) for bar in bars]

    return DailySeries(
        days=DAYS[: len(bars)],
        closes=column(0),
        volumes=column(1),
        share_factors=[factors.get(day, Fraction(1)) for day in range(len(bars))],
        opens=column(0, 0.99),
        highs=column(0, 1.02),
        lows=column(0, 0.97),
    )


def _tracks(stocks: Sequence[Stock], size: int = 200) -> list[StockTrack]:
    calendar = Calendar(DAYS[: len(stocks[0][0])])
    tracks = [StockTrack(AlignedSeries(calendar, _series(stock))) for stock in stocks]
    MarketTrack(tracks, size=size)
    return tracks


def _values(
    text: str, stocks: Sequence[Stock], position: int, size: int = 200
) -> list[float | None]:
    """종목마다의 그날 값. 그날 거래가 없던 종목은 None."""
    formula = parse_formula(text)
    return [
        None
        if track.aligned.closes[position] is None
        else StockHistory(track, position, formula.window).evaluate(formula)
        for track in _tracks(stocks, size)
    ]


def _steady(*days: Bar) -> Stock:
    """앞을 같은 값으로 채워 61일이 되게 한 종목."""
    first = next(bar for bar in days if bar is not None)
    return [first] * (61 - len(days)) + list(days), {}


def _random_stocks(count: int, days: int, seed: int) -> list[Stock]:
    rng = random.Random(seed)
    stocks: list[Stock] = []
    for _ in range(count):
        price, volume = rng.uniform(6_000, 7_000), rng.uniform(9_000, 20_000)
        bars: list[Bar] = []
        factors: dict[int, Fraction] = {}
        for day in range(days):
            if rng.random() < 0.004:
                factors[day] = rng.choice((Fraction(6, 5), Fraction(1, 2)))
                price, volume = price / float(factors[day]), volume * float(factors[day])
            price *= 1 + rng.gauss(0, 0.03)
            traded = (round(price, 4), float(round(volume * rng.uniform(0.3, 2)) + 1))
            bars.append(None if rng.random() < 0.02 else traded)
        stocks.append((bars, factors))
    return stocks


def _close(one: list[float | None], other: list[float | None]) -> bool:
    return all(
        (a is None) == (b is None)
        and (a is None or b is None or math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12))
        for a, b in zip(one, other, strict=True)
    )


class TestRank:
    """rank: 그날의 순위 종목들 사이의 자리.

    @doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
    """

    def test_by_hand(self) -> None:
        # 오늘 수익률은 10%, -10%, 10%, 0%다. 같은 값은 반만 센다.
        stocks = [_steady((100, 10), (close, 10)) for close in (110, 90, 110, 100)]
        assert _values("rank(returns)", stocks, 60) == [0.75, 0.125, 0.75, 0.375]

    def test_stock_outside_the_ranked_stocks_has_a_place(self) -> None:
        # 거래대금이 큰 둘만 순위 종목이다.
        stocks = [_steady((100, 900), (110, 900)), _steady((100, 800), (90, 800))]
        stocks += [_steady((100, 5), (close, 5)) for close in (120, 100, 80)]
        assert _values("rank(returns)", stocks, 60, size=2) == [0.75, 0.25, 1.0, 0.5, 0.0]

    def test_ranked_stocks_are_chosen_day_by_day(self) -> None:
        # 0번은 마지막 날에만 거래대금이 커져, 어제의 순위 종목은 1번과 2번이다.
        stocks = [
            _steady((100, 1), (100, 1), (100, 10**9)),
            _steady((100, 50), (101, 50), (101, 50)),
            _steady((100, 40), (99, 40), (99, 40)),
        ]
        market = _tracks(stocks, size=2)[0].market
        assert market is not None
        assert market.members(59) == (1, 2)
        assert market.members(60) == (0, 1)
        # 어제의 순위에서 0번은 순위 종목이 아니지만 둘 사이에 놓인다.
        text = "delay(rank(close/delay(close,1)),1)"
        assert _values(text, stocks, 60, size=2) == [0.5, 0.75, 0.25]

    def test_delisted_stock_stays_in_past_ranks(self) -> None:
        stocks = [_steady((100, 10), (close, 10), (100, 10)) for close in (103, 102, 101)]
        gone = _steady((100, 10), (109, 10), None)
        values = _values("delay(rank(close/delay(close,1)),1)", [*stocks, gone], 60)
        assert values == [0.625, 0.375, 0.125, None]

    def test_too_few_values(self) -> None:
        # 어제와 값이 같은 종목은 0으로 나누게 되어 값이 없다. 3분의 2가 있어야 한다.
        stocks = [_steady((100, 10), (close, 10)) for close in (110, 100, 100)]
        assert _values("rank(1/returns)", stocks, 60) == [None, None, None]
        stocks[1] = _steady((100, 10), (120, 10))
        assert _values("rank(1/returns)", stocks, 60) == [0.75, 0.25, None]

    def test_needs_the_market(self) -> None:
        track = StockTrack(AlignedSeries(Calendar(DAYS[:61]), _series(_steady((100, 10)))))
        with pytest.raises(ValueError, match="all stocks of the market"):
            StockHistory(track, 60, 60).evaluate(parse_formula("rank(returns)"))


class TestPriceLevels:
    """가격의 크기를 매기는 rank는 계산하는 날의 주식 수에 맞춘다.

    @doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
    """

    def test_split_before_today_counts_and_after_today_does_not(self) -> None:
        # 0번은 55번째 날에 5대 1로 나뉘어 1,000원에서 200원이 된다.
        split: Stock = ([(1000, 10)] * 55 + [(200, 50)] * 10, {55: Fraction(5)})
        stocks: list[Stock] = [split, ([(500, 10)] * 65, {}), ([(300, 10)] * 65, {})]
        # 나뉘기 전날에는 가장 비싸다. 뒤의 분할을 미리 알지 못한다.
        assert _values("rank(close)", stocks, 54)[0] == pytest.approx(5 / 6)
        assert _values("rank(close)", stocks, 60)[0] == pytest.approx(1 / 6)
        # 나뉜 뒤에는 지난 가격도 200원으로 보아, 창 안의 순위가 뛰지 않는다.
        assert _values("delay(rank(close),8)", stocks, 60)[0] == pytest.approx(1 / 6)

    @pytest.mark.parametrize("text", FORMULAS)
    def test_asking_in_any_order_gives_the_same(self, text: str) -> None:
        stocks = _random_stocks(24, 130, seed=8)
        formula = parse_formula(text)
        keys = [(position, stock) for position in range(110, 130) for stock in range(24)]

        def ask(order: list[tuple[int, int]]) -> dict[tuple[int, int], float | None]:
            tracks = _tracks(stocks, size=16)
            return {
                (day, stock): StockHistory(tracks[stock], day, formula.window).evaluate(formula)
                for day, stock in order
            }

        expected = ask(keys)
        assert any(value is not None for value in expected.values())
        assert ask(random.Random(1).sample(keys, len(keys))) == expected


class TestPast:
    """그날까지의, 창 안의 자료에만 달려 있다.

    @doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
    """

    @pytest.mark.parametrize("text", FORMULAS)
    def test_future_window_and_later_listings(self, text: str) -> None:
        stocks = _random_stocks(24, 130, seed=len(text))
        window = parse_formula(text).window
        for position in (105, 118):
            expected = _values(text, stocks, position, size=16)
            assert any(value is not None for value in expected)
            end = position + 1
            later: list[Stock] = [
                (
                    bars[:end] + [(bar[0] * 3, bar[1] * 90) if bar else (7, 7) for bar in bars[end:]],
                    {day: factor for day, factor in factors.items() if day < end}
                    | {end: Fraction(3)},
                )
                for bars, factors in stocks
            ]
            assert _values(text, later, position, size=16) == expected
            first = end - window
            cut: list[Stock] = [
                (bars[first:end], {d - first: f for d, f in factors.items() if first <= d < end})
                for bars, factors in stocks
            ]
            assert _close(_values(text, cut, window - 1, size=16), expected)
            listed_later: list[Stock] = [
                ([None] * end + [(9_000, 10**9)] * (130 - end), {}) for _ in range(3)
            ]
            assert _values(text, listed_later + stocks, position, size=16)[3:] == expected


class TestSelection:
    """실험이 고른 통계량으로서의 순위.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """

    def test_ranks_among_stocks_outside_the_universe(self) -> None:
        def stock(number: int, kind: AssetClass = AssetClass.STOCK) -> Instrument:
            return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=kind)

        series = {
            stock(number): _series(_steady((100, 100 - number), (101 + number, 100 - number)))
            for number in range(4)
        }
        # ETF는 순위 종목이 아니다.
        series[stock(9, AssetClass.ETF)] = _series(_steady((100, 10**9), (900, 10**9)))
        text = "rank(returns)"
        rows = compute_selected_features(
            DAYS[:61],
            series,
            [DAYS[60]],
            universe=PartChoice("top_trading_value", {"days": 1, "size": 2}),
            features=[PartChoice("formula", {"text": text}).normalized("feature")],
            horizon_days=1,
        )[DAYS[60]]
        column = parse_formula(text).column
        # 종목군은 둘이지만 순위는 주식 넷 사이에서 매긴다.
        assert rows == {stock(0): {column: 0.125}, stock(1): {column: 0.375}}
