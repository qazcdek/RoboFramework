"""2016년부터 채우기의 폐지 종목 목록, 살아남은 종목만이라는 표시, 진행.

@doc: knowledge/semantic/design/Data.md#16-2016년부터-채우기
"""

import csv
import hashlib
import io
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

from roboframework.market import AssetClass, Market
from roboframework.storage.daily_bars import LISTED_SHARES_FROM_YEAR
from roboframework.storage.files import (
    StorageError,
    market_folder,
    read_json,
    require_day,
    write_json,
)

# @doc: knowledge/semantic/design/Data.md#162-시작일
BACKFILL_FIRST_DAY = date(2016, 1, 4)

_DELISTED_KIND = "delisted"
_DELISTED_FILE = "delisted.csv"
_BACKFILL_KIND = "backfill"
_STATUS_FILE = "status.json"
_PROGRESS_FILE = "progress.json"
_VERSION = 1
_SYMBOL = re.compile(r"[0-9]{6}")
_REQUIRED = ("symbol", "delisted_on")
_ASSET_CLASSES = {"stock": AssetClass.STOCK, "etf": AssetClass.ETF}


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
class DelistedFile:
    """사람이 넣은 폐지 종목 목록과 그 내용의 해시.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """

    entries: tuple[DelistedEntry, ...]
    sha256: str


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
        return DelistedFile(entries=entries, sha256=hashlib.sha256(content).hexdigest())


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

    def __post_init__(self) -> None:
        require_day(self.first_day, "first_day")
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
    return BackfillStatus(
        first_day=date.fromisoformat(str(content["first_day"])),
        survivors_only=content["survivors_only"],  # type: ignore[arg-type]
        delisted_count=content["delisted_count"],  # type: ignore[arg-type]
        delisted_sha256=None if sha is None else str(sha),
        listed_shares_from=content["listed_shares_from"],  # type: ignore[arg-type]
    )


class BackfillState(StrEnum):
    """종목 하나를 채운 결과.

    @doc: knowledge/semantic/design/Data.md#166-표시와-진행
    """

    DONE = "done"
    EMPTY = "empty"
    UNCHECKED = "unchecked"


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
