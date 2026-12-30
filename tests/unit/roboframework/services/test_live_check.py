"""두 계좌의 설정 확인. 지어낸 설정과 임시 폴더만 쓴다.

@doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
"""

import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from roboframework.services import live_check
from roboframework.services.cli import main
from roboframework.services.live_check import LiveCheckState as State
from roboframework.services.live_check import check_live_settings, describe, live_check_problem

ROOT = Path(__file__).resolve().parents[4]
FAKE = "PSfake0123456789secret"
IS_LINUX = sys.platform == "linux"
# 붙인 자리의 목록이 없으면 확인은 늘 모름이라, 통과를 보는 시험은 Linux에서만 뜻이 있다.
# 그때 정말 막는지는 test_without_a_mount_list_nothing_passes가 모든 컴퓨터에서 본다.
needs_mounts = pytest.mark.skipif(not IS_LINUX, reason="이 컴퓨터에는 /proc/self/mountinfo가 없어 확인이 모름으로 끝난다")


class World:
    """겹치지 않는 두 계좌. 시험마다 한 곳을 어긋나게 한다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.paper = {"HOME": str(root / "home")}
        self.live = {"HOME": str(root / "home"), "ROBOFRAMEWORK_ACCOUNT": "live"}
        for name, folder in {
            "TRADING_DIR": "trading", "RISK_DIR": "risk", "TARGETS_DIR": "targets", "TELEGRAM_DIR": "telegram",
            "TARGETS_MODELS_DIR": "models",
        }.items():  # fmt: skip
            self.paper[f"ROBOFRAMEWORK_{name}"] = self.folder(f"paper/{folder}")
            self.live[f"ROBOFRAMEWORK_{name}"] = self.folder(f"live/{folder}")
        self.paper["ROBOFRAMEWORK_POLICY_POINTER"] = self.folder("retrain/live")
        self.paper["ROBOFRAMEWORK_RETRAIN_DIR"] = str(root / "retrain")
        self.paper["ROBOFRAMEWORK_DATA_DIR"] = self.live["ROBOFRAMEWORK_DATA_DIR"] = self.folder("data")
        self.live["ROBOFRAMEWORK_LIVE_POLICY_POINTER"] = self.folder("retrain/live-account")
        self.live["ROBOFRAMEWORK_LIVE_PERMIT_DIR"] = self.folder("live/permit")
        self.live["ROBOFRAMEWORK_LIVE_LEDGER_DIR"] = self.folder("live/ledger")
        self.live["ROBOFRAMEWORK_LIVE_HALT_DIR"] = self.folder("live/halt")
        self.live["ROBOFRAMEWORK_SECRETS_FILE"] = self.file("home/.local/share/roboframework/secrets-trading-live.json")
        for name in ("home/.local/share/roboframework/secrets-trading.json", "home/.config/roboframework/secrets.key"):
            self.file(name)
        self.file("live/risk/risk.toml")
        self.deploy = Path(self.folder("deploy"))
        (self.deploy / "compose.trading.yaml").write_text("name: roboframework-trading\n")
        (self.deploy / "compose.trading-live.yaml").write_text("name: roboframework-trading-live\n")

    def folder(self, name: str) -> str:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o700)
        return str(path)

    def file(self, name: str) -> str:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(FAKE)
        path.chmod(0o600)
        return str(path)

    def paper_file(self) -> Path:
        return self.write("paper.env", self.paper)

    def write(self, name: str, values: dict[str, str]) -> Path:
        path = self.root / name
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items() if key != "HOME"))
        return path

    def check(self) -> live_check.LiveCheck:
        return check_live_settings(self.paper_file(), None, self.live, deploy_dir=self.deploy)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    """임시 폴더에 만든 두 계좌. 임시 폴더의 위는 돌리는 곳마다 권한이 달라, 남이 바꿀 수 없는 것으로 보이게 한다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    root = tmp_path.resolve()
    real = live_check._stat

    def stat_with_safe_outside(path: Path) -> os.stat_result | None:
        found = real(path)
        if found is None or path not in root.parents:
            return found
        fields = list(found[:10])
        fields[0], fields[4] = found.st_mode & ~0o022, 0  # 권한과 주인
        return os.stat_result(fields)

    monkeypatch.setattr(live_check, "_stat", stat_with_safe_outside)
    before = os.umask(0o022)  # 시험이 만드는 부모 폴더가 느슨하지 않게
    try:
        yield World(root)
    finally:
        os.umask(before)


