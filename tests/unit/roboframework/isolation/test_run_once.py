"""한 번 돌리기(7절 4단계)를 가짜 docker와 systemd로 본다. 진짜 docker를 부르지 않는다.

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import io
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from roboframework.isolation import (
    CommandHost,
    CommandResult,
    SandboxCrashed,
    SandboxError,
    SandboxLimits,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxRefused,
    SandboxSpec,
    SandboxTimeout,
    SandboxUnavailable,
    pack_outputs,
    run_once,
)
from roboframework.isolation import owners
from roboframework.isolation.docker import DEADLINE_LABEL, LABEL, OWNER_LABEL

# 이 도구는 Linux에서만 돈다. 다른 곳에서는 주인을 가르지 못해 시작하지 않으므로(`SandboxUnavailable`), 아래 시험은 뜻이 없다.
# Linux에서 /proc를 읽지 못하면 건너뛰지 않고 실패한다.
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the sandbox needs Linux: it reads owners from /proc")

SANDBOX_ID = "5a" * 32
HOLDER_ID = "40" * 32


class _Stdin:
    def __init__(self) -> None:
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data += data

    def close(self) -> None:
        self.closed = True


class _HolderOut(io.RawIOBase):
    """도우미의 표준 출력: 준비 바이트, 표준 입력이 닫힌 뒤에는 가짜 볼륨을 꺼낸 tar."""

    def __init__(self, host: "FakeHost", stdin: _Stdin) -> None:
        self.host = host
        self.stdin = stdin
        self.ready_sent = False
        self.body: io.BytesIO | None = None

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if not self.ready_sent:
            if not self.host.holder_ready:
                return 0
            self.ready_sent = True
            buffer[:1] = b"R"
            return 1
        if self.body is None:
            assert self.stdin.closed, "outputs were read before the holder's stdin was closed"
            if self.host.archive is not None:
                self.body = io.BytesIO(self.host.archive)
            else:
                packed = io.BytesIO()
                limits = self.host.limits
                pack_outputs(
                    str(self.host.volume_dir), self.host.names, limits.max_files,
                    limits.file_mb << 20, limits.output_mb << 20, packed,
                )
                self.body = io.BytesIO(packed.getvalue())
        data = self.body.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


class FakeProcess:
    """`docker start --attach`의 흉내. `hang`이면 죽일 때까지 끝나지 않고, 기다릴 때마다 가짜 시계를 민다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    def __init__(self, host: "FakeHost", stdout, stderr: bytes, code: int, hang: bool) -> None:
        self.host = host
        self.stdin = _Stdin()
        self.stdout = stdout if stdout is not None else io.BytesIO(b"")
        self.stderr = io.BytesIO(stderr)
        self.code = code
        self.hang = hang
        self.killed = False

    def wait(self, timeout: float | None = None) -> int:
        if self.hang and not self.killed:
            self.host.now += timeout or 0
            raise subprocess.TimeoutExpired("docker", timeout or 0)
        return 137 if self.killed else self.code

    def kill(self) -> None:
        self.killed = True


