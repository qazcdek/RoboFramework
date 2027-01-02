"""장중에 받은 실시간 호가·체결·지수를 조각 파일로 쌓고 하루 파일로 합치는 저장소와 그날 기록.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware, require_text
from roboframework.storage.files import (
    day_path,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
)
from roboframework.storage.tables import PRICE_TYPE, START_TYPE, price_problem, read_table

_KIND = "realtime"
_LOG_KIND = "realtime_log"
_VERSION = 1
_LEVELS = 10
_INT_LIMIT = 2**63
_PART_NAME = re.compile(r"(order_book|trade|index)-([0-9]{6})\.parquet")
_ROW_GROUP_SIZE = 50_000

_ORDER_BOOK = "order_book"
_TRADE = "trade"
_INDEX = "index"
KINDS = (_ORDER_BOOK, _TRADE, _INDEX)

_COMMON_TAIL = [
    pa.field("part", pa.int32(), nullable=False),
    pa.field("row", pa.int32(), nullable=False),
]
_TIMES = [
    pa.field("at", START_TYPE, nullable=False),
    pa.field("received_at", START_TYPE, nullable=False),
]
_SCHEMAS = {
    _ORDER_BOOK: pa.schema(
        [
            pa.field("symbol", pa.string(), nullable=False),
            *_TIMES,
            pa.field("hour_class", pa.string(), nullable=False),
            *(pa.field(f"ask_price_{n}", PRICE_TYPE, nullable=False) for n in range(1, 11)),
            *(pa.field(f"ask_quantity_{n}", pa.int64(), nullable=False) for n in range(1, 11)),
            *(pa.field(f"bid_price_{n}", PRICE_TYPE, nullable=False) for n in range(1, 11)),
            *(pa.field(f"bid_quantity_{n}", pa.int64(), nullable=False) for n in range(1, 11)),
            pa.field("total_ask_quantity", pa.int64(), nullable=False),
            pa.field("total_bid_quantity", pa.int64(), nullable=False),
            *_COMMON_TAIL,
        ]
    ),
    _TRADE: pa.schema(
        [
            pa.field("symbol", pa.string(), nullable=False),
            *_TIMES,
            pa.field("price", PRICE_TYPE, nullable=False),
            pa.field("change", PRICE_TYPE, nullable=False),
            pa.field("volume", pa.int64(), nullable=False),
            pa.field("cumulative_volume", pa.int64(), nullable=False),
            pa.field("best_ask", PRICE_TYPE, nullable=False),
            pa.field("best_bid", PRICE_TYPE, nullable=False),
            pa.field("side", pa.string(), nullable=False),
            *_COMMON_TAIL,
        ]
    ),
    _INDEX: pa.schema(
        [
            pa.field("index", pa.string(), nullable=False),
            *_TIMES,
            pa.field("value", PRICE_TYPE, nullable=False),
            pa.field("change", PRICE_TYPE, nullable=False),
            pa.field("cumulative_volume", pa.int64(), nullable=False),
            pa.field("cumulative_amount", pa.int64(), nullable=False),
            *_COMMON_TAIL,
        ]
    ),
}
_KEY_COLUMN = {_ORDER_BOOK: "symbol", _TRADE: "symbol", _INDEX: "index"}


class RealtimeValueError(ValueError):
    """저장할 수 없는 실시간 값이다.

    @doc: knowledge/semantic/design/Data.md#132-열
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class BookSnapshot:
    """종목 하나의 10단계 호가. asks, bids는 1단계부터 (가격, 수량) 10개다.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    symbol: str
    at: datetime
    received_at: datetime
    hour_class: str
    asks: tuple[tuple[Decimal, Decimal], ...]
    bids: tuple[tuple[Decimal, Decimal], ...]
    total_ask_quantity: Decimal
    total_bid_quantity: Decimal

    def __post_init__(self) -> None:
        _check_common(self.symbol, self.at, self.received_at)
        if not isinstance(self.hour_class, str):
            raise TypeError("hour_class must be str")
        for name in ("asks", "bids"):
            levels = getattr(self, name)
            if not isinstance(levels, tuple) or len(levels) != _LEVELS:
                raise RealtimeValueError(f"{name} must hold {_LEVELS} levels")
            for level in levels:
                if not isinstance(level, tuple) or len(level) != 2:
                    raise RealtimeValueError(f"{name} must hold (price, quantity) pairs")
                _check_price(level[0], name)
                _check_count(level[1], name)
        _check_count(self.total_ask_quantity, "total_ask_quantity")
        _check_count(self.total_bid_quantity, "total_bid_quantity")


@dataclass(frozen=True, slots=True, kw_only=True)
class TradeTick:
    """종목 하나의 체결 한 건.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    symbol: str
    at: datetime
    received_at: datetime
    price: Decimal
    change: Decimal
    volume: Decimal
    cumulative_volume: Decimal
    best_ask: Decimal
    best_bid: Decimal
    side: str

    def __post_init__(self) -> None:
        _check_common(self.symbol, self.at, self.received_at)
        for name in ("price", "change", "best_ask", "best_bid"):
            _check_price(getattr(self, name), name)
        for name in ("volume", "cumulative_volume"):
            _check_count(getattr(self, name), name)
        if not isinstance(self.side, str):
            raise TypeError("side must be str")


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexValue:
    """국내 지수 하나의 체결. index는 지수 이름이다(KOSPI, KOSPI200).

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    index: str
    at: datetime
    received_at: datetime
    value: Decimal
    change: Decimal
    cumulative_volume: Decimal
    cumulative_amount: Decimal

    def __post_init__(self) -> None:
        _check_common(self.index, self.at, self.received_at)
        for name in ("value", "change"):
            _check_price(getattr(self, name), name)
        for name in ("cumulative_volume", "cumulative_amount"):
            _check_count(getattr(self, name), name)


RealtimeItem = BookSnapshot | TradeTick | IndexValue


class RealtimeStore:
    """하루·종류별 조각 파일과 하루 파일.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def append(self, market: Market, day: date, items: Sequence[RealtimeItem]) -> int:
        """종류마다 조각 하나를 쓰고 쓴 행 수를 돌려준다."""
        require_day(day, "day")
        groups: dict[str, list[RealtimeItem]] = {kind: [] for kind in KINDS}
        for item in items:
            kind = _kind_of(item)
            if item.at.astimezone(market.timezone).date() != day:
                raise RealtimeValueError(f"{item.at} is not on {day}")
            groups[kind].append(item)
        folder = self._day_folder(market, day)
        written = 0
        for kind, group in groups.items():
            if not group:
                continue
            part = _last_part(folder, kind) + 1
            rows = [{**_row(kind, item), "part": part, "row": n} for n, item in enumerate(group)]
            table = pa.Table.from_pylist(rows, schema=_SCHEMAS[kind])
            path = folder / "parts" / f"{kind}-{part:06d}.parquet"
            write_atomically(path, lambda temporary, t=table: pq.write_table(t, temporary))
            written += len(group)
        return written

    def merge_day(self, market: Market, day: date) -> None:
        """종류마다 조각을 하루 파일에 이어 붙이고 조각을 지운다."""
        folder = self._day_folder(market, day)
        for kind in KINDS:
            parts = _parts(folder, kind)
            if not parts:
                continue
            target = folder / f"{kind}.parquet"
            schema = _SCHEMAS[kind]
            merged: set[int] = set()
            if target.exists():
                merged = set(pc.unique(read_table(target, schema, columns=["part"])["part"]).to_pylist())
            new_parts = [(number, path) for number, path in parts if number not in merged]
            if new_parts:

                def write(temporary: Path, kind: str = kind, new_parts=new_parts) -> None:
                    _write_merged(temporary, folder / f"{kind}.parquet", _SCHEMAS[kind], new_parts)

                write_atomically(target, write)
            for _, path in parts:
                path.unlink(missing_ok=True)

    def read_order_books(
        self, market: Market, day: date, keys: Iterable[str] | None = None
    ) -> tuple[BookSnapshot, ...]:
        """그날의 호가를 받은 차례로 돌려준다."""
        return tuple(_book(row) for row in self._rows(market, day, _ORDER_BOOK, keys))

    def read_trades(
        self, market: Market, day: date, keys: Iterable[str] | None = None
    ) -> tuple[TradeTick, ...]:
        """그날의 체결을 받은 차례로 돌려준다."""
        return tuple(TradeTick(**_values(row, TradeTick)) for row in self._rows(market, day, _TRADE, keys))

    def read_index_values(
        self, market: Market, day: date, keys: Iterable[str] | None = None
    ) -> tuple[IndexValue, ...]:
        """그날의 지수를 받은 차례로 돌려준다."""
        return tuple(IndexValue(**_values(row, IndexValue)) for row in self._rows(market, day, _INDEX, keys))

    def days(self, market: Market) -> tuple[date, ...]:
        """무엇이든 저장된 날을 돌려준다."""
        found: set[date] = set()
        for folder in market_folder(self._data_dir, _KIND, market).glob("[0-9]*/*"):
            try:
                day = date.fromisoformat(folder.name)
            except ValueError:
                continue
            has_parts = any(_parts(folder, kind) for kind in KINDS)
            if has_parts or any((folder / f"{kind}.parquet").exists() for kind in KINDS):
                found.add(day)
        return tuple(sorted(found))

    def _rows(
        self, market: Market, day: date, kind: str, keys: Iterable[str] | None
    ) -> Iterator[dict[str, object]]:
        folder = self._day_folder(market, day)
        schema = _SCHEMAS[kind]
        wanted = None if keys is None else sorted(set(keys))
        filters = None if wanted is None else pc.field(_KEY_COLUMN[kind]).isin(wanted)
        if wanted == []:
            return
        tables: list[pa.Table] = []
        merged: set[int] = set()
        target = folder / f"{kind}.parquet"
        if target.exists():
            table = read_table(target, schema, filters=filters)
            merged = set(pc.unique(read_table(target, schema, columns=["part"])["part"]).to_pylist())
            tables.append(table)
        for number, path in _parts(folder, kind):
            if number not in merged:
                tables.append(read_table(path, schema, filters=filters))
        for table in tables:
            yield from table.sort_by([("part", "ascending"), ("row", "ascending")]).to_pylist()

    def _day_folder(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _KIND, market, day, "")


