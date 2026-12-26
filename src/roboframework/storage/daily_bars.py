"""시장·연도별 Parquet 파일에 원주가와 수정주가를 따로 두는 일봉 저장소.

@doc: knowledge/semantic/design/Data.md#6-일봉-저장소
"""

import json
import os
import re
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc

if TYPE_CHECKING:
    # numpy는 열로 읽을 때만 쓴다. 패키지를 가져올 때 무거운 패키지를 올리지 않는다.
    import numpy as np

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    Market,
    require_decimal,
    require_text,
)
from roboframework.storage.files import (
    StorageError,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
    write_lock,
)
from roboframework.storage.tables import (
    PRICE_FIELDS,
    PRICE_TYPE,
    START_TYPE,
    drop_symbols,
    read_table,
    value_problem,
    write_table,
)

_RAW_KIND = "daily_raw"
_ADJUSTED_KIND = "daily_adjusted"
_STATE_VERSION = 1
_PROVISIONAL_VERSION = 1
_PROVISIONAL_FILE = "provisional.json"
_SOURCE_NAME = re.compile(r"[a-z0-9_]+")
_SPLIT_RATE_STEP = Decimal("1E-10")
_SPLIT_RATE_LIMIT = Decimal(10) ** 10

_SHARES_LIMIT = 2**63
# @doc: knowledge/semantic/design/Data.md#63-원주가
LISTED_SHARES_FROM_YEAR = 2020

_BAR_FIELDS = [
    pa.field("symbol", pa.string(), nullable=False),
    pa.field("asset_class", pa.string(), nullable=False),
    pa.field("start", START_TYPE, nullable=False),
    *(pa.field(name, PRICE_TYPE) for name in PRICE_FIELDS),
    pa.field("volume", pa.int64()),
]
_RAW_SCHEMA = pa.schema([*_BAR_FIELDS, pa.field("listed_shares", pa.int64(), nullable=False)])
# 2020년 앞의 상장주식수는 받을 곳이 없어 비운다.
_RAW_BACKFILL_SCHEMA = pa.schema([*_BAR_FIELDS, pa.field("listed_shares", pa.int64())])
_ADJUSTED_SCHEMA = pa.schema(
    [
        *_BAR_FIELDS,
        pa.field("ex_code", pa.string()),
        pa.field("split_rate", pa.decimal128(20, 10)),
    ]
)


