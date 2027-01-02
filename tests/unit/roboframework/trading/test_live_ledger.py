"""실전 장부의 쓰기와 읽기, 달마다의 답, 묶음의 한 달에 잇기의 단위 테스트. 지어낸 묶음과 가짜 폴더만 쓴다.

@doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
"""

import fcntl
import hashlib
import json
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from roboframework.broker import AccountMode
from roboframework.trading import bundle_month as bm
from roboframework.trading import bundle_sources
from roboframework.trading import live_ledger as ll
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main

SEOUL = ZoneInfo("Asia/Seoul")
HOLIDAY = date(2027, 3, 1)
EXP1, EXP2 = "1" * 64, "2" * 64
START = datetime(2027, 1, 4, 18, 10, tzinfo=SEOUL)
CHOICES = {"a": {"strategy": "rank", "params": {"count": 20}}, "b": {"strategy": "low_vol", "params": {"이름": "\u2028"}}}
SETTING = {"rule": "equal_weight"}


class _Calendar:
    def is_trading_day(self, day: date) -> bool:
        if day.year != 2027:
            raise LookupError(day.year)
        return day.weekday() < 5 and day != HOLIDAY


def _bundle(experiment: str) -> bm.Bundle:
    return bm.Bundle.from_document(
        {"experiment_id": experiment, "rule": "equal_weight", "trial": 5, "choices": list(CHOICES.values()), "setting": SETTING})  # fmt: skip


ONE, TWO = _bundle(EXP1), _bundle(EXP2)


def _evening(first_day: date) -> datetime:
    """첫날의 앞날 18:10."""
    return datetime.combine(first_day - timedelta(days=1), START.timetz())


def _plan(folder: Path, first_day: date, bundle: bm.Bundle | None = ONE, at: datetime | None = None, **changes: object) -> ll.LiveChange:
    given: dict = {"month": "2026-12", "by": "command"} if bundle is not None else {"reason": "그만두기", "by": "leave"}
    given = {"pointer": "a" * 64, **given, **changes}
    return ll.plan_change(folder, bundle=bundle, first_day=first_day, at=at or _evening(first_day), **given)


def _enter(folder: Path, first_day: date, bundle: bm.Bundle | None = ONE) -> None:
    ll.enter_change(folder, _plan(folder, first_day, bundle).number, at=_evening(first_day))


def _length(folder: Path, first_day: date, experiment: str = EXP1) -> bool:
    return ll.record_length(folder, experiment_id=experiment, first_day=first_day, account=AccountMode.PAPER,
                            reason="gap", at=_evening(first_day))  # fmt: skip


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    """연 장부 하나만 있는 폴더.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    folder = tmp_path / "live-ledger"
    folder.mkdir()
    ll.open_ledger(folder, at=START)
    return folder


def _full(folder: Path) -> None:
    """모든 종류의 줄이 있고 `length`로 끝나는 장부."""
    _enter(folder, date(2027, 2, 1))
    ll.cancel_change(folder, _plan(folder, date(2027, 2, 10), TWO).number, reason="pointer", at=_evening(date(2027, 2, 10)))
    _enter(folder, date(2027, 3, 10), None)
    assert _length(folder, date(2027, 3, 11))


def _unknown(folder: Path) -> str:
    with pytest.raises(ll.LiveLedgerError) as found:
        ll.read_ledger(folder)
    return str(found.value)


def test_the_ledger_only_grows_and_reads_back(ledger: Path) -> None:
    """적은 대로 읽히고, 줄은 덧붙기만 하며, 번호와 해시가 이어지고, 파일은 주인만 읽는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    before = (ledger / ll.LEDGER_FILE_NAME).read_bytes()
    assert ll.read_ledger(ledger) == ll.LiveLedger() and ll.read_ledger(ledger).current is None
    _full(ledger)
    content = (ledger / ll.LEDGER_FILE_NAME).read_bytes()
    assert content.startswith(before)
    lines = [json.loads(line) for line in content.split(b"\n")[:-1]]
    assert [line["type"] for line in lines] == ["opened", "planned", "entered", "planned", "cancelled", "planned", "entered", "length"]
    assert [line["number"] for line in lines] == [*range(1, 9)]
    assert [line["previous"] for line in lines] == ["0" * 64, *(line["sha256"] for line in lines[:-1])]
    assert json.loads((ledger / ll.HEAD_FILE_NAME).read_bytes()) == {"number": 8, "sha256": lines[-1]["sha256"]}
    found = ll.read_ledger(ledger)
    assert [(item.bundle, item.first_day, item.month, item.reason) for item in found.entered] == [
        (ONE, date(2027, 2, 1), "2026-12", None), (None, date(2027, 3, 10), None, "그만두기")]  # fmt: skip
    assert found.current is found.entered[-1] and found.pending is None and lines[5]["bundle"] == {"cash": True}
    assert found.tested_length is not None and found.tested_length.experiment_id == EXP1
    assert not _length(ledger, date(2027, 3, 12)) and (ledger / ll.LEDGER_FILE_NAME).read_bytes() == content
    assert _length(ledger, date(2027, 3, 12), EXP2)
    assert {stat.S_IMODE(path.stat().st_mode) for path in ledger.iterdir()} == {0o600} and len([*ledger.iterdir()]) == 2


