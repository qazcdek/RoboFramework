"""2016년부터 채우기의 폐지 종목 목록, 살아남은 종목만이라는 표시, 진행.

@doc: knowledge/semantic/design/Data.md#16-2016년부터-채우기
"""

import csv
import hashlib
import io
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from roboframework.market import AssetClass, Market
from roboframework.storage.daily_bars import (
    LISTED_SHARES_FROM_YEAR,
    AdjustedDailyBarStore,
    RawDailyBarStore,
)
from roboframework.storage.files import (
    StorageError,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
)
from roboframework.storage.reference_data import IndexCloseStore, SecurityGroupStore

_LOG = logging.getLogger(__name__)

# @doc: knowledge/semantic/design/Data.md#162-시작일
BACKFILL_FIRST_DAY = date(2016, 1, 4)

_DELISTED_KIND = "delisted"
_DELISTED_FILE = "delisted.csv"
_COVERAGE_FILE = "delisted.json"
_BACKFILL_KIND = "backfill"
_STATUS_FILE = "status.json"
_PROGRESS_FILE = "progress.json"
_VERSION = 1
_SYMBOL = re.compile(r"[0-9]{6}")
_REQUIRED = ("symbol", "delisted_on")
_NOTE_COLUMNS = ("market", "reason")
_ASSET_CLASSES = {"stock": AssetClass.STOCK, "etf": AssetClass.ETF}
_MERGED_SERIES = ("KOSPI", "KOSPI200", "CD91")
# 수정 기준을 견줄 2020년 앞부분. 거래정지가 길어도 대개 이 안에 거래가 있다.
_BASIS_SPAN = timedelta(days=31)


