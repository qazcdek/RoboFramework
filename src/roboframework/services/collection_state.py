"""수집 서비스의 상태 파일과 데이터 폴더 잠금.

@doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
"""

import fcntl
import logging
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from roboframework.market import require_aware
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.runner import LOGGER_NAME
from roboframework.storage.files import StorageError, read_json, write_json

_LOG = logging.getLogger(LOGGER_NAME)
_VERSION = 1
_LOCK_TRIES = 5
_LOCK_WAIT_SECONDS = 0.25


def service_folder(data_dir: Path) -> Path:
    """수집 서비스의 파일을 두는 폴더.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    return Path(data_dir) / "services" / "collection"


@dataclass(frozen=True, slots=True, kw_only=True)
class JobState:
    """수집 하나의 마지막 시도와 성공.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """

    first_attempt_at: datetime | None = None
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    completed_slot: datetime | None = None
    problem: str | None = None
    retry_at: datetime | None = None

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if value is None:
                continue
            if item.name != "problem":
                require_aware(value, item.name)
            elif not isinstance(value, str):
                raise TypeError(f"problem must be str or None, got {type(value).__name__}")


class CollectionState:
    """수집마다의 상태와 마지막으로 받은 지수 구성 종목을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = service_folder(data_dir) / "state.json"
        self._jobs: dict[CollectionJob, JobState] = {}
        self._members: tuple[str, ...] = ()
        try:
            self._jobs, self._members = read_json(self._path, _VERSION, _parse, ({}, ()))
        except StorageError as error:
            _LOG.warning("starting with an empty state: %s", error)

    @property
    def members(self) -> tuple[str, ...]:
        """마지막으로 받은 지수 구성 종목의 코드. 받은 적이 없으면 비었다."""
        return self._members

    def job(self, job: CollectionJob) -> JobState:
        """수집 하나의 상태를 돌려준다."""
        return self._jobs.get(job, JobState())

    def put(self, job: CollectionJob, state: JobState) -> None:
        """수집 하나의 상태를 바꾼다."""
        self._jobs[job] = state
        self._save()

    def put_members(self, symbols: Iterable[str]) -> None:
        """지수 구성 종목을 바꾼다."""
        self._members = tuple(symbols)
        self._save()

    def _save(self) -> None:
        jobs = {
            job.value: {item.name: _to_json(getattr(state, item.name)) for item in fields(state)}
            for job, state in self._jobs.items()
        }
        try:
            write_json(self._path, _VERSION, {"jobs": jobs, "members": list(self._members)})
        except OSError as error:
            # 상태는 잃어도 되지만, 디스크가 가득 찼다고 서비스가 죽으면 안 된다.
            _LOG.error("cannot write %s: %s", self._path, error)


class DataFolderInUseError(Exception):
    """다른 수집 서비스가 같은 데이터 폴더를 쓰고 있다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """


class DataFolderLock:
    """수집 서비스 하나만 데이터 폴더를 쓰게 한다. 프로세스가 끝나면 저절로 풀린다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._descriptor: int | None = None

    def __enter__(self) -> "DataFolderLock":
        path = _lock_path(self._data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        # status가 확인하는 짧은 순간과 겹쳐도 거부하지 않도록 몇 번 다시 해 본다.
        for attempt in range(_LOCK_TRIES):
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if attempt + 1 < _LOCK_TRIES:
                    time.sleep(_LOCK_WAIT_SECONDS)
            except BaseException:
                os.close(descriptor)
                raise
            else:
                self._descriptor = descriptor
                return self
        os.close(descriptor)
        raise DataFolderInUseError(f"another collection service is using {self._data_dir}")

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None


def is_service_running(data_dir: Path) -> bool:
    """데이터 폴더를 쓰는 수집 서비스가 있으면 참.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    try:
        descriptor = os.open(_lock_path(data_dir), os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


def _lock_path(data_dir: Path) -> Path:
    return service_folder(data_dir) / "service.lock"


def _to_json(value: datetime | str | None) -> str | None:
    return value.astimezone(UTC).isoformat() if isinstance(value, datetime) else value


def _parse(content: dict[str, object]) -> tuple[dict[CollectionJob, JobState], tuple[str, ...]]:
    jobs = {}
    for name, item in content["jobs"].items():
        values = {
            key: datetime.fromisoformat(value) if key != "problem" and value is not None else value
            for key, value in item.items()
        }
        jobs[CollectionJob(name)] = JobState(**values)
    members = tuple(content["members"])
    if not all(isinstance(symbol, str) for symbol in members):
        raise ValueError("members must be symbols")
    return jobs, members
