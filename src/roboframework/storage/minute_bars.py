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
import pyarrow.parquet as pq

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    Market,
    require_aware,
)
from roboframework.storage.files import StorageError, day_path, write_atomically

_KIND = "minute"
_ROW_GROUP_SIZE = 50_000
_PRICE_STEP = Decimal("0.0001")
_PRICE_LIMIT = Decimal(10) ** 14
_VOLUME_LIMIT = Decimal(2) ** 63
_PRICE_FIELDS = ("open", "high", "low", "close")

_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("asset_class", pa.string(), nullable=False),
        pa.field("start", pa.timestamp("us", tz="UTC"), nullable=False),
        *(pa.field(name, pa.decimal128(18, 4), nullable=False) for name in _PRICE_FIELDS),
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
        for name in _PRICE_FIELDS:
            price = getattr(bar, name)
            if price >= _PRICE_LIMIT or price % _PRICE_STEP != 0:
                raise MinuteBarError(f"{where}: {name} {price} does not fit decimal(18, 4)")
        if bar.volume >= _VOLUME_LIMIT or bar.volume % 1 != 0:
            raise MinuteBarError(f"{where}: volume {bar.volume} does not fit int64")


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
            stored = _read_table(path)
            replaced = pc.is_in(stored["symbol"], value_set=pa.array(sorted(symbols), pa.string()))
            table = pa.concat_tables([stored.filter(pc.invert(replaced)), table])
        elif table.num_rows == 0:
            return
        table = table.sort_by([("symbol", "ascending"), ("start", "ascending")])
        write_atomically(
            path,
            lambda temporary: pq.write_table(
                table, temporary, compression="zstd", row_group_size=_ROW_GROUP_SIZE
            ),
        )

    def stored_symbols(self, market: Market, day: date) -> frozenset[str]:
        """그날 파일에 봉이 있는 종목 코드를 돌려준다."""
        path = self._path(market, day)
        if not path.exists():
            return frozenset()
        return frozenset(pc.unique(_read_table(path, columns=["symbol"])["symbol"]).to_pylist())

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
        filters = None if wanted is None else [("symbol", "in", wanted)]
        result: dict[Instrument, list[Bar]] = {}
        for bar in _to_bars(market, _read_table(path, filters=filters), path):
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
            **{name: getattr(bar, name) for name in _PRICE_FIELDS},
            "volume": int(bar.volume),
        }
        for bar in bars
    ]
    return pa.Table.from_pylist(rows, schema=_SCHEMA)


def _read_table(
    path: Path,
    *,
    columns: list[str] | None = None,
    filters: list[tuple[str, str, list[str]]] | None = None,
) -> pa.Table:
    try:
        if not pq.read_schema(path).equals(_SCHEMA):
            raise StorageError(f"{path} has unexpected columns")
        # 데이터 폴더 경로에 `이름=값` 꼴이 있어도 열로 읽지 않게 partitioning을 끈다.
        return pq.read_table(path, columns=columns, filters=filters, partitioning=None)
    except (pa.ArrowException, OSError) as error:
        raise StorageError(f"cannot read {path}: {error}") from error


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
                **{name: row[name] for name in _PRICE_FIELDS},
            )
    except (TypeError, ValueError) as error:
        raise StorageError(f"{path} has an invalid row: {error}") from error
