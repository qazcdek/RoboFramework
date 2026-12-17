"""식의 값 테스트. 손으로 계산한 값과 견준다.

@doc: knowledge/semantic/design/Features.md#95-시세와-빈값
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
from roboframework.features.series import AlignedSeries, Calendar
from roboframework.market import AssetClass, Instrument, Market

from .test_formula_text import LISTED

type Bar = tuple[float, float, float, float, float]

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(200)]


def _series(
    bars: Sequence[Bar | None], factors: dict[int, Fraction] | None = None, *, full: bool = True
) -> DailySeries:
    """(시가, 고가, 저가, 종가, 거래량)으로 만든 일별 자료. None이면 거래가 없던 날이다."""

    def column(index: int) -> list[Decimal | None]:
        return [None if bar is None else Decimal(str(bar[index])) for bar in bars]

    prices = {"opens": column(0), "highs": column(1), "lows": column(2)} if full else {}
    return DailySeries(
        days=DAYS[: len(bars)],
        closes=column(3),
        volumes=column(4),
        share_factors=[(factors or {}).get(day, Fraction(1)) for day in range(len(bars))],
        **prices,
    )


def _value(text: str, series: DailySeries, position: int | None = None) -> float | None:
    """마지막 날(또는 position)의 값."""
    count = len(series.days)
    track = StockTrack(AlignedSeries(Calendar(DAYS[:count]), series))
    formula = parse_formula(text)
    last = count - 1 if position is None else position
    return StockHistory(track, last, formula.window).evaluate(formula)


def _closes(*closes: float | None) -> DailySeries:
    return _series([None if c is None else (c, c, c, c, 10) for c in closes])


def _random_bars(count: int, seed: int) -> list[Bar | None]:
    rng = random.Random(seed)
    price, bars = 1_000.0, []
    for _ in range(count):
        opened = price * (1 + rng.gauss(0, 0.01))
        price *= 1 + rng.gauss(0, 0.02)
        high, low = max(opened, price) * 1.01, min(opened, price) * 0.99
        bar = (*(round(value, 4) for value in (opened, high, low, price)), rng.randrange(50, 900))
        bars.append(None if rng.random() < 0.03 else bar)
    return bars


class TestValues:
    """연산자마다의 값.

    @doc: knowledge/semantic/design/Features.md#92-문법과-연산자
    """

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("close/open", 12 / 11),
            ("(close-low)/(high-low)", (12 - 9) / (15 - 9)),
            ("delay(close,2)/close", 10 / 12),
            ("mean(close,4)/close", (8 + 10 + 16 + 12) / 4 / 12),
            ("sum(close,2)/close", 28 / 12),
            ("ts_max(close,4)/close", 16 / 12),
            ("ts_min(close,4)/close", 8 / 12),
            ("ts_rank(close,4)", 2 / 3),
            # 무게는 이른 날부터 1, 2, 3이다.
            ("decay_linear(close,3)/close", (10 + 2 * 16 + 3 * 12) / 6 / 12),
            ("stddev(close,2)/close", math.sqrt(8) / 12),
            ("sign(close-delay(close,1))", -1.0),
            ("abs(close/delay(close,1)-1)", 0.25),
            ("log(close/delay(close,1))", math.log(0.75)),
            ("max(close,open,low)/close", 1.0),
            # 종가 10, 16, 12와 거래량 30, 20, 10.
            ("correlation(close,volume,3)", -2 / math.sqrt(56 / 3 * 2)),
            ("covariance(close,volume,3)/value", -10 / 120),
        ],
    )
    def test_by_hand(self, text: str, expected: float) -> None:
        bars = [(8, 8, 8, 8, 40), (9, 11, 9, 10, 30), (12, 17, 12, 16, 20), (11, 15, 9, 12, 10)]
        # 앞의 날은 delay가 거슬러 올라갈 자리다.
        value = _value(text, _series(bars))
        assert value is not None
        # 맨 바깥의 숫자는 맞추며 뗀다.
        assert value == pytest.approx(expected, rel=1e-12)

    def test_outer_numbers_do_not_change_the_value(self) -> None:
        series = _closes(100, 110)
        # returns의 -1도 맨 바깥의 숫자라 떨어진다. 종목끼리의 순서는 같다.
        assert _value("returns", series) == pytest.approx(1.1)
        assert _value("-3*returns+5", series) == _value("returns", series)

    def test_comparison_and_condition(self) -> None:
        is_lower = "max(sign(delay(close,1)-close),0)"
        text = f"{is_lower}*(close/open) + (1-{is_lower})*(open/close)"
        fell = _series([(10, 10, 10, 10, 1), (10, 10, 8, 8, 1)])
        rose = _series([(10, 10, 10, 10, 1), (10, 20, 10, 20, 1)])
        assert _value(text, fell) == pytest.approx(0.8)
        assert _value(text, rose) == pytest.approx(0.5)


class TestMissing:
    """거래가 없던 날과 계산할 수 없는 값.

    @doc: knowledge/semantic/design/Features.md#95-시세와-빈값
    """

    def test_delay_goes_back_to_the_last_trade(self) -> None:
        assert _value("delay(close,1)/close", _closes(10, None, 20)) == 0.5
        assert _value("delay(close,1)/close", _closes(10, *[None] * 20, 20)) == 0.5
        # 어제부터 20거래일 앞까지만 본다.
        assert _value("delay(close,1)/close", _closes(10, *[None] * 21, 20)) is None

    def test_period_needs_two_thirds(self) -> None:
        assert _value("mean(close,3)/close", _closes(10, None, 20)) == 0.75
        assert _value("mean(close,3)/close", _closes(10, None, None, 20)) is None
        assert _value("mean(close,5)/close", _closes(20, 20, 20)) is None

    def test_undefined_values(self) -> None:
        flat = _closes(10, 10, 10, 10)
        assert _value("(close-low)/(high-low)", flat) is None
        assert _value("correlation(close,volume,4)", flat) is None
        assert _value("stddev(close,4)/close", flat) == 0.0
        assert _value("log(close/delay(close,1)-1)", flat) is None
        assert _value("ts_rank(close,4)", flat) == 0.5
        # 하루가 비어도 기간의 3분의 2가 있으면 된다.
        bars = [(10, 12, 8, 11, 5), (10, 10, 10, 10, 5), (10, 12, 8, 9, 5)]
        assert _value("mean((close-low)/(high-low),3)", _series(bars)) == 0.5

    def test_needs_full_bars_only_when_used(self) -> None:
        series = _series([(10, 12, 8, 11, 5)] * 3, full=False)
        assert _value("mean(close,2)/close", series) == 1.0
        with pytest.raises(ValueError, match="needs high prices"):
            _value("close/high", series)


class TestWindow:
    """그날까지의, 창 안의 자료에만 달려 있다.

    @doc: knowledge/semantic/design/Features.md#93-창의-길이
    """

    @pytest.mark.parametrize("text", [text for text, _ in LISTED])
    def test_only_the_window_matters(self, text: str) -> None:
        window = parse_formula(text).window
        bars = _random_bars(170, seed=len(text))
        position = next(day for day in range(150, 170) if bars[day] is not None)
        expected = _value(text, _series(bars), position)
        assert expected is not None
        later = [(1, 9, 1, 9, 7)] * (169 - position)
        assert _value(text, _series([*bars[: position + 1], *later]), position) == expected
        assert _value(text, _series(bars[position + 1 - window : position + 1])) == expected
        with pytest.raises(ValueError, match="too short"):
            track = StockTrack(AlignedSeries(Calendar(DAYS[:170]), _series(bars)))
            StockHistory(track, position, window - 1).evaluate(parse_formula(text))

    @pytest.mark.parametrize("text", [text for text, _ in LISTED])
    def test_split_changes_nothing(self, text: str) -> None:
        bars = _random_bars(170, seed=1)
        bars[169] = bars[169] or (100, 120, 90, 110, 5)
        split = [
            bar if bar is None or day < 140 else (*(price / 5 for price in bar[:4]), bar[4] * 5)
            for day, bar in enumerate(bars)
        ]
        plain = _value(text, _series(bars))
        assert plain is not None
        assert _value(text, _series(split, {140: Fraction(5)})) == pytest.approx(plain, rel=1e-9)


class TestSelection:
    """실험이 고른 통계량으로서의 식.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """

    def test_stock_without_a_value_leaves_the_universe(self) -> None:
        def stock(number: int) -> Instrument:
            return Instrument(
                market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
            )

        moving, flat = [(10, 12, 8, 11, 50)] * 3, [(10, 10, 10, 10, 90)] * 3
        series = {stock(1): _series(moving), stock(2): _series(flat), stock(3): _series(moving)}
        choice = PartChoice("formula", {"text": "(close-low)/(high-low)"}).normalized("feature")
        rows = compute_selected_features(
            DAYS[:3],
            series,
            [DAYS[2]],
            universe=PartChoice("top_trading_value", {"days": 1, "size": 2}),
            features=[choice],
            horizon_days=1,
        )[DAYS[2]]
        # 거래대금이 가장 큰 2번은 값이 없어 빠지고 다음 종목이 들어온다.
        column = parse_formula("(close-low)/(high-low)").column
        assert rows == {stock(1): {column: 0.75}, stock(3): {column: 0.75}}
