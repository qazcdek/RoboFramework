"""docker 인자 만들기와 한 번 돌리기(`run_once`).

docker와 systemd-run은 셸 없이 새 프로세스로 부른다. 테스트는 `CommandHost`를 가짜로 넘긴다.

@doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
"""

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Protocol

from . import holder
from .errors import (
    SandboxCrashed,
    SandboxError,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxRefused,
    SandboxTimeout,
    SandboxUnavailable,
)
from .folders import OutputArchive, RunFolder, claim_work_root, unpack_outputs
from .limits import SANDBOX_IMAGE, SandboxLimits, SandboxSpec, check_work_root, require_host, require_image_name
from .owners import owner_mark, reserve_run
from .reaper import DEADLINE_LABEL, LABEL, OWNER_LABEL, reap_quietly

SANDBOX_USER = "65534:65534"
GRACE_SECONDS = 30
COMMAND_SECONDS = 120.0
HOLDER_SECONDS = 120.0
HOLDER_MEMORY_MB = 256
HOLDER_CPUS = 1.0
TAIL_BYTES = 4096
# SIGKILL로 끝난 종료 코드. 메모리 한도로 죽은 것도 이것이다.
KILLED_CODE = 137
# 137의 까닭을 더 찾는 시간(4.5)과, 끊긴 만들기가 늦게 만든 컨테이너를 보는 시간(4.2의 4단계).
KILLED_WAIT_SECONDS = 2.0
LATE_CREATE_SECONDS = 3.0
_LOOK_SECONDS = 0.2
REMOVE_TRIES = 3
_REMOVE_PAUSE_SECONDS = 0.5
_TIMED_OUT = 124
_MiB = 1024 * 1024
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
_VOLUME_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}")
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandResult:
    """짧은 명령 하나의 결과.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    returncode: int
    stdout: str = ""
    stderr: str = ""


class SandboxProcess(Protocol):
    """`docker start --attach`로 붙은 프로세스의 모양(`subprocess.Popen`과 같음).

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    stdin: IO[bytes] | None
    stdout: IO[bytes] | None
    stderr: IO[bytes] | None

    def wait(self, timeout: float | None = None) -> int: ...

    def kill(self) -> None: ...


class CommandHost:
    """docker와 systemd를 부르는 호스트. 테스트는 같은 세 메서드를 가진 가짜를 넘긴다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    def run(self, args: Sequence[str], timeout: float = COMMAND_SECONDS) -> CommandResult:
        """짧은 명령. 실행 파일이 없으면 `FileNotFoundError`를 그대로 낸다."""
        try:
            done = subprocess.run(  # 인자 목록으로 부르고 셸을 쓰지 않는다
                list(args), capture_output=True, text=True, errors="replace", check=False, timeout=timeout
            )  # 커널 기록에는 안쪽이 정한 프로세스 이름이 있어 UTF-8이 아닐 수 있다
        except subprocess.TimeoutExpired as error:
            return CommandResult(_TIMED_OUT, "", f"{args[0]} timed out after {error.timeout}s")
        return CommandResult(done.returncode, done.stdout, done.stderr)

    def spawn(self, args: Sequence[str]) -> SandboxProcess:
        """표준 입출력을 잇고 오래 도는 명령."""
        return subprocess.Popen(  # 인자 목록으로 부르고 셸을 쓰지 않는다
            list(args), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )

    def memory_available(self) -> int:
        """호스트의 쓸 수 있는 메모리(바이트, `/proc/meminfo`의 `MemAvailable`). 모르면 -1."""
        try:
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass
        return -1


@dataclass(frozen=True)
class SandboxResult:
    """한 번 돌리기의 결과. 실패는 예외이므로 `status`는 늘 `done`이다.

    `outputs`는 4.6의 방법으로 꺼낸 파일, `skipped`는 꺼내지 않은 항목의 이름이다.
    `stdout_tail`과 `stderr_tail`은 끝의 4KB에서 제어 문자를 지운 것이고 믿지 않는 글이다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """

    status: str
    exit_code: int
    elapsed_seconds: float
    outputs: Mapping[str, bytes]
    skipped: tuple[str, ...]
    stdout_tail: str
    stderr_tail: str


def sandbox_labels(deadline: int, owner: str) -> dict[str, str]:
    """샌드박스의 컨테이너와 볼륨에 다는 라벨 셋(3.5).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    return {LABEL: "1", DEADLINE_LABEL: str(int(deadline)), OWNER_LABEL: owner}


