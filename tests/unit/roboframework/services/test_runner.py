"""서비스 실행기의 설정, 실행, heartbeat 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import logging
import threading
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from roboframework.services.runner import (
    DEFAULT_HEARTBEAT_FILE,
    DEFAULT_HEARTBEAT_INTERVAL,
    HEARTBEAT_FILE_ENV,
    HEARTBEAT_INTERVAL_ENV,
    LOGGER_NAME,
    ServiceRole,
    ServiceSettings,
    is_heartbeat_fresh,
    run_service,
    write_heartbeat,
)

NOW = datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)


class _StopAfter(threading.Event):
    """`wait`를 정해진 횟수만큼 부르면 설정되는 이벤트. 실제로 기다리지 않는다."""

    def __init__(self, waits: int) -> None:
        super().__init__()
        self.remaining = waits
        self.timeouts: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.timeouts.append(timeout)
        self.remaining -= 1
        if self.remaining <= 0:
            self.set()
        return self.is_set()


def test_service_role_values_match_compose_commands() -> None:
    """서비스 종류의 값이 Compose의 command 인자와 같다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    roles = ["training", "inference", "collection", "homework", "targets", "trading", "telegram", "realtime"]
    assert [role.value for role in ServiceRole] == roles
    assert ServiceRole("inference") is ServiceRole.INFERENCE


def test_unknown_service_role_is_rejected() -> None:
    """모르는 서비스 이름은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    with pytest.raises(ValueError):
        ServiceRole("backtest")


def test_settings_from_env_uses_defaults() -> None:
    """환경 변수가 없으면 기본값을 쓰고, 최대 나이는 간격의 3배다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    settings = ServiceSettings.from_env({})

    assert settings.heartbeat_interval == DEFAULT_HEARTBEAT_INTERVAL
    assert settings.heartbeat_file == DEFAULT_HEARTBEAT_FILE
    assert settings.heartbeat_max_age == 3 * DEFAULT_HEARTBEAT_INTERVAL


def test_settings_from_env_reads_variables(tmp_path: Path) -> None:
    """환경 변수의 간격과 파일 경로를 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    environ = {HEARTBEAT_INTERVAL_ENV: "0.5", HEARTBEAT_FILE_ENV: str(tmp_path / "hb")}

    settings = ServiceSettings.from_env(environ)

    assert settings == ServiceSettings(0.5, tmp_path / "hb")
    assert settings.heartbeat_max_age == 1.5


@pytest.mark.parametrize("raw", ["", "abc", "0", "-1", "nan", "inf"])
def test_settings_from_env_rejects_bad_interval(raw: str) -> None:
    """수가 아니거나 0 이하이거나 유한하지 않은 간격은 변수 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    with pytest.raises(ValueError, match=HEARTBEAT_INTERVAL_ENV):
        ServiceSettings.from_env({HEARTBEAT_INTERVAL_ENV: raw})


def test_settings_from_env_rejects_empty_file() -> None:
    """빈 파일 경로는 변수 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    with pytest.raises(ValueError, match=HEARTBEAT_FILE_ENV):
        ServiceSettings.from_env({HEARTBEAT_FILE_ENV: ""})


def test_settings_constructor_rejects_non_positive_interval(tmp_path: Path) -> None:
    """설정을 만들 때 0 이하의 간격은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """
    with pytest.raises(ValueError):
        ServiceSettings(0.0, tmp_path / "hb")


def test_run_service_beats_until_stopped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """stop이 설정될 때까지 간격마다 heartbeat와 로그를 남기고 0을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    settings = ServiceSettings(2.0, tmp_path / "state" / "heartbeat")
    stop = _StopAfter(waits=3)
    times = iter([NOW, NOW + timedelta(seconds=2), NOW + timedelta(seconds=4)])
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    result = run_service(ServiceRole.TRAINING, settings, stop, clock=lambda: next(times))

    assert result == 0
    assert stop.timeouts == [2.0, 2.0, 2.0]
    assert settings.heartbeat_file.read_text(encoding="utf-8") == (
        NOW + timedelta(seconds=4)
    ).isoformat()
    messages = [record.getMessage() for record in caplog.records]
    assert messages[0].startswith("training service started: idle, pid=")
    assert messages[1:] == ["training service alive"] * 3 + ["training service stopping"]


def test_run_service_beats_once_when_already_stopped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """stop이 처음부터 설정되어 있어도 heartbeat를 한 번 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    settings = ServiceSettings(10.0, tmp_path / "heartbeat")
    stop = threading.Event()
    stop.set()
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    result = run_service(ServiceRole.INFERENCE, settings, stop, clock=lambda: NOW)

    assert result == 0
    assert is_heartbeat_fresh(settings.heartbeat_file, 0.0, NOW)
    assert caplog.records[-1].getMessage() == "inference service stopping"


def test_run_service_raises_when_heartbeat_cannot_be_written(tmp_path: Path) -> None:
    """heartbeat를 쓰지 못하면 OSError를 그대로 낸다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")
    settings = ServiceSettings(10.0, blocker / "heartbeat")
    stop = threading.Event()
    stop.set()

    with pytest.raises(OSError):
        run_service(ServiceRole.TRAINING, settings, stop, clock=lambda: NOW)


