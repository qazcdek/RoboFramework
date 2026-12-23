"""Rust 확장 모듈과 대체 구현의 QuoteColumns가 지금의 Python 구현과 같은 결과를 내는지 본다.

@doc: knowledge/semantic/design/Native.md#7-테스트
"""

import importlib
import importlib.util
import math
import random
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

import roboframework
from roboframework import _native, _native_fallback
from roboframework.backtest.market_data import DailyQuote
from roboframework.features import DailySeries
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market

HAS_RUST = importlib.util.find_spec("roboframework_native") is not None


def _implementations():
    yield pytest.param(_native_fallback.QuoteColumns, id="python")
    if HAS_RUST:
        import roboframework_native

        yield pytest.param(roboframework_native.QuoteColumns, id="rust")
    else:
        yield pytest.param(None, id="rust", marks=pytest.mark.skip("Rust module not installed"))


IMPLEMENTATIONS = list(_implementations())

_INSTRUMENTS = [
    Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
    for number in range(1, 7)
]


def _bar(instrument: Instrument, day: date, rng: random.Random) -> Bar:
    low = Decimal(rng.randint(100, 100_000)) / 10
    open_, close = (low + Decimal(rng.randint(0, 5_000)) / 100 for _ in range(2))
    high = max(open_, close) + Decimal(rng.randint(0, 3_000)) / 100
    start = datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=start,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=Decimal(rng.randint(1, 10_000_000)),
    )


def _random_quotes(seed: int) -> tuple[list[date], list[dict[Instrument, DailyQuote]]]:
    rng = random.Random(seed)
    days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(rng.randint(1, 60))]
    quotes = []
    for day in days:
        today = {}
        for instrument in _INSTRUMENTS:
            draw = rng.random()
            if draw < 0.25:
                continue
            bar = None if draw < 0.4 else _bar(instrument, day, rng)
            factor = rng.choice([Fraction(2), Fraction(1, 3)]) if rng.random() < 0.1 else Fraction(1)
            today[instrument] = DailyQuote(bar=bar, share_factor=factor)
        quotes.append(today)
    return days, quotes


def _fill(implementation, days, quotes):
    """QuoteHistory._load와 같은 규칙으로 열을 만들고 값을 넣는다."""
    table = implementation(len(days))
    columns: dict[Instrument, int] = {}
    for position, today in enumerate(quotes):
        for instrument, quote in today.items():
            if quote.bar is None and quote.share_factor == 1:
                continue
            if instrument not in columns:
                columns[instrument] = table.add_column()
            column = columns[instrument]
            if quote.bar is not None:
                bar = quote.bar
                table.put(column, position, float(bar.close), float(bar.volume))
                table.put_bars(column, position, float(bar.open), float(bar.high), float(bar.low))
            if quote.share_factor != 1:
                table.mark_factor(column, position)
    return table, {column: instrument for instrument, column in columns.items()}


def _decimal_series(days, quotes, first, stop, *, full_bars):
    """QuoteColumns를 쓰기 전의 방법: 종목마다 구간의 값을 Decimal로 옮겨 DailySeries를 새로 만든다."""
    result = {}
    for instrument in _INSTRUMENTS:
        rows = [
            position
            for position in range(first, stop)
            if instrument in quotes[position]
            and (
                quotes[position][instrument].bar is not None
                or quotes[position][instrument].share_factor != 1
            )
        ]
        if not rows:
            continue
        picked = [quotes[position][instrument] for position in rows]

        def values(name, picked=picked):
            return [
                None if quote.bar is None else Decimal(float(getattr(quote.bar, name)))
                for quote in picked
            ]

        prices = {}
        if full_bars:
            prices = {"opens": values("open"), "highs": values("high"), "lows": values("low")}
        result[instrument] = DailySeries(
            days=[days[position] for position in rows],
            closes=values("close"),
            volumes=values("volume"),
            share_factors=[quote.share_factor for quote in picked],
            **prices,
        )
    return result


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize("seed", range(40))
def test_window_matches_decimal_daily_series(implementation, seed):
    """무작위 시세에서 window가 구간의 값을 Decimal로 옮겨 새로 만든 DailySeries와 한 자리까지 같다.

    @doc: knowledge/semantic/design/Native.md#53-지금의-python-구현과의-관계
    """
    days, quotes = _random_quotes(seed)
    table, instruments = _fill(implementation, days, quotes)
    rng = random.Random(seed + 1000)
    for _ in range(10):
        first = rng.randint(0, len(days))
        stop = rng.randint(first, len(days))
        full_bars = rng.random() < 0.5
        expected = _decimal_series(days, quotes, first, stop, full_bars=full_bars)
        actual = {}
        for column, rows, closes, volumes, opens, highs, lows in table.window(
            first, stop, full_bars=full_bars
        ):
            instrument = instruments[column]
            actual[instrument] = (
                tuple(days[i] for i in rows),
                closes,
                volumes,
                tuple(quotes[i][instrument].share_factor for i in rows),
                opens,
                highs,
                lows,
            )
        assert actual == {
            instrument: (
                item.days,
                item.closes,
                item.volumes,
                item.share_factors,
                item.opens,
                item.highs,
                item.lows,
            )
            for instrument, item in expected.items()
        }