def _snapshot(root: Path) -> dict[str, tuple[int, int, int]]:
    return {str(path): (s.st_mode, s.st_mtime_ns, s.st_size) for path in root.rglob("*") for s in [path.lstat()]}


@needs_mounts
def test_separate_accounts_pass(world: World) -> None:
    """겹치지 않으면 통과이고, 아무것도 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    paper = world.paper_file()
    before = _snapshot(world.root)
    found = check_live_settings(paper, None, world.live, deploy_dir=world.deploy)
    assert (found.state, found.problems, found.unknowns) == (State.PASSED, (), ())
    assert _snapshot(world.root) == before
    live = world.write("live.env", world.live)
    assert check_live_settings(paper, live, {"HOME": world.live["HOME"]}, deploy_dir=world.deploy).state is State.PASSED


@pytest.mark.parametrize(
    "name",
    [
        "ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_RISK_DIR", "ROBOFRAMEWORK_TARGETS_DIR", "ROBOFRAMEWORK_TELEGRAM_DIR",
        "ROBOFRAMEWORK_TARGETS_MODELS_DIR", "ROBOFRAMEWORK_LIVE_POLICY_POINTER", "ROBOFRAMEWORK_LIVE_PERMIT_DIR",
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR", "ROBOFRAMEWORK_LIVE_HALT_DIR",
    ],
)  # fmt: skip
def test_every_live_folder_is_compared(world: World, name: str) -> None:
    """실전의 폴더마다: 모의와 같음, 모의의 안, 모의를 품음, 함께 쓰는 폴더의 안, 링크, 빠짐, 없음, 상대 경로, 느슨한 권한.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    good = world.live[name]
    paper = world.paper["ROBOFRAMEWORK_TRADING_DIR"]
    link = world.root / "link"
    link.symlink_to(paper)
    parent_link = world.root / "parent-link"
    parent_link.symlink_to(world.root / "paper")
    for value, text in (
        (paper, "같은 곳"),
        (world.folder("paper/trading/inner"), "안에 있다"),
        (str(world.root / "paper"), "안에 있다"),
        (world.folder("data/inner"), "안에 있다"),
        (str(link), "같은 곳"),
        (str(parent_link / "trading"), "같은 곳"),
        (str(world.root / "missing"), "없다"),
        ("relative/place", "절대 경로가 아니다"),
        ("", "빠졌다"),
    ):
        world.live[name] = value
        found = world.check()
        assert found.state is State.PROBLEM, value
        assert any(text in problem for problem in found.problems), (value, found.problems)
    world.live[name] = good
    os.chmod(good, 0o770)
    assert any("느슨" in problem for problem in world.check().problems)


def test_links_inside_folders_are_found(world: World) -> None:
    """실전의 폴더 안의 링크와 하드 링크, 모의의 폴더 안에서 실전으로 이어진 링크.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    trading = Path(world.live["ROBOFRAMEWORK_TRADING_DIR"])
    risk = Path(world.live["ROBOFRAMEWORK_RISK_DIR"], "risk.toml")
    paper = Path(world.paper["ROBOFRAMEWORK_RISK_DIR"])
    (paper / "account").symlink_to(trading)
    assert any("링크가 실전의 계좌 폴더로" in problem for problem in world.check().problems)
    (paper / "account").unlink()
    os.link(risk, paper / "risk.toml")
    assert any("하드 링크" in problem for problem in world.check().problems)
    (paper / "risk.toml").unlink()
    (trading / "orders").symlink_to(world.root / "anywhere")
    assert any("안에 링크가 있다" in problem for problem in world.check().problems)


def test_bind_mounts_are_found(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """같은 폴더를 다른 자리에 붙인 것과 안쪽에 붙인 것. 목록을 읽지 못하면 모름이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    paper = Path(world.paper["ROBOFRAMEWORK_TRADING_DIR"])
    base = (Path("/"), "8:1", Path("/"))
    live = Path(world.live["ROBOFRAMEWORK_TARGETS_DIR"])
    monkeypatch.setattr(live_check, "_read_mounts", lambda: (base, (live, "8:1", paper / "inner")))
    assert any("안에 있다" in problem for problem in world.check().problems)
    monkeypatch.setattr(live_check, "_read_mounts", lambda: (base, (live / "x", "8:1", Path("/other"))))
    assert any("붙어 있다" in problem for problem in world.check().problems)
    monkeypatch.setattr(live_check, "_read_mounts", lambda: (base, (paper / "x", "8:1", live)))
    assert any("붙어 있다" in problem for problem in world.check().problems)
    monkeypatch.setattr(live_check, "_read_mounts", lambda: (base, (live, "8:1", paper.parent)))
    assert any("모의의 계좌 폴더가 실전의 목표 폴더 안에 있다" in problem for problem in world.check().problems)
    monkeypatch.setattr(live_check, "_read_mounts", lambda: None)
    assert world.check().state is State.UNKNOWN


