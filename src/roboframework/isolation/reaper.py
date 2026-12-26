"""남은 샌드박스 컨테이너, 볼륨, 실행 폴더를 치우는 정리(`reap_sandboxes`, 3.5, 4.4).

우리 라벨(`org.roboframework.sandbox=1`)이 있는 것만 보고, 마감이 지났거나 주인이 없는 것만 지운다.

@doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
"""

import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .errors import SandboxUnavailable
from .limits import default_work_root
from .owners import (
    RUN_NAME,
    hold_work_root,
    is_work_root,
    owner_alive,
    read_owner,
    require_owner_facts,
    run_folders,
    run_is_live,
)

if TYPE_CHECKING:
    from .docker import CommandHost, CommandResult

LABEL = "org.roboframework.sandbox"
DEADLINE_LABEL = f"{LABEL}.deadline"
OWNER_LABEL = f"{LABEL}.owner"
# 읽지 못하는 owner.json의 실행 폴더는 이만큼 지난 뒤에만 지운다(만드는 중일 수 있다).
UNREADABLE_SECONDS = 3600.0
_VOLUME = re.compile(rf"(?P<run>{RUN_NAME.pattern})-out")
_CONTAINER = re.compile(rf"(?P<run>{RUN_NAME.pattern})(-hold)?")
_SECONDS = 60.0
# 실행 이름 끝의 `-<32자리 16진수>`.
RUN_SUFFIX_LENGTH = 33
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReapResult:
    """지운 컨테이너, 볼륨, 실행 폴더의 이름.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """

    containers: tuple[str, ...] = ()
    volumes: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()


def reap_sandboxes(
    *,
    now: float | None = None,
    host: "CommandHost | None" = None,
    environ: Mapping[str, str] | None = None,
    work_root: Path | None = None,
    prefix: str | None = None,
    alive: Callable[[object], bool] = owner_alive,
) -> ReapResult:
    """마감이 지났거나 주인이 없는 우리 컨테이너, 볼륨, 실행 폴더를 지운다(3.5).

    차례는 컨테이너, 볼륨, 실행 폴더다. 실행 폴더는 그 실행의 컨테이너가 모두 없어진 것을 확인한 뒤에만 지운다
    (컨테이너 목록을 얻지 못했거나 다시 읽지 못한 ID가 있으면 하나도 지우지 않는다. 메모리 몫이 폴더로 남는다).
    docker를 부르지 못하거나, 주인을 가를 수 없는 곳(Linux가 아님)이면 하나도 지우지 않고 `SandboxUnavailable`. `prefix`를 주면 실행 이름이 꼭 `<prefix>-<32자리 16진수>`인 것만
    다룬다.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """
    if alive is owner_alive:
        require_owner_facts()  # 가르지 못한 채 지우다 만 것이 남지 않게 docker를 부르기 전에 본다
    if host is None:
        from .docker import CommandHost  # docker가 이 모듈을 가져오므로 여기서 가져온다

        host = CommandHost()
    env = os.environ if environ is None else environ
    moment = time.time() if now is None else now
    root = default_work_root(env) if work_root is None else Path(work_root)
    errors: list[str] = []
    containers, running = _reap_containers(host, moment, prefix, alive, errors)
    volumes = _reap_volumes(host, moment, prefix, alive, errors)
    folders = _reap_folders(root, moment, prefix, alive, running) if running is not None else []
    for kind, names in (("container", containers), ("volume", volumes), ("folder", folders)):
        for name in names:
            _LOG.info("removed leftover sandbox %s %s", kind, name)
    if errors:
        raise SandboxUnavailable("; ".join(errors))
    return ReapResult(tuple(containers), tuple(volumes), tuple(folders))


