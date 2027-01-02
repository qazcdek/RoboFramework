"""시세 밖의 자료 넷(투자자별 매매, 공매도, 신용 잔고, 대차 거래)의 판들과 받은 기간.

값이 바뀌어도 앞의 판을 지우지 않는다. 파일은 자료, 연도, 종목 코드의 앞 두 글자로 나눈다.

@doc: knowledge/semantic/design/Data.md#19-시세-밖의-자료-넷
"""

import enum
import os
import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware
from roboframework.storage.files import (
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
    write_lock,
)
from roboframework.storage.tables import START_TYPE, read_table

# 네 자료 모두 공급원이 이날부터 준다(2016년 첫 거래일).
# @doc: knowledge/semantic/design/Data.md#196-채우기
FLOW_FIRST_DAY = date(2016, 1, 4)

_KIND = "flow"
_PROGRESS_FILE = "progress.json"
_VERSION = 1
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_YEAR = re.compile(r"[0-9]{4}")
_ROW_GROUP_SIZE = 50_000
_INT_LIMIT = 2**63
_DECIMAL = pa.decimal128(28, 8)
_DECIMAL_LIMIT = Decimal(10) ** 20
_KEY_FIELDS = ("symbol", "day", "known_on")
_TIME_FIELDS = ("received_at", "confirmed_at")


class FlowDataset(enum.StrEnum):
    """시세 밖의 자료 하나. 값은 폴더 이름이다.

    @doc: knowledge/semantic/design/Data.md#192-열
    """

    INVESTOR = "investor"
    SHORT_SALE = "short_sale"
    CREDIT = "credit"
    LOAN = "loan"


# 투자자별 매매의 투자자. 열 이름의 앞이다.
# @doc: knowledge/semantic/design/Data.md#192-열
INVESTOR_GROUPS = (
    "foreign",
    "foreign_registered",
    "foreign_other",
    "individual",
    "institution",
    "securities",
    "trust",
    "private_fund",
    "bank",
    "insurance",
    "merchant_bank",
    "pension",
    "other_corporation",
    "other_organization",
)
_INVESTOR_VALUES = (
    "buy_qty",
    "sell_qty",
    "net_qty",
    "buy_value_mil",
    "sell_value_mil",
    "net_value_mil",
)
_CREDIT_VALUES = (
    "new_qty",
    "repaid_qty",
    "balance_qty",
    "new_amount_10k",
    "repaid_amount_10k",
    "balance_amount_10k",
    "balance_rate_percent",
)


def _value_fields(dataset: FlowDataset) -> tuple[tuple[str, pa.DataType], ...]:
    if dataset is FlowDataset.INVESTOR:
        names = [f"{group}_{value}" for group in INVESTOR_GROUPS for value in _INVESTOR_VALUES]
        return tuple((name, pa.int64()) for name in names)
    if dataset is FlowDataset.SHORT_SALE:
        return (("quantity", pa.int64()), ("value_krw", pa.int64()))
    if dataset is FlowDataset.CREDIT:
        return tuple(
            (f"{side}_{value}", _DECIMAL if value == "balance_rate_percent" else pa.int64())
            for side in ("loan", "lending")
            for value in _CREDIT_VALUES
        )
    return (
        ("new_qty", pa.int64()),
        ("repaid_qty", pa.int64()),
        ("balance_qty", pa.int64()),
        ("balance_value_mil", pa.int64()),
    )


_VALUES: dict[FlowDataset, tuple[tuple[str, pa.DataType], ...]] = {
    dataset: _value_fields(dataset) for dataset in FlowDataset
}
_SCHEMAS: dict[FlowDataset, pa.Schema] = {
    dataset: pa.schema(
        [
            pa.field("symbol", pa.string(), nullable=False),
            pa.field("day", pa.date32(), nullable=False),
            pa.field("known_on", pa.date32(), nullable=False),
            *(pa.field(name, kind, nullable=True) for name, kind in fields),
            pa.field("received_at", START_TYPE, nullable=False),
            pa.field("confirmed_at", START_TYPE, nullable=False),
        ]
    )
    for dataset, fields in _VALUES.items()
}