def test_without_a_mount_list_nothing_passes(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mac처럼 /proc이 없으면 나머지가 다 맞아도 모름이고, 허가도 명령도 막는다. 찾은 문제는 그대로 문제다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    real = Path.read_text

    def without_proc(self: Path, *args: str | None, **options: str | None) -> str:
        if self.is_relative_to("/proc"):
            raise FileNotFoundError(self)
        return real(self, *args, **options)

    monkeypatch.setattr(Path, "read_text", without_proc)
    monkeypatch.setattr(live_check, "_DEPLOY", world.deploy)
    found = world.check()
    assert found.state is State.UNKNOWN and found.problems == ()
    assert [line for line in found.unknowns if "mountinfo" in line] == list(found.unknowns)
    paper = str(world.paper_file())
    assert "mountinfo" in str(live_check_problem(world.live | {live_check.PAPER_ENV_FILE_ENV: paper}))
    assert main(["live-check", "--paper-env-file", paper], environ=world.live) == 3
    assert "mountinfo" in capsys.readouterr().out
    world.live["ROBOFRAMEWORK_TRADING_DIR"] = world.paper["ROBOFRAMEWORK_TRADING_DIR"]
    assert world.check().state is State.PROBLEM


def test_live_places_are_compared_with_each_other_and_shared_ones(world: World) -> None:
    """실전의 자리끼리 겹침, 실전만 쓰는 함께 쓰는 폴더와 겹침, 다른 데로 이어진 링크, 느슨한 열쇠 파일.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    good = dict(world.live)

    def problems(**change: str) -> str:
        world.live = good | {f"ROBOFRAMEWORK_{name}": value for name, value in change.items()}
        return " ".join(world.check().problems)

    assert "실전의 허가 폴더와 실전의 실전 장부가 같은 곳" in problems(LIVE_PERMIT_DIR=good["ROBOFRAMEWORK_LIVE_LEDGER_DIR"])
    assert "실전의 목표 폴더가 실전의 ROBOFRAMEWORK_JOURNAL_DIR 안" in problems(JOURNAL_DIR=str(world.root / "live"))
    assert "모의의 목표 폴더가 실전의 ROBOFRAMEWORK_JOURNAL_DIR 안" in problems(JOURNAL_DIR=str(world.root / "paper"))
    link = world.root / "link"
    link.symlink_to(world.folder("elsewhere"))
    assert "실전의 목표 폴더가 링크다" in problems(TARGETS_DIR=str(link))
    (world.root / "home/.config/roboframework/secrets.key").chmod(0o644)
    assert "ROBOFRAMEWORK_SECRETS_KEY_FILE의 권한이 느슨하다" in problems()


def test_same_inode_is_the_same_place(world: World) -> None:
    """이름도 붙인 자리의 기록도 다르지만 장치와 inode가 같으면 같은 곳이고, 조상의 inode가 같으면 안이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    found = os.stat(world.root)
    outer = live_check._Place("모의", "가", Path("/a"), Path("/a"), ((1, 5), (1, 2)), found, None)
    same = live_check._Place("실전", "나", Path("/b"), Path("/b"), ((1, 5), (1, 3)), found, None)
    inner = live_check._Place("실전", "다", Path("/b/c"), Path("/b/c"), ((1, 9), (1, 5), (1, 3)), found, None)
    assert live_check._relation(same, outer) == live_check._SAME
    assert live_check._relation(inner, outer) == live_check._INSIDE
    assert live_check._relation(outer, inner) == live_check._AROUND


@needs_mounts
def test_missing_paper_places_are_unknown(world: World) -> None:
    """적은 모의의 자리가 없거나 파일이면 모름이다. 적어 둔 저장 파일도 같고, 함께 쓰는 폴더는 알리기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    good = dict(world.paper)
    for name in ("TRADING_DIR", "RISK_DIR", "TARGETS_DIR", "TELEGRAM_DIR", "TARGETS_MODELS_DIR", "POLICY_POINTER"):
        for value in (str(world.root / "typo"), world.file("a-file")):
            world.paper = good | {f"ROBOFRAMEWORK_{name}": value}
            assert world.check().state is State.UNKNOWN, (name, value)
    world.paper = good | {"ROBOFRAMEWORK_TRADING_SECRETS_FILE": str(world.root / "typo.json")}
    assert world.check().state is State.UNKNOWN
    world.paper = good | {"ROBOFRAMEWORK_LLM_DIR": str(world.root / "typo")}
    found = world.check()
    assert found.state is State.PASSED and any("ROBOFRAMEWORK_LLM_DIR" in note for note in found.notes)


@needs_mounts
@pytest.mark.parametrize(("name", "value"), [
    ("ROBOFRAMEWORK_PAPER_HOLDINGS_DIR", "/paper-holdings"), ("ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY", "on"),
])
def test_paper_holdings_export_setting_is_refused_for_live(world: World, name: str, value: str) -> None:
    """보유 코드 교환에는 모의 컨테이너 안 경로만 쓰며 실전에는 적용할 수 없다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    world.paper[name] = value
    assert world.check().state is State.PASSED
    world.live[name] = value
    result = world.check()
    assert result.state is State.PROBLEM
    assert any(name in detail for detail in result.problems)
    assert all("/paper-holdings" not in detail for detail in result.problems)


@needs_mounts
def test_live_pointer_is_only_live_account(world: World) -> None:
    """실전의 가리키는 파일은 다시 학습 폴더의 live-account뿐이다. 다시 학습 폴더를 모르면 모름이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    name = "ROBOFRAMEWORK_LIVE_POLICY_POINTER"
    good = world.live[name]
    del world.paper["ROBOFRAMEWORK_POLICY_POINTER"]  # 모의와 겹쳐서 걸리는 것과 가른다
    for folder in ("retrain/live", "retrain/work", "retrain/work/live-account", "elsewhere/live-account"):
        world.live[name] = world.folder(folder)
        found = world.check()
        assert any("live-account가 아니다" in problem for problem in found.problems), folder
    world.live[name] = good
    assert world.check().state is State.PASSED
    retrain = world.paper.pop("ROBOFRAMEWORK_RETRAIN_DIR")
    assert world.check().state is State.UNKNOWN
    world.live["ROBOFRAMEWORK_RETRAIN_DIR"] = retrain
    assert world.check().state is State.PASSED


@pytest.mark.parametrize(
    "line",
    [
        f"ROBOFRAMEWORK_POLICY_POINTER: {FAKE}", f"ROBOFRAMEWORK_TARGETS_DIR = {FAKE}", "ROBOFRAMEWORK_TARGETS_DIR",
        f"\ufeffA={FAKE}", f'A="{FAKE}', f"A='{FAKE}' {FAKE}", f"ROBOFRAMEWORK_DATA_DIR=/{FAKE}\\x", f"A=1\u2028B={FAKE}",
        "ROBOFRAMEWORK_DATA_DIR=#x", "ROBOFRAMEWORK_DATA_DIR= '/x'",
    ],
)  # fmt: skip
def test_unread_lines_are_unknown(world: World, line: str) -> None:
    """Compose가 다르게 읽을 수 있는 줄이 어느 쪽 파일에 있어도 모름이고, 줄 번호만 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    environ = {"HOME": world.live["HOME"]}
    paper, live = world.paper_file(), world.write("live.env", world.live)
    for path in (paper, live):
        before = path.read_text()
        path.write_text(line + "\n" + before)
        found = check_live_settings(paper, live, environ, deploy_dir=world.deploy)
        assert found.state is State.UNKNOWN, found
        assert any("줄 번호 1)" in unknown for unknown in found.unknowns)
        assert FAKE not in describe(found)
        path.write_text(before)


def test_an_unread_live_file_is_not_called_unset(world: World) -> None:
    """실전 파일의 줄을 읽지 못했으면 "준비되지 않음"이라 하지 않고 그 줄을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    live = world.root / "live.env"
    live.write_text("ROBOFRAMEWORK_ACCOUNT: live\n")
    found = check_live_settings(world.paper_file(), live, {"HOME": world.live["HOME"]}, deploy_dir=world.deploy)
    assert found.state is State.PROBLEM and any("줄 번호 1)" in unknown for unknown in found.unknowns)


@needs_mounts
def test_ordinary_lines_are_read(world: World) -> None:
    """주석, 빈 줄, export, 따옴표, CRLF, 안 쓰는 이름의 역슬래시는 걸리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    paper = world.paper_file()
    text = paper.read_text().replace("ROBOFRAMEWORK_DATA_DIR=", "export ROBOFRAMEWORK_DATA_DIR=")
    extra = ["# 설명: 값 = 1", "", "  # x", f'A="{FAKE} \\" x" # 설명', "B='x'", "C=", "D=a\\b", "E=a = b: c"]
    paper.write_text("\r\n".join([*extra, *text.splitlines()]))
    found = check_live_settings(paper, None, world.live, deploy_dir=world.deploy)
    assert (found.state, found.unknowns) == (State.PASSED, ())


@needs_mounts
def test_shell_values_that_differ_are_unknown(world: World) -> None:
    """두 파일을 견줄 때 셸에 다른 값이 있으면 모름이다. 같은 값과, 이 확인이 쓰지 않는 이름은 괜찮다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    paper, live = world.paper_file(), world.write("live.env", world.live)
    home = {"HOME": world.live["HOME"]}
    shared = {"ROBOFRAMEWORK_DATA_DIR": world.live["ROBOFRAMEWORK_DATA_DIR"], "OTHER": FAKE}
    assert check_live_settings(paper, live, home | shared, deploy_dir=world.deploy).state is State.PASSED
    for name, value in (
        ("ROBOFRAMEWORK_DATA_DIR", f"/{FAKE}"),
        ("ROBOFRAMEWORK_DATA_DIR", ""),
        ("ROBOFRAMEWORK_LLM_DIR", f"/{FAKE}"),
        ("COMPOSE_PROJECT_NAME", FAKE),
        ("ROBOFRAMEWORK_TRADING_DIR", world.live["ROBOFRAMEWORK_TRADING_DIR"]),
    ):
        found = check_live_settings(paper, live, home | {name: value}, deploy_dir=world.deploy)
        assert found.state is State.UNKNOWN and any(name in unknown for unknown in found.unknowns), name
        assert FAKE not in describe(found)


def test_values_that_are_not_places_are_not_shown(world: World) -> None:
    """경로 꼴의 키, 한도 파일의 이름, 구성의 이름에 잘못 붙인 값도 나오지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    good = dict(world.live), dict(world.paper)
    fake = FAKE.lower()
    changes = [{name: f"/{fake}"} for name in live_check.KNOWN_NAMES if live_check._LOOKS_LIKE_A_PLACE.fullmatch(name)]
    changes += [
        {"ROBOFRAMEWORK_RISK_SETTINGS_NAME": fake}, {"ROBOFRAMEWORK_RISK_SETTINGS": fake}, {"COMPOSE_PROJECT_NAME": fake},
        {"ROBOFRAMEWORK_RISK_SETTINGS": f"{good[0]['ROBOFRAMEWORK_RISK_DIR']}/{fake}"},
    ]  # fmt: skip
    for change in changes:
        for live, paper in ((change, {}), ({}, change), (change, change)):
            world.live, world.paper = good[0] | live, good[1] | paper
            assert fake not in describe(world.check()), change
    (Path(good[0]["ROBOFRAMEWORK_RISK_DIR"]) / fake).mkdir()
    world.live, world.paper = good[0] | {"ROBOFRAMEWORK_RISK_SETTINGS_NAME": fake}, good[1]
    assert fake not in describe(world.check())


@needs_mounts
def test_links_in_shared_folders_and_open_parents(world: World) -> None:
    """함께 쓰는 폴더 안에서 실전으로 이어진 링크와, 남이 바꿀 수 있는 부모 폴더. sticky면 괜찮다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    inner = Path(world.folder("data/deep"))
    (inner / "elsewhere").symlink_to(world.folder("other"))
    assert world.check().state is State.PASSED
    (inner / "live").symlink_to(world.live["ROBOFRAMEWORK_TRADING_DIR"])
    assert any("ROBOFRAMEWORK_DATA_DIR 안의 링크가 실전의 계좌 폴더로" in problem for problem in world.check().problems)
    (inner / "live").unlink()
    parent = world.root / "live"
    for mode in (0o770, 0o757):
        parent.chmod(mode)
        assert any("부모 폴더를 남이 바꿀 수 있다" in problem for problem in world.check().problems)
    parent.chmod(0o1777)
    assert world.check().state is State.PASSED


@pytest.mark.skipif(not IS_LINUX, reason="macOS는 UTF-8이 아닌 바이트가 든 파일 이름을 만들지 못하게 한다")
def test_file_names_cannot_forge_lines(world: World) -> None:
    """파일 이름의 줄바꿈, 제어 문자, UTF-8이 아닌 바이트는 이스케이프로 나온다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    folder = os.fsencode(world.live["ROBOFRAMEWORK_TRADING_DIR"])
    os.symlink("/nowhere", folder + b"/a\n[pass]\x1b[2J\xff")
    text = describe(world.check())
    assert "\n[pass]" not in text and "\\n[pass]" in text and "\x1b" not in text
    text.encode("utf-8")


def test_key_stores(world: World) -> None:
    """실전의 저장 파일: 빠짐, 모의의 것, 하드 링크, 링크, 남이 읽음, 없음. 내용은 어디에도 나오지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    name = "ROBOFRAMEWORK_SECRETS_FILE"
    store = Path(world.live[name])
    paper = store.with_name("secrets-trading.json")

    def problems() -> str:
        found = world.check()
        assert found.state is State.PROBLEM
        assert FAKE not in describe(found)
        return " ".join(found.problems)

    del world.live[name]
    assert "빠졌다" in problems()
    world.live[name] = str(paper)
    assert "같은 곳" in problems()
    assert "secrets-trading-live.json이 아니다" in problems()
    world.live[name] = str(store)
    store.chmod(0o640)
    assert "느슨" in problems()
    store.unlink()
    assert "없다" in problems()
    os.link(paper, store)
    assert "하드 링크" in problems()
    store.unlink()
    store.symlink_to(paper)
    assert "같은 곳" in problems()


@needs_mounts
def test_key_stores_are_never_opened(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """권한이 없어 열 수 없는 저장 파일도 그대로 본다. 여는 파일은 환경 변수 파일, 붙인 자리, 구성뿐이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    opened: list[str] = []
    real = Path.read_text

    def spy(self: Path, *args: str | None, **options: str | None) -> str:
        opened.append(self.name)
        return real(self, *args, **options)

    monkeypatch.setattr(Path, "read_text", spy)
    for path in (world.root / "home").rglob("secrets*"):
        path.chmod(0o000)
    assert world.check().state is State.PASSED
    assert set(opened) == {"paper.env", "mountinfo", "compose.trading.yaml", "compose.trading-live.yaml"}


def test_wrong_values_are_not_shown(world: World) -> None:
    """키를 경로 변수에 잘못 붙여도, 환경 변수 파일에 키가 있어도 글에 나오지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    world.paper["KIS_PAPER_APP_SECRET"] = FAKE
    world.paper["ROBOFRAMEWORK_TARGETS_DIR"] = FAKE
    world.live["ROBOFRAMEWORK_TRADING_DIR"] = FAKE
    world.live["ROBOFRAMEWORK_ACCOUNT"] = FAKE
    world.live["ROBOFRAMEWORK_LIVE_TRADING_DIR"] = FAKE
    world.live["COMPOSE_PROJECT_NAME"] = FAKE
    world.live["KIS_LIVE_ORDER_ACCOUNT_NO"] = FAKE
    found = world.check()
    assert found.state is State.PROBLEM
    assert FAKE not in describe(found) and FAKE not in str(live_check_problem(world.live))
    assert any("KIS_LIVE_ORDER_ACCOUNT_NO" in problem for problem in found.problems)


def test_unknown_is_not_a_pass(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """모르는 것마다 모름이다. 문제가 함께 있으면 문제다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    assert check_live_settings(None, None, world.live, deploy_dir=world.deploy).state is State.UNKNOWN
    missing = world.root / "no.env"
    assert check_live_settings(missing, None, world.live, deploy_dir=world.deploy).state is State.UNKNOWN
    good = dict(world.paper)
    for change in (
        {"ROBOFRAMEWORK_TARGETS_DIR": ""},
        {"ROBOFRAMEWORK_TARGETS_DIR": "$HOME/targets"},
        {"ROBOFRAMEWORK_BRAND_NEW_DIR": "/somewhere"},
    ):
        world.paper = good | change
        assert world.check().state is State.UNKNOWN, change
    world.paper = good
    with monkeypatch.context() as patch:
        patch.setattr(live_check, "MAX_ENTRIES", 0)
        assert world.check().state is State.UNKNOWN
    (world.deploy / "compose.trading-live.yaml").unlink()
    assert world.check().state is State.UNKNOWN
    world.live["ROBOFRAMEWORK_TRADING_DIR"] = world.paper["ROBOFRAMEWORK_TRADING_DIR"]
    assert world.check().state is State.PROBLEM


@pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한을 지나친다")
def test_unreadable_folder_is_unknown(world: World) -> None:
    """들여다볼 수 없는 폴더는 통과가 아니다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    for folder in (Path(world.folder("live/trading/inner")), world.root / "paper"):
        folder.chmod(0o000)
        try:
            assert world.check().state is State.UNKNOWN
        finally:
            folder.chmod(0o700)


@needs_mounts
def test_project_names(world: World) -> None:
    """구성의 이름이 모의나 우리의 다른 구성과 같으면 문제다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    (world.deploy / "compose.yaml").write_text("name: roboframework  # 학습\n")
    for name in ("roboframework-trading", "roboframework"):
        world.live["COMPOSE_PROJECT_NAME"] = name
        assert any("구성의 이름" in problem for problem in world.check().problems)
    world.live["COMPOSE_PROJECT_NAME"] = "roboframework-trading-live"
    assert world.check().state is State.PASSED
    world.live["COMPOSE_PROJECT_NAME"] = "another"  # 구성 파일이 받지 않는 이름
    assert any("그 줄을 지운다" in problem for problem in world.check().problems)
    world.live["COMPOSE_PROJECT_NAME"] = "roboframework-trading-live"
    world.paper["COMPOSE_PROJECT_NAME"] = "roboframework-trading-live"
    assert world.check().state is State.PROBLEM


@needs_mounts
def test_the_practice_does_not_reach_the_real_side(world: World) -> None:
    """연습에서만 쓰는 이름이나 자리가 실전의 설정에 있으면 하나씩 문제다. 모의의 설정에 있는 것은 여기서 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    good = dict(world.live)
    for name, value in (("LD_PRELOAD", "/x.so"), ("SSL_CERT_FILE", "/x.pem"), ("SSL_CERT_DIR", "/x"), ("FAKETIME_NO_CACHE", "1"),
                        ("ROBOFRAMEWORK_PRACTICE_BOX", "/x"), ("ROBOFRAMEWORK_MARKET_HOLIDAYS", "/practice/holidays.json")):  # fmt: skip
        world.live = good | {name: value}
        assert any(name in problem and "연습" in problem for problem in world.check().problems), name
        path = world.write("live.env", world.live)
        found = check_live_settings(world.paper_file(), path, {"HOME": good["HOME"]}, deploy_dir=world.deploy)
        assert any(name in problem and "연습" in problem for problem in found.problems), name
    world.live = good
    world.paper["LD_PRELOAD"] = "/x.so"
    assert world.check().state is State.PASSED


@needs_mounts
@pytest.mark.parametrize("name", ["RETRAIN", "JOURNAL", "ALLOCATION", "CONFIRMATION", "PORTFOLIO_CONFIRMATION", "HOLDOUT"])
def test_a_qualifying_folder_does_not_hold_the_data(world: World, name: str) -> None:
    """자격의 폴더가 데이터 폴더이거나 그 윗폴더면(링크도) 문제이고, 그 안이면 괜찮다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    for side in (world.live, world.paper):
        side["ROBOFRAMEWORK_DATA_DIR"] = world.folder("market/data")
    link = world.root / "link"
    link.symlink_to(world.root / "market")
    for place, is_fine in ((world.folder("market/data"), False), (world.folder("market"), False), (str(link), False),
                           (world.folder("market/data/inner"), True)):  # fmt: skip
        world.live[f"ROBOFRAMEWORK_{name}_DIR"] = place
        assert any("접근 토큰" in problem for problem in world.check().problems) is not is_fine, place


@needs_mounts
def test_accounts_and_pointed_places(world: World) -> None:
    """계좌의 이름, 모의가 읽는 실전의 자리, 실전 목표의 사본, 같은 환경 변수 파일.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    good = dict(world.paper)
    copies = world.folder("live/trading/service/targets")
    ledger = world.live["ROBOFRAMEWORK_LIVE_LEDGER_DIR"]
    world.paper = good | {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": ledger, "ROBOFRAMEWORK_LIVE_TARGETS_DIR": copies}
    assert world.check().state is State.PASSED
    for change in (
        {"ROBOFRAMEWORK_ACCOUNT": "live"},
        {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": world.folder("other")},
        {"ROBOFRAMEWORK_LIVE_TARGETS_DIR": world.live["ROBOFRAMEWORK_TRADING_DIR"]},
    ):
        world.paper = good | change
        assert world.check().state is State.PROBLEM, change
    same = world.write("same.env", world.live)
    found = check_live_settings(same, same, {"HOME": world.live["HOME"]}, deploy_dir=world.deploy)
    assert "모의와 실전의 환경 변수 파일이 같은 파일이다" in found.problems


@needs_mounts
def test_limit_file_and_paper_notes(world: World) -> None:
    """실전의 한도 파일이 없으면 문제이고, 모의의 느슨한 권한은 알림일 뿐이다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    os.chmod(world.paper["ROBOFRAMEWORK_TRADING_DIR"], 0o775)
    found = world.check()
    assert found.state is State.PASSED and found.notes
    Path(world.live["ROBOFRAMEWORK_RISK_DIR"], "risk.toml").unlink()
    assert any("한도 파일이 없다" in problem for problem in world.check().problems)


@needs_mounts
def test_function_for_the_permit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """engine이 부르는 함수: 통과면 None, 모의의 파일을 모르면 지금 폴더의 .env를 찾지 않고 까닭을 준다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    monkeypatch.setattr(live_check, "_DEPLOY", world.deploy)
    monkeypatch.chdir(world.root)
    world.write(".env", world.paper)
    assert "모름" in str(live_check_problem(world.live))
    assert "모름" in str(live_check_problem(world.live | {live_check.PAPER_ENV_FILE_ENV: ".env"}))
    ready = world.live | {live_check.PAPER_ENV_FILE_ENV: str(world.paper_file())}
    assert live_check_problem(ready) is None
    assert "문제" in str(live_check_problem(ready | {"ROBOFRAMEWORK_TARGETS_DIR": ""}))
    assert "준비되지 않음" in str(live_check_problem({}))


@needs_mounts
def test_command_exit_codes(world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """명령의 종료 코드 넷. 실전의 셸에서 불러도 모의의 값은 파일에서만 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    monkeypatch.setattr(live_check, "_DEPLOY", world.deploy)
    paper = str(world.paper_file())
    command = ["live-check", "--paper-env-file", paper]
    assert main(command, environ={"HOME": world.paper["HOME"]}) == 4
    assert "준비되지 않음" in capsys.readouterr().out
    assert main(command, environ=world.live) == 0
    text = capsys.readouterr().out
    assert world.paper["ROBOFRAMEWORK_TRADING_DIR"] in text and world.live["ROBOFRAMEWORK_TRADING_DIR"] in text
    live = str(world.write("live.env", world.live))
    assert main([*command, "--live-env-file", live], environ={"HOME": world.live["HOME"]}) == 0
    assert main(command, environ=world.live | {"ROBOFRAMEWORK_TELEGRAM_DIR": ""}) == 1
    assert main(["live-check", "--paper-env-file", str(world.root / "no")], environ=world.live) == 3


def test_all_place_variables_are_known() -> None:
    """구성과 엔진 코드에 있는 경로 변수를 이 확인이 모두 안다. 새 변수를 더하면 여기서 걸린다.

    @doc: knowledge/semantic/design/Deploy.md#1314-두-계좌의-설정-확인live-check
    """
    names: set[str] = set()
    for path in (ROOT / "deploy").glob("compose*.yaml"):
        names |= set(re.findall(r"\$\{(ROBOFRAMEWORK_\w+)", path.read_text(encoding="utf-8")))
    for path in (ROOT / "src" / "roboframework").rglob("*.py"):
        names |= set(re.findall(r"\"(ROBOFRAMEWORK_\w+)\"", path.read_text(encoding="utf-8")))
    places = {name for name in names if live_check._LOOKS_LIKE_A_PLACE.fullmatch(name)}
    assert len(places) > 20
    assert places - live_check.KNOWN_NAMES == set()