def test_every_cut_and_every_change_is_unknown(ledger: Path) -> None:
    """장부를 어느 바이트에서 자르거나, 줄을 빼거나 바꿔 놓거나 되풀이하거나, 바이트 하나를 바꿔도 모름이고 맞추기도 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _full(ledger)
    file = ledger / ll.LEDGER_FILE_NAME
    whole = file.read_bytes()
    ll.read_ledger(ledger)
    lines = whole.splitlines(keepends=True)
    broken = [whole[:size] for size in range(len(whole))]  # 끝의 length 줄만 자른 것도 든다
    broken += [whole[:n] + bytes([whole[n] ^ 1]) + whole[n + 1 :] for n in range(len(whole))]
    broken += [b"".join(lines[:n] + lines[n + 1 :]) for n in range(len(lines))]
    broken += [b"".join([*lines[:n], lines[n + 1], lines[n], *lines[n + 2 :]]) for n in range(len(lines) - 1)]
    broken += [whole + b"\n", whole + lines[-1], whole.replace(b",", b", ", 1), whole.replace(b"\n", b"\r\n")]
    for content in broken:
        file.write_bytes(content)
        _unknown(ledger)
        with pytest.raises(ll.LiveLedgerError):
            ll.repair_ledger(ledger)
        assert file.read_bytes() == content
    file.write_bytes(whole)
    assert ll.read_ledger(ledger).current is not None


def test_a_line_with_a_new_hash_does_not_pass(ledger: Path) -> None:
    """줄을 고치고 그 뒤의 해시까지 모두 다시 셈해도 머리 파일과 다르다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _full(ledger)
    file = ledger / ll.LEDGER_FILE_NAME
    records = [json.loads(line) for line in file.read_bytes().split(b"\n")[:-1]]
    records[1]["from"] = "2027-02-02"
    previous = "0" * 64
    for record in records:
        del record["sha256"]
        record["previous"] = previous
        previous = record["sha256"] = hashlib.sha256(ll._canonical(record)).hexdigest()
    file.write_bytes(b"".join(ll._canonical(record) + b"\n" for record in records))
    assert "does not match" in _unknown(ledger)


