"""주인만 읽는 파일 쓰기 roboframework.marketdata.files를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import os
import stat
from pathlib import Path

import pytest

from roboframework.marketdata.files import write_private_file


def test_write_private_file_replaces_with_owner_only_file(tmp_path: Path) -> None:
    """write_private_file은 폴더를 만들고 사용자만 읽는 파일로 바꿔 쓰며 실패는 OSError다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    path = tmp_path / "private" / "file.json"
    write_private_file(path, "one")
    write_private_file(path, "two")
    assert path.read_text(encoding="utf-8") == "two"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["file.json"]
    with pytest.raises(OSError):
        write_private_file(path / "below", "x")


def test_failed_replace_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """바꿔 넣기가 실패하면 임시 파일을 지우고 원래 파일은 그대로 둔다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    path = tmp_path / "file.json"
    write_private_file(path, "old")

    def fail(source: str, target: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        write_private_file(path, "new")
    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.json"]
