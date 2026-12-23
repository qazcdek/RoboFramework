"""보관한 시세: QuoteColumns로 만든 자료와 맞춘 결과가 예전과 같고 통계량 계산이 그것을 씀(Rust와 대체 구현).

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework import _native, _native_fallback
from roboframework.backtest import DailyQuote, PastMarketData, history, run_walk_forward
from roboframework.features import DailySeries
from roboframework.features.series import AlignedSeries, Calendar, align_all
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


def _plain(aligned: AlignedSeries) -> tuple:
    fields = ("closes", "volumes", "trading_values", "last_traded", "opens", "highs", "lows")
    return tuple(None if getattr(aligned, n) is None else list(getattr(aligned, n)) for n in fields) + (
        aligned.share_event_days,
        aligned.share_scales(),
    )


def test_aligned_result_is_used_and_the_same(
    columns: str, market_data: Callable, random_walk: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """통계량 계산에 넘기는 거래일이 그 구간이면 맞춘 결과를 다시 계산하지 않고 쓰며, 그 값이 같다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    prices = random_walk(5, 80)
    items = list(prices)
    prices[items[0]][30:33] = [None] * 3
    prices[items[1]][50] = None
    source = market_data(prices, factors={(items[1], 50): Fraction(5), (items[2], 61): Fraction(1, 2)})
    past = PastMarketData(source, source.days[-1])
    series = past.daily_series(40, full_bars=True)
    trading_days = past.trading_days()[-40:]
    for item in series.values():
        assert item._prealigned is not None
        assert item._prealigned.days == tuple(trading_days)
    calendar = Calendar(trading_days)
    computed = {item: AlignedSeries(calendar, one) for item, one in series.items()}
    built = []
    original = AlignedSeries.__init__

    def counting(self: AlignedSeries, *arguments: object) -> None:
        built.append(self)
        original(self, *arguments)

    monkeypatch.setattr(AlignedSeries, "__init__", counting)
    reused = align_all(calendar, series)
    assert built == []
    for item, aligned in reused.items():
        assert aligned.known_returns is not None
        assert _plain(aligned) == _plain(computed[item])
    # 다른 거래일 목록이면 맞춘 결과를 쓰지 않고 다시 계산한다.
    align_all(Calendar(past.trading_days()[-41:]), series)
    assert len(built) == len(series)


def test_walk_forward_reuses_every_aligned_result(
    columns: str,
    market_data: Callable,
    random_walk: Callable,
    experiment: Callable,
    settings: Callable,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """학습, 예측, 정답, 기본 종목군이 넘기는 거래일이 자료의 구간과 같아 다시 맞추는 일이 없다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    built = []
    original = AlignedSeries.__init__

    def counting(self: AlignedSeries, *arguments: object) -> None:
        built.append(self)
        original(self, *arguments)

    monkeypatch.setattr(AlignedSeries, "__init__", counting)
    source = market_data(random_walk(12, 280))
    run_walk_forward(
        data=source,
        as_of=source.days[-1] + timedelta(days=100),
        experiment=experiment(),
        settings=settings(),
    )
    assert built == []
