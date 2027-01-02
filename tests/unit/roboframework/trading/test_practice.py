"""연습의 도구: 뿌리, 지어낸 허가, 지어낸 모의의 한 달. 모두 임시 폴더이고 증권사와 docker를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
@doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
"""

import json
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.secrets import SecretPaths, SecretStore, load_key, read_live_order_keys
from roboframework.trading import bundle_month as bm
from roboframework.trading import practice
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import PRACTICE_RELEASE, account_check, read_permit
from roboframework.trading.live_release import LIVE_RELEASE
from roboframework.trading.practice import PracticeRefused, make_box, make_month, make_permit, require_box
from roboframework.trading.rehearsal_rows import Round

from .test_bundle_month import APRIL, CHOICES, DAYS, EXP1, MONTH, _answer, _Calendar
from .test_rehearsal import IMAGE, _Round

AT = datetime(2027, 4, 5, 9, 30, tzinfo=UTC)
SOURCES = Path(practice.__file__).parents[1]


@pytest.fixture
def box(tmp_path: Path) -> SimpleNamespace:
    """새 연습의 뿌리와 그 안만 가리키는 환경.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    root = tmp_path / "practice"
    env = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_TRADING_DIR": str(root / "live"), "ROBOFRAMEWORK_ACCOUNT": "live"}
    make_box(root, env, at=AT)
    return SimpleNamespace(root=root, env=env)


def _permit(box, round_: Round = Round.OFF, level: PermitLevel = PermitLevel.READ, release: int = 1) -> None:
    make_permit(box.root, box.env, round_=round_, level=level, image=IMAGE, release=release, amount=Decimal(3_600_000),
                until=date(2027, 4, 20), at=AT)  # fmt: skip


def test_a_new_box(box) -> None:
    """열쇠와 지어낸 키 셋이 새로 생기고, 실전 키를 읽는 코드가 그대로 읽는다. 진짜 키의 자리에는 아무것도 생기지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    env = {"ROBOFRAMEWORK_SECRETS_KEY_FILE": str(box.root / "keys/secrets.key"), "ROBOFRAMEWORK_SECRETS_FILE": str(box.root / "keys/secrets.json")}
    assert read_live_order_keys(env).account_number == "00000001-01"
    check = account_check("00000001-01", load_key(box.root / "keys/secrets.key"))
    assert require_box(box.root, box.env | env) == check
    assert box.root.stat().st_mode & 0o777 == 0o700 and not Path(box.env["HOME"]).exists()
    assert "00000001" not in (box.root / "run.json").read_text(encoding="utf-8")
    with pytest.raises(PracticeRefused, match="빈 폴더"):
        make_box(box.root, box.env, at=AT)


@pytest.mark.parametrize("level", PermitLevel)
def test_a_practice_permit_is_only_of_the_made_up_account(box, level: PermitLevel) -> None:
    """가의 허가는 이미지의 번호, 나의 허가는 900001이다. 나의 것은 진짜 이미지에서, 가의 것은 켜는 파일에서 없는 것과 같다.

    @doc: knowledge/semantic/design/EngineLive.md#823-연습의-스위치가-진짜-키와-만나지-못하게
    """
    _permit(box, level=level)
    check = require_box(box.root, box.env)
    found = read_permit(box.root / "permit", now=AT)
    assert (found.account_check, found.permit.level, found.release) == (check, level, LIVE_RELEASE)
    with pytest.raises(LivePermitError, match="새 이미지로"):
        read_permit(box.root / "permit", now=AT, release=PRACTICE_RELEASE)
    _permit(box, Round.ON, level)
    assert read_permit(box.root / "permit", now=AT, release=900_001).permit.level is level
    with pytest.raises(LivePermitError, match="새 이미지로"):
        read_permit(box.root / "permit", now=AT)
    assert LIVE_RELEASE < PRACTICE_RELEASE == 900_001
    for release in (0, 900_001):
        with pytest.raises(PracticeRefused, match="번호"):
            _permit(box, release=release)


def _write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")


def _outside(box) -> Path:
    path = box.root.parent / "real.json"
    _write(path, {"account_check": "f" * 64})
    return path


def _other_key(box) -> None:
    (box.root / "keys/secrets.key").unlink()
    (box.root / "keys/secrets.json").unlink()
    paths = SecretPaths(key_file=box.root / "keys/secrets.key", store_file=box.root / "keys/secrets.json")
    SecretStore(paths).replace_all({"KIS_LIVE_ORDER_APP_KEY": "x"})