def clean_text(data: bytes) -> str:
    """믿지 않는 출력을 글로 바꾼다. 줄바꿈과 탭을 뺀 제어 문자와 형식 문자(방향 바꾸기 등)를 지운다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    text = data.decode("utf-8", errors="replace")
    return "".join(
        char for char in text
        if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Co")
    )


def image_id(name: str = SANDBOX_IMAGE, *, host: CommandHost | None = None) -> str:
    """이름표가 지금 가리키는 이미지의 ID(`sha256:…`). `SandboxSpec.image`에 주면 이름표를 옮겨도 그 이미지로만 돈다.

    이 컴퓨터의 docker에만 묻는다. 이미지가 없으면 `SandboxUnavailable`, 이름의 꼴이 틀리면 `SandboxRefused`다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    require_image_name(name)
    found = _call(host or CommandHost(), ["docker", "image", "inspect", "--format", "{{.Id}}", name])
    if found.returncode != 0:
        raise SandboxUnavailable(f"cannot find the image {name}: {_last_line(found.stderr)}")
    value = found.stdout.strip()
    if not _IMAGE_ID.fullmatch(value):
        raise SandboxUnavailable(f"docker gave no image ID for {name}")
    return value


def volume_create_args(volume: str, limits: SandboxLimits, labels: Mapping[str, str]) -> list[str]:
    """출력 볼륨을 만드는 인자(3.4). 크기와 파일 수를 커널(tmpfs)이 막는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    _require_volume_name(volume)
    options = f"size={limits.output_mb}m,nr_inodes={limits.max_files + 1},uid=65534,gid=65534,mode=0700"
    args = [
        "docker", "volume", "create",
        "--driver", "local",
        "--opt", "type=tmpfs",
        "--opt", "device=tmpfs",
        "--opt", f"o={options}",
    ]
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    return args + [volume]


def docker_create_args(
    spec: SandboxSpec, folder: RunFolder, labels: Mapping[str, str], volume: str | None
) -> list[str]:
    """샌드박스 컨테이너의 `docker create` 인자(3.2). 붙임은 `in`, `code`(읽기 전용)와 출력 볼륨뿐이다.

    `volume`이 `None`이면(세션, 4.3) 출력 볼륨을 붙이지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    limits = spec.limits
    memory = f"{limits.memory_mb}m"
    file_bytes = limits.file_mb * _MiB
    args = [
        "docker", "create",
        "--pull", "never",  # 없는 이미지의 이름을 밖(Docker Hub)에 묻지 않는다
        "--name", folder.name,
        "--interactive",
        "--init",
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", SANDBOX_USER,
        "--pids-limit", str(limits.pids),
        "--memory", memory,
        "--memory-swap", memory,
        "--cpus", f"{limits.cpus:g}",
        "--ulimit", f"fsize={file_bytes}:{file_bytes}",
        "--tmpfs", f"/tmp:rw,nosuid,nodev,size={limits.tmp_mb}m,mode=1777",
        "--log-driver", "none",
        "--runtime", spec.runtime,
        "--workdir", "/code",
        "--env", "HOME=/tmp",
    ]
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    args += _binds(folder, (("in", folder.input_dir), ("code", folder.code_dir)))
    if volume is not None:
        args += ["--mount", _volume_mount(volume, read_only=False)]
    if limits.gpu:
        args += ["--gpus", "device=0", "--env", "NVIDIA_DRIVER_CAPABILITIES=compute"]
    args += ["--entrypoint", spec.command[0], spec.image, *spec.command[1:]]
    return args


