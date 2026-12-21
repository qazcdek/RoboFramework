"""보관한 시세: QuoteColumns로 만든 자료가 날마다 Decimal로 다시 만든 자료와 같음(Rust와 대체 구현).

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework import _native, _native_fallback
from roboframework.backtest import DailyQuote, PastMarketData, history
from roboframework.features import DailySeries
from roboframework.market import Instrument


def _reference(
    days: Sequence[date],
    quotes: Mapping[date, Mapping[Instrument, DailyQuote]],
    first: int,
    stop: int,
    *,
    full_bars: bool,
) -> dict[Instrument, DailySeries]:
    """바꾸기 전의 방법: 종목마다 구간의 값을 Decimal로 옮겨 DailySeries를 새로 만든다."""
    rows: dict[Instrument, list[tuple[int, DailyQuote]]] = {}
    for position in range(first, stop):
        for item, quote in quotes[days[position]].items():
            if quote.bar is not None or quote.share_factor != 1:
                rows.setdefault(item, []).append((position, quote))
    result = {}
    for item, picked in rows.items():

        def values(name: str, picked: list = picked) -> list[Decimal | None]:
            return [
                None if quote.bar is None else Decimal(float(getattr(quote.bar, name)))
                for _, quote in picked
            ]

        prices = (
            {"opens": values("open"), "highs": values("high"), "lows": values("low")}
            if full_bars
            else {}
        )
        result[item] = DailySeries(
            days=[days[position] for position, _ in picked],
            closes=values("close"),
            volumes=values("volume"),
            share_factors=[quote.share_factor for _, quote in picked],
            **prices,
        )
    return result


@pytest.fixture(params=["native", "fallback"])
def columns(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Rust 확장 모듈과 대체 구현으로 한 번씩 돈다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    if request.param == "native":
        if not _native.NATIVE:
            pytest.skip("the Rust extension is not installed")
        monkeypatch.setattr(history, "QuoteColumns", _native.QuoteColumns)
    else:
        monkeypatch.setattr(history, "QuoteColumns", _native_fallback.QuoteColumns)
    return request.param


def test_series_is_the_same_as_rebuilding_each_day(
    columns: str, market_data: Callable, random_walk: Callable
) -> None:
    """거래정지, 분할, 상장 전과 폐지 뒤가 섞인 시세에서 어느 구간이든 예전 방법과 한 자리까지 같다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    prices = random_walk(6, 60)
    items = list(prices)
    generator = random.Random(5)
    for item in items:
        for position in generator.sample(range(60), 8):
            prices[item][position] = None
    prices[items[0]][:20] = [None] * 20
    prices[items[1]][45:] = [None] * 15
    factors = {
        (items[2], 30): Fraction(5),
        (items[3], 12): Fraction(1, 10),
        (items[4], 40): Fraction(3, 2),
    }
    prices[items[3]][12] = None
    source = market_data(prices, factors=factors)
    quotes = {day: source.quotes(day) for day in source.days}
    past = PastMarketData(source, source.days[-1])
    stored = past._history
    days = source.days
    for first, stop, full_bars in (
        (0, 60, False),
        (10, 25, False),
        (10, 25, True),
        (0, 60, True),
        (30, 31, False),
        (25, 25, False),
        (44, 60, True),
    ):
        found = stored.series(first, stop, full_bars=full_bars)
        expected = _reference(days, quotes, first, stop, full_bars=full_bars)
        assert found == expected, (first, stop, full_bars)
    # 공개된 길로 읽어도 같다.
    assert dict(past.daily_series(20)) == _reference(days, quotes, 40, 60, full_bars=False)


def test_each_day_is_read_once(columns: str, market_data: Callable, random_walk: Callable) -> None:
    """종가만 읽은 날은 시가·고가·저가를 달라고 할 때만 한 번 더 읽는다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    source = market_data(random_walk(3, 20))
    past = PastMarketData(source, source.days[-1])
    past.daily_series(10)
    past.daily_series(10)
    assert sorted(source.requested) == sorted(source.days[10:])
    past.daily_series(5, full_bars=True)
    assert len(source.requested) == 15