class FakeHost:
    """docker와 systemd의 흉내. 받은 명령을 모두 적고, 출력 볼륨은 임시 폴더로 흉내 낸다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    def __init__(self, tmp_path: Path) -> None:
        self.calls: list[list[str]] = []
        self.now = 0.0
        self.memory = 1 << 40
        self.fail: dict[str, CommandResult] = {}
        self.missing: set[str] = set()
        self.state: dict = {"ExitCode": 0, "OOMKilled": False}
        self.behave: Callable[[Path], tuple[bytes, bytes, int]] = lambda out: (b"", b"", 0)
        self.hang = False
        self.volume_dir = tmp_path / "fake-volume"
        self.volume_dir.mkdir()
        self.holder_ready = True
        self.archive: bytes | None = None
        self.limits = SandboxLimits()
        self.names: tuple[str, ...] = ()
        self.sandbox: FakeProcess | None = None
        self.labels: dict[str, dict[str, str]] = {}
        self.reaps: list[list[str]] = []  # 시작할 때의 정리(3.5)가 부른 목록 명령

    def run(self, args: Sequence[str], timeout: float = 0) -> CommandResult:
        args = list(args)
        if _key(args) in ("docker ps", "docker volume ls"):
            self.reaps.append(args)  # 남은 것이 없는 정리
            return CommandResult(0)
        self.calls.append(args)
        if args[0] in self.missing:
            raise FileNotFoundError(args[0])
        key = _key(args)
        if key in self.fail:
            return self.fail[key]
        labels = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
        if key == "docker volume create":
            self.labels["volume"] = labels
        if key == "docker create":
            holder = "--workdir" in args and args[args.index("--workdir") + 1] == "/"
            self.labels["holder" if holder else "sandbox"] = labels
            return CommandResult(0, (HOLDER_ID if holder else SANDBOX_ID) + "\n")
        if key == "docker kill" and self.sandbox is not None:
            self.sandbox.kill()
        if key == "docker inspect":
            return CommandResult(0, json.dumps(self.state))
        return CommandResult(0)

    def spawn(self, args: Sequence[str]) -> FakeProcess:
        args = list(args)
        self.calls.append(args)
        if args[-1] == HOLDER_ID:
            process = FakeProcess(self, None, b"", 0, False)
            stdin = _Stdin()
            process.stdin = stdin
            process.stdout = io.BufferedReader(_HolderOut(self, stdin))
            return process
        stdout, stderr, code = self.behave(self.volume_dir)
        self.sandbox = FakeProcess(self, io.BytesIO(stdout), stderr, code, self.hang)
        return self.sandbox

    def memory_available(self) -> int:
        return self.memory

    def names_called(self) -> list[str]:
        return [_key(call) for call in self.calls]


def _key(args: list[str]) -> str:
    if args[0] == "systemd-run":
        return "systemd-run"
    if args[:2] == ["docker", "volume"]:
        return " ".join(args[:3])
    return " ".join(args[:2])


@pytest.fixture
def host(tmp_path) -> FakeHost:
    """빈 가짜 호스트.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    return FakeHost(tmp_path)


