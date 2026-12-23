"""테마·업종 원본 저장소 테스트.

@doc: knowledge/semantic/design/Data.md#112-저장소
"""

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import MasterFile, MasterFileStore, StorageError

KR = Market.KR
THEME = "theme_code.mst"
DAY = date(2026, 12, 17)
# 한국 시각 12월 17일 20시 40분 3초.
RECEIVED = datetime(2026, 12, 17, 11, 40, 3, tzinfo=UTC)
# 줄바꿈과 0바이트가 바뀌지 않는지 본다.
CONTENT = b"PK\x03\x04\r\n\x00\n\r\xb0\xa1\xff\x1a"
FOLDER = "marketdata/master_file/KR/2026/2026-12-17"


def test_bytes_are_kept_as_received(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#111-폴더와-파일"""
    store = MasterFileStore(tmp_path)
    assert store.read(KR, THEME, DAY) is None
    assert store.write(KR, THEME, CONTENT, RECEIVED) == DAY
    folder = tmp_path / FOLDER
    assert sorted(path.name for path in folder.iterdir()) == [f"{THEME}.json", f"{THEME}.zip"]
    assert (folder / f"{THEME}.zip").read_bytes() == CONTENT
    assert json.loads((folder / f"{THEME}.json").read_text(encoding="utf-8")) == {
        "version": 1,
        "received_at": "2026-12-17T11:40:03+00:00",
        "byte_count": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
    }
    found = MasterFileStore(tmp_path).read(KR, THEME, DAY)
    assert found == MasterFile(name=THEME, received_at=RECEIVED, content=CONTENT)
    assert found.received_at.tzinfo == KR.timezone


@pytest.mark.parametrize(
    ("received_at", "day"),
    [
        (datetime(2026, 12, 31, 14, 59, 59, tzinfo=UTC), date(2026, 12, 31)),
        (datetime(2026, 12, 31, 15, 0, tzinfo=UTC), date(2027, 1, 1)),
    ],
)
def test_day_is_the_korean_date_of_receipt(
    tmp_path: Path, received_at: datetime, day: date
) -> None:
    """@doc: knowledge/semantic/design/Data.md#111-폴더와-파일"""
    store = MasterFileStore(tmp_path)
    assert store.write(KR, THEME, CONTENT, received_at) == day
    assert store.read(KR, THEME, day).received_at == received_at


def test_stored_file_is_never_overwritten(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    with pytest.raises(FileExistsError):
        store.write(KR, THEME, b"other", RECEIVED.replace(minute=50))
    assert store.read(KR, THEME, DAY).content == CONTENT
    assert store.read(KR, THEME, DAY).received_at == RECEIVED


def test_stored_days_are_per_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    store.write(KR, THEME, CONTENT, RECEIVED.replace(day=15))
    store.write(KR, "idxcode.mst", CONTENT, RECEIVED.replace(day=16))
    first = date(2026, 12, 15)
    assert store.stored_days(KR, THEME, first, DAY) == {first, DAY}
    assert store.stored_days(KR, THEME, date(2026, 12, 16), DAY) == {DAY}
    assert store.stored_days(KR, "kospi_code.mst", first, DAY) == frozenset()
    with pytest.raises(ValueError):
        store.stored_days(KR, THEME, DAY, first)


def test_unexpected_names_are_skipped(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    year = tmp_path / FOLDER / ".."
    # 20261215와 다른 연도의 폴더는 날짜로 읽히지만 우리 경로가 아니다.
    names = ("2026-12-17 copy", "2026-12-17 2", "2026-12-16.bak", "2026-13-40", "20261215")
    for folder in (*(year / name for name in names), year / "../2025/2026-12-14"):
        folder.mkdir(parents=True)
        (folder / f"{THEME}.zip").write_bytes(CONTENT)
    (year / "2026-12-11").write_bytes(b"a file, not a folder")
    (year / "2026-12-10" / f"{THEME}.zip").mkdir(parents=True)
    assert store.stored_days(KR, THEME, date.min, date.max) == {DAY}


@pytest.mark.parametrize("broken", [CONTENT[:-1], CONTENT[:-1] + b"\x00", b""])
def test_damaged_content_is_detected(tmp_path: Path, broken: bytes) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    (tmp_path / FOLDER / f"{THEME}.zip").write_bytes(broken)
    with pytest.raises(StorageError, match=THEME):
        store.read(KR, THEME, DAY)


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"received_at": "2026-12-16T11:40:03+00:00"},
        {"received_at": "2026-12-17T11:40:03"},
        {"received_at": None},
        {"sha256": "0" * 64},
    ],
)
def test_damaged_receipt_is_detected(tmp_path: Path, change: dict[str, object]) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    path = tmp_path / FOLDER / f"{THEME}.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**receipt, **change}), encoding="utf-8")
    with pytest.raises(StorageError):
        store.read(KR, THEME, DAY)


def test_interrupted_write(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#111-폴더와-파일"""
    store = MasterFileStore(tmp_path)
    store.write(KR, THEME, CONTENT, RECEIVED)
    archive = tmp_path / FOLDER / f"{THEME}.zip"
    archive.unlink()
    assert store.read(KR, THEME, DAY) is None
    assert store.stored_days(KR, THEME, DAY, DAY) == frozenset()
    later = RECEIVED.replace(hour=12)
    store.write(KR, THEME, b"again", later)
    assert store.read(KR, THEME, DAY) == MasterFile(name=THEME, received_at=later, content=b"again")
    archive.with_name(f"{THEME}.json").unlink()
    with pytest.raises(StorageError, match="receipt"):
        store.read(KR, THEME, DAY)


def test_wrong_input_is_rejected_before_writing(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#112-저장소"""
    store = MasterFileStore(tmp_path)
    for name in ("../theme_code.mst", "theme_code.mst.zip", "THEME.mst", ""):
        with pytest.raises(ValueError):
            store.write(KR, name, CONTENT, RECEIVED)
    with pytest.raises(ValueError):
        store.write(KR, THEME, b"", RECEIVED)
    with pytest.raises(TypeError):
        store.write(KR, THEME, "text", RECEIVED)
    with pytest.raises(ValueError):
        store.write(KR, THEME, CONTENT, RECEIVED.replace(tzinfo=None))
    assert list(tmp_path.iterdir()) == []