MET: dict[str, Callable] = {
    "no mark": lambda box: (box.root / "run.json").unlink(),
    "a broken mark": lambda box: (box.root / "run.json").write_text("{", encoding="utf-8"),
    "another mark": lambda box: _write(box.root / "run.json", {"format": "roboframework.practice"}),
    "another key": _other_key,
    "no key": lambda box: (box.root / "keys/secrets.key").unlink(),
    "read by others": lambda box: box.root.chmod(0o750),
    "a link out": lambda box: (box.root / "live").symlink_to(box.root.parent),
    "a file link out": lambda box: (box.root / "x.json").symlink_to(_outside(box)),
    "a hard link": lambda box: os.link(_outside(box), box.root / "x.json"),
    "another account": lambda box: _write(box.root / "live/account.json", {"account_check": "f" * 64}),
    "another permit": lambda box: _write(box.root / "permit/live-permit.json", {"account_check": "f" * 64}),
    "a path out": lambda box: box.env.update(ROBOFRAMEWORK_DATA_DIR="/srv/data"),
    "a home path": lambda box: box.env.update(ROBOFRAMEWORK_SECRETS_FILE="~/x"),
    "a path back out": lambda box: box.env.update(ROBOFRAMEWORK_LIVE_LEDGER_DIR=f"{box.root}/../ledger"),
    "a relative place": lambda box: box.env.update(ROBOFRAMEWORK_LIVE_LEDGER_DIR="ledger"),
    "a relative file": lambda box: box.env.update(ROBOFRAMEWORK_SECRETS_FILE="secrets.json"),
    "a relative path of another name": lambda box: box.env.update(ROBOFRAMEWORK_NEW="../x"),
    "an account above": lambda box: _write(box.root.parent / "account.json", {}),
    "a journal above": lambda box: _write(box.root.parent / "journal.jsonl", {}),
    "a permit above": lambda box: (box.root.parent / "live-permit.json").symlink_to("gone"),
    "a key in the environment": lambda box: box.env.update(KIS_LIVE_ORDER_APP_KEY="made-up"),
    "a paper key in the environment": lambda box: box.env.update(KIS_PAPER_ACCOUNT_NO="made-up"),
    "the folder of real keys": lambda box: box.env.update(XDG_CONFIG_HOME=str(box.root.parents[1])),
}


@pytest.mark.parametrize("name", [*MET, "the folder of real keys itself"])
def test_nothing_starts_when_something_real_may_be_there(box, name: str, monkeypatch) -> None:
    """표시, 열쇠, 뿌리 안의 것, 환경 가운데 하나라도 진짜일 수 있으면 허가도 한 달도 만들지 않는다. 글에 값이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    _permit(box)
    kept = (box.root / "permit/live-permit.json").read_bytes()
    if name in ("the folder of real keys", "the folder of real keys itself"):
        real = SecretPaths.from_env({"XDG_CONFIG_HOME": "/x", "HOME": "/x"}).key_file.parent.name
        home = box.root.parent if name.endswith("itself") else box.root.parents[1]
        monkeypatch.setattr(practice, "SecretPaths", SimpleNamespace(from_env=lambda environ: SecretPaths(
            key_file=home / "secrets.key", store_file=Path("/x") / real / "secrets.json")))  # fmt: skip
    else:
        MET[name](box)
    with pytest.raises(PracticeRefused) as told:
        _permit(box, level=PermitLevel.SELL)
    assert "made-up" not in str(told.value) and "f" * 64 not in str(told.value)
    with pytest.raises(PracticeRefused):
        make_month(box.root, box.env, targets=box.root / "targets", holidays=box.root / "holidays.json", at=AT)
    if name != "another permit":
        assert (box.root / "permit/live-permit.json").read_bytes() == kept
    assert not (box.root / "paper").exists()


def test_a_mounted_folder_is_not_ours(box, monkeypatch) -> None:
    """뿌리 안에 밖에서 붙인 폴더가 하나라도 있으면 시작하지 않는다. 폴더의 이름을 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    (box.root / "data" / "prices").mkdir(parents=True)
    monkeypatch.setattr(Path, "is_mount", lambda self: self.name == "prices")
    with pytest.raises(PracticeRefused, match="붙인 폴더가 있다: data/prices"):
        require_box(box.root, box.env)


