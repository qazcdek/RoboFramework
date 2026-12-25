"""일봉 저장소의 원주가, 수정주가, 상장주식수, 지수 종가로 채운 시세 입력.

@doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
"""

import os
from array import array
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import batched
from types import MappingProxyType

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    read_backfill_status,
)

from .market_data import (
    DailyMarketData,
    DailyQuote,
    MissingIndexError,
    estimate_share_factor,
    require_day,
)

_MARKET = Market.KR
_INDEX = "KOSPI"
_RATE = "CD91"
# 금리 수집이 멈춘 것을 모르고 옛 금리로 계속 돌지 않게 한다.
_MAX_RATE_AGE = timedelta(days=30)
_COMMON_STOCK = "ST"
# 상장주식수의 출처가 이날부터 있다.
_FIRST_DAY = date(2020, 1, 2)
_SYMBOLS_PER_READ = 100
_CACHED_DAYS = 5
# 저장소의 가격은 소수 넷째 자리까지라 만 배 하면 정수다.
_PRICE_DIGITS = 4
_PRICE_NAMES = ("open", "high", "low", "close")


class MissingMarketDataError(Exception):
    """백테스트에 꼭 필요한 시세가 저장소에 없는 날이 있다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def __init__(self, message: str, days: Iterable[date] = ()) -> None:
        self.days = tuple(sorted(days))
        listed = ", ".join(day.isoformat() for day in self.days[:5])
        more = f" and {len(self.days) - 5} more" if len(self.days) > 5 else ""
        super().__init__(f"{message}: {listed}{more}" if listed else message)


class MissingAdjustedError(MissingMarketDataError):
    """거래된 종목이 있는데 어느 종목에도 수정주가가 없는 날이 있다. 지수 종가나 금리가 빠진 것과 가른다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """


class EarlyDataError(Exception):
    """2020년 앞의 날을 켰는데 채우기 표시가 없거나, 살아남은 종목뿐인데 알고 쓰겠다고 정하지 않았다.

    @doc: knowledge/semantic/design/Backtest.md#441-2020년-앞의-날
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class EarlyData:
    """2020년 앞의 날을 쓴 시세의 표시.

    @doc: knowledge/semantic/design/Backtest.md#441-2020년-앞의-날
    """

    start: date
    backfill_first_day: date
    survivors_only: bool
    accepted_survivors_only: bool
    delisted_count: int

    def to_document(self) -> dict[str, object]:
        """결과와 실험 기록에 적을 JSON 값."""
        return {
            "start": self.start.isoformat(),
            "backfill_first_day": self.backfill_first_day.isoformat(),
            "survivors_only": self.survivors_only,
            "accepted_survivors_only": self.accepted_survivors_only,
            "delisted_count": self.delisted_count,
        }


