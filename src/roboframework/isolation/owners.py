"""실행의 주인 가르기와 메모리 자리 잡기(3.4, 3.5).

주인 표시는 `<pid>:<부팅 ID>:<그 프로세스의 시작 시각>`이다. 작업 폴더의 `.lock`을 `flock`으로 잡은 채
실행 폴더를 만들고 몫을 적어, 동시에 시작한 실행들이 함께 호스트의 메모리를 넘지 않게 한다.

@doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
"""

import fcntl
import json
import os
import re
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import SandboxUnavailable
from .folders import OWNER_FILE, WORK_ROOT_MARKER, RunFolder

LOCK_FILE = ".lock"
# 실행 이름 꼴: <앞말>-<uuid4의 32자리 16진수>(앞말은 limits의 꼴과 같다).
RUN_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}-[0-9a-f]{32}")
# 마감 뒤에도 몫을 이만큼 더 센다(일회 타이머가 마감에 죽이는 데 걸리는 틈, 3.4).
RESERVE_AFTER_DEADLINE = 60
_MiB = 1024 * 1024
_OWNER_BYTES = 64 * 1024
_PROC = Path("/proc")


def require_owner_facts() -> None:
    """주인을 가를 수 있는 곳(Linux의 `/proc`가 부팅 ID와 이 프로세스의 시작 시각을 줌)인지. 아니면 `SandboxUnavailable`.

    모르는 것을 "주인이 없음"으로 답하면 정리가 도는 실행의 폴더를 지우고, 그 메모리 몫이 세어지지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    if not _boot_id() or _start_time(os.getpid()) is None:
        raise SandboxUnavailable(
            f"cannot tell which sandbox owners are alive: {_PROC} is missing or unreadable; the sandbox needs Linux"
        )


def owner_mark(pid: int | None = None) -> str:
    """주인 표시 `<pid>:<부팅 ID>:<프로세스 시작 시각>`. 없는 pid면 시작 시각 칸을 비운다.

    주인을 가를 수 없는 곳(`require_owner_facts`)이면 빈 칸의 표시를 만들지 않고 `SandboxUnavailable`이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    require_owner_facts()
    pid = os.getpid() if pid is None else pid
    started = _start_time(pid)
    return f"{pid}:{_boot_id()}:{started or ''}"


def owner_alive(
    mark: object,
    *,
    boot: str | None = None,
    start_of: Callable[[int], str | None] | None = None,
) -> bool:
    """주인이 살아 있는지. 세 칸이 모두 있고, 부팅 ID가 지금과 같고, 그 pid의 시작 시각이 같을 때만 참이다.

    `boot`는 지금의 부팅 ID(기본은 읽음), `start_of`는 pid에서 시작 시각을 읽는 함수(기본은 `/proc`)다.
    기본값을 쓰는데 `/proc`로 가를 수 없는 곳이면 죽었다고 답하지 않고 `SandboxUnavailable`이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    if not isinstance(mark, str):
        return False
    parts = mark.split(":")
    if len(parts) != 3 or not all(parts):
        return False
    pid_text, owner_boot, started = parts
    if not pid_text.isdigit() or int(pid_text) <= 0:
        return False
    if boot is None or start_of is None:
        require_owner_facts()
    current = _boot_id() if boot is None else boot
    if not current or owner_boot != current:
        return False
    reader = _start_time if start_of is None else start_of
    return reader(int(pid_text)) == started


def read_owner(folder: Path) -> dict[str, Any] | None:
    """실행 폴더의 `owner.json`. 링크이거나, 읽지 못하거나, 마감(정수)과 주인(글)이 없으면 `None`.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    path = folder / OWNER_FILE
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        with os.fdopen(handle, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            raw = file.read(_OWNER_BYTES + 1)
        if len(raw) > _OWNER_BYTES:
            return None
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    deadline = data.get("deadline")
    if isinstance(deadline, bool) or not isinstance(deadline, int) or not isinstance(data.get("owner"), str):
        return None
    return data


def run_is_live(owner: Mapping[str, Any], now: float, alive: Callable[[object], bool]) -> bool:
    """마감 전이고 주인이 살아 있는 실행인지(그러면 정리가 두고 메모리 자리로 센다).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    deadline = owner.get("deadline")
    if isinstance(deadline, bool) or not isinstance(deadline, int) or deadline <= now:
        return False
    return bool(alive(owner.get("owner")))


def is_work_root(work_root: Path) -> bool:
    """이 도구가 만든 작업 폴더인지(링크가 아닌 이 사용자의 폴더이고 이 사용자의 표시 파일이 있음). 만들지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    try:
        info = os.lstat(work_root)
        marker = os.lstat(work_root / WORK_ROOT_MARKER)
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
        and stat.S_ISREG(marker.st_mode) and marker.st_uid == os.getuid()
    )