BAD_DAYS = [
    pytest.param((-5.0, 1.0, None), False, id="negative close"),
    pytest.param((5.0, 0.0, None), False, id="zero volume"),
    pytest.param((math.nan, 1.0, None), False, id="nan close"),
    pytest.param((5.0, math.inf, None), False, id="infinite volume"),
    pytest.param((5.0, 1.0, None), True, id="no bars"),
    pytest.param((5.0, 1.0, (5.0, 4.0, 3.0)), True, id="close above high"),
    pytest.param((5.0, 1.0, (2.0, 6.0, 3.0)), True, id="open below low"),
]


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize(("values", "full_bars"), BAD_DAYS)
def test_window_rejects_what_daily_series_rejects(implementation, values, full_bars):
    """DailySeries가 거부하는 값이면 window도 ValueError를 낸다.

    @doc: knowledge/semantic/design/Native.md#52-window
    """
    close, volume, bars = values
    table = implementation(1)
    table.add_column()
    table.put(0, 0, close, volume)
    if bars is not None:
        table.put_bars(0, 0, *bars)
    with pytest.raises(ValueError):
        table.window(0, 1, full_bars=full_bars)
    prices = {}
    if full_bars:
        open_, high, low = bars or (0.0, 0.0, 0.0)
        prices = {"opens": [Decimal(open_)], "highs": [Decimal(high)], "lows": [Decimal(low)]}
    with pytest.raises(ValueError):
        DailySeries(
            days=[date(2024, 1, 1)],
            closes=[Decimal(close)],
            volumes=[Decimal(volume)],
            share_factors=[Fraction(1)],
            **prices,
        )


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_window_leaves_out_days_without_trading_or_factor(implementation):
    """거래도 배율 표시도 없는 날과 열은 빠지고, 배율만 있는 날은 None 행이다.

    @doc: knowledge/semantic/design/Native.md#52-window
    """
    table = implementation(4)
    table.add_column()
    table.add_column()
    table.put(0, 1, 10.5, 3.0)
    table.mark_factor(0, 3)
    assert table.window(0, 4) == [(0, (1, 3), (10.5, None), (3.0, None), None, None, None)]
    assert table.window(2, 2) == []


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
@pytest.mark.parametrize(
    ("call", "error"),
    [
        pytest.param(lambda table: table.window(2, 1), ValueError, id="first after stop"),
        pytest.param(lambda table: table.window(0, 4), ValueError, id="stop after last day"),
        pytest.param(lambda table: table.window(-1, 1), ValueError, id="negative first"),
        pytest.param(lambda table: table.window(0, 1, full_bars=1), TypeError, id="full_bars int"),
        pytest.param(lambda table: table.window(0.0, 1), TypeError, id="float first"),
        pytest.param(lambda table: table.put(1, 0, 1.0, 1.0), IndexError, id="missing column"),
        pytest.param(lambda table: table.put(0, 3, 1.0, 1.0), IndexError, id="day after last"),
        pytest.param(lambda table: table.put(0, -1, 1.0, 1.0), IndexError, id="negative day"),
        pytest.param(lambda table: table.mark_factor(0, 3), IndexError, id="factor after last"),
        pytest.param(lambda table: table.put(0, 0, "1", 1.0), TypeError, id="text close"),
        pytest.param(
            lambda table: table.put_bars(0, 0, Decimal(1), 1.0, 1.0), TypeError, id="decimal open"
        ),
        pytest.param(lambda table: table.put(0, 0.0, 1.0, 1.0), TypeError, id="float day"),
    ],
)
def test_bad_arguments(implementation, call, error):
    """범위 밖 번호, 잘못된 구간과 타입은 정한 종류의 예외를 낸다.

    @doc: knowledge/semantic/design/Native.md#51-값-넣기
    """
    table = implementation(3)
    table.add_column()
    with pytest.raises(error):
        call(table)


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_negative_day_count(implementation):
    """거래일 수가 음수이면 ValueError다.

    @doc: knowledge/semantic/design/Native.md#51-값-넣기
    """
    with pytest.raises(ValueError):
        implementation(-1)


@pytest.mark.skipif(not HAS_RUST, reason="Rust module not installed")
def test_native_module_is_used_when_installed():
    """Rust 모듈이 설치되어 있으면 그것을 쓴다.

    @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
    """
    import roboframework_native

    assert _native.NATIVE is True
    assert _native.QuoteColumns is roboframework_native.QuoteColumns


def test_falls_back_to_python_with_warning(monkeypatch):
    """Rust 모듈이 없으면 대체 구현을 쓰고 RuntimeWarning으로 알린다.

    @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
    """
    monkeypatch.setitem(sys.modules, "roboframework_native", None)
    monkeypatch.delitem(sys.modules, "roboframework._native")
    # 다시 가져오면 패키지 속성도 바뀌므로 테스트가 끝나면 되돌린다.
    monkeypatch.setattr(roboframework, "_native", _native)
    with pytest.warns(RuntimeWarning, match="Python implementation"):
        module = importlib.import_module("roboframework._native")
    assert module.NATIVE is False
    assert module.QuoteColumns is _native_fallback.QuoteColumns