def test_a_number_must_be_written_as_a_whole_number(ledger: Path) -> None:
    """번호가 2.0이나 true이면 값은 같아도 깨진 줄이다. 해시와 머리 파일을 다시 셈해도 그렇다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _enter(ledger, date(2027, 2, 1))
    file, head = ledger / ll.LEDGER_FILE_NAME, ledger / ll.HEAD_FILE_NAME
    good = [json.loads(line) for line in file.read_bytes().split(b"\n")[:-1]]
    for change in ({}, {(0, "number"): True}, {(1, "number"): 2.0}, {(2, "planned"): 2.0}, {(1, "bundle"): {"cash": 1}}):
        records, previous = [dict(record) for record in good], "0" * 64
        for number, record in enumerate(records):
            record.update({name: value for (line, name), value in change.items() if line == number})
            del record["sha256"]
            record["previous"] = previous
            previous = record["sha256"] = hashlib.sha256(ll._canonical(record)).hexdigest()
        file.write_bytes(b"".join(ll._canonical(record) + b"\n" for record in records))
        head.write_bytes(ll._head(3, previous))
        if change:
            assert "is broken" in _unknown(ledger)
        else:
            assert ll.read_ledger(ledger).current is not None


@pytest.mark.parametrize("room", [0, 100, "head"])
def test_a_full_disk_is_a_ledger_error(ledger: Path, monkeypatch, room: int | str) -> None:
    """디스크가 가득 차면 LiveLedgerError이고, 장부는 앞의 상태이거나 모름이며 맞추면 이어 적을 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    file = ledger / ll.LEDGER_FILE_NAME
    before = file.read_bytes()

    class Full(ll.FileIO):
        def write(self, content: bytes) -> int:
            left = len(content) if room == "head" else len(before) + int(room) - file.stat().st_size
            if left <= 0:
                raise OSError(28, "No space left on device")
            return super().write(content[:left])

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(ll, "FileIO", Full)
        if room == "head":
            patch.setattr(ll.os, "replace", full)
        with pytest.raises(ll.LiveLedgerError, match="cannot be written: OSError"):
            _plan(ledger, date(2027, 2, 1))
    if room == 0:
        assert file.read_bytes() == before and ll.read_ledger(ledger) == ll.LiveLedger()
    else:
        assert "needs a repair" in _unknown(ledger) and ll.repair_ledger(ledger)
    pending = ll.read_ledger(ledger).pending
    assert (pending is not None) == (room == "head")
    if pending is None:
        pending = _plan(ledger, date(2027, 2, 1))
    ll.enter_change(ledger, pending.number, at=_evening(date(2027, 2, 1)))


def test_the_head_file_must_be_the_last_line(ledger: Path) -> None:
    """머리 파일이 없거나, 옛것이거나, 고쳐졌거나, 링크면 모름이다. 장부가 없거나 링크여도, 폴더가 없어도 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    file, head = ledger / ll.LEDGER_FILE_NAME, ledger / ll.HEAD_FILE_NAME
    old = head.read_bytes()
    _enter(ledger, date(2027, 2, 1))
    now, lines = head.read_bytes(), file.read_bytes()
    for content in (old, b"", b"{}\n", now.replace(b":3", b":2"), now.replace(b":3", b":4"), now.replace(b":3", b":true"), now[:-1]):
        assert content != now
        head.write_bytes(content)
        _unknown(ledger)
        with pytest.raises(ll.LiveLedgerError):
            ll.repair_ledger(ledger)
        with pytest.raises(ll.LiveLedgerError):
            _length(ledger, date(2027, 2, 2))
    head.unlink()
    assert "FileNotFoundError" in _unknown(ledger)
    (ledger / "other").write_bytes(now)
    head.symlink_to(ledger / "other")
    _unknown(ledger)
    head.unlink()
    head.write_bytes(now)
    assert ll.read_ledger(ledger).current is not None
    file.rename(ledger / "moved")
    _unknown(ledger)
    file.symlink_to(ledger / "moved")
    _unknown(ledger)
    assert (ledger / "moved").read_bytes() == lines
    _unknown(ledger / "typo")
    with pytest.raises(ll.LiveLedgerError):
        ll.open_ledger(ledger / "typo", at=START)
    assert not (ledger / "typo").exists()


_STEPS: list[Callable[[Path], object]] = [
    lambda folder: ll.open_ledger(folder, at=START),
    lambda folder: _plan(folder, date(2027, 2, 1)),
    lambda folder: ll.enter_change(folder, 2, at=_evening(date(2027, 2, 1))),
    lambda folder: _length(folder, date(2027, 2, 2)),
]


@pytest.mark.parametrize("step", range(len(_STEPS)))
@pytest.mark.parametrize("cut", ["head", "line"])
def test_a_write_cut_short_is_unknown_until_repaired(tmp_path: Path, monkeypatch, step: int, cut: str) -> None:
    """줄을 쓴 뒤 머리 파일 앞에서 죽거나 줄의 가운데에서 끊기면 모름이고 더 적지 않는다. 맞춘 뒤에는 온전한 줄은 남고 조각은 없어지며,
    이어 적을 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    for before in _STEPS[:step]:
        before(tmp_path)
    file, head = tmp_path / ll.LEDGER_FILE_NAME, tmp_path / ll.HEAD_FILE_NAME
    kept = file.read_bytes() if step else b""
    real = ll._write_head

    def dies(folder: Path, number: int, sha256: str) -> None:
        if number == step + 1:
            raise KeyboardInterrupt
        real(folder, number, sha256)

    with monkeypatch.context() as patch:
        patch.setattr(ll, "_write_head", dies)
        with pytest.raises(KeyboardInterrupt):
            _STEPS[step](tmp_path)
    assert json.loads(head.read_bytes())["number"] == step
    if cut == "line":
        file.write_bytes(file.read_bytes()[:-9])
    assert "needs a repair" in _unknown(tmp_path)
    with pytest.raises(ll.LiveLedgerError, match="repair"):
        _length(tmp_path, date(2027, 5, 3), EXP2)
    assert ll.repair_ledger(tmp_path) and not ll.repair_ledger(tmp_path)
    if cut == "line":
        assert file.read_bytes() == kept
        _STEPS[step](tmp_path)
    for after in _STEPS[step + 1 :]:
        after(tmp_path)
    found = ll.read_ledger(tmp_path)
    assert found.current is not None and found.tested_length is not None and found.tested_length.number == 4