def holder_create_args(
    spec: SandboxSpec, name: str, volume: str, labels: Mapping[str, str]
) -> list[str]:
    """출력 볼륨을 읽기 전용으로 붙잡는 도우미 컨테이너의 인자(3.4, 4.6).

    샌드박스보다 먼저 시작해 볼륨이 샌드박스가 끝난 뒤에도 남게 하고, 표준 입력이 닫히면 꺼낸다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    limits = spec.limits
    settings = json.dumps({
        "folder": "/out",
        "names": list(spec.outputs),
        "max_files": limits.max_files,
        "file_bytes": limits.file_mb * _MiB,
        "max_bytes": limits.output_mb * _MiB,
    })
    args = [
        "docker", "create",
        "--pull", "never",
        "--name", name,
        "--interactive",
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", SANDBOX_USER,
        "--pids-limit", "16",
        "--memory", f"{HOLDER_MEMORY_MB}m",
        "--memory-swap", f"{HOLDER_MEMORY_MB}m",
        "--cpus", f"{min(HOLDER_CPUS, limits.cpus):g}",
        "--log-driver", "none",
        "--runtime", spec.runtime,
        "--workdir", "/",
    ]
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    args += ["--mount", _volume_mount(volume, read_only=True)]
    source = Path(holder.__file__).read_text(encoding="utf-8")
    args += ["--entrypoint", "python", spec.image, "-I", "-c", source, settings]
    return args


def run_once(
    spec: SandboxSpec,
    request: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    host: CommandHost | None = None,
    clock: Callable[[], float] = time.monotonic,
    poll_seconds: float = 1.0,
) -> SandboxResult:
    """`request`를 JSON 한 줄로 넘겨 한 번 돌리고, 출력 볼륨에서 꺼내고, 컨테이너와 볼륨과 폴더를 치운다.

    차례: 검사(주인을 가를 수 있는지 포함) → 실행 폴더 → 출력 볼륨 → 도우미와 샌드박스의 `docker create`(ID) → ID로 죽이는 일회 타이머
    → 도우미 시작(준비 바이트) → 샌드박스 시작 → 끝나면 도우미가 꺼냄. 어떤 실패도 `SandboxError`의
    하위 예외이고, 그때도 컨테이너, 타이머, 볼륨, 실행 폴더를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    env = os.environ if environ is None else environ
    host = host or CommandHost()
    try:
        line = json.dumps(dict(request), allow_nan=False, ensure_ascii=False) + "\n"
    except (TypeError, ValueError) as error:
        raise SandboxRefused(f"request is not plain JSON: {error}") from error
    require_host(env)
    work_root = check_work_root(spec.work_root, env)
    owner = owner_mark()  # 주인을 가를 수 없는 곳(Linux가 아님)이면 아무것도 만들거나 치우기 전에 멈춘다
    limits = spec.limits
    try:
        claim_work_root(work_root)
    except OSError as error:
        raise SandboxUnavailable(f"cannot prepare {work_root}: {error}") from error
    reap_quietly(host, env, work_root, spec.name_prefix)
    name = f"{spec.name_prefix}-{uuid.uuid4().hex}"
    run = _Run(host, name, limits.memory_mb + HOLDER_MEMORY_MB)
    deadline = int(time.time() + limits.wall_seconds + GRACE_SECONDS + HOLDER_SECONDS)
    labels = sandbox_labels(deadline, owner)
    folder = _reserve_folder(spec, work_root, run, run.owner(deadline, owner))
    try:
        run.volume_made = True  # 부르기 전에 적는다. 도중에 끊겨도 만들어졌을 수 있다
        made = _call(host, volume_create_args(run.volume, limits, labels))
        if made.returncode != 0:
            raise SandboxUnavailable(f"docker volume create failed: {_last_line(made.stderr)}")
        run.holder_id = _create(host, holder_create_args(spec, run.holder_name, run.volume, labels), run)
        run.sandbox_id = _create(host, docker_create_args(spec, folder, labels, run.volume), run)
        folder.write_owner(run.owner(deadline, owner))
        run.timer = f"sandbox-kill-{name}"
        seconds = limits.wall_seconds + GRACE_SECONDS + HOLDER_SECONDS
        armed = _call(host, _timer_args(run.timer, [run.sandbox_id, run.holder_id], seconds))
        if armed.returncode != 0:
            run.forget_timer(armed)
            raise SandboxUnavailable(f"cannot arm the outer time limit: {_last_line(armed.stderr)}")
        return _attach(spec, run, line, clock, poll_seconds)
    except SandboxError:
        raise
    except OSError as error:
        raise SandboxUnavailable(f"sandbox run failed: {error}") from error
    finally:
        run.discard()