def _work(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox"


def _spec(tmp_path: Path, **limits) -> SandboxSpec:
    code = tmp_path / "agent"
    code.mkdir(exist_ok=True)
    (code / "main.py").write_text("pass\n")
    return SandboxSpec(
        image="roboframework-collection:local",
        command=("python", "main.py"),
        code_source=code,
        work_root=_work(tmp_path),
        limits=SandboxLimits(**({"wall_seconds": 10, "answer_seconds": 5} | limits)),
    )


def _run(tmp_path: Path, host: FakeHost, spec: SandboxSpec | None = None, request: dict | None = None):
    spec = spec or _spec(tmp_path)
    host.limits = spec.limits
    host.names = spec.outputs
    env = {"HOME": str(tmp_path / "home")}
    return run_once(
        spec, request or {"v": 1}, environ=env, host=host, clock=lambda: host.now, poll_seconds=1.0,
    )


def _left(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in _work(tmp_path).iterdir() if p.name not in (".roboframework-sandbox", ".lock"))


def test_success_reads_outputs_and_cleans_up(tmp_path, host) -> None:
    """됨: 요청을 한 줄로 넘기고, 도우미가 꺼낸 정한 일반 파일을 받고, 컨테이너·타이머·볼륨·폴더를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    def behave(out: Path) -> tuple[bytes, bytes, int]:
        (out / "result.json").write_text('{"score": 1}')
        (out / "notes.txt").write_text("skip me")
        return b"hello\n", b"warn\x1b[0m\n", 0

    host.behave = behave
    result = _run(tmp_path, host, request={"v": 1, "day": "2027-01-05"})
    assert result.status == "done" and result.exit_code == 0
    assert result.outputs == {"result.json": b'{"score": 1}'} and result.skipped == ("notes.txt",)
    assert result.stdout_tail == "hello\n" and result.stderr_tail == "warn[0m\n"
    assert json.loads(host.sandbox.stdin.data) == {"v": 1, "day": "2027-01-05"}
    assert host.names_called() == [
        "docker volume create", "docker create", "docker create", "systemd-run",
        "docker start", "docker start", "docker inspect",
        "docker rm", "docker rm", "docker volume rm", "systemctl --user",
    ]
    assert _left(tmp_path) == []


def test_order_names_labels_and_kill_by_id(tmp_path, host) -> None:
    """이름은 앞말과 무작위 값이고, 도우미가 샌드박스보다 먼저 시작하며, 타이머와 지우기는 ID로 한다. 볼륨과 두 컨테이너에 같은 라벨.

    @doc: knowledge/semantic/design/Isolation.md#71-구현-때-볼-것
    """
    _run(tmp_path, host)
    volume = host.calls[0][-1]
    name = volume.removesuffix("-out")
    assert name.startswith("rf-sandbox-") and len(name) == len("rf-sandbox-") + 32
    holder, sandbox = host.calls[1], host.calls[2]
    assert holder[holder.index("--name") + 1] == f"{name}-hold"
    assert sandbox[sandbox.index("--name") + 1] == name
    timer = host.calls[3]
    assert timer[timer.index("--unit") + 1] == f"sandbox-kill-{name}"
    assert "--timer-property=AccuracySec=1s" in timer and "--on-active=161s" in timer
    assert timer[-3:] == ["kill", SANDBOX_ID, HOLDER_ID]
    assert host.calls[4][-1] == HOLDER_ID and host.calls[5][-1] == SANDBOX_ID
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert ["docker", "rm", "--force", HOLDER_ID] in host.calls
    assert ["docker", "volume", "rm", "--force", volume] in host.calls
    assert ["systemctl", "--user", "stop", f"sandbox-kill-{name}.timer"] in host.calls
    assert set(host.labels) == {"volume", "holder", "sandbox"}
    for labels in host.labels.values():
        assert labels[LABEL] == "1" and int(labels[DEADLINE_LABEL]) > 0
        assert labels[OWNER_LABEL].split(":")[0].isdigit()
    first = len(host.calls)
    _run(tmp_path, host)
    assert host.calls[first][-1] != volume


def test_holder_not_ready_is_unavailable(tmp_path, host) -> None:
    """도우미가 준비 바이트를 쓰지 않으면 샌드박스를 시작하지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    host.holder_ready = False
    with pytest.raises(SandboxUnavailable, match="holder"):
        _run(tmp_path, host)
    assert host.sandbox is None and _left(tmp_path) == []


def test_timeout_kills_by_id_and_raises(tmp_path, host) -> None:
    """벽시계 한도를 넘으면 ID로 `docker kill`하고 `SandboxTimeout`, 모두 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    host.hang = True
    with pytest.raises(SandboxTimeout):
        _run(tmp_path, host)
    assert ["docker", "kill", SANDBOX_ID] in host.calls
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert "docker volume rm" in host.names_called() and _left(tmp_path) == []


def test_full_volume_is_output_too_large(tmp_path, host) -> None:
    """볼륨이 찼으면(파일 수가 한도) 종료 코드와 상관없이 `SandboxOutputTooLarge`.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """

    def fill(out: Path) -> tuple[bytes, bytes, int]:
        for index in range(20):
            (out / f"f{index}.npy").write_bytes(b"0")
        return b"", b"No space left on device\n", 1

    host.behave = fill
    with pytest.raises(SandboxOutputTooLarge):
        _run(tmp_path, host)


def test_stdout_over_the_limit(tmp_path, host) -> None:
    """표준 출력이 한도를 넘으면 `SandboxOutputTooLarge`.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    host.behave = lambda out: (b"x" * 4096, b"", 0)
    with pytest.raises(SandboxOutputTooLarge):
        _run(tmp_path, host, _spec(tmp_path, stdout_kb=1))


def test_oom_and_crash(tmp_path, host) -> None:
    """`OOMKilled`면 `SandboxMemoryExceeded`, 그 밖의 0이 아닌 종료는 종료 코드와 제어 문자를 지운 표준 오류의 끝을 담은 `SandboxCrashed`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.state = {"ExitCode": 137, "OOMKilled": True}
    host.behave = lambda out: (b"", b"", 137)
    with pytest.raises(SandboxMemoryExceeded):
        _run(tmp_path, host)
    host.state = {"ExitCode": 3, "OOMKilled": False}
    host.behave = lambda out: (b"", b"Traceback: boom\x1b]0;x\x07\xe2\x80\xae\n", 3)
    with pytest.raises(SandboxCrashed) as caught:
        _run(tmp_path, host)
    assert caught.value.exit_code == 3 and caught.value.stderr_tail == "Traceback: boom]0;x\n"
    assert host.names_called().count("docker volume rm") == 2 and _left(tmp_path) == []


def test_broken_holder_archive_is_protocol_error(tmp_path, host) -> None:
    """도우미의 tar가 깨졌으면 `SandboxProtocolError`이고 모두 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.archive = b"garbage" * 200
    with pytest.raises(SandboxProtocolError):
        _run(tmp_path, host)
    assert _left(tmp_path) == []


def test_docker_missing_or_image_missing_is_unavailable(tmp_path, host) -> None:
    """docker가 없거나 이미지가 없으면 `SandboxUnavailable`이고 실행 폴더와 볼륨을 남기지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.missing.add("docker")
    with pytest.raises(SandboxUnavailable):
        _run(tmp_path, host)
    host.missing.clear()
    host.fail["docker create"] = CommandResult(1, "", "Unable to find image 'x:y' locally\n")
    with pytest.raises(SandboxUnavailable, match="Unable to find image"):
        _run(tmp_path, host)
    assert "docker start" not in host.names_called() and _left(tmp_path) == []
    assert host.calls[-1][:3] == ["docker", "volume", "rm"]


def test_timer_failure_removes_containers(tmp_path, host) -> None:
    """바깥 타이머를 걸지 못하면 시작하지 않고 만든 컨테이너와 볼륨을 지운다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    host.fail["systemd-run"] = CommandResult(1, "", "Failed to connect to bus\n")
    with pytest.raises(SandboxUnavailable, match="outer time limit"):
        _run(tmp_path, host)
    assert "docker start" not in host.names_called()
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert ["docker", "rm", "--force", HOLDER_ID] in host.calls
    assert "systemctl --user" not in host.names_called()


def test_refusals_happen_before_docker(tmp_path, host) -> None:
    """컨테이너 안, 막힌 작업 폴더, 남의 작업 폴더, 모자란 메모리, JSON이 아닌 요청은 docker를 부르기 전에 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
    """
    spec = _spec(tmp_path)
    env = {"HOME": str(tmp_path / "home")}
    with pytest.raises(SandboxUnavailable):
        run_once(spec, {}, environ=env | {"container": "docker"}, host=host)
    bad = SandboxSpec(spec.image, spec.command, spec.code_source, tmp_path / "home", limits=spec.limits)
    with pytest.raises(SandboxRefused):
        run_once(bad, {}, environ=env, host=host)
    foreign = tmp_path / "home" / "foreign"
    foreign.mkdir(parents=True, mode=0o755)
    foreign.chmod(0o755)
    other = SandboxSpec(spec.image, spec.command, spec.code_source, foreign, limits=spec.limits)
    with pytest.raises(SandboxRefused):
        run_once(other, {}, environ=env, host=host)
    assert foreign.stat().st_mode & 0o777 == 0o755
    host.memory = 1
    with pytest.raises(SandboxUnavailable, match="memory"):
        _run(tmp_path, host)
    for request in ({"x": float("nan")}, {"x": object()}):
        with pytest.raises(SandboxRefused):
            _run(tmp_path, host, request=request)
    assert host.calls == []


def test_every_failure_is_a_sandbox_error(tmp_path, host) -> None:
    """원본을 읽지 못하거나 호스트 명령에서 `OSError`가 나도 `SandboxError`로 나간다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    spec = _spec(tmp_path)
    missing = SandboxSpec(spec.image, spec.command, tmp_path / "no-such-code", spec.work_root, limits=spec.limits)
    with pytest.raises(SandboxError):
        _run(tmp_path, host, missing)

    def explode(args, timeout=0):
        raise PermissionError("denied")

    host.run = explode  # type: ignore[method-assign]
    with pytest.raises(SandboxError):
        _run(tmp_path, host)
    assert _left(tmp_path) == []


def test_cleanup_failure_does_not_hide_the_result(tmp_path, host) -> None:
    """볼륨을 지우지 못해도 결과는 그대로 돌려준다(볼륨은 6단계의 정리가 지운다).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    host.fail["docker volume rm"] = CommandResult(1, "", "volume is in use\n")
    result = _run(tmp_path, host)
    assert result.status == "done" and _left(tmp_path) == []


def test_failed_container_removal_leaves_the_timer_and_folder(tmp_path, host) -> None:
    """`docker rm`이 실패하면 타이머를 멈추지 않고 실행 폴더(`owner.json`)를 남겨 정리가 치우게 한다. 결과는 그대로다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    host.fail["docker rm"] = CommandResult(1, "", "Error response from daemon: removal in progress\n")
    result = _run(tmp_path, host)
    assert result.status == "done"
    assert "systemctl --user" not in host.names_called()
    left = _left(tmp_path)
    assert len(left) == 1 and (_work(tmp_path) / left[0] / "owner.json").is_file()


def test_run_reaps_first_and_reserves_memory_with_the_holder(tmp_path, host) -> None:
    """시작할 때 정리(우리 라벨만)를 먼저 하고, 메모리 자리는 `memory_mb`에 도우미의 256MB를 더해 잡는다.

    살아 있는 다른 실행의 자리를 빼고 모자라면 docker를 부르기 전에 `SandboxUnavailable`이고 아무것도 남지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    from roboframework.isolation import owner_mark, reserve_run

    seen: list[dict] = []

    def behave(out: Path) -> tuple[bytes, bytes, int]:
        (run_folder,) = [p for p in _work(tmp_path).iterdir() if p.name.startswith("rf-sandbox-")]
        seen.append(json.loads((run_folder / "owner.json").read_text()))
        (out / "result.json").write_text("{}")
        return b"", b"", 0

    host.behave = behave
    host.memory = (8192 + 256) * 1024 * 1024
    _run(tmp_path, host)
    assert host.reaps and all("label=org.roboframework.sandbox=1" in call for call in host.reaps)
    assert seen[0]["memory_mb"] == 8192 + 256 and _left(tmp_path) == []
    work = _work(tmp_path)
    other = f"rf-sandbox-{'a' * 32}"
    reserve_run(work, other, owner={"deadline": 2**40, "owner": owner_mark()}, memory_mb=1, available=-1)
    host.calls.clear()
    with pytest.raises(SandboxUnavailable, match="memory"):
        _run(tmp_path, host)
    assert host.calls == [] and _left(tmp_path) == [other]


def test_run_stops_first_where_owners_cannot_be_told(tmp_path, host, monkeypatch) -> None:
    """`/proc`가 없는 곳(Mac)에서는 docker를 부르거나 작업 폴더를 만들기 전에 `SandboxUnavailable`이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    monkeypatch.setattr(owners, "_PROC", tmp_path / "no-proc")
    with pytest.raises(SandboxUnavailable, match="needs Linux"):
        _run(tmp_path, host)
    assert host.calls == [] and host.reaps == [] and not _work(tmp_path).exists()


def _oom_line(limit: str, task: str | None = None, constraint: str = "CONSTRAINT_MEMCG") -> str:
    scope = "/system.slice/docker-{}.scope"
    return (
        f"oom-kill:constraint={constraint},nodemask=(null),cpuset=docker-{limit}.scope,mems_allowed=0,"
        f"oom_memcg={scope.format(limit)},task_memcg={scope.format(task or limit)},task=python,pid=7,uid=65534\n"
    )


def _killed(host: FakeHost) -> None:
    host.state = {"ExitCode": 137, "OOMKilled": False}
    host.behave = lambda out: (b"", b"", 137)


def test_memory_kill_written_late_is_still_memory(tmp_path, host) -> None:
    """137인데 `OOMKilled`가 늦게 적히면 다시 읽어 `SandboxMemoryExceeded`로 가른다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    _killed(host)
    answer, looks = host.run, []

    def late(args: Sequence[str], timeout: float = 0) -> CommandResult:
        if _key(list(args)) == "docker inspect":
            looks.append(1)
            host.state["OOMKilled"] = len(looks) >= 3
        return answer(args, timeout)

    host.run = late  # type: ignore[method-assign]
    with pytest.raises(SandboxMemoryExceeded):
        _run(tmp_path, host)
    assert len(looks) == 3 and _left(tmp_path) == []


def test_memory_kill_docker_missed_is_found_in_the_kernel_log(tmp_path, host) -> None:
    """Docker가 끝내 적지 않아도 커널 기록에 그 컨테이너의 한도로 죽인 줄이 있으면 `SandboxMemoryExceeded`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    _killed(host)
    host.fail["journalctl --dmesg"] = CommandResult(0, "Memory cgroup stats:\n" + _oom_line(SANDBOX_ID))
    with pytest.raises(SandboxMemoryExceeded):
        _run(tmp_path, host)
    (asked,) = [call for call in host.calls if call[0] == "journalctl"]
    assert asked[asked.index("--grep") + 1] == SANDBOX_ID and "--since" in asked


@pytest.mark.parametrize(
    "log",
    [
        CommandResult(1),
        CommandResult(1, "", "No journal files were opened due to insufficient permissions.\n"),
        CommandResult(0, _oom_line(HOLDER_ID)),
        CommandResult(0, _oom_line(HOLDER_ID, SANDBOX_ID)),
        CommandResult(0, _oom_line(SANDBOX_ID, constraint="CONSTRAINT_NONE")),
        CommandResult(0, f"python[7]: {_oom_line(SANDBOX_ID)}"),
        CommandResult(0, f"Memory cgroup stats for /system.slice/docker-{SANDBOX_ID}.scope:\n"),
        None,
    ],
    ids=["no-line", "no-permission", "other", "other-limit", "whole-host", "not-the-kernel-line", "only-stats", "no-journalctl"],
)
def test_a_kill_without_evidence_has_no_made_up_cause(tmp_path, host, monkeypatch, log) -> None:
    """근거가 없으면 137의 까닭을 지어내지 않고, 모른다고 적은 `SandboxCrashed`다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    monkeypatch.setattr("roboframework.isolation.docker.KILLED_WAIT_SECONDS", 0.3)
    _killed(host)
    if log is None:
        host.missing.add("journalctl")
    else:
        host.fail["journalctl --dmesg"] = log
    with pytest.raises(SandboxCrashed, match="cause is unknown") as caught:
        _run(tmp_path, host)
    assert caught.value.exit_code == 137 and _left(tmp_path) == []
    assert host.names_called().count("docker inspect") >= 2


def test_other_exit_codes_are_not_looked_up(tmp_path, host) -> None:
    """137이 아닌 종료에는 기다리지 않고 커널 기록도 읽지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.state, host.behave = {"ExitCode": 3, "OOMKilled": False}, lambda out: (b"", b"", 3)
    with pytest.raises(SandboxCrashed, match="^sandbox exited with 3$"):
        _run(tmp_path, host)
    assert host.names_called().count("docker inspect") == 1 and "journalctl --dmesg" not in host.names_called()


class LateDocker(FakeHost):
    """만들기의 CLI가 답 없이 끊기고, 컨테이너는 이름으로 몇 번 찾은 뒤에야 생기는 docker.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """

    def __init__(self, tmp_path: Path, broken: CommandResult | BaseException, appears_after: int) -> None:
        super().__init__(tmp_path)
        self.broken = broken
        self.appears_after = appears_after
        self.asked: list[str] = []
        self.name = ""
        self.removed = False

    def run(self, args: Sequence[str], timeout: float = 0) -> CommandResult:
        args = list(args)
        if _key(args) == "docker create":
            self.name = args[args.index("--name") + 1]
            if isinstance(self.broken, BaseException):
                raise self.broken
            return self.broken
        if args[:3] == ["docker", "rm", "--force"] and args[3] == self.name:
            self.asked.append(args[3])
            if len(self.asked) <= self.appears_after or self.removed:
                return CommandResult(0, "", "Error response from daemon: No such container\n")
            self.removed = True
            return CommandResult(0, self.name + "\n")
        return super().run(args, timeout)


@pytest.mark.parametrize(
    ("broken", "raised"),
    [
        (CommandResult(124, "", "docker timed out after 120s"), SandboxUnavailable),
        (CommandResult(-9), SandboxUnavailable),
        (KeyboardInterrupt(), KeyboardInterrupt),
    ],
    ids=["timeout", "killed", "ctrl-c"],
)
def test_a_container_made_after_a_broken_create_is_removed(tmp_path, broken, raised) -> None:
    """만들기가 끊겨 ID를 받지 못했는데 컨테이너가 늦게 생겨도 이름으로 지운다. 볼륨과 실행 폴더도 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    host = LateDocker(tmp_path, broken, appears_after=2)
    with pytest.raises(raised):
        _run(tmp_path, host)
    assert host.removed and len(host.asked) == 3 and host.name.endswith("-hold")
    assert "docker volume rm" in host.names_called() and _left(tmp_path) == []


def test_a_refused_create_is_not_waited_for(tmp_path) -> None:
    """docker가 만들기를 거절했으면(이미지가 없음 등) 이름으로 한 번만 지워 보고 기다리지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    host = LateDocker(tmp_path, CommandResult(1, "", "No such image: x\n"), appears_after=99)
    with pytest.raises(SandboxUnavailable, match="No such image"):
        _run(tmp_path, host)
    assert len(host.asked) == 1 and _left(tmp_path) == []


def test_a_removal_in_progress_is_tried_again(tmp_path, host) -> None:
    """다른 지우기와 겹쳐 `docker rm`이 거절되면 다시 부르고, 되면 타이머와 실행 폴더까지 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    answer, refused = host.run, []

    def busy(args: Sequence[str], timeout: float = 0) -> CommandResult:
        if list(args) == ["docker", "rm", "--force", SANDBOX_ID] and not refused:
            refused.append(1)
            return CommandResult(1, "", "removal of container is already in progress\n")
        return answer(args, timeout)

    host.run = busy  # type: ignore[method-assign]
    assert _run(tmp_path, host).status == "done"
    assert refused and ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert "systemctl --user" in host.names_called() and _left(tmp_path) == []


def test_a_removal_cut_off_by_the_time_limit_is_left_to_the_reaper(tmp_path, host) -> None:
    """`docker rm`이 시간 한도로 끊기면 남은 컨테이너와 볼륨도 부르지 않고, 타이머와 실행 폴더를 남긴다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    host.fail["docker rm"] = CommandResult(124, "", "docker timed out after 120s")
    assert _run(tmp_path, host).status == "done"
    asked = [call[-1] for call in host.calls if call[:2] == ["docker", "rm"]]
    assert asked == [SANDBOX_ID] and "docker volume rm" not in host.names_called()
    assert "systemctl --user" not in host.names_called() and len(_left(tmp_path)) == 1


def test_an_unnamed_removal_cut_off_by_the_time_limit_is_not_repeated(tmp_path, host) -> None:
    """만들기와 이름으로 지우기가 모두 끊기면 한 번만 부르고, 실행 폴더를 남긴다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    cut = CommandResult(124, "", "docker timed out after 120s")
    host.fail |= {"docker create": cut, "docker rm": cut}
    with pytest.raises(SandboxUnavailable):
        _run(tmp_path, host)
    assert len([call for call in host.calls if call[:2] == ["docker", "rm"]]) == 1
    assert len(_left(tmp_path)) == 1


def test_a_timer_cut_off_by_the_time_limit_is_stopped(tmp_path, host) -> None:
    """타이머 걸기가 시간 한도로 끊겼으면 걸렸을 수 있으므로 거둘 때 멈춘다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    host.fail["systemd-run"] = CommandResult(124, "", "systemd-run timed out after 120s")
    with pytest.raises(SandboxUnavailable, match="outer time limit"):
        _run(tmp_path, host)
    assert "systemctl --user" in host.names_called() and _left(tmp_path) == []


def test_kernel_lines_that_are_not_utf8_do_not_break_the_command() -> None:
    """안쪽이 정한 프로세스 이름처럼 UTF-8이 아닌 글이 출력에 섞여도 예외를 내지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#42-한-번-돌리기
    """
    done = CommandHost().run([sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'a\xff\xfeb\n')"], 30)
    assert done.returncode == 0 and done.stdout.startswith("a") and done.stdout.endswith("b\n")
