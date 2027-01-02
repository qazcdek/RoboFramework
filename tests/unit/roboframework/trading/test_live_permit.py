"""허가 파일, account.json, `live permit`·`live revoke`의 단위 테스트. 모두 임시 폴더와 지어낸 값이다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.secrets import LIVE_ORDER_NAMES, SecretPaths, SecretStore, load_key
from roboframework.services import live_check
from roboframework.trading import live_commands, live_ledger, terminal
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import (
    CONFIRMATIONS,
    MAX_DAYS,
    PERMIT_FILE_NAME,
    account_check,
    read_account,
    read_permit,
    record_account,
    remove_permit,
    write_permit,
)
from roboframework.trading.live_release import LIVE_RELEASE

KEY = b"k" * 32
CHECK = account_check("98765432-01", KEY)
AT = datetime(2026, 12, 28, 1, 0, tzinfo=UTC)
TODAY = date(2026, 12, 28)
IMAGE = "sha256:" + "b" * 64


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """주인만 쓰는 허가 폴더와 `read` 허가 하나.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    found = tmp_path / "permit"
    found.mkdir(mode=0o700)
    _write(found)
    return found


def _write(folder: Path, level: PermitLevel = PermitLevel.READ, **changes: object):
    given = {
        "level": level, "check": CHECK, "max_account_value": Decimal(3_600_000), "until": TODAY, "release": LIVE_RELEASE,
        "image": IMAGE, "reason": "시험", "at": AT,
        "confirmed": [{"name": name, "at": AT.isoformat(), "note": "봄"} for name in CONFIRMATIONS[level]],
    }  # fmt: skip
    return write_permit(folder, **(given | changes))


def test_a_whole_permit_is_read(folder: Path) -> None:
    """쓴 그대로 읽히고, 파일은 600이고, 번호는 어디에도 없다. 이틀 뒤에 읽어도 같다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    found = read_permit(folder, now=AT + timedelta(days=2))
    assert (found.permit.level, found.permit.max_account_value) == (PermitLevel.READ, Decimal(3_600_000))
    assert (found.permit.first, found.permit.until, found.account_check) == (TODAY, TODAY, CHECK)
    path = folder / PERMIT_FILE_NAME
    assert path.stat().st_mode & 0o777 == 0o600 and [item.name for item in folder.iterdir()] == [PERMIT_FILE_NAME]
    assert "98765432" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("format", ["roboframework.live-account", None]),
        ("format_version", [2, True, 1.0, "1"]),
        ("account", ["paper", None]),
        ("account_check", ["0", "A" * 64, None, 1]),
        ("level", ["all", "READ", None, ["read"]]),
        ("max_account_value", ["0", "-1", "NaN", "Infinity", "1e9", "", 3_600_000, None]),
        ("from", ["2026-12-27", "2026-12-29", "20261228", None]),
        ("until", ["2026-12-27", "2027-02-11", "언젠가", None]),
        ("release", [LIVE_RELEASE + 1, 0, True, float(LIVE_RELEASE), str(LIVE_RELEASE), None]),
        ("image", ["latest", None]),
        ("created_at", ["2026-12-28T10:00:01+09:00", "2026-12-28T01:00:00", None]),
        ("reason", ["", " ", "가" * 201, "두\n줄", None]),
        ("confirmed", [[], None, {}, ["확인"], [{"name": "rehearsal"}]]),
    ],
)
def test_one_wrong_field_is_no_permit(folder: Path, field: str, values: list[object]) -> None:
    """칸을 하나씩 틀리게 하거나 빼면 허가가 없는 것이다. 글에 확인값이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    path = folder / PERMIT_FILE_NAME
    good = json.loads(path.read_text(encoding="utf-8"))
    without = {name: value for name, value in good.items() if name != field}
    for document in (without, *(good | {field: value} for value in values)):
        path.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(LivePermitError) as caught:
            read_permit(folder, now=AT)
        assert CHECK not in str(caught.value)
    path.write_text(json.dumps(good), encoding="utf-8")
    assert read_permit(folder, now=AT).permit.level is PermitLevel.READ


