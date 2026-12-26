"""저장소로 채운 시세를 열로 읽기로 바꾼 뒤에도 봉으로 읽던 길과 비트까지 같다(I60).

봉으로 읽던 길(read_bars로 종목 100개씩, 상장주식수는 달마다, quotes가 날마다 Bar를 검사하며 만듦)을
이 시험 안에 그대로 두고, 지어낸 자료(상장과 폐지, 거래정지, 2020년 앞의 빈 상장주식수, 분할)로 견준다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Iterator, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from roboframework.backtest import PastMarketData, StoredDailyMarketData, stored_data
from roboframework.backtest.history import QuoteHistory
from roboframework.backtest.market_data import DailyQuote, estimate_share_factor
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    BackfillStatus,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    StorageError,
)
from roboframework.storage.backfill import BackfillStatusLog
from roboframework.storage.read_benchmark import make_data

KR = Market.KR
EARLY_START = date(2018, 1, 2)
LATE_START = date(2020, 1, 2)
END = date(2021, 12, 31)


def _make(folder: Path, seed: int) -> None:
    """지어낸 일봉에 지수, 금리, 증권그룹(일부는 리츠, 일부는 모름), 채우기 표시를 더한다."""
    make_data(folder, symbols=60, first_year=2018, last_year=2021, seed=seed)
    raw = RawDailyBarStore(folder)
    days = sorted(raw.stored_days(KR, date(2018, 1, 1), END))
    IndexCloseStore(folder).update(KR, "KOSPI", {day: Decimal(2000) for day in days})
    IndexCloseStore(folder).update(KR, "CD91", {day: Decimal("3.5") for day in days})
    symbols = sorted(
        {item.symbol for item in raw.read_listed_shares(KR, LATE_START, END)}
        | {item.symbol for item in raw.read_untraded(KR, EARLY_START, END)}
        | {item.symbol for item in raw.read_bars(KR, EARLY_START, END)}
    )
    groups = {symbol: ("RT" if index % 11 == 3 else "ST") for index, symbol in enumerate(symbols)}
    for symbol in symbols[5::13]:
        del groups[symbol]
    SecurityGroupStore(folder).update(KR, groups)
    _edit_adjusted(folder, symbols)
    BackfillStatusLog(folder).write(
        KR,
        BackfillStatus(
            first_day=days[0], survivors_only=False, delisted_count=1, delisted_sha256="a" * 64
        ),
    )


def _edit_adjusted(folder: Path, symbols: list[str]) -> None:
    """종목 몇에 분할(그 앞의 수정주가를 반으로, 2019년과 2021년)과 수정주가가 빠진 날을 넣는다."""
    adjusted = AdjustedDailyBarStore(folder)
    stored = adjusted.read_bars(KR, EARLY_START, END)
    edits: dict[Instrument, list[AdjustedDay]] = {}
    for index, (instrument, bars) in enumerate(stored.items()):
        if index % 4 == 1:
            cut = date(2019, 6, 3) if index % 8 == 1 else date(2021, 3, 2)
            edits[instrument] = [
                AdjustedDay(day=bar.start.date(), bar=_halved(bar) if bar.start.date() < cut else bar)
                for bar in bars
            ]
        elif index % 9 == 2:
            edits[instrument] = [
                AdjustedDay(day=bar.start.date(), bar=None if position % 17 == 5 else bar)
                for position, bar in enumerate(bars)
            ]
    adjusted.replace(KR, edits)


def _halved(bar: Bar) -> Bar:
    half = Decimal("0.5")
    return Bar(
        instrument=bar.instrument,
        interval=bar.interval,
        start=bar.start,
        open=(bar.open * half).quantize(Decimal("0.0001")),
        high=(bar.high * half).quantize(Decimal("0.0001")),
        low=(bar.low * half).quantize(Decimal("0.0001")),
        close=(bar.close * half).quantize(Decimal("0.0001")),
        volume=bar.volume,
    )


@pytest.fixture(scope="module", params=[0, 1, 2])
def data_dir(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """씨앗마다 지어낸 자료 폴더 하나.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    folder = tmp_path_factory.mktemp(f"columns{request.param}") / "data"
    _make(folder, request.param)
    return folder


