"""Rust 확장 모듈과 대체 구현의 거래일 맞추기가 AlignedSeries, StockTrack과 같은 결과를 내는지 본다.

@doc: knowledge/semantic/design/Native.md#7-테스트
"""

import importlib.util
import random
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework import _native_fallback
from roboframework.features import DailySeries
from roboframework.features.history import StockTrack
from roboframework.features.series import AlignedSeries, Calendar
from roboframework.features.windows import MAX_STALE_DAYS

HAS_RUST = importlib.util.find_spec("roboframework_native") is not None


def _modules():
    yield pytest.param(_native_fallback, id="python")
    if HAS_RUST:
        import roboframework_native

        yield pytest.param(roboframework_native, id="rust")
    else:
        yield pytest.param(None, id="rust", marks=pytest.mark.skip("Rust module not installed"))


MODULES = list(_modules())


@pytest.mark.parametrize("module", MODULES)
def test_quote_window_labels_match_sparse_rows_and_split_factors(module):
    """원시 행의 날짜와 배율이 두 구현에서 같다.

    @doc: knowledge/semantic/design/Native.md#7-테스트
    """
    days = tuple(date(2027, 1, 4) + timedelta(days=step) for step in range(6))
    rows = (0, 2, 3, 5)
    unit = Fraction(1)
    assert module.quote_window_labels(rows, days, unit) == (
        (days[0], days[2], days[3], days[5]), (unit,) * len(rows)
    )
    assert module.quote_window_labels(rows, days, unit, {2: Fraction(3, 2), 4: Fraction(1, 3)}) == (
        (days[0], days[2], days[3], days[5]), (unit, Fraction(3, 2), unit, unit)
    )


def _exact(values):
    """float를 비트까지 견주도록 바꾼다. -0.0과 0.0도 가린다."""
    if values is None:
        return None
    return [value.hex() if isinstance(value, float) else value for value in values]


def _factor(rng: random.Random) -> Fraction:
    if rng.random() < 0.5:
        return rng.choice([Fraction(2), Fraction(1, 3), Fraction(5, 4), Fraction(1, 10)])
    # 곱의 분자와 분모가 2**53을 넘어 정확한 반올림 경로를 지나게 한다.
    return Fraction(rng.randint(1, 2**25), rng.randint(1, 2**25))


def _random_rows(rng: random.Random, size: int, full_bars: bool):
    """한 종목의 행. (거래일 번호, 종가, 거래량, 시가·고가·저가, 배율)."""
    rows = []
    for position in range(size):
        draw = rng.random()
        if draw < 0.3:
            continue
        factor = _factor(rng) if rng.random() < 0.12 else Fraction(1)
        if draw < 0.4:
            if factor == 1:
                continue
            rows.append((position, None, None, None, factor))
            continue
        close = rng.uniform(1, 1000)
        bars = None
        if full_bars:
            open_ = rng.uniform(1, 1000)
            bars = (open_, max(open_, close) * rng.uniform(1, 1.1), min(open_, close) * rng.uniform(0.9, 1))
        rows.append((position, close, rng.uniform(1, 1e7), bars, factor))
    return rows


def _decimal(value):
    return None if value is None else Decimal(value)


def _daily_series(days, rows, full_bars):
    prices = {}
    if full_bars:
        prices = {
            name: [_decimal(None if bars is None else bars[k]) for _, _, _, bars, _ in rows]
            for k, name in enumerate(("opens", "highs", "lows"))
        }
    return DailySeries(
        days=[days[position] for position, *_ in rows],
        closes=[_decimal(close) for _, close, _, _, _ in rows],
        volumes=[_decimal(volume) for _, _, volume, _, _ in rows],
        share_factors=[factor for *_, factor in rows],
        **prices,
    )