def flow_value_names(dataset: FlowDataset) -> tuple[str, ...]:
    """자료 하나의 값 열 이름을 파일의 차례로 돌려준다.

    @doc: knowledge/semantic/design/Data.md#192-열
    """
    return tuple(name for name, _ in _VALUES[FlowDataset(dataset)])


def flow_schema(dataset: FlowDataset) -> pa.Schema:
    """자료 하나의 파일 열.

    @doc: knowledge/semantic/design/Data.md#192-열
    """
    return _SCHEMAS[FlowDataset(dataset)]


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowRow:
    """받은 줄 하나. 수집기가 공급원의 줄을 이 행으로 바꿔 넘긴다.

    day는 기준일(신용은 매매일), known_on은 그날 장 마감 뒤에 알 수 있는 날(신용은 결제일)이다.

    @doc: knowledge/semantic/design/Data.md#192-열
    """

    dataset: FlowDataset
    symbol: str
    day: date
    known_on: date
    values: Mapping[str, int | Decimal | None]

    def __post_init__(self) -> None:
        if not isinstance(self.dataset, FlowDataset):
            raise TypeError(f"dataset must be FlowDataset, got {type(self.dataset).__name__}")
        _require_symbol(self.symbol)
        require_day(self.day, "day")
        require_day(self.known_on, "known_on")
        if self.known_on < self.day:
            raise ValueError(f"known_on {self.known_on} is before day {self.day}")
        if not isinstance(self.values, Mapping):
            raise TypeError(f"values must be a mapping, got {type(self.values).__name__}")
        fields = _VALUES[self.dataset]
        if set(self.values) != {name for name, _ in fields}:
            missing = sorted({name for name, _ in fields} - set(self.values))
            extra = sorted(set(self.values) - {name for name, _ in fields})
            raise ValueError(f"{self.dataset} values: missing {missing}, unknown {extra}")
        for name, kind in fields:
            _require_value(self.values[name], name, kind)

    @property
    def content(self) -> tuple[object, ...]:
        """판을 견줄 값(알 수 있는 날과 값 열)."""
        return (self.known_on, *(self.values[name] for name, _ in _VALUES[self.dataset]))


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowFetch:
    """종목 하나의 기간(양 끝 포함)을 물어 받은 줄들.

    @doc: knowledge/semantic/design/Data.md#194-저장소
    """

    dataset: FlowDataset
    symbol: str
    start: date
    end: date
    rows: tuple[FlowRow, ...]
    received_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.dataset, FlowDataset):
            raise TypeError(f"dataset must be FlowDataset, got {type(self.dataset).__name__}")
        _require_symbol(self.symbol)
        require_day(self.start, "start")
        require_day(self.end, "end")
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")
        require_aware(self.received_at, "received_at")
        seen: dict[date, FlowRow] = {}
        for item in self.rows:
            if not isinstance(item, FlowRow):
                raise TypeError(f"rows must hold FlowRow, got {type(item).__name__}")
            if item.dataset is not self.dataset:
                raise ValueError(f"a {item.dataset} row came for {self.dataset}")
            if item.symbol != self.symbol:
                raise ValueError(f"a row of {item.symbol} came for {self.symbol}")
            if not self.start <= item.day <= self.end:
                raise ValueError(f"day {item.day} is outside {self.start}~{self.end}")
            if seen.setdefault(item.day, item) != item:
                raise ValueError(f"{self.symbol} {item.day} came twice with different values")


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowRecordResult:
    """적은 결과. stale은 이미 더 늦게 받은 판이 있어 적지 않은 옛 값의 수다.

    @doc: knowledge/semantic/design/Data.md#193-판과-받은-시각
    """

    added: int = 0
    confirmed: int = 0
    stale: int = 0
    files: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowCoverage:
    """종목 하나를 물어 받은 기간들(양 끝 포함, 겹치지 않게 날짜 차례)과 마지막으로 받은 시각.

    @doc: knowledge/semantic/design/Data.md#195-없음과-0
    """

    ranges: tuple[tuple[date, date], ...]
    fetched_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.fetched_at, "fetched_at")
        previous: date | None = None
        for first, last in self.ranges:
            require_day(first, "first")
            require_day(last, "last")
            if first > last:
                raise ValueError(f"range {first}~{last} is reversed")
            if previous is not None and first <= previous + timedelta(days=1):
                raise ValueError("ranges must be in order and apart")
            previous = last

    def covers(self, day: date) -> bool:
        """그날을 물어 받았으면 참."""
        return any(first <= day <= last for first, last in self.ranges)

    def gaps(self, start: date, end: date) -> tuple[tuple[date, date], ...]:
        """start~end 가운데 아직 물어 받지 않은 기간들."""
        found: list[tuple[date, date]] = []
        cursor = start
        for first, last in self.ranges:
            if last < cursor:
                continue
            if first > end:
                break
            if first > cursor:
                found.append((cursor, min(first - timedelta(days=1), end)))
            cursor = max(cursor, last + timedelta(days=1))
            if cursor > end:
                break
        if cursor <= end:
            found.append((cursor, end))
        return tuple(found)

    def with_range(self, first: date, last: date, fetched_at: datetime) -> "FlowCoverage":
        """기간 하나를 더한 새 기록. 붙거나 겹치는 기간은 하나로 합친다."""
        merged = merge_ranges((*self.ranges, (first, last)))
        return FlowCoverage(ranges=merged, fetched_at=max(self.fetched_at, fetched_at))


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowProgress:
    """자료 하나의 날마다 모으기를 시작한 날과 종목마다 받은 기간.

    @doc: knowledge/semantic/design/Data.md#195-없음과-0
    """

    daily_since: date | None = None
    symbols: Mapping[str, FlowCoverage] | None = None

    def coverage(self, symbol: str) -> FlowCoverage | None:
        """종목 하나의 받은 기간. 없으면 None."""
        return None if self.symbols is None else self.symbols.get(symbol)