@contextmanager
def hold_work_root(work_root: Path) -> Iterator[None]:
    """작업 폴더의 `.lock`(0600)을 `flock`으로 잡는다. 메모리 자리 잡기와 정리가 함께 쓴다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    handle = os.open(work_root / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)  # 닫으면 잠금도 풀린다


def reserve_run(
    work_root: Path,
    name: str,
    *,
    owner: Mapping[str, object],
    memory_mb: int,
    available: int,
    now: float | None = None,
) -> RunFolder:
    """잠금을 잡은 채 남은 실행들의 몫(`reserved_mb`)을 더해, 남은 메모리가 이번 몫보다 적으면 `SandboxUnavailable`.

    넉넉하면 실행 폴더를 만들고 몫(`memory_mb`)을 적은 `owner.json`을 쓴 뒤 잠금을 푼다. `available`은
    호스트의 `MemAvailable`(바이트)이고 음수(읽지 못함)면 검사하지 않는다. 코드와 입력은 부르는 쪽이
    잠금 밖에서 `RunFolder.fill`로 복사한다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    moment = time.time() if now is None else now
    with hold_work_root(work_root):
        reserved = reserved_mb(work_root, moment)
        if available >= 0 and available - reserved * _MiB < memory_mb * _MiB:
            raise SandboxUnavailable(
                f"not enough memory for the sandbox: {memory_mb}MB needed, "
                f"{max(available // _MiB - reserved, 0)}MB left after {reserved}MB reserved by running sandboxes"
            )
        return RunFolder.make(work_root, name, {**owner, "memory_mb": memory_mb})


def reserved_mb(work_root: Path, now: float) -> int:
    """작업 폴더 안에 실행 폴더가 남은 실행들이 잡은 메모리(MB)의 합.

    주인이 죽었어도 컨테이너가 마감까지 돌 수 있으므로, 실행 폴더가 있는 동안 마감과 여유
    `RESERVE_AFTER_DEADLINE`초까지 센다. 폴더는 정리가 컨테이너가 없어진 것을 확인한 뒤에만 지운다(3.5).
    읽지 못하는 `owner.json`은 세지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    total = 0
    for folder in run_folders(work_root):
        owner = read_owner(folder)
        if owner is None or owner["deadline"] + RESERVE_AFTER_DEADLINE <= now:
            continue
        share = owner.get("memory_mb")
        if isinstance(share, int) and not isinstance(share, bool) and share > 0:
            total += share
    return total


def run_folders(work_root: Path) -> list[Path]:
    """작업 폴더 안에서 이름이 실행 이름 꼴인, 링크가 아닌 폴더들.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    found = []
    try:
        entries = list(os.scandir(work_root))
    except OSError:
        return []
    for entry in entries:
        try:
            if RUN_NAME.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False):
                found.append(Path(entry.path))
        except OSError:
            continue
    return sorted(found)


def _boot_id() -> str:
    try:
        return (_PROC / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _start_time(pid: int) -> str | None:
    """`/proc/<pid>/stat`의 22번째 칸(프로세스 시작 시각). 없으면 `None`."""
    try:
        fields = (_PROC / str(pid) / "stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
        return fields[19]  # 앞의 두 칸(pid와 이름)을 뺀 20번째
    except (OSError, IndexError, UnicodeDecodeError):
        return None
