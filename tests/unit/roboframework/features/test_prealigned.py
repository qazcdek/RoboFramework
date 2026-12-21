"""DailySeries가 든 맞춘 결과를 align_all과 StockTrack이 쓰는지와, 쓸 때와 계산할 때 같은지.

@doc: knowledge/semantic/design/Features.md#31-dailyseries
"""

import random
import struct
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework import _native_fallback
from roboframework.features import DailySeries
from roboframework.features.history import StockTrack
from roboframework.features.series import AlignedSeries, Calendar, align_all
from roboframework.features.windows import MAX_STALE_DAYS
from roboframework.market import AssetClass, Instrument, Market

try:
    import roboframework_native
except ImportError:  # Rust 확장 모듈이 없는 환경
    roboframework_native = None

IMPLEMENTATIONS = [
    pytest.param(_native_fallback.QuoteColumns, id="python"),
    pytest.param(
        getattr(roboframework_native, "QuoteColumns", None),
        id="rust",
        marks=pytest.mark.skipif(roboframework_native is None, reason="no Rust extension"),
    ),
]
DAY_COUNT = 90
FIRST, STOP = 10, 80
DAYS = [date(2024, 1, 1) + timedelta(days=n) for n in range(DAY_COUNT)]
FACTORS = {0: {30: Fraction(2)}, 2: {45: Fraction(1, 5), 60: Fraction(3, 2)}}


