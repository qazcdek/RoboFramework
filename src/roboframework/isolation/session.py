"""하루치씩 묻는 세션(`open_session`, 4.3). 컨테이너를 한 번 띄우고 JSON 줄을 하나씩 주고받는다.

@doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
"""

import json
import math
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import IO, Any

from .docker import (
    GRACE_SECONDS,
    CommandHost,
    SandboxProcess,
    _call,
    _Collector,
    _create,
    _end_state,
    _last_line,
    _reserve_folder,
    _Run,
    _spawn,
    _stop,
    _timer_args,
    clean_text,
    docker_create_args,
    sandbox_labels,
)
from .errors import (
    SandboxCrashed,
    SandboxError,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxRefused,
    SandboxTimeout,
    SandboxUnavailable,
)
from .folders import claim_work_root
from .limits import SandboxSpec, check_work_root, require_host
from .owners import owner_mark
from .reaper import reap_quietly

# 답 한 줄의 한도(3.3).
ANSWER_BYTES = 2 * 1024 * 1024
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
_FUNCTION = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TOO_LONG = object()
# 샌드박스 이미지 안의 세션 도우미. @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
SESSION_HELPER = "/opt/sandbox/session_helper.py"


def session_command(module: str, function: str, python: str = "python", helper: str = SESSION_HELPER) -> tuple[str, ...]:
    """세션 도우미를 부르는 명령(`SandboxSpec.command`로 준다). `/code`의 `module`에서 `function`을 부른다.

    도우미는 샌드박스 이미지에 든 파일이다. `python`과 `helper`는 테스트가 호스트의 것으로 바꾼다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    if not isinstance(module, str) or not _MODULE.fullmatch(module):
        raise SandboxRefused(f"bad module name {module!r}")
    if not isinstance(function, str) or not _FUNCTION.fullmatch(function):
        raise SandboxRefused(f"bad function name {function!r}")
    settings = json.dumps({"path": "/code", "module": module, "function": function})
    return (python, "-I", helper, settings)


class SandboxSession:
    """열린 세션 하나. `ask`로 한 줄씩 묻고 `close`(또는 `with`의 끝)로 컨테이너와 폴더를 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """

    def __init__(
        self, spec: SandboxSpec, run: _Run, process: SandboxProcess, clock: Callable[[], float], poll_seconds: float
    ) -> None:
        self._spec = spec
        self._run = run
        self._process = process
        self._clock = clock
        self._poll = poll_seconds
        self._started = clock()
        self._began = time.time()
        self._next = 1
        self._lock = threading.Lock()  # ask가 진행 중인 동안 쥔다
        self._closing = threading.Lock()  # _closed를 한 번만 참으로 바꾸게 한다
        self._closed = False
        self._err = _Collector(process.stderr, spec.limits.stdout_kb * 1024)
        self._lines = _Lines(process.stdout, self._kill_quietly)
        self._writer: _Writer | None = None

    @property
    def name(self) -> str:
        """실행 이름(컨테이너 이름)."""
        return self._run.name

    def __enter__(self) -> "SandboxSession":
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if kind is None:
            self.close()
        else:
            self._fail()  # 예외(Ctrl-C 포함)로 나가면 답을 기다리지 않고 곧바로 죽인다

    def ask(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """한 줄을 보내고 답 한 줄을 받아 돌려준다(`v`와 `id`는 뺀다). 4.3의 규칙대로 실패한다."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("another ask is still waiting for its answer")
        try:
            if self._closed:
                raise RuntimeError("the session is closed")
            if not isinstance(message, Mapping) or "v" in message or "id" in message:
                raise SandboxRefused("message must be a mapping without 'v' and 'id'")
            ident = self._next
            try:
                line = json.dumps({"v": 1, "id": ident, **message}, allow_nan=False, ensure_ascii=False)
                data = line.encode("utf-8") + b"\n"
            except (TypeError, ValueError) as error:  # UnicodeEncodeError(짝 없는 서로게이트)도 여기
                raise SandboxRefused(f"message is not plain JSON: {type(error).__name__}") from None
            self._next += 1
            if self._closed:  # 이 ask가 잠금을 쥔 뒤 다른 스레드의 close()가 죽이고 닫았다
                raise RuntimeError("the session is closed")
            try:
                return self._exchange(data, ident)
            except BaseException:
                # SandboxError든 Ctrl-C든 줄의 차례를 더는 믿을 수 없다. 곧바로 죽이고 닫는다.
                self._fail()
                raise
        finally:
            self._lock.release()

    def close(self) -> None:
        """표준 입력을 닫고 `answer_seconds`까지 기다린 뒤 컨테이너, 타이머, 실행 폴더를 거둔다. 몇 번 불러도 된다.

        다른 스레드의 `ask`가 진행 중이면(아직 요청을 쓰기 시작하지 않았더라도) 기다리지 않고 바로 죽이고 거둔다.
        """
        if self._closed:
            return
        if not self._lock.acquire(blocking=False):
            # ask가 진행 중이다. 쓰는 스레드만 보면 ask가 쓰기를 시작하기 전의 틈에서 answer_seconds까지 막힌다.
            self._fail()
            return
        try:
            if self._writer is not None and not self._writer.done.is_set():
                # 쓰는 스레드가 막혀 있다(안쪽이 표준 입력을 읽지 않음). 닫기에서 기다리지 않고 바로 죽인다.
                self._fail()
                return
            if not self._mark_closed():
                return
        finally:
            self._lock.release()
        try:
            self._close_stdin()
            try:
                self._process.wait(timeout=self._spec.limits.answer_seconds)
            except subprocess.TimeoutExpired:
                pass
        finally:
            self._run.discard()

    # ---- 안쪽 ----

    def _exchange(self, data: bytes, ident: int) -> dict[str, Any]:
        stdin = self._process.stdin
        if stdin is None:
            raise SandboxUnavailable("the sandbox has no input stream")
        limits = self._spec.limits
        deadline = min(self._clock() + limits.answer_seconds, self._started + limits.wall_seconds)
        self._lines.expect()
        writing = self._writer = _Writer(stdin, data)
        while True:
            if self._err.over:
                self._kill()
                raise SandboxOutputTooLarge("sandbox stderr exceeded its limit")
            violation = self._lines.violation
            if violation is not None:
                raise SandboxProtocolError(violation)
            if writing.failed:
                self._ended()  # 컨테이너가 이미 끝났다
            ended = self._lines.ended  # 답보다 먼저 읽는다. 거꾸로면 사이에 닿은 마지막 답을 놓친다
            answer = self._lines.answer
            if answer is _TOO_LONG:
                raise SandboxProtocolError(f"answer line exceeds {ANSWER_BYTES} bytes")
            if isinstance(answer, bytes) and writing.done.is_set():
                return _parse(answer, ident)
            if ended and not isinstance(answer, bytes):
                self._ended()
            remaining = deadline - self._clock()
            if remaining <= 0:
                self._kill()
                raise SandboxTimeout("the sandbox did not read the request or answer in time")
            if isinstance(answer, bytes):
                # 답이 쓰기 스레드가 끝났다고 적기보다 먼저 닿을 수 있다. 쓰기가 끝나기를 기다린다.
                writing.done.wait(min(self._poll, remaining))
            else:
                self._lines.wait(min(self._poll, remaining))

    def _ended(self) -> None:
        """답 없이 끝난 컨테이너의 까닭을 예외로 낸다."""
        code = _stop(self._process)
        self._err.finish()
        assert self._run.sandbox_id is not None
        if self._lines.violation is not None:  # 읽는 스레드가 어김을 보고 막 죽인 것이다
            raise SandboxProtocolError(self._lines.violation)
        state, over_memory = _end_state(self._run.host, self._run.sandbox_id, self._began)
        if over_memory:
            raise SandboxMemoryExceeded(f"sandbox exceeded {self._spec.limits.memory_mb}MB")
        exit_code = state.get("ExitCode", code)
        exit_code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else code
        if exit_code != 0:
            raise SandboxCrashed(exit_code, clean_text(self._err.tail()))
        raise SandboxProtocolError("the sandbox ended without answering")

    def _kill(self) -> None:
        if self._run.sandbox_id is not None:
            _call(self._run.host, ["docker", "kill", self._run.sandbox_id])

    def _kill_quietly(self) -> None:
        """읽는 스레드가 규약 어김을 보면 부른다. 다음 `ask`를 기다리지 않고 죽인다."""
        try:
            self._kill()
        except SandboxError:
            pass

    def _fail(self) -> None:
        """실패한 세션은 컨테이너를 곧바로 죽이고 거두고 닫는다(줄의 차례를 더는 믿을 수 없다)."""
        if not self._mark_closed():
            return
        try:
            # 먼저 죽인다. 쓰는 스레드가 막혀 있으면 표준 입력의 close가 그 스레드를 기다리므로 그 뒤에 따로 닫는다.
            self._kill_quietly()
            self._close_stdin()
        finally:
            self._run.discard()

    def _mark_closed(self) -> bool:
        """닫힌 것으로 적는다. 이미 닫혔으면 거짓(거두기를 두 번 하지 않는다)."""
        with self._closing:
            if self._closed:
                return False
            self._closed = True
            return True

    def _close_stdin(self) -> None:
        """표준 입력을 막히지 않게 닫는다. 쓰는 스레드가 아직 쓰고 있으면 따로 된 스레드에서 닫는다."""
        stdin = self._process.stdin
        if stdin is None:
            return

        def close() -> None:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass

        if self._writer is not None and not self._writer.done.is_set():
            threading.Thread(target=close, daemon=True).start()
        else:
            close()