def _reserve_folder(spec: SandboxSpec, work_root: Path, run: "_Run", owner: Mapping[str, object]) -> RunFolder:
    """메모리 자리를 잡으며 실행 폴더를 만들고(잠금 안), 코드와 입력을 복사한다(잠금 밖). `run.folder`에 둔다.

    자리가 모자라면 `SandboxUnavailable`이고 아무것도 남지 않는다. 호스트 쪽의 `OSError`도 `SandboxUnavailable`.
    """
    try:
        folder = reserve_run(
            work_root, run.name, owner=owner, memory_mb=run.memory_mb, available=run.host.memory_available(),
        )
    except OSError as error:
        raise SandboxUnavailable(f"cannot reserve the run folder: {error}") from error
    folder.fill(code_source=spec.code_source, inputs=spec.inputs)
    run.folder = folder
    return folder


class _Run:
    """한 번의 실행이 만든 것(이름, ID, 볼륨, 타이머, 폴더, 메모리 몫)과 그 정리."""

    def __init__(self, host: CommandHost, name: str, memory_mb: int = 0) -> None:
        self.host = host
        self.name = name
        self.memory_mb = memory_mb
        self.volume = f"{name}-out"
        self.holder_name = f"{name}-hold"
        self.volume_made = False
        self.holder_id: str | None = None
        self.sandbox_id: str | None = None
        self.creating: str | None = None  # 만들기를 불렀으나 ID를 받지 못한 이름
        self.creating_unsure = False  # 만들기가 도중에 끊겨 늦게 생길 수 있다
        self.timer: str | None = None
        self.folder: RunFolder | None = None
        self.processes: list[SandboxProcess] = []

    def owner(self, deadline: int, owner: str) -> dict[str, object]:
        return {
            "name": self.name, "container_id": self.sandbox_id, "holder_id": self.holder_id,
            "volume": self.volume, "deadline": deadline, "owner": owner, "memory_mb": self.memory_mb,
        }

    def forget_timer(self, armed: CommandResult) -> None:
        """걸지 못한 타이머를 잊는다. 시간 한도로 끊겼으면 걸렸을 수 있으므로 거둘 때 멈추게 둔다."""
        if armed.returncode != _TIMED_OUT:
            self.timer = None

    def discard(self) -> None:
        """컨테이너(ID로), 볼륨을 거두고, 컨테이너가 모두 지워졌을 때만 타이머와 실행 폴더를 거둔다(4.2의 9단계).

        `docker rm`이 실패하면 타이머(마감에 ID로 죽임)와 실행 폴더(`owner.json`)를 남겨 정리(4.4)가 치우게 한다.
        실패해도 예외를 내지 않는다.
        """
        try:
            removed_all, is_stuck = True, False
            try:
                for container in (self.sandbox_id, self.holder_id):
                    if container is not None and not _remove(self.host, container):
                        removed_all = False
                if self.creating is not None and not _remove_unnamed(self.host, self.creating, self.creating_unsure):
                    removed_all = False
            except _DockerStuck:  # 부를 때마다 시간 한도만큼 막히므로 나머지도 부르지 않는다
                removed_all, is_stuck = False, True
            for process in self.processes:  # 컨테이너가 지워졌으므로 docker CLI도 곧 끝난다
                _stop(process)
            if self.volume_made and not is_stuck:
                removed = _quiet(self.host, ["docker", "volume", "rm", "--force", self.volume])
                if removed is None or removed.returncode != 0:
                    _LOG.warning("sandbox volume %s was not removed; leaving it for the reaper", self.volume)
            if not removed_all:
                _LOG.warning("sandbox %s was not removed; leaving its timer and folder for the reaper", self.name)
                return
            if self.timer is not None:
                _quiet(self.host, ["systemctl", "--user", "stop", f"{self.timer}.timer"])
            if self.folder is not None:
                shutil.rmtree(self.folder.root)
        except Exception:  # 정리 실패가 원래의 결과나 예외를 가리지 않게 한다
            _LOG.warning("sandbox cleanup of %s failed; leaving it for the reaper", self.name, exc_info=True)


