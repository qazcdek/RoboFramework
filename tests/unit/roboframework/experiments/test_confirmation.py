"""확인 장부: 돌리기 전에 적기, 한 후보 한 번, 분기와 전체의 한도, 깨진 장부의 거절, 잠금.

@doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
"""

import hashlib
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.experiments.acceptance import CRITERIA, Gate
from roboframework.experiments.confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationAttempt,
    ConfirmationLedger,
    ConfirmationLimitError,
    candidate_id,
)
from roboframework.storage import StorageError

# 한국 날짜로 2026Q4.
NOW = datetime(2026, 11, 2, 3, tzinfo=UTC)


def _hex(seed: int) -> str:
    return hashlib.sha256(str(seed).encode()).hexdigest()


def _attempt(seed: int, started_at: datetime = NOW) -> ConfirmationAttempt:
    return ConfirmationAttempt(
        candidate_id=_hex(seed),
        settings_id="v5",
        criteria_version=CRITERIA.version,
        model_sha256=_hex(1000 + seed),
        early_data={"start": "2016-01-04", "status": "full"},
        delisted_sha256=_hex(2000),
        started_at=started_at,
    )


def _finished(attempt: ConfirmationAttempt) -> ConfirmationAttempt:
    gate = Gate(name="confirmation", passed=False, failures=("m 1.0000 < 1.645",))
    return replace(attempt, passed=False, gates={"confirmation": gate.to_document(), "m": 1.0})


def test_candidate_id_is_the_experiment_or_the_hash_of_the_sorted_members() -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    one, two = _hex(1), _hex(2)
    assert candidate_id([one]) == one
    joined = hashlib.sha256("\n".join(sorted([one, two])).encode()).hexdigest()
    assert candidate_id([two, one]) == candidate_id([one, two]) == joined
    for wrong, error in (([], ValueError), ([one, one], ValueError), (["abc"], ValueError), (one, TypeError)):
        with pytest.raises(error):
            candidate_id(wrong)  # type: ignore[arg-type]


def test_the_attempt_is_written_before_running_and_finished_after(tmp_path: Path) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    attempt = _attempt(1)
    ledger.begin(attempt)
    assert ledger.count() == 1 and ledger.attempts() == (attempt,)
    stored = json.loads((tmp_path / f"{attempt.candidate_id}.json").read_text(encoding="utf-8"))
    assert stored["format"] == "roboframework.confirmation" and stored["passed"] is None
    done = _finished(attempt)
    ledger.finish(done)
    assert ledger.attempts() == (done,)
    with pytest.raises(ValueError, match="already finished"):
        ledger.finish(done)
    with pytest.raises(ValueError, match="not started"):
        ledger.finish(_finished(_attempt(2)))
    with pytest.raises(ValueError, match="no result|not have a result"):
        ledger.begin(done)


def test_finishing_may_not_change_what_was_written_before(tmp_path: Path) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    ledger.begin(_attempt(1))
    with pytest.raises(ValueError, match="only the result"):
        ledger.finish(replace(_finished(_attempt(1)), model_sha256=_hex(9)))
    ledger.finish(replace(_attempt(1), error="stopped"))
    assert ledger.attempts()[0].error == "stopped"


def test_a_candidate_is_confirmed_once_even_in_another_quarter(tmp_path: Path) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    ledger.begin(_attempt(1))
    with pytest.raises(ConfirmationAlreadyUsedError):
        ledger.begin(_attempt(1, NOW + timedelta(days=120)))
    with pytest.raises(ConfirmationAlreadyUsedError):
        ledger.require_open(_attempt(1))


def test_three_per_quarter_and_ten_in_total(tmp_path: Path) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    seed = 0
    for quarter in range(4):
        for _ in range(3):
            seed += 1
            if seed > 10:
                break
            ledger.begin(_attempt(seed, NOW + timedelta(days=92 * quarter)))
        if quarter < 3:
            with pytest.raises(ConfirmationLimitError, match="in 20"):
                ledger.begin(_attempt(100 + quarter, NOW + timedelta(days=92 * quarter)))
    assert ledger.count() == 10
    with pytest.raises(ConfirmationLimitError, match="limit is 10"):
        ledger.begin(_attempt(200, NOW + timedelta(days=92 * 5)))
    looser = ConfirmationLedger(tmp_path, criteria=replace(CRITERIA, confirmations_total=11))
    looser.begin(_attempt(201, NOW + timedelta(days=92 * 5)))