@dataclass(frozen=True, slots=True, kw_only=True)
class RealtimeSelection:
    """그날 등록한 시세 하나와 고른 이유.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    session: str
    channel: str
    key: str
    reason: str

    def __post_init__(self) -> None:
        for name in ("session", "channel", "key", "reason"):
            require_text(getattr(self, name), name)
        if self.channel not in KINDS:
            raise ValueError(f"channel must be one of {KINDS}, got {self.channel!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class RealtimeGap:
    """세션 하나가 시세를 받지 못한 구간. end가 None이면 끝까지 붙지 못했다.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    session: str
    start: datetime
    end: datetime | None
    reason: str

    def __post_init__(self) -> None:
        require_text(self.session, "session")
        require_text(self.reason, "reason")
        require_aware(self.start, "start")
        if self.end is not None:
            require_aware(self.end, "end")
            if self.end < self.start:
                raise ValueError(f"gap ends at {self.end} before it starts at {self.start}")


@dataclass(frozen=True, slots=True, kw_only=True)
class RealtimeDayRecord:
    """하루 실시간 수집의 기록.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    day: date
    selections: tuple[RealtimeSelection, ...] = ()
    gaps: tuple[RealtimeGap, ...] = ()
    started_at: datetime | None = None
    finished_at: datetime | None = None
    saved_at: datetime | None = None
    rows: Mapping[str, int] = field(default_factory=dict, hash=False)
    errors: Mapping[str, int] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        require_day(self.day, "day")
        if not all(isinstance(item, RealtimeSelection) for item in self.selections):
            raise TypeError("selections must hold RealtimeSelection")
        if not all(isinstance(item, RealtimeGap) for item in self.gaps):
            raise TypeError("gaps must hold RealtimeGap")
        for name in ("started_at", "finished_at", "saved_at"):
            if getattr(self, name) is not None:
                require_aware(getattr(self, name), name)
        for name in ("rows", "errors"):
            for key, count in getattr(self, name).items():
                require_text(key, name)
                if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    raise ValueError(f"{name}[{key!r}] must be a non-negative int")


class RealtimeDayLog:
    """그날 기록을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#133-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def write(self, market: Market, record: RealtimeDayRecord) -> None:
        """그날의 기록을 바꾼다."""
        if not isinstance(record, RealtimeDayRecord):
            raise TypeError(f"record must be RealtimeDayRecord, got {type(record).__name__}")
        content = {
            "day": record.day.isoformat(),
            "selections": [
                {item.name: getattr(value, item.name) for item in fields(RealtimeSelection)}
                for value in record.selections
            ],
            "gaps": [
                {
                    "session": gap.session,
                    "start": _moment(gap.start),
                    "end": _moment(gap.end),
                    "reason": gap.reason,
                }
                for gap in record.gaps
            ],
            "started_at": _moment(record.started_at),
            "finished_at": _moment(record.finished_at),
            "saved_at": _moment(record.saved_at),
            "rows": dict(sorted(record.rows.items())),
            "errors": dict(sorted(record.errors.items())),
        }
        write_json(self._path(market, record.day), _VERSION, content)

    def read(self, market: Market, day: date) -> RealtimeDayRecord | None:
        """그날의 기록을 돌려준다. 없으면 None이다."""
        return read_json(self._path(market, day), _VERSION, _parse_record, None)

    def _path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _LOG_KIND, market, day, ".json")