def check_early_days(
    data_dir: str | os.PathLike[str], start: date, *, accept_survivors_only: bool = False
) -> EarlyData:
    """2020년 앞의 start부터 쓸 수 있는지 채우기 표시를 보고 표시를 돌려준다. 못 쓰면 EarlyDataError.

    @doc: knowledge/semantic/design/Backtest.md#441-2020년-앞의-날
    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    if require_day(start, "start") >= _FIRST_DAY:
        raise ValueError(f"start {start} is not before {_FIRST_DAY}")
    if not isinstance(accept_survivors_only, bool):
        raise TypeError(f"accept_survivors_only must be bool, got {type(accept_survivors_only).__name__}")
    status = read_backfill_status(data_dir, _MARKET)
    if status is None:
        raise EarlyDataError(
            f"no backfill status is stored, so the stock data before {_FIRST_DAY} is unknown; "
            "run the backfill first (Data.md 16)"
        )
    if start < status.first_day:
        raise EarlyDataError(f"start {start} is before the first backfilled day {status.first_day}")
    if status.survivors_only and not accept_survivors_only:
        raise EarlyDataError(
            f"the stock data before {_FIRST_DAY} has only the survivors (delisted stocks are missing); "
            "accept it explicitly to use it anyway"
        )
    return EarlyData(
        start=start,
        backfill_first_day=status.first_day,
        survivors_only=status.survivors_only,
        accepted_survivors_only=accept_survivors_only and status.survivors_only,
        delisted_count=status.delisted_count,
    )


class StoredDailyMarketData(DailyMarketData):
    """저장소의 국내 일봉을 만들 때 모두 읽어 날마다 주는 시세.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        *,
        end: date,
        start: date = _FIRST_DAY,
        include_etf: bool = False,
        early_days: bool = False,
        accept_survivors_only: bool = False,
    ) -> None:
        if not isinstance(early_days, bool):
            raise TypeError(f"early_days must be bool, got {type(early_days).__name__}")
        self._early: EarlyData | None = None
        if require_day(start, "start") < _FIRST_DAY:
            if not early_days:
                raise ValueError(
                    f"start must not be before {_FIRST_DAY} unless early_days is set, got {start}"
                )
            self._early = check_early_days(data_dir, start, accept_survivors_only=accept_survivors_only)
        if start > require_day(end, "end"):
            raise ValueError(f"start {start} must not be after end {end}")
        if not isinstance(include_etf, bool):
            raise TypeError(f"include_etf must be bool, got {type(include_etf).__name__}")
        raw = RawDailyBarStore(data_dir)
        self._data_dir = data_dir
        self._named: dict[str, Mapping[date, Decimal]] = {}
        self._days = tuple(sorted(raw.stored_days(_MARKET, start, end)))
        self._index = _read_index(data_dir, self._days, start, end)
        self._rates = _read_rates(data_dir, self._days, min(start, _FIRST_DAY))
        self._positions = {day: position for position, day in enumerate(self._days)}
        groups = SecurityGroupStore(data_dir).read(_MARKET)
        self._series, self._unknown_groups = self._read_listed(raw, groups, include_etf)
        self._missing_adjusted = self._read_prices(raw, AdjustedDailyBarStore(data_dir))
        self._cache: OrderedDict[date, Mapping[Instrument, DailyQuote]] = OrderedDict()

    @property
    def early_data(self) -> EarlyData | None:
        """2020년 앞의 날을 썼으면 그 표시. 아니면 None."""
        return self._early

    @property
    def unknown_groups(self) -> frozenset[Instrument]:
        """증권그룹을 몰라서 넣지 않은 주식."""
        return self._unknown_groups

    @property
    def missing_adjusted(self) -> Mapping[Instrument, tuple[date, ...]]:
        """거래됐는데 수정주가가 없어 거래가 없던 날로 준 종목과 날."""
        return self._missing_adjusted

    def trading_days(self) -> Sequence[date]:
        """원주가가 저장된 날."""
        return self._days

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        """그날의 종목별 시세."""
        if day in self._cache:
            self._cache.move_to_end(day)
            return self._cache[day]
        position = self._position(day)
        start = datetime.combine(day, time(0), tzinfo=_MARKET.timezone)
        quotes = MappingProxyType(
            {
                instrument: series.quote(instrument, position, start)
                for instrument, series in self._series.items()
                if series.is_listed(position)
            }
        )
        self._cache[day] = quotes
        if len(self._cache) > _CACHED_DAYS:
            self._cache.popitem(last=False)
        return quotes

    def index_close(self, day: date) -> Decimal:
        """그날 KOSPI의 종가."""
        self._position(day)
        return self._index[day]

    def risk_free_rate(self, day: date) -> Decimal:
        """그날까지 나온 가장 최근의 CD 91일 금리(연이율, %)."""
        self._position(day)
        return self._rates[day]

    def named_index_closes(self, name: str, start: date, end: date) -> Mapping[date, Decimal]:
        """지수 종가 저장소의 name(예: KOSPI200). 처음 부를 때 거래일 전체를 읽어 둔다."""
        if name not in self._named:
            self._named[name] = _read_named_index(self._data_dir, name, self._days)
        return {day: close for day, close in self._named[name].items() if start <= day <= end}

    def next_listed_day(self, instrument: Instrument, day: date) -> date | None:
        """그 종목의 행이 있는 day 뒤의 첫 거래일. 만들 때 든 배열에서 찾는다."""
        series = self._series.get(instrument)
        if series is None:
            return None
        found = series.listed.find(1, bisect_right(self._days, day))
        return None if found < 0 else self._days[found]

    def last_traded_day(self, instrument: Instrument, day: date) -> date | None:
        """원주가로 거래된 day까지의 마지막 날. 수정주가가 없어 버린 봉의 날(missing_adjusted)도 넣는다."""
        stop = bisect_right(self._days, day)
        found: date | None = None
        series = self._series.get(instrument)
        if series is not None:
            volumes = series.volumes
            for position in range(stop - 1, -1, -1):
                if volumes[position]:
                    found = self._days[position]
                    break
        dropped = [skipped for skipped in self._missing_adjusted.get(instrument, ()) if skipped <= day]
        if dropped and (found is None or max(dropped) > found):
            found = max(dropped)
        return found

    def _position(self, day: date) -> int:
        if day not in self._positions:
            raise ValueError(f"{day} is not a trading day")
        return self._positions[day]

    def _read_listed(
        self, raw: RawDailyBarStore, groups: Mapping[str, str], include_etf: bool
    ) -> tuple[dict[Instrument, "_Series"], frozenset[Instrument]]:
        """넣을 종목과 그룹을 모르는 종목을 가리고, 넣을 종목의 상장주식수를 채운다."""
        found: dict[Instrument, _Series] = {}
        unknown: set[Instrument] = set()
        for first, last in _months(self._days):
            for instrument, shares in raw.read_listed_shares(_MARKET, first, last).items():
                if instrument.asset_class is AssetClass.ETF:
                    is_wanted = include_etf
                else:
                    group = groups.get(instrument.symbol)
                    is_wanted = group == _COMMON_STOCK
                    if group is None:
                        unknown.add(instrument)
                if not is_wanted:
                    continue
                if instrument not in found:
                    found[instrument] = _Series(len(self._days))
                series = found[instrument]
                for day, count in shares.items():
                    position = self._positions[day]
                    series.shares[position] = count
                    series.listed[position] = count > 0
        if self._early is not None:
            self._read_early_rows(raw, groups, include_etf, found, unknown)
        if not found:
            raise ValueError(
                f"no instrument is left; {len(unknown)} stocks have no stored security group"
            )
        return found, frozenset(unknown)

    def _read_early_rows(
        self,
        raw: RawDailyBarStore,
        groups: Mapping[str, str],
        include_etf: bool,
        found: dict[Instrument, "_Series"],
        unknown: set[Instrument],
    ) -> None:
        """2020년 앞은 상장주식수가 비어 있으므로 원주가에 행이 있는 날을 상장된 날로 본다."""
        early = [day for day in self._days if day < _FIRST_DAY]
        if not early:
            return
        first, last = early[0], early[-1]
        rows = {
            instrument: [bar.start.date() for bar in bars]
            for instrument, bars in raw.read_bars(_MARKET, first, last).items()
        }
        for instrument, days in raw.read_untraded(_MARKET, first, last).items():
            rows.setdefault(instrument, []).extend(days)
        for instrument, days in rows.items():
            if instrument.asset_class is AssetClass.ETF:
                is_wanted = include_etf
            else:
                group = groups.get(instrument.symbol)
                is_wanted = group == _COMMON_STOCK
                if group is None:
                    unknown.add(instrument)
            if not is_wanted:
                continue
            if instrument not in found:
                found[instrument] = _Series(len(self._days))
            for day in days:
                found[instrument].listed[self._positions[day]] = 1

    def _read_prices(
        self, raw: RawDailyBarStore, adjusted: AdjustedDailyBarStore
    ) -> Mapping[Instrument, tuple[date, ...]]:
        """봉과 배율을 채우고, 거래됐는데 수정주가가 없는 날을 돌려준다."""
        first, last = self._days[0], self._days[-1]
        missing: dict[Instrument, tuple[date, ...]] = {}
        # 하루라도 수정주가를 견준 종목이 있는 날은 통째로 빠진 날이 아니다.
        covered: set[date] = set()
        for chunk in batched(sorted(self._series, key=lambda item: item.symbol), _SYMBOLS_PER_READ):
            symbols = [instrument.symbol for instrument in chunk]
            raw_bars = raw.read_bars(_MARKET, first, last, symbols)
            adjusted_bars = adjusted.read_bars(_MARKET, first, last, symbols)
            for instrument in chunk:
                closes = {
                    bar.start.date(): bar.close
                    for bar in adjusted_bars.get(instrument, ())
                    if bar.close > 0
                }
                skipped = self._fill(
                    self._series[instrument], raw_bars.get(instrument, ()), closes, covered
                )
                if skipped:
                    missing[instrument] = skipped
        absent = {day for days in missing.values() for day in days} - covered
        if absent:
            raise MissingAdjustedError("no adjusted price is stored on", absent)
        return MappingProxyType(missing)

    def _fill(
        self,
        series: "_Series",
        bars: Sequence[Bar],
        adjusted: Mapping[date, Decimal],
        covered: set[date],
    ) -> tuple[date, ...]:
        skipped: list[date] = []
        previous: tuple[Decimal, Decimal, int] | None = None
        for bar in bars:
            if bar.low <= 0 or bar.volume <= 0:
                continue
            day = bar.start.date()
            if day not in adjusted:
                skipped.append(day)
                continue
            covered.add(day)
            position = self._positions[day]
            current = (bar.close, adjusted[day], series.shares[position])
            series.put(position, bar, _factor(previous, current))
            previous = current
        return tuple(skipped)