def test_reading_gives_up_on_a_held_lock(ledger: Path, monkeypatch) -> None:
    """쓰는 쪽이 잠근 채 멈추면 읽기는 한도까지만 기다리고 모름이다. 한도 안에 풀리면 읽는다. 읽는 쪽끼리는 막지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    assert ll.READ_LOCK_SECONDS == 5
    monkeypatch.setattr(ll, "READ_LOCK_SECONDS", 0.3)
    with open(ledger / ll.LEDGER_FILE_NAME, "rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        began = time.monotonic()
        assert "cannot be locked" in _unknown(ledger)
        assert 0.3 <= time.monotonic() - began < 5
        monkeypatch.setattr(ll, "READ_LOCK_SECONDS", 30)
        release = threading.Timer(0.2, fcntl.flock, (other, fcntl.LOCK_UN))
        release.start()
        assert ll.read_ledger(ledger) == ll.LiveLedger()
        release.join()
        fcntl.flock(other, fcntl.LOCK_SH)
        monkeypatch.setattr(ll, "READ_LOCK_SECONDS", 0)
        assert ll.read_ledger(ledger) == ll.LiveLedger()


def test_writing_waits_for_the_lock(ledger: Path, monkeypatch) -> None:
    """쓰는 쪽은 읽는 쪽의 한도와 상관없이 풀릴 때까지 기다린다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    monkeypatch.setattr(ll, "READ_LOCK_SECONDS", 0)
    with open(ledger / ll.LEDGER_FILE_NAME, "rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        release = threading.Timer(0.3, fcntl.flock, (other, fcntl.LOCK_UN))
        release.start()
        _enter(ledger, date(2027, 2, 1))
        release.join()
    current = ll.read_ledger(ledger).current
    assert current is not None and current.first_day == date(2027, 2, 1)


def test_a_ledger_is_opened_once(ledger: Path) -> None:
    """이미 연 장부는 다시 열지 못한다. 장부만 비우거나 지우고 다시 열 수도 없다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    file = ledger / ll.LEDGER_FILE_NAME
    for change in (lambda: None, lambda: file.write_bytes(b""), file.unlink):
        change()
        with pytest.raises(ll.LiveLedgerError):
            ll.open_ledger(ledger, at=START)
    _unknown(ledger)


def test_lines_that_do_not_fit_are_refused(ledger: Path) -> None:
    """맞지 않는 줄은 적지 않는다: 끝맺지 않은 바꾸기 위의 바꾸기, 없는 번호, 이미 시작한 날, 앞선 시각, 모르는 묶음, 근거 없음.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    day = date(2027, 2, 1)

    def refused(why: str, action: Callable[[], object]) -> None:
        before = [path.read_bytes() for path in sorted(ledger.iterdir())]
        with pytest.raises(ll.LiveLedgerError, match=f"refused.*{why}"):
            action()
        assert [path.read_bytes() for path in sorted(ledger.iterdir())] == before

    morning = datetime(2027, 2, 1, 6, 59, tzinfo=SEOUL)
    refused("already begun", lambda: _plan(ledger, day, at=morning.replace(hour=7, minute=0)))
    refused("already begun", lambda: _plan(ledger, day, at=morning + timedelta(days=1)))
    refused("before the last line", lambda: _plan(ledger, day, at=START - timedelta(days=1)))
    refused("", lambda: _plan(ledger, day, at=START.replace(tzinfo=None)))
    refused("must be known", lambda: _plan(ledger, day, replace(ONE, choices=None)))
    refused("must be known", lambda: _plan(ledger, day, replace(ONE, setting=None)))
    refused("a text", lambda: _plan(ledger, day, None, reason=" "))
    refused("not a month", lambda: _plan(ledger, day, None, month="2027-01"))
    refused("YYYY-MM", lambda: _plan(ledger, day, month=None))
    refused("YYYY-MM", lambda: _plan(ledger, day, month="2027-1"))
    refused("not a reason", lambda: _plan(ledger, day, reason="x"))
    refused("wrong name", lambda: _plan(ledger, day, by="leave"))
    refused("wrong name", lambda: _plan(ledger, day, by="agent"))
    refused("sha256", lambda: _plan(ledger, day, pointer="a"))
    refused("no such", lambda: ll.enter_change(ledger, 1, at=morning))
    plan = _plan(ledger, day, at=morning)
    refused("not finished", lambda: _plan(ledger, day, TWO, at=morning))
    refused("no such", lambda: ll.enter_change(ledger, plan.number + 1, at=morning))
    refused("a text", lambda: ll.cancel_change(ledger, plan.number, reason="", at=morning))
    ll.enter_change(ledger, plan.number, at=morning)
    refused("no such", lambda: ll.enter_change(ledger, plan.number, at=morning))
    early = datetime(2027, 2, 8, 19, 0, tzinfo=SEOUL)
    ll.enter_change(ledger, _plan(ledger, date(2027, 2, 10), TWO, at=early).number, at=early)
    refused("the last change", lambda: _plan(ledger, date(2027, 2, 9), at=early))
    refused("already begun", lambda: _plan(ledger, date(2027, 2, 8), None, at=early))
    cash = _plan(ledger, date(2027, 2, 12), None)
    refused("finished forward", lambda: ll.cancel_change(ledger, cash.number, reason="x", at=_evening(date(2027, 2, 12))))
    # 끝맺지 않은 현금은 새 현금만 대신한다.
    refused("not finished", lambda: _plan(ledger, date(2027, 2, 13), ONE))
    again = _plan(ledger, date(2027, 2, 13), None)
    assert ll.read_ledger(ledger).pending == again
    refused("no such", lambda: ll.enter_change(ledger, cash.number, at=_evening(date(2027, 2, 13))))
    ll.enter_change(ledger, again.number, at=_evening(date(2027, 2, 13)))
    assert ll.read_ledger(ledger).current == again


D = date
_TABLE = [
    # (바꾼 것들, 달, 답)
    ([], "2027-03", None),
    ([], "2030-01", None),  # 달력을 모르는 해여도 넣은 것이 없으면 없음이다
    ([(D(2027, 4, 1), ONE)], "2027-03", None),
    ([(D(2027, 2, 1), ONE)], "2027-03", ONE),
    ([(D(2027, 3, 31), ONE)], "2027-03", ONE),
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 31), TWO)], "2027-03", TWO),
    ([(D(2027, 2, 1), ONE), (D(2027, 4, 1), TWO)], "2027-03", ONE),
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 3), None)], "2027-03", ONE),
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 2), None)], "2027-03", None),  # 3월 1일은 휴장이라 들어 있던 거래일이 없다
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 3), None), (D(2027, 3, 20), TWO), (D(2027, 3, 22), None)], "2027-03", ONE),  # 주말뿐
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 3), None), (D(2027, 3, 30), TWO)], "2027-03", TWO),
    ([(D(2027, 2, 1), ONE), (D(2027, 2, 1), TWO)], "2027-02", TWO),
    ([(D(2027, 2, 1), None)], "2027-03", None),
    # 앞날의 묶음이 쓰이기 앞에 물러남. 그 묶음은 하루도 들어 있지 않았다. 마지막은 물러난 뒤 다시 넣은 것이다.
    ([(D(2027, 3, 10), ONE), (D(2027, 3, 5), None)], "2027-03", None),
    ([(D(2027, 2, 1), ONE), (D(2027, 3, 10), TWO), (D(2027, 3, 5), None)], "2027-03", ONE),
    ([(D(2027, 2, 1), ONE), (D(2027, 4, 9), TWO), (D(2027, 3, 31), None)], "2027-04", None),
    ([(D(2027, 3, 10), ONE), (D(2027, 3, 5), None), (D(2027, 3, 8), TWO)], "2027-03", TWO),
]


