"""종목의 증권그룹과 지수의 일별 종가 저장소.

@doc: knowledge/semantic/design/Data.md#7-증권그룹과-지수-종가
"""

import os
import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from roboframework.market import Market, require_decimal, require_text
from roboframework.storage.files import (
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
    write_lock,
)
from roboframework.storage.tables import PRICE_TYPE, price_problem, read_table

_GROUP_KIND = "security_group"
_GROUP_VERSION = 1
_GROUP = re.compile(r"[0-9A-Z]{2}")
_INDEX_KIND = "index_daily"
_INDEX_NAME = re.compile(r"[0-9A-Z]+")
_INDEX_SCHEMA = pa.schema(
    [
        pa.field("day", pa.date32(), nullable=False),
        pa.field("close", PRICE_TYPE, nullable=False),
    ]
)


class SecurityGroupStore:
    """종목 코드별 증권그룹을 시장마다 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#71-증권그룹
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market) -> dict[str, str]:
        """종목 코드별 증권그룹을 돌려준다."""
        return read_json(self._path(market), _GROUP_VERSION, _parse_groups, {})

    def update(self, market: Market, groups: Mapping[str, str]) -> None:
        """준 종목의 증권그룹만 바꾼다."""
        _check_groups(groups)
        path = self._path(market)
        if not groups:
            return
        merged = {**self.read(market), **groups}
        write_json(path, _GROUP_VERSION, {"groups": dict(sorted(merged.items()))})

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _GROUP_KIND, market) / "groups.json"


class IndexCloseStore:
    """지수 하나의 일별 종가를 Parquet 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#72-지수-종가
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, index: str, start: date, end: date) -> dict[date, Decimal]:
        """start부터 end까지의 종가를 날짜 순서로 돌려준다."""
        if require_day(start, "start") > require_day(end, "end"):
            raise ValueError(f"start {start} must not be after end {end}")
        stored = self._read_all(self._path(market, index))
        return {day: close for day, close in stored.items() if start <= day <= end}

    def update(self, market: Market, index: str, closes: Mapping[date, Decimal]) -> None:
        """준 날의 종가만 바꾼다."""
        path = self._path(market, index)
        for day, close in closes.items():
            require_day(day, "day")
            problem = price_problem(require_decimal(close, "close"))
            if close <= 0:
                problem = f"{close} is not positive"
            if problem is not None:
                raise ValueError(f"{index} on {day}: {problem}")
        if not closes:
            return
        # 수집기와 2016년 채우기가 같은 파일을 읽고 합쳐 쓰므로, 그동안 다른 쪽이 쓰지 못하게 한다.
        with write_lock(path.parent):
            merged = sorted({**self._read_all(path), **closes}.items())
            table = pa.Table.from_pylist(
                [{"day": day, "close": close} for day, close in merged], schema=_INDEX_SCHEMA
            )
            write_atomically(
                path, lambda temporary: pq.write_table(table, temporary, compression="zstd")
            )

    def _read_all(self, path: Path) -> dict[date, Decimal]:
        if not path.exists():
            return {}
        rows = read_table(path, _INDEX_SCHEMA).to_pylist()
        return {row["day"]: row["close"] for row in rows}

    def _path(self, market: Market, index: str) -> Path:
        folder = market_folder(self._data_dir, _INDEX_KIND, market)
        # 지수 이름이 파일 이름이 되므로 다른 폴더를 가리킬 수 없게 한다.
        if _INDEX_NAME.fullmatch(require_text(index, "index")) is None:
            raise ValueError(f"index must be uppercase letters and digits, got {index!r}")
        return folder / f"{index}.parquet"


def _parse_groups(content: dict[str, object]) -> dict[str, str]:
    groups = dict(content["groups"])
    _check_groups(groups)
    return groups


def _check_groups(groups: Mapping[str, str]) -> None:
    for symbol, group in groups.items():
        require_text(symbol, "symbol")
        if _GROUP.fullmatch(require_text(group, "group")) is None:
            raise ValueError(f"group of {symbol} must be two characters, got {group!r}")