@dataclass(frozen=True, slots=True, kw_only=True)
class DelistedEntry:
    """폐지 종목 목록의 한 줄.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """

    symbol: str
    delisted_on: date
    name: str = ""
    asset_class: AssetClass = AssetClass.STOCK

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or _SYMBOL.fullmatch(self.symbol) is None:
            raise ValueError(f"symbol must be six digits, got {self.symbol!r}")
        require_day(self.delisted_on, "delisted_on")
        if not isinstance(self.name, str):
            raise TypeError(f"name must be str, got {type(self.name).__name__}")
        if self.asset_class not in _ASSET_CLASSES.values():
            raise ValueError(f"asset_class must be stock or etf, got {self.asset_class!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class DelistedCoverage:
    """폐지 종목 목록이 덮은 기간과, 2016~2019년을 다 덮지 못했을 수 있는지.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """

    first_delisted_on: date | None
    last_delisted_on: date | None
    partial: bool
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("first_delisted_on", "last_delisted_on"):
            value = getattr(self, name)
            if value is not None:
                require_day(value, name)
        if not isinstance(self.partial, bool):
            raise TypeError("partial must be bool")
        if self.partial != bool(self.reasons):
            raise ValueError("partial must be true exactly when reasons are given")


@dataclass(frozen=True, slots=True, kw_only=True)
class DelistedFile:
    """사람이 넣은 폐지 종목 목록과 그 내용의 해시, 덮은 기간.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """

    entries: tuple[DelistedEntry, ...]
    sha256: str
    coverage: DelistedCoverage


class DelistedList:
    """사람이 넣은 2016~2019년 폐지 종목 목록(CSV)을 읽는다.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def path(self, market: Market) -> Path:
        """목록 파일의 자리."""
        return market_folder(self._data_dir, _DELISTED_KIND, market) / _DELISTED_FILE

    def read(self, market: Market) -> DelistedFile | None:
        """목록을 종목 코드 순서로 돌려준다. 파일이 없으면 None이다."""
        path = self.path(market)
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise StorageError(f"cannot read {path}: {error}") from error
        try:
            entries = _parse_delisted(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError, TypeError) as error:
            raise StorageError(f"{path}: {error}") from error
        sha256 = hashlib.sha256(content).hexdigest()
        days = [entry.delisted_on for entry in entries]
        first, last = (min(days), max(days)) if days else (None, None)
        record = read_json(self._coverage_path(market), _VERSION, _parse_coverage, None)
        if record is None:
            # 손으로 쓴 목록은 덮은 기간을 모른다.
            coverage = DelistedCoverage(
                first_delisted_on=first,
                last_delisted_on=last,
                partial=True,
                reasons=("no_coverage_record",),
            )
        elif record[0] != sha256:
            coverage = DelistedCoverage(
                first_delisted_on=first,
                last_delisted_on=last,
                partial=True,
                reasons=("list_changed_after_import",),
            )
        else:
            coverage = record[1]
        return DelistedFile(entries=entries, sha256=sha256, coverage=coverage)

    def write(
        self,
        market: Market,
        entries: Sequence[DelistedEntry],
        notes: Mapping[str, Mapping[str, str]] | None = None,
        *,
        coverage: DelistedCoverage,
        replace: bool = False,
        now: datetime,
    ) -> Path | None:
        """목록과 덮은 기간을 쓴다. 있던 목록은 replace일 때만 바꾸고, 남긴 앞의 목록의 경로를 돌려준다."""
        if not isinstance(coverage, DelistedCoverage):
            raise TypeError(f"coverage must be DelistedCoverage, got {type(coverage).__name__}")
        path = self.path(market)
        notes = notes or {}
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(("symbol", "delisted_on", "name", "asset_class", *_NOTE_COLUMNS))
        for entry in sorted(entries, key=lambda item: item.symbol):
            note = notes.get(entry.symbol, {})
            kind = next(key for key, value in _ASSET_CLASSES.items() if value == entry.asset_class)
            writer.writerow(
                (
                    entry.symbol,
                    entry.delisted_on.isoformat(),
                    entry.name,
                    kind,
                    *(note.get(column, "") for column in _NOTE_COLUMNS),
                )
            )
        text = buffer.getvalue()
        try:
            _parse_delisted(text)
        except (ValueError, TypeError) as error:
            raise StorageError(f"{path}: {error}") from error
        previous: Path | None = None
        coverage_path = self._coverage_path(market)
        if path.exists():
            if not replace:
                raise StorageError(f"{path} already exists")
            stamp = now.strftime("%Y%m%dT%H%M%S")
            previous = path.with_name(f"delisted.{stamp}.csv")
            old = path.read_bytes()
            write_atomically(previous, lambda temporary: temporary.write_bytes(old))
            if coverage_path.exists():
                old_coverage = coverage_path.read_bytes()
                write_atomically(
                    coverage_path.with_name(f"delisted.{stamp}.json"),
                    lambda temporary: temporary.write_bytes(old_coverage),
                )
        content = text.encode("utf-8")
        # 목록을 먼저 쓴다. 기간 기록을 쓰기 전에 멈추면 해시가 달라 부분 목록으로 읽힌다.
        write_atomically(path, lambda temporary: temporary.write_bytes(content))
        write_json(
            coverage_path,
            _VERSION,
            {
                "sha256": hashlib.sha256(content).hexdigest(),
                "first_delisted_on": _iso(coverage.first_delisted_on),
                "last_delisted_on": _iso(coverage.last_delisted_on),
                "partial": coverage.partial,
                "reasons": list(coverage.reasons),
            },
        )
        return previous

    def copy_from(
        self, source_dir: str | os.PathLike[str], market: Market, *, now: datetime
    ) -> bool:
        """다른 폴더의 목록과 기간 기록을 바이트 그대로 옮긴다. 바꿨으면 참이다."""
        source = DelistedList(source_dir)
        try:
            content = source.path(market).read_bytes()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise StorageError(f"cannot read {source.path(market)}: {error}") from error
        coverage_source = source._coverage_path(market)
        coverage = coverage_source.read_bytes() if coverage_source.exists() else None
        path, coverage_path = self.path(market), self._coverage_path(market)
        ours = path.read_bytes() if path.exists() else None
        our_coverage = coverage_path.read_bytes() if coverage_path.exists() else None
        if ours == content and our_coverage == coverage:
            return False
        stamp = now.strftime("%Y%m%dT%H%M%S")
        if ours is not None:
            old = ours
            write_atomically(
                path.with_name(f"delisted.{stamp}.csv"), lambda temporary: temporary.write_bytes(old)
            )
        if our_coverage is not None:
            old_coverage = our_coverage
            write_atomically(
                coverage_path.with_name(f"delisted.{stamp}.json"),
                lambda temporary: temporary.write_bytes(old_coverage),
            )
        # 목록을 먼저 쓴다. 기간 기록을 쓰기 전에 멈추면 해시가 달라 부분 목록으로 읽힌다.
        write_atomically(path, lambda temporary: temporary.write_bytes(content))
        if coverage is None:
            coverage_path.unlink(missing_ok=True)
        else:
            record = coverage
            write_atomically(coverage_path, lambda temporary: temporary.write_bytes(record))
        return True

    def _coverage_path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _DELISTED_KIND, market) / _COVERAGE_FILE


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def _day_or_none(value: object) -> date | None:
    return None if value is None else date.fromisoformat(str(value))


def _parse_coverage(content: dict[str, object]) -> tuple[str, DelistedCoverage]:
    reasons = content["reasons"]
    if not isinstance(reasons, list):
        raise ValueError("reasons must be a list")
    return str(content["sha256"]), DelistedCoverage(
        first_delisted_on=_day_or_none(content["first_delisted_on"]),
        last_delisted_on=_day_or_none(content["last_delisted_on"]),
        partial=content["partial"],  # type: ignore[arg-type]
        reasons=tuple(str(item) for item in reasons),
    )


def _parse_delisted(text: str) -> tuple[DelistedEntry, ...]:
    reader = csv.DictReader(io.StringIO(text))
    header = [name.strip() for name in reader.fieldnames or ()]
    missing = [name for name in _REQUIRED if name not in header]
    if missing:
        raise ValueError(f"header lacks {missing}")
    reader.fieldnames = header
    entries: dict[str, DelistedEntry] = {}
    for row in reader:
        line = reader.line_num
        try:
            values = {key: (value or "").strip() for key, value in row.items() if key}
            kind = values.get("asset_class") or "stock"
            if kind not in _ASSET_CLASSES:
                raise ValueError(f"asset_class must be stock or etf, got {kind!r}")
            entry = DelistedEntry(
                symbol=values["symbol"],
                delisted_on=date.fromisoformat(values["delisted_on"]),
                name=values.get("name", ""),
                asset_class=_ASSET_CLASSES[kind],
            )
        except (ValueError, TypeError) as error:
            raise ValueError(f"line {line}: {error}") from error
        if entry.symbol in entries:
            raise ValueError(f"line {line}: {entry.symbol} is given twice")
        entries[entry.symbol] = entry
    return tuple(entries[symbol] for symbol in sorted(entries))


@dataclass(frozen=True, slots=True, kw_only=True)
class BackfillStatus:
    """앞쪽 종목 자료가 살아남은 종목만인지의 표시.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    first_day: date
    survivors_only: bool
    delisted_count: int = 0
    delisted_sha256: str | None = None
    listed_shares_from: int = LISTED_SHARES_FROM_YEAR
    first_delisted_on: date | None = None
    last_delisted_on: date | None = None
    delisted_partial: bool = False

    def __post_init__(self) -> None:
        require_day(self.first_day, "first_day")
        for name in ("first_delisted_on", "last_delisted_on"):
            value = getattr(self, name)
            if value is not None:
                require_day(value, name)
        if not isinstance(self.delisted_partial, bool):
            raise TypeError("delisted_partial must be bool")
        if not isinstance(self.survivors_only, bool):
            raise TypeError("survivors_only must be bool")
        for name in ("delisted_count", "listed_shares_from"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative int, got {value!r}")
        if self.delisted_sha256 is not None and not isinstance(self.delisted_sha256, str):
            raise TypeError("delisted_sha256 must be str or None")


class BackfillStatusLog:
    """살아남은 종목만이라는 표시를 시장마다 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market) -> BackfillStatus | None:
        """표시를 돌려준다. 종목을 채운 적이 없으면 None이다."""
        return read_json(self._path(market), _VERSION, _parse_status, None)

    def write(self, market: Market, status: BackfillStatus) -> None:
        """표시를 바꾼다."""
        if not isinstance(status, BackfillStatus):
            raise TypeError(f"status must be BackfillStatus, got {type(status).__name__}")
        write_json(
            self._path(market),
            _VERSION,
            {
                "first_day": status.first_day.isoformat(),
                "survivors_only": status.survivors_only,
                "delisted_count": status.delisted_count,
                "delisted_sha256": status.delisted_sha256,
                "listed_shares_from": status.listed_shares_from,
                "first_delisted_on": _iso(status.first_delisted_on),
                "last_delisted_on": _iso(status.last_delisted_on),
                "delisted_partial": status.delisted_partial,
            },
        )

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _BACKFILL_KIND, market) / _STATUS_FILE


def read_backfill_status(data_dir: str | os.PathLike[str], market: Market) -> BackfillStatus | None:
    """앞쪽 종목 자료의 표시를 읽는다. 백테스트가 2020년 앞을 쓰기 전에 본다.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """
    return BackfillStatusLog(data_dir).read(market)


def _parse_status(content: dict[str, object]) -> BackfillStatus:
    sha = content["delisted_sha256"]
    count = content["delisted_count"]
    survivors_only = content["survivors_only"]
    partial = content.get("delisted_partial")
    if partial is None:
        # 덮은 기간을 적기 전의 표시 파일이다. 그때는 목록이 다 덮는지 보지 않고 표시를
        # 지웠으므로 살아남은 종목만으로 읽는다.
        survivors_only = True
        partial = isinstance(count, int) and not isinstance(count, bool) and count > 0
    return BackfillStatus(
        first_day=date.fromisoformat(str(content["first_day"])),
        survivors_only=survivors_only,  # type: ignore[arg-type]
        delisted_count=count,  # type: ignore[arg-type]
        delisted_sha256=None if sha is None else str(sha),
        listed_shares_from=content["listed_shares_from"],  # type: ignore[arg-type]
        first_delisted_on=_day_or_none(content.get("first_delisted_on")),
        last_delisted_on=_day_or_none(content.get("last_delisted_on")),
        delisted_partial=partial,  # type: ignore[arg-type]
    )


class BackfillState(StrEnum):
    """종목 하나를 채운 결과.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    DONE = "done"
    EMPTY = "empty"
    UNCHECKED = "unchecked"
    EXCLUDED = "excluded"


@dataclass(frozen=True, slots=True, kw_only=True)
class SeriesProgress:
    """지수나 금리 하나를 first_day부터 through까지 받았다.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    first_day: date
    through: date

    def __post_init__(self) -> None:
        require_day(self.first_day, "first_day")
        require_day(self.through, "through")


@dataclass(frozen=True, slots=True, kw_only=True)
class SymbolProgress:
    """종목 하나를 first_day부터 채운 결과.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    first_day: date
    state: BackfillState
    wrote_adjusted: bool = False

    def __post_init__(self) -> None:
        require_day(self.first_day, "first_day")
        if not isinstance(self.state, BackfillState):
            raise TypeError(f"state must be BackfillState, got {type(self.state).__name__}")
        if not isinstance(self.wrote_adjusted, bool):
            raise TypeError("wrote_adjusted must be bool")


@dataclass(frozen=True, slots=True)
class _Progress:
    series: dict[str, SeriesProgress]
    symbols: dict[str, SymbolProgress]


class BackfillProgressLog:
    """지수·금리와 종목의 채운 진행을 시장마다 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read_series(self, market: Market) -> dict[str, SeriesProgress]:
        """이름별 진행을 돌려준다."""
        return self._read(market).series

    def update_series(self, market: Market, name: str, progress: SeriesProgress) -> None:
        """이름 하나의 진행을 바꾼다."""
        if not isinstance(progress, SeriesProgress):
            raise TypeError(f"progress must be SeriesProgress, got {type(progress).__name__}")
        stored = self._read(market)
        self._write(market, _Progress({**stored.series, name: progress}, stored.symbols))

    def read_symbols(self, market: Market) -> dict[str, SymbolProgress]:
        """종목 코드별 진행을 돌려준다."""
        return self._read(market).symbols

    def update_symbols(self, market: Market, records: Mapping[str, SymbolProgress]) -> None:
        """준 종목만 바꾼다. 빈 값이면 쓰지 않는다."""
        if not records:
            return
        for record in records.values():
            if not isinstance(record, SymbolProgress):
                raise TypeError(f"record must be SymbolProgress, got {type(record).__name__}")
        stored = self._read(market)
        self._write(market, _Progress(stored.series, {**stored.symbols, **records}))

    def _read(self, market: Market) -> _Progress:
        return read_json(self._path(market), _VERSION, _parse_progress, _Progress({}, {}))

    def _write(self, market: Market, progress: _Progress) -> None:
        series = {
            name: {"first_day": item.first_day.isoformat(), "through": item.through.isoformat()}
            for name, item in sorted(progress.series.items())
        }
        symbols = {
            symbol: {
                "first_day": item.first_day.isoformat(),
                "state": item.state.value,
                "wrote_adjusted": item.wrote_adjusted,
            }
            for symbol, item in sorted(progress.symbols.items())
        }
        write_json(self._path(market), _VERSION, {"series": series, "symbols": symbols})

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _BACKFILL_KIND, market) / _PROGRESS_FILE


def _parse_progress(content: dict[str, object]) -> _Progress:
    series = {
        str(name): SeriesProgress(
            first_day=date.fromisoformat(item["first_day"]),
            through=date.fromisoformat(item["through"]),
        )
        for name, item in dict(content["series"]).items()  # type: ignore[call-overload]
    }
    symbols = {
        str(symbol): SymbolProgress(
            first_day=date.fromisoformat(item["first_day"]),
            state=BackfillState(item["state"]),
            wrote_adjusted=item["wrote_adjusted"],
        )
        for symbol, item in dict(content["symbols"]).items()  # type: ignore[call-overload]
    }
    return _Progress(series, symbols)


@dataclass(frozen=True, slots=True, kw_only=True)
class BackfillMerge:
    """사본 폴더의 앞쪽 자료를 운영 폴더로 합친 결과.

    @doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기
    """

    raw_years: tuple[int, ...] = ()
    adjusted_years: tuple[int, ...] = ()
    adjusted_symbols: tuple[str, ...] = ()
    mismatched_symbols: tuple[str, ...] = ()
    excluded_symbols: tuple[str, ...] = ()
    dropped_symbols: tuple[str, ...] = ()
    delisted_copied: bool = False
    index_added: dict[str, int] = field(default_factory=dict)
    groups_added: tuple[str, ...] = ()


def adjusted_basis_differences(
    source_dir: str | os.PathLike[str],
    target_dir: str | os.PathLike[str],
    symbols: Sequence[str],
    market: Market = Market.KR,
) -> tuple[str, ...]:
    """합치기가 수정주가 기준이 달라 옮기지 않을 종목을 쓰지 않고 미리 돌려준다.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """
    start = date(LISTED_SHARES_FROM_YEAR, 1, 1)
    return AdjustedDailyBarStore(target_dir).basis_differences(
        market, AdjustedDailyBarStore(source_dir), symbols, (start, start + _BASIS_SPAN)
    )


def merge_backfill(
    source_dir: str | os.PathLike[str],
    target_dir: str | os.PathLike[str],
    market: Market = Market.KR,
    *,
    now: datetime | None = None,
) -> BackfillMerge:
    """사본 폴더(source_dir)에서 받은 2019년까지의 자료를 운영 폴더(target_dir)로 합친다.

    now는 바꾼 폐지 목록을 남기는 이름에 쓴다.

    @doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기
    """
    if Path(source_dir).resolve() == Path(target_dir).resolve():
        raise ValueError("source_dir and target_dir must differ")
    source_status = BackfillStatusLog(source_dir).read(market)
    source_raw, target_raw = RawDailyBarStore(source_dir), RawDailyBarStore(target_dir)
    has_stocks = any(
        year < LISTED_SHARES_FROM_YEAR
        for year in (first.year for first, _ in source_raw.listed_ranges(market).values())
    )
    if has_stocks and source_status is None:
        raise StorageError(f"{source_dir} has stock data before 2020 without the backfill status")
    source_adjusted = AdjustedDailyBarStore(source_dir)
    target_adjusted = AdjustedDailyBarStore(target_dir)
    # 순환 가져오기를 피한다(점검 모듈이 이 모듈의 기록 형식을 쓴다).
    from roboframework.storage.backfill_check import seam_result

    # 이음매가 어긋난 종목은 2020년 앞을 옮기면 이음매에서 가짜 수익이 생긴다.
    seams = seam_result(source_dir, market)
    excluded = seams.mismatched
    candidates = sorted(
        instrument.symbol
        for instrument, first in source_adjusted.first_days(market).items()
        if first.year < LISTED_SHARES_FROM_YEAR and instrument.symbol not in excluded
    )
    source_closes, target_closes = IndexCloseStore(source_dir), IndexCloseStore(target_dir)
    last = date(LISTED_SHARES_FROM_YEAR - 1, 12, 31)
    source_series = {
        name: source_closes.read(market, name, date.min, last) for name in _MERGED_SERIES
    }
    if not has_stocks and not candidates and not excluded and not any(source_series.values()):
        # 경로를 잘못 주었거나 채우기를 아직 돌리지 않았다. 0으로 끝내면 합친 줄 안다.
        raise StorageError(f"{source_dir} has no backfilled data before 2020")
    if seams.blocks:
        raise StorageError(
            f"adjusted factors of {len(excluded)} of {seams.checked} instruments break at "
            f"2020-01-02 in {source_dir}; run `backfill check` and fix the copy first"
        )
    for symbol in excluded:
        _LOG.warning("adjusted factor of %s breaks at 2020-01-02, it is not merged", symbol)
    status_log = BackfillStatusLog(target_dir)
    # 표시를 자료보다 먼저 옮겨, 운영 폴더에 표시 없는 앞쪽 종목 자료가 생기지 않게 한다.
    # 도중에 끊겨도 "다 있음"으로 읽히지 않게 살아남은 종목만으로 먼저 쓰고, 마지막에 바꾼다.
    if source_status is not None:
        status_log.write(market, replace(source_status, survivors_only=True))
    raw_years = target_raw.merge_backfill(market, source_raw, excluded)
    # 앞선 합치기로 옮긴 그 종목의 2020년 앞 행도 지운다.
    dropped_raw = {
        instrument.symbol
        for instrument, (first, _) in target_raw.listed_ranges(market).items()
        if instrument.symbol in excluded and first.year < LISTED_SHARES_FROM_YEAR
    }
    dropped_adjusted = {
        instrument.symbol
        for instrument, first in target_adjusted.first_days(market).items()
        if instrument.symbol in excluded and first.year < LISTED_SHARES_FROM_YEAR
    }
    target_raw.drop_backfill(market, dropped_raw)
    target_adjusted.drop_backfill(market, dropped_adjusted)

    start = date(LISTED_SHARES_FROM_YEAR, 1, 1)
    adjusted_years, mismatched = target_adjusted.merge_backfill(
        market, source_adjusted, candidates, (start, start + _BASIS_SPAN)
    )
    for symbol in mismatched:
        _LOG.warning("adjusted basis of %s differs in 2020, it is not merged", symbol)
    movable = [symbol for symbol in candidates if symbol not in mismatched]

    index_added: dict[str, int] = {}
    for name in _MERGED_SERIES:
        stored = target_closes.read(market, name, date.min, last)
        missing = {day: value for day, value in source_series[name].items() if day not in stored}
        target_closes.update(market, name, missing)
        index_added[name] = len(missing)

    target_groups = SecurityGroupStore(target_dir)
    known = target_groups.read(market)
    new_groups = {
        symbol: group
        for symbol, group in SecurityGroupStore(source_dir).read(market).items()
        if symbol not in known
    }
    target_groups.update(market, new_groups)

    source_progress = BackfillProgressLog(source_dir)
    target_progress = BackfillProgressLog(target_dir)
    for name, item in source_progress.read_series(market).items():
        target_progress.update_series(market, name, item)
    records = dict(source_progress.read_symbols(market))
    for symbol in excluded:
        # 어긋난 종목은 2020년 앞의 자료가 있으니 위에서 표시가 있음을 확인했다.
        assert source_status is not None
        first_day = records[symbol].first_day if symbol in records else source_status.first_day
        records[symbol] = SymbolProgress(first_day=first_day, state=BackfillState.EXCLUDED)
    for symbol in mismatched:
        if symbol in records:
            # 운영 폴더에서 다시 받게 한다.
            records[symbol] = SymbolProgress(
                first_day=records[symbol].first_day, state=BackfillState.UNCHECKED
            )
    target_progress.update_symbols(market, records)
    copied = DelistedList(target_dir).copy_from(source_dir, market, now=now or datetime.now())
    # 모든 자료를 쓴 뒤에야 사본의 표시(살아남은 종목만이 아님일 수 있음)를 쓴다.
    if source_status is not None:
        status_log.write(market, source_status)
    return BackfillMerge(
        raw_years=raw_years,
        adjusted_years=adjusted_years,
        adjusted_symbols=tuple(movable),
        mismatched_symbols=tuple(mismatched),
        excluded_symbols=excluded,
        dropped_symbols=tuple(sorted(dropped_raw | dropped_adjusted)),
        delisted_copied=copied,
        index_added=index_added,
        groups_added=tuple(sorted(new_groups)),
    )