def test_every_confirmation_must_be_there(folder: Path) -> None:
    """단계마다 정한 확인이 하나라도 빠지거나, 차례가 다르거나, 적은 말이 비면 허가가 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    path = folder / PERMIT_FILE_NAME
    good = json.loads(path.read_text(encoding="utf-8"))
    items = good["confirmed"]
    late = (AT + timedelta(seconds=1)).isoformat()
    for wrong in (items[1:], items[::-1], [*items, items[0]], [{**items[0], "note": ""}, *items[1:]],
                  [{**items[0], "at": late}, *items[1:]], [{**items[0], "more": 1}, *items[1:]]):  # fmt: skip
        path.write_text(json.dumps(good | {"confirmed": wrong}), encoding="utf-8")
        with pytest.raises(LivePermitError, match="confirmed"):
            read_permit(folder, now=AT)
    path.write_text(json.dumps(good | {"level": "sell"}), encoding="utf-8")  # 다른 단계의 확인은 듣지 않는다
    with pytest.raises(LivePermitError, match="confirmed"):
        read_permit(folder, now=AT)


@pytest.mark.parametrize("level", PermitLevel)
def test_the_longest_period_of_each_level(folder: Path, level: PermitLevel) -> None:
    """양 끝 날을 넣어 정한 날 수까지다. 넘으면 있던 허가를 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    last = TODAY + timedelta(days=MAX_DAYS[level] - 1)
    assert _write(folder, level, until=last).permit.until == last
    before = (folder / PERMIT_FILE_NAME).read_bytes()
    for until in (last + timedelta(days=1), TODAY - timedelta(days=1)):
        with pytest.raises(LivePermitError, match="until"):
            _write(folder, level, until=until)
    assert (folder / PERMIT_FILE_NAME).read_bytes() == before
    assert {name.value: days for name, days in MAX_DAYS.items()} == {"read": 45, "ask": 45, "run": 92, "sell": 30}