def test_a_damaged_ledger_is_refused(tmp_path: Path) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    ledger.begin(_attempt(1))
    (tmp_path / f"{_hex(2)}.json").write_text("{broken", encoding="utf-8")
    assert ledger.count() == 2
    with pytest.raises(StorageError):
        ledger.attempts()
    with pytest.raises(StorageError):
        ledger.begin(_attempt(3))
    assert ledger.count() == 2
    # 너무 깊게 겹친 JSON도 깨진 파일이다.
    deep = "[" * 100_000 + "]" * 100_000
    (tmp_path / f"{_hex(2)}.json").write_text(deep, encoding="utf-8")
    with pytest.raises(StorageError):
        ledger.attempts()
    with pytest.raises(StorageError):
        ledger.begin(_attempt(3))


@pytest.mark.parametrize(
    "change",
    [
        lambda document: document | {"extra": 1},
        lambda document: {key: value for key, value in document.items() if key != "error"},
        lambda document: document | {"format_version": 2},
        lambda document: document | {"criteria_version": "2"},
        lambda document: document | {"started_at": "2026-11-02T03:00:00"},
        lambda document: document | {"candidate_id": _hex(5)},
    ],
)
def test_wrong_records_are_unreadable(tmp_path: Path, change) -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    ledger.begin(_attempt(1))
    path = tmp_path / f"{_hex(1)}.json"
    path.write_text(json.dumps(change(json.loads(path.read_text(encoding="utf-8")))), encoding="utf-8")
    with pytest.raises(StorageError):
        ledger.attempts()


def test_attempt_values_are_checked() -> None:
    """확인 장부의 시험.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    with pytest.raises(ValueError):
        replace(_attempt(1), candidate_id="x")
    with pytest.raises(ValueError):
        replace(_attempt(1), started_at=datetime(2026, 11, 2))
    with pytest.raises(ValueError, match="together"):
        replace(_attempt(1), passed=True)
    with pytest.raises(ValueError, match="with a result"):
        replace(_finished(_attempt(1)), error="x")
    with pytest.raises(TypeError):
        replace(_attempt(1), early_data={"day": datetime(2026, 1, 1, tzinfo=UTC)})
    assert _attempt(1).quarter == "2026Q4"
    assert _attempt(1, datetime(2026, 12, 31, 16, tzinfo=UTC)).quarter == "2027Q1"


def test_parallel_writers_do_not_go_over_the_quarter_limit(tmp_path: Path) -> None:
    """flock은 열린 파일마다 걸리므로 스레드마다 따로 연 장부도 서로 기다린다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    found: list[str] = []
    start = threading.Barrier(6)

    def begin(seed: int) -> None:
        start.wait()
        try:
            ConfirmationLedger(tmp_path).begin(_attempt(seed))
            found.append("ok")
        except ConfirmationLimitError:
            found.append("limit")

    threads = [threading.Thread(target=begin, args=(seed,)) for seed in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(found) == ["limit"] * 3 + ["ok"] * 3
    assert ConfirmationLedger(tmp_path).count() == 3


def test_the_incumbent_is_kept_and_old_records_still_read(tmp_path: Path) -> None:
    """시도 33의 ID와 해시는 시작할 때 적고 바꾸지 못한다. 그 키가 없는 옛 기록도 읽는다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path)
    with_incumbent = replace(_attempt(1), incumbent={"experiment_id": _hex(33), "model_sha256": _hex(34)})
    ledger.begin(with_incumbent)
    stored = json.loads((tmp_path / f"{_hex(1)}.json").read_text(encoding="utf-8"))
    assert stored["incumbent"]["experiment_id"] == _hex(33)
    with pytest.raises(ValueError, match="only the result"):
        ledger.finish(replace(_finished(with_incumbent), incumbent=None))
    ledger.begin(_attempt(2))
    old = json.loads((tmp_path / f"{_hex(2)}.json").read_text(encoding="utf-8"))
    assert "incumbent" not in old
    assert {item.candidate_id for item in ledger.attempts()} == {_hex(1), _hex(2)}


def test_unknown_files_in_the_folder_are_refused(tmp_path: Path) -> None:
    """기록, 잠금 파일, 수익 폴더 밖의 것이 있으면 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    ledger = ConfirmationLedger(tmp_path / "ledger")
    ledger.require_known_files()
    ledger.begin(_attempt(1))
    (tmp_path / "ledger" / "returns").mkdir()
    (tmp_path / "ledger" / "returns" / f"{_hex(1)}.json").write_text("{}", encoding="utf-8")
    ledger.require_known_files()
    for name in ("notes.txt", "returns/old.json", "sub"):
        path = tmp_path / "ledger" / name
        if name == "sub":
            path.mkdir()
        else:
            path.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="unknown file"):
            ledger.require_known_files()
        path.rmdir() if path.is_dir() else path.unlink()
    ledger.require_known_files()
