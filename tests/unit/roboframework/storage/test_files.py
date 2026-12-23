"""저장소 파일의 경로와 바꿔치기 쓰기 테스트.

@doc: knowledge/semantic/design/Data.md#3-파일
"""

from datetime import date, datetime
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage.files import day_path, write_atomically


def test_day_path_has_kind_market_year_and_day() -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    path = day_path("/data", "minute", Market.KR, date(2026, 1, 5), ".parquet")
    assert path == Path("/data/marketdata/minute/KR/2026/2026-01-05.parquet")


@pytest.mark.parametrize(
    ("market", "day"), [("KR", date(2026, 1, 5)), (Market.KR, datetime(2026, 1, 5))]
)
def test_day_path_rejects_wrong_types(market: object, day: object) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    with pytest.raises(TypeError):
        day_path("/data", "minute", market, day, ".parquet")


def test_write_atomically_creates_folder_and_replaces(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    path = tmp_path / "a" / "file.txt"
    write_atomically(path, lambda temporary: temporary.write_text("old"))
    write_atomically(path, lambda temporary: temporary.write_text("new"))
    assert path.read_text() == "new"
    assert list(path.parent.iterdir()) == [path]


def test_interrupted_write_keeps_the_old_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    path = tmp_path / "file.txt"
    path.write_text("old")

    def write(temporary: Path) -> None:
        temporary.write_text("ha")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_atomically(path, write)
    assert path.read_text() == "old"
    assert list(tmp_path.iterdir()) == [path]


def test_leftover_temporary_file_is_overwritten(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    path = tmp_path / "file.txt"
    (tmp_path / ".file.txt.tmp").write_text("left by a killed process")
    write_atomically(path, lambda temporary: temporary.write_text("new"))
    assert path.read_text() == "new"
    assert list(tmp_path.iterdir()) == [path]