def _instrument(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _fill(columns_type: type, full_bars: bool):  # type: ignore[no-untyped-def]
    rng = random.Random(5)
    columns = columns_type(DAY_COUNT)
    for number in range(4):
        column = columns.add_column()
        price = 1_000.0 + 100 * number
        for position in range(DAY_COUNT):
            price *= 1 + rng.gauss(0, 0.03)
            # 종목 1은 오래 거래가 멈춘다(기준일이 MAX_STALE_DAYS보다 오래됨).
            halted = rng.random() < 0.1 or (number == 1 and 35 <= position < 35 + MAX_STALE_DAYS + 3)
            if not halted:
                close = round(price, 1)
                columns.put(column, position, close, float(rng.randrange(1, 900)))
                if full_bars:
                    columns.put_bars(column, position, close, close * 1.01, close * 0.99)
        for position, ratio in FACTORS.get(number, {}).items():
            columns.put_factor(column, position, ratio.numerator, ratio.denominator)
    return columns


def _bits(values):  # type: ignore[no-untyped-def]
    """None과 float를 비트까지 견줄 수 있게 바꾼다."""
    if values is None:
        return None
    return [None if v is None else (struct.pack("<d", v) if isinstance(v, float) else v) for v in values]


def _snapshot(aligned: AlignedSeries, track: StockTrack) -> tuple:
    return (
        _bits(aligned.closes),
        _bits(aligned.volumes),
        _bits(aligned.trading_values),
        list(aligned.last_traded),
        list(aligned.share_event_days),
        _bits(aligned.opens),
        _bits(aligned.highs),
        _bits(aligned.lows),
        _bits(track.returns),
        [aligned.return_between(a, b) for a, b in ((0, 5), (3, 40), (20, 60))
         if aligned.closes[a] is not None and aligned.closes[b] is not None],
    )


def _made(columns, full_bars: bool, *, max_stale_days: int = MAX_STALE_DAYS, factors=FACTORS):  # type: ignore[no-untyped-def]
    items = columns.align(FIRST, STOP, max_stale_days=max_stale_days, full_bars=full_bars)
    return {
        _instrument(item[0]): DailySeries._from_aligned(
            item,
            trading_days=DAYS,
            first=FIRST,
            stop=STOP,
            max_stale_days=max_stale_days,
            share_factors=factors.get(item[0]),
        )
        for item in items
    }


def _public(series: DailySeries) -> DailySeries:
    def decimals(values):  # type: ignore[no-untyped-def]
        return None if values is None else [None if v is None else Decimal(repr(v)) for v in values]

    return DailySeries(
        days=series.days,
        closes=decimals(series.closes),
        volumes=decimals(series.volumes),
        share_factors=series.share_factors,
        opens=decimals(series.opens),
        highs=decimals(series.highs),
        lows=decimals(series.lows),
    )


def _results(calendar: Calendar, series: dict) -> dict:
    return {
        instrument: (aligned, StockTrack(aligned))
        for instrument, aligned in align_all(calendar, series).items()
    }


@pytest.mark.parametrize("columns_type", IMPLEMENTATIONS)
@pytest.mark.parametrize("full_bars", [False, True])
class TestPrealigned:
    """DailySeries._from_aligned와 align_all의 쓰는 규칙.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    def test_used_and_bit_identical(self, columns_type: type, full_bars: bool) -> None:
        made = _made(_fill(columns_type, full_bars), full_bars)
        calendar = Calendar(DAYS[FIRST:STOP])
        used = _results(calendar, made)
        computed = _results(calendar, {key: _public(value) for key, value in made.items()})
        assert len(used) == 4
        for instrument, (aligned, track) in used.items():
            assert aligned.known_returns is not None
            assert track.returns is aligned.known_returns
            other_aligned, other_track = computed[instrument]
            assert other_aligned.known_returns is None
            assert _snapshot(aligned, track) == _snapshot(other_aligned, other_track)
            assert made[instrument] == _public(made[instrument])

    def test_other_calendar_is_computed(self, columns_type: type, full_bars: bool) -> None:
        made = _made(_fill(columns_type, full_bars), full_bars)
        calendar = Calendar(DAYS[FIRST - 3 : STOP])
        used = _results(calendar, made)
        computed = _results(calendar, {key: _public(value) for key, value in made.items()})
        for instrument, (aligned, track) in used.items():
            assert aligned.known_returns is None
            assert _snapshot(aligned, track) == _snapshot(*computed[instrument])

    def test_other_max_stale_days_is_computed(self, columns_type: type, full_bars: bool) -> None:
        made = _made(_fill(columns_type, full_bars), full_bars, max_stale_days=3)
        calendar = Calendar(DAYS[FIRST:STOP])
        used = _results(calendar, made)
        computed = _results(calendar, {key: _public(value) for key, value in made.items()})
        for instrument, (aligned, track) in used.items():
            assert aligned.known_returns is None
            assert _snapshot(aligned, track) == _snapshot(*computed[instrument])

    def test_other_share_factors_are_computed(self, columns_type: type, full_bars: bool) -> None:
        made = _made(_fill(columns_type, full_bars), full_bars, factors={})
        calendar = Calendar(DAYS[FIRST:STOP])
        for instrument, (aligned, _) in _results(calendar, made).items():
            has_events = instrument.symbol in ("000000", "000002")
            assert (aligned.known_returns is None) == has_events


def test_public_series_holds_nothing() -> None:
    """공개 생성자로 만든 것은 결과를 들지 않고 지금처럼 계산한다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """
    series = DailySeries(
        days=DAYS[:3], closes=[Decimal(1)] * 3, volumes=[Decimal(1)] * 3,
        share_factors=[Fraction(1)] * 3,
    )
    assert series._prealigned is None
    aligned = align_all(Calendar(DAYS[:3]), {_instrument(0): series})[_instrument(0)]
    assert aligned.known_returns is None


@pytest.mark.parametrize("columns_type", IMPLEMENTATIONS)
@pytest.mark.parametrize("full_bars", [False, True])
class TestWindowAligned:
    """DailySeries._from_window_aligned: window_aligned 항목으로 _from_aligned와 같은 것을 만든다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    def test_same_as_from_aligned(self, columns_type: type, full_bars: bool) -> None:
        columns = _fill(columns_type, full_bars)
        expected = _made(columns, full_bars)
        items = columns.window_aligned(
            FIRST, STOP, max_stale_days=MAX_STALE_DAYS, full_bars=full_bars
        )
        assert len(items) == len(expected)
        calendar = Calendar(DAYS[FIRST:STOP])
        for item in items:
            made = DailySeries._from_window_aligned(
                item,
                trading_days=DAYS,
                first=FIRST,
                stop=STOP,
                max_stale_days=MAX_STALE_DAYS,
                share_factors=FACTORS.get(item[0]),
            )
            other = expected[_instrument(item[0])]
            assert made == other
            assert made._prealigned is not None and other._prealigned is not None
            assert made._prealigned.days == other._prealigned.days
            assert made._prealigned.max_stale_days == other._prealigned.max_stale_days
            assert [_bits(v) for v in made._prealigned.values] == [
                _bits(v) for v in other._prealigned.values
            ]
            used = _results(calendar, {_instrument(item[0]): made})[_instrument(item[0])]
            assert used[0].known_returns is not None
            assert _snapshot(*used) == _snapshot(
                *_results(calendar, {_instrument(item[0]): other})[_instrument(item[0])]
            )