def _check_common(key: object, at: object, received_at: object) -> None:
    require_text(key, "symbol")
    require_aware(at, "at")
    require_aware(received_at, "received_at")


def _check_price(value: object, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise RealtimeValueError(f"{name} {value} is not finite")
    problem = price_problem(abs(value))
    if problem is not None:
        raise RealtimeValueError(f"{name} {problem}")


def _check_count(value: object, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite() or value % 1 != 0 or not -_INT_LIMIT <= value < _INT_LIMIT:
        raise RealtimeValueError(f"{name} {value} does not fit int64")


def _kind_of(item: object) -> str:
    if isinstance(item, BookSnapshot):
        return _ORDER_BOOK
    if isinstance(item, TradeTick):
        return _TRADE
    if isinstance(item, IndexValue):
        return _INDEX
    raise TypeError(f"items must be realtime values, got {type(item).__name__}")


def _row(kind: str, item: RealtimeItem) -> dict[str, object]:
    if kind == _ORDER_BOOK:
        assert isinstance(item, BookSnapshot)
        row: dict[str, object] = {
            "symbol": item.symbol,
            "at": item.at,
            "received_at": item.received_at,
            "hour_class": item.hour_class,
            "total_ask_quantity": int(item.total_ask_quantity),
            "total_bid_quantity": int(item.total_bid_quantity),
        }
        for side, levels in (("ask", item.asks), ("bid", item.bids)):
            for n, (price, quantity) in enumerate(levels, start=1):
                row[f"{side}_price_{n}"] = price
                row[f"{side}_quantity_{n}"] = int(quantity)
        return row
    row = {}
    for item_field in fields(item):
        value = getattr(item, item_field.name)
        is_count = item_field.name in ("volume", "cumulative_volume", "cumulative_amount")
        row[item_field.name] = int(value) if is_count else value
    return row


def _parts(folder: Path, kind: str) -> list[tuple[int, Path]]:
    found = []
    for path in (folder / "parts").glob(f"{kind}-*.parquet"):
        match = _PART_NAME.fullmatch(path.name)
        if match is not None and match.group(1) == kind:
            found.append((int(match.group(2)), path))
    return sorted(found)


def _last_part(folder: Path, kind: str) -> int:
    numbers = [number for number, _ in _parts(folder, kind)]
    target = folder / f"{kind}.parquet"
    if target.exists():
        column = read_table(target, _SCHEMAS[kind], columns=["part"])["part"]
        if len(column):
            numbers.append(pc.max(column).as_py())
    return max(numbers, default=0)


def _write_merged(
    temporary: Path, target: Path, schema: pa.Schema, new_parts: list[tuple[int, Path]]
) -> None:
    """하루 파일과 새 조각을 하나씩 읽어 이어 쓴다. 하루치를 메모리에 올리지 않는다."""
    with pq.ParquetWriter(temporary, schema, compression="zstd") as writer:
        if target.exists():
            read_table(target, schema, columns=[])  # 열이 맞는지 먼저 본다.
            source = pq.ParquetFile(target)
            for group in range(source.num_row_groups):
                writer.write_table(source.read_row_group(group))
        for _, path in new_parts:
            writer.write_table(read_table(path, schema), row_group_size=_ROW_GROUP_SIZE)


def _values(row: dict[str, object], kind: type) -> dict[str, object]:
    values = {}
    for item_field in fields(kind):
        value = row[item_field.name]
        if isinstance(value, int) and not isinstance(value, bool):
            value = Decimal(value)
        values[item_field.name] = value
    return values


def _book(row: dict[str, object]) -> BookSnapshot:
    def levels(side: str) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple(
            (row[f"{side}_price_{n}"], Decimal(row[f"{side}_quantity_{n}"]))
            for n in range(1, _LEVELS + 1)
        )

    return BookSnapshot(
        symbol=row["symbol"],
        at=row["at"],
        received_at=row["received_at"],
        hour_class=row["hour_class"],
        asks=levels("ask"),
        bids=levels("bid"),
        total_ask_quantity=Decimal(row["total_ask_quantity"]),
        total_bid_quantity=Decimal(row["total_bid_quantity"]),
    )


def _moment(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _parse_moment(value: object) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _parse_record(content: dict[str, object]) -> RealtimeDayRecord:
    return RealtimeDayRecord(
        day=date.fromisoformat(content["day"]),
        selections=tuple(RealtimeSelection(**dict(item)) for item in content["selections"]),
        gaps=tuple(
            RealtimeGap(
                session=item["session"],
                start=_parse_moment(item["start"]),
                end=_parse_moment(item["end"]),
                reason=item["reason"],
            )
            for item in content["gaps"]
        ),
        started_at=_parse_moment(content["started_at"]),
        finished_at=_parse_moment(content["finished_at"]),
        saved_at=_parse_moment(content["saved_at"]),
        rows=dict(content["rows"]),
        errors=dict(content["errors"]),
    )