def test_only_a_plain_file_of_mine_is_read(folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """링크, 하드 링크, 폴더, 파이프, 남이 쓸 수 있는 파일이나 폴더, 남의 파일, 큰 파일, 겹친 칸, 깊은 JSON은 읽지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    path, kept = folder / PERMIT_FILE_NAME, tmp_path / "kept"
    text = path.read_text(encoding="utf-8")

    def refused(why: str, place: Path = folder) -> None:
        with pytest.raises(LivePermitError, match=why):
            read_permit(place, now=AT)

    path.rename(kept)
    refused("이 없다")
    refused("이 없다", tmp_path / "none")
    path.symlink_to(kept)
    refused("cannot be read")
    path.unlink()
    os.link(kept, path)
    refused("not a link")
    path.unlink()
    path.mkdir()
    refused("cannot be read")
    path.rmdir()
    os.mkfifo(path)
    refused("plain file")
    path.unlink()
    for wrong, why in ((" " * 65_536 + text, "too large"), (text[:-3] + ', "level": "read"}', "readable JSON"),
                       ("[" * 60_000, "readable JSON"), ("[]", "JSON object"), ("\ud800".encode("utf-8", "surrogatepass"), "readable JSON")):  # fmt: skip
        path.write_bytes(wrong if isinstance(wrong, bytes) else wrong.encode())
        path.chmod(0o600)
        refused(why)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o620)
    refused("written by others")
    path.chmod(0o600)
    folder.chmod(0o777)
    refused("written by others")
    folder.chmod(0o700)
    (tmp_path / "link").symlink_to(folder)
    refused("cannot be opened", tmp_path / "link")
    assert read_permit(folder, now=AT)
    monkeypatch.setattr("os.geteuid", lambda: 12345)
    refused("another user")


def test_the_account_check() -> None:
    """상품 코드가 없으면 01이고, 번호나 열쇠가 다르면 값이 다르다. 틀린 번호는 글에 나오지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    assert account_check("98765432", KEY) == account_check("9876543201", KEY) == account_check(" 98765432-01 ", KEY) == CHECK
    assert len({CHECK, account_check("98765432-02", KEY), account_check("98765431", KEY), account_check("98765432", b"x" * 32)}) == 4
    with pytest.raises(ValueError) as caught:
        account_check("9876543", KEY)
    assert "9876543" not in str(caught.value)


def test_the_pair_is_made_once(folder: Path) -> None:
    """있는 account.json은 덮어쓰지 않는다. 깨졌거나 모의라고 적힌 것은 읽지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    path = folder / "account.json"
    assert read_account(path) is None
    record_account(path, CHECK)
    before = path.read_bytes()
    record_account(path, CHECK)
    with pytest.raises(LivePermitError, match="another account"):
        record_account(path, "0" * 64)
    assert read_account(path) == CHECK and path.read_bytes() == before and path.stat().st_mode & 0o777 == 0o600
    good = json.loads(before)
    for change in ({"account": "paper"}, {"account_check": "x"}, {"format_version": True}, {"more": 1}):
        path.write_text(json.dumps(good | change), encoding="utf-8")
        with pytest.raises(LivePermitError):
            read_account(path)


# ---- 명령 --------------------------------------------------------------------------------


@pytest.fixture
def desk(make_world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """기계가 지금 볼 수 있는 조건을 모두 갖춘 자리와, 정해 둔 답을 하는 사람. docker와 live-check의 답은 가짜다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    world = make_world("live", "live")
    world.paths.folder.chmod(0o700)
    folders = {name: tmp_path / name for name in ("permits", "ledger", "secrets")}
    for folder in folders.values():
        folder.mkdir(mode=0o700)
    world.env |= {
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(folders["secrets"] / "key"),
        "ROBOFRAMEWORK_SECRETS_FILE": str(folders["secrets"] / "store.json"),
        "ROBOFRAMEWORK_LIVE_PERMIT_DIR": str(folders["permits"]),
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(folders["ledger"]),
    }
    secrets = SecretPaths.from_env(world.env)
    SecretStore(secrets).replace_all(dict(zip(LIVE_ORDER_NAMES, ("made-up-key", "made-up-secret", "98765432-01"), strict=True)))
    live_ledger.open_ledger(folders["ledger"], at=AT - timedelta(days=9))
    asked: list[str] = []
    answers: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return answers.pop(0)

    monkeypatch.setattr(terminal, "is_terminal", lambda: True)
    monkeypatch.setattr(terminal, "ask", ask)
    called: list[str] = []
    monkeypatch.setattr(live_commands, "read_image_release", lambda image: called.append(image) or (IMAGE, 1))
    monkeypatch.setattr(live_check, "live_check_problem", lambda environ: None)
    file = folders["permits"] / PERMIT_FILE_NAME

    def permit(level: str = "read", **changes: str) -> int:
        given = {"level": level, "max_account_value": "3600000", "until": "2027-01-20", "image": "robo:1", "reason": "첫 조회"} | changes
        options = [part for name, value in given.items() for part in (f"--{name.replace('_', '-')}", value)]
        return world.run("live", "permit", *options, now=AT)

    good = ["5432", *["확인", "보았다"] * len(CONFIRMATIONS[PermitLevel.READ])]
    return SimpleNamespace(world=world, permit=permit, asked=asked, answers=answers, called=called, file=file, good=good,
                           key=load_key(secrets.key_file), folders=folders)  # fmt: skip


def _no_image() -> int:
    raise AssertionError("the image must not be started")


@pytest.mark.parametrize("level", PermitLevel)
def test_no_permit_can_be_made_now(desk, level: PermitLevel, capsys) -> None:
    """연습을 보는 코드가 없으므로 어느 단계도 만들지 않는다. 이미지를 띄우거나 사람에게 묻지도 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    record_account(desk.world.paths.account_file, account_check("98765432", desk.key))
    assert "rehearsal" in live_commands.NOT_BUILT
    first = live_commands.conditions(level, desk.world.env, AT, _no_image)[0]
    assert "연습" in first.text and first.problem is not None
    assert desk.permit(level.value) == 1
    assert "허가를 만들지 않았다" in capsys.readouterr().out
    assert desk.asked == [] and desk.called == [] and not desk.file.exists()


def test_what_the_machine_can_see(desk) -> None:
    """키, 장부, 한도, 첫 받아들이기는 지금 본다. 하나씩 틀리면 그 조건만 어긋난다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    env = desk.world.env

    def wrong(level: PermitLevel, environ: dict[str, str]) -> list[str]:
        known = {text for text in live_commands.NOT_BUILT.values()}
        return [item.text[:5] for item in live_commands.conditions(level, environ, AT, _no_image) if item.problem and item.text not in known]

    assert wrong(PermitLevel.READ, env) == [] and wrong(PermitLevel.SELL, env) == ["첫 받아들"]
    assert wrong(PermitLevel.READ, env | {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": ""}) == ["실전 장부"]
    assert wrong(PermitLevel.READ, env | {"ROBOFRAMEWORK_SECRETS_FILE": str(desk.file)}) == ["실전 주문"]
    assert wrong(PermitLevel.READ, env | {"KIS_LIVE_ORDER_X": "샌 값"}) == ["실전 주문"]
    assert wrong(PermitLevel.READ, env | {"ROBOFRAMEWORK_RISK_SETTINGS": ""}) == ["실전 한도"]
    limits = Path(env["ROBOFRAMEWORK_RISK_SETTINGS"])
    limits.write_text(limits.read_text(encoding="utf-8").replace('max_total_loss = "0.15"\n', ""), encoding="utf-8")
    assert wrong(PermitLevel.READ, env) == ["실전 한도"]


def _fails(environ: object) -> None:
    raise RuntimeError("98765432")


def _only_what_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    # 아직 볼 수 없는 조건과 첫 받아들이기를 지난 때를 흉내 낸다.
    monkeypatch.setattr(live_commands, "NOT_BUILT", {})
    seen = {name: tuple(item for item in names if item in ("live_check", "keys", "ledger", "limits"))
            for name, names in live_commands._CONDITIONS.items()}  # fmt: skip
    monkeypatch.setattr(live_commands, "_CONDITIONS", seen)


@pytest.mark.parametrize("problem", ["문제: 같은 폴더", "", 1, _fails])
def test_selling_goes_on_only_when_a_person_says_so(desk, problem: object, monkeypatch, capsys) -> None:
    """sell은 live-check가 어긋나도 까닭을 보이고 `sell anyway`를 친 사람에게만 만든다. 다른 조건은 그대로 막는다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    _only_what_is_built(monkeypatch)
    check = problem if callable(problem) else lambda environ: problem
    monkeypatch.setattr(live_check, "live_check_problem", check)
    rest = ["5432", "확인", "보았다"]
    for answer in ("", "확인", "sell", "Sell anyway", "y"):
        desk.answers[:] = [answer, *rest]
        assert desk.permit("sell") == 1 and desk.answers == rest and not desk.file.exists()
    assert desk.called == []
    # 다른 조건이 어긋나면 묻지도 않는다.
    desk.asked.clear()
    store = desk.world.env["ROBOFRAMEWORK_SECRETS_FILE"]
    desk.world.env["ROBOFRAMEWORK_SECRETS_FILE"] = str(desk.file)
    assert desk.permit("sell") == 1 and desk.asked == []
    desk.world.env["ROBOFRAMEWORK_SECRETS_FILE"] = store
    monkeypatch.setattr(terminal, "is_terminal", lambda: False)
    assert desk.permit("sell") == 1 and desk.asked == [] and not desk.file.exists()
    monkeypatch.setattr(terminal, "is_terminal", lambda: True)
    capsys.readouterr()
    desk.answers[:] = ["sell anyway", *rest]
    assert desk.permit("sell") == 0 and desk.file.exists() and desk.answers == []
    shown = capsys.readouterr().out
    assert "[안 됨] 모의와 실전" in shown and (not isinstance(problem, str) or problem in shown)


@pytest.mark.parametrize("level", PermitLevel)
def test_every_permit_asks_the_live_check(desk, level: PermitLevel, monkeypatch, capsys) -> None:
    """다른 조건이 모두 지나도 live-check의 답이 None일 때만 묻지 않고 지나간다. 부를 때마다 명령의 환경으로 새로 본다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    assert "live_check" not in live_commands.NOT_BUILT
    _only_what_is_built(monkeypatch)
    # sell만 한 번 묻는다. 여기서는 그 답을 비운다.
    refused = 1 if level is PermitLevel.SELL else 0
    answers = ["5432", *["확인", "보았다"] * len(CONFIRMATIONS[level])]
    for answer in ("모름: 까닭", "", " ", False, True, 0, 1, [], ("",)):
        monkeypatch.setattr(live_check, "live_check_problem", lambda environ, answer=answer: answer)
        desk.answers[:] = [""] * refused
        assert desk.permit(level.value) == 1, answer
    monkeypatch.setattr(live_check, "live_check_problem", _fails)
    capsys.readouterr()
    desk.answers[:] = [""] * refused
    assert desk.permit(level.value) == 1
    shown = capsys.readouterr().out
    assert "RuntimeError" in shown and "98765432" not in shown
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "roboframework.services.live_check", None)
        desk.answers[:] = [""] * refused
        assert desk.permit(level.value) == 1 and "ModuleNotFoundError" in capsys.readouterr().out
    assert len(desk.asked) == 11 * refused and desk.called == [] and not desk.file.exists()
    given: list[object] = []
    monkeypatch.setattr(live_check, "live_check_problem", given.append)
    for count in (1, 2):
        desk.answers[:] = answers
        assert desk.permit(level.value) == 0 and desk.file.exists() and len(given) == count
    assert all(environ["ROBOFRAMEWORK_LIVE_PERMIT_DIR"] == str(desk.file.parent) for environ in given)


def test_the_real_live_check_refuses_without_the_paper_settings(make_world, tmp_path: Path) -> None:
    """진짜 live-check를 부른다. 모의의 설정을 적지 않았으면 모름이라 지나지 못한다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    environ = make_world("live", "live").env | {"HOME": str(tmp_path)}
    environ.pop(live_check.PAPER_ENV_FILE_ENV, None)
    found = [item for item in live_commands.conditions(PermitLevel.READ, environ, AT, _no_image) if "live-check" in item.text]
    assert len(found) == 1 and found[0].problem == live_check.live_check_problem(environ) and found[0].problem


def test_the_paper_commands_do_not_load_the_live_check() -> None:
    """주문 명령을 불러오는 것만으로는 live-check의 모듈을 올리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    code = "import sys, roboframework.trading.cli; print('roboframework.services.live_check' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"


def test_a_permit_when_every_condition_is_seen(desk, monkeypatch, capsys) -> None:
    """뒤 단계가 조건을 모두 보게 된 때를 흉내 낸다. 사람의 답이 모두 맞아야 만들고, 하나라도 건너뛰면 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(live_commands, "conditions", lambda *_: ())
    for number in range(len(desk.good)):
        desk.answers[:] = [*desk.good[:number], "", *desk.good[number + 1 :]]
        assert desk.permit() == 1 and not desk.file.exists()
        assert len(desk.answers) == len(desk.good) - number - 1  # 거기서 멈춘다
    for changes in ({"until": "2027-02-11"}, {"until": "내일"}, {"max_account_value": "0"}, {"max_account_value": "1.5"}, {"reason": " "}):
        desk.answers[:] = desk.good
        assert desk.permit(**changes) == 1 and not desk.file.exists()
    capsys.readouterr()
    desk.answers[:] = desk.good
    assert desk.permit() == 0
    found = read_permit(desk.file.parent, now=AT)
    assert (found.permit.first, found.permit.until) == (TODAY, date(2027, 1, 20))
    assert found.account_check == account_check("98765432", desk.key)
    shown = "".join(capsys.readouterr())
    assert "앞 허가의 번호: 없거나" in shown and "98765432" not in shown and "5432" not in shown and "made-up" not in shown
    desk.answers[:] = desk.good
    assert desk.permit() == 0 and "앞 허가의 번호: 1" in capsys.readouterr().out


def test_only_in_a_terminal_and_only_for_live(desk, monkeypatch) -> None:
    """파이프로 넘긴 답은 받지 않는다. 계좌의 이름이 live가 아니면 만들지 않는다. 답을 넘기는 인자는 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(live_commands, "conditions", lambda *_: ())
    desk.answers[:] = desk.good
    desk.world.env["ROBOFRAMEWORK_ACCOUNT"] = "paper"
    assert desk.permit() == 1
    desk.world.env["ROBOFRAMEWORK_ACCOUNT"] = "live"
    _write(desk.file.parent)
    monkeypatch.setattr(terminal, "is_terminal", lambda: False)
    before = desk.file.read_bytes()
    assert desk.permit() == 1 and desk.world.run("live", "revoke") == 1
    assert desk.asked == [] and desk.file.read_bytes() == before
    for extra in ("--confirmed", "--yes", "--account-number", "--from"):
        with pytest.raises(SystemExit):
            desk.permit(**{extra[2:]: "x"})


def test_the_terminal_reads_only_a_terminal(monkeypatch) -> None:
    """@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드"""
    monkeypatch.setattr("builtins.input", lambda question: " 확인 ")
    for reads, writes in ((True, False), (False, True)):
        monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: reads))  # noqa: B023
        monkeypatch.setattr("sys.stdout", SimpleNamespace(isatty=lambda: writes, write=print, flush=print))  # noqa: B023
        assert not terminal.is_terminal() and terminal.ask("?") == ""
    monkeypatch.setattr(terminal, "is_terminal", lambda: True)
    assert terminal.ask("?") == "확인"


