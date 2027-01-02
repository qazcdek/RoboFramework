"""지정 미국 종목의 FMP 일봉 저장.

@doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
"""

import hashlib
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    Market,
    require_aware,
    require_text,
)
from roboframework.storage.files import StorageError, market_folder, require_day, write_lock
from roboframework.storage.tables import PRICE_FIELDS, START_TYPE, write_table

_METADATA = b"roboframework.fmp_daily"
_FORMAT = {"version": 1, "provider": "fmp", "market": "US", "scope": "selected_symbols"}
_BASES = ("raw", "split_adjusted")
_VALUE_FIELDS = (*PRICE_FIELDS, "volume")
_SCHEMA = pa.schema([
    pa.field("symbol", pa.string(), nullable=False),
    pa.field("start", START_TYPE, nullable=False),
    pa.field("basis", pa.string(), nullable=False),
    *(pa.field(field, pa.string(), nullable=False) for field in _VALUE_FIELDS),
])


@dataclass(frozen=True, slots=True, kw_only=True)
class FmpDailySeries:
    """한 미국 종목의 원주가와 분할 수정주가.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """

    instrument: Instrument
    raw: tuple[Bar, ...]
    split_adjusted: tuple[Bar, ...]

    def __post_init__(self) -> None:
        instrument = self.instrument
        if not isinstance(instrument, Instrument):
            raise TypeError("instrument must be an Instrument")
        if instrument.market is not Market.US or instrument.asset_class not in (AssetClass.STOCK, AssetClass.ETF):
            raise ValueError("FMP daily series must be a US stock or ETF")
        for basis in _BASES:
            bars = getattr(self, basis)
            if not isinstance(bars, tuple):
                raise TypeError("FMP daily bars must be a tuple")
            preceding = None
            for bar in bars:
                if not isinstance(bar, Bar):
                    raise TypeError("FMP daily bars must contain Bar values")
                if bar.instrument != instrument or bar.interval is not BarInterval.DAY:
                    raise ValueError("FMP daily bar does not match its series")
                day = _local_day(bar.start)
                if preceding is not None and day <= preceding:
                    raise ValueError("FMP daily bar dates must increase")
                preceding = day


@dataclass(frozen=True, slots=True, kw_only=True)
class FmpDailySnapshot:
    """지정 종목의 두 가격 기준과 요청 범위.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """

    first_day: date
    last_day: date
    captured_at: datetime
    series: tuple[FmpDailySeries, ...]

    def __post_init__(self) -> None:
        _check_dates(self.first_day, self.last_day)
        require_aware(self.captured_at, "captured_at")
        if self.last_day >= _local_day(self.captured_at):
            raise ValueError("FMP snapshot dates must precede the capture day in New York")
        if not isinstance(self.series, tuple) or any(not isinstance(item, FmpDailySeries) for item in self.series):
            raise TypeError("series must be a tuple of FmpDailySeries values")
        _canonical_symbols([item.instrument.symbol for item in self.series])
        for item in self.series:
            for bars in (item.raw, item.split_adjusted):
                if bars:
                    first, last = _local_day(bars[0].start), _local_day(bars[-1].start)
                    if first < self.first_day or last > self.last_day:
                        raise ValueError("FMP daily series contains a date outside the requested range")
        object.__setattr__(self, "captured_at", self.captured_at.astimezone(UTC))
        object.__setattr__(self, "series", tuple(sorted(self.series, key=lambda item: item.instrument.symbol)))


