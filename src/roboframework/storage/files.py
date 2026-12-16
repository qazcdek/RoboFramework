"""저장소 파일의 경로와 바꿔치기 쓰기.

@doc: knowledge/semantic/design/Data.md#3-파일
"""

import os
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from roboframework.market import Market


class StorageError(Exception):
    """저장된 파일을 읽을 수 없다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """


def require_day(day: object, name: str) -> date:
    """값이 시각 없는 날짜인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    # datetime은 date의 하위 클래스라 따로 막지 않으면 시간대가 모호한 날짜가 섞인다.
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"{name} must be date, got {type(day).__name__}")
    return day


def market_folder(data_dir: str | os.PathLike[str], kind: str, market: Market) -> Path:
    """시장 하나의 폴더 경로를 만든다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    if not isinstance(market, Market):
        raise TypeError(f"market must be Market, got {type(market).__name__}")
    return Path(data_dir) / "marketdata" / kind / market.value


def day_path(
    data_dir: str | os.PathLike[str], kind: str, market: Market, day: date, suffix: str
) -> Path:
    """시장과 날짜 하나의 파일 경로를 만든다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    require_day(day, "day")
    folder = market_folder(data_dir, kind, market) / f"{day.year:04d}"
    return folder / f"{day.isoformat()}{suffix}"


def write_atomically(path: Path, write: Callable[[Path], None]) -> None:
    """임시 파일에 다 쓴 뒤 바꿔 넣어, 쓰다가 멈춰도 반쯤 쓴 파일이 남지 않게 한다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        write(temporary)
        with temporary.open("rb+") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