@pytest.mark.parametrize(("changes", "month", "answer"), _TABLE)
def test_the_bundle_of_a_month(ledger: Path, changes: list, month: str, answer: bm.Bundle | None) -> None:
    """달마다의 답은 6절의 표대로다. 뒤에 끝맺지 않은 바꾸기가 생기면 모름이고, 그만두면 같은 답으로 돌아온다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    for number, (first_day, bundle) in enumerate(changes):
        # 뒤의 것이 앞선 날부터면 둘 다 그 앞날 저녁에 적는다.
        at = _evening(min(day for day, _ in changes[number:]))
        ll.enter_change(ledger, _plan(ledger, first_day, bundle, at=at).number, at=at)
    assert ll.read_ledger(ledger).month_bundle(month, _Calendar()) == answer
    later = date(2027, 6, 1)
    plan = _plan(ledger, later)
    waiting = ll.read_ledger(ledger)
    assert waiting.pending == plan
    for ask in (lambda: waiting.month_bundle(month, _Calendar()), lambda: waiting.current):
        with pytest.raises(ll.LiveLedgerError, match="not finished"):
            ask()
    ll.cancel_change(ledger, plan.number, reason="x", at=_evening(later))
    assert ll.read_ledger(ledger).month_bundle(month, _Calendar()) == answer


def test_an_unknown_calendar_is_not_an_empty_month(ledger: Path) -> None:
    """묶음이 들어 있는데 거래일을 모르는 해는 없음이 아니라 예외다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _enter(ledger, date(2027, 2, 1))
    with pytest.raises(LookupError):
        ll.read_ledger(ledger).month_bundle("2028-01", _Calendar())


