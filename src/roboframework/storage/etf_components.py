"""ETF가 담은 종목을 받은 날마다 두는 저장소.

@doc: knowledge/semantic/design/Data.md#122-저장
"""

import enum
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware, require_decimal, require_text
from roboframework.storage.files import (
    StorageError,
    day_path,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
)
from roboframework.storage.tables import read_table

_KIND = "etf_component"
_LOG_KIND = "etf_component_log"
_VERSION = 1
_WEIGHT_STEP = Decimal("0.000001")
_SCHEMA = pa.schema(
    [
        pa.field("etf", pa.string(), nullable=False),
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("name", pa.string(), nullable=False),
        pa.field("weight", pa.decimal128(9, 6), nullable=False),
    ]
)


class EtfStatus(enum.StrEnum):
    """ETF 하나의 하루치 결과.

    @doc: knowledge/semantic/design/Data.md#122-저장
    """

    RECEIVED = "received"
    WITHHELD = "withheld"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class EtfHolding:
    """ETF가 담은 종목 하나.

    @doc: knowledge/semantic/design/Data.md#122-저장
    """

    symbol: str
    name: str
    weight: Decimal

    def __post_init__(self) -> None:
        require_text(self.symbol, "symbol")
        require_text(self.name, "name")
        if not 0 <= require_decimal(self.weight, "weight") <= 1:
            raise ValueError(f"weight of {self.symbol} must be 0 to 1, got {self.weight}")
        if self.weight % _WEIGHT_STEP != 0:
            raise ValueError(f"weight {self.weight} of {self.symbol} does not fit decimal(9, 6)")


@dataclass(frozen=True, slots=True, kw_only=True)
class EtfSnapshot:
    """어떤 순간에 받은 ETF 하나의 구성, 또는 받지 못했다는 사실.

    @doc: knowledge/semantic/design/Data.md#122-저장
    """

    received_at: datetime
    component_count: int | None = None
    holdings: tuple[EtfHolding, ...] = ()
    error: str | None = None

    def __post_init__(self) -> None:
        require_aware(self.received_at, "received_at")
        if self.error is not None:
            require_text(self.error, "error")
            if self.component_count is not None or self.holdings:
                raise ValueError("a failed snapshot must not have components")
            return
        count = self.component_count
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"component_count must be int, got {type(count).__name__}")
        if count < 0:
            raise ValueError(f"component_count must not be negative, got {count}")
        if len({item.symbol for item in self.holdings}) != len(self.holdings):
            raise ValueError("holdings must not repeat a symbol")

    @property
    def status(self) -> EtfStatus:
        """받음, 목록이 안 옴, 실패 가운데 하나."""
        if self.error is not None:
            return EtfStatus.FAILED
        return EtfStatus.RECEIVED if self.holdings else EtfStatus.WITHHELD