def _expected(calendar, series):
    aligned = AlignedSeries(calendar, series)
    track = StockTrack(aligned)
    return [
        _exact(values)
        for values in (
            aligned.closes,
            aligned.volumes,
            aligned.trading_values,
            aligned.last_traded,
            aligned.share_event_days,
            track.returns,
            aligned.opens,
            aligned.highs,
            aligned.lows,
        )
    ]


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("seed", range(60))
def test_align_columns_matches_aligned_series(module, seed):
    """무작위 행에서 align_columns가 AlignedSeries와 StockTrack.returns와 한 자리까지 같다.

    @doc: knowledge/semantic/design/Native.md#64-지금의-python-구현과의-관계
    """
    rng = random.Random(seed)
    size = rng.randint(1, 120)
    full_bars = rng.random() < 0.5
    days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(size)]
    rows = _random_rows(rng, size, full_bars)
    series = _daily_series(days, rows, full_bars)
    positions = [position for position, *_ in rows]
    events = [
        (position, factor.numerator, factor.denominator)
        for position, factor in zip(positions, series.share_factors, strict=True)
        if factor != 1
    ]
    actual = module.align_columns(
        size,
        positions,
        series.closes,
        series.volumes,
        events,
        max_stale_days=MAX_STALE_DAYS,
        opens=series.opens,
        highs=series.highs,
        lows=series.lows,
    )
    assert [_exact(values) for values in actual] == _expected(Calendar(days), series)


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("seed", range(30))
def test_window_aligned_matches_window_then_aligned_series(module, seed):
    """window_aligned의 맞춘 값이 window로 만든 DailySeries의 AlignedSeries, StockTrack과 같다.

    @doc: knowledge/semantic/design/Native.md#65-quotecolumnswindow_aligned
    """
    rng = random.Random(seed)
    size = rng.randint(1, 120)
    days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(size)]
    table = module.QuoteColumns(size)
    factors = []
    for _ in range(5):
        column = table.add_column()
        factors.append({})
        for position, close, volume, bars, factor in _random_rows(rng, size, True):
            if close is not None:
                table.put(column, position, close, volume)
                table.put_bars(column, position, *bars)
            if factor != 1:
                table.put_factor(column, position, factor.numerator, factor.denominator)
                factors[column][position] = factor
    for _ in range(8):
        first = rng.randint(0, size)
        stop = rng.randint(first, size)
        full_bars = rng.random() < 0.5
        calendar = Calendar(days[first:stop])
        windows = table.window(first, stop, full_bars=full_bars)
        aligned = table.window_aligned(
            first, stop, max_stale_days=MAX_STALE_DAYS, full_bars=full_bars
        )
        assert [item[:2] for item in aligned] == [window[:2] for window in windows]
        for window, item in zip(windows, aligned, strict=True):
            series = DailySeries._from_window(
                window, trading_days=days, share_factors=factors[window[0]]
            )
            assert [_exact(values) for values in item[7:]] == _expected(calendar, series)


def _call(module, **changes):
    arguments = {
        "size": 4,
        "positions": [0, 2],
        "closes": [1.0, 2.0],
        "volumes": [1.0, 1.0],
        "share_events": [(2, 2, 1)],
        "max_stale_days": 20,
    }
    arguments |= changes
    return module.align_columns(**arguments)


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize(
    ("changes", "error"),
    [
        pytest.param({"size": -1}, ValueError, id="negative size"),
        pytest.param({"positions": [2, 0]}, ValueError, id="decreasing positions"),
        pytest.param({"positions": [0, 4]}, ValueError, id="position out of range"),
        pytest.param({"closes": [1.0]}, ValueError, id="short closes"),
        pytest.param({"opens": [1.0]}, ValueError, id="short opens"),
        pytest.param({"share_events": [(4, 2, 1)]}, ValueError, id="event out of range"),
        pytest.param({"share_events": [(2, 2, 1), (1, 2, 1)]}, ValueError, id="decreasing events"),
        pytest.param({"share_events": [(2, 0, 1)]}, ValueError, id="zero numerator"),
        pytest.param({"share_events": [(2, 2**63, 1)]}, ValueError, id="huge numerator"),
        pytest.param(
            {"share_events": [(1, 2**62 - 57, 1), (2, 2**62 - 87, 1), (3, 2**61 - 1, 1)],
             "positions": [0, 3]},
            ValueError,
            id="product too large",
        ),
        pytest.param({"max_stale_days": -1}, ValueError, id="negative stale days"),
        pytest.param({"share_events": [(2, 2.0, 1)]}, TypeError, id="float numerator"),
        pytest.param({"closes": [Decimal(1), 2.0]}, TypeError, id="decimal close"),
        pytest.param({"positions": [0.0, 2]}, TypeError, id="float position"),
    ],
)
def test_align_columns_rejects_bad_arguments(module, changes, error):
    """잘못된 번호, 길이, 배율과 타입은 정한 예외를 낸다.

    @doc: knowledge/semantic/design/Native.md#62-align_columns
    """
    with pytest.raises(error):
        _call(module, **changes)