def test_a_key_that_is_not_of_this_box(box) -> None:
    """뿌리에 다른 계좌의 파일이 아직 없어도 열쇠가 바뀌었으면 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    _other_key(box)
    with pytest.raises(PracticeRefused, match="이 뿌리에서 만든 것이 아니다"):
        require_box(box.root, box.env)


def test_a_broken_file_of_the_rehearsal_is_not_real(box) -> None:
    """연습이 일부러 깨뜨린 허가나 account.json, 뿌리 안의 링크는 막지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    (box.root / "live").mkdir()
    (box.root / "live/account.json").write_text("{", encoding="utf-8")
    (box.root / "live/stopped.json").symlink_to(box.root / "run.json")
    assert require_box(box.root, box.env)


@pytest.mark.parametrize("place", ["relative", "project", "account", "link", "used", "top"])
def test_a_box_is_made_only_in_a_new_place(tmp_path: Path, place: str) -> None:
    """상대 경로, 저장소 안, 계좌의 파일이 위에 있는 자리, 링크를 거친 자리, 무엇이 든 폴더, 맨 위의 폴더에는 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    root = tmp_path / "in" / "box"
    root.parent.mkdir()
    if place == "relative":
        root = Path("box")
    elif place == "project":
        (tmp_path / ".git").mkdir()
    elif place == "account":
        (tmp_path / "account.json").touch()
    elif place == "link":
        (tmp_path / "link").symlink_to(root.parent)
        root = tmp_path / "link" / "box"
    elif place == "used":
        root.mkdir()
        (root / "x").touch()
    else:
        root = Path("/practice-of-nobody")
    with pytest.raises(PracticeRefused):
        make_box(root, {"HOME": str(tmp_path)}, at=AT)
    assert not (root / "run.json").exists()


# ---- 지어낸 한 달 -------------------------------------------------------------------------


@pytest.fixture
def month(box, monkeypatch) -> SimpleNamespace:
    """3월과 4월 5일까지의 목표 파일. 실험 쪽의 답(포트폴리오, 자격)만 지어낸 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)
    folder, holidays = box.root / "targets", box.root / "holidays.json"
    days = [*DAYS, *(day for day in APRIL if day <= date(2027, 4, 5))]
    for day in days:
        allocation = {"rule": "equal_weight", "trial": 7, "fingerprint": None}
        _write(folder / f"{day}.json", {"day": str(day), "experiment_id": EXP1, "chosen_by": "user", "allocation": allocation,
                                        "full_history": {"used": "full"}})  # fmt: skip
    closed = [day for day in (date(2027, 3, number) for number in range(1, 32)) if day.weekday() < 5 and not _Calendar().is_trading_day(day)]
    _write(holidays, {"2027": [str(day) for day in closed]})
    found = SimpleNamespace(folder=folder, days=days, qualify=_answer(True))

    def sources(paths, calendar, environ):
        return replace(bm.MonthSources(paths=paths, calendar=calendar), choices=lambda file: CHOICES, setting=lambda file: {"rule": "x"},
                       qualify=found.qualify, live=lambda month: None)  # fmt: skip

    monkeypatch.setattr(practice.bundle_sources, "month_sources", sources)
    found.sources = lambda: sources(AccountPaths(box.root / "paper"), practice.MarketCalendar(holidays), box.env)
    found.make = lambda **more: make_month(box.root, box.env, targets=folder, holidays=holidays, at=AT, **more)
    return found


def test_a_made_up_month_can_enter(month) -> None:
    """지어낸 달은 지킴으로 굳고, 실전에 넣는 검사를 그대로 지난다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    assert month.make() == MONTH
    found = bm.check_entry(month.sources(), MONTH, None, today=date(2027, 4, 5), last_day=date(2027, 4, 5))
    assert found.problems == () and found.bundle.experiment_id == EXP1
    with pytest.raises(PracticeRefused, match="이미 있다"):
        month.make()


def test_a_month_that_was_not_kept_cannot_enter(month) -> None:
    """지키지 못한 달을 만들라고 하면 지키지 못함으로 굳고, 실전에 넣는 검사가 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    assert month.make(is_kept=False) == MONTH
    found = bm.check_entry(month.sources(), MONTH, None, today=date(2027, 4, 5), last_day=date(2027, 4, 5))
    assert any("not_met" in problem for problem in found.problems)


