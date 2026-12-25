"""저장소 파일의 경로와 바꿔치기 쓰기.

@doc: knowledge/semantic/design/Data.md#3-파일
"""

import fcntl
import json
import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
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


_LOG = logging.getLogger(__name__)
_LOCK_FILE = ".lock"
# 다른 쪽의 쓰기는 수정주가를 모두 바꿔 써도 1분 안이다. 그보다 길면 멈춘 프로세스로 본다.
# @doc: knowledge/semantic/design/Data.md#1-원칙
LOCK_TIMEOUT_SECONDS = 300.0
_LOCK_POLL_SECONDS = 0.2


@contextmanager
def write_lock(folder: Path, timeout: float | None = None) -> Iterator[None]:
    """폴더의 잠금 파일에 배타 잠금을 잡는다. 다른 쪽이 잡고 있으면 timeout초까지 기다린다.

    @doc: knowledge/semantic/design/Data.md#1-원칙
    """
    limit = LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    path = folder / _LOCK_FILE
    try:
        folder.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except PermissionError as error:
        raise StorageError(
            f"cannot open the lock {path}: {error}. The folder and the lock must be writable by "
            "this user; a collector running as another user (an old image) may have made them"
        ) from error
    try:
        deadline = time.monotonic() + limit
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    _LOG.error("could not lock %s in %.0f seconds", path, limit)
                    raise StorageError(
                        f"{path} is locked by another writer for more than {limit:.0f} seconds"
                    ) from None
                time.sleep(_LOCK_POLL_SECONDS)
        yield
    finally:
        # 닫으면 잠금도 풀린다.
        os.close(descriptor)


def read_json[T](
    path: Path, version: int, parse: Callable[[dict[str, object]], T], default: T
) -> T:
    """버전이 맞는 JSON 파일을 읽어 parse로 바꾼다. 파일이 없으면 default다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["version"] != version:
            raise ValueError(f"unknown version {content['version']}")
        return parse(content)
    except FileNotFoundError:
        return default
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def write_json(path: Path, version: int, content: Mapping[str, object]) -> None:
    """버전을 더한 JSON 파일을 바꿔치기로 쓴다.

    @doc: knowledge/semantic/design/Data.md#3-파일
    """
    text = json.dumps({"version": version, **content}, ensure_ascii=False, indent=1)
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