class DailyBarError(ValueError):
    """저장할 수 없는 일봉이다.

    @doc: knowledge/semantic/design/Data.md#62-저장할-수-있는-값
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class AdjustedDay:
    """한 종목의 하루치 수정주가와 락 구분, 분할 비율.

    @doc: knowledge/semantic/design/Data.md#64-수정주가
    """

    day: date
    bar: Bar | None = None
    ex_code: str | None = None
    split_rate: Decimal | None = None

    def __post_init__(self) -> None:
        require_day(self.day, "day")
        if self.bar is not None and not isinstance(self.bar, Bar):
            raise TypeError(f"bar must be Bar, got {type(self.bar).__name__}")
        if self.ex_code is not None:
            require_text(self.ex_code, "ex_code")
        if self.split_rate is not None and require_decimal(self.split_rate, "split_rate") <= 0:
            raise ValueError(f"split_rate must be positive, got {self.split_rate}")


def check_adjusted_days(instrument: Instrument, days: Iterable[AdjustedDay]) -> None:
    """한 종목의 수정주가를 값의 변화 없이 저장할 수 있는지 검사한다.

    @doc: knowledge/semantic/design/Data.md#64-수정주가
    """
    previous: date | None = None
    for item in days:
        if previous is not None and item.day <= previous:
            raise DailyBarError(f"{instrument.symbol}: {item.day} is not after {previous}")
        previous = item.day
        _check_bar(instrument, item.day, item.bar)
        rate = item.split_rate
        if rate is not None and (rate >= _SPLIT_RATE_LIMIT or rate % _SPLIT_RATE_STEP != 0):
            raise DailyBarError(
                f"{instrument.symbol} on {item.day}: split_rate {rate} does not fit decimal(20, 10)"
            )


class RawDailyBarStore:
    """날짜 하나의 전종목을 단위로 원주가 일봉을 쓰고 읽는다.

    @doc: knowledge/semantic/design/Data.md#63-원주가
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def replace_day(
        self,
        market: Market,
        day: date,
        bars: Iterable[Bar],
        untraded: Iterable[Instrument] = (),
        *,
        listed_shares: Mapping[Instrument, int],
        provisional_source: str | None = None,
    ) -> None:
        """그날의 행을 모두 준 것으로 바꾼다. provisional_source를 주면 그날을 임시로 적는다."""
        folder = self._folder(market)
        path = _year_path(folder, require_day(day, "day").year)
        if provisional_source is not None and (
            not isinstance(provisional_source, str)
            or _SOURCE_NAME.fullmatch(provisional_source) is None
        ):
            raise ValueError(
                "provisional_source must be lowercase letters, digits and underscores, "
                f"got {provisional_source!r}"
            )
        entries: list[tuple[Instrument, Bar | None]] = [(bar.instrument, bar) for bar in bars]
        entries += [(instrument, None) for instrument in untraded]
        if not entries:
            raise DailyBarError(f"{day} has no instruments")
        _check_instruments(market, [instrument for instrument, _ in entries])
        for instrument, bar in entries:
            _check_bar(instrument, day, bar)
        _check_listed_shares(day, {instrument for instrument, _ in entries}, listed_shares)
        table = pa.Table.from_pylist(
            [
                {**_bar_row(instrument, day, bar), "listed_shares": listed_shares[instrument]}
                for instrument, bar in entries
            ],
            schema=_raw_schema(day.year),
        )
        with write_lock(folder):
            provisional = _read_provisional(folder)
            midnight = pa.scalar(_midnight(market, day), START_TYPE)
            stored = read_table(path, _raw_schema(day.year)) if path.exists() else None
            if provisional_source is not None:
                is_stored = stored is not None and pc.any(pc.equal(stored["start"], midnight)).as_py()
                if is_stored and day not in provisional:
                    raise DailyBarError(f"{day} has final values, they are not replaced provisionally")
                # 표시를 먼저 적어, 멈춰도 임시 값이 확정으로 남지 않게 한다.
                _write_provisional(folder, {**provisional, day: provisional_source})
            if stored is not None:
                table = pa.concat_tables([stored.filter(pc.not_equal(stored["start"], midnight)), table])
            write_table(path, table)
            if provisional_source is None and day in provisional:
                # 확정 값을 쓴 뒤에 지워, 멈춰도 확정 값이 임시로만 남는다.
                _write_provisional(folder, {key: v for key, v in provisional.items() if key != day})

    def stored_days(self, market: Market, start: date, end: date) -> frozenset[date]:
        """start부터 end까지 저장된 날을 돌려준다."""
        days: set[date] = set()
        for _, table in _read_years(
            self._folder(market), _raw_schema, market, start, end, None, ["start"]
        ):
            starts = pc.unique(table["start"]).to_pylist()
            days.update(item.astimezone(market.timezone).date() for item in starts)
        return frozenset(days)

    def provisional_days(self, market: Market, start: date, end: date) -> dict[date, str]:
        """start부터 end까지의 임시 날과 그 공급원 이름을 날짜 순서로 돌려준다."""
        if require_day(start, "start") > require_day(end, "end"):
            raise ValueError(f"start {start} must not be after end {end}")
        days = _read_provisional(self._folder(market))
        return {day: days[day] for day in sorted(days) if start <= day <= end}

    def read_bars(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, tuple[Bar, ...]]:
        """start부터 end까지의 봉을 종목별로 날짜 순서로 돌려준다."""
        return _group(
            (instrument, bar)
            for instrument, _, bar, _ in self._rows(market, start, end, symbols)
            if bar is not None
        )

    def read_untraded(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, tuple[date, ...]]:
        """start부터 end까지 거래가 없던 날을 종목별로 돌려준다."""
        return _group(
            (instrument, day)
            for instrument, day, bar, _ in self._rows(market, start, end, symbols, with_bars=False)
            if bar is None
        )

    def read_listed_shares(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, dict[date, int]]:
        """start부터 end까지의 상장주식수를 종목별로 날짜 순서로 돌려준다."""
        shares = _group(
            (instrument, (day, row["listed_shares"]))
            for instrument, day, _, row in self._rows(
                market, start, end, symbols, extra=("listed_shares",), with_bars=False
            )
            if row["listed_shares"] is not None
        )
        return {instrument: dict(items) for instrument, items in shares.items()}

    def listed_ranges(
        self, market: Market, start: date | None = None
    ) -> dict[Instrument, tuple[date, date]]:
        """종목별로 저장된 첫날과 마지막 날을 돌려준다. start를 주면 그날부터의 행만 센다."""
        if start is None:
            return _day_ranges(self._folder(market), _raw_schema, market)
        first = pa.scalar(_midnight(market, require_day(start, "start")), START_TYPE)
        return _day_ranges(
            self._folder(market), _raw_schema, market, pc.field("start") >= first, start.year
        )

    def update_backfill(
        self, market: Market, days: Mapping[Instrument, Mapping[date, Bar | None]]
    ) -> None:
        """2020년 앞의 준 종목의 준 날만 바꾼다. 상장주식수는 비운다. None은 거래가 없던 날이다."""
        _check_instruments(market, list(days))
        rows: dict[int, list[dict[str, object]]] = {}
        for instrument, instrument_days in days.items():
            if not instrument_days:
                raise DailyBarError(f"{instrument.symbol} has no days")
            for day in sorted(instrument_days):
                if require_day(day, "day").year >= LISTED_SHARES_FROM_YEAR:
                    raise DailyBarError(
                        f"{instrument.symbol}: {day} is not before {LISTED_SHARES_FROM_YEAR}"
                    )
                bar = instrument_days[day]
                _check_bar(instrument, day, bar)
                row = {**_bar_row(instrument, day, bar), "listed_shares": None}
                rows.setdefault(day.year, []).append(row)
        folder = self._folder(market)
        tables = {
            year: pa.Table.from_pylist(year_rows, schema=_RAW_BACKFILL_SCHEMA)
            for year, year_rows in rows.items()
        }
        with write_lock(folder):
            _merge_years(folder, tables, _raw_schema)

    def merge_backfill(
        self, market: Market, source: "RawDailyBarStore", exclude: Iterable[str] = ()
    ) -> tuple[int, ...]:
        """source의 LISTED_SHARES_FROM_YEAR 앞 해 파일의 행을 exclude의 종목만 빼고 가져와 더한다."""
        source_folder = source._folder(market)
        skipped = sorted(set(exclude))
        tables = {
            year: read_table(_year_path(source_folder, year), _RAW_BACKFILL_SCHEMA)
            for year in sorted(_stored_years(source_folder))
            if year < LISTED_SHARES_FROM_YEAR
        }
        if skipped:
            drop = pc.field("symbol").isin(skipped)
            tables = {year: table.filter(~drop) for year, table in tables.items()}
            tables = {year: table for year, table in tables.items() if table.num_rows}
        with write_lock(self._folder(market)):
            _merge_years(self._folder(market), tables, _raw_schema)
        return tuple(sorted(tables))

    def drop_backfill(self, market: Market, symbols: Iterable[str]) -> tuple[int, ...]:
        """LISTED_SHARES_FROM_YEAR 앞 해 파일에서 symbols의 행을 지우고 바뀐 해를 돌려준다."""
        folder = self._folder(market)
        with write_lock(folder):
            return _drop_years(folder, symbols, _raw_schema)

    def read_bar_columns(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> "BarColumns":
        """read_bars와 같은 값을 봉을 만들지 않고 열 그대로 돌려준다."""
        return _bar_columns(
            _read_decoded(self._folder(market), _raw_schema, market, start, end, symbols)
        )

    def _rows(
        self,
        market: Market,
        start: date,
        end: date,
        symbols: Iterable[str] | None,
        extra: Sequence[str] = (),
        with_bars: bool = True,
    ) -> Iterator["_Row"]:
        return _read_rows(
            self._folder(market), _raw_schema, market, start, end, symbols, extra, with_bars
        )

    def _folder(self, market: Market) -> Path:
        return market_folder(self._data_dir, _RAW_KIND, market)


class AdjustedDailyBarStore:
    """종목 하나의 기간을 단위로 수정주가 일봉을 쓰고 읽는다.

    @doc: knowledge/semantic/design/Data.md#64-수정주가
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def replace(self, market: Market, days: Mapping[Instrument, Sequence[AdjustedDay]]) -> None:
        """준 종목의 전체 기간을 바꾼다. 다른 연도에 있던 옛 값도 지운다."""
        folder = self._folder(market)
        new_years = _adjusted_tables(market, days)
        if not days:
            return
        symbols = {instrument.symbol for instrument in days}
        with write_lock(folder):
            state = _read_state(folder)
            generation = state.generation + 1
            _write_state(folder, _State(generation, state.incomplete | symbols))
            for year in sorted(new_years.keys() | _stored_years(folder)):
                self._rewrite_year(folder, year, symbols, new_years.get(year))
            _write_state(folder, _State(generation, state.incomplete - symbols))

    def update(self, market: Market, days: Mapping[Instrument, Sequence[AdjustedDay]]) -> None:
        """준 종목의 준 날만 바꾼다. 저장된 값과 수정 기준이 같아야 한다."""
        folder = self._folder(market)
        tables = _adjusted_tables(market, days)
        with write_lock(folder):
            _merge_years(folder, tables, _adjusted_schema)

    def update_matching(
        self,
        market: Market,
        days: Mapping[Instrument, Sequence[AdjustedDay]],
        expected: Mapping[Instrument, AdjustedDay],
    ) -> frozenset[Instrument]:
        """update와 같되, 잠금 안에서 expected의 날의 봉이 저장된 봉과 다른 종목은 쓰지 않는다.

        expected에 없는 종목은 견주지 않고 쓴다. 쓰지 않은 종목을 돌려준다.
        """
        folder = self._folder(market)
        _adjusted_tables(market, days)
        with write_lock(folder):
            skipped = frozenset(
                instrument
                for instrument, item in expected.items()
                if instrument in days
                and _bar_of(self._stored_day(folder, market, instrument, item.day)) != item.bar
            )
            kept = {key: value for key, value in days.items() if key not in skipped}
            _merge_years(folder, _adjusted_tables(market, kept), _adjusted_schema)
        return skipped

    def merge_backfill(
        self,
        market: Market,
        source: "AdjustedDailyBarStore",
        symbols: Iterable[str],
        basis: tuple[date, date],
    ) -> tuple[tuple[int, ...], tuple[str, ...]]:
        """source의 LISTED_SHARES_FROM_YEAR 앞 해 파일에서 symbols의 행을 가져와 더한다.

        잠금 안에서 basis 기간의 봉을 두 폴더에서 견주어, 수정 기준이 같은 종목만 쓴다.
        합친 해와, 기준이 달라 쓰지 않은 종목을 돌려준다.
        """
        wanted = sorted(set(symbols))
        if not wanted:
            return (), ()
        source_folder = source._folder(market)
        start, end = basis
        ours = _basis_bars(source.read_days(market, start, end, wanted))
        tables: dict[int, pa.Table] = {}
        for year in sorted(_stored_years(source_folder)):
            if year >= LISTED_SHARES_FROM_YEAR:
                continue
            tables[year] = read_table(
                _year_path(source_folder, year),
                _ADJUSTED_SCHEMA,
                filters=pc.field("symbol").isin(wanted),
            )
        folder = self._folder(market)
        with write_lock(folder):
            # 견주기와 쓰기를 한 잠금 안에서 해, 그 사이에 수집기의 replace가 끼지 못하게 한다.
            theirs = _basis_bars(self.read_days(market, start, end, wanted))
            mismatched = tuple(
                symbol
                for symbol in wanted
                if not _same_basis(ours.get(symbol, {}), theirs.get(symbol, {}))
            )
            if mismatched:
                drop = pc.field("symbol").isin(list(mismatched))
                tables = {year: table.filter(~drop) for year, table in tables.items()}
            tables = {year: table for year, table in tables.items() if table.num_rows}
            _merge_years(folder, tables, _adjusted_schema)
        return tuple(sorted(tables)), mismatched

    def basis_differences(
        self,
        market: Market,
        source: "AdjustedDailyBarStore",
        symbols: Iterable[str],
        basis: tuple[date, date],
    ) -> tuple[str, ...]:
        """쓰지 않고 merge_backfill과 같은 견주기만 해 수정 기준이 다른 종목을 돌려준다."""
        wanted = sorted(set(symbols))
        if not wanted:
            return ()
        start, end = basis
        ours = _basis_bars(source.read_days(market, start, end, wanted))
        theirs = _basis_bars(self.read_days(market, start, end, wanted))
        return tuple(
            symbol
            for symbol in wanted
            if not _same_basis(ours.get(symbol, {}), theirs.get(symbol, {}))
        )

    def drop_backfill(self, market: Market, symbols: Iterable[str]) -> tuple[int, ...]:
        """LISTED_SHARES_FROM_YEAR 앞 해 파일에서 symbols의 행을 지우고 바뀐 해를 돌려준다."""
        folder = self._folder(market)
        with write_lock(folder):
            return _drop_years(folder, symbols, _adjusted_schema)

    def _stored_day(
        self, folder: Path, market: Market, instrument: Instrument, day: date
    ) -> AdjustedDay | None:
        for found, stored_day, bar, row in _read_rows(
            folder, _adjusted_schema, market, day, day, [instrument.symbol], _ADJUSTED_EXTRA
        ):
            if found == instrument and stored_day == day:
                return AdjustedDay(
                    day=day, bar=bar, ex_code=row["ex_code"], split_rate=row["split_rate"]
                )
        return None

    def last_days(self, market: Market) -> dict[Instrument, tuple[date, date | None]]:
        """종목별로 저장된 마지막 날과 거래가 있던 마지막 날을 돌려준다."""
        folder = self._folder(market)
        traded = _day_ranges(folder, _adjusted_schema, market, pc.field("volume").is_valid())
        return {
            instrument: (last, traded[instrument][1] if instrument in traded else None)
            for instrument, (_, last) in _day_ranges(folder, _adjusted_schema, market).items()
        }

    def first_days(self, market: Market) -> dict[Instrument, date]:
        """종목별로 저장된 첫날을 돌려준다."""
        ranges = _day_ranges(self._folder(market), _adjusted_schema, market)
        return {instrument: first for instrument, (first, _) in ranges.items()}

    def incomplete_symbols(self, market: Market) -> frozenset[str]:
        """바꿔 쓰다가 멈춰 전체 기간을 다시 받아야 하는 종목 코드를 돌려준다."""
        return _read_state(self._folder(market)).incomplete

    def read_days(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, tuple[AdjustedDay, ...]]:
        """start부터 end까지의 하루치 값을 종목별로 날짜 순서로 돌려준다."""
        return _group(
            (
                instrument,
                AdjustedDay(day=day, bar=bar, ex_code=row["ex_code"], split_rate=row["split_rate"]),
            )
            for instrument, day, bar, row in self._rows(
                market, start, end, symbols, _ADJUSTED_EXTRA
            )
        )

    def read_bars(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> dict[Instrument, tuple[Bar, ...]]:
        """start부터 end까지의 봉을 종목별로 날짜 순서로 돌려준다."""
        return _group(
            (instrument, bar)
            for instrument, _, bar, _ in self._rows(market, start, end, symbols)
            if bar is not None
        )

    def read_bar_columns(
        self, market: Market, start: date, end: date, symbols: Iterable[str] | None = None
    ) -> "BarColumns":
        """read_bars와 같은 값을 봉을 만들지 않고 열 그대로 돌려준다."""
        return self._guarded(
            market,
            symbols,
            lambda folder, wanted: _bar_columns(
                _read_decoded(folder, _adjusted_schema, market, start, end, wanted)
            ),
        )

    def _rows(
        self,
        market: Market,
        start: date,
        end: date,
        symbols: Iterable[str] | None,
        extra: Sequence[str] = (),
    ) -> list["_Row"]:
        return self._guarded(
            market,
            symbols,
            lambda folder, wanted: list(
                _read_rows(folder, _adjusted_schema, market, start, end, wanted, extra)
            ),
        )

    def _guarded[T](
        self,
        market: Market,
        symbols: Iterable[str] | None,
        read: Callable[[Path, frozenset[str] | None], T],
    ) -> T:
        """바꿔 쓰다 멈춘 종목과 읽는 사이의 바꿔 쓰기를 막고 읽는다(6.5)."""
        folder = self._folder(market)
        wanted = None if symbols is None else frozenset(symbols)
        before = _read_state(folder)
        mixed = before.incomplete if wanted is None else before.incomplete & wanted
        if mixed:
            raise StorageError(f"{folder}: replace again, it was interrupted for {sorted(mixed)}")
        result = read(folder, wanted)
        if _read_state(folder).generation != before.generation:
            raise StorageError(f"{folder} was replaced while reading, read again")
        return result

    def _rewrite_year(
        self, folder: Path, year: int, symbols: set[str], table: pa.Table | None
    ) -> None:
        path = _year_path(folder, year)
        if path.exists():
            stored = read_table(path, _ADJUSTED_SCHEMA)
            kept = drop_symbols(stored, symbols)
            if table is None and kept.num_rows == stored.num_rows:
                return
            table = kept if table is None else pa.concat_tables([kept, table])
        if table is not None:
            write_table(path, table)

    def _folder(self, market: Market) -> Path:
        return market_folder(self._data_dir, _ADJUSTED_KIND, market)


_Row = tuple[Instrument, date, Bar | None, dict[str, object]]
_ADJUSTED_EXTRA = ("ex_code", "split_rate")


@dataclass(frozen=True, slots=True)
class _State:
    """수정주가 쓰기 상태."""

    generation: int = 0
    incomplete: frozenset[str] = frozenset()


def _read_state(folder: Path) -> _State:
    path = folder / "state.json"
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["version"] != _STATE_VERSION:
            raise ValueError(f"unknown version {content['version']}")
        return _State(int(content["generation"]), frozenset(content["incomplete"]))
    except FileNotFoundError:
        return _State()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def _write_state(folder: Path, state: _State) -> None:
    text = json.dumps(
        {
            "version": _STATE_VERSION,
            "generation": state.generation,
            "incomplete": sorted(state.incomplete),
        }
    )
    write_atomically(
        folder / "state.json", lambda temporary: temporary.write_text(text, encoding="utf-8")
    )


def _read_provisional(folder: Path) -> dict[date, str]:
    return read_json(folder / _PROVISIONAL_FILE, _PROVISIONAL_VERSION, _parse_provisional, {})


def _parse_provisional(content: dict[str, object]) -> dict[date, str]:
    days: dict[date, str] = {}
    for key, source in dict(content["days"]).items():
        if not isinstance(source, str) or _SOURCE_NAME.fullmatch(source) is None:
            raise ValueError(f"invalid source {source!r} on {key}")
        days[date.fromisoformat(key)] = source
    return days


def _write_provisional(folder: Path, days: Mapping[date, str]) -> None:
    content = {day.isoformat(): days[day] for day in sorted(days)}
    write_json(folder / _PROVISIONAL_FILE, _PROVISIONAL_VERSION, {"days": content})


def _basis_bars(
    days: Mapping[Instrument, Sequence[AdjustedDay]],
) -> dict[str, dict[date, Bar]]:
    return {
        instrument.symbol: {item.day: item.bar for item in items if item.bar is not None}
        for instrument, items in days.items()
    }


def _same_basis(ours: Mapping[date, Bar], theirs: Mapping[date, Bar]) -> bool:
    """두 폴더의 같은 기간 봉으로 수정 기준이 같은지 본다."""
    if not ours and not theirs:
        # 그 기간 앞에 폐지되어 견줄 값이 없다.
        return True
    common = ours.keys() & theirs.keys()
    return bool(common) and all(ours[day] == theirs[day] for day in common)


def _bar_of(item: AdjustedDay | None) -> Bar | None:
    return None if item is None else item.bar


def _merge_years(
    folder: Path, tables: Mapping[int, pa.Table], schema: Callable[[int], pa.Schema]
) -> None:
    """해마다 표의 (종목, 시각) 행을 바꾸거나 더한다. 잠금은 부르는 쪽이 잡는다."""
    for year, table in sorted(tables.items()):
        year_schema = schema(year)
        path = _year_path(folder, year)
        table = table.cast(year_schema)
        if path.exists():
            stored = read_table(path, year_schema)
            keys = table.select(["symbol", "start"])
            kept = stored.join(keys, ["symbol", "start"], join_type="left anti")
            table = pa.concat_tables([kept.cast(year_schema), table])
        write_table(path, table)


def _drop_years(
    folder: Path, symbols: Iterable[str], schema: Callable[[int], pa.Schema]
) -> tuple[int, ...]:
    """LISTED_SHARES_FROM_YEAR 앞 해 파일에서 symbols의 행을 지운다. 잠금은 부르는 쪽이 잡는다."""
    dropped = sorted(set(symbols))
    if not dropped:
        return ()
    changed = []
    for year in sorted(_stored_years(folder)):
        if year >= LISTED_SHARES_FROM_YEAR:
            continue
        path = _year_path(folder, year)
        stored = read_table(path, schema(year))
        kept = stored.filter(~pc.field("symbol").isin(dropped))
        if kept.num_rows != stored.num_rows:
            write_table(path, kept)
            changed.append(year)
    return tuple(changed)


def _raw_schema(year: int) -> pa.Schema:
    return _RAW_BACKFILL_SCHEMA if year < LISTED_SHARES_FROM_YEAR else _RAW_SCHEMA


def _adjusted_schema(_: int) -> pa.Schema:
    return _ADJUSTED_SCHEMA


def _year_path(folder: Path, year: int) -> Path:
    return folder / f"{year:04d}.parquet"


def _stored_years(folder: Path) -> set[int]:
    return {int(path.stem) for path in folder.glob("[0-9][0-9][0-9][0-9].parquet")}


def _midnight(market: Market, day: date) -> datetime:
    return datetime.combine(day, time(), market.timezone)


def _check_instruments(market: Market, instruments: Sequence[Instrument]) -> None:
    symbols: set[str] = set()
    for instrument in instruments:
        if instrument.market is not market or instrument.asset_class.is_derivative:
            raise DailyBarError(f"{instrument.symbol} is not a {market} stock or ETF")
        if instrument.symbol in symbols:
            raise DailyBarError(f"{instrument.symbol} is given twice")
        symbols.add(instrument.symbol)


def _check_listed_shares(
    day: date, instruments: set[Instrument], listed_shares: Mapping[Instrument, int]
) -> None:
    mismatched = sorted(item.symbol for item in instruments ^ listed_shares.keys())
    if mismatched:
        raise DailyBarError(f"{day}: listed_shares does not match the instruments: {mismatched}")
    for instrument, shares in listed_shares.items():
        if not isinstance(shares, int) or isinstance(shares, bool):
            raise TypeError(f"listed_shares must be int, got {type(shares).__name__}")
        if not 0 < shares < _SHARES_LIMIT:
            raise DailyBarError(f"{instrument.symbol} on {day}: listed_shares is {shares}")


def _check_bar(instrument: Instrument, day: date, bar: Bar | None) -> None:
    if bar is None:
        return
    where = f"{instrument.symbol} on {day}"
    if bar.instrument != instrument or bar.interval is not BarInterval.DAY:
        raise DailyBarError(f"{where}: not a daily bar of the instrument")
    if bar.start.astimezone(instrument.market.timezone).date() != day:
        raise DailyBarError(f"{where}: bar starts at {bar.start}")
    problem = value_problem(bar)
    if problem is not None:
        raise DailyBarError(f"{where}: {problem}")


def _bar_row(instrument: Instrument, day: date, bar: Bar | None) -> dict[str, object]:
    return {
        "symbol": instrument.symbol,
        "asset_class": instrument.asset_class.value,
        "start": _midnight(instrument.market, day),
        **{name: None if bar is None else getattr(bar, name) for name in PRICE_FIELDS},
        "volume": None if bar is None else int(bar.volume),
    }


def _adjusted_tables(
    market: Market, days: Mapping[Instrument, Sequence[AdjustedDay]]
) -> dict[int, pa.Table]:
    """모두 검사한 뒤 연도별 표로 나눈다."""
    _check_instruments(market, list(days))
    rows: dict[int, list[dict[str, object]]] = {}
    for instrument, instrument_days in days.items():
        if not instrument_days:
            raise DailyBarError(f"{instrument.symbol} has no days")
        check_adjusted_days(instrument, instrument_days)
        for item in instrument_days:
            row = _bar_row(instrument, item.day, item.bar)
            rows.setdefault(item.day.year, []).append(
                {**row, "ex_code": item.ex_code, "split_rate": item.split_rate}
            )
    return {
        year: pa.Table.from_pylist(year_rows, schema=_ADJUSTED_SCHEMA)
        for year, year_rows in rows.items()
    }


def _read_years(
    folder: Path,
    schema: Callable[[int], pa.Schema],
    market: Market,
    start: date,
    end: date,
    symbols: Iterable[str] | None,
    columns: list[str] | None = None,
) -> Iterator[tuple[Path, pa.Table]]:
    if require_day(start, "start") > require_day(end, "end"):
        raise ValueError(f"start {start} must not be after end {end}")
    wanted = None if symbols is None else sorted(set(symbols))
    if wanted == []:
        return
    first = pa.scalar(_midnight(market, start), START_TYPE)
    after = pa.scalar(_midnight(market, end + timedelta(days=1)), START_TYPE)
    filters = (pc.field("start") >= first) & (pc.field("start") < after)
    if wanted is not None:
        filters &= pc.field("symbol").isin(wanted)
    for year in sorted(_stored_years(folder)):
        if start.year <= year <= end.year:
            path = _year_path(folder, year)
            if start <= date(year, 1, 1) and date(year, 12, 31) <= end:
                # 한 해를 다 읽으면 거르기를 파일에 맡기고, 그 폴더의 풀어 둔 해를 놓는다.
                _forget_year(folder)
                yield path, read_table(path, schema(year), columns=columns, filters=filters)
                continue
            table = _cached_year(folder, path, schema(year)).filter(filters)
            yield path, table if columns is None else table.select(columns)


# 해의 일부만 읽을 때(달마다, 날마다) 같은 해 파일을 거듭 풀지 않으려고 폴더마다 마지막에
# 푼 해 하나를 둔다. 파일이 바뀌면(바꿔치기 쓰기로 inode, 크기, 시각이 바뀜) 다시 푼다.
_YEAR_CACHE: dict[Path, tuple[Path, tuple[int, int, int], pa.Table]] = {}
_YEAR_CACHE_LOCK = threading.Lock()


def _file_key(path: Path) -> tuple[int, int, int]:
    try:
        status = path.stat()
    except OSError as error:
        raise StorageError(f"cannot read {path}: {error}") from error
    return status.st_ino, status.st_size, status.st_mtime_ns


def _cached_year(folder: Path, path: Path, schema: pa.Schema) -> pa.Table:
    """해 파일 하나를 거르지 않고 풀어 돌려준다. 폴더마다 마지막 하나를 둔다."""
    key = _file_key(path)
    with _YEAR_CACHE_LOCK:
        held = _YEAR_CACHE.get(folder)
        if held is not None and held[0] == path and held[1] == key:
            return held[2]
        # 새 해를 풀기 전에 놓아, 두 해를 함께 들고 있지 않는다.
        _YEAR_CACHE.pop(folder, None)
    table = read_table(path, schema)
    if _file_key(path) == key:
        with _YEAR_CACHE_LOCK:
            _YEAR_CACHE[folder] = (path, key, table)
    return table


def _forget_year(folder: Path) -> None:
    with _YEAR_CACHE_LOCK:
        _YEAR_CACHE.pop(folder, None)


def clear_read_cache() -> None:
    """풀어 둔 해 파일을 모두 놓는다. 메모리를 바로 돌려받고 싶을 때 부른다.

    @doc: knowledge/semantic/design/Data.md#182-빠르게-한-것
    """
    with _YEAR_CACHE_LOCK:
        _YEAR_CACHE.clear()


def _day_ranges(
    folder: Path,
    schema: Callable[[int], pa.Schema],
    market: Market,
    filters: pc.Expression | None = None,
    first_year: int | None = None,
) -> dict[Instrument, tuple[date, date]]:
    """종목별 첫날과 마지막 날. 전체 기간이 수백만 줄이라 행을 파이썬 값으로 바꾸지 않는다."""
    ranges: dict[Instrument, tuple[date, date]] = {}
    for year in sorted(_stored_years(folder)):
        if first_year is not None and year < first_year:
            continue
        path = _year_path(folder, year)
        table = read_table(
            path, schema(year), columns=["symbol", "asset_class", "start"], filters=filters
        )
        days = table.group_by(["symbol", "asset_class"]).aggregate(
            [("start", "min"), ("start", "max")]
        )
        for row in days.to_pylist():
            try:
                instrument = Instrument(
                    market=market,
                    symbol=row["symbol"],
                    asset_class=AssetClass(row["asset_class"]),
                )
            except (TypeError, ValueError) as error:
                raise StorageError(f"{path} has an invalid row: {error}") from error
            first = row["start_min"].astimezone(market.timezone).date()
            last = row["start_max"].astimezone(market.timezone).date()
            ranges[instrument] = (ranges.get(instrument, (first, last))[0], last)
    return ranges


# 가격 열 decimal(18, 4)의 정수 배율. 열로 읽기는 가격을 이 배율의 정수로 준다.
# @doc: knowledge/semantic/design/Data.md#183-열로-읽기
PRICE_SCALE = 10_000
_PRICE_EXPONENT = -4
_VALUE_FIELDS = (*PRICE_FIELDS, "volume")


@dataclass(frozen=True, slots=True)
class _YearRows:
    """연도 파일 하나에서 거른 행들. 열 전체로 검사를 마친 것이다."""

    path: Path
    table: pa.Table
    instruments: list[Instrument]
    codes: list[int]
    starts: list[datetime]
    days: list[date]
    start_codes: list[int]
    traded: "np.ndarray"

    def bars(self) -> list[Bar | None]:
        """행마다의 봉. 거래가 없던 행은 None이다."""
        import numpy as np

        result: list[Bar | None] = [None] * self.table.num_rows
        rows = np.flatnonzero(self.traded).tolist()
        if not rows:
            return result
        chosen = self.table.take(pa.array(rows, pa.int64()))
        prices = [chosen.column(name).to_pylist() for name in PRICE_FIELDS]
        volumes = chosen.column("volume").to_pylist()
        instruments, codes, starts, start_codes = (
            self.instruments,
            self.codes,
            self.starts,
            self.start_codes,
        )
        for position, row in enumerate(rows):
            result[row] = _new_bar(
                instruments[codes[row]],
                starts[start_codes[row]],
                prices[0][position],
                prices[1][position],
                prices[2][position],
                prices[3][position],
                Decimal(volumes[position]),
            )
        return result


def _new_bar(
    instrument: Instrument,
    start: datetime,
    open_: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    volume: Decimal,
) -> Bar:
    """검사를 마친 값으로 봉을 만든다. Bar의 검사는 _decode가 열 전체로 똑같이 했다."""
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


def _read_decoded(
    folder: Path,
    schema: Callable[[int], pa.Schema],
    market: Market,
    start: date,
    end: date,
    symbols: Iterable[str] | None,
) -> Iterator[_YearRows]:
    """연도 파일마다 거른 행을 열 전체로 검사해 연도, 종목, 날짜 순서로 돌려준다."""
    known: dict[str, Instrument] = {}
    for path, table in _read_years(folder, schema, market, start, end, symbols):
        yield _decode(path, table, market, known)


def _decode(path: Path, table: pa.Table, market: Market, known: dict[str, Instrument]) -> _YearRows:
    """Bar와 Instrument가 행마다 하던 검사를 열 전체로 한다. 어기면 StorageError다."""
    import numpy as np

    count = table.num_rows
    nulls = [table.column(name).is_null().to_numpy(zero_copy_only=False) for name in _VALUE_FIELDS]
    empty = np.logical_and.reduce(nulls) if count else np.zeros(0, dtype=bool)
    partial = np.logical_or.reduce(nulls) & ~empty if count else empty
    if partial.any():
        row = int(np.flatnonzero(partial)[0])
        raise StorageError(f"{path} has an invalid row {row}: prices and volume are partly empty")
    traded = ~empty
    keys = pc.binary_join_element_wise(table.column("symbol"), table.column("asset_class"), "\x00")
    encoded = keys.combine_chunks().dictionary_encode() if count else None
    instruments: list[Instrument] = []
    codes: list[int] = []
    if encoded is not None:
        for key in encoded.dictionary.to_pylist():
            if key not in known:
                symbol, _, asset_class = key.partition("\x00")
                try:
                    known[key] = Instrument(
                        market=market, symbol=symbol, asset_class=AssetClass(asset_class)
                    )
                except (TypeError, ValueError) as error:
                    raise StorageError(f"{path} has an invalid row: {error}") from error
            instruments.append(known[key])
        codes = encoded.indices.to_pylist()
    starts_column = table.column("start").combine_chunks() if count else None
    unique = pc.unique(starts_column) if starts_column is not None else None
    starts = (
        [item.astimezone(market.timezone) for item in unique.to_pylist()]
        if unique is not None
        else []
    )
    start_codes = (
        pc.index_in(starts_column, value_set=unique).to_pylist() if unique is not None else []
    )
    if traded.any():
        chosen = table.filter(pa.array(traded))
        _check_values(path, chosen)
        used = set(pc.unique(pc.index_in(chosen.column("start"), value_set=unique)).to_pylist())
        for index in used:
            if starts[index].time() != time(0):
                raise StorageError(
                    f"{path} has an invalid row: daily bar must start at midnight in the market "
                    "time zone"
                )
    return _YearRows(
        path=path,
        table=table,
        instruments=instruments,
        codes=codes,
        starts=starts,
        days=[item.date() for item in starts],
        start_codes=start_codes,
        traded=traded,
    )


def _check_values(path: Path, table: pa.Table) -> None:
    """거래가 있던 행의 값이 0 이상이고 저가 <= 시가·종가 <= 고가인지 본다."""
    for name in _VALUE_FIELDS:
        if pc.any(pc.less(table.column(name), 0)).as_py():
            raise StorageError(f"{path} has an invalid row: {name} must not be negative")
    open_, high, low, close = (table.column(name) for name in PRICE_FIELDS)
    ordered = pc.and_(
        pc.and_(pc.less_equal(low, open_), pc.less_equal(low, close)),
        pc.and_(pc.less_equal(open_, high), pc.less_equal(close, high)),
    )
    if not pc.all(ordered).as_py():
        raise StorageError(
            f"{path} has an invalid row: prices must satisfy low <= open, close <= high"
        )


def _read_rows(
    folder: Path,
    schema: Callable[[int], pa.Schema],
    market: Market,
    start: date,
    end: date,
    symbols: Iterable[str] | None,
    extra: Sequence[str] = (),
    with_bars: bool = True,
) -> Iterator[_Row]:
    """행을 연도, 종목, 날짜 순서로 돌려준다. 그래서 한 종목의 날은 늘 순서대로 나온다.

    넷째 값은 extra에 준 열만 담은 dict다. with_bars가 거짓이면 봉 대신 거래 여부(None이 아님)를
    알리려고 거래가 있던 행에 True, 없던 행에 None을 준다.
    """
    for rows in _read_decoded(folder, schema, market, start, end, symbols):
        values = [rows.table.column(name).to_pylist() for name in extra]
        if with_bars:
            bars: Sequence[object] = rows.bars()
        else:
            bars = [True if flag else None for flag in rows.traded.tolist()]
        instruments, codes, days, start_codes = (
            rows.instruments,
            rows.codes,
            rows.days,
            rows.start_codes,
        )
        for row in range(rows.table.num_rows):
            yield (
                instruments[codes[row]],
                days[start_codes[row]],
                bars[row],  # type: ignore[misc]
                {name: column[row] for name, column in zip(extra, values, strict=True)},
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class BarColumns:
    """봉을 만들지 않고 열 그대로 준 일봉. 거래가 있던 행만 있다.

    행은 `read_bars`가 주는 차례(종목은 처음 나온 차례, 한 종목 안은 날짜 차례)다.

    @doc: knowledge/semantic/design/Data.md#183-열로-읽기
    """

    instruments: tuple[Instrument, ...]
    instrument: "np.ndarray"
    day: "np.ndarray"
    open: "np.ndarray"
    high: "np.ndarray"
    low: "np.ndarray"
    close: "np.ndarray"
    volume: "np.ndarray"

    def bars(self) -> dict[Instrument, tuple[Bar, ...]]:
        """`read_bars`와 같은 값의 봉. 시험과 옮기는 동안 견주는 데 쓴다."""
        groups: dict[Instrument, list[Bar]] = {}
        timezone = None
        for index, day, open_, high, low, close, volume in zip(
            self.instrument.tolist(),
            self.day.tolist(),
            self.open.tolist(),
            self.high.tolist(),
            self.low.tolist(),
            self.close.tolist(),
            self.volume.tolist(),
            strict=True,
        ):
            instrument = self.instruments[index]
            timezone = instrument.market.timezone
            groups.setdefault(instrument, []).append(
                _new_bar(
                    instrument,
                    datetime.combine(day, time(), timezone),
                    _price(open_),
                    _price(high),
                    _price(low),
                    _price(close),
                    Decimal(volume),
                )
            )
        return {instrument: tuple(items) for instrument, items in groups.items()}


def _price(value: int) -> Decimal:
    return Decimal(value).scaleb(_PRICE_EXPONENT)


def _scaled(column: pa.ChunkedArray) -> "np.ndarray":
    """null이 없는 decimal(18, 4) 열을 PRICE_SCALE 배의 정수로 바꾼다. 값이 그대로다."""
    import numpy as np

    array = column.combine_chunks()
    if len(array) == 0:
        return np.zeros(0, dtype=np.int64)
    words = np.frombuffer(array.buffers()[1], dtype=np.int64)
    words = words[2 * array.offset : 2 * (array.offset + len(array))]
    low, high = words[0::2], words[1::2]
    # 검사를 마친 값은 0 이상이고 10**14보다 작으므로 위 64비트는 늘 0이다.
    if (high != 0).any() or (low < 0).any():
        raise StorageError("a price does not fit in 64 bits")
    return low.copy()


def _bar_columns(rows_by_year: Iterable[_YearRows]) -> BarColumns:
    """연도마다 거래가 있던 행을 모아 read_bars의 차례로 늘어놓는다."""
    import numpy as np

    order: dict[Instrument, int] = {}
    parts: dict[str, list[np.ndarray]] = {
        name: [] for name in ("instrument", "day", *PRICE_FIELDS, "volume")
    }
    for rows in rows_by_year:
        positions = np.flatnonzero(rows.traded)
        codes = np.asarray(rows.codes, dtype=np.int64)[positions]
        # 차례는 거래가 있던 행에서 처음 나온 차례다(read_bars와 같게). 거래 없는 행만 있는 종목은 넣지 않는다.
        mapping = np.full(len(rows.instruments), -1, dtype=np.int64)
        unique, first_rows = np.unique(codes, return_index=True)
        for code in unique[np.argsort(first_rows, kind="stable")].tolist():
            mapping[code] = order.setdefault(rows.instruments[code], len(order))
        days = np.array(rows.days, dtype="datetime64[D]")
        start_codes = np.asarray(rows.start_codes, dtype=np.int64)[positions]
        chosen = rows.table.take(pa.array(positions, pa.int64()))
        parts["instrument"].append(mapping[codes] if len(codes) else codes)
        parts["day"].append(days[start_codes] if len(start_codes) else days[:0])
        for name in PRICE_FIELDS:
            try:
                parts[name].append(_scaled(chosen.column(name)))
            except StorageError as error:
                raise StorageError(f"{rows.path}: {error}") from error
        parts["volume"].append(
            chosen.column("volume").to_numpy().astype(np.int64, copy=False)
            if len(positions)
            else np.zeros(0, dtype=np.int64)
        )
    joined = {
        name: (np.concatenate(items) if items else np.zeros(0, dtype=np.int64))
        for name, items in parts.items()
    }
    if not parts["day"]:
        joined["day"] = np.zeros(0, dtype="datetime64[D]")
    # 종목이 처음 나온 차례로 안정 정렬해, 한 종목 안은 연도와 날짜 차례 그대로 둔다.
    sequence = np.argsort(joined["instrument"], kind="stable")
    return BarColumns(
        instruments=tuple(order),
        instrument=joined["instrument"][sequence].astype(np.int32),
        day=joined["day"][sequence],
        open=joined["open"][sequence],
        high=joined["high"][sequence],
        low=joined["low"][sequence],
        close=joined["close"][sequence],
        volume=joined["volume"][sequence],
    )


def _group[T](items: Iterable[tuple[Instrument, T]]) -> dict[Instrument, tuple[T, ...]]:
    groups: dict[Instrument, list[T]] = {}
    for instrument, item in items:
        groups.setdefault(instrument, []).append(item)
    return {instrument: tuple(group) for instrument, group in groups.items()}
