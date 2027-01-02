"""실험 자료 사본의 내용, 보존, 공유와 훼손 검사를 확인한다.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from roboframework.experiments import replay_inputs
from roboframework.experiments.replay_inputs import capture_inputs, verify_inputs
from roboframework.storage.files import StorageError

RAW = "marketdata/daily_raw/KR/2026.parquet"
ADJUSTED = "marketdata/daily_adjusted/KR/2026.parquet"
PROGRESS = "marketdata/flow/KR/investor/progress.json"
TOOL_COLUMN = f"tool_columns/{'a' * 64}.jsonl"


def _write(root: Path, name: str, value: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)
    return path


def test_snapshot_keeps_only_research_inputs(tmp_path: Path) -> None:
    """연구에 필요한 파일만 보존한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    values = {
        RAW: b"raw",
        ADJUSTED: b"adjusted",
        "marketdata/daily_raw/KR/provisional.json": b"provisional",
        "marketdata/daily_adjusted/KR/state.json": b"state",
        "marketdata/index_daily/KR/KOSPI200.parquet": b"index",
        "marketdata/security_group/KR/groups.json": b"groups",
        "marketdata/delisted/KR/delisted.csv": b"delisted",
        "marketdata/delisted/KR/delisted.json": b"coverage",
        "marketdata/backfill/KR/status.json": b"status",
    }
    for name, content in values.items():
        _write(data, name, content)
    discarded = (
        ".env",
        "marketdata/daily_raw/KR/.lock",
        "marketdata/daily_raw/US/2026.parquet",
        "marketdata/minute/KR/2026.parquet",
        "marketdata/delisted/KR/delisted.old.csv",
        PROGRESS,
    )
    for name in discarded:
        _write(data, name, b"unrelated")
    proposal = "journal/000003/proposal.json"
    extra = {
        proposal: _write(tmp_path, "proposal.json", b"proposal"),
        TOOL_COLUMN: _write(tmp_path, "column.jsonl", b"column"),
    }
    snapshot = capture_inputs(store, data, extra)
    frozen = verify_inputs(store, snapshot)
    for name, content in values.items():
        assert (frozen / "data" / name).read_bytes() == content
    for name in discarded:
        assert not (frozen / "data" / name).exists()
    assert (frozen / proposal).read_bytes() == b"proposal"
    assert (frozen / TOOL_COLUMN).read_bytes() == b"column"

    snapshot_with_flows = capture_inputs(store, data, extra, include_flows=True)
    assert snapshot != snapshot_with_flows
    assert (verify_inputs(store, snapshot_with_flows) / "data" / PROGRESS).read_bytes() == b"unrelated"


def test_snapshot_keeps_original_bytes_and_reuses_unchanged_files(tmp_path: Path) -> None:
    """원본이 바뀌어도 고정한 파일은 같고 바이트가 같은 파일을 공유한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    source = _write(data, RAW, b"first")
    _write(data, ADJUSTED, b"adjusted")
    first = capture_inputs(store, data, {})
    assert capture_inputs(store, data, {}) == first
    source.write_bytes(b"second")
    second = capture_inputs(store, data, {})
    assert first != second
    before, after = (verify_inputs(store, snapshot) / "data" for snapshot in (first, second))
    assert (before / RAW).read_bytes() == b"first"
    assert (after / RAW).read_bytes() == b"second"
    assert (after / RAW).stat().st_ino != source.stat().st_ino
    assert (before / ADJUSTED).stat().st_ino == (after / ADJUSTED).stat().st_ino
    assert len(list((store / "blobs").iterdir())) == 3


def test_capture_from_two_workers_publishes_the_same_snapshot(tmp_path: Path) -> None:
    """동시에 고정한 입력은 같은 지문으로 공개한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    _write(data, RAW, b"x" * 8192)
    _write(data, ADJUSTED, b"adjusted")
    with ThreadPoolExecutor(max_workers=3) as pool:
        captures = [pool.submit(capture_inputs, store, data, {}) for _ in range(6)]
        snapshots = {result.result() for result in captures}
    assert len(snapshots) == 1
    snapshot = verify_inputs(store, snapshots.pop())
    assert list((store / "snapshots").iterdir()) == [snapshot]


def test_replay_refuses_modified_files_even_when_the_source_is_unchanged(tmp_path: Path) -> None:
    """사본의 파일이 바뀌면 원본과 관계없이 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    _write(data, RAW, b"original")
    snapshot = capture_inputs(store, data, {})
    frozen = verify_inputs(store, snapshot)
    path = frozen / "data" / RAW
    path.chmod(0o644)
    path.write_bytes(b"changed")
    with pytest.raises(StorageError, match="checksum"):
        verify_inputs(store, snapshot)
    with pytest.raises(StorageError, match="checksum"):
        capture_inputs(store, data, {})


def test_replay_refuses_a_changed_file_list_or_manifest(tmp_path: Path) -> None:
    """파일 목록이나 명세가 바뀌면 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    _write(data, RAW, b"original")
    snapshot = capture_inputs(store, data, {})
    frozen = verify_inputs(store, snapshot)
    extra_file = _write(frozen, "data/" + ADJUSTED, b"added")
    with pytest.raises(StorageError, match="file list"):
        verify_inputs(store, snapshot)
    extra_file.unlink()
    manifest = frozen / "manifest.json"
    manifest.chmod(0o644)
    manifest.write_text("{}")
    with pytest.raises(StorageError, match="manifest checksum"):
        verify_inputs(store, snapshot)


def test_snapshot_rejects_unknown_paths_and_links(tmp_path: Path) -> None:
    """정해진 범위 밖의 경로와 링크는 담지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    raw = _write(data, RAW, b"raw")
    with pytest.raises(ValueError, match="input path"):
        capture_inputs(store, data, {"journal/000001/../../outside.json": raw})
    with pytest.raises(ValueError, match="input path"):
        capture_inputs(store, data, {"journal/000001/trade_gate.json": raw})
    with pytest.raises(ValueError, match="snapshot"):
        verify_inputs(store, "../elsewhere")
    link = tmp_path / "reference"
    link.symlink_to(raw)
    with pytest.raises(StorageError, match="regular file"):
        capture_inputs(store, data, {TOOL_COLUMN: link})
    kr_folder = raw.parent
    moved = tmp_path / "moved"
    kr_folder.rename(moved)
    kr_folder.symlink_to(moved, target_is_directory=True)
    with pytest.raises(StorageError, match="directory must not be a link"):
        capture_inputs(store, data, {})


def test_capture_refuses_a_source_that_changes_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """사본을 쓰는 동안 원본이 바뀌면 공개를 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    data, store = tmp_path / "source", tmp_path / "archive"
    raw = _write(data, RAW, b"before")
    original = replay_inputs._fingerprint

    def changing(path, stamp, copy_to=None, *, live=True):
        digest = original(path, stamp, copy_to, live=live)
        if path == raw and copy_to is None:
            raw.write_bytes(b"changed")
        return digest

    monkeypatch.setattr(replay_inputs, "_fingerprint", changing)
    with pytest.raises(StorageError, match="changed"):
        capture_inputs(store, data, {})
    assert not list((store / "snapshots").iterdir())