def test_revoke_needs_only_the_folder(desk, tmp_path: Path) -> None:
    """다른 변수가 없어도, 깨졌거나 링크여도 지운다. 링크가 가리키는 파일은 그대로다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    world = desk.world
    only = world.env["ROBOFRAMEWORK_LIVE_PERMIT_DIR"]
    world.env.clear()
    world.env["ROBOFRAMEWORK_LIVE_PERMIT_DIR"] = only
    desk.file.write_text("{", encoding="utf-8")
    assert world.run("live", "revoke") == 0 and not desk.file.exists()
    assert world.run("live", "revoke") == 0
    other = tmp_path / "other"
    other.write_text("x", encoding="utf-8")
    desk.file.symlink_to(other)
    assert remove_permit(desk.file.parent) and other.exists() and not desk.file.is_symlink()
    world.env.clear()
    assert world.run("live", "revoke") == 1


def test_the_release_is_read_from_the_image() -> None:
    """이름으로 ID를 얻고 그 ID를 네트워크와 붙인 폴더 없이 띄운다. 읽지 못하거나 수가 아니면 허가를 만들 수 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    calls: list[list[str]] = []

    def docker(*outputs: object):
        left = list(outputs)

        def call(command: list[str], **options: object) -> SimpleNamespace:
            calls.append(command)
            assert options["check"] is True and options["timeout"] and "env" not in options
            found = left.pop(0)
            if isinstance(found, Exception):
                raise found
            return SimpleNamespace(stdout=found)

        return call

    assert live_commands.read_image_release("robo:1", call=docker(f"{IMAGE}\n", "3\n")) == (IMAGE, 3)
    inspected, started = calls
    assert inspected[-1] == "robo:1" and IMAGE in started and "robo:1" not in started
    assert started[started.index("--network") + 1] == "none" and started[started.index("--pull") + 1] == "never"
    assert not {"-v", "--volume", "--mount", "-e", "--env", "--env-file"} & set(started)
    failed = subprocess.CalledProcessError(1, "docker")
    for outputs in ((failed,), ("robo:1",), (IMAGE, failed), (IMAGE, ""), (IMAGE, "1\n2"), (IMAGE, "0"), (IMAGE, "900001"), (IMAGE, "True"), (OSError(),)):
        with pytest.raises(LivePermitError):
            live_commands.read_image_release("robo:1", call=docker(*outputs))
    for name in ("", "--privileged"):
        with pytest.raises(LivePermitError):
            live_commands.read_image_release(name, call=docker())
