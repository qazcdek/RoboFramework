"""새 프로세스로 명령을 부르는 곳의 단위 테스트. 표준 라이브러리 모듈만 부른다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import threading

from roboframework.services.commands import CommandResult, ModuleRunner


def test_output_and_exit_code_are_returned() -> None:
    """표준 출력과 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    runner = ModuleRunner({"PATH": "/usr/bin:/bin"}, threading.Event())

    result = runner("json.tool", ["--help"], 30.0, True)

    assert result.code == 0
    assert "json.tool" in result.stdout or "usage" in result.stdout


def test_time_limit_ends_the_process() -> None:
    """시간 한도를 넘기면 프로세스를 끝내고 code가 None이다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    runner = ModuleRunner({}, threading.Event())

    result = runner("timeit", ["-n", "1", "-r", "1", "import time; time.sleep(30)"], 0.5, True)

    assert result.code is None


def test_stop_ends_only_interruptible_commands() -> None:
    """멈춤 신호가 오면 끊을 수 있는 명령만 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    stop = threading.Event()
    stop.set()
    runner = ModuleRunner({}, stop)
    sleep = ["-n", "1", "-r", "1", "import time; time.sleep(2)"]

    assert runner("timeit", sleep, 30.0, True).code is None
    assert runner("timeit", sleep, 30.0, False).code == 0


def test_last_error_line() -> None:
    """표준 오류의 마지막 줄을 준다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    assert CommandResult(1, "", "a\nstopped: x\n\n").last_error_line == "stopped: x"
    assert CommandResult(0, "", "").last_error_line == ""