class _BarReading:
    """열로 읽기 앞의 StoredDailyMarketData가 하던 대로 봉으로 읽은 값."""

    def __init__(self, data_dir: Path, start: date, include_etf: bool) -> None:
        raw = RawDailyBarStore(data_dir)
        adjusted = AdjustedDailyBarStore(data_dir)
        groups = SecurityGroupStore(data_dir).read(KR)
        self.days = sorted(raw.stored_days(KR, start, END))
        self.unknown: set[Instrument] = set()
        self.listed: dict[Instrument, set[date]] = {}
        shares: dict[Instrument, dict[date, int]] = {}
        for first, last in _months(self.days):
            for instrument, counts in raw.read_listed_shares(KR, first, last).items():
                if not self._wanted(instrument, groups, include_etf):
                    continue
                self.listed.setdefault(instrument, set())
                shares.setdefault(instrument, {})
                for day, count in counts.items():
                    shares[instrument][day] = count
                    if count > 0:
                        self.listed[instrument].add(day)
        early = [day for day in self.days if day < date(2020, 1, 2)]
        if early:
            rows = {
                instrument: [bar.start.date() for bar in bars]
                for instrument, bars in raw.read_bars(KR, early[0], early[-1]).items()
            }
            for instrument, days in raw.read_untraded(KR, early[0], early[-1]).items():
                rows.setdefault(instrument, []).extend(days)
            for instrument, days in rows.items():
                if self._wanted(instrument, groups, include_etf):
                    self.listed.setdefault(instrument, set()).update(days)
        self.bars: dict[Instrument, dict[date, tuple[Bar, Fraction]]] = {}
        self.missing: dict[Instrument, tuple[date, ...]] = {}
        first, last = self.days[0], self.days[-1]
        for instrument in sorted(self.listed, key=lambda item: item.symbol):
            closes = {
                bar.start.date(): bar.close
                for bar in adjusted.read_bars(KR, first, last, [instrument.symbol]).get(instrument, ())
                if bar.close > 0
            }
            kept: dict[date, tuple[Bar, Fraction]] = {}
            skipped: list[date] = []
            previous: tuple[Decimal, Decimal, int] | None = None
            for bar in raw.read_bars(KR, first, last, [instrument.symbol]).get(instrument, ()):
                day = bar.start.date()
                if bar.low <= 0 or bar.volume <= 0:
                    continue
                if day not in closes:
                    skipped.append(day)
                    continue
                current = (bar.close, closes[day], shares.get(instrument, {}).get(day, 0))
                kept[day] = (bar, _old_factor(previous, current))
                previous = current
            self.bars[instrument] = kept
            if skipped:
                self.missing[instrument] = tuple(skipped)

    def _wanted(self, instrument: Instrument, groups: Mapping[str, str], include_etf: bool) -> bool:
        if instrument.asset_class is AssetClass.ETF:
            return include_etf
        group = groups.get(instrument.symbol)
        if group is None:
            self.unknown.add(instrument)
        return group == "ST"

    def quotes(self, day: date) -> list[tuple[Instrument, DailyQuote]]:
        start = datetime.combine(day, time(0), tzinfo=KR.timezone)
        found = []
        for instrument, days in self.listed.items():
            if day not in days:
                continue
            kept = self.bars[instrument].get(day)
            if kept is None:
                found.append((instrument, DailyQuote(bar=None)))
                continue
            bar, factor = kept
            rebuilt = Bar(
                instrument=instrument,
                interval=BarInterval.DAY,
                start=start,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            found.append((instrument, DailyQuote(bar=rebuilt, share_factor=factor)))
        return found


def _old_factor(
    previous: tuple[Decimal, Decimal, int] | None, current: tuple[Decimal, Decimal, int]
) -> Fraction:
    if previous is None or previous[0] * current[1] == previous[1] * current[0]:
        return Fraction(1)
    previous_shares, shares = previous[2], current[2]
    if not previous_shares or not shares:
        previous_shares = shares = 1
    return estimate_share_factor(
        previous_raw=previous[0],
        previous_adjusted=previous[1],
        previous_shares=previous_shares,
        raw=current[0],
        adjusted=current[1],
        shares=shares,
    )


def _months(days: list[date]) -> Iterator[tuple[date, date]]:
    first = days[0]
    while first <= days[-1]:
        following = (first.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield first, min(following - timedelta(days=1), days[-1])
        first = following


@pytest.mark.parametrize(
    ("start", "include_etf"), [(EARLY_START, False), (LATE_START, True), (date(2020, 3, 16), False)]
)
def test_quotes_match_the_bar_reading(data_dir: Path, start: date, include_etf: bool) -> None:
    """날마다의 시세와 빠진 수정주가, 그룹을 모르는 종목, 다음 상장일과 마지막 거래일이 봉으로 읽던 길과 같다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    data = StoredDailyMarketData(
        data_dir, end=END, start=start, include_etf=include_etf, early_days=start < LATE_START
    )
    expected = _BarReading(data_dir, start, include_etf)
    assert list(data.trading_days()) == expected.days
    assert data.unknown_groups == frozenset(expected.unknown)
    assert dict(data.missing_adjusted) == expected.missing
    # 자료에 배율이 1이 아닌 날과 수정주가가 빠진 날이 있어야 견줌이 뜻이 있다.
    assert any(factor != 1 for bars in expected.bars.values() for _, factor in bars.values())
    assert expected.missing
    for day in expected.days:
        assert repr(list(data.quotes(day).items())) == repr(expected.quotes(day))
    instruments = sorted(expected.listed, key=lambda item: item.symbol)
    for day in expected.days[::40]:
        for instrument in instruments:
            later = [item for item in expected.days if item > day and item in expected.listed[instrument]]
            assert data.next_listed_day(instrument, day) == (later[0] if later else None)
            # 수정주가가 없어 버린 봉의 날도 원주가로는 거래된 날이다.
            traded = [
                item
                for item in (*expected.bars[instrument], *expected.missing.get(instrument, ()))
                if item <= day
            ]
            assert data.last_traded_day(instrument, day) == (max(traded) if traded else None)


def test_history_rows_give_the_same_series_as_quotes(data_dir: Path) -> None:
    """history_rows로 채운 통계량 입력이 quotes로 채운 것과 repr까지 같다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    data = StoredDailyMarketData(data_dir, end=END, start=EARLY_START, early_days=True)
    days = data.trading_days()
    from_rows = PastMarketData(data, days[-1])
    from_quotes = QuoteHistory(days, data.quotes)
    for first in (0, 37, len(days) - 300):
        for full_bars in (False, True):
            rows_series = from_rows._history.series(first, len(days), full_bars=full_bars)
            assert repr(list(rows_series.items())) == repr(
                list(from_quotes.series(first, len(days), full_bars=full_bars).items())
            )
    assert data.history_rows(days[5]) == [
        (
            instrument,
            float(quote.bar.close),
            float(quote.bar.volume),
            float(quote.bar.open),
            float(quote.bar.high),
            float(quote.bar.low),
            quote.share_factor,
        )
        for instrument, quote in data.quotes(days[5]).items()
        if quote.bar is not None
    ]


def test_universe_wrapper_filters_history_rows(data_dir: Path) -> None:
    """실행기가 종목을 거른 시세는 행도 그 종목으로 거른다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    from roboframework.backtest.runner import _UniverseMarketData

    data = StoredDailyMarketData(data_dir, end=END)
    day = data.trading_days()[10]
    chosen = frozenset(list(data.quotes(day))[::3])
    wrapped = _UniverseMarketData(data, chosen)
    assert [row[0] for row in wrapped.history_rows(day)] == [
        instrument
        for instrument, quote in wrapped.quotes(day).items()
        if quote.bar is not None
    ]


@pytest.mark.parametrize(("start", "dropped"), [(LATE_START, date(2021, 3, 3)), (EARLY_START, date(2018, 5, 2))])
def test_rows_on_a_day_that_is_not_a_trading_day_are_refused(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, start: date, dropped: date
) -> None:
    """읽기를 시작할 때의 거래일에 없는 날의 행(읽는 사이에 채운 날)은 다음 거래일에 넣지 않고 StorageError다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    stored_days = RawDailyBarStore.stored_days

    def without(self: RawDailyBarStore, market: Market, first: date, last: date) -> object:
        days = stored_days(self, market, first, last)
        assert dropped in days
        return [day for day in days if day != dropped]

    monkeypatch.setattr(RawDailyBarStore, "stored_days", without)
    monkeypatch.setattr(
        stored_data, "_read_index", lambda folder, days, first, last: dict.fromkeys(days, Decimal(2000))
    )
    with pytest.raises(StorageError, match="changed while reading"):
        StoredDailyMarketData(data_dir, end=END, start=start, early_days=start < LATE_START)