@pytest.mark.parametrize("module", MODULES)
def test_window_aligned_needs_factor_values(module):
    """mark_factor만 하고 값을 넣지 않은 배율이 구간에 있으면 window_aligned는 ValueError다.

    @doc: knowledge/semantic/design/Native.md#65-quotecolumnswindow_aligned
    """
    table = module.QuoteColumns(3)
    table.add_column()
    table.put(0, 0, 1.0, 1.0)
    table.mark_factor(0, 1)
    assert table.window_aligned(0, 1, max_stale_days=20)[0][1] == (0,)
    with pytest.raises(ValueError):
        table.window_aligned(0, 3, max_stale_days=20)
    with pytest.raises(ValueError):
        table.put_factor(0, 1, 0, 1)


@pytest.mark.parametrize("module", MODULES)
def test_large_share_factor_rounds_like_python(module):
    """분자와 분모가 2**53을 넘는 배율도 float(Fraction)과 같은 값으로 반올림한다.

    @doc: knowledge/semantic/design/Native.md#62-align_columns
    """
    rng = random.Random(7)
    for _ in range(2000):
        numerator = rng.randint(2**60, 2**62)
        denominator = numerator + rng.randint(-(2**59), 2**59)
        factor = Fraction(numerator, denominator)
        returns = module.align_columns(
            2, [0, 1], [1.0, 1.0], [1.0, 1.0], [(1, numerator, denominator)], max_stale_days=20
        )[5]
        # 배율이 0.5와 2 사이라 1을 빼도 끝자리가 그대로 남는다.
        assert returns[1].hex() == (1.0 * float(factor) / 1.0 - 1).hex()


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("seed", range(30))
def test_window_aligned_joins_window_and_align_columns(module, seed):
    """window_aligned의 앞 7개는 window, 뒤 9개는 같은 행과 값의 align_columns와 비트까지 같다.

    @doc: knowledge/semantic/design/Native.md#65-quotecolumnswindow_aligned
    """
    rng = random.Random(seed)
    size = rng.randint(1, 120)
    table = module.QuoteColumns(size)
    factors = []
    for _ in range(5):
        column = table.add_column()
        factors.append({})
        for position, close, volume, bars, factor in _random_rows(rng, size, True):
            if close is not None:
                table.put(column, position, close, volume)
                table.put_bars(column, position, *bars)
            if factor != 1:
                table.put_factor(column, position, factor.numerator, factor.denominator)
                factors[column][position] = factor
    for _ in range(8):
        first = rng.randint(0, size)
        stop = rng.randint(first, size)
        full_bars = rng.random() < 0.5
        joined = table.window_aligned(
            first, stop, max_stale_days=MAX_STALE_DAYS, full_bars=full_bars
        )
        windows = table.window(first, stop, full_bars=full_bars)
        assert all(len(item) == 16 for item in joined)
        assert [_exact_item(item[:7]) for item in joined] == [
            _exact_item(window) for window in windows
        ]
        for column, rows, closes, volumes, opens, highs, lows, *aligned in joined:
            expected = module.align_columns(
                stop - first,
                [row - first for row in rows],
                closes,
                volumes,
                [
                    (row - first, factors[column][row].numerator, factors[column][row].denominator)
                    for row in rows
                    if row in factors[column]
                ],
                max_stale_days=MAX_STALE_DAYS,
                opens=opens,
                highs=highs,
                lows=lows,
            )
            assert _exact_item(aligned) == _exact_item(expected)
        # 행의 값은 window처럼 튜플이다.
        assert all(isinstance(value, tuple) for item in joined for value in item[1:4])


def _exact_item(item):
    return [values if isinstance(values, int) else _exact(values) for values in item]


@pytest.mark.parametrize("module", MODULES)
def test_window_aligned_rejects_bad_arguments(module):
    """잘못된 구간, 음수 max_stale_days, 값을 넣지 않은 배율에서 ValueError를 낸다.

    @doc: knowledge/semantic/design/Native.md#65-quotecolumnswindow_aligned
    """
    table = module.QuoteColumns(3)
    table.add_column()
    table.put(0, 0, 1.0, 1.0)
    table.mark_factor(0, 1)
    with pytest.raises(ValueError):
        table.window_aligned(0, 3, max_stale_days=20)
    with pytest.raises(ValueError):
        table.window_aligned(2, 1, max_stale_days=20)
    with pytest.raises(ValueError):
        table.window_aligned(0, 1, max_stale_days=-1)