class FmpDailyStore:
    """지정 미국 종목의 일봉 파일을 읽고 쓴다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._folder = market_folder(data_dir, "fmp_daily", Market.US)

    def write(self, snapshot: FmpDailySnapshot) -> Path:
        """같은 요청의 두 가격 기준을 파일 하나로 교체한다."""
        if not isinstance(snapshot, FmpDailySnapshot):
            raise TypeError("snapshot must be an FmpDailySnapshot")
        symbols = _canonical_symbols([item.instrument.symbol for item in snapshot.series])
        first, last = snapshot.first_day, snapshot.last_day
        path = self._path(first, last, symbols)
        table = _make_table(snapshot)
        with write_lock(self._folder):
            current = self.read(first, last, symbols)
            if current is not None and current.captured_at >= snapshot.captured_at:
                if current == snapshot:
                    return path
                raise StorageError(f"{path}: FMP snapshot is older than or conflicts with the stored snapshot")
            write_table(path, table)
        return path

    def read(
        self, first_day: date, last_day: date, symbols: Sequence[str],
    ) -> FmpDailySnapshot | None:
        """같은 요청의 파일을 읽는다."""
        _check_dates(first_day, last_day)
        selected = _canonical_symbols(symbols)
        path = self._path(first_day, last_day, selected)
        try:
            # 경로를 여러 번 열면 교체 전 파일의 메타데이터와 교체 뒤 파일의 행을 함께 읽을 수 있다.
            with path.open("rb") as handle:
                opened = pq.ParquetFile(handle)
                if not opened.schema_arrow.equals(_SCHEMA):
                    raise StorageError(f"{path}: unexpected FMP daily columns")
                table = opened.read()
        except FileNotFoundError:
            return None
        except (pa.ArrowException, OSError) as error:
            raise StorageError(f"{path}: cannot read FMP daily snapshot") from error
        try:
            snapshot = _restore(table)
            actual = _canonical_symbols([item.instrument.symbol for item in snapshot.series])
            if (snapshot.first_day, snapshot.last_day, actual) != (first_day, last_day, selected):
                raise ValueError("request range differs")
            return snapshot
        except (TypeError, ValueError, KeyError, ArithmeticError, RecursionError):
            raise StorageError(f"{path}: invalid FMP daily snapshot") from None

    def _path(self, first: date, last: date, symbols: tuple[str, ...]) -> Path:
        identity = hashlib.sha256(json.dumps(symbols, ensure_ascii=True).encode()).hexdigest()
        return self._folder / f"{first.isoformat()}_{last.isoformat()}_{identity}.parquet"


def _local_day(at: datetime) -> date:
    return at.astimezone(Market.US.timezone).date()


def _check_dates(first: date, last: date) -> None:
    if require_day(first, "first_day") > require_day(last, "last_day"):
        raise ValueError("first_day must not follow last_day")


def _canonical_symbols(symbols: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(symbols, Sequence) or isinstance(symbols, (str, bytes)):
        raise TypeError("symbols must be a sequence of ticker strings")
    names = tuple(sorted(require_text(symbol, "symbol") for symbol in symbols))
    if not names or len(set(names)) != len(names):
        raise ValueError("symbols must be nonempty and unique")
    return names


def _make_table(snapshot: FmpDailySnapshot) -> pa.Table:
    metadata = {
        **_FORMAT,
        "first_day": snapshot.first_day.isoformat(),
        "last_day": snapshot.last_day.isoformat(),
        "captured_at": snapshot.captured_at.astimezone(UTC).isoformat(),
        "instruments": [
            [item.instrument.symbol, item.instrument.asset_class.value] for item in snapshot.series
        ],
    }
    rows = [
        {
            "symbol": item.instrument.symbol,
            "start": bar.start,
            "basis": basis,
            **{field: str(getattr(bar, field)) for field in _VALUE_FIELDS},
        }
        for item in snapshot.series
        for basis in _BASES
        for bar in getattr(item, basis)
    ]
    schema = _SCHEMA.with_metadata({_METADATA: json.dumps(metadata, ensure_ascii=True).encode()})
    return pa.Table.from_pylist(rows, schema=schema)


def _restore(table: pa.Table) -> FmpDailySnapshot:
    metadata = json.loads((table.schema.metadata or {})[_METADATA])
    if (
        not isinstance(metadata, dict) or type(metadata.get("version")) is not int
        or any(metadata.get(key) != value for key, value in _FORMAT.items())
    ):
        raise ValueError("unexpected FMP metadata")
    instruments = {}
    for entry in metadata["instruments"]:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError("invalid FMP instrument metadata")
        symbol, asset_class = entry
        if symbol in instruments:
            raise ValueError("duplicated FMP ticker")
        instruments[symbol] = Instrument(market=Market.US, symbol=symbol, asset_class=AssetClass(asset_class))
    series = {(symbol, basis): [] for symbol in instruments for basis in _BASES}
    for row in table.to_pylist():
        symbol = row["symbol"]
        series[symbol, row["basis"]].append(Bar(
            instrument=instruments[symbol],
            interval=BarInterval.DAY,
            start=row["start"].astimezone(Market.US.timezone),
            **{field: Decimal(row[field]) for field in _VALUE_FIELDS},
        ))
    return FmpDailySnapshot(
        first_day=date.fromisoformat(metadata["first_day"]),
        last_day=date.fromisoformat(metadata["last_day"]),
        captured_at=datetime.fromisoformat(metadata["captured_at"]),
        series=tuple(FmpDailySeries(
            instrument=instrument,
            raw=tuple(series[symbol, "raw"]),
            split_adjusted=tuple(series[symbol, "split_adjusted"]),
        ) for symbol, instrument in instruments.items()),
    )
