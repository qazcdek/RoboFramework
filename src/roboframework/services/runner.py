"""서비스 실행기: 서비스 하나를 돌리고 heartbeat로 살아 있음을 알린다.

@doc: knowledge/semantic/design/Deploy.md#5-서비스-실행기
"""

import logging
import math
import os
import tempfile
import threading
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

LOGGER_NAME = "roboframework.services"
HEARTBEAT_INTERVAL_ENV = "ROBOFRAMEWORK_HEARTBEAT_INTERVAL"
HEARTBEAT_FILE_ENV = "ROBOFRAMEWORK_HEARTBEAT_FILE"
DEFAULT_HEARTBEAT_INTERVAL = 10.0
DEFAULT_HEARTBEAT_FILE = Path("/tmp/roboframework/heartbeat")
HEARTBEAT_MAX_AGE_FACTOR = 3

_logger = logging.getLogger(LOGGER_NAME)


class ServiceRole(StrEnum):
    """서비스 종류. 값이 Compose의 `command` 인자와 같다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """

    TRAINING = "training"
    INFERENCE = "inference"
    COLLECTION = "collection"
    HOMEWORK = "homework"
    TARGETS = "targets"
    TRADING = "trading"
    TELEGRAM = "telegram"
    REALTIME = "realtime"


@dataclass(frozen=True)
class ServiceSettings:
    """서비스 설정. 만들 때 heartbeat 간격을 검사한다.

    @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
    """

    heartbeat_interval: float
    heartbeat_file: Path

    def __post_init__(self) -> None:
        if not math.isfinite(self.heartbeat_interval) or self.heartbeat_interval <= 0:
            raise ValueError(
                f"heartbeat interval must be a finite number greater than 0, "
                f"got {self.heartbeat_interval!r}"
            )

    @property
    def heartbeat_max_age(self) -> float:
        """healthcheck가 heartbeat를 살아 있다고 보는 가장 긴 나이(초)."""
        return self.heartbeat_interval * HEARTBEAT_MAX_AGE_FACTOR

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "ServiceSettings":
        """환경 변수에서 설정을 읽는다. 잘못된 값은 변수 이름을 담은 `ValueError`다.

        @doc: knowledge/semantic/design/Deploy.md#51-서비스-종류와-설정
        """
        raw_interval = environ.get(HEARTBEAT_INTERVAL_ENV)
        raw_file = environ.get(HEARTBEAT_FILE_ENV)
        if raw_file is not None and raw_file == "":
            raise ValueError(f"{HEARTBEAT_FILE_ENV} must not be empty")
        heartbeat_file = DEFAULT_HEARTBEAT_FILE if raw_file is None else Path(raw_file)
        if raw_interval is None:
            return cls(DEFAULT_HEARTBEAT_INTERVAL, heartbeat_file)
        try:
            return cls(float(raw_interval), heartbeat_file)
        except ValueError as error:
            raise ValueError(f"{HEARTBEAT_INTERVAL_ENV}={raw_interval!r}: {error}") from error


def _utc_now() -> datetime:
    return datetime.now(UTC)


def run_service(
    role: ServiceRole,
    settings: ServiceSettings,
    stop: threading.Event,
    *,
    clock: Callable[[], datetime] = _utc_now,
    work: Callable[[], None] | None = None,
) -> int:
    """서비스 하나를 `stop`이 설정될 때까지 돌린다. 정상이면 0, 할 일이 죽었으면 1이다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    activity = "idle" if work is None else "working"
    _logger.info("%s service started: %s, pid=%d", role, activity, os.getpid())
    worker = None if work is None else _Worker(role, work, stop)

    is_beating = True

    def beat() -> None:
        nonlocal is_beating
        try:
            write_heartbeat(settings.heartbeat_file, clock())
        except OSError as error:
            # 할 일이 있으면 계속한다. Docker 없이 켠 서비스는 끝나면 아무도 다시 켜지 않는다.
            if worker is None:
                raise
            if is_beating:
                _logger.error("%s heartbeat failed, work goes on: %s", role, error)
            is_beating = False
            return
        if not is_beating:
            _logger.info("%s heartbeat recovered", role)
        is_beating = True
        _logger.log(logging.INFO if worker is None else logging.DEBUG, "%s service alive", role)

    if worker is not None:
        worker.start()
    try:
        while True:
            beat()
            if stop.wait(settings.heartbeat_interval):
                break
        _logger.info("%s service stopping", role)
        while worker is not None and worker.is_alive():
            worker.join(settings.heartbeat_interval)
            beat()
    finally:
        if worker is not None:
            stop.set()
            worker.join()
    return 1 if worker is not None and worker.has_failed else 0


class _Worker(threading.Thread):
    """heartbeat와 따로 할 일을 돌리는 스레드. 할 일이 죽으면 서비스를 멈춘다."""

    def __init__(self, role: ServiceRole, work: Callable[[], None], stop: threading.Event) -> None:
        super().__init__(name=f"{role}-work")
        self._role = role
        self._work = work
        self._stop_event = stop
        self.has_failed = False

    def run(self) -> None:
        try:
            self._work()
        except BaseException as error:
            self.has_failed = True
            place = error_place(error)
            _logger.error("%s work failed: %s (%s)", self._role, type(error).__name__, place)
        else:
            if not self._stop_event.is_set():
                self.has_failed = True
                _logger.error("%s work ended without a stop", self._role)
        finally:
            self._stop_event.set()


def error_place(error: BaseException) -> str:
    """예외가 난 파일과 줄. 예외의 글에는 키가 있을 수 있어 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#52-서비스-실행
    """
    frames = traceback.extract_tb(error.__traceback__)
    return f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "unknown"


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(f"time must be timezone-aware, got {now!r}")


def write_heartbeat(path: Path, now: datetime) -> None:
    """`now`를 ISO 8601 문자열로 heartbeat 파일에 원자적으로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    _require_aware(now)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
            temp_file.write(now.isoformat())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def is_heartbeat_fresh(path: Path, max_age: float, now: datetime) -> bool:
    """heartbeat 파일의 시각이 `now` 이전이고 `max_age`초 안이면 `True`다.

    @doc: knowledge/semantic/design/Deploy.md#53-heartbeat
    """
    _require_aware(now)
    try:
        written_at = datetime.fromisoformat(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if written_at.tzinfo is None or written_at.utcoffset() is None:
        return False
    age = (now - written_at).total_seconds()
    return 0 <= age <= max_age