def open_session(
    spec: SandboxSpec,
    *,
    environ: Mapping[str, str] | None = None,
    host: CommandHost | None = None,
    clock: Callable[[], float] = time.monotonic,
    poll_seconds: float = 0.2,
) -> SandboxSession:
    """세션 컨테이너를 만들고 띄운다. 출력 볼륨과 도우미는 없다. 여는 도중의 실패는 만든 것을 거두고 `SandboxError`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    env = os.environ if environ is None else environ
    host = host or CommandHost()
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
    run = _Run(host, name, limits.memory_mb)
    deadline = int(time.time() + limits.wall_seconds + GRACE_SECONDS)
    labels = sandbox_labels(deadline, owner)
    folder = _reserve_folder(spec, work_root, run, run.owner(deadline, owner))
    try:
        run.sandbox_id = _create(host, docker_create_args(spec, folder, labels, None), run)
        folder.write_owner(run.owner(deadline, owner))
        run.timer = f"sandbox-kill-{name}"
        armed = _call(host, _timer_args(run.timer, [run.sandbox_id], limits.wall_seconds + GRACE_SECONDS))
        if armed.returncode != 0:
            run.forget_timer(armed)
            raise SandboxUnavailable(f"cannot arm the outer time limit: {_last_line(armed.stderr)}")
        process = _spawn(host, ["docker", "start", "--attach", "--interactive", run.sandbox_id], run)
        return SandboxSession(spec, run, process, clock, poll_seconds)
    except BaseException as error:
        run.discard()
        if isinstance(error, OSError):
            raise SandboxUnavailable(f"cannot open the session: {error}") from error
        raise


class _Writer:
    """요청 한 줄을 따로 된 스레드에서 쓴다. 안쪽이 표준 입력을 읽지 않아 파이프가 차도 부르는 쪽은 막히지 않는다."""

    def __init__(self, stream: IO[bytes], data: bytes) -> None:
        self.done = threading.Event()
        self.failed = False
        threading.Thread(target=self._write, args=(stream, data), daemon=True).start()

    def _write(self, stream: IO[bytes], data: bytes) -> None:
        try:
            stream.write(data)
            stream.flush()
        except (OSError, ValueError):  # BrokenPipeError 포함: 컨테이너가 끝났다
            self.failed = True
        finally:
            self.done.set()


class _Lines:
    """표준 출력을 늘 끝까지 읽는다. 답을 기다리는 때의 첫 줄만 쥐고(많아야 한 줄), 그 밖의 줄은 규약 어김으로 적고 버린다.

    어김을 처음 보면 `on_violation`(컨테이너를 죽임)을 부른다. 어김 뒤와 한도를 넘은 줄도 계속 읽어 버려 파이프가 차지 않게 한다.
    """

    def __init__(self, stream: IO[bytes] | None, on_violation: Callable[[], None]) -> None:
        self._ready = threading.Condition()
        self._on_violation = on_violation
        self._expecting = False
        self.answer: object = None
        self.violation: str | None = None
        self.ended = False
        threading.Thread(target=self._read, args=(stream,), daemon=True).start()

    def expect(self) -> None:
        with self._ready:
            self._expecting = True
            self.answer = None

    def wait(self, seconds: float) -> None:
        with self._ready:
            if self.answer is None and self.violation is None and not self.ended:
                self._ready.wait(seconds)

    def _read(self, stream: IO[bytes] | None) -> None:
        try:
            while stream is not None:
                line = stream.readline(ANSWER_BYTES + 1)
                if not line:
                    break
                too_long = len(line) > ANSWER_BYTES
                self._take(_TOO_LONG if too_long else line)
                while too_long and line and not line.endswith(b"\n"):  # 한도를 넘은 줄의 나머지를 읽어 버린다
                    line = stream.readline(ANSWER_BYTES + 1)
        except (OSError, ValueError):
            pass
        with self._ready:
            self.ended = True
            self._ready.notify_all()

    def _take(self, line: object) -> None:
        first = False
        with self._ready:
            if self.violation is not None:
                return  # 어김 뒤의 출력은 버린다
            if self._expecting and self.answer is None:
                self._expecting = False
                self.answer = line
                if line is not _TOO_LONG:
                    self._ready.notify_all()
                    return
                self.violation = f"answer line exceeds {ANSWER_BYTES} bytes"
            else:
                self.violation = "the sandbox wrote a line that was not asked for"
            self.answer = None if line is not _TOO_LONG else _TOO_LONG
            first = True
            self._ready.notify_all()
        if first:
            # 죽이는 동안에도 읽기를 멈추지 않는다(파이프가 차면 docker가 막힌다).
            threading.Thread(target=self._on_violation, daemon=True).start()


def _reject_constant(name: str) -> float:
    raise ValueError(f"{name} is not allowed")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not finite")
    return value


def _parse(line: bytes, ident: int) -> dict[str, Any]:
    if not line.endswith(b"\n"):
        raise SandboxProtocolError("the answer line has no newline")
    try:
        data = json.loads(line.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise SandboxProtocolError(f"the answer is not one JSON line: {type(error).__name__}") from None
    if not isinstance(data, dict):
        raise SandboxProtocolError("the answer is not a JSON object")
    version, answer_id = data.pop("v", None), data.pop("id", None)
    if type(version) is not int or version != 1:
        raise SandboxProtocolError("the answer has a wrong 'v'")
    if type(answer_id) is not int or answer_id != ident:
        raise SandboxProtocolError("the answer is for another request")
    return data
