"""긴급 정지 파일의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#51-파일
"""

import importlib
import json
import os
from collections.abc import Iterator
from types import SimpleNamespace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from roboframework.risk import halt, halt_state, is_halted, read_halt_note, resume

NOW = datetime(2026, 12, 23, 1, 2, 3, tzinfo=UTC)


def test_halt_and_resume(tmp_path: Path) -> None:
    """켜면 파일이 생기고 내용에 시각과 이유가 있으며, 끄면 지워진다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = tmp_path / "HALT"
    assert not is_halted(path)
    assert read_halt_note(path) is None

    assert halt(path, reason="손실 확인", now=NOW)
    assert is_halted(path)
    note = json.loads(path.read_text(encoding="utf-8"))
    assert note == {"halted_at": "2026-12-23T01:02:03+00:00", "reason": "손실 확인"}
    assert "손실 확인" in (read_halt_note(path) or "")
    assert [item.name for item in tmp_path.iterdir()] == ["HALT"]

    assert resume(path)
    assert not is_halted(path)


def test_already_halted_and_already_resumed(tmp_path: Path) -> None:
    """이미 켜져 있으면 파일을 건드리지 않고, 이미 꺼져 있으면 거짓이다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = tmp_path / "HALT"
    path.write_text("by hand", encoding="utf-8")

    assert not halt(path, reason="again", now=NOW)
    assert path.read_text(encoding="utf-8") == "by hand"
    assert resume(path)
    assert not resume(path)


def test_empty_file_made_by_hand_is_halted(tmp_path: Path) -> None:
    """내용이 비어도 파일이 있으면 켜진 것이다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = tmp_path / "HALT"
    path.touch()

    assert is_halted(path)


def test_unknown_state_is_halted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """확인할 수 없으면 켜진 것으로 본다. 부모가 파일이면 없는 것이다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    parent_file = tmp_path / "plain"
    parent_file.touch()
    assert not is_halted(parent_file / "HALT")

    def denied(path: object) -> None:
        raise PermissionError("denied")

    module = importlib.import_module("roboframework.risk.emergency")
    monkeypatch.setattr(module, "os", SimpleNamespace(stat=denied))
    assert is_halted(tmp_path / "HALT")
    assert halt_state(tmp_path / "HALT") is None


@pytest.fixture
def closed_folder(tmp_path: Path) -> Iterator[Path]:
    """들여다볼 권한이 없는 폴더. 끝나면 권한을 되돌린다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores folder permissions")
    folder = tmp_path / "closed"
    folder.mkdir()
    folder.chmod(0o000)
    yield folder
    folder.chmod(0o700)


@pytest.mark.parametrize("exists", [True, False])
def test_closed_folder_is_never_answered_as_halted(closed_folder: Path, exists: bool) -> None:
    """정지 폴더를 볼 수 없으면 켜기와 끄기는 실패하고 상태는 모름이다. 막는 쪽은 그대로 켜짐이다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = closed_folder / "HALT"
    if exists:
        closed_folder.chmod(0o700)
        path.write_text("by hand", encoding="utf-8")
        closed_folder.chmod(0o000)

    with pytest.raises(PermissionError):
        halt(path, reason="x", now=NOW)
    with pytest.raises(PermissionError):
        resume(path)
    assert halt_state(path) is None
    assert is_halted(path)

    closed_folder.chmod(0o700)
    assert [item.name for item in closed_folder.iterdir()] == (["HALT"] if exists else [])
    assert halt_state(path) is exists


def test_seen_file_in_a_read_only_folder_is_already_halted(closed_folder: Path) -> None:
    """쓸 수 없어도 파일을 볼 수 있으면 이미 켜짐이다. 파일이 없으면 실패다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = closed_folder / "HALT"
    closed_folder.chmod(0o500)
    with pytest.raises(PermissionError):
        halt(path, reason="x", now=NOW)
    closed_folder.chmod(0o700)
    path.touch()
    closed_folder.chmod(0o500)

    assert not halt(path, reason="x", now=NOW)


def test_unseen_file_that_can_be_made_is_made(tmp_path: Path) -> None:
    """볼 수 없는 자리라도 만들 수 있으면 만든다(자기를 가리키는 링크).

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    path = tmp_path / "HALT"
    path.symlink_to(path)
    assert halt_state(path) is None

    assert halt(path, reason="x", now=NOW)
    assert halt_state(path) is True


def test_halt_that_vanishes_is_not_answered_as_halted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """만든 뒤 파일이 보이지 않으면 켰다고 하지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    module = importlib.import_module("roboframework.risk.emergency")
    monkeypatch.setattr(module.os, "replace", lambda source, target: os.unlink(source))

    with pytest.raises(FileNotFoundError):
        halt(tmp_path / "HALT", reason="x", now=NOW)


def test_halt_rejects_bad_input(tmp_path: Path) -> None:
    """시간대 없는 시각은 ValueError, 폴더가 없으면 OSError다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    with pytest.raises(ValueError):
        halt(tmp_path / "HALT", reason="x", now=datetime(2026, 12, 23))
    with pytest.raises(TypeError):
        halt(tmp_path / "HALT", reason=None, now=NOW)  # type: ignore[arg-type]
    with pytest.raises(OSError):
        halt(tmp_path / "missing" / "HALT", reason="x", now=NOW)
    assert not is_halted(tmp_path / "HALT")
