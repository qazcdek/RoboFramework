"""DART 공시 목록과 고유번호 목록의 저장소, 날짜별 받은 기록.

@doc: knowledge/semantic/design/Data.md#14-dart-공시-목록
"""

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware
from roboframework.storage.files import (
    StorageError,
    day_path,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
)
from roboframework.storage.tables import START_TYPE, read_table

_KIND = "disclosure"
_LOG_KIND = "disclosure_log"
_CORP_KIND = "dart_corp_code"
_LOG_NAME = "days.json"
_VERSION = 1
_DAY_NAME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.parquet")

_SCHEMA = pa.schema(
    [
        pa.field("receipt_no", pa.string(), nullable=False),
        pa.field("corp_code", pa.string(), nullable=False),
        pa.field("stock_code", pa.string(), nullable=True),
        pa.field("corp_name", pa.string(), nullable=False),
        pa.field("report_name", pa.string(), nullable=False),
        pa.field("filer_name", pa.string(), nullable=False),
        pa.field("receipt_date", pa.date32(), nullable=False),
        pa.field("remarks", pa.string(), nullable=False),
        pa.field("market", pa.string(), nullable=False),
        pa.field("available_at", START_TYPE, nullable=False),
        pa.field("received_at", START_TYPE, nullable=False),
    ]
)
_CORP_SCHEMA = pa.schema(
    [
        pa.field("corp_code", pa.string(), nullable=False),
        pa.field("corp_name", pa.string(), nullable=False),
        pa.field("english_name", pa.string(), nullable=True),
        pa.field("stock_code", pa.string(), nullable=True),
        pa.field("modify_date", pa.date32(), nullable=False),
    ]
)


MARKETS = ("KOSPI", "KOSDAQ", "KONEX", "OTHER")
_RECEIPT_NO = re.compile(r"[0-9]{14}")
_CORP_CODE = re.compile(r"[0-9]{8}")
_STOCK_CODE = re.compile(r"[0-9A-Z]{6}")


@dataclass(frozen=True, slots=True, kw_only=True)
class DisclosureRow:
    """저장된 공시 하나. 공급원의 타입을 모르므로 수집기가 이 행으로 바꿔 넘긴다.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    receipt_no: str
    corp_code: str
    stock_code: str | None
    corp_name: str
    report_name: str
    filer_name: str
    receipt_date: date
    remarks: str
    market: str
    available_at: datetime
    received_at: datetime

    def __post_init__(self) -> None:
        _require_pattern(self.receipt_no, _RECEIPT_NO, "receipt_no")
        _require_pattern(self.corp_code, _CORP_CODE, "corp_code")
        if self.stock_code is not None:
            _require_pattern(self.stock_code, _STOCK_CODE, "stock_code")
        for name in ("corp_name", "report_name", "filer_name"):
            _require_filled(getattr(self, name), name)
        require_day(self.receipt_date, "receipt_date")
        if not isinstance(self.remarks, str):
            raise TypeError(f"remarks must be str, got {type(self.remarks).__name__}")
        if self.market not in MARKETS:
            raise ValueError(f"market must be one of {MARKETS}, got {self.market!r}")
        require_aware(self.available_at, "available_at")
        require_aware(self.received_at, "received_at")


@dataclass(frozen=True, slots=True, kw_only=True)
class CorpCodeRow:
    """고유번호 목록의 회사 하나.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    corp_code: str
    corp_name: str
    english_name: str | None
    stock_code: str | None
    modify_date: date

    def __post_init__(self) -> None:
        _require_pattern(self.corp_code, _CORP_CODE, "corp_code")
        _require_filled(self.corp_name, "corp_name")
        if self.english_name is not None:
            _require_filled(self.english_name, "english_name")
        if self.stock_code is not None:
            _require_pattern(self.stock_code, _STOCK_CODE, "stock_code")
        require_day(self.modify_date, "modify_date")