def test_the_pointer_and_the_ledger_name_each_other(ledger: Path) -> None:
    """가리키는 파일에는 그것을 넣은 줄의 해시가 있고 줄에는 그 칸을 뺀 파일의 해시가 있다. 어느 쪽이 바뀌어도 다르다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    pointer = {"account": "live", "policy": "x"}
    first = _plan(ledger, date(2027, 2, 1), pointer=ll.pointer_digest(pointer))
    written = {**pointer, "planned": first.sha256}
    assert ll.pointer_digest(written) == ll.pointer_digest(pointer) and first.is_pointer(written)
    for other in (pointer, {**written, "policy": "y"}, {**written, "planned": "0" * 64}, {**written, "more": 1}):
        assert not first.is_pointer(other)
    ll.enter_change(ledger, first.number, at=_evening(date(2027, 2, 1)))
    current = ll.read_ledger(ledger).current
    assert current is not None and current.is_pointer(written)


# ---- 묶음의 한 달에 잇기 -------------------------------------------------------------------

MONTH = "2027-03"
DAYS = [day for day in (date(2027, 3, 1) + timedelta(days=n) for n in range(31)) if _Calendar().is_trading_day(day)]
AFTER = date(2027, 4, 5)
AT = datetime(2027, 4, 5, 12, 0, tzinfo=SEOUL)


def _file(day: date, trial: int = 5) -> dict[str, object]:
    allocation = {"rule": "equal_weight", "trial": trial, "fingerprint": None, "weights": {"a": "0.5", "b": "0.5"}}
    return {"day": day.isoformat(), "attempt": 90, "experiment_id": EXP1, "chosen_by": "user",
            "allocation": allocation, "full_history": {"used": "full"}}  # fmt: skip


@pytest.fixture
def month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., bm.MonthSources]:
    """모의 계좌가 한 달을 채웠고 3층의 설정만 실전과 다르다. 답은 실전 장부와 실전 목표의 사본을 진짜로 읽는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)
    paths = AccountPaths(tmp_path / "account")
    paths.service_days_dir.mkdir(parents=True)
    paths.service_targets_dir.mkdir()
    lines = [{"type": "adopted", "at": "2027-03-01T09:00:00+09:00", "snapshot": {"mode": "paper"}}]
    for day in DAYS:
        text = json.dumps(_file(day, trial=8))
        (paths.service_targets_dir / f"{day}.json").write_text(text)
        state = {"day": day.isoformat(), "targets": {"status": "done", "sha256": hashlib.sha256(text.encode()).hexdigest()},
                 "approval": None, "order": None}  # fmt: skip
        (paths.service_days_dir / f"{day}.json").write_text(json.dumps(state))
        common = {"at": f"{day}T09:01:00+09:00", "run": f"{day}-daily"}
        lines += [{"type": "run_started", "day": day.isoformat(), **common},
                  {"type": "run_finished", "status": "done", "placed": 0, **common}]  # fmt: skip
    paths.journal_file.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def sources(**environ: object) -> bm.MonthSources:
        given = {f"ROBOFRAMEWORK_{name}": str(value) for name, value in environ.items()}
        found = bundle_sources.month_sources(paths, _Calendar(), given)
        return replace(
            found,
            choices=lambda file: CHOICES,
            setting=lambda file: SETTING if file["allocation"]["trial"] == 5 else {"rule": "equal_weight", "days": 9},
            qualify=lambda files: {day: bm.Qualification(is_qualified=True) for day in files},
        )

    return sources