def test_write_heartbeat_then_fresh(tmp_path: Path) -> None:
    """쓴 heartbeat를 읽어 살아 있다고 보고, 임시 파일을 남기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    path = tmp_path / "nested" / "heartbeat"

    write_heartbeat(path, NOW)

    assert path.read_text(encoding="utf-8") == "2026-12-16T09:00:00+00:00"
    assert is_heartbeat_fresh(path, 30.0, NOW + timedelta(seconds=30))
    assert [p.name for p in path.parent.iterdir()] == ["heartbeat"]


def test_write_heartbeat_rejects_naive_time(tmp_path: Path) -> None:
    """시간대 없는 시각은 ValueError이고 파일을 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    with pytest.raises(ValueError):
        write_heartbeat(tmp_path / "heartbeat", NOW.replace(tzinfo=None))
    assert not (tmp_path / "heartbeat").exists()


def test_heartbeat_compares_across_time_zones(tmp_path: Path) -> None:
    """다른 시간대로 쓴 시각도 같은 순간으로 비교한다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    path = tmp_path / "heartbeat"
    seoul = NOW.astimezone(timezone(timedelta(hours=9)))
    write_heartbeat(path, seoul)

    assert is_heartbeat_fresh(path, 1.0, NOW)


@pytest.mark.parametrize(
    ("content", "age"),
    [
        (None, 0),
        ("not a time", 0),
        ("2026-12-16T09:00:00", 0),
        (NOW.isoformat(), 31),
        (NOW.isoformat(), -1),
    ],
    ids=["missing", "garbage", "naive", "stale", "future"],
)
def test_heartbeat_not_fresh(tmp_path: Path, content: str | None, age: int) -> None:
    """없는 파일, 깨진 내용, 시간대 없음, 오래됨, 미래는 살아 있지 않다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    path = tmp_path / "heartbeat"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    assert not is_heartbeat_fresh(path, 30.0, NOW + timedelta(seconds=age))


def test_is_heartbeat_fresh_rejects_naive_now(tmp_path: Path) -> None:
    """시간대 없는 now는 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    write_heartbeat(tmp_path / "heartbeat", NOW)

    with pytest.raises(ValueError):
        is_heartbeat_fresh(tmp_path / "heartbeat", 30.0, NOW.replace(tzinfo=None))


def test_run_service_waits_for_work_to_finish(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """할 일은 다른 스레드에서 돌고, 멈추라고 하면 끝날 때까지 기다린 뒤 0이다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    stop = threading.Event()
    finished: list[bool] = []
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    def work() -> None:
        stop.set()
        threading.Event().wait(0.05)
        finished.append(True)

    settings = ServiceSettings(0.01, tmp_path / "heartbeat")

    assert run_service(ServiceRole.COLLECTION, settings, stop, work=work) == 0
    assert finished == [True]
    messages = [record.getMessage() for record in caplog.records]
    assert messages[0].startswith("collection service started: working")
    assert "collection service alive" not in messages


def test_run_service_fails_when_work_dies(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """할 일이 예외로 죽으면 바로 1이고, 예외의 글은 로그에 없다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """

    def work() -> None:
        raise RuntimeError("secret-text")

    settings = ServiceSettings(60.0, tmp_path / "heartbeat")

    assert run_service(ServiceRole.COLLECTION, settings, threading.Event(), work=work) == 1
    assert "RuntimeError (test_runner.py:" in caplog.text
    assert "secret-text" not in caplog.text


def test_run_service_fails_when_work_ends_early(tmp_path: Path) -> None:
    """할 일이 멈추라는 신호 없이 끝나면 1이다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    settings = ServiceSettings(60.0, tmp_path / "heartbeat")

    assert run_service(ServiceRole.COLLECTION, settings, threading.Event(), work=int) == 1


def test_run_service_keeps_working_when_heartbeat_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """할 일이 있으면 heartbeat를 쓰지 못해도 계속하고, 실패와 회복을 한 번씩만 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    blocker = tmp_path / "state"
    blocker.write_text("")
    settings = ServiceSettings(0.01, blocker / "heartbeat")
    stop = threading.Event()
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)

    def work() -> None:
        assert not stop.wait(0.1)
        blocker.unlink()
        assert not stop.wait(0.1)
        stop.set()

    assert run_service(ServiceRole.COLLECTION, settings, stop, work=work) == 0
    assert settings.heartbeat_file.exists()
    assert caplog.text.count("heartbeat failed") == 1
    assert caplog.text.count("heartbeat recovered") == 1