class _Series:
    """한 종목의 모든 거래일 값. 행이 없는 날은 상장주식수가, 거래가 없던 날은 거래량이 0이다."""

    __slots__ = ("factors", "listed", "prices", "shares", "volumes")

    def __init__(self, count: int) -> None:
        empty = array("q", [0]) * count
        # 2020년 앞은 상장주식수가 비어(0) 있어도 원주가에 행이 있으면 상장된 날이다.
        self.listed = bytearray(count)
        self.shares = empty[:]
        self.volumes = empty[:]
        self.prices = tuple(empty[:] for _ in _PRICE_NAMES)
        self.factors: dict[int, Fraction] = {}

    def put(self, position: int, bar: Bar, factor: Fraction) -> None:
        for name, values in zip(_PRICE_NAMES, self.prices, strict=True):
            values[position] = int(getattr(bar, name).scaleb(_PRICE_DIGITS))
        self.volumes[position] = int(bar.volume)
        if factor != 1:
            self.factors[position] = factor

    def is_listed(self, position: int) -> bool:
        return bool(self.listed[position])

    def quote(self, instrument: Instrument, position: int, start: datetime) -> DailyQuote:
        if not self.volumes[position]:
            return _NO_TRADING
        prices = (Decimal(values[position]).scaleb(-_PRICE_DIGITS) for values in self.prices)
        bar = Bar(
            instrument=instrument,
            interval=BarInterval.DAY,
            start=start,
            volume=Decimal(self.volumes[position]),
            **dict(zip(_PRICE_NAMES, prices, strict=True)),
        )
        return DailyQuote(bar=bar, share_factor=self.factors.get(position, _ONE))