def test_a_month_against_the_ledger(month: Callable[..., bm.MonthSources], ledger: Path) -> None:
    """장부가 있으면 그달의 실전 묶음과 견주고, 열기만 했으면 처음이며, 읽을 수 없으면 모름이라 굳지 않는다. 폴더를 정하지 않으면
    실전이 없는 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """

    def count(**environ: object) -> bm.MonthReport:
        return bm.count_month(month(**environ), MONTH, today=AFTER)

    plain = count()
    assert plain.change is bm.BundleChange.FIRST
    assert count(LIVE_LEDGER_DIR=ledger).to_document() == plain.to_document()
    _enter(ledger, date(2027, 3, 2))
    assert count(LIVE_LEDGER_DIR=ledger).change is bm.BundleChange.POLICY
    plan = _plan(ledger, date(2027, 4, 1), TWO)
    assert count(LIVE_LEDGER_DIR=ledger).change is None
    with pytest.raises(bm.BundleMonthError, match="net_return"):
        bm.settle_month(month(LIVE_LEDGER_DIR=ledger), MONTH, at=AT)
    ll.enter_change(ledger, plan.number, at=_evening(date(2027, 4, 1)))
    assert count(LIVE_LEDGER_DIR=ledger).change is bm.BundleChange.POLICY
    (ledger / ll.HEAD_FILE_NAME).unlink()
    for folder in (ledger, ledger / "typo"):
        assert count(LIVE_LEDGER_DIR=folder).change is None
        with pytest.raises(bm.BundleMonthError, match="net_return"):
            bm.settle_month(month(LIVE_LEDGER_DIR=folder), MONTH, at=AT)
    assert bm.settle_month(month(), MONTH, at=AT)