def merge_ranges(ranges: Iterable[tuple[date, date]]) -> tuple[tuple[date, date], ...]:
    """기간들을 날짜 차례로 두고, 붙거나 겹치는 것을 하나로 합친다.

    @doc: knowledge/semantic/design/Data.md#195-없음과-0
    """
    merged: list[tuple[date, date]] = []
    for first, last in sorted(ranges):
        if first > last:
            raise ValueError(f"range {first}~{last} is reversed")
        if merged and first <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return tuple(merged)


@dataclass(slots=True)
class _Latest:
    content: tuple[object, ...]
    received_at: datetime
    confirmed_at: datetime
    # 파일에 있던 행이면 그 행 번호, 이번에 더한 판이면 None.
    row: int | None
    added: int | None


class FlowStore:
    """시세 밖의 자료 넷의 판들을 자료, 연도, 종목 코드의 앞 두 글자마다 Parquet 파일에 둔다.

    @doc: knowledge/semantic/design/Data.md#194-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def record(
        self, market: Market, dataset: FlowDataset, fetches: Iterable[FlowFetch]
    ) -> FlowRecordResult:
        """받은 것들을 적는다. 같은 값이면 confirmed_at만 늦추고, 다르면 새 판을 더한다."""
        dataset = FlowDataset(dataset)
        asked = list(fetches)
        files: dict[tuple[int, str], list[tuple[FlowRow, datetime]]] = {}
        for fetch in asked:
            if not isinstance(fetch, FlowFetch):
                raise TypeError(f"fetches must hold FlowFetch, got {type(fetch).__name__}")
            if fetch.dataset is not dataset:
                raise ValueError(f"a {fetch.dataset} fetch came for {dataset}")
            moment = fetch.received_at.astimezone(UTC)
            for item in fetch.rows:
                files.setdefault((item.day.year, item.symbol[:2]), []).append((item, moment))
        folder = self._folder(market, dataset)
        totals = [0, 0, 0]
        with write_lock(folder):
            # 쓰기 전에 모두 맞춰 본다. 한 파일이라도 받을 수 없으면 아무것도 쓰지 않는다.
            planned = [
                (path, self._merge(path, dataset, items))
                for (year, prefix), items in sorted(files.items())
                for path in [folder / f"{year:04d}" / f"{prefix}.parquet"]
            ]
            for path, (table, counts) in planned:
                for index, count in enumerate(counts):
                    totals[index] += count
                if table is not None:
                    write_atomically(
                        path,
                        lambda temporary, table=table: pq.write_table(
                            table, temporary, compression="zstd", row_group_size=_ROW_GROUP_SIZE
                        ),
                    )
        return FlowRecordResult(
            added=totals[0],
            confirmed=totals[1],
            stale=totals[2],
            files=sum(1 for _, (table, _) in planned if table is not None),
        )

    def read_table(
        self,
        market: Market,
        dataset: FlowDataset,
        start: date | None = None,
        end: date | None = None,
        *,
        symbols: Iterable[str] | None = None,
        as_of: datetime | None = None,
        columns: Sequence[str] | None = None,
    ) -> pa.Table:
        """(종목, 날)마다 그 시각까지 받은 마지막 판 하나를 종목, 날 차례로 돌려준다."""
        dataset = FlowDataset(dataset)
        table = self._read(market, dataset, start, end, symbols, as_of, columns)
        if table.num_rows == 0:
            return table
        return table.filter(_last_of_each_key(table))

    def read_points(
        self,
        market: Market,
        dataset: FlowDataset,
        points: Iterable[tuple[str, date, datetime]],
        *,
        columns: Sequence[str] | None = None,
    ) -> pa.Table:
        """(종목, 날, 시각)마다 그 시각까지 받은 마지막 판 하나. 자리마다 시각이 달라도 한 번에 읽는다.

        판이 없는 자리는 빼고, 찾은 자리는 `as_of` 열과 함께 종목, 날, as_of 차례로 돌려준다.

        @doc: knowledge/semantic/design/Data.md#193-판과-받은-시각
        """
        dataset = FlowDataset(dataset)
        wanted: list[tuple[str, date, datetime]] = []
        for symbol, day, moment in points:
            _require_symbol(symbol)
            require_day(day, "day")
            wanted.append((symbol, day, require_aware(moment, "as_of").astimezone(UTC)))
        latest = max((moment for *_, moment in wanted), default=None)
        if latest is None:
            table = self._read(market, dataset, None, None, [], None, columns)
            return table.append_column(pa.field("as_of", START_TYPE), pa.array([], START_TYPE))
        table = self._read(
            market,
            dataset,
            min(day for _, day, _ in wanted),
            max(day for _, day, _ in wanted),
            {symbol for symbol, _, _ in wanted},
            latest,
            columns,
        )
        versions: dict[tuple[str, date], list[tuple[datetime, int]]] = {}
        for index, (symbol, day, moment) in enumerate(
            zip(
                table["symbol"].to_pylist(),
                table["day"].to_pylist(),
                table["received_at"].to_pylist(),
                strict=True,
            )
        ):
            versions.setdefault((symbol, day), []).append((moment, index))
        chosen: list[tuple[str, date, datetime, int]] = []
        for symbol, day, moment in wanted:
            found = versions.get((symbol, day), [])
            # 판은 받은 시각 차례라 시각 이하의 마지막 것이 그때 알던 판이다.
            position = bisect_right([received for received, _ in found], moment)
            if position:
                chosen.append((symbol, day, moment, found[position - 1][1]))
        chosen.sort(key=lambda item: item[:3])
        result = table.take(pa.array([index for *_, index in chosen], pa.int64()))
        return result.append_column(
            pa.field("as_of", START_TYPE), pa.array([item[2] for item in chosen], START_TYPE)
        )

    def history(self, market: Market, dataset: FlowDataset, symbol: str) -> pa.Table:
        """한 종목의 모든 판을 날, 받은 시각 차례로 돌려준다."""
        _require_symbol(symbol)
        return self._read(market, FlowDataset(dataset), None, None, [symbol], None, None)

    def _read(
        self,
        market: Market,
        dataset: FlowDataset,
        start: date | None,
        end: date | None,
        symbols: Iterable[str] | None,
        as_of: datetime | None,
        columns: Sequence[str] | None,
    ) -> pa.Table:
        schema = _SCHEMAS[dataset]
        if start is not None:
            require_day(start, "start")
        if end is not None:
            require_day(end, "end")
        wanted = None if symbols is None else sorted(set(symbols))
        for symbol in wanted or ():
            _require_symbol(symbol)
        names = list(schema.names)
        if columns is not None:
            unknown = sorted(set(columns) - set(names))
            if unknown:
                raise ValueError(f"{dataset} has no columns {unknown}")
            names = [*_KEY_FIELDS, *(name for name in columns if name not in _KEY_FIELDS)]
            names += [name for name in _TIME_FIELDS if name not in names]
        condition = pc.scalar(True)
        if wanted is not None:
            condition &= pc.field("symbol").isin(wanted)
        if start is not None:
            condition &= pc.field("day") >= pa.scalar(start, pa.date32())
        if end is not None:
            condition &= pc.field("day") <= pa.scalar(end, pa.date32())
        if as_of is not None:
            moment = require_aware(as_of, "as_of").astimezone(UTC)
            condition &= pc.field("received_at") <= pa.scalar(moment, START_TYPE)
        prefixes = None if wanted is None else {symbol[:2] for symbol in wanted}
        tables = [
            read_table(path, schema, columns=names, filters=condition)
            for path in self._paths(market, dataset, start, end, prefixes)
        ]
        empty = pa.schema([schema.field(name) for name in names]).empty_table()
        if not tables:
            return empty
        table = pa.concat_tables([empty, *tables])
        return table.sort_by(
            [("symbol", "ascending"), ("day", "ascending"), ("received_at", "ascending")]
        )

    def _paths(
        self,
        market: Market,
        dataset: FlowDataset,
        start: date | None,
        end: date | None,
        prefixes: set[str] | None,
    ) -> list[Path]:
        folder = self._folder(market, dataset)
        if not folder.is_dir():
            return []
        found: list[Path] = []
        for year_folder in sorted(folder.iterdir()):
            if not year_folder.is_dir() or _YEAR.fullmatch(year_folder.name) is None:
                continue
            year = int(year_folder.name)
            if (start is not None and year < start.year) or (end is not None and year > end.year):
                continue
            if prefixes is None:
                found.extend(sorted(year_folder.glob("??.parquet")))
            else:
                found.extend(
                    path
                    for prefix in sorted(prefixes)
                    for path in [year_folder / f"{prefix}.parquet"]
                    if path.exists()
                )
        return found

    def _merge(
        self, path: Path, dataset: FlowDataset, items: list[tuple[FlowRow, datetime]]
    ) -> tuple[pa.Table | None, tuple[int, int, int]]:
        """파일 하나에 받은 줄을 합친 표. 바뀐 것이 없으면 None이다."""
        schema = _SCHEMAS[dataset]
        names = [name for name, _ in _VALUES[dataset]]
        old = read_table(path, schema) if path.exists() else schema.empty_table()
        latest = self._latest(old, dataset, items)
        # 더한 판마다 [줄, 처음 받은 시각, 마지막으로 받은 시각].
        added_rows: list[list[object]] = []
        changed: dict[int, datetime] = {}
        added = confirmed = stale = 0
        # 받은 시각 차례로 접어야 여러 번 받은 것이 판의 차례를 지킨다.
        for item, moment in sorted(items, key=lambda pair: pair[1]):
            key = (item.symbol, item.day)
            content = item.content
            last = latest.get(key)
            if last is not None and last.content == content:
                if moment > last.confirmed_at:
                    last.confirmed_at = moment
                    if last.row is not None:
                        changed[last.row] = moment
                    else:
                        assert last.added is not None
                        added_rows[last.added][2] = moment
                confirmed += 1
                continue
            if last is not None and moment <= last.confirmed_at:
                if moment >= last.received_at:
                    raise ValueError(
                        f"{key} changed at {moment}, not after its last receipt "
                        f"{last.confirmed_at}; the clock may have gone back"
                    )
                # 더 늦게 받은 판이 이미 있다. 옛 값은 그 앞 시각의 지식을 바꾸지 않게 적지 않는다.
                stale += 1
                continue
            latest[key] = _Latest(
                content=content,
                received_at=moment,
                confirmed_at=moment,
                row=None,
                added=len(added_rows),
            )
            added_rows.append([item, moment, moment])
            added += 1
        if not added_rows and not changed:
            return None, (added, confirmed, stale)
        table = old
        if changed:
            mask = [False] * old.num_rows
            for row in changed:
                mask[row] = True
            replacements = pa.array([changed[row] for row in sorted(changed)], START_TYPE)
            column = pc.replace_with_mask(
                old["confirmed_at"].combine_chunks(), pa.array(mask), replacements
            )
            table = old.set_column(
                old.schema.get_field_index("confirmed_at"), schema.field("confirmed_at"), column
            )
        if added_rows:
            columns: dict[str, list[object]] = {name: [] for name in schema.names}
            for item, received_at, confirmed_at in added_rows:
                assert isinstance(item, FlowRow)
                columns["symbol"].append(item.symbol)
                columns["day"].append(item.day)
                columns["known_on"].append(item.known_on)
                for name in names:
                    columns[name].append(item.values[name])
                columns["received_at"].append(received_at)
                columns["confirmed_at"].append(confirmed_at)
            table = pa.concat_tables([table, pa.table(columns, schema=schema)])
        ordered = table.sort_by(
            [("symbol", "ascending"), ("day", "ascending"), ("received_at", "ascending")]
        )
        return ordered, (added, confirmed, stale)

    def _latest(
        self, old: pa.Table, dataset: FlowDataset, items: list[tuple[FlowRow, datetime]]
    ) -> dict[tuple[str, date], _Latest]:
        """받은 줄의 (종목, 날)마다 파일에 있는 마지막 판."""
        if old.num_rows == 0 or not items:
            return {}
        symbols = sorted({item.symbol for item, _ in items})
        first = min(item.day for item, _ in items)
        last = max(item.day for item, _ in items)
        numbered = old.append_column("_row", pa.array(range(old.num_rows), pa.int64()))
        touched = numbered.filter(
            pc.field("symbol").isin(symbols)
            & (pc.field("day") >= pa.scalar(first, pa.date32()))
            & (pc.field("day") <= pa.scalar(last, pa.date32()))
        )
        names = ["known_on", *(name for name, _ in _VALUES[dataset])]
        lists = [touched[name].to_pylist() for name in names]
        found: dict[tuple[str, date], _Latest] = {}
        for index, (symbol, day, received_at, confirmed_at, row) in enumerate(
            zip(
                touched["symbol"].to_pylist(),
                touched["day"].to_pylist(),
                touched["received_at"].to_pylist(),
                touched["confirmed_at"].to_pylist(),
                touched["_row"].to_pylist(),
                strict=True,
            )
        ):
            current = found.get((symbol, day))
            if current is not None and received_at < current.received_at:
                continue
            found[(symbol, day)] = _Latest(
                content=tuple(values[index] for values in lists),
                received_at=received_at,
                confirmed_at=confirmed_at,
                row=row,
                added=None,
            )
        return found

    def _folder(self, market: Market, dataset: FlowDataset) -> Path:
        return market_folder(self._data_dir, _KIND, market) / FlowDataset(dataset).value


class FlowProgressLog:
    """자료마다 날마다 모으기를 시작한 날과 종목마다 받은 기간을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#195-없음과-0
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, dataset: FlowDataset) -> FlowProgress:
        """자료 하나의 진행. 파일이 없으면 빈 진행이다."""
        return read_json(self._path(market, dataset), _VERSION, _parse_progress, FlowProgress())

    def add(
        self,
        market: Market,
        dataset: FlowDataset,
        ranges: Mapping[str, Sequence[tuple[date, date]]],
        fetched_at: datetime,
    ) -> None:
        """종목들의 받은 기간을 더한다."""
        require_aware(fetched_at, "fetched_at")
        moment = fetched_at.astimezone(UTC)
        for symbol, items in ranges.items():
            _require_symbol(symbol)
            for first, last in items:
                require_day(first, "first")
                require_day(last, "last")
        with write_lock(self._folder(market, dataset)):
            progress = self.read(market, dataset)
            symbols = dict(progress.symbols or {})
            for symbol, items in ranges.items():
                current = symbols.get(symbol)
                merged = merge_ranges((*(current.ranges if current else ()), *items))
                when = moment if current is None else max(current.fetched_at, moment)
                symbols[symbol] = FlowCoverage(ranges=merged, fetched_at=when)
            self._write(
                market, dataset, FlowProgress(daily_since=progress.daily_since, symbols=symbols)
            )

    def start_daily(self, market: Market, dataset: FlowDataset, day: date) -> date:
        """날마다 모으기를 시작한 날을 처음 한 번만 적고, 적힌 날을 돌려준다."""
        require_day(day, "day")
        with write_lock(self._folder(market, dataset)):
            progress = self.read(market, dataset)
            if progress.daily_since is not None:
                return progress.daily_since
            self._write(market, dataset, FlowProgress(daily_since=day, symbols=progress.symbols))
        return day

    def _write(self, market: Market, dataset: FlowDataset, progress: FlowProgress) -> None:
        content = {
            "daily_since": None
            if progress.daily_since is None
            else progress.daily_since.isoformat(),
            "symbols": {
                symbol: {
                    "ranges": [
                        [first.isoformat(), last.isoformat()] for first, last in item.ranges
                    ],
                    "fetched_at": item.fetched_at.astimezone(UTC).isoformat(),
                }
                for symbol, item in sorted((progress.symbols or {}).items())
            },
        }
        write_json(self._path(market, dataset), _VERSION, content)

    def _folder(self, market: Market, dataset: FlowDataset) -> Path:
        return market_folder(self._data_dir, _KIND, market) / FlowDataset(dataset).value

    def _path(self, market: Market, dataset: FlowDataset) -> Path:
        return self._folder(market, dataset) / _PROGRESS_FILE


