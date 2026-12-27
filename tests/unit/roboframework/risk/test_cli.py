"""위험 관리 명령줄의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#52-명령
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from roboframework.risk.cli import EXIT_BAD_SETTINGS, main

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


def _settings(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "risk.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_halt_resume_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """halt로 켜고 status로 보고 resume으로 끈다. 이미 켜짐·꺼짐도 성공이다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(_settings(tmp_path))}
    halt_file = tmp_path / "HALT"

    assert main(["halt", "--reason", "test"], environ=env, now=NOW) == 0
    assert json.loads(halt_file.read_text(encoding="utf-8"))["reason"] == "test"
    assert main(["halt"], environ=env, now=NOW) == 0
    assert "already halted" in capsys.readouterr().out

    assert main(["status"], environ=env) == 0
    out = capsys.readouterr().out
    assert "halted: yes" in out and "max_order_value: 10000000" in out and "test" in out

    assert main(["resume"], environ=env) == 0
    assert not halt_file.exists()
    assert main(["resume"], environ=env) == 0
    assert "not halted" in capsys.readouterr().out
    assert main(["status"], environ=env) == 0
    assert "halted: no" in capsys.readouterr().out


def test_settings_option_wins(tmp_path: Path) -> None:
    """--settings가 환경 변수보다 앞선다. 기본 이유는 manual이다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    path = _settings(tmp_path, 'halt_file = "STOP"\n')
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(tmp_path / "missing.toml")}

    assert main(["--settings", str(path), "halt"], environ=env, now=NOW) == 0
    assert json.loads((tmp_path / "STOP").read_text(encoding="utf-8"))["reason"] == "manual"


def test_missing_or_broken_settings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """설정 경로가 없거나 설정이 망가졌으면 종료 코드 2이고 halt 파일을 만들지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    assert main(["status"], environ={}) == EXIT_BAD_SETTINGS
    broken = {"ROBOFRAMEWORK_RISK_SETTINGS": str(_settings(tmp_path, "max_daily_loss = 0.1\n"))}

    assert main(["halt"], environ=broken, now=NOW) == EXIT_BAD_SETTINGS
    assert "all orders are rejected" in capsys.readouterr().err
    assert not (tmp_path / "HALT").exists()


def test_cannot_write_halt_file(tmp_path: Path) -> None:
    """긴급 정지 파일의 폴더가 없으면 종료 코드 2다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(_settings(tmp_path, 'halt_file = "no/HALT"\n'))}

    assert main(["halt"], environ=env, now=NOW) == EXIT_BAD_SETTINGS


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
@pytest.mark.parametrize("exists", [True, False])
def test_closed_halt_folder_fails_every_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], exists: bool
) -> None:
    """정지 폴더를 볼 권한이 없으면 켜짐도 꺼짐도 답하지 않고 종료 코드 2다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    env = {"ROBOFRAMEWORK_RISK_SETTINGS": str(_settings(tmp_path, 'halt_file = "closed/HALT"\n'))}
    folder = tmp_path / "closed"
    folder.mkdir()
    if exists:
        (folder / "HALT").touch()
    folder.chmod(0o000)
    try:
        assert main(["halt"], environ=env, now=NOW) == EXIT_BAD_SETTINGS
        shown = capsys.readouterr()
        assert shown.out == "" and "Permission denied" in shown.err
        assert "the halt is not confirmed; orders may still go out" in shown.err

        assert main(["resume"], environ=env) == EXIT_BAD_SETTINGS
        shown = capsys.readouterr()
        assert shown.out == "" and "orders may still go out" not in shown.err

        assert main(["status"], environ=env) == EXIT_BAD_SETTINGS
        shown = capsys.readouterr()
        assert "halted: unknown" in shown.out and "halt note" not in shown.out
        assert "max_order_value: 10000000" in shown.out and "cannot look at halt file" in shown.err
    finally:
        folder.chmod(0o700)
