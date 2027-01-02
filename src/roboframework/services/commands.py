"""서비스가 다른 구성 요소의 명령을 새 프로세스로 부르는 곳.

@doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
"""

import os
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

# 끝내라고 한 뒤 강제로 끝낼 때까지 기다리는 시간(초).
TERMINATE_WAIT = 10.0
_POLL_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class CommandResult:
    """명령 하나의 결과. 시간 한도를 넘거나 끊었으면 code가 None이다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """

    code: int | None
    stdout: str
    stderr: str

    @property
    def last_error_line(self) -> str:
        """표준 오류의 마지막 줄. 없으면 빈 글이다."""
        lines = [line for line in self.stderr.splitlines() if line.strip()]
        return lines[-1].strip() if lines else ""


# (모듈, 인자, 시간 한도 초, 멈춤 신호에 끊을지) -> 결과
RunModule = Callable[[str, Sequence[str], float, bool], CommandResult]


class ModuleRunner:
    """`python -m <모듈> <인자>`를 새 프로세스로 돌린다. 환경 변수는 서비스의 것을 그대로 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """

    def __init__(self, environ: Mapping[str, str], stop: threading.Event) -> None:
        self._environ = dict(environ)
        self._stop = stop

    def __call__(
        self, module: str, args: Sequence[str], timeout: float, interruptible: bool
    ) -> CommandResult:
        """명령을 돌려 결과를 돌려준다. 한도를 넘거나 멈춤 신호에 끊으면 code가 None이다."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = subprocess.Popen(
                [sys.executable, "-m", module, *args],
                stdout=out,
                stderr=err,
                stdin=subprocess.DEVNULL,
                env=self._environ,
            )
            code = self._wait(process, max(timeout, 0.0), interruptible)
            out.seek(0)
            err.seek(0)
            return CommandResult(
                code=code,
                stdout=out.read().decode("utf-8", errors="replace"),
                stderr=err.read().decode("utf-8", errors="replace"),
            )

    def _wait(self, process: subprocess.Popen[bytes], timeout: float, interruptible: bool) -> int | None:
        remaining = timeout
        while remaining > 0:
            try:
                return process.wait(min(_POLL_SECONDS, remaining))
            except subprocess.TimeoutExpired:
                remaining -= _POLL_SECONDS
            if interruptible and self._stop.is_set():
                break
        _end(process)
        return None


def _end(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        process.send_signal(signal.SIGTERM)
    else:
        process.terminate()
    try:
        process.wait(TERMINATE_WAIT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