def _parse_progress(content: dict[str, object]) -> FlowProgress:
    since = content["daily_since"]
    symbols = content["symbols"]
    if not isinstance(symbols, dict):
        raise TypeError("symbols must be an object")
    parsed = {}
    for symbol, value in symbols.items():
        _require_symbol(symbol)
        parsed[symbol] = FlowCoverage(
            ranges=tuple(
                (date.fromisoformat(first), date.fromisoformat(last))
                for first, last in value["ranges"]
            ),
            fetched_at=datetime.fromisoformat(value["fetched_at"]),
        )
    if since is not None and not isinstance(since, str):
        raise TypeError("daily_since must be a date text or null")
    return FlowProgress(
        daily_since=None if since is None else date.fromisoformat(since), symbols=parsed
    )


def _last_of_each_key(table: pa.Table) -> pa.Array:
    """종목, 날, 받은 시각 차례인 표에서 (종목, 날)마다 마지막 행이면 참."""
    count = table.num_rows
    if count == 1:
        return pa.array([True])
    symbol = table["symbol"].combine_chunks()
    day = table["day"].combine_chunks()
    differs = pc.or_(
        pc.not_equal(symbol.slice(0, count - 1), symbol.slice(1)),
        pc.not_equal(day.slice(0, count - 1), day.slice(1)),
    )
    return pa.concat_arrays([differs, pa.array([True])])


def _require_symbol(symbol: object) -> None:
    if not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol) is None:
        raise ValueError(f"symbol must be six letters or digits, got {symbol!r}")


def _require_value(value: object, name: str, kind: pa.DataType) -> None:
    if value is None:
        return
    if kind == _DECIMAL:
        if not isinstance(value, Decimal):
            raise TypeError(f"{name} must be Decimal or None, got {type(value).__name__}")
        if not value.is_finite() or abs(value) >= _DECIMAL_LIMIT:
            raise ValueError(f"{name} must be below 10**20, got {value}")
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -8:
            raise ValueError(f"{name} must have at most 8 decimal places, got {value}")
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int or None, got {type(value).__name__}")
    if not -_INT_LIMIT <= value < _INT_LIMIT:
        raise ValueError(f"{name} does not fit int64: {value}")