def _attach(spec: SandboxSpec, run: _Run, line: str, clock: Callable[[], float], poll_seconds: float) -> SandboxResult:
    limits = spec.limits
    host = run.host
    assert run.sandbox_id is not None and run.holder_id is not None
    holding = _spawn(host, ["docker", "start", "--attach", "--interactive", run.holder_id], run)
    if not _ready(holding):
        raise SandboxUnavailable("the output holder did not start")
    began = time.time()
    started = clock()
    process = _spawn(host, ["docker", "start", "--attach", "--interactive", run.sandbox_id], run)
    out = _Collector(process.stdout, limits.stdout_kb * 1024)
    err = _Collector(process.stderr, limits.stdout_kb * 1024)
    threading.Thread(target=_feed, args=(process.stdin, line.encode("utf-8")), daemon=True).start()
    reason: str | None = None
    while True:
        try:
            exit_code = process.wait(timeout=poll_seconds)
            break
        except subprocess.TimeoutExpired:
            pass
        if clock() - started > limits.wall_seconds:
            reason = "timeout"
        elif out.over or err.over:
            reason = "stdout"
        if reason is not None:
            _call(host, ["docker", "kill", run.sandbox_id])
            exit_code = _stop(process)
            break
    elapsed = clock() - started
    out.finish()
    err.finish()
    if reason == "timeout":
        raise SandboxTimeout(f"sandbox ran longer than {limits.wall_seconds}s")
    if reason == "stdout" or out.over or err.over:
        raise SandboxOutputTooLarge("sandbox stdout or stderr exceeded its limit")
    state, over_memory = _end_state(host, run.sandbox_id, began)
    if over_memory:
        raise SandboxMemoryExceeded(
            f"sandbox exceeded {limits.memory_mb}MB (files in /out and /tmp count toward it)"
        )
    code = state.get("ExitCode", exit_code)
    exit_code = code if isinstance(code, int) and not isinstance(code, bool) else exit_code
    archive = _take_outputs(spec, holding)
    if archive.full:
        raise SandboxOutputTooLarge("the output volume filled up or the outputs exceeded their limits")
    if exit_code != 0:
        raise SandboxCrashed(exit_code, clean_text(err.tail()))
    return SandboxResult(
        "done", exit_code, elapsed, archive.outputs, archive.skipped,
        clean_text(out.tail()), clean_text(err.tail()),
    )


def _take_outputs(spec: SandboxSpec, holding: SandboxProcess) -> OutputArchive:
    """도우미의 표준 입력을 닫아 꺼내기를 시작하고 tar를 읽는다. 오래 걸리면 도우미를 죽인다."""
    limits = spec.limits
    if holding.stdin is not None:
        try:
            holding.stdin.close()
        except OSError:
            pass
    watchdog = threading.Timer(HOLDER_SECONDS, holding.kill)
    watchdog.start()
    try:
        if holding.stdout is None:
            raise SandboxUnavailable("the output holder has no output stream")
        archive = unpack_outputs(
            holding.stdout,  # type: ignore[arg-type]
            names=spec.outputs,
            max_files=limits.max_files,
            max_bytes=limits.output_mb * _MiB,
            file_bytes=limits.file_mb * _MiB,
        )
    finally:
        watchdog.cancel()
    return archive


class _Collector:
    """한 줄기의 출력을 읽으며 세고 끝의 4KB만 남긴다."""

    def __init__(self, stream: IO[bytes] | None, limit: int) -> None:
        self.limit = limit
        self.count = 0
        self.over = False
        self._tail = b""
        self._thread = threading.Thread(target=self._read, args=(stream,), daemon=True)
        self._thread.start()

    def _read(self, stream: IO[bytes] | None) -> None:
        if stream is None:
            return
        try:
            while chunk := stream.read1(65536):  # type: ignore[attr-defined]
                self.count += len(chunk)
                if self.count > self.limit:
                    self.over = True
                self._tail = (self._tail + chunk)[-TAIL_BYTES:]
        except (OSError, ValueError):
            pass

    def finish(self) -> None:
        self._thread.join(timeout=10)

    def tail(self) -> bytes:
        return self._tail


