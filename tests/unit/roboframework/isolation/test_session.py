"""하루치씩 묻는 세션(7절 5단계)을 가짜 docker와 가짜 세션 컨테이너로 본다. 진짜 docker를 부르지 않는다.

@doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
"""

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from roboframework.isolation import session_helper
from roboframework.isolation import (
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
    open_session,
    session_command,
)
from roboframework.isolation.session import ANSWER_BYTES
from roboframework.isolation import owners
from roboframework.isolation import session as session_module

# 이 도구는 Linux에서만 돈다. 다른 곳에서는 주인을 가르지 못해 시작하지 않으므로(`SandboxUnavailable`), 아래 시험은 뜻이 없다.
# Linux에서 /proc를 읽지 못하면 건너뛰지 않고 실패한다.
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the sandbox needs Linux: it reads owners from /proc")

SANDBOX_ID = "5e" * 32


class _Pipe:
    """막히는 읽기 줄기. 쓴 바이트를 readline으로 내고, 닫히면 끝(b"")을 낸다."""

    def __init__(self) -> None:
        self._data = b""
        self._closed = False
        self._ready = threading.Condition()

    def feed(self, data: bytes) -> None:
        with self._ready:
            self._data += data
            self._ready.notify_all()

    def close(self) -> None:
        with self._ready:
            self._closed = True
            self._ready.notify_all()

    def readline(self, limit: int = -1) -> bytes:
        with self._ready:
            while True:
                cut = self._data.find(b"\n")
                if cut >= 0 and (limit < 0 or cut < limit):
                    line, self._data = self._data[: cut + 1], self._data[cut + 1 :]
                    return line
                if limit >= 0 and len(self._data) >= limit:
                    line, self._data = self._data[:limit], self._data[limit:]
                    return line
                if self._closed:
                    line, self._data = self._data, b""
                    return line
                self._ready.wait(5)

    def read1(self, size: int = -1) -> bytes:
        with self._ready:
            while not self._data and not self._closed:
                self._ready.wait(5)
            data, self._data = self._data, b""
            return data


class _Input:
    """세션의 표준 입력. 줄이 들어오면 가짜 컨테이너가 답한다."""

    def __init__(self, process: "FakeSession") -> None:
        self.process = process
        self.closed = False
        self._buffer = b""

    def write(self, data: bytes) -> None:
        if self.process.ended:
            raise BrokenPipeError("the container ended")
        self._buffer += data

    def flush(self) -> None:
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            self.process.receive(json.loads(line))

    def close(self) -> None:
        self.closed = True
        self.process.end(0)


class FakeSession:
    """`docker start --attach`로 붙은 세션 컨테이너의 흉내. `respond`가 요청마다 답 바이트(없으면 답하지 않음)를 준다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """

    def __init__(self, host: "FakeSessionHost") -> None:
        self.host = host
        self.stdin = _Input(self)
        self.stdout = _Pipe()
        self.stderr = _Pipe()
        self.ended = False
        self.code: int | None = None

    def receive(self, request: dict) -> None:
        self.host.log.append(("received", request["id"]))
        self.host.requests.append(request)
        answer = self.host.respond(request, self)
        if answer is not None:
            self.host.log.append(("answered", request["id"]))
            self.stdout.feed(answer)

    def end(self, code: int) -> None:
        if not self.ended:
            self.ended, self.code = True, code
            self.stdout.close()
            self.stderr.close()

    def wait(self, timeout: float | None = None) -> int:
        if not self.ended:
            raise subprocess.TimeoutExpired("docker", timeout or 0)
        return self.code if self.code is not None else 0

    def kill(self) -> None:
        self.end(137)


def _echo(request: dict, process: FakeSession) -> bytes:
    return json.dumps({"v": 1, "id": request["id"], "got": request.get("day")}).encode() + b"\n"


