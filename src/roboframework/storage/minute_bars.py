"""하루치 전종목을 Parquet 파일 하나로 두는 1분봉 저장소.

@doc: knowledge/semantic/design/Data.md#4-1분봉-저장소
"""

import os
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    Market,
    require_aware,
)
from roboframework.storage.files import StorageError, day_path
from roboframework.storage.tables import (
    PRICE_FIELDS,
    PRICE_TYPE,
    START_TYPE,
    drop_symbols,
    read_table,
    value_problem,
    write_table,
)

_KIND = "minute"

_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("asset_class", pa.string(), nullable=False),
        pa.field("start", START_TYPE, nullable=False),
        *(pa.field(name, PRICE_TYPE, nullable=False) for name in PRICE_FIELDS),
        pa.field("volume", pa.int64(), nullable=False),
    ]
)


class MinuteBarError(ValueError):
    """저장할 수 없는 1분봉이다.

    @doc: knowledge/semantic/design/Data.md#42-저장할-수-있는-봉
    """


def check_minute_bars(instrument: Instrument, day: date, bars: Sequence[Bar]) -> None:
    """한 종목의 하루치 봉을 값의 변화 없이 저장할 수 있는지 검사한다.

    @doc: knowledge/semantic/design/Data.md#42-저장할-수-있는-봉
    """
    if instrument.asset_class.is_derivative:
        raise MinuteBarError(f"{instrument.symbol}: {instrument.asset_class} is not stored")
    timezone = instrument.market.timezone
    previous: datetime | None = None
    for bar in bars:
        where = f"{instrument.symbol} bar at {bar.start}"
        if bar.instrument != instrument or bar.interval is not BarInterval.MINUTE_1:
            raise MinuteBarError(f"{where} is not a 1-minute bar of the instrument")
        if bar.start.astimezone(timezone).date() != day:
            raise MinuteBarError(f"{where} is not on {day}")
        if previous is not None and bar.start <= previous:
            raise MinuteBarError(f"{where} is not after {previous}")
        previous = bar.start
        problem = value_problem(bar)
        if problem is not None:
            raise MinuteBarError(f"{where}: {problem}")


class MinuteBarStore:
    """사용자 데이터 폴더의 1분봉 파일을 쓰고 읽는다.

    @doc: knowledge/semantic/design/Data.md#43-minutebarstore
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def replace(self, market: Market, day: date, bars: Mapping[Instrument, Sequence[Bar]]) -> None:
        """그날 파일에서 준 종목의 행만 바꾼다."""
        path = self._path(market, day)
        for instrument, instrument_bars in bars.items():
            if instrument.market is not market:
                raise MinuteBarError(f"{instrument.symbol} is not in market {market}")
            check_minute_bars(instrument, day, instrument_bars)
        symbols = {instrument.symbol for instrument in bars}
        if len(symbols) != len(bars):
            raise MinuteBarError("two instruments share a symbol")
        table = _to_table(bar for instrument_bars in bars.values() for bar in instrument_bars)
        if path.exists():
            table = pa.concat_tables([drop_symbols(read_table(path, _SCHEMA), symbols), table])
        elif table.num_rows == 0:
            return
        write_table(path, table)

    def stored_symbols(self, market: Market, day: date) -> frozenset[str]:
        """그날 파일에 봉이 있는 종목 코드를 돌려준다."""
        path = self._path(market, day)
        if not path.exists():
            return frozenset()
        table = read_table(path, _SCHEMA, columns=["symbol"])
        return frozenset(pc.unique(table["symbol"]).to_pylist())

    def read_day(
        self, market: Market, day: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, tuple[Bar, ...]]:
        """그날의 봉을 종목별로 시각 순서로 돌려준다."""
        path = self._path(market, day)
        if not path.exists():
            return {}
        wanted = None if symbols is None else sorted(set(symbols))
        if wanted == []:
            return {}
        filters = None if wanted is None else pc.field("symbol").isin(wanted)
        result: dict[Instrument, list[Bar]] = {}
        for bar in _to_bars(market, read_table(path, _SCHEMA, filters=filters), path):
            result.setdefault(bar.instrument, []).append(bar)
        return {instrument: tuple(bars) for instrument, bars in result.items()}

    def read_bars(self, instrument: Instrument, start: datetime, end: datetime) -> tuple[Bar, ...]:
        """start 이상 end 미만에 시작하는 한 종목의 봉을 시각 순서로 돌려준다."""
        require_aware(start, "start")
        require_aware(end, "end")
        if start >= end:
            raise ValueError(f"start {start} must be before end {end}")
        timezone = instrument.market.timezone
        day, last = start.astimezone(timezone).date(), end.astimezone(timezone).date()
        bars: list[Bar] = []
        while day <= last:
            stored = self.read_day(instrument.market, day, [instrument.symbol])
            bars.extend(bar for bar in stored.get(instrument, ()) if start <= bar.start < end)
            day += timedelta(days=1)
        return tuple(bars)

    def _path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _KIND, market, day, ".parquet")


def _to_table(bars: Iterable[Bar]) -> pa.Table:
    rows = [
        {
            "symbol": bar.instrument.symbol,
            "asset_class": bar.instrument.asset_class.value,
            "start": bar.start,
            **{name: getattr(bar, name) for name in PRICE_FIELDS},
            "volume": int(bar.volume),
        }
        for bar in bars
    ]
    return pa.Table.from_pylist(rows, schema=_SCHEMA)


def _to_bars(market: Market, table: pa.Table, path: Path) -> Iterable[Bar]:
    timezone = market.timezone
    instruments: dict[str, Instrument] = {}
    try:
        for row in table.to_pylist():
            symbol = row["symbol"]
            if symbol not in instruments:
                instruments[symbol] = Instrument(
                    market=market, symbol=symbol, asset_class=AssetClass(row["asset_class"])
                )
            yield Bar(
                instrument=instruments[symbol],
                interval=BarInterval.MINUTE_1,
                start=row["start"].astimezone(timezone),
                volume=Decimal(row["volume"]),
                **{name: row[name] for name in PRICE_FIELDS},
            )
    except (TypeError, ValueError) as error:
        raise StorageError(f"{path} has an invalid row: {error}") from error