_ONE = Fraction(1)
_NO_TRADING = DailyQuote(bar=None)


def _factor(
    previous: tuple[Decimal, Decimal, int] | None, current: tuple[Decimal, Decimal, int]
) -> Fraction:
    if previous is None:
        return _ONE
    # 두 날의 가격 비율이 같으면 사건이 없다. 거의 모든 날이 이 경우라 분수 계산을 건너뛴다.
    if previous[0] * current[1] == previous[1] * current[0]:
        return _ONE
    previous_shares, shares = previous[2], current[2]
    if not previous_shares or not shares:
        # 2020년 앞은 상장주식수를 모르므로 같다고 놓아 가격 비율로만 정한다.
        previous_shares = shares = 1
    return estimate_share_factor(
        previous_raw=previous[0],
        previous_adjusted=previous[1],
        previous_shares=previous_shares,
        raw=current[0],
        adjusted=current[1],
        shares=shares,
    )


def _read_index(
    data_dir: str | os.PathLike[str], days: Sequence[date], start: date, end: date
) -> dict[date, Decimal]:
    """원주가가 있는 날의 지수 종가를 읽고, 한쪽만 있는 날이 있으면 멈춘다."""
    if not days:
        raise MissingMarketDataError(f"no raw price is stored from {start} to {end}")
    closes = IndexCloseStore(data_dir).read(_MARKET, _INDEX, days[0], days[-1])
    without_index = set(days) - closes.keys()
    if without_index:
        raise MissingMarketDataError(f"no {_INDEX} close is stored on", without_index)
    without_raw = closes.keys() - set(days)
    if without_raw:
        raise MissingMarketDataError("no raw price is stored on", without_raw)
    return closes