class FakeSessionHost:
    """docker와 systemd의 흉내. 받은 명령을 모두 적고, 세션 컨테이너는 `FakeSession`이다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.log: list[tuple[str, int]] = []
        self.requests: list[dict] = []
        self.respond: Callable[[dict, FakeSession], bytes | None] = _echo
        self.fail: dict[str, CommandResult] = {}
        self.state: dict = {"ExitCode": 0, "OOMKilled": False}
        self.memory = 1 << 40
        self.session: FakeSession | None = None
        self.now = 0.0
        self.interrupt = False
        self.reaps: list[list[str]] = []  # 시작할 때의 정리(3.5)가 부른 목록 명령

    def run(self, args: Sequence[str], timeout: float = 0) -> CommandResult:
        args = list(args)
        if _key(args) in ("docker ps", "docker volume ls"):
            self.reaps.append(args)  # 남은 것이 없는 정리
            return CommandResult(0)
        self.calls.append(args)
        key = _key(args)
        if key in self.fail:
            return self.fail[key]
        if key == "docker create":
            return CommandResult(0, SANDBOX_ID + "\n")
        if key in ("docker kill", "docker rm") and self.session is not None:
            self.session.kill()
        if key == "docker inspect":
            return CommandResult(0, json.dumps(self.state))
        return CommandResult(0)

    def spawn(self, args: Sequence[str]) -> FakeSession:
        self.calls.append(list(args))
        self.session = FakeSession(self)
        return self.session

    def memory_available(self) -> int:
        return self.memory

    def clock(self) -> float:
        if self.interrupt:
            raise KeyboardInterrupt
        self.now += 0.5
        return self.now

    def names_called(self) -> list[str]:
        return [_key(call) for call in self.calls]


def _key(args: list[str]) -> str:
    if args[0] == "systemd-run":
        return "systemd-run"
    if args[:2] == ["docker", "volume"]:
        return " ".join(args[:3])
    return " ".join(args[:2])


@pytest.fixture
def host() -> FakeSessionHost:
    """빈 가짜 호스트.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    return FakeSessionHost()