@pytest.mark.parametrize("spoil", ["gap", "late", "other day", "broken", "none", "outside", "not qualified", "unknown"])
def test_a_month_is_not_made_from_wrong_targets(box, month, spoil: str, monkeypatch) -> None:
    """빠진 날, 앞날, 틀린 날, 깨진 파일, 뿌리 밖이면 만들지 않는다. 자격은 지어내지 않으므로 없으면 멈춘다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    target = month.folder / f"{DAYS[3]}.json"
    if spoil == "gap":
        target.unlink()
    elif spoil == "late":
        _write(month.folder / "2027-04-06.json", {"day": "2027-04-06"})
    elif spoil == "other day":
        _write(target, {"day": "2027-03-02"})
    elif spoil == "broken":
        target.write_text("{", encoding="utf-8")
    elif spoil == "none":
        for path in month.folder.iterdir():
            path.unlink()
    elif spoil == "not qualified":
        month.qualify = _answer(False, "x")
    elif spoil == "unknown":
        month.qualify = _answer(None)
    if spoil == "outside":
        with pytest.raises(PracticeRefused, match="뿌리 안"):
            make_month(box.root, box.env, targets=box.root.parent, holidays=box.root / "holidays.json", at=AT)
    else:
        with pytest.raises(PracticeRefused):
            month.make()
    assert (box.root / "paper").exists() is (spoil in ("not qualified", "unknown"))


# ---- 명령 --------------------------------------------------------------------------------


def test_the_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    """뿌리를 만들고, 이미지의 번호로 허가를 만들고, 바퀴를 판정해 적는다. 이미지가 바퀴의 것과 다르면 적지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    root, env = tmp_path / "practice", {"HOME": str(tmp_path)}
    monkeypatch.setattr(practice, "read_image_release", lambda image: (IMAGE, 1) if image == "robo:1" else (IMAGE, 2))

    def run(command: str, *words: str) -> int:
        return practice.main([command, "--root", str(root), "--at", AT.isoformat(), *words], env)

    permit = ("--image", "robo:1", "--level", "ask", "--until", "2027-04-20")
    assert run("permit", "--round", "off", *permit) == 1 and run("box") == 0
    assert run("permit", "--round", "on", *permit) == 0
    assert read_permit(root / "permit", now=AT, release=900_001).permit.level is PermitLevel.ASK
    done = _Round(root / "runs/r1", Round.OFF)
    done.write()
    assert run("judge", "--run", "r1", "--image", "robo:2") == 1 and not (root / "rehearsal.jsonl").exists()
    assert run("judge", "--run", "../r1", "--image", "robo:1") == 1
    assert run("judge", "--run", "r1", "--image", "robo:1") == 0 and "지났다" in capsys.readouterr().out
    failed = _Round(root / "runs/r2", Round.ON, "r2")
    failed.row("look_fails_after_run")["lock"] = None
    failed.write()
    assert run("judge", "--run", "r2", "--image", "robo:1") == 1 and "look_fails_after_run" in capsys.readouterr().out
    assert len((root / "rehearsal.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    _Round(root / "runs/r3", Round.ON, "r4").write()
    assert run("judge", "--run", "r3", "--image", "robo:1") == 1 and "different rounds" in capsys.readouterr().err
    for wrong in ("--account", "--release", "--key"):
        with pytest.raises(SystemExit):
            run("permit", "--round", "off", *permit, wrong, "1")
    capsys.readouterr()


def test_only_two_places_write_a_permit() -> None:
    """허가를 쓰는 곳은 사람의 명령과 연습의 도구뿐이다. 연습의 도구는 주문의 스위치를 가져오지 않고, 다른 모듈은 도구를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    texts = {path.relative_to(SOURCES).as_posix(): path.read_text(encoding="utf-8") for path in SOURCES.rglob("*.py")}
    assert {name for name, text in texts.items() if "write_permit" in text} == {
        "trading/live_commands.py", "trading/live_permit.py", "trading/practice.py",
    }  # fmt: skip
    assert {name for name, text in texts.items() if "trading.practice" in text or "import practice" in text} == {"trading/practice.py"}
    assert "live_release" not in texts["trading/practice.py"] and "RELEASED" not in texts["trading/practice.py"]
