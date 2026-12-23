"""수집 서비스의 상태 파일과 잠금의 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from roboframework.services import collection_state
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import (
    CollectionState,
    DataFolderInUseError,
    DataFolderLock,
    JobState,
    is_service_running,
)

NOW = datetime(2026, 12, 17, 3, tzinfo=UTC)
JOB = CollectionJob.DAILY_BARS


def test_state_survives_restart(tmp_path: Path) -> None:
    """적은 상태와 구성 종목을 다시 읽는다. 적지 않은 수집은 비었다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    state = CollectionState(tmp_path)
    saved = JobState(first_attempt_at=NOW, completed_slot=NOW, problem="AUTH")
    state.put(JOB, saved)
    state.put_members(["005930", "000660"])

    loaded = CollectionState(tmp_path)

    assert loaded.job(JOB) == saved
    assert loaded.job(CollectionJob.MINUTE_BARS) == JobState()
    assert loaded.members == ("005930", "000660")


def test_broken_state_starts_empty(tmp_path: Path) -> None:
    """깨진 상태 파일이면 빈 상태로 시작한다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    CollectionState(tmp_path).put(JOB, JobState(last_success_at=NOW))
    next(tmp_path.rglob("state.json")).write_text("{")

    assert CollectionState(tmp_path).job(JOB) == JobState()


def test_unwritable_state_is_kept_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """상태 파일을 쓰지 못해도 예외 없이 기억한 값으로 계속한다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """

    def full_disk(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(collection_state, "write_json", full_disk)
    state = CollectionState(tmp_path)

    state.put(JOB, JobState(last_success_at=NOW))

    assert state.job(JOB).last_success_at == NOW


def test_lock_admits_one_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """잠금을 쥔 서비스가 있으면 거부하고, 끝나면 다시 쥘 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    monkeypatch.setattr(collection_state, "_LOCK_WAIT_SECONDS", 0)
    assert not is_service_running(tmp_path)
    with DataFolderLock(tmp_path):
        assert is_service_running(tmp_path)
        with pytest.raises(DataFolderInUseError), DataFolderLock(tmp_path):
            pass
    assert not is_service_running(tmp_path)
    with DataFolderLock(tmp_path):
        pass