def _ready(holding: SandboxProcess, timeout: float = 60.0) -> bool:
    """도우미가 볼륨을 붙잡고 준비 바이트를 썼는지 기다린다."""
    got: list[bytes] = []

    def read() -> None:
        try:
            if holding.stdout is not None:
                got.append(holding.stdout.read(len(holder.READY)))
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    return got == [holder.READY]


def _feed(stream: IO[bytes] | None, data: bytes) -> None:
    if stream is None:
        return
    try:
        stream.write(data)
        stream.close()
    except (BrokenPipeError, OSError, ValueError):
        pass  # 컨테이너가 표준 입력을 읽지 않고 끝났다


def _stop(process: SandboxProcess) -> int:
    try:
        return process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            return process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return -9


def _spawn(host: CommandHost, args: Sequence[str], run: _Run) -> SandboxProcess:
    try:
        process = host.spawn(args)
    except FileNotFoundError as error:
        raise SandboxUnavailable("docker not found") from error
    run.processes.append(process)
    return process


def _create(host: CommandHost, args: list[str], run: _Run) -> str:
    """만들고 ID를 돌려준다. ID를 받지 못하면(예외로 끊긴 때도) 이름을 `run.creating`에 남겨 거둘 때 지우게 한다."""
    run.creating = args[args.index("--name") + 1]  # 이 실행만의 무작위 이름이다
    run.creating_unsure = True
    created = _call(host, args)
    # 시간 한도나 신호로 끊긴 CLI는 답을 받지 못한 것이라, 컨테이너가 뒤늦게 생길 수 있다.
    run.creating_unsure = created.returncode == _TIMED_OUT or created.returncode < 0
    if created.returncode != 0:
        raise SandboxUnavailable(f"docker create failed: {_last_line(created.stderr)}")
    words = created.stdout.split()
    if not words:
        raise SandboxUnavailable("docker create printed no container ID")
    run.creating = None
    return words[-1]


class _DockerStuck(Exception):
    """`docker rm`이 시간 한도로 끊겼다. 거두기를 그만두고 정리(4.4)에 맡긴다."""


def _remove(host: CommandHost, container: str) -> bool:
    """컨테이너를 지운다. 다른 지우기와 겹쳐 거절되면 잠깐 쉬고 다시 부른다(없는 것은 지워진 것이다).

    시간 한도로 끊겼으면 docker가 멈춘 것이라 다시 부르지 않고 `_DockerStuck`을 낸다.
    """
    for attempt in range(REMOVE_TRIES):
        if attempt:
            time.sleep(_REMOVE_PAUSE_SECONDS)
        removed = _quiet(host, ["docker", "rm", "--force", container])
        if removed is None:
            return False
        if removed.returncode == _TIMED_OUT:
            raise _DockerStuck
        if removed.returncode == 0:
            return True
    return False


def _remove_unnamed(host: CommandHost, name: str, unsure: bool) -> bool:
    """ID를 받지 못한 컨테이너를 이름으로 지운다. `unsure`면 늦게 생기는 것까지 잠깐 거듭 본다."""
    until = time.monotonic() + (LATE_CREATE_SECONDS if unsure else 0.0)
    while True:
        removed = _quiet(host, ["docker", "rm", "--force", name])
        if removed is None:
            return True  # docker를 부르지 못한다. 만들지도 못했다
        if removed.returncode == _TIMED_OUT:
            raise _DockerStuck
        if removed.returncode != 0:
            return _remove(host, name)
        if removed.stdout.strip() or time.monotonic() >= until:  # 지웠을 때만 이름을 쓴다
            return True
        time.sleep(_LOOK_SECONDS)


