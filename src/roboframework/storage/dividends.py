"""배당의 판들과 채우기의 진행. 값이 바뀌어도 앞의 판을 지우지 않는다.

@doc: knowledge/semantic/design/Data.md#17-배당-자료
"""

import bisect
import enum
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware
from roboframework.storage.files import (
    StorageError,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
    write_lock,
)
from roboframework.storage.tables import START_TYPE, read_table

# 기준일에서 이만큼 지난 뒤에도 금액 0, 지급일 없음으로 받으면 배당 없음으로 본다.
# @doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름
UNDECIDED_DAYS = 180

_KIND = "dividend"
_FILE = "dividends.parquet"
_PROGRESS_FILE = "progress.json"
_VERSION = 1
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_KINDS = frozenset({"결산", "분기", "반기", "중간"})
_SHARE_KINDS = frozenset({"보통", "우선"})
_DECIMAL = pa.decimal128(28, 8)
_DECIMAL_LIMIT = Decimal(10) ** 20
_DECIMAL_FIELDS = ("cash_per_share", "cash_rate_percent", "face_value", "stock_rate_percent")
_DATE_FIELDS = ("pay_date", "stock_pay_date", "odd_lot_pay_date")
_SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("name", pa.string(), nullable=False),
        pa.field("record_date", pa.date32(), nullable=False),
        pa.field("kind", pa.string(), nullable=True),
        pa.field("share_kind", pa.string(), nullable=True),
        pa.field("share_kind_text", pa.string(), nullable=False),
        pa.field("cash_per_share", _DECIMAL, nullable=True),
        pa.field("cash_rate_percent", _DECIMAL, nullable=True),
        pa.field("face_value", _DECIMAL, nullable=True),
        pa.field("stock_rate_percent", _DECIMAL, nullable=True),
        pa.field("pay_date", pa.date32(), nullable=True),
        pa.field("stock_pay_date", pa.date32(), nullable=True),
        pa.field("odd_lot_pay_date", pa.date32(), nullable=True),
        pa.field("withdrawn", pa.bool_(), nullable=False),
        pa.field("received_at", START_TYPE, nullable=False),
        pa.field("confirmed_at", START_TYPE, nullable=False),
        pa.field("settled_at", START_TYPE, nullable=True),
    ]
)

