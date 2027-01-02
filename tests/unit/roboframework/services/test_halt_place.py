"""정지 파일의 자리(Deploy.md 14.10)의 단위 테스트. 임시 폴더만 쓴다.

@doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
"""

import json
import threading
from pathlib import Path

import pytest

from roboframework.services.cli import main
from roboframework.services.halt_place import OUTSIDE_TEXT, is_outside, is_same_file, warn_if_outside
from roboframework.services.telegram_folder import TelegramFolder


def _settings(root: Path, halt_file: str | None) -> Path:
    folder = root / "risk"
    folder.mkdir()
    (root / "elsewhere").mkdir()
    (folder / "sub").mkdir()
    (folder / "link").symlink_to(root / "elsewhere")
    path = folder / "risk.toml"
    path.write_text("" if halt_file is None else f"halt_file = {json.dumps(halt_file.replace('ROOT', str(root)))}\n")
    return path


CASES = [
    (None, False), ("HALT", False), ("sub/HALT", False), ("sub/../HALT", False), ("ROOT/risk/HALT", False),
    ("../HALT", True), ("ROOT/elsewhere/HALT", True), ("link/HALT", True), ("ROOT/risk-2/HALT", True),
]  # fmt: skip


@pytest.mark.parametrize(("halt_file", "outside"), CASES)
def test_the_halt_file_must_stay_in_the_folder(tmp_path: Path, halt_file: str | None, outside: bool) -> None:
    """절대 경로, `..`, 밖으로 가는 링크를 가리고, 밖일 때만 글 하나를 둔다. 글에 경로는 없다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    path = _settings(tmp_path, halt_file)
    folder = TelegramFolder(tmp_path / "telegram")
    assert is_outside(path) == outside
    warn_if_outside({"ROBOFRAMEWORK_RISK_SETTINGS": str(path)}, folder)
    texts = [item.content["text"] for item in folder.outbox() if item.content]
    assert texts == ([OUTSIDE_TEXT] if outside else [])
    assert (tmp_path / "telegram").exists() == outside


def test_a_link_as_the_halt_file_and_broken_settings(tmp_path: Path) -> None:
    """정지 파일 자신이 밖으로 가는 링크여도 밖이다. 한도 파일이 없거나 깨졌으면 알리지 않고 예외도 없다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    path = _settings(tmp_path, None)
    (path.parent / "HALT").symlink_to(tmp_path / "elsewhere" / "HALT")
    assert is_outside(path)
    path.write_text("깨진 = [")
    folder = TelegramFolder(tmp_path / "telegram")
    for value in (str(path), str(tmp_path / "none.toml"), ""):
        warn_if_outside({"ROBOFRAMEWORK_RISK_SETTINGS": value}, folder)
    assert not list(folder.outbox())


def test_same_halt_files_are_found_before_they_exist(tmp_path: Path) -> None:
    """아직 없는 정지 파일도 링크를 풀어 견준다. 이름이나 폴더가 다르면 다르고, 모르면 같다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    (tmp_path / "a").mkdir()
    (tmp_path / "b").symlink_to(tmp_path / "a")
    (tmp_path / "c").mkdir()
    assert is_same_file(tmp_path / "a" / "HALT", tmp_path / "b" / "HALT")
    assert not is_same_file(tmp_path / "a" / "HALT", tmp_path / "c" / "HALT")
    assert not is_same_file(tmp_path / "a" / "HALT", tmp_path / "a" / "STOP")
    assert not is_same_file(None, tmp_path / "a" / "HALT")
    (tmp_path / "a" / "HALT").touch()
    (tmp_path / "c" / "HALT").hardlink_to(tmp_path / "a" / "HALT")
    assert is_same_file(tmp_path / "a" / "HALT", tmp_path / "c" / "HALT")



def test_one_folder_mounted_twice_is_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """같은 폴더를 두 이름으로 붙이면 링크를 풀어도 경로가 다르다. 폴더가 같고 이름이 같으면 같은 파일이다(붙인 것을 흉내 낸다).

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    one, two = tmp_path / "one", tmp_path / "two"
    monkeypatch.setattr("os.path.samefile", lambda left, right: {Path(left), Path(right)} == {one, two})
    assert is_same_file(one / "HALT", two / "HALT")
    assert not is_same_file(one / "HALT", two / "STOP")


@pytest.mark.parametrize("role", ["telegram", "trading"])
@pytest.mark.parametrize("halt_file", ["../HALT", None])
def test_services_start_and_warn(tmp_path: Path, role: str, halt_file: str | None) -> None:
    """모의의 봇과 매매 서비스는 정지 파일이 밖이어도 뜨고 한 번 알린다. 안이면 아무 글도 두지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    path = _settings(tmp_path, halt_file)
    for name in ("telegram", "trading", "targets"):
        (tmp_path / name).mkdir()
    (tmp_path / "days.json").write_text("{}")
    environ = {
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram"), "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "trading"),
        "ROBOFRAMEWORK_TARGETS_DIR": str(tmp_path / "targets"), "ROBOFRAMEWORK_RISK_SETTINGS": str(path),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(tmp_path / "days.json"), "TELEGRAM_BOT_TOKEN": "123456:test-token-not-real",
        "TELEGRAM_CHAT_ID": "777", "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "none.key"), "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "none.json"),
    }  # fmt: skip
    stop = threading.Event()
    stop.set()
    assert main(["run", role], environ=environ, stop=stop) == 0
    texts = [item.content["text"] for item in TelegramFolder(tmp_path / "telegram").outbox() if item.content]
    assert texts == ([OUTSIDE_TEXT] if halt_file else [])