class DisclosureStore:
    """공시 목록을 접수일별 Parquet 파일에 둔다. 같은 접수번호는 한 번만 둔다.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def add(self, market: Market, rows: Iterable[DisclosureRow]) -> int:
        """접수일별 파일에 없는 접수번호만 더하고, 더한 행 수를 돌려준다."""
        by_day: dict[date, dict[str, DisclosureRow]] = {}
        for item in rows:
            if not isinstance(item, DisclosureRow):
                raise TypeError(f"rows must hold DisclosureRow, got {type(item).__name__}")
            by_day.setdefault(item.receipt_date, {}).setdefault(item.receipt_no, item)
        added = 0
        for day, items in sorted(by_day.items()):
            path = day_path(self._data_dir, _KIND, market, day, ".parquet")
            existing = read_table(path, _SCHEMA) if path.exists() else _SCHEMA.empty_table()
            known = set(existing["receipt_no"].to_pylist())
            new = [item for number, item in items.items() if number not in known]
            if not new:
                continue
            table = pa.concat_tables([existing, _disclosure_table(new)])
            table = table.sort_by([("receipt_no", "ascending")])
            _write(path, table)
            added += len(new)
        return added

    def read(
        self,
        market: Market,
        start: date,
        end: date,
        *,
        available_by: datetime | None = None,
        stock_codes: Iterable[str] | None = None,
        name_pattern: str | None = None,
    ) -> tuple[DisclosureRow, ...]:
        """접수일이 start~end인 공시를 접수일, 접수번호 차례로 돌려준다.

        name_pattern을 주면 보고서명에 그 정규식이 맞는 공시만 준다.
        """
        require_day(start, "start")
        require_day(end, "end")
        condition: pc.Expression | None = None
        if available_by is not None:
            moment = require_aware(available_by, "available_by").astimezone(UTC)
            condition = pc.field("available_at") <= pa.scalar(moment, START_TYPE)
        if stock_codes is not None:
            codes = pa.array(sorted(set(stock_codes)), pa.string())
            by_code = pc.field("stock_code").isin(codes)
            condition = by_code if condition is None else condition & by_code
        if name_pattern is not None:
            by_name = pc.match_substring_regex(pc.field("report_name"), name_pattern)
            condition = by_name if condition is None else condition & by_name
        result: list[DisclosureRow] = []
        for day in self.days(market):
            if not start <= day <= end:
                continue
            path = day_path(self._data_dir, _KIND, market, day, ".parquet")
            table = read_table(path, _SCHEMA, filters=condition)
            try:
                result.extend(DisclosureRow(**row) for row in table.to_pylist())
            except (ValueError, TypeError) as error:
                raise StorageError(f"cannot read {path}: {error}") from error
        return tuple(result)

    def days(self, market: Market) -> tuple[date, ...]:
        """공시 파일이 있는 날."""
        return _stored_days(market_folder(self._data_dir, _KIND, market))


@dataclass(frozen=True, slots=True, kw_only=True)
class DisclosureDay:
    """하루치 공시 목록을 받은 기록. 공시가 없는 날도 받았으면 적는다.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    day: date
    received: int
    added: int
    received_at: datetime

    def __post_init__(self) -> None:
        require_day(self.day, "day")
        for name in ("received", "added"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int, got {type(value).__name__}")
            if value < 0:
                raise ValueError(f"{name} must not be negative, got {value}")
        if self.added > self.received:
            raise ValueError(f"added {self.added} is more than received {self.received}")
        require_aware(self.received_at, "received_at")


class DisclosureDayLog:
    """날짜별 받은 기록을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def put(self, market: Market, days: Iterable[DisclosureDay]) -> None:
        """그날들의 기록을 더하거나 새 것으로 바꾼다."""
        records = self.read(market)
        for record in days:
            if not isinstance(record, DisclosureDay):
                raise TypeError(f"days must hold DisclosureDay, got {type(record).__name__}")
            records[record.day] = record
        content = {
            day.isoformat(): {
                "received": record.received,
                "added": record.added,
                "received_at": record.received_at.isoformat(),
            }
            for day, record in sorted(records.items())
        }
        write_json(self._path(market), _VERSION, {"days": content})

    def read(self, market: Market) -> dict[date, DisclosureDay]:
        """받은 기록 모두."""
        return read_json(self._path(market), _VERSION, _parse_days, {})

    def last_day(self, market: Market) -> date | None:
        """기록이 있는 가장 늦은 날."""
        return max(self.read(market), default=None)

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _LOG_KIND, market) / _LOG_NAME


class CorpCodeStore:
    """고유번호 목록을 받은 날별 Parquet 파일에 둔다. 상장폐지 회사도 들어 있다.

    @doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def write(self, market: Market, day: date, codes: Iterable[CorpCodeRow]) -> None:
        """그날 받은 목록을 쓴다. 같은 날이면 바꿔 쓴다."""
        path = day_path(self._data_dir, _CORP_KIND, market, day, ".parquet")
        items = list(codes)
        for item in items:
            if not isinstance(item, CorpCodeRow):
                raise TypeError(f"codes must hold CorpCodeRow, got {type(item).__name__}")
        if not items:
            raise ValueError("codes must not be empty")
        if len({item.corp_code for item in items}) != len(items):
            raise ValueError("codes hold the same corp_code twice")
        items.sort(key=lambda item: item.corp_code)
        table = pa.Table.from_pylist(
            [
                {
                    "corp_code": item.corp_code,
                    "corp_name": item.corp_name,
                    "english_name": item.english_name,
                    "stock_code": item.stock_code,
                    "modify_date": item.modify_date,
                }
                for item in items
            ],
            schema=_CORP_SCHEMA,
        )
        _write(path, table)

    def read(self, market: Market, day: date) -> tuple[CorpCodeRow, ...] | None:
        """그날 받은 목록. 없으면 None."""
        path = day_path(self._data_dir, _CORP_KIND, market, day, ".parquet")
        if not path.exists():
            return None
        table = read_table(path, _CORP_SCHEMA)
        try:
            return tuple(CorpCodeRow(**row) for row in table.to_pylist())
        except (ValueError, TypeError) as error:
            raise StorageError(f"cannot read {path}: {error}") from error

    def latest(
        self, market: Market, on_or_before: date | None = None
    ) -> tuple[date, tuple[CorpCodeRow, ...]] | None:
        """그날 이전에 받은 가장 늦은 목록과 받은 날."""
        if on_or_before is not None:
            require_day(on_or_before, "on_or_before")
        days = [day for day in self.days(market) if on_or_before is None or day <= on_or_before]
        if not days:
            return None
        day = max(days)
        codes = self.read(market, day)
        return None if codes is None else (day, codes)

    def days(self, market: Market) -> tuple[date, ...]:
        """목록을 받은 날."""
        return _stored_days(market_folder(self._data_dir, _CORP_KIND, market))


def _disclosure_table(items: list[DisclosureRow]) -> pa.Table:
    return pa.Table.from_pylist(
        [
            {
                "receipt_no": item.receipt_no,
                "corp_code": item.corp_code,
                "stock_code": item.stock_code,
                "corp_name": item.corp_name,
                "report_name": item.report_name,
                "filer_name": item.filer_name,
                "receipt_date": item.receipt_date,
                "remarks": item.remarks,
                "market": item.market,
                "available_at": item.available_at.astimezone(UTC),
                "received_at": item.received_at.astimezone(UTC),
            }
            for item in items
        ],
        schema=_SCHEMA,
    )


def _require_pattern(value: object, pattern: re.Pattern[str], name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if pattern.fullmatch(value) is None:
        raise ValueError(f"{name} has an unexpected form")


def _require_filled(value: object, name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not value.strip():
        raise ValueError(f"{name} must not be empty")


def _write(path: Path, table: pa.Table) -> None:
    write_atomically(path, lambda temporary: pq.write_table(table, temporary, compression="zstd"))


def _stored_days(folder: Path) -> tuple[date, ...]:
    days: list[date] = []
    if not folder.is_dir():
        return ()
    for year in folder.iterdir():
        if not year.is_dir():
            continue
        for file in year.iterdir():
            match = _DAY_NAME.fullmatch(file.name)
            if match is not None:
                days.append(date.fromisoformat(match.group(1)))
    return tuple(sorted(days))


def _parse_days(content: dict[str, object]) -> dict[date, DisclosureDay]:
    days = content["days"]
    if not isinstance(days, dict):
        raise ValueError("days must be an object")
    return {
        date.fromisoformat(key): DisclosureDay(
            day=date.fromisoformat(key),
            received=value["received"],
            added=value["added"],
            received_at=datetime.fromisoformat(value["received_at"]),
        )
        for key, value in days.items()
    }