type _DividendKey = tuple[str, date, str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class DividendRow:
    """받은 배당 값 하나. 저장소는 공급원의 타입을 모르므로 수집기가 이 행으로 바꿔 넘긴다.

    @doc: knowledge/semantic/design/Data.md#172-판과-열
    """

    symbol: str
    name: str
    record_date: date
    kind: str | None
    share_kind: str | None
    share_kind_text: str
    cash_per_share: Decimal | None
    cash_rate_percent: Decimal | None
    face_value: Decimal | None
    stock_rate_percent: Decimal | None
    pay_date: date | None
    stock_pay_date: date | None
    odd_lot_pay_date: date | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str):
            raise TypeError(f"symbol must be str, got {type(self.symbol).__name__}")
        if _SYMBOL.fullmatch(self.symbol) is None:
            raise ValueError(f"symbol must be six letters or digits, got {self.symbol!r}")
        for name in ("name", "share_kind_text"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be str, got {type(getattr(self, name)).__name__}")
        require_day(self.record_date, "record_date")
        _require_choice(self.kind, _KINDS, "kind")
        _require_choice(self.share_kind, _SHARE_KINDS, "share_kind")
        for name in _DECIMAL_FIELDS:
            _require_amount(getattr(self, name), name)
        for name in _DATE_FIELDS:
            if getattr(self, name) is not None:
                require_day(getattr(self, name), name)

    @property
    def key(self) -> _DividendKey:
        """배당 하나를 가리는 열쇠(종목, 기준일, 종류, 주식 종류의 글)."""
        return (self.symbol, self.record_date, self.kind or "", self.share_kind_text)

    @property
    def amount_missing(self) -> bool:
        """현금 배당이 있는데 주당 금액이 0이나 빈칸인지. 0원이 아니라 금액을 모르는 것이다."""
        return not self.cash_per_share and (
            self.pay_date is not None or bool(self.cash_rate_percent)
        )

    @property
    def undetermined(self) -> bool:
        """금액, 현금배당률, 주식배당률이 모두 0이나 빈칸이고 지급일이 하나도 없는지."""
        return (
            not self.cash_per_share
            and not self.cash_rate_percent
            and not self.stock_rate_percent
            and all(getattr(self, name) is None for name in _DATE_FIELDS)
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class DividendVersion:
    """저장된 판 하나.

    @doc: knowledge/semantic/design/Data.md#172-판과-열
    """

    row: DividendRow
    withdrawn: bool
    received_at: datetime
    confirmed_at: datetime
    settled_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.row, DividendRow):
            raise TypeError(f"row must be DividendRow, got {type(self.row).__name__}")
        if not isinstance(self.withdrawn, bool):
            raise TypeError(f"withdrawn must be bool, got {type(self.withdrawn).__name__}")
        require_aware(self.received_at, "received_at")
        require_aware(self.confirmed_at, "confirmed_at")
        if self.confirmed_at < self.received_at:
            raise ValueError("confirmed_at must not be before received_at")
        if self.settled_at is not None:
            require_aware(self.settled_at, "settled_at")
            if not self.received_at <= self.settled_at <= self.confirmed_at:
                raise ValueError("settled_at must be from received_at to confirmed_at")


class DividendStatus(enum.StrEnum):
    """읽을 때 판마다 붙는 상태. '없음'과 '아직 모름'을 가른다.

    @doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름
    """

    DECLARED = "declared"
    NONE = "none"
    UNKNOWN = "unknown"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredDividend:
    """열쇠 하나의 그 시각의 판과 상태.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    version: DividendVersion
    status: DividendStatus

    @property
    def row(self) -> DividendRow:
        """판의 값."""
        return self.version.row


@dataclass(frozen=True, slots=True, kw_only=True)
class DividendFetch:
    """종목 하나의 기준일 기간을 물어 받은 것.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    symbol: str
    start: date
    end: date
    rows: tuple[DividendRow, ...]
    received_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or _SYMBOL.fullmatch(self.symbol) is None:
            raise ValueError(f"symbol must be six letters or digits, got {self.symbol!r}")
        require_day(self.start, "start")
        require_day(self.end, "end")
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")
        require_aware(self.received_at, "received_at")
        seen: dict[_DividendKey, DividendRow] = {}
        for item in self.rows:
            if not isinstance(item, DividendRow):
                raise TypeError(f"rows must hold DividendRow, got {type(item).__name__}")
            if item.symbol != self.symbol:
                raise ValueError(f"a row of {item.symbol} came for {self.symbol}")
            if not self.start <= item.record_date <= self.end:
                raise ValueError(f"record date {item.record_date} is outside the asked days")
            if seen.setdefault(item.key, item) != item:
                raise ValueError(f"{item.key} came twice with different values")


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordResult:
    """적은 결과.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    added: int = 0
    confirmed: int = 0
    withdrawn: int = 0
    empty_replies: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class DividendProgress:
    """채우기가 종목 하나를 통째로 받은 기간과 시각.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    start: date
    end: date
    fetched_at: datetime

    def __post_init__(self) -> None:
        require_day(self.start, "start")
        require_day(self.end, "end")
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")
        require_aware(self.fetched_at, "fetched_at")


def ex_dividend_date(record_date: date, trading_days: Sequence[date]) -> date | None:
    """기준일이나 그 앞의 마지막 거래일의 앞 거래일. trading_days는 날짜 순서여야 한다.

    @doc: knowledge/semantic/design/Data.md#176-배당락일
    """
    require_day(record_date, "record_date")
    if not trading_days or record_date > trading_days[-1]:
        return None
    settled = bisect.bisect_right(trading_days, record_date) - 1
    if settled < 1:
        return None
    return trading_days[settled - 1]


def dividend_status(version: DividendVersion, as_of: datetime | None = None) -> DividendStatus:
    """판 하나의 상태. as_of를 주면 그 시각까지 받은 것으로만 '없음'을 정한다.

    @doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름
    """
    if version.withdrawn:
        return DividendStatus.WITHDRAWN
    row = version.row
    if not row.undetermined:
        return DividendStatus.DECLARED
    # 나중에 다시 받은 것이 그 앞 시각의 상태를 바꾸지 않게, 180일이 지나 처음 받은 시각으로 본다.
    settled = version.settled_at
    if settled is not None and (as_of is None or settled <= as_of):
        return DividendStatus.NONE
    return DividendStatus.UNKNOWN


def _settled(record_date: date, moment: datetime) -> bool:
    """기준일에서 UNDECIDED_DAYS가 지난 뒤에 받았는지. 받은 날은 시장(한국) 날짜로 센다."""
    day = moment.astimezone(Market.KR.timezone).date()
    return day - record_date >= timedelta(days=UNDECIDED_DAYS)


class DividendStore:
    """배당의 판들을 시장마다 Parquet 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def record(self, market: Market, fetches: Iterable[DividendFetch]) -> RecordResult:
        """받은 것들을 적는다. 같은 값이면 confirmed_at만 늦추고, 다르면 새 판을 더한다."""
        asked = list(fetches)
        for fetch in asked:
            if not isinstance(fetch, DividendFetch):
                raise TypeError(f"fetches must hold DividendFetch, got {type(fetch).__name__}")
        folder = self._folder(market)
        added = confirmed = withdrawn = 0
        empty: list[str] = []
        with write_lock(folder):
            versions = self._read_all(market)
            by_key: dict[_DividendKey, list[DividendVersion]] = {}
            for version in versions:
                by_key.setdefault(version.row.key, []).append(version)
            for fetch in asked:
                moment = fetch.received_at.astimezone(UTC)
                answered = {item.key: item for item in fetch.rows}
                alive = [
                    key
                    for key, items in by_key.items()
                    if key[0] == fetch.symbol
                    and fetch.start <= key[1] <= fetch.end
                    and not items[-1].withdrawn
                ]
                if not answered and alive:
                    empty.append(fetch.symbol)
                    continue
                for key, item in answered.items():
                    items = by_key.setdefault(key, [])
                    last = items[-1] if items else None
                    if last is not None and not last.withdrawn and last.row == item:
                        if moment > last.confirmed_at:
                            settled_at = last.settled_at
                            if settled_at is None and _settled(key[1], moment):
                                settled_at = moment
                            items[-1] = replace(last, confirmed_at=moment, settled_at=settled_at)
                        confirmed += 1
                        continue
                    if last is not None and moment <= last.received_at:
                        raise ValueError(f"{key} was received at {moment}, not after the last")
                    items.append(
                        DividendVersion(
                            row=item,
                            withdrawn=False,
                            received_at=moment,
                            confirmed_at=moment,
                            settled_at=moment if _settled(key[1], moment) else None,
                        )
                    )
                    added += 1
                for key in alive:
                    if key in answered:
                        continue
                    items = by_key[key]
                    if moment <= items[-1].received_at:
                        raise ValueError(f"{key} was received at {moment}, not after the last")
                    items.append(
                        DividendVersion(
                            row=items[-1].row,
                            withdrawn=True,
                            received_at=moment,
                            confirmed_at=moment,
                            settled_at=moment if _settled(key[1], moment) else None,
                        )
                    )
                    withdrawn += 1
            if added or confirmed or withdrawn:
                every = [version for key in sorted(by_key) for version in by_key[key]]
                path = folder / _FILE
                table = _table(every)
                write_atomically(
                    path, lambda temporary: pq.write_table(table, temporary, compression="zstd")
                )
        return RecordResult(
            added=added, confirmed=confirmed, withdrawn=withdrawn, empty_replies=tuple(empty)
        )

    def read(
        self,
        market: Market,
        start: date | None = None,
        end: date | None = None,
        *,
        symbols: Iterable[str] | None = None,
        as_of: datetime | None = None,
    ) -> tuple[StoredDividend, ...]:
        """열쇠마다 그 시각의 판 하나와 상태를 열쇠 차례로 돌려준다."""
        if start is not None:
            require_day(start, "start")
        if end is not None:
            require_day(end, "end")
        moment = None if as_of is None else require_aware(as_of, "as_of").astimezone(UTC)
        wanted = None if symbols is None else frozenset(symbols)
        latest: dict[_DividendKey, DividendVersion] = {}
        for version in self._read_all(market):
            row = version.row
            if wanted is not None and row.symbol not in wanted:
                continue
            if (start is not None and row.record_date < start) or (
                end is not None and row.record_date > end
            ):
                continue
            if moment is not None and version.received_at > moment:
                continue
            latest[row.key] = version
        return tuple(
            StoredDividend(version=version, status=dividend_status(version, moment))
            for _, version in sorted(latest.items())
        )

    def history(self, market: Market, symbol: str) -> tuple[DividendVersion, ...]:
        """한 종목의 모든 판을 열쇠, 받은 시각 차례로."""
        return tuple(version for version in self._read_all(market) if version.row.symbol == symbol)

    def pending(self, market: Market) -> dict[str, date]:
        """다시 받을 종목과 그 가운데 가장 이른 '아직 모름'의 기준일."""
        found: dict[str, date] = {}
        for item in self.read(market):
            if item.status is DividendStatus.UNKNOWN:
                symbol, day = item.row.symbol, item.row.record_date
                found[symbol] = min(day, found.get(symbol, day))
        return dict(sorted(found.items()))

    def _read_all(self, market: Market) -> list[DividendVersion]:
        path = self._folder(market) / _FILE
        if not path.exists():
            return []
        table = read_table(path, _SCHEMA)
        versions: list[DividendVersion] = []
        try:
            for item in table.to_pylist():
                withdrawn = item.pop("withdrawn")
                received_at = item.pop("received_at")
                confirmed_at = item.pop("confirmed_at")
                settled_at = item.pop("settled_at")
                versions.append(
                    DividendVersion(
                        row=DividendRow(**item),
                        withdrawn=withdrawn,
                        received_at=received_at,
                        confirmed_at=confirmed_at,
                        settled_at=settled_at,
                    )
                )
        except (ValueError, TypeError) as error:
            raise StorageError(f"cannot read {path}: {error}") from error
        versions.sort(key=lambda version: (version.row.key, version.received_at))
        return versions

    def _folder(self, market: Market) -> Path:
        return market_folder(self._data_dir, _KIND, market)


class DividendProgressLog:
    """채우기의 진행을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#174-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market) -> dict[str, DividendProgress]:
        """종목마다의 진행."""
        return read_json(self._path(market), _VERSION, _parse_progress, {})

    def put(self, market: Market, records: Mapping[str, DividendProgress]) -> None:
        """종목들의 진행을 더하거나 바꾼다."""
        for symbol, record in records.items():
            if not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol) is None:
                raise ValueError(f"symbol must be six letters or digits, got {symbol!r}")
            if not isinstance(record, DividendProgress):
                raise TypeError(f"records must hold DividendProgress, got {type(record).__name__}")
        folder = market_folder(self._data_dir, _KIND, market)
        with write_lock(folder):
            merged = self.read(market) | dict(records)
            content = {
                symbol: {
                    "start": record.start.isoformat(),
                    "end": record.end.isoformat(),
                    "fetched_at": record.fetched_at.astimezone(UTC).isoformat(),
                }
                for symbol, record in sorted(merged.items())
            }
            write_json(self._path(market), _VERSION, {"symbols": content})

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _KIND, market) / _PROGRESS_FILE