def _read_named_index(
    data_dir: str | os.PathLike[str], name: str, days: Sequence[date]
) -> Mapping[date, Decimal]:
    closes = IndexCloseStore(data_dir).read(_MARKET, name, days[0], days[-1])
    if not closes:
        raise MissingIndexError(name, _missing_index_message(name, days[0], days[-1]))
    return MappingProxyType(dict(closes))


def require_stored_indexes(
    data_dir: str | os.PathLike[str],
    names: Iterable[str],
    *,
    end: date,
    start: date = _FIRST_DAY,
) -> None:
    """지수마다 기간 안의 원주가가 저장된 모든 날에 종가가 있는지 본다. 빠진 날이 있으면 MissingIndexError.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """
    store = IndexCloseStore(data_dir)
    days = sorted(RawDailyBarStore(data_dir).stored_days(_MARKET, start, end))
    for name in names:
        closes = store.read(_MARKET, name, start, end)
        if not closes:
            raise MissingIndexError(name, _missing_index_message(name, start, end))
        missing = [day for day in days if day not in closes]
        if missing:
            raise MissingIndexError(
                name,
                f"the index {name} has no close on {len(missing)} of the {len(days)} days with stock prices "
                f"from {start} to {end} (first {missing[0]}, last {missing[-1]}); "
                "collect the index closes into the data folder first",
            )


def _missing_index_message(name: str, start: date, end: date) -> str:
    return (
        f"no close of the index {name} is stored from {start} to {end}; "
        "collect the index closes into the data folder first"
    )


def _read_rates(
    data_dir: str | os.PathLike[str], days: Sequence[date], since: date
) -> dict[date, Decimal]:
    """거래일마다 그날까지 나온 가장 최근 금리를 찾는다. since 앞의 금리는 읽지 않는다."""
    # 첫 거래일보다 먼저 나온 값도 쓸 수 있으므로 since(기본은 2020-01-02)부터 읽는다.
    stored = IndexCloseStore(data_dir).read(_MARKET, _RATE, since, days[-1])
    if not stored:
        raise MissingMarketDataError(
            f"no {_RATE} interest rate is stored; "
            "run DailyBarCollector.collect_interest_rates() or collect() first"
        )
    published = sorted(stored)
    rates: dict[date, Decimal] = {}
    missing: list[date] = []
    for day in days:
        position = bisect_right(published, day) - 1
        if position < 0 or day - published[position] > _MAX_RATE_AGE:
            missing.append(day)
        else:
            rates[day] = stored[published[position]]
    if missing:
        raise MissingMarketDataError(f"no recent {_RATE} interest rate is stored for", missing)
    return rates


def _months(days: Sequence[date]) -> Iterator[tuple[date, date]]:
    """거래일을 달마다 나눈 첫날과 마지막 날."""
    first = days[0]
    while first <= days[-1]:
        following = (first.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield first, min(following - timedelta(days=1), days[-1])
        first = following
