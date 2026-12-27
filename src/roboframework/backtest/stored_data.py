"""일봉 저장소의 원주가, 수정주가, 상장주식수, 지수 종가로 채운 시세 입력.

@doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
"""

import os
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import batched
from types import MappingProxyType
from typing import TYPE_CHECKING

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    StorageError,
    read_backfill_status,
)
from roboframework.storage.daily_bars import PRICE_SCALE, BarColumns

if TYPE_CHECKING:
    import numpy as np

from .external import StoredExternalSource
from .market_data import (
    DailyMarketData,
    DailyQuote,
    HistoryRow,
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
# 열로 읽은 가격은 PRICE_SCALE(만) 배의 정수다.
_PRICE_SCALE = PRICE_SCALE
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
        import numpy as np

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
        self._day_values = np.array(self._days, dtype="datetime64[D]")
        groups = SecurityGroupStore(data_dir).read(_MARKET)
        # 거래일 × 종목의 배열. 종목 번호는 _instruments의 차례다.
        self._unknown_groups = self._read_listed(raw, groups, include_etf)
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
        import numpy as np

        if day in self._cache:
            self._cache.move_to_end(day)
            return self._cache[day]
        position = self._position(day)
        start = datetime.combine(day, time(0), tzinfo=_MARKET.timezone)
        volumes = self._volumes[position].tolist()
        prices = [values[position].tolist() for values in self._prices]
        factors = self._factors
        found: dict[Instrument, DailyQuote] = {}
        for number in np.flatnonzero(self._listed[position]).tolist():
            instrument = self._instruments[number]
            volume = volumes[number]
            if not volume:
                found[instrument] = _NO_TRADING
                continue
            bar = _checked_bar(
                instrument, start, *(_price(values[number]) for values in prices), Decimal(volume)
            )
            found[instrument] = DailyQuote(bar=bar, share_factor=factors[number].get(position, _ONE))
        quotes = MappingProxyType(found)
        self._cache[day] = quotes
        if len(self._cache) > _CACHED_DAYS:
            self._cache.popitem(last=False)
        return quotes

    def external_source(self) -> StoredExternalSource:
        """같은 데이터 폴더의 시세 밖의 자료(Data.md 19절)를 읽는 원천."""
        return StoredExternalSource(self._data_dir)

    def history_rows(self, day: date) -> list[HistoryRow]:
        """그날 거래된 종목마다 float 값. quotes와 같은 차례와 값이며 Bar를 만들지 않는다.

        @doc: knowledge/semantic/design/Backtest.md#441-2020년-앞의-날
        """
        import numpy as np

        position = self._position(day)
        numbers = np.flatnonzero(
            self._listed[position].astype(bool) & (self._volumes[position] > 0)
        )
        opens, highs, lows, closes = (
            (values[position, numbers] / _PRICE_SCALE).tolist() for values in self._prices
        )
        volumes = self._volumes[position, numbers].astype(np.float64).tolist()
        factors = self._factors
        instruments = self._instruments
        return [
            (instruments[number], close, volume, open_, high, low, factors[number].get(position, _ONE))
            for number, close, volume, open_, high, low in zip(
                numbers.tolist(), closes, volumes, opens, highs, lows, strict=True
            )
        ]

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
        import numpy as np

        number = self._numbers.get(instrument)
        if number is None:
            return None
        first = bisect_right(self._days, day)
        found = np.flatnonzero(self._listed[first:, number])
        return self._days[first + int(found[0])] if len(found) else None

    def last_traded_day(self, instrument: Instrument, day: date) -> date | None:
        """원주가로 거래된 day까지의 마지막 날. 수정주가가 없어 버린 봉의 날(missing_adjusted)도 넣는다."""
        import numpy as np

        stop = bisect_right(self._days, day)
        found: date | None = None
        number = self._numbers.get(instrument)
        if number is not None:
            traded = np.flatnonzero(self._volumes[:stop, number])
            if len(traded):
                found = self._days[int(traded[-1])]
        dropped = [skipped for skipped in self._missing_adjusted.get(instrument, ()) if skipped <= day]
        if dropped and (found is None or max(dropped) > found):
            found = max(dropped)
        return found

    def _position(self, day: date) -> int:
        if day not in self._positions:
            raise ValueError(f"{day} is not a trading day")
        return self._positions[day]

    def _day_positions(self, days: "np.ndarray") -> "np.ndarray":
        """datetime64[D] 날들의 거래일 번호. 거래일 목록에 없는 날이 있으면 StorageError.

        읽는 사이에 수집이 빠진 날을 채우면 그 날의 행이 생긴다. 다음 거래일에 조용히 넣지 않는다.
        """
        import numpy as np

        positions = np.searchsorted(self._day_values, days)
        inside = positions < len(self._day_values)
        known = np.zeros(len(days), dtype=bool)
        known[inside] = self._day_values[positions[inside]] == days[inside]
        if not known.all():
            unknown = sorted(set(days[~known].tolist()))
            raise StorageError(
                f"the store has rows on {len(unknown)} days that were not trading days when reading began "
                f"(first {unknown[0]}); it changed while reading, read again"
            )
        return positions

    def _read_listed(
        self, raw: RawDailyBarStore, groups: Mapping[str, str], include_etf: bool
    ) -> frozenset[Instrument]:
        """넣을 종목과 그룹을 모르는 종목을 가리고, 넣을 종목의 상장주식수를 채운다.

        종목의 차례는 달마다 읽던 때와 같게, 상장주식수가 처음 나온 달과 그 달 파일의 차례로 정한다.
        """
        import numpy as np

        unknown: set[Instrument] = set()
        order: dict[Instrument, tuple[int, int, int, int]] = {}
        shares: dict[Instrument, list[tuple[date, int]]] = {}
        for year, (first, last) in enumerate(_years(self._days)):
            read = raw.read_listed_shares(_MARKET, first, last)
            for rank, (instrument, counts) in enumerate(read.items()):
                if not counts or not _is_wanted(instrument, groups, include_etf, unknown):
                    continue
                if instrument not in order:
                    earliest = min(counts)
                    order[instrument] = (earliest.year, earliest.month, year, rank)
                    shares[instrument] = []
                shares[instrument].extend(counts.items())
        instruments = sorted(order, key=order.__getitem__)
        early = self._read_early_rows(raw) if self._early is not None else {}
        seen = set(instruments)
        for instrument in early:
            if instrument not in seen and _is_wanted(instrument, groups, include_etf, unknown):
                instruments.append(instrument)
                seen.add(instrument)
        if not instruments:
            raise ValueError(
                f"no instrument is left; {len(unknown)} stocks have no stored security group"
            )
        size = (len(self._days), len(instruments))
        self._instruments = tuple(instruments)
        self._numbers = {instrument: number for number, instrument in enumerate(instruments)}
        # 2020년 앞은 상장주식수가 비어(0) 있어도 원주가에 행이 있으면 상장된 날이다.
        self._listed = np.zeros(size, dtype=np.uint8)
        self._shares = np.zeros(size, dtype=np.int64)
        self._volumes = np.zeros(size, dtype=np.int64)
        self._prices = tuple(np.zeros(size, dtype=np.int64) for _ in _PRICE_NAMES)
        self._factors: list[dict[int, Fraction]] = [{} for _ in instruments]
        for instrument, rows in shares.items():
            number = self._numbers[instrument]
            positions = self._day_positions(np.array([day for day, _ in rows], dtype="datetime64[D]"))
            counts = np.fromiter((count for _, count in rows), np.int64, len(rows))
            self._shares[positions, number] = counts
            self._listed[positions, number] = counts > 0
        for instrument, days in early.items():
            number = self._numbers.get(instrument)
            if number is not None and len(days):
                self._listed[self._day_positions(days), number] = 1
        return frozenset(unknown)

    def _read_early_rows(self, raw: RawDailyBarStore) -> dict[Instrument, "np.ndarray"]:
        """2020년 앞은 상장주식수가 비어 있으므로 원주가에 행이 있는 날을 상장된 날로 본다.

        종목의 차례는 read_bars가 주던 차례(거래된 행이 처음 나온 해, 그 해 파일의 차례)이고,
        거래 없음 행만 있는 종목이 그 뒤에 온다.
        """
        import numpy as np

        early = [day for day in self._days if day < _FIRST_DAY]
        if not early:
            return {}
        first, last = early[0], early[-1]
        columns = raw.read_bar_columns(_MARKET, first, last)
        traded = {
            columns.instruments[number]: columns.day[start:stop]
            for number, start, stop in _spans(columns)
        }
        ordered = sorted(traded, key=lambda item: (int(traded[item][0].astype(object).year), item.symbol))
        rows: dict[Instrument, np.ndarray] = {item: traded[item] for item in ordered}
        for instrument, days in raw.read_untraded(_MARKET, first, last).items():
            values = np.array(days, dtype="datetime64[D]")
            rows[instrument] = np.concatenate((rows[instrument], values)) if instrument in rows else values
        return rows

    def _read_prices(
        self, raw: RawDailyBarStore, adjusted: AdjustedDailyBarStore
    ) -> Mapping[Instrument, tuple[date, ...]]:
        """봉과 배율을 채우고, 거래됐는데 수정주가가 없는 날을 돌려준다."""
        import numpy as np

        first, last = self._days[0], self._days[-1]
        missing: dict[Instrument, tuple[date, ...]] = {}
        # 하루라도 수정주가를 견준 종목이 있는 날은 통째로 빠진 날이 아니다.
        covered = np.zeros(len(self._days), dtype=bool)
        for chunk in batched(sorted(self._instruments, key=lambda item: item.symbol), _SYMBOLS_PER_READ):
            symbols = [instrument.symbol for instrument in chunk]
            raw_columns = raw.read_bar_columns(_MARKET, first, last, symbols)
            adjusted_columns = adjusted.read_bar_columns(_MARKET, first, last, symbols)
            raw_spans = _spans_by_instrument(raw_columns)
            adjusted_spans = _spans_by_instrument(adjusted_columns)
            for instrument in chunk:
                span = raw_spans.get(instrument)
                if span is None:
                    continue
                skipped = self._fill(
                    self._numbers[instrument],
                    raw_columns,
                    span,
                    adjusted_columns,
                    adjusted_spans.get(instrument, (0, 0)),
                    covered,
                )
                if skipped:
                    missing[instrument] = skipped
        absent = {
            day
            for days in missing.values()
            for day in days
            if not covered[self._positions[day]]
        }
        if absent:
            raise MissingAdjustedError("no adjusted price is stored on", absent)
        return MappingProxyType(missing)

    def _fill(
        self,
        number: int,
        raw: BarColumns,
        raw_span: tuple[int, int],
        adjusted: BarColumns,
        adjusted_span: tuple[int, int],
        covered: "np.ndarray",
    ) -> tuple[date, ...]:
        """한 종목의 원주가 행(날짜 차례)을 배열에 넣고, 수정주가가 없어 버린 날을 돌려준다."""
        import numpy as np

        rows = np.arange(*raw_span)
        rows = rows[(raw.low[rows] > 0) & (raw.volume[rows] > 0)]
        days = raw.day[rows]
        # 수정주가가 없어 버리는 날도 거래일이어야 한다.
        self._day_positions(days)
        adjusted_rows = np.arange(*adjusted_span)
        adjusted_rows = adjusted_rows[adjusted.close[adjusted_rows] > 0]
        adjusted_days = adjusted.day[adjusted_rows]
        places = np.searchsorted(adjusted_days, days)
        inside = places < len(adjusted_days)
        matched = np.zeros(len(days), dtype=bool)
        matched[inside] = adjusted_days[places[inside]] == days[inside]
        rows = rows[matched]
        positions = self._day_positions(days[matched])
        covered[positions] = True
        for target, name in zip(self._prices, _PRICE_NAMES, strict=True):
            target[positions, number] = getattr(raw, name)[rows]
        self._volumes[positions, number] = raw.volume[rows]
        factors = self._factors[number]
        previous: tuple[int, int, int] | None = None
        for position, close, adjusted_close, shares in zip(
            positions.tolist(),
            raw.close[rows].tolist(),
            adjusted.close[adjusted_rows[places[matched]]].tolist(),
            self._shares[positions, number].tolist(),
            strict=True,
        ):
            current = (close, adjusted_close, shares)
            factor = _factor(previous, current)
            if factor != 1:
                factors[position] = factor
            previous = current
        return tuple(days[~matched].tolist())


def _is_wanted(
    instrument: Instrument, groups: Mapping[str, str], include_etf: bool, unknown: set[Instrument]
) -> bool:
    """ETF는 include_etf일 때만, 주식은 증권그룹이 ST일 때만. 그룹을 모르는 주식은 unknown에 넣는다."""
    if instrument.asset_class is AssetClass.ETF:
        return include_etf
    group = groups.get(instrument.symbol)
    if group is None:
        unknown.add(instrument)
    return group == _COMMON_STOCK


def _spans(columns: BarColumns) -> Iterator[tuple[int, int, int]]:
    """열로 읽은 행에서 종목 번호와 그 종목 행의 [처음, 끝). 행은 종목마다 붙어 있다."""
    import numpy as np

    if not len(columns.instrument):
        return
    numbers, starts = np.unique(columns.instrument, return_index=True)
    stops = np.append(starts[1:], len(columns.instrument))
    yield from zip(numbers.tolist(), starts.tolist(), stops.tolist(), strict=True)


def _spans_by_instrument(columns: BarColumns) -> dict[Instrument, tuple[int, int]]:
    return {columns.instruments[number]: (start, stop) for number, start, stop in _spans(columns)}


def _price(value: int) -> Decimal:
    """만 배 한 정수를 저장소가 봉에 주던 것과 같은 Decimal(지수 -4)로."""
    return Decimal(value).scaleb(-_PRICE_DIGITS)


def _checked_bar(
    instrument: Instrument,
    start: datetime,
    open_: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    volume: Decimal,
) -> Bar:
    """저장소가 검사하고 이 클래스가 거른 값으로 일봉을 만든다. Bar의 검사를 다시 하지 않는다."""
    bar = object.__new__(Bar)
    setter = object.__setattr__
    setter(bar, "instrument", instrument)
    setter(bar, "interval", BarInterval.DAY)
    setter(bar, "start", start)
    setter(bar, "open", open_)
    setter(bar, "high", high)
    setter(bar, "low", low)
    setter(bar, "close", close)
    setter(bar, "volume", volume)
    return bar


_ONE = Fraction(1)
_NO_TRADING = DailyQuote(bar=None)


def _factor(previous: tuple[int, int, int] | None, current: tuple[int, int, int]) -> Fraction:
    """(원주가 종가, 수정주가 종가, 상장주식수)의 두 날로 배율을 추정한다. 가격은 만 배 한 정수다."""
    if previous is None:
        return _ONE
    # 두 날의 가격 비율이 같으면 사건이 없다. 거의 모든 날이 이 경우라 분수 계산을 건너뛴다.
    # 정수의 곱은 Decimal의 곱(28자리 안이라 정확하다)과 같은 것을 가른다.
    if previous[0] * current[1] == previous[1] * current[0]:
        return _ONE
    previous_shares, shares = previous[2], current[2]
    if not previous_shares or not shares:
        # 2020년 앞은 상장주식수를 모르므로 같다고 놓아 가격 비율로만 정한다.
        previous_shares = shares = 1
    return estimate_share_factor(
        previous_raw=_price(previous[0]),
        previous_adjusted=_price(previous[1]),
        previous_shares=previous_shares,
        raw=_price(current[0]),
        adjusted=_price(current[1]),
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


def stored_trading_days(
    data_dir: str | os.PathLike[str], *, end: date, start: date = _FIRST_DAY
) -> tuple[date, ...]:
    """원주가가 저장된 날. 시세를 읽지 않고 StoredDailyMarketData.trading_days와 같은 날을 준다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """
    return tuple(sorted(RawDailyBarStore(data_dir).stored_days(_MARKET, start, end)))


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


def _years(days: Sequence[date]) -> Iterator[tuple[date, date]]:
    """거래일을 해마다 나눈 첫날과 마지막 날. 저장소의 파일이 해마다라 한 해를 한 번에 읽는다."""
    first = days[0]
    while first <= days[-1]:
        yield first, min(date(first.year, 12, 31), days[-1])
        first = date(first.year + 1, 1, 1)