def _end_state(host: CommandHost, container_id: str, began: float) -> tuple[dict[str, Any], bool]:
    """끝난 컨테이너의 `State`와, 메모리 한도로 죽었는지(4.5). 우리가 죽이지 않은 끝에만 부른다.

    Docker가 메모리 부족을 드물게 놓치므로, 137인데 `OOMKilled`가 거짓이면 커널 기록과 `State`를 잠깐 더 본다.
    `began`은 샌드박스를 시작한 유닉스 초다.
    """
    state = _state(host, container_id)
    until = time.monotonic() + KILLED_WAIT_SECONDS
    while not state.get("OOMKilled"):
        if state.get("ExitCode") != KILLED_CODE:
            return state, False
        if _kernel_saw_memory_kill(host, container_id, began):
            return state, True
        if time.monotonic() >= until:
            return state, False
        time.sleep(_LOOK_SECONDS)
        state = _state(host, container_id)
    return state, True


def _kernel_saw_memory_kill(host: CommandHost, container_id: str, began: float) -> bool:
    """커널 기록에 이 컨테이너의 메모리 한도로 죽인 줄이 있는지. 읽지 못하면 거짓(모름)이다."""
    if not _CONTAINER_ID.fullmatch(container_id):
        return False
    found = _quiet(host, [
        "journalctl", "--dmesg", "--no-pager", "--quiet", "--output", "cat",
        "--since", f"@{int(began) - 60}", "--grep", container_id,
    ], timeout=10.0)
    if found is None or found.returncode != 0:
        return False
    line = re.compile(rf"oom-kill:constraint=CONSTRAINT_MEMCG,.*\boom_memcg=[^,]*{container_id}[^,]*,task_memcg=.*")
    return any(line.match(text) for text in found.stdout.splitlines())


def _state(host: CommandHost, container_id: str) -> dict[str, Any]:
    result = _call(host, ["docker", "inspect", "--format", "{{json .State}}", container_id])
    if result.returncode != 0:
        raise SandboxUnavailable(f"docker inspect failed: {_last_line(result.stderr)}")
    try:
        state = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SandboxUnavailable("docker inspect returned no state") from error
    return state if isinstance(state, dict) else {}


def _timer_args(unit: str, container_ids: Sequence[str], seconds: float) -> list[str]:
    docker = shutil.which("docker") or "/usr/bin/docker"
    return [
        "systemd-run", "--user", "--quiet", "--collect",
        "--unit", unit,
        f"--on-active={int(seconds) + 1}s",
        "--timer-property=AccuracySec=1s",
        docker, "kill", *container_ids,
    ]


def _call(host: CommandHost, args: Sequence[str], timeout: float = COMMAND_SECONDS) -> CommandResult:
    try:
        return host.run(args, timeout)
    except FileNotFoundError as error:
        raise SandboxUnavailable(f"{args[0]} not found") from error


def _quiet(host: CommandHost, args: Sequence[str], timeout: float = COMMAND_SECONDS) -> CommandResult | None:
    try:
        return host.run(args, timeout)
    except OSError:
        return None


def _binds(folder: RunFolder, items: Sequence[tuple[str, Path]]) -> list[str]:
    args: list[str] = []
    root = Path(os.path.realpath(folder.root))
    for target, source in items:
        real = Path(os.path.realpath(source))
        if real.parent != root or real.name != target or "docker.sock" in str(real):
            raise SandboxRefused(f"refusing to mount {source}")
        if any(char in str(real) for char in ",:\n\r\x00"):
            raise SandboxRefused(f"cannot mount a path with ',' or ':': {source}")
        args += ["--mount", f"type=bind,source={real},target=/{target},readonly"]
    return args


def _volume_mount(volume: str, *, read_only: bool) -> str:
    _require_volume_name(volume)
    return f"type=volume,source={volume},target=/out" + (",readonly" if read_only else "")


def _require_volume_name(volume: str) -> None:
    if not _VOLUME_NAME.fullmatch(volume):
        raise SandboxRefused(f"bad volume name {volume!r}")


def _last_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return clean_text((lines[-1] if lines else "(no message)").encode("utf-8"))[:500]