def _work(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox"


def _open(tmp_path: Path, host: FakeSessionHost, **limits):
    code = tmp_path / "agent"
    code.mkdir(exist_ok=True)
    (code / "agent.py").write_text("def predict(message):\n    return {}\n")
    spec = SandboxSpec(
        image="roboframework-collection:local",
        command=session_command("agent", "predict"),
        code_source=code,
        work_root=_work(tmp_path),
        limits=SandboxLimits(**({"wall_seconds": 600, "answer_seconds": 5} | limits)),
    )
    env = {"HOME": str(tmp_path / "home")}
    return open_session(spec, environ=env, host=host, clock=host.clock, poll_seconds=0.01)


def _left(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in _work(tmp_path).iterdir() if p.name not in (".roboframework-sandbox", ".lock"))


def test_each_day_is_sent_only_after_the_answer(tmp_path, host) -> None:
    """답을 받은 뒤에야 다음 줄을 보낸다(가짜 컨테이너가 받은 차례를 적음). `v`와 `id`를 붙여 보내고 빼서 돌려준다.

    @doc: knowledge/semantic/design/Isolation.md#5-미래-자료-막기와-잠긴-구간
    """
    delays = threading.Event()

    def slow(request: dict, process: FakeSession) -> None:
        def later() -> None:
            delays.wait(0.05)
            host.log.append(("answered", request["id"]))
            process.stdout.feed(_echo(request, process))

        threading.Thread(target=later).start()
        return None

    host.respond = slow
    with _open(tmp_path, host) as session:
        answers = [session.ask({"day": day}) for day in ("2027-01-04", "2027-01-05", "2027-01-06")]
    assert answers == [{"got": "2027-01-04"}, {"got": "2027-01-05"}, {"got": "2027-01-06"}]
    assert host.log == [("received", 1), ("answered", 1), ("received", 2), ("answered", 2), ("received", 3), ("answered", 3)]
    assert host.requests[0] == {"v": 1, "id": 1, "day": "2027-01-04"}


def test_session_has_no_volume_or_holder_and_cleans_up(tmp_path, host) -> None:
    """세션은 출력 볼륨과 도우미 없이 샌드박스 하나를 ID로 만들고, 닫으면 컨테이너·타이머·폴더를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    session = _open(tmp_path, host)
    created = host.calls[0]
    assert not any("target=/out" in arg for arg in created) and "--network" in created
    assert created[created.index("--entrypoint") + 1] == "python" and created[-3:-1] == ["-I", "/opt/sandbox/session_helper.py"]
    timer = host.calls[1]
    assert timer[timer.index("--unit") + 1] == f"sandbox-kill-{session.name}" and timer[-2:] == ["kill", SANDBOX_ID]
    assert "--on-active=631s" in timer
    assert host.calls[2] == ["docker", "start", "--attach", "--interactive", SANDBOX_ID]
    assert _left(tmp_path) == [session.name]
    session.close()
    session.close()
    assert host.names_called() == ["docker create", "systemd-run", "docker start", "docker rm", "systemctl --user"]
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls and _left(tmp_path) == []
    with pytest.raises(RuntimeError):
        session.ask({"day": "x"})


def test_overlapping_ask_is_refused(tmp_path, host) -> None:
    """앞의 `ask`가 답을 기다리는 동안 다른 스레드의 `ask`는 기다리지 않고 `RuntimeError`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    release = threading.Event()
    asked = threading.Event()

    def held(request: dict, process: FakeSession) -> None:
        def later() -> None:
            release.wait(5)
            process.stdout.feed(_echo(request, process))

        asked.set()
        threading.Thread(target=later).start()
        return None

    host.respond = held
    with _open(tmp_path, host) as session:
        results: list[object] = []
        first = threading.Thread(target=lambda: results.append(session.ask({"day": "a"})))
        first.start()
        assert asked.wait(5)
        with pytest.raises(RuntimeError, match="another ask"):
            session.ask({"day": "b"})
        release.set()
        first.join(5)
        assert results == [{"got": "a"}]
        assert session.ask({"day": "c"}) == {"got": "c"}


@pytest.mark.parametrize("which", ["answer", "wall"])
def test_no_answer_in_time_kills_by_id(tmp_path, host, which: str) -> None:
    """답이 `answer_seconds` 안에 오지 않거나 `wall_seconds`가 지나면 ID로 죽이고 `SandboxTimeout`, 세션은 닫힌다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    host.respond = lambda request, process: None
    limits = {"answer_seconds": 5} if which == "answer" else {"wall_seconds": 3, "answer_seconds": 3}
    session = _open(tmp_path, host, **limits)
    with pytest.raises(SandboxTimeout):
        session.ask({"day": "a"})
    assert ["docker", "kill", SANDBOX_ID] in host.calls and ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert _left(tmp_path) == []
    with pytest.raises(RuntimeError):
        session.ask({"day": "b"})


@pytest.mark.parametrize(
    "answer",
    [
        b"not json\n",
        b'{"v": 1, "id": 1, "x": NaN}\n',
        b'{"v": 1, "id": 1, "x": Infinity}\n',
        b'{"v": 1, "id": 1, "x": 1e999}\n',
        b'{"v": 1, "id": 2}\n',
        b'{"v": 2, "id": 1}\n',
        b'{"v": true, "id": 1}\n',
        b'{"v": 1, "id": true}\n',
        b"[1, 2]\n",
        b"\xff\xfe\n",
        b"[" * 100000 + b"\n",
    ],
)
def test_broken_answers_are_protocol_errors(tmp_path, host, answer: bytes) -> None:
    """JSON 객체 한 줄이 아니거나 NaN·무한대·다른 `id`·틀린 `v`면 `SandboxProtocolError`이고 컨테이너를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.respond = lambda request, process: answer
    session = _open(tmp_path, host)
    with pytest.raises(SandboxProtocolError):
        session.ask({"day": "a"})
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls and _left(tmp_path) == []


def test_too_long_answer_is_refused(tmp_path, host, monkeypatch) -> None:
    """답 줄이 한도를 넘으면 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    monkeypatch.setattr(session_module, "ANSWER_BYTES", 64)
    host.respond = lambda request, process: b'{"v": 1, "id": 1, "x": "' + b"y" * 100 + b'"}\n'
    with pytest.raises(SandboxProtocolError, match="exceeds"):
        _open(tmp_path, host).ask({"day": "a"})


def test_unterminated_answer_is_refused(tmp_path, host) -> None:
    """답 줄이 줄바꿈 없이 끝나면 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """

    def unterminated(request: dict, process: FakeSession) -> None:
        process.stdout.feed(b'{"v": 1, "id": 1}')
        process.end(0)

    host.respond = unterminated
    with pytest.raises(SandboxProtocolError, match="newline"):
        _open(tmp_path, host).ask({"day": "a"})


def test_an_answer_that_arrives_with_the_end_is_kept(tmp_path, host) -> None:
    """답을 읽은 바로 뒤에 답과 끝이 함께 닿아도 그 답을 돌려준다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """

    class LateLines:
        violation, ended, _answer = None, False, None

        def expect(self) -> None: ...

        def wait(self, seconds: float) -> None: ...

        @property
        def answer(self) -> bytes | None:
            seen = self._answer
            self._answer, self.ended = b'{"v": 1, "id": 1, "x": 1}\n', True
            return seen

    session = _open(tmp_path, host)
    session._lines = LateLines()
    assert session.ask({"day": "a"}) == {"x": 1}


@pytest.mark.parametrize(
    ("state", "error"),
    [
        ({"ExitCode": 137, "OOMKilled": True}, SandboxMemoryExceeded),
        ({"ExitCode": 3, "OOMKilled": False}, SandboxCrashed),
        ({"ExitCode": 0, "OOMKilled": False}, SandboxProtocolError),
    ],
)
def test_ending_without_an_answer(tmp_path, host, state: dict, error: type) -> None:
    """답 없이 끝나면 OOM은 `SandboxMemoryExceeded`, 0이 아닌 종료는 표준 오류의 끝을 담은 `SandboxCrashed`, 0은 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.state = state

    def die(request: dict, process: FakeSession) -> None:
        process.stderr.feed(b"Traceback: boom\x1b[0m\n")
        process.end(state["ExitCode"])

    host.respond = die
    with pytest.raises(error) as caught:
        _open(tmp_path, host).ask({"day": "a"})
    if error is SandboxCrashed:
        assert caught.value.exit_code == 3 and caught.value.stderr_tail == "Traceback: boom[0m\n"
    assert _left(tmp_path) == []


@pytest.mark.parametrize("known", [True, False])
def test_a_kill_docker_did_not_explain(tmp_path, host, monkeypatch, known: bool) -> None:
    """세션도 137의 까닭을 커널 기록에서 찾고, 근거가 없으면 모른다고 적은 `SandboxCrashed`다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    monkeypatch.setattr("roboframework.isolation.docker.KILLED_WAIT_SECONDS", 0.3)
    host.state = {"ExitCode": 137, "OOMKilled": False}
    scope = f"/system.slice/docker-{SANDBOX_ID}.scope"
    if known:
        host.fail["journalctl --dmesg"] = CommandResult(
            0, f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),oom_memcg={scope},task_memcg={scope},task=python,pid=7\n")
    host.respond = lambda request, process: process.end(137)
    with pytest.raises(SandboxMemoryExceeded if known else SandboxCrashed):
        _open(tmp_path, host).ask({"day": "a"})
    assert _left(tmp_path) == []


def test_stderr_over_the_limit(tmp_path, host) -> None:
    """표준 오류가 `stdout_kb`를 넘으면 `SandboxOutputTooLarge`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """

    def noisy(request: dict, process: FakeSession) -> None:
        process.stderr.feed(b"x" * 4096)
        return None

    host.respond = noisy
    with pytest.raises(SandboxOutputTooLarge):
        _open(tmp_path, host, stdout_kb=1).ask({"day": "a"})


def test_bad_messages_are_refused_before_sending(tmp_path, host) -> None:
    """`v`나 `id`가 든 요청, JSON이 아닌 요청은 보내기 전에 `SandboxRefused`이고 세션은 그대로 쓸 수 있다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with _open(tmp_path, host) as session:
        for message in ({"v": 2}, {"id": 5}, {"x": float("nan")}, {"x": object()}):
            with pytest.raises(SandboxRefused):
                session.ask(message)
        assert host.requests == []
        assert session.ask({"day": "a"}) == {"got": "a"}
        assert host.requests[0]["id"] == 1


def test_exception_inside_with_still_removes_the_container(tmp_path, host) -> None:
    """`with` 안에서 예외가 나도 컨테이너와 타이머와 실행 폴더를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with pytest.raises(KeyError):
        with _open(tmp_path, host) as session:
            session.ask({"day": "a"})
            raise KeyError("caller bug")
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls
    assert "systemctl --user" in host.names_called() and _left(tmp_path) == []


def test_failures_while_opening_leave_nothing(tmp_path, host) -> None:
    """이미지가 없거나 타이머를 걸지 못하거나 메모리가 모자라면 `SandboxUnavailable`이고 남는 것이 없다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    host.fail["docker create"] = CommandResult(1, "", "Unable to find image 'x:y' locally\n")
    with pytest.raises(SandboxUnavailable, match="Unable to find image"):
        _open(tmp_path, host)
    host.fail = {"systemd-run": CommandResult(1, "", "Failed to connect to bus\n")}
    with pytest.raises(SandboxUnavailable, match="outer time limit"):
        _open(tmp_path, host)
    assert ["docker", "rm", "--force", SANDBOX_ID] in host.calls and "docker start" not in host.names_called()
    host.fail, host.memory = {}, 1
    with pytest.raises(SandboxUnavailable, match="memory"):
        _open(tmp_path, host)
    assert _left(tmp_path) == []
    for error in (SandboxUnavailable, SandboxRefused):
        assert issubclass(error, SandboxError)


def test_session_command_refuses_bad_names() -> None:
    """도우미를 부르는 명령의 모듈과 함수 이름은 파이썬 이름만 받는다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    command = session_command("pkg.agent", "predict")
    assert command[:3] == ("python", "-I", "/opt/sandbox/session_helper.py") and json.loads(command[3])["module"] == "pkg.agent"
    for module, function in (("-x", "f"), ("a b", "f"), ("m", "f;g"), ("m", ""), ("../m", "f")):
        with pytest.raises(SandboxRefused):
            session_command(module, function)


AGENT = r'''
import os, subprocess, sys
seen = []
def predict(message):
    print("noise from print")
    os.write(1, b"raw write to fd 1\n")
    subprocess.run([sys.executable, "-c", "print('child output')"], check=True)
    seen.append(message["day"])
    return {"days": list(seen)}
'''


def test_helper_keeps_agent_prints_out_of_the_answer_line(tmp_path) -> None:
    """세션 도우미를 호스트의 파이썬으로 돌린다: 에이전트의 `print`, 1번 기술자 쓰기, 자식 프로세스의 출력은 표준 오류로 가고 답 줄만 표준 출력에 남는다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    (tmp_path / "agent.py").write_text(AGENT)
    command = list(session_command("agent", "predict", python=sys.executable, helper=session_helper.__file__))
    settings = json.loads(command[3])
    settings["path"] = str(tmp_path)
    command[3] = json.dumps(settings)
    lines = b"".join(
        json.dumps({"v": 1, "id": index, "day": day}).encode() + b"\n"
        for index, day in ((1, "2027-01-04"), (2, "2027-01-05"))
    )
    done = subprocess.run(command, input=lines, capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    assert answers == [
        {"days": ["2027-01-04"], "v": 1, "id": 1},
        {"days": ["2027-01-04", "2027-01-05"], "v": 1, "id": 2},
    ]
    for text in (b"noise from print", b"raw write to fd 1", b"child output"):
        assert text in done.stderr and text not in done.stdout



def _wait_for(condition: Callable[[], bool]) -> None:
    import time

    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


def test_unasked_lines_are_not_kept_and_kill_at_once(tmp_path, host) -> None:
    """묻지 않은 때에 쏟아진 줄은 쌓지 않고, 읽는 스레드가 다음 `ask`를 기다리지 않고 죽이며, 다음 `ask`는 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    session = _open(tmp_path, host)
    host.session.stdout.feed(b'{"v": 1, "id": 1}\n' * 20000)
    _wait_for(lambda: ["docker", "kill", SANDBOX_ID] in host.calls)
    assert host.calls.count(["docker", "kill", SANDBOX_ID]) == 1
    assert session._lines.answer is None  # 쥔 줄이 없다
    with pytest.raises(SandboxProtocolError, match="not asked"):
        session.ask({"day": "a"})
    assert host.requests == [] and _left(tmp_path) == []


def test_second_line_after_an_answer_is_a_violation(tmp_path, host) -> None:
    """답 뒤에 온 둘째 줄도 어김이다. 다음 `ask`는 보내지 않고 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    def twice(request: dict, process: FakeSession) -> bytes:
        threading.Timer(0.1, process.stdout.feed, args=(_echo(request, process),)).start()
        return _echo(request, process)

    host.respond = twice
    session = _open(tmp_path, host)
    assert session.ask({"day": "a"}) == {"got": "a"}
    _wait_for(lambda: ["docker", "kill", SANDBOX_ID] in host.calls)
    with pytest.raises(SandboxProtocolError):
        session.ask({"day": "b"})
    assert len(host.requests) == 1


def test_request_write_that_blocks_times_out(tmp_path, host, monkeypatch) -> None:
    """안쪽이 표준 입력을 읽지 않아 쓰기가 막히면 `answer_seconds`에 죽이고 `SandboxTimeout`(쓰기는 따로 된 스레드).

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    session = _open(tmp_path, host)
    stuck = threading.Event()

    def blocked_write(data: bytes) -> None:
        stuck.wait(10)
        raise BrokenPipeError

    monkeypatch.setattr(host.session.stdin, "write", blocked_write)
    with pytest.raises(SandboxTimeout):
        session.ask({"day": "a"})
    stuck.set()
    assert ["docker", "kill", SANDBOX_ID] in host.calls and _left(tmp_path) == []


def test_interrupt_while_waiting_kills_and_closes(tmp_path, host) -> None:
    """답을 기다리다 Ctrl-C(`KeyboardInterrupt`)가 나면 곧바로 죽이고 거두고 닫는다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    def hold(request: dict, process: FakeSession) -> None:
        host.interrupt = True
        return None

    host.respond = hold
    session = _open(tmp_path, host)
    with pytest.raises(KeyboardInterrupt):
        session.ask({"day": "a"})
    host.interrupt = False
    assert ["docker", "kill", SANDBOX_ID] in host.calls and _left(tmp_path) == []
    with pytest.raises(RuntimeError):
        session.ask({"day": "b"})


def test_exception_leaving_with_kills_without_waiting(tmp_path, host) -> None:
    """`with`를 예외로 나가면 컨테이너가 끝나기를 기다리지 않고 곧바로 죽인다(`docker kill` 뒤 `docker rm`).

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with pytest.raises(ValueError):
        with _open(tmp_path, host):
            raise ValueError("caller bug")
    names = host.names_called()
    assert names.index("docker kill") < names.index("docker rm")


def test_unpaired_surrogate_is_refused_and_answer_limit_is_2mb(tmp_path, host) -> None:
    """짝 없는 서로게이트가 든 요청은 보내기 전에 `SandboxRefused`. 답 한 줄의 한도는 2MB다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with _open(tmp_path, host) as session:
        with pytest.raises(SandboxRefused):
            session.ask({"day": "\ud800"})
        assert host.requests == [] and session.ask({"day": "a"}) == {"got": "a"}
    assert ANSWER_BYTES == 2 * 1024 * 1024


def test_failed_removal_leaves_timer_and_folder(tmp_path, host) -> None:
    """세션을 닫을 때 `docker rm`이 실패하면 타이머를 멈추지 않고 실행 폴더(`owner.json`)를 남긴다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    host.fail["docker rm"] = CommandResult(1, "", "Error response from daemon\n")
    session = _open(tmp_path, host)
    session.close()
    assert "systemctl --user" not in host.names_called()
    assert (_work(tmp_path) / session.name / "owner.json").is_file()


class _BlockingInput:
    """쓰기가 파이프에서 막힌 표준 입력의 흉내. 쓰는 동안 잠금을 쥐고, close도 그 잠금을 기다린다(BufferedWriter처럼)."""

    def __init__(self, process: FakeSession) -> None:
        self.process = process
        self.lock = threading.Lock()
        self.writing = threading.Event()

    def write(self, data: bytes) -> None:
        with self.lock:
            self.writing.set()
            while not self.process.ended:
                threading.Event().wait(0.01)
            raise BrokenPipeError

    def flush(self) -> None:
        pass

    def close(self) -> None:
        with self.lock:
            pass


def _blocked_session(tmp_path, host):
    session = _open(tmp_path, host)
    host.session.stdin = _BlockingInput(host.session)  # type: ignore[assignment]
    return session


def test_ctrl_c_while_writing_kills_before_closing_stdin(tmp_path, host) -> None:
    """큰 요청을 쓰다 막힌 동안 Ctrl-C가 나면 `docker kill`을 먼저 하고 표준 입력은 막히지 않게 닫는다(안전 타이머를 기다리지 않음).

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    import time

    session = _blocked_session(tmp_path, host)
    stdin = host.session.stdin

    def interrupt_once_writing() -> float:
        if stdin.writing.is_set():
            raise KeyboardInterrupt
        host.now += 0.01
        return host.now

    session._clock = interrupt_once_writing  # type: ignore[method-assign]
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        session.ask({"day": "a", "pad": "x" * 100})
    assert time.monotonic() - started < 5
    names = host.names_called()
    assert names.index("docker kill") < names.index("docker rm") and _left(tmp_path) == []


def test_close_while_the_writer_is_stuck_kills_at_once(tmp_path, host) -> None:
    """쓰는 스레드가 막혀 있으면 `close()`도 `stdin.close()`에서 기다리지 않고 바로 죽이고 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    import time

    session = _blocked_session(tmp_path, host)
    stdin = host.session.stdin
    asking = threading.Thread(target=lambda: pytest.raises(Exception, session.ask, {"day": "a"}), daemon=True)
    asking.start()
    assert stdin.writing.wait(5)
    started = time.monotonic()
    # ask가 잠금을 쥐고 기다리는 동안 다른 곳에서 close를 부르는 경우(예: 프로그램을 끝내며)
    session.close()
    assert time.monotonic() - started < 5
    assert ["docker", "kill", SANDBOX_ID] in host.calls and _left(tmp_path) == []
    asking.join(5)


class _GatedMessage(dict):
    """`ask`가 잠금을 쥔 뒤 쓰는 스레드를 만들기 전에 멈추게 하는 요청(`"v" in message`에서 기다림)."""

    def __init__(self, entered: threading.Event, gate: threading.Event) -> None:
        super().__init__(day="a")
        self.entered = entered
        self.gate = gate

    def __contains__(self, key: object) -> bool:
        self.entered.set()
        self.gate.wait(5)
        return super().__contains__(key)


def _waiting(process) -> Callable[..., int]:
    """진짜처럼 끝나기를 `timeout`까지 기다리는 `wait`."""
    import time

    def wait(timeout: float | None = None) -> int:
        end = time.monotonic() + (timeout or 0)
        while not process.ended and time.monotonic() < end:
            time.sleep(0.01)
        if not process.ended:
            raise subprocess.TimeoutExpired("docker", timeout or 0)
        return process.code if process.code is not None else 0

    return wait


def test_close_racing_the_start_of_ask_does_not_wait(tmp_path, host) -> None:
    """`ask`가 잠금을 쥔 뒤 쓰는 스레드를 만들기 전에 다른 스레드의 `close()`가 와도 `answer_seconds`까지 막히지 않고 곧바로 죽인다.

    쓰는 스레드만 보던 때에는 이 틈에서 `close()`가 표준 입력을 닫고 `answer_seconds`(5초)를 기다렸다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    import time

    session = _blocked_session(tmp_path, host)  # 표준 입력을 닫아도 안쪽이 끝나지 않는다
    host.session.wait = _waiting(host.session)  # type: ignore[method-assign]
    entered, gate = threading.Event(), threading.Event()
    outcome: list[BaseException] = []

    def ask() -> None:
        try:
            session.ask(_GatedMessage(entered, gate))
        except BaseException as error:  # noqa: BLE001 - 시험이 무엇이 났는지 본다
            outcome.append(error)

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    assert entered.wait(5)
    started = time.monotonic()
    session.close()
    elapsed = time.monotonic() - started
    gate.set()
    asking.join(5)
    assert elapsed < 2
    names = host.names_called()
    assert ["docker", "kill", SANDBOX_ID] in host.calls and names.index("docker kill") < names.index("docker rm")
    assert len(outcome) == 1 and isinstance(outcome[0], RuntimeError) and host.requests == []
    assert _left(tmp_path) == [] and names.count("docker rm") == 1


def test_close_without_ask_still_closes_gracefully(tmp_path, host) -> None:
    """진행 중인 `ask`가 없으면 `close()`는 죽이지 않고 표준 입력을 닫아 끝나기를 기다린다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    session = _open(tmp_path, host)
    assert session.ask({"day": "a"}) == {"got": "a"}
    session.close()
    session.close()
    assert "docker kill" not in host.names_called() and _left(tmp_path) == []
    with pytest.raises(RuntimeError):
        session.ask({"day": "b"})


def test_opening_reaps_first_and_reserves_memory(tmp_path, host) -> None:
    """열 때 정리(우리 라벨만)를 먼저 하고, 살아 있는 세션의 메모리 자리를 세어 함께 호스트의 메모리를 넘지 않게 한다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    host.memory = 12 * 1024 * 1024 * 1024  # 12GB에 8GB 세션 둘은 넘는다
    first = _open(tmp_path, host, memory_mb=8192)
    assert host.reaps and all("label=org.roboframework.sandbox=1" in call for call in host.reaps)
    owner = json.loads((_work(tmp_path) / first.name / "owner.json").read_text())
    assert owner["memory_mb"] == 8192
    created = len(host.calls)
    with pytest.raises(SandboxUnavailable, match="memory"):
        _open(tmp_path, host, memory_mb=8192)
    assert len(host.calls) == created and _left(tmp_path) == [first.name]  # 거절한 것은 아무것도 남기지 않는다
    first.close()
    second = _open(tmp_path, host, memory_mb=8192)  # 앞 세션의 자리가 풀렸다
    second.close()
    assert _left(tmp_path) == []


def test_opening_stops_first_where_owners_cannot_be_told(tmp_path, host, monkeypatch) -> None:
    """`/proc`가 없는 곳(Mac)에서는 docker를 부르거나 작업 폴더를 만들기 전에 `SandboxUnavailable`이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    monkeypatch.setattr(owners, "_PROC", tmp_path / "no-proc")
    with pytest.raises(SandboxUnavailable, match="needs Linux"):
        _open(tmp_path, host)
    assert host.calls == [] and host.reaps == [] and not _work(tmp_path).exists()
