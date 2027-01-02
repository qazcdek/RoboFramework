"""에이전트 폴더의 파일을 안전하게 읽고 쓴다: 링크를 따르지 않는 읽기, 임시 파일과 이름 바꾸기, 없을 때만 만들기.

@doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
"""

import errno
import json
import os
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import fcntl

from roboframework.agents.errors import AgentFileError

_TEMP_PREFIX = ".tmp-"
_TEMP_SUFFIX = ".part"
# 실행 기록의 한 줄 한도. 원문을 두지 않으므로 이보다 길 까닭이 없다.
_LINE_MAX_BYTES = 64 * 1024


def read_json(path: Path, max_bytes: int) -> Any | None:
    """JSON 파일 하나를 읽는다. 없으면 None. 심볼릭 링크, 보통 파일이 아님, max_bytes 초과, UTF-8이 아님,
    JSON이 아님(같은 키가 겹침, NaN 포함)이면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    raw = read_bytes(path, max_bytes)
    if raw is None:
        return None
    return parse_json(raw, path.name)


def write_json(path: Path, content: Mapping[str, Any]) -> None:
    """같은 폴더의 임시 파일(권한 600)에 쓰고 fsync한 뒤 이름을 바꾸고 폴더를 fsync한다. 폴더가 없으면 700으로 만든다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    write_bytes(path, _json_bytes(content))


def write_bytes(path: Path, raw: bytes) -> None:
    """바이트를 write_json과 같은 방법으로 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    temporary = _write_temporary(path, raw)
    try:
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    _sync_folder(path.parent)


def create_json(path: Path, content: Mapping[str, Any]) -> bool:
    """path가 없을 때만 만든다. 만들었으면 True, 이미 있으면 False(있는 것은 건드리지 않음).

    임시 파일을 다 쓴 뒤 `link`로 붙이므로, 두 프로세스가 같은 이름을 만들어도 하나만 이기고 반쯤 쓴 파일이 보이지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    temporary = _write_temporary(path, _json_bytes(content))
    try:
        os.link(temporary, path)
    except FileExistsError:
        return False
    finally:
        temporary.unlink(missing_ok=True)
    _sync_folder(path.parent)
    return True


def append_line(path: Path, row: Mapping[str, Any]) -> None:
    """JSON 한 줄을 덧붙이고 fsync한다(실행 기록의 `calls.jsonl`, `items.jsonl`). 한 줄이 64 KiB를 넘으면 ValueError,
    보통 파일이 아니면 AgentFileError(FIFO에서 기다리지 않는다).

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    line = (json.dumps(row, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode("utf-8")
    if len(line) > _LINE_MAX_BYTES:
        raise ValueError(f"a record line must be at most {_LINE_MAX_BYTES} bytes")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as error:
        if error.errno == errno.ENXIO:  # 읽는 쪽이 없는 FIFO
            raise AgentFileError(f"{path.name} is not a regular file") from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise AgentFileError(f"{path.name} is not a regular file")
        os.write(descriptor, line)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_lines(path: Path, max_bytes: int) -> tuple[dict[str, Any], ...]:
    """append_line의 파일을 읽는다. 없으면 빈 튜플. 줄바꿈 없이 끝난 마지막 줄(쓰다가 죽음)은 버리고,
    그 밖의 깨진 줄은 AgentFileError다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    raw = read_bytes(path, max_bytes)
    if raw is None:
        return ()
    pieces = raw.split(b"\n")
    if pieces[-1]:
        pieces = pieces[:-1]  # 줄바꿈이 없는 마지막 줄은 다 쓰지 못한 것이다.
    rows = []
    for number, piece in enumerate(pieces, start=1):
        if not piece:
            continue
        row = parse_json(piece, f"{path.name} line {number}")
        if not isinstance(row, dict):
            raise AgentFileError(f"{path.name} line {number} is not an object")
        rows.append(row)
    return tuple(rows)


def trim_unfinished_line(path: Path) -> bool:
    """줄바꿈 없이 끝난 마지막 줄(쓰다가 죽음)을 잘라 낸다. 그대로 덧붙이면 끊긴 줄과 새 줄이 한 줄로 붙어 기록이
    깨지기 때문이다. 잘랐으면 참. 파일이 없거나 링크면 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    if path.is_symlink() or not path.is_file():
        return False
    raw = path.read_bytes()
    if not raw or raw.endswith(b"\n"):
        return False
    with path.open("r+b") as handle:
        handle.truncate(raw.rfind(b"\n") + 1)
        handle.flush()
        os.fsync(handle.fileno())
    return True


@contextmanager
def file_lock(path: Path, *, wait: bool = True) -> Iterator[bool]:
    """잠금 파일에 `flock`을 건다. wait가 거짓이면 기다리지 않고, 얻지 못하면 False를 내준다(본문은 그래도 돈다).

    프로세스가 죽으면 운영체제가 풀므로 남은 잠금을 치울 일이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


def remove_temporaries(folder: Path) -> int:
    """쓰다가 죽어 남은 임시 파일(`.tmp-*.part`)을 지운다. 지운 수. 폴더가 없으면 0.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    removed = 0
    for name in names:
        if name.startswith(_TEMP_PREFIX) and name.endswith(_TEMP_SUFFIX):
            try:
                (folder / name).unlink()
            except OSError:
                continue
            removed += 1
    return removed


def read_bytes(path: Path, max_bytes: int) -> bytes | None:
    """파일 하나의 바이트. 없으면 None. 심볼릭 링크, 보통 파일이 아님, max_bytes 초과면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as error:
        raise AgentFileError(f"{path.name} cannot be opened: {type(error).__name__}") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise AgentFileError(f"{path.name} is not a regular file")
        if info.st_size > max_bytes:
            raise AgentFileError(f"{path.name} is larger than {max_bytes} bytes")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(max_bytes + 1)
    except OSError as error:
        raise AgentFileError(f"{path.name} cannot be read: {type(error).__name__}") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw) > max_bytes:
        raise AgentFileError(f"{path.name} is larger than {max_bytes} bytes")
    return raw


def parse_json(raw: bytes, label: str) -> Any:
    """바이트를 read_json의 규칙으로 읽는다(같은 키가 겹치거나 `NaN`이 들면 AgentFileError). label은 오류에 적을 이름이다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise AgentFileError(f"{label} is not JSON: {type(error).__name__}") from None


def _json_bytes(content: Mapping[str, Any]) -> bytes:
    return (json.dumps(content, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode("utf-8")


def _write_temporary(path: Path, raw: bytes) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX)
    temporary = Path(name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _sync_folder(folder: Path) -> None:
    try:
        descriptor = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("repeated key")
    return dict(pairs)


def _no_constant(text: str) -> Any:
    raise ValueError(f"{text} is not allowed")