def reap_quietly(
    host: "CommandHost", environ: Mapping[str, str], work_root: Path, prefix: str
) -> ReapResult | None:
    """`run_once`와 `open_session`이 시작할 때 부르는 정리. 그 앞말과 작업 폴더로 좁히고, 실패해도 경고만 남긴다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    try:
        return reap_sandboxes(host=host, environ=environ, work_root=work_root, prefix=prefix)
    except Exception:  # 정리의 실패가 실행을 막지 않는다. 실행 자신의 실패는 뒤의 docker 명령에서 드러난다
        _LOG.warning("sandbox reaper failed before the run; continuing", exc_info=True)
        return None


def _reap_containers(
    host: "CommandHost", now: float, prefix: str | None, alive: Callable[[object], bool], errors: list[str]
) -> tuple[list[str], set[str] | None]:
    """지운 컨테이너의 이름과, 정리 뒤에도 컨테이너가 남은 실행 이름들. 남은 것을 다 알 수 없으면 `None`."""
    listed = _try(host, ["docker", "ps", "--all", "--quiet", "--no-trunc", "--filter", f"label={LABEL}=1"])
    if listed is None or listed.returncode != 0:
        errors.append(f"cannot list sandbox containers: {_reason(listed)}")
        return [], None
    removed: list[str] = []
    running: set[str] | None = set()
    for container_id in listed.stdout.split():
        seen = _inspect(host, ["docker", "inspect", "--type", "container", container_id])
        if seen is None:
            # 그 사이에 사라졌을 수 있지만 가를 수 없다. 이번에는 실행 폴더를 지우지 않는다.
            running = None
            continue
        name = str(seen.get("Name", "")).lstrip("/")
        config = seen.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        matched = _CONTAINER.fullmatch(name)
        if not _ours(labels, matched, prefix) or not _stale(labels, now, alive):
            if matched and running is not None:
                running.add(matched.group("run"))
            continue
        done = _try(host, ["docker", "rm", "--force", container_id])
        if done is None or done.returncode != 0:
            _LOG.warning("cannot remove leftover sandbox container %s: %s", name, _reason(done))
            if running is not None:
                running.add(matched.group("run"))
            continue
        removed.append(name)
        _try(host, ["systemctl", "--user", "stop", f"sandbox-kill-{matched.group('run')}.timer"])
    return removed, running


def _reap_volumes(
    host: "CommandHost", now: float, prefix: str | None, alive: Callable[[object], bool], errors: list[str]
) -> list[str]:
    listed = _try(host, ["docker", "volume", "ls", "--quiet", "--filter", f"label={LABEL}=1"])
    if listed is None or listed.returncode != 0:
        errors.append(f"cannot list sandbox volumes: {_reason(listed)}")
        return []
    removed = []
    for volume in listed.stdout.split():
        matched = _VOLUME.fullmatch(volume)
        if not matched:
            continue
        seen = _inspect(host, ["docker", "volume", "inspect", volume])
        if seen is None or seen.get("Name") != volume:
            continue
        labels = seen.get("Labels")
        if not _ours(labels, matched, prefix) or not _stale(labels, now, alive):
            continue
        done = _try(host, ["docker", "volume", "rm", volume])  # --force 없이: 아직 붙은 볼륨은 지우지 않는다
        if done is None or done.returncode != 0:
            _LOG.warning("cannot remove leftover sandbox volume %s: %s", volume, _reason(done))
            continue
        removed.append(volume)
    return removed


def _reap_folders(
    work_root: Path, now: float, prefix: str | None, alive: Callable[[object], bool], running: set[str]
) -> list[str]:
    if not is_work_root(work_root):
        return []  # 없거나 이 도구의 것이 아니면 보지도 만들지도 않는다
    removed = []
    with hold_work_root(work_root):
        for folder in run_folders(work_root):
            if not _has_prefix(folder.name, prefix) or folder.name in running:
                continue  # 컨테이너가 남은 실행의 폴더는 그 몫을 세도록 둔다(3.4)
            owner = read_owner(folder)
            if owner is None:
                try:
                    age = now - os.lstat(folder).st_mtime
                except OSError:
                    continue
                if age < UNREADABLE_SECONDS:
                    continue
            elif run_is_live(owner, now, alive):
                continue
            try:
                shutil.rmtree(folder)
            except OSError:
                _LOG.warning("cannot remove leftover sandbox folder %s", folder, exc_info=True)
                continue
            removed.append(folder.name)
    return removed


def _ours(labels: object, matched: "re.Match[str] | None", prefix: str | None) -> bool:
    """우리 라벨이 있고 이름이 실행 이름 꼴이며 앞말이 꼭 맞는지."""
    if not isinstance(labels, dict) or labels.get(LABEL) != "1" or matched is None:
        return False
    return _has_prefix(matched.group("run"), prefix)


def _has_prefix(run: str, prefix: str | None) -> bool:
    """실행 이름이 꼭 `<prefix>-<32자리 16진수>`인지(`iso`가 `iso-test-…`를 고르지 않음). 앞말이 없으면 참."""
    return prefix is None or run[: -RUN_SUFFIX_LENGTH] == prefix


def _stale(labels: Mapping[str, Any], now: float, alive: Callable[[object], bool]) -> bool:
    text = labels.get(DEADLINE_LABEL)
    try:
        deadline = int(text) if isinstance(text, str) else None
    except ValueError:
        deadline = None
    if deadline is None:
        return True  # 마감을 읽지 못하는 우리 것은 마감이 지난 것으로 본다(7.1)
    return not run_is_live({"deadline": deadline, "owner": labels.get(OWNER_LABEL)}, now, alive)


def _inspect(host: "CommandHost", args: Sequence[str]) -> dict[str, Any] | None:
    seen = _try(host, args)
    if seen is None or seen.returncode != 0:
        return None
    try:
        data = json.loads(seen.stdout)
    except ValueError:
        return None
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        return data[0]
    return None


def _try(host: "CommandHost", args: Sequence[str]) -> "CommandResult | None":
    try:
        return host.run(list(args), timeout=_SECONDS)
    except OSError:
        return None


def _reason(result: "CommandResult | None") -> str:
    if result is None:
        return "docker is not available"
    lines = result.stderr.strip().splitlines()
    return lines[-1] if lines else f"exit {result.returncode}"