class EtfComponentStore:
    """날짜마다 구성 종목 파일 하나와 받은 기록 하나를 둔다. 받은 ETF는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Data.md#122-저장
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def start_day(self, market: Market, day: date, etfs: Mapping[str, str]) -> None:
        """그날 받을 ETF의 코드와 이름을 적는다. 이미 적은 날이면 ValueError다."""
        if not etfs:
            raise ValueError("etfs must not be empty")
        for symbol, name in etfs.items():
            require_text(symbol, "symbol")
            require_text(name, "name")
        if self.read_etfs(market, day) is not None:
            raise ValueError(f"the ETFs of {day} are already listed")
        self._write_log(market, day, dict(sorted(etfs.items())), {})

    def read_etfs(self, market: Market, day: date) -> dict[str, str] | None:
        """그날 받기로 한 ETF의 코드와 이름을 돌려준다. 시작하지 않은 날이면 None이다."""
        log = self._read_log(market, day)
        return None if log is None else log[0]

    def add(self, market: Market, day: date, snapshots: Mapping[str, EtfSnapshot]) -> None:
        """받은 구성을 더한다. 실패로 적힌 ETF만 바꿀 수 있다."""
        if not snapshots:
            return
        log = self._read_log(market, day)
        if log is None:
            raise ValueError(f"{day} is not started")
        etfs, records = log
        for symbol, snapshot in snapshots.items():
            if symbol not in etfs:
                raise ValueError(f"{symbol} is not listed on {day}")
            if symbol in records and records[symbol]["status"] != EtfStatus.FAILED:
                raise ValueError(f"{symbol} is already stored on {day}")
            if snapshot.received_at.astimezone(market.timezone).date() != day:
                raise ValueError(f"{symbol} was received at {snapshot.received_at}, not on {day}")
        done = {name for name, item in records.items() if item["status"] == EtfStatus.RECEIVED}
        # 기록 없이 남은 행은 쓰다가 멈춘 것이라 버린다.
        rows = [row for row in self._read_rows(market, day) if row["etf"] in done]
        for symbol, snapshot in snapshots.items():
            rows += [
                {"etf": symbol, "symbol": item.symbol, "name": item.name, "weight": item.weight}
                for item in snapshot.holdings
            ]
        rows.sort(key=lambda row: row["etf"])
        table = pa.Table.from_pylist(rows, schema=_SCHEMA)
        # 구성을 먼저 써야, 사이에 멈춰도 구성 없이 받았다는 기록이 남지 않는다.
        write_atomically(
            self._rows_path(market, day),
            lambda temporary: pq.write_table(table, temporary, compression="zstd"),
        )
        added = {symbol: _to_json(snapshot) for symbol, snapshot in snapshots.items()}
        self._write_log(market, day, etfs, {**records, **added})

    def read_day(self, market: Market, day: date) -> dict[str, EtfSnapshot]:
        """그날 물어본 ETF의 구성을 코드별로 돌려준다. 묻지 않은 ETF는 없다."""
        log = self._read_log(market, day)
        if log is None:
            return {}
        holdings: dict[str, list[EtfHolding]] = {}
        path = self._rows_path(market, day)
        try:
            for row in self._read_rows(market, day):
                holdings.setdefault(row["etf"], []).append(
                    EtfHolding(symbol=row["symbol"], name=row["name"], weight=row["weight"])
                )
            result = {}
            for symbol, item in log[1].items():
                is_received = item["status"] == EtfStatus.RECEIVED
                found = tuple(holdings.get(symbol, ())) if is_received else ()
                if is_received and len(found) != item["listed_count"]:
                    raise ValueError(f"{symbol} has {len(found)} rows, not {item['listed_count']}")
                result[symbol] = _from_json(item, found)
        except (ValueError, TypeError, KeyError) as error:
            raise StorageError(f"cannot read {path}: {error}") from error
        return result

    def pending(self, market: Market, day: date) -> tuple[str, ...] | None:
        """그날 아직 받지 못한 ETF. 시작하지 않은 날이면 None이다."""
        log = self._read_log(market, day)
        if log is None:
            return None
        etfs, records = log
        return tuple(
            symbol
            for symbol in etfs
            if symbol not in records or records[symbol]["status"] == EtfStatus.FAILED
        )

    def stored_days(self, market: Market, start: date, end: date) -> frozenset[date]:
        """start부터 end까지 받기 시작한 날을 돌려준다."""
        if require_day(start, "start") > require_day(end, "end"):
            raise ValueError(f"start {start} must not be after end {end}")
        days: set[date] = set()
        for path in market_folder(self._data_dir, _LOG_KIND, market).glob("[0-9]*/[0-9]*.json"):
            try:
                day = date.fromisoformat(path.stem)
            except ValueError:
                # 사람이나 백업 프로그램이 만든 파일이다.
                continue
            if path == self._log_path(market, day) and start <= day <= end:
                days.add(day)
        return frozenset(days)

    def _rows_path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _KIND, market, day, ".parquet")

    def _log_path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _LOG_KIND, market, day, ".json")

    def _read_rows(self, market: Market, day: date) -> list[dict[str, object]]:
        path = self._rows_path(market, day)
        return read_table(path, _SCHEMA).to_pylist() if path.exists() else []

    def _read_log(
        self, market: Market, day: date
    ) -> tuple[dict[str, str], dict[str, dict[str, object]]] | None:
        return read_json(self._log_path(market, day), _VERSION, _parse_log, None)

    def _write_log(
        self,
        market: Market,
        day: date,
        etfs: Mapping[str, str],
        records: Mapping[str, Mapping[str, object]],
    ) -> None:
        content = {"etfs": dict(etfs), "records": dict(sorted(records.items()))}
        write_json(self._log_path(market, day), _VERSION, content)


def _to_json(snapshot: EtfSnapshot) -> dict[str, object]:
    is_failed = snapshot.status is EtfStatus.FAILED
    return {
        "status": snapshot.status.value,
        "received_at": snapshot.received_at.astimezone(UTC).isoformat(),
        "component_count": snapshot.component_count,
        "listed_count": None if is_failed else len(snapshot.holdings),
        "error": snapshot.error,
    }


def _from_json(item: Mapping[str, object], holdings: tuple[EtfHolding, ...]) -> EtfSnapshot:
    snapshot = EtfSnapshot(
        received_at=datetime.fromisoformat(item["received_at"]),
        component_count=item["component_count"],
        holdings=holdings,
        error=item["error"],
    )
    if snapshot.status != item["status"]:
        raise ValueError(f"status {item['status']} does not match {snapshot.status}")
    return snapshot


def _parse_log(
    content: dict[str, object],
) -> tuple[dict[str, str], dict[str, dict[str, object]]]:
    etfs = dict(content["etfs"])
    records = {symbol: dict(item) for symbol, item in content["records"].items()}
    for item in records.values():
        EtfStatus(item["status"])
    return etfs, records
