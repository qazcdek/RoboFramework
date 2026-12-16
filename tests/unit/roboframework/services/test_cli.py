"""서비스 실행기 명령줄 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import signal
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.services.cli import install_stop_handlers, main
from roboframework.services.runner import (
    HEARTBEAT_FILE_ENV,
    HEARTBEAT_INTERVAL_ENV,
    write_heartbeat,
)


def _environ(tmp_path: Path, interval: str = "1") -> dict[str, str]:
    return {HEARTBEAT_INTERVAL_ENV: interval, HEARTBEAT_FILE_ENV: str(tmp_path / "heartbeat")}


def _stopped() -> threading.Event:
    stop = threading.Event()
    stop.set()
    return stop


@pytest.mark.parametrize("role", ["training", "inference"])
def test_run_returns_zero_and_leaves_fresh_heartbeat(tmp_path: Path, role: str) -> None:
    """run은 0으로 끝나고 healthcheck가 통과하는 heartbeat를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _environ(tmp_path)

    assert main(["run", role], environ=environ, stop=_stopped()) == 0
    assert main(["healthcheck"], environ=environ) == 0


def test_run_with_bad_settings_returns_two(tmp_path: Path) -> None:
    """run은 설정이 잘못되면 2로 끝나고 heartbeat를 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    environ = _environ(tmp_path, interval="soon")

    assert main(["run", "training"], environ=environ, stop=_stopped()) == 2
    assert not (tmp_path / "heartbeat").exists()


def test_healthcheck_without_heartbeat_returns_one(tmp_path: Path) -> None:
    """heartbeat 파일이 없으면 healthcheck는 1이다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    assert main(["healthcheck"], environ=_environ(tmp_path)) == 1


def test_healthcheck_with_stale_heartbeat_returns_one(tmp_path: Path) -> None:
    """heartbeat가 최대 나이보다 오래되면 healthcheck는 1이다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    write_heartbeat(tmp_path / "heartbeat", datetime.now(UTC) - timedelta(seconds=10))

    assert main(["healthcheck"], environ=_environ(tmp_path, interval="1")) == 1


def test_healthcheck_with_bad_settings_returns_two(tmp_path: Path) -> None:
    """healthcheck는 설정이 잘못되면 2다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    assert main(["healthcheck"], environ=_environ(tmp_path, interval="-5")) == 2


@pytest.mark.parametrize("argv", [[], ["serve"], ["run"], ["run", "backtest"]])
def test_unknown_command_or_role_exits_two(tmp_path: Path, argv: list[str]) -> None:
    """명령이 없거나 모르는 명령·서비스면 SystemExit(2)다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    with pytest.raises(SystemExit) as raised:
        main(argv, environ=_environ(tmp_path), stop=_stopped())
    assert raised.value.code == 2


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_stop_handlers_set_event(signum: signal.Signals) -> None:
    """SIGTERM과 SIGINT를 받으면 stop이 설정된다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    stop = threading.Event()
    try:
        install_stop_handlers(stop)
        signal.raise_signal(signum)
        assert stop.is_set()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def test_stop_handlers_require_main_thread() -> None:
    """주 스레드가 아니면 처리기를 달 수 없다(ValueError).

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    errors: list[ValueError] = []

    def _install() -> None:
        try:
            install_stop_handlers(threading.Event())
        except ValueError as error:
            errors.append(error)

    thread = threading.Thread(target=_install)
    thread.start()
    thread.join()

    assert len(errors) == 1