def _parse_progress(content: dict[str, object]) -> dict[str, DividendProgress]:
    symbols = content["symbols"]
    if not isinstance(symbols, dict):
        raise TypeError("symbols must be an object")
    return {
        symbol: DividendProgress(
            start=date.fromisoformat(value["start"]),
            end=date.fromisoformat(value["end"]),
            fetched_at=datetime.fromisoformat(value["fetched_at"]),
        )
        for symbol, value in symbols.items()
    }


def _table(versions: Sequence[DividendVersion]) -> pa.Table:
    columns: dict[str, list[object]] = {field.name: [] for field in _SCHEMA}
    for version in versions:
        row = version.row
        for name in (
            "symbol",
            "name",
            "record_date",
            "kind",
            "share_kind",
            "share_kind_text",
            *_DECIMAL_FIELDS,
            *_DATE_FIELDS,
        ):
            columns[name].append(getattr(row, name))
        columns["withdrawn"].append(version.withdrawn)
        columns["received_at"].append(version.received_at.astimezone(UTC))
        columns["confirmed_at"].append(version.confirmed_at.astimezone(UTC))
        columns["settled_at"].append(
            None if version.settled_at is None else version.settled_at.astimezone(UTC)
        )
    return pa.table(columns, schema=_SCHEMA)


def _require_choice(value: object, choices: frozenset[str], name: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str or None, got {type(value).__name__}")
    if value not in choices:
        raise ValueError(f"{name} must be one of {sorted(choices)}, got {value!r}")


def _require_amount(value: object, name: str) -> None:
    if value is None:
        return
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal or None, got {type(value).__name__}")
    if not value.is_finite() or value < 0 or value >= _DECIMAL_LIMIT:
        raise ValueError(f"{name} must be from 0 to below 10**20, got {value}")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -8:
        raise ValueError(f"{name} must have at most 8 decimal places, got {value}")
