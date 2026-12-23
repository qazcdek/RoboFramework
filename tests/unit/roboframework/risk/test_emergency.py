"""긴급 정지 파일의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#51-파일
"""

import importlib
import json
from types import SimpleNamespace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from roboframework.risk import halt, is_halted, read_halt_note, resume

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