def test_missing_the_ledger_variable_stops_the_command(ledger: Path, tmp_path: Path, capsys) -> None:
    """실전의 다른 폴더만 정하고 장부를 빠뜨리거나 상대 경로면 "실전 없음"으로 세지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account"), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays)}
    (tmp_path / "account").mkdir()

    def call(**given: str) -> int:
        given = {f"ROBOFRAMEWORK_{name}": value for name, value in given.items()}
        return main(["bundle", "status", "--month", MONTH], environ={**env, **given}, clock=lambda: AT)

    assert call() == 0 and call(LIVE_LEDGER_DIR=str(ledger), LIVE_TARGETS_DIR=str(tmp_path)) == 0
    for name in ("LIVE_TARGETS_DIR", "LIVE_POLICY_POINTER"):
        assert call(**{name: str(tmp_path)}) == 2 and "ROBOFRAMEWORK_LIVE_LEDGER_DIR" in capsys.readouterr().err
    assert call(LIVE_LEDGER_DIR="ledger") == 2


def test_the_targets_file_of_the_live_bundle(month: Callable[..., bm.MonthSources], ledger: Path, tmp_path: Path) -> None:
    """그달 실전 묶음과 같은 사본 가운데 가장 늦은 날의 것이다. 현금과 다른 묶음의 날, 다른 달은 지나친다. 없으면 None이고, 읽지 못하는
    사본이나 실전 계좌의 것이 아닌 사본은 앞날의 것으로 대신하지 않고 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _enter(ledger, date(2027, 3, 2))
    copies = tmp_path / "live-targets"
    copies.mkdir()
    sources = month(LIVE_LEDGER_DIR=ledger, LIVE_TARGETS_DIR=copies)

    def write(on: date, *, trial: int = 5, **changes: object) -> Path:
        path = copies / f"{on}.json"
        path.write_text(json.dumps({**_file(on, trial), "account": "live", **changes}))
        return path

    def found(folder: Path | None = copies) -> Path | None:
        return bundle_sources._live_targets(folder, sources, MONTH)

    def why(folder: Path | None = copies) -> str | None:
        with pytest.raises(bundle_sources._Unknown) as unknown:
            found(folder)
        return unknown.value.answer.reason

    write(date(2027, 4, 1))
    assert found() is None
    write(DAYS[2])
    asked = write(DAYS[5])
    write(DAYS[6], experiment_id=EXP2)
    write(DAYS[7], trial=8)
    write(DAYS[8], experiment_id=None, allocation=None, chosen_by="none")
    assert found() == asked
    # account가 None인 것은 칸을 비운 것이고, 칸이 아예 없는 모의의 옛 파일도 아래에서 본다.
    for changes in ({"account": "paper"}, {"account": None}, {"day": DAYS[8].isoformat()}, {"allocation": {}}):
        write(DAYS[9], **changes)
        assert why() == "unknown"
    for text in (json.dumps(_file(DAYS[9])), "{"):
        (copies / f"{DAYS[9]}.json").write_text(text)
        assert why() == "unknown"
    assert why(None) == "not_set"


def test_the_live_policy_is_found_on_the_live_side(tmp_path: Path) -> None:
    """실전 묶음의 다시 배운 정책은 실전의 폴더에서만 찾는다. 변수가 없거나 폴더가 지워졌으면 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    file = {"allocation": {"source": "deployed", "deployed": {"policy": "2027-02-0123456789ab"}}}
    live = tmp_path / "live-account"
    for pointer, reason in ((None, "not_set"), (live, "policy_gone")):
        with pytest.raises(bundle_sources._Unknown) as unknown:
            bundle_sources._policy_folder(pointer, "ROBOFRAMEWORK_LIVE_POLICY_POINTER", file)
        assert unknown.value.answer.reason == reason
    folder = live / "policies/2027-02-0123456789ab"
    folder.mkdir(parents=True)
    assert bundle_sources._policy_folder(live, "x", file) == folder



def test_strict_paper_pilot_is_distinct_from_the_legacy_month(ledger):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    day = date(2027, 2, 1)
    pilot = "d" * 64
    change = _plan(ledger, day, month=None, by="pilot", pilot=pilot)
    ll.enter_change(ledger, change.number, at=_evening(day))
    found = ll.read_ledger(ledger).current
    assert found is not None
    assert found.month is None and found.pilot == pilot and found.by == "pilot"
    with pytest.raises(ll.LiveLedgerError, match="no paper month"):
        _plan(ledger, date(2027, 2, 2), by="pilot", pilot=pilot)
