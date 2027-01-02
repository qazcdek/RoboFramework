"""실전의 묶음을 바꾸는 명령: 넣기, 되돌리기, 물러나기, 끝맺기. 모두 임시 폴더이고 증권사를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
@doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
"""

import dataclasses
import json
import os
import shutil
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings
from roboframework.broker import AccountMode, AccountSnapshot
from roboframework.experiments import live_pointer_change
from roboframework.experiments.live_pointer import read_live_pointer
from roboframework.trading import bundle_month as bm
from roboframework.trading import live_change, live_commands, live_ledger
from roboframework.trading.live_guard import PermitLevel
from roboframework.trading.live_permit import CONFIRMATIONS, account_check, record_account, write_permit
from roboframework.trading.records import encode_snapshot

from .test_bundle_month import APRIL, AT, DAYS, EXP1, EXP2, MONTH, _Account, _answer, _sources
from .test_live_permit import IMAGE, desk  # noqa: F401 - 픽스처다

# 서울의 2027년 4월 5일(월) 18:30, 6일 10:00, 6일 18:30.
NIGHT = datetime(2027, 4, 5, 9, 30, tzinfo=UTC)
NOON = datetime(2027, 4, 6, 1, 0, tzinfo=UTC)
NEXT = datetime(2027, 4, 6, 9, 30, tzinfo=UTC)
RULE = {"rule": "equal_weight", "values": {}}
STEPS = [(name, when) for name in ("plan_change", "write_live_pointer", "enter_change") for when in ("before", "after")]


@pytest.fixture
def live(desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:  # noqa: F811
    """받아들인 실전 계좌와 `read` 허가, 3월을 지켜 굳힌 모의 계좌. 1층과 3층의 짝을 보는 것만 가짜다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)
    paper = _Account(tmp_path / "paper")
    paper.paths.journal_file.unlink()
    paper.write("adopted", date(2027, 3, 1), snapshot={"mode": "paper"})
    settings_id = "5" * 64

    def fill(days: list[date], **changes: object) -> None:
        allocation = {"rule": "equal_weight", "trial": 7, "fingerprint": None, "roll_start": "2019-01-02", **changes}
        paper.fill(days, allocation=allocation, settings_id=settings_id)

    fill(DAYS)
    fill([day for day in APRIL if day <= date(2027, 4, 6)])
    asked = {"live": lambda month: None, "qualify": _answer(True), "setting": lambda file: RULE}
    bm.mark_fills_reviewed(_sources(paper, **asked), MONTH, at=AT)
    bm.settle_month(_sources(paper, **asked), MONTH, at=AT)
    monkeypatch.setattr(live_change, "month_sources", lambda paths, calendar, environ: _sources(paper, **asked))
    monkeypatch.setattr(
        live_change, "choose_policy", lambda *_, **__: SimpleNamespace(trial=7, setting=SimpleNamespace(id="e" * 64))
    )
    checked: list[str] = []
    monkeypatch.setattr(live_pointer_change, "choose_live", lambda *_, **__: (SimpleNamespace(experiment=None), None))
    monkeypatch.setattr(live_pointer_change, "require_eligible", lambda *_: checked.append("eligible"))
    env, folders = desk.world.env, {name: tmp_path / "live-records" / name for name in ("journal", "allocations", "one", "locked")}
    for folder in folders.values():
        folder.mkdir(parents=True)
    pointer = tmp_path / "live-account"
    pointer.mkdir(mode=0o700)
    settings = tmp_path / "research.json"
    settings.write_text(ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=Decimal(0), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0)),
        initial_cash=Decimal(100_000_000), calibrated_architectures=(),
    ).to_json(), encoding="utf-8")  # fmt: skip
    holidays = Path(env["ROBOFRAMEWORK_MARKET_HOLIDAYS"])
    holidays.write_text(json.dumps({"2027": ["2027-03-01", "2027-04-06"]}), encoding="utf-8")
    env |= {
        "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(pointer), "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(settings),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(folders["journal"]), "ROBOFRAMEWORK_ALLOCATION_DIR": str(folders["allocations"]),
        "ROBOFRAMEWORK_CONFIRMATION_DIR": str(folders["one"]), "ROBOFRAMEWORK_HOLDOUT_DIR": str(folders["locked"]),
    }  # fmt: skip
    paths, ledger = desk.world.paths, desk.folders["ledger"]
    check = account_check("98765432", desk.key)
    record_account(paths.account_file, check)
    empty = AccountSnapshot(mode=AccountMode.LIVE, balances=(), positions=(), open_orders=(), taken_at=NIGHT - timedelta(days=4))
    line = {"type": "adopted", "at": "2027-04-01T18:30:00+09:00", "snapshot": encode_snapshot(empty), "baseline_equity": "0"}
    paths.journal_file.write_text(json.dumps(line) + "\n", encoding="utf-8")

    def permit(level: PermitLevel = PermitLevel.READ, at: datetime = NIGHT - timedelta(hours=1)) -> None:
        confirmed = [{"name": name, "at": at.isoformat(), "note": "봄"} for name in CONFIRMATIONS[level]]
        write_permit(desk.folders["permits"], level=level, check=check, max_account_value=Decimal(3_600_000),
                     until=at.date() + timedelta(days=20), release=1, image=IMAGE, confirmed=confirmed, reason="시험", at=at)  # fmt: skip

    permit()

    def run(*words: str, at: datetime = NIGHT, answers: tuple[str, ...] = ()) -> int:
        desk.answers[:] = answers
        return desk.world.run("live", *words, now=at)

    def enter(at: datetime = NIGHT, month: str = MONTH) -> int:
        return run("enter", "--month", month, "--paper-trading-dir", str(paper.paths.folder), at=at)

    def leave(at: datetime = NIGHT, number: str = "5432") -> int:
        return run("leave", "--reason", "그만", at=at, answers=(number,))

    def state() -> tuple[object, ...]:
        """장부의 줄의 종류, 지금 묶음의 1층(현금이면 cash), 파일이 장부의 것인지. 모르면 unknown."""
        kinds = [json.loads(text)["type"] for text in (ledger / "bundles.jsonl").read_text(encoding="utf-8").splitlines()]
        try:
            current = live_ledger.read_ledger(ledger).current
        except live_ledger.LiveLedgerError:
            return kinds, "unknown", None
        if current is None:
            return kinds, None, None
        name = "cash" if current.bundle is None else current.bundle.experiment_id
        return kinds, name, current.is_pointer(json.loads((pointer / "current.json").read_text(encoding="utf-8")))

    return SimpleNamespace(run=run, enter=enter, leave=leave, state=state, permit=permit, paper=paper, fill=fill, asked=asked, env=env,
                           pointer=pointer, ledger=ledger, checked=checked, desk=desk, paths=paths, holidays=holidays)  # fmt: skip


def _put(live: SimpleNamespace, experiment: str, at: datetime = NIGHT) -> None:
    """`enter`를 거치지 않고 묶음 하나를 넣는다."""
    place = live_change.open_desk(live.env, lambda: at)
    records = live_change._records(live.env)
    file = {"attempt": 90, "experiment_id": experiment, "settings_id": "5" * 64,
            "allocation": {"rule": "equal_weight", "trial": 7, "roll_start": "2019-01-02"}}  # fmt: skip
    bundle = bm.Bundle(experiment_id=experiment, rule="equal_weight", trial=7, choices=('{"a":1}',), setting='{"rule":"equal_weight"}')
    live_change._change(place, bundle, live_change._pointer_from(file, records, at), by="command", month=MONTH, records=records)


def _cut(monkeypatch: pytest.MonkeyPatch, name: str, when: str) -> None:
    """이 걸음의 바로 앞이나 바로 뒤에서 죽는다. 한 번만이다."""
    real = getattr(live_change, name)

    def die(*args: object, **kwargs: object) -> None:
        monkeypatch.setattr(live_change, name, real)
        if when == "after":
            real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(live_change, name, die)


def test_a_met_month_enters_and_leaves(live, capsys) -> None:
    """지킨 달의 묶음이 들어가고, 되돌릴 앞이 없고, 물러나면 현금이다. 허가를 볼 수 없는 지금은 물러나기가 1로 끝나고 무엇이 남았는지 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    before = sorted(path for path in live.paper.paths.folder.rglob("*") if path.is_file())
    assert live.enter() == 0
    shown = capsys.readouterr().out
    assert "2027-04-07부터" in shown and "아직 막는 것: 오늘 주문할 수 있는 허가가 없다" in shown  # 6일은 쉬는 날이다
    assert live.state() == (["opened", "planned", "entered"], EXP1, True) and live.checked == ["eligible"]
    found = read_live_pointer(live.pointer)
    assert (found.prediction.attempt, found.prediction.full_history, found.rule.allocation_trial) == (90, True, 7)
    assert sorted(path for path in live.paper.paths.folder.rglob("*") if path.is_file()) == before
    assert live.run("rollback") == 1 and "live leave를 친다" in capsys.readouterr().out
    assert live.enter() == 1 and "이미 실전에 든 묶음" in capsys.readouterr().out
    # 자격을 잃고 허가가 없어도 물러난다.
    live.asked["qualify"] = _answer(False, "gone")
    (live.desk.folders["permits"] / "live-permit.json").unlink()
    assert live.leave() == 1
    shown = "".join(capsys.readouterr())
    assert "현금으로 바꿨다" in shown and "sell)는 만들지 못했다" in shown and "5432" not in shown
    assert live.state() == (["opened", "planned", "entered", "planned", "entered"], "cash", True)
    # 다시 쳐도 줄이 늘지 않는다. 물러난 것은 되돌리기로 다시 들어오지 않는다.
    assert live.leave(at=NOON) == 1 and len(live.state()[0]) == 5
    assert live.run("rollback") == 1
    assert live.run("repair") == 0 and "고칠 것이 없다" in capsys.readouterr().out


def test_a_left_bundle_enters_again_by_the_same_month(live, capsys) -> None:
    """물러난 뒤에는 다시 처음 묶음이라, 처음으로 센 같은 달을 근거로 다시 넣을 수 있다. 팔기만 하는 허가로는 안 되고 조건은 다시 본다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    assert live.enter() == 0 and live.leave() == 1 and live.state()[1:] == ("cash", True)
    live.permit(PermitLevel.SELL)
    capsys.readouterr()
    assert live.enter(at=NEXT) == 1 and "live permit을 먼저" in capsys.readouterr().out
    live.permit()
    live.asked["qualify"] = _answer(False, "gone")
    assert live.enter(at=NEXT) == 1 and "지금의 판으로" in capsys.readouterr().out
    assert live.state()[1:] == ("cash", True)
    live.asked["qualify"] = _answer(True)
    assert live.enter(at=NEXT) == 0 and live.state()[1:] == (EXP1, True)
    change = live_ledger.read_ledger(live.ledger).current
    assert (change.month, change.first_day) == (MONTH, date(2027, 4, 7))
    assert live.run("rollback", at=NEXT) == 1 and "앞이 현금이다" in capsys.readouterr().out


def test_selling_starts_after_the_ledger_is_cash(live, monkeypatch, capsys) -> None:
    """뒤 단계가 허가의 조건을 보게 되면 물러나기가 `sell` 허가까지 만든다. 값은 앞 허가의 것이고 네 자리는 한 번만 묻는다.

    @doc: knowledge/semantic/design/EngineLive.md#72-되돌리기와-물러나기
    """
    monkeypatch.setattr(live_commands, "conditions", lambda *_: ())
    _put(live, EXP1)
    answers = ("5432", "확인", "모두 판다")
    assert live.run("leave", "--reason", "그만", answers=answers) == 0 and live.desk.answers == []
    permit = json.loads((live.desk.folders["permits"] / "live-permit.json").read_text(encoding="utf-8"))
    assert (permit["level"], permit["max_account_value"], permit["until"]) == ("sell", "3600000", "2027-05-04")
    assert live.desk.called == [IMAGE] and live.state()[1:] == ("cash", True)
    # 앞 허가가 없으면 무엇을 달라는지 말한다. 주면 만든다.
    (live.desk.folders["permits"] / "live-permit.json").unlink()
    assert live.run("leave", "--reason", "그만", answers=answers) == 1 and "--image" in capsys.readouterr().out
    more = ("--image", "robo:2", "--max-account-value", "100", "--until", "2027-04-20")
    assert live.run("leave", "--reason", "그만", *more, answers=answers) == 0


def test_a_wrong_number_writes_nothing(live, capsys) -> None:
    """끝 네 자리가 틀리거나, 키가 다른 계좌의 것이거나, 까닭이 한 줄이 아니면 장부도 요청도 그대로다.

    @doc: knowledge/semantic/design/EngineLive.md#72-되돌리기와-물러나기
    """
    _put(live, EXP1)
    before = live.state()
    for at in (NIGHT, NOON):
        assert live.leave(at=at, number="1234") == 1
    assert live.run("leave", "--reason", "가\n나") == 1 and live.desk.asked[2:] == []
    live.paths.account_file.write_text(live.paths.account_file.read_text(encoding="utf-8").replace(
        account_check("98765432", live.desk.key), "f" * 64), encoding="utf-8")  # fmt: skip
    assert live.leave() == 1 and live.desk.asked[2:] == []
    live.env["ROBOFRAMEWORK_SECRETS_FILE"] = str(live.paths.account_file)
    assert live.leave() == 1 and live.desk.asked[2:] == []
    assert live.state() == before and sorted(os.listdir(live.ledger)) == ["bundles.head.json", "bundles.jsonl"]


@pytest.mark.parametrize(("name", "when"), STEPS)
@pytest.mark.parametrize("by", ["repair", "again"])
def test_an_entry_cut_anywhere_is_unknown_until_finished(live, monkeypatch, name: str, when: str, by: str) -> None:
    """넣다가 어디서 죽어도 줄과 파일이 어긋난 채 아는 것으로 보이지 않는다. repair가 파일을 보고 끝맺거나 그만둔다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _cut(monkeypatch, name, when)
    with pytest.raises(KeyboardInterrupt):
        live.enter()
    is_planned, is_whole = (name, when) != ("plan_change", "before"), (name, when) == ("enter_change", "after")
    is_placed = is_whole or name == "enter_change" or (name, when) == ("write_live_pointer", "after")
    assert live.state()[1] == (EXP1 if is_whole else "unknown" if is_planned else None)
    if by == "again":
        # 끊긴 채 다시 쳐도 넣지 않고 repair를 말한다.
        assert live.enter() == (1 if is_planned else 0)
    assert live.run("repair", at=NOON) == 0  # 낮에도 된다
    last = "entered" if is_placed or not is_planned else "cancelled"
    kinds, name, placed = live.state()
    if is_planned or by == "again":
        assert kinds == ["opened", "planned", last]
    assert (name, placed) == ((EXP1, True) if kinds[-1] == "entered" else (None, None))
    if name is None:
        assert live.enter(at=NEXT) == 0 and live.state()[1:] == (EXP1, True)


@pytest.mark.parametrize(("name", "when"), STEPS)
@pytest.mark.parametrize("by", ["repair", "leave", "next day"])
def test_a_leaving_cut_anywhere_only_goes_forward(live, monkeypatch, name: str, when: str, by: str) -> None:
    """물러나다 어디서 죽어도, 다시 치거나 repair를 하면 현금으로 끝난다. 날이 지나도 막히지 않고 앞 묶음으로 돌아가지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#72-되돌리기와-물러나기
    """
    _put(live, EXP1)
    _cut(monkeypatch, name, when)
    with pytest.raises(KeyboardInterrupt):
        live.leave()
    is_planned = (name, when) != ("plan_change", "before")
    assert live.state()[1] == ("unknown" if is_planned and (name, when) != ("enter_change", "after") else "cash" if is_planned else EXP1)
    assert live.run("rollback") == 1
    if by == "repair" and is_planned:
        assert live.run("repair") == 0
    else:
        live.leave(at=NIGHT if by == "leave" else NEXT)
    kinds, current, placed = live.state()
    assert (current, placed) == ("cash", True)
    # 앞 줄을 대신한 것 말고는 되풀이가 없다.
    assert kinds.count("entered") == 2 and "cancelled" not in kinds


@pytest.mark.parametrize(("name", "when"), STEPS)
def test_a_rollback_cut_anywhere(live, monkeypatch, name: str, when: str) -> None:
    """되돌리다 죽어도 repair 뒤에는 둘 가운데 하나이고 파일이 그것과 같다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    _put(live, EXP2)
    _cut(monkeypatch, name, when)
    with pytest.raises(KeyboardInterrupt):
        live.run("rollback")
    assert live.run("repair") == 0
    is_back = name == "enter_change" or (name, when) == ("write_live_pointer", "after")
    assert live.state()[1:] == (EXP1 if is_back else EXP2, True)


def test_a_rollback_goes_back_once(live, capsys) -> None:
    """바로 앞의 하나로만 돌아간다. 파일은 앞의 것에서 때와 줄의 해시만 새것이다. 남긴 파일이 없으면 하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    assert live.run("rollback") == 1  # 든 것이 없다
    _put(live, EXP1)
    first = read_live_pointer(live.pointer)
    _put(live, EXP2)
    kept = live.pointer / "previous"
    shutil.move(kept, live.pointer / "away")
    assert live.run("rollback") == 1
    kept.mkdir()
    assert live.run("rollback") == 1 and "남아 있지 않다" in capsys.readouterr().out
    kept.rmdir()
    shutil.move(live.pointer / "away", kept)
    assert live.run("rollback", at=NOON) == 1 and len(live.state()[0]) == 5
    assert live.run("rollback", at=NEXT) == 0
    found = read_live_pointer(live.pointer)
    assert dataclasses.replace(found, changed_at=first.changed_at, planned=first.planned) == first and found != first
    change = live_ledger.read_ledger(live.ledger).current
    assert (change.by, change.month, change.bundle.experiment_id) == ("rollback", MONTH, EXP1)
    assert live.run("rollback", at=NEXT) == 1 and "이미 되돌린" in capsys.readouterr().out
    # 앞이 현금이면 물러나기를 말한다.
    live.leave(at=NEXT)
    _put(live, EXP2, at=NEXT)
    assert live.run("rollback", at=NEXT) == 1 and "live leave" in capsys.readouterr().out


def test_a_pointer_that_cannot_be_changed(live, monkeypatch, capsys) -> None:
    """파일을 바꾸지 못하면 묶음은 그만두어 앞의 것이 남고, 현금은 끝맺지 않아 모름이다. 새 파일이 남았으면 묶음도 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    _put(live, EXP2)
    real = live_pointer_change.write_atomically

    def full(*_: object) -> None:
        raise OSError("disk is full")

    monkeypatch.setattr(live_pointer_change, "write_atomically", full)
    assert live.run("rollback") == 1 and "앞의 것이 그대로" in capsys.readouterr().out
    assert live.state()[0][-2:] == ["planned", "cancelled"] and live.state()[1:] == (EXP2, True)
    assert live.leave() == 1 and "live leave를 다시 친다" in capsys.readouterr().out
    assert live.state()[1] == "unknown" and live.run("repair") == 1 and live.state()[1] == "unknown"
    monkeypatch.setattr(live_pointer_change, "write_atomically", real)
    assert live.run("repair", at=NOON) == 1  # 현금을 넣을 수 있는 때가 아니다
    assert live.run("repair", at=NEXT) == 0 and live.state()[1:] == ("cash", True)

    # 바꾼 뒤에 실패하고 되돌리지도 못한 것.
    write = live_change.write_live_pointer
    monkeypatch.setattr(live_change, "write_live_pointer", lambda *args, **kwargs: (write(*args, **kwargs), full())[0])
    with pytest.raises(live_change.NotChanged, match="live repair"):
        _put(live, EXP1, at=NEXT)
    assert live.state()[1] == "unknown"
    assert live.run("repair", at=NEXT) == 0 and live.state()[1:] == (EXP1, True)


def test_a_pointer_that_cannot_be_opened_is_not_decided(live, monkeypatch) -> None:
    """파일이 있는데 열지 못하면 바뀌었는지 모르므로 끝맺지도 그만두지도 않는다. 깨진 파일은 넣으려던 것이 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _cut(monkeypatch, "enter_change", "before")
    with pytest.raises(KeyboardInterrupt):
        live.enter()
    file = live.pointer / "current.json"
    content = file.read_bytes()
    file.unlink()
    file.symlink_to(live.holidays)
    assert live.run("repair") == 1 and live.state()[1] == "unknown"
    file.unlink()
    file.write_bytes(content[:-5])
    assert live.run("repair") == 0 and live.state()[0][-1] == "cancelled"


def test_a_file_that_is_not_in_the_ledger_is_told(live, capsys) -> None:
    """끝맺은 뒤에 파일이 바뀌었으면 repair는 고치지 않고 1이다. 현금이면 물러나기를 다시 쳐서 맞출 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    old = (live.pointer / "current.json").read_bytes()
    live.leave()
    (live.pointer / "current.json").write_bytes(old)
    capsys.readouterr()
    assert live.run("repair") == 1 and "장부의 지금 것이 아니다" in capsys.readouterr().out
    assert live.state()[1:] == ("cash", False)
    live.leave()
    assert live.state()[1:] == ("cash", True)


def test_a_torn_line_is_repaired(live) -> None:
    """쓰다 끊긴 줄은 repair와 leave가 맞춘다. 깨진 장부는 고치지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    file = live.ledger / "bundles.jsonl"
    whole = file.read_bytes()
    for finish in (lambda: live.run("repair"), live.leave):
        with file.open("ab") as stream:
            stream.write(b'{"at"')
        with pytest.raises(live_ledger.LiveLedgerError):
            live_ledger.read_ledger(live.ledger)
        finish()
        assert live_ledger.read_ledger(live.ledger).pending is None
    assert file.read_bytes().startswith(whole) and live.state()[1] == "cash"
    file.write_bytes(file.read_bytes().replace(b"planned", b"plannex", 1))
    assert live.run("repair") == 1 and live.leave() == 1


def test_a_mended_ledger_says_what_is_held(live, capsys) -> None:
    """끊긴 줄을 버린 repair는 지금 든 것을 말하고, 묶음이면 물러나던 때의 할 일도 말한다. 버릴 것이 없으면 말하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    file = live.ledger / "bundles.jsonl"

    def mended() -> tuple[int, str]:
        with file.open("ab") as stream:
            stream.write(b'{"at"')
        capsys.readouterr()
        return live.run("repair"), capsys.readouterr().out

    code, shown = mended()
    assert code == 0 and "든 묶음은 없다" in shown and "live leave" not in shown
    _put(live, EXP1)
    code, shown = mended()
    assert code == 0 and "맞췄다" in shown and f"2027-04-07부터의 묶음(1층 {EXP1[:12]})" in shown
    assert "물러나던 중이었으면 live leave를 다시 친다" in shown
    assert live.run("repair") == 0 and "고칠 것이 없다" in (shown := capsys.readouterr().out) and "live leave" not in shown
    pointer = live.pointer / "current.json"
    content = pointer.read_bytes()
    pointer.unlink()
    code, shown = mended()
    assert code == 1 and "부터의 묶음(" in shown and "장부의 지금 것이 아니다" in shown
    pointer.symlink_to(live.holidays)
    code, shown = mended()
    assert code == 1 and "맞췄다" in shown and "열 수 없어" in shown
    pointer.unlink()
    pointer.write_bytes(content)
    live.leave()
    code, shown = mended()
    assert code == 0 and "든 것은 현금이다" in shown and "live leave" not in shown


@pytest.mark.parametrize("bad", ["link", "read", "write"])
def test_leaving_names_the_pointer_to_fix(live, capsys, bad: str) -> None:
    """가리키는 파일이 링크이거나 읽거나 쓸 수 없으면, 처음에도 다시 쳐도 그 파일을 먼저 고치라고 하고 /halt를 말한다. 고치면 물러난다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    if bad != "link" and os.geteuid() == 0:
        pytest.skip("root reads and writes everything")
    _put(live, EXP1)
    file = live.pointer / "current.json"
    content = file.read_bytes()
    if bad == "link":
        file.unlink()
        file.symlink_to(live.holidays)
    elif bad == "read":
        file.chmod(0)
    else:
        live.pointer.chmod(0o500)
    for _ in range(2):
        capsys.readouterr()
        code, shown = live.leave(), capsys.readouterr().out
        assert code == 1 and live.state()[1] == "unknown"
        assert f"({file})을 먼저 고치고" in shown and "live leave를 다시 친다" in shown and "/halt" in shown
    live.pointer.chmod(0o700)
    if bad == "link":
        file.unlink()
        file.write_bytes(content)
    file.chmod(0o600)
    assert live.leave() == 1 and live.state()[1:] == ("cash", True)


def test_leaving_cut_by_the_morning_says_when(live) -> None:
    """바꾸는 사이에 07:00이 되면 파일 탓이 아니므로 18:00 뒤에 다시 치라고 한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    times = iter([datetime(2027, 4, 5, 21, 59, 59, tzinfo=UTC)] * 2)
    place = dataclasses.replace(live_change.open_desk(live.env, lambda: NIGHT), clock=lambda: next(times, NOON))
    with pytest.raises(live_change.NotChanged, match="18:00 뒤에 live leave를 다시 친다"):
        live_change.leave(place, "그만")


def test_leaving_by_day_waits_for_the_evening(live, capsys) -> None:
    """07:00~18:00에는 요청만 남기고, 저녁에 실전 매매 서비스가 부르면 터미널 없이 현금으로 바꾼다. 요청이 있는 동안 다른 것을 넣지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    request = live.ledger / live_change.LEAVE_REQUEST_FILE
    assert live_change.finish_leave(live.env, lambda: NEXT) is False
    assert live.leave(at=NOON) == 1 and request.exists() and live.state()[1:] == (EXP1, True)
    assert "/halt" in capsys.readouterr().out
    with live.paths.journal_file.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "run_started", "at": "2027-04-06T09:00:00+09:00", "run": "2027-04-06-daily", "day": "2027-04-06"}) + "\n")
    assert live.leave(at=NOON) == 1 and "/halt" not in capsys.readouterr().out
    assert live.run("rollback", at=NEXT) == 1 and "요청" in capsys.readouterr().out
    assert live.enter(at=NEXT) == 1 and "요청" in capsys.readouterr().out
    with pytest.raises(live_change.NotChanged):
        live_change.finish_leave(live.env, lambda: NOON)
    assert request.exists()
    assert live_change.finish_leave(live.env, lambda: NEXT) is True
    assert live.state()[1:] == ("cash", True) and not request.exists()
    request.write_text("{}", encoding="utf-8")
    for mode in (0o600, 0o666):
        request.chmod(mode)
        with pytest.raises(live_change.NotChanged, match="live leave를 다시 친다"):
            live_change.finish_leave(live.env, lambda: NEXT)


def test_a_night_of_failed_leaving_writes_one_line(live, monkeypatch) -> None:
    """파일을 바꾸지 못하는 동안 30분마다 다시 해도 장부의 `planned`는 그 밤에 하나다. 다음 밤에는 새 줄이 그것을 대신하고, 고쳐지면 끝난다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    assert live.leave(at=NOON) == 1
    real = live_pointer_change.write_atomically

    def full(*_: object) -> None:
        raise OSError("disk is full")

    monkeypatch.setattr(live_pointer_change, "write_atomically", full)
    for night in (0, 1):
        for half in range(25):  # 18:30부터 다음 날 06:30까지
            at = NEXT + timedelta(days=night, minutes=30 * half)
            with pytest.raises(live_change.NotChanged, match="먼저 고치고"):
                live_change.finish_leave(live.env, lambda at=at: at)
        assert live.state()[0] == ["opened", "planned", "entered"] + ["planned"] * (night + 1) and live.state()[1] == "unknown"
    monkeypatch.setattr(live_pointer_change, "write_atomically", real)
    done = NEXT + timedelta(days=1, hours=12)
    assert live_change.finish_leave(live.env, lambda: done) is True
    assert live.state() == (["opened", "planned", "entered", "planned", "planned", "entered"], "cash", True)


@pytest.mark.parametrize("by_loop", [True, False])
def test_a_request_file_left_behind_has_its_own_error(live, monkeypatch, by_loop: bool) -> None:
    """현금으로 바꾸고 요청 파일만 지우지 못한 것은 전용 예외다. 다시 하면 줄을 늘리지 않고 파일만 지운다. 바꾸지 못한 것은 그 예외가 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)
    assert live.leave(at=NOON) == 1
    real, request = os.unlink, live.ledger / live_change.LEAVE_REQUEST_FILE

    def stuck(path, *args, **kwargs) -> None:
        if Path(path) == request:
            raise PermissionError("no")
        real(path, *args, **kwargs)

    def go() -> object:
        if by_loop:
            return live_change.finish_leave(live.env, lambda: NEXT)
        return live_change.leave(live_change.open_desk(live.env, lambda: NEXT), "그만")

    with monkeypatch.context() as patch:
        patch.setattr(live_change, "_put_pointer", lambda *_, **__: (_ for _ in ()).throw(live_change.NotChanged("x")))
        with pytest.raises(live_change.NotChanged) as told:
            go()
        assert type(told.value) is live_change.NotChanged
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", stuck)
        for _ in range(2):
            with pytest.raises(live_change.LeaveRequestLeft, match="^현금으로 바꿨지만 leave.request.json을 지우지 못했다"):
                go()
            assert live.state()[1:] == ("cash", True) and request.exists()
    lines = live.state()[0]
    go()
    assert live.state()[0] == lines and not request.exists()


def test_a_mended_ledger_is_told_even_when_the_ledger_fails(live, monkeypatch, capsys) -> None:
    """끊긴 줄을 맞춘 뒤 장부에 적지 못해도 맞춘 것을 함께 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _cut(monkeypatch, "enter_change", "before")
    with pytest.raises(KeyboardInterrupt):
        live.enter()
    with (live.ledger / "bundles.jsonl").open("ab") as stream:
        stream.write(b'{"at"')

    def full(*_: object, **__: object) -> None:
        raise live_ledger.LiveLedgerError("no space")

    monkeypatch.setattr(live_change, "enter_change", full)
    capsys.readouterr()
    assert live.run("repair") == 1
    shown = capsys.readouterr().out
    assert "쓰다 끊긴 줄을 맞췄다" in shown and "no space" in shown


def test_a_leave_request_that_cannot_be_written(live, monkeypatch, capsys) -> None:
    """낮에 요청을 남기지 못하면 저녁에 저절로 끝나지 않는다고 우리말로 말하고, 다시 칠 때와 /halt를 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _put(live, EXP1)

    def full(*_: object, **__: object) -> None:
        raise live_change.LivePermitError("leave.request.json cannot be written: OSError")

    monkeypatch.setattr(live_change, "write_own_file", full)
    capsys.readouterr()
    assert live.leave(at=NOON) == 1
    shown = "".join(capsys.readouterr())
    assert "요청을 남기지 못했다" in shown and "18:00 뒤에 live leave" in shown and "/halt" in shown
    assert live.state()[1:] == (EXP1, True)


def test_leaving_does_not_need_the_calendar(live, capsys) -> None:
    """휴장일을 몰라도 물러난다. 넣기와 되돌리기는 첫 거래일을 알아야 한다. 넣은 적이 없으면 물러날 것이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    before = live.state()
    assert live.leave() == 1 and live.state() == before
    assert live.leave(at=NOON) == 1 and not (live.ledger / live_change.LEAVE_REQUEST_FILE).exists()
    _put(live, EXP1)
    _put(live, EXP2)
    live.holidays.write_text("{}", encoding="utf-8")
    assert live.enter() == 1 and live.run("rollback") == 1 and live.state()[1:] == (EXP2, True)
    assert "첫 거래일을 알 수 없다" in capsys.readouterr().out
    live.env.pop("ROBOFRAMEWORK_MARKET_HOLIDAYS")
    live.leave()
    change = live_ledger.read_ledger(live.ledger).current
    assert change.bundle is None and change.first_day == date(2027, 4, 6)


def _no_permit(live) -> None:
    (live.desk.folders["permits"] / "live-permit.json").unlink()


def _is_adopted_as_paper(live) -> None:
    live.paths.journal_file.write_text(live.paths.journal_file.read_text(encoding="utf-8").replace('"live"', '"paper"'), encoding="utf-8")


def _short_length(live) -> None:
    allocation = {"rule": "equal_weight", "trial": 7, "fingerprint": None, "roll_start": "2019-01-02"}
    live.paper.targets(date(2027, 4, 5), allocation=allocation, full_history={"used": "tested"})


def _closed_bundle(live) -> None:
    sources = _sources(live.paper, **live.asked)
    bundle = bm.count_month(sources, MONTH, today=date(2027, 4, 5)).bundle
    bm.close_bundle(live.paper.paths, bundle, reason="declined", note=None, at=NIGHT)


@pytest.mark.parametrize(
    ("spoil", "told"),
    [
        (_no_permit, "허가"),
        (lambda live: live.permit(at=NIGHT - timedelta(days=60)), "허가"),
        (lambda live: live.permit(PermitLevel.SELL), "허가"),
        (_is_adopted_as_paper, "받아들이기"),
        (lambda live: live.asked.update(qualify=_answer(False, "gone")), "지금의 판으로"),
        (lambda live: live.asked.update(qualify=_answer(None)), "지금의 판으로"),
        (lambda live: live.asked.update(setting=lambda file: None), "묶음을 모른다"),
        (lambda live: live.asked.update(live=lambda month: 1 / 0), "바뀌는 층|다르다"),
        (lambda live: live.paper.targets(date(2027, 4, 5), experiment_id=EXP2), "묶음과 같지 않다"),
        (_short_length, "모든 날로"),
        (_closed_bundle, "결과가 closed다"),
        (lambda live: (live.paper.paths.service_targets_dir / "2027-04-05.json").unlink(), "묶음을 모른다"),
        (lambda live: live.fill([date(2027, 4, 5)], rule="grpo"), "같지 않다"),
        (lambda live: live.paper.write("adopted", date(2027, 2, 1), snapshot={"mode": "paper"}), None),
        (lambda live: live.env.pop("ROBOFRAMEWORK_JOURNAL_DIR"), "JOURNAL_DIR"),
        (lambda live: live.env.pop("ROBOFRAMEWORK_RESEARCH_SETTINGS"), "RESEARCH_SETTINGS"),
        (lambda live: live.env.pop("ROBOFRAMEWORK_HOLDOUT_DIR"), "HOLDOUT_DIR"),
    ],
)  # fmt: skip
def test_an_entry_sees_every_condition_again(live, capsys, spoil, told: str | None) -> None:
    """굳힌 달이 지켰음이어도, 지금 하나라도 어긋나거나 모르면 장부에 아무것도 적지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    if told is None:  # 받아들인 달부터 모두 굳혀야 한다
        live.paper.paths.journal_file.write_text(
            live.paper.paths.journal_file.read_text(encoding="utf-8").replace("2027-03-01T", "2027-02-01T"), encoding="utf-8"
        )
        told = "굳히지 않은 달이 있다(2027-02)"
    else:
        spoil(live)
    before = live.state()
    assert live.enter() == 1
    shown = capsys.readouterr().out
    assert any(text in shown for text in told.split("|")), shown
    assert live.state() == before and not (live.pointer / "current.json").exists()


def test_an_entry_only_at_its_time(live, capsys) -> None:
    """낮에는 거절하고, 달은 바로 앞 달이어야 하고, 모의의 폴더 자리에 실전의 것을 받지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    assert live.enter(at=NOON) == 1 and "07:00~18:00" in capsys.readouterr().out
    assert live.enter(month="2027-02") == 1 and "가장 최근에 끝난 달이 아니다" in capsys.readouterr().out
    assert live.enter(month="삼월") == 1
    for folder in (str(live.paths.folder), "paper", "/nowhere"):
        assert live.run("enter", "--month", MONTH, "--paper-trading-dir", folder) == 1
    assert live.state()[0] == ["opened"]
    _put(live, EXP2)
    capsys.readouterr()
    assert live.enter() == 1 and "바뀌는 층" in capsys.readouterr().out  # 굳힌 달은 처음 묶음으로 셌다


def test_only_a_plain_rule_enters(live, capsys, monkeypatch) -> None:
    """운용 시도의 생 강화학습 정책(`source=deployed` 없음)은 조건을 다 지켜도 이 명령으로 넣지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    file = {"allocation": {"rule": "grpo", "trial": 3}}
    bundle = bm.Bundle(experiment_id=EXP1, rule="grpo", trial=3, choices=("{}",), setting="{}")
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=file, bundle=bundle, problems=()))
    assert live.enter() == 1 and "equal_weight 규칙" in capsys.readouterr().out and live.state()[0] == ["opened"]


def _make_deployed_rl(tmp_path: Path) -> SimpleNamespace:
    """모의의 가리키는 파일(`retrain/live/`)과 그달 목표 파일, 정책 파일을 지어낸다."""
    from roboframework.experiments.allocation import AllocationSetting, PortfolioChoice
    from roboframework.experiments.live_allocation import policy_fingerprint
    from roboframework.experiments.policy_pointer import POLICIES_FOLDER, POINTER_FILE

    retrain = tmp_path / "retrain"
    name = f"2027-02-{'a' * 12}"
    policy_dir = retrain / "live" / POLICIES_FOLDER / name
    inner = policy_dir / "policy"
    inner.mkdir(parents=True)
    files = {"policy.json": b'{"rule":"grpo"}\n', "weights.safetensors": b"fake-weights"}
    for item, content in files.items():
        (inner / item).write_bytes(content)
    fingerprint = policy_fingerprint(files)
    setting = AllocationSetting(
        rule="grpo",
        values={"group_size": "2", "rounds": "3", "learning_rate": "0.01", "episode_days": "10", "validation_days": "5"},
        portfolios={"wide": PortfolioChoice(strategy="market_wide")},
        seed=7,
        rebalance_days=10,
    )
    settings_id, test_id, setting_id = "5" * 64, "b" * 64, setting.id
    training_end, roll_start = "2027-02-28", "2019-01-02"
    deploy_doc = {
        "format": "roboframework.deploy-policy", "format_version": 1,
        "policy": "policy", "seeds": [0],
        "setting": setting.to_document(),
        "based_on": {"test_id": test_id, "early_passed": True, "late_passed": True},
        "training": {"end": training_end},
        "source": {"allocation_trial": 3, "settings_id": settings_id,
                   "prediction": {"attempt": 33, "experiment_id": EXP1}},
    }  # fmt: skip
    (policy_dir / "deploy.json").write_text(json.dumps(deploy_doc), encoding="utf-8")
    shown = {
        "account": "paper", "policy": name, "month": "2027-02", "changed_at": "2027-03-01T18:10:00+09:00",
        "test_id": test_id, "setting_id": setting_id, "training_end": training_end,
    }
    (retrain / "live" / POINTER_FILE).write_text(
        json.dumps({"format": "roboframework.policy-pointer", "format_version": 1, "account": "paper",
                    "policy": name, "month": "2027-02", "changed_at": shown["changed_at"],
                    "prediction": {"attempt": 33, "experiment_id": EXP1, "settings_id": settings_id, "roll_start": roll_start},
                    "fingerprint": fingerprint, "test_id": test_id, "setting_id": setting_id, "training_end": training_end}),
        encoding="utf-8",
    )  # fmt: skip
    pointed = SimpleNamespace(
        attempt=33, experiment_id=EXP1, settings_id=settings_id, roll_start=date.fromisoformat(roll_start),
        trial=3, fingerprint=fingerprint, shown=shown, holdout_warm_start=False,
    )
    file = {
        "attempt": 33, "experiment_id": EXP1, "settings_id": settings_id,
        "allocation": {"rule": "grpo", "trial": 3, "fingerprint": fingerprint, "roll_start": roll_start,
                       "source": "deployed", "deployed": dict(shown)},
    }  # fmt: skip
    bundle = bm.Bundle(experiment_id=EXP1, rule="grpo", trial=3, choices=("{}",), setting="{}")
    return SimpleNamespace(retrain=retrain, policy_dir=policy_dir, name=name, files=files,
                           fingerprint=fingerprint, pointed=pointed, file=file, bundle=bundle, deploy_doc=deploy_doc)


def test_a_deployed_rl_policy_enters_from_the_paper_pointer(live, tmp_path: Path, monkeypatch) -> None:
    """모의의 가리키는 파일(`retrain/live/`)과 그달 목표 파일이 모두 맞으면 정책 폴더를 실전에 복사하고 `kind: policy`로 넣는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    from roboframework.experiments.live_pointer import POLICIES_FOLDER, PointerKind

    rl = _make_deployed_rl(tmp_path)
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=rl.file, bundle=rl.bundle, problems=()))
    monkeypatch.setattr(live_change, "read_policy_pointer", lambda *_, **__: rl.pointed)
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(rl.retrain)) == 0
    pointer = read_live_pointer(live.pointer)
    assert pointer.kind is PointerKind.POLICY and pointer.policy is not None and pointer.rule is None
    assert pointer.policy.name == rl.name and pointer.policy.fingerprint == rl.fingerprint
    assert pointer.policy.month == "2027-02" and pointer.policy.training_end == date(2027, 2, 28)
    assert pointer.prediction is not None and pointer.prediction.attempt == 33 and pointer.prediction.full_history is True
    copied = live.pointer / POLICIES_FOLDER / rl.name
    assert (copied / "deploy.json").is_file() and (copied / "policy" / "policy.json").read_bytes() == rl.files["policy.json"]
    assert (copied / "policy" / "weights.safetensors").read_bytes() == rl.files["weights.safetensors"]
    assert live.state()[0] == ["opened", "planned", "entered"] and live_ledger.read_ledger(live.ledger).current.bundle == rl.bundle


@pytest.mark.parametrize("marked", ["target", "pointer"])
def test_holdout_warm_start_is_refused_before_live_entry(live, tmp_path: Path, monkeypatch, capsys, marked: str) -> None:
    """모의 목표나 포인터의 홀드아웃 예열 표시로는 실전 정책 복사와 장부 쓰기가 시작되지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    from roboframework.experiments.live_pointer import POLICIES_FOLDER

    rl = _make_deployed_rl(tmp_path)
    if marked == "target":
        rl.file["allocation"]["holdout_warm_start"] = True
    else:
        rl.pointed.holdout_warm_start = True
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=rl.file, bundle=rl.bundle, problems=()))
    monkeypatch.setattr(live_change, "read_policy_pointer", lambda *_, **__: rl.pointed)
    before = live.state()
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(rl.retrain)) == 1
    assert "홀드아웃으로 예열한 모의" in capsys.readouterr().out
    assert live.state() == before and not (live.pointer / POLICIES_FOLDER).exists()


def test_a_deployed_rl_policy_uses_retrain_env_and_refuses_mismatches(live, tmp_path: Path, monkeypatch, capsys) -> None:
    """다시 학습 폴더가 없거나 링크이거나 목표 파일과 가리키는 파일이 어긋나면 실전을 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    from roboframework.experiments.live_pointer import POLICIES_FOLDER

    rl = _make_deployed_rl(tmp_path)
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=rl.file, bundle=rl.bundle, problems=()))
    monkeypatch.setattr(live_change, "read_policy_pointer", lambda *_, **__: rl.pointed)

    # 폴더 없음
    live.env.pop("ROBOFRAMEWORK_RETRAIN_DIR", None)
    assert live.enter() == 1 and "ROBOFRAMEWORK_RETRAIN_DIR" in capsys.readouterr().out
    # 상대 경로 / 링크 거절
    link = tmp_path / "retrain-link"
    link.symlink_to(rl.retrain)
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(link)) == 1
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", "retrain") == 1
    # 지문 불일치
    bad_file = {**rl.file, "allocation": {**rl.file["allocation"], "fingerprint": "0" * 64}}
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=bad_file, bundle=rl.bundle, problems=()))
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(rl.retrain)) == 1
    assert "지문" in capsys.readouterr().out
    # deployed.account != paper
    bad_account = {**rl.file, "allocation": {**rl.file["allocation"], "deployed": {**rl.file["allocation"]["deployed"], "account": "live"}}}
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=bad_account, bundle=rl.bundle, problems=()))
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(rl.retrain)) == 1
    assert "account" in capsys.readouterr().out
    # deployed 칸 불일치
    bad_month = {**rl.file, "allocation": {**rl.file["allocation"], "deployed": {**rl.file["allocation"]["deployed"], "month": "2027-01"}}}
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=bad_month, bundle=rl.bundle, problems=()))
    assert live.run("enter", "--month", MONTH, "--paper-trading-dir", str(live.paper.paths.folder), "--retrain-dir", str(rl.retrain)) == 1
    assert "month" in capsys.readouterr().out
    # 실전 정책 폴더에 다른 내용 존재
    monkeypatch.setattr(live_change, "check_entry", lambda *_, **__: bm.EntryCheck(file=rl.file, bundle=rl.bundle, problems=()))
    target = live.pointer / POLICIES_FOLDER / rl.name / "policy"
    target.mkdir(parents=True)
    (target.parent / "deploy.json").write_text(json.dumps(rl.deploy_doc), encoding="utf-8")
    (target / "policy.json").write_bytes(b'{"tampered":true}\n')
    (target / "weights.safetensors").write_bytes(b"other")
    live.env["ROBOFRAMEWORK_RETRAIN_DIR"] = str(rl.retrain)
    assert live.enter() == 1 and "다른 내용" in capsys.readouterr().out
    assert live.state()[0] == ["opened"]
    # 정리 후 환경 변수만으로 통과 + 원본 안 링크 거절
    shutil.rmtree(live.pointer / POLICIES_FOLDER / rl.name)
    (rl.policy_dir / "bad-link").symlink_to(rl.retrain)
    assert live.enter() == 1 and "링크" in capsys.readouterr().out and live.state()[0] == ["opened"]
    (rl.policy_dir / "bad-link").unlink()
    assert live.enter() == 0 and live.state()[0] == ["opened", "planned", "entered"]


COMMANDS = {
    "enter": ("enter", "--month", MONTH, "--paper-trading-dir", "/nowhere"), "rollback": ("rollback",), "repair": ("repair",),
    "leave": ("leave", "--reason", "그만"),
}  # fmt: skip


@pytest.mark.parametrize("command", COMMANDS)
def test_nothing_is_made_without_the_places(live, tmp_path: Path, command: str) -> None:
    """이름, 장부, 가리키는 파일의 폴더, 계좌 폴더 가운데 하나라도 없으면 묻지도 만들지도 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    empty, link = tmp_path / "empty", tmp_path / "link"
    empty.mkdir()
    link.symlink_to(live.pointer)
    before = sorted(tmp_path.rglob("*"))
    good = dict(live.env)
    for change in (
        {"ROBOFRAMEWORK_ACCOUNT": "paper"}, {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": ""}, {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(empty)},
        {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(tmp_path / "gone")}, {"ROBOFRAMEWORK_LIVE_LEDGER_DIR": "ledger"},
        {"ROBOFRAMEWORK_LIVE_POLICY_POINTER": ""}, {"ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(link)},
        {"ROBOFRAMEWORK_TRADING_DIR": ""}, {"ROBOFRAMEWORK_TRADING_DIR": str(empty)}, {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "gone")},
    ):  # fmt: skip
        live.env.clear()
        live.env.update(good | change)
        assert live.run(*COMMANDS[command]) == 1, change
    assert live.desk.asked == [] and sorted(tmp_path.rglob("*")) == before


def test_one_command_at_a_time(live, capsys) -> None:
    """다른 명령이 바꾸고 있으면 기다리지 않고 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    place = live_change.open_desk(live.env, lambda: NIGHT)
    with live_change._alone(place):
        assert live.enter() == 1 and live.run("rollback") == 1 and live.run("repair") == 1 and live.leave() == 1
    assert "다른 명령이" in capsys.readouterr().out and live.state()[0] == ["opened"]


def test_the_ledger_is_opened_once(live, tmp_path: Path, monkeypatch) -> None:
    """`live open`은 계좌 폴더가 없어도 되고, 두 번 열리지 않고, 이름과 폴더와 터미널은 있어야 한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    assert live.run("open") == 1
    new = tmp_path / "new"
    live.env["ROBOFRAMEWORK_LIVE_LEDGER_DIR"] = str(new)
    assert live.run("open") == 1 and not new.exists()
    new.mkdir(mode=0o700)
    live.env.pop("ROBOFRAMEWORK_TRADING_DIR")
    for name, value in (("ROBOFRAMEWORK_ACCOUNT", "paper"), ("ROBOFRAMEWORK_LIVE_LEDGER_DIR", "")):
        good = live.env[name]
        live.env[name] = value
        assert live.run("open") == 1 and not any(new.iterdir())
        live.env[name] = good
    with monkeypatch.context() as patch:
        patch.setattr("roboframework.trading.terminal.is_terminal", lambda: False)
        assert all(live.run(*words) == 1 for words in (("open",), *COMMANDS.values())) and not any(new.iterdir())
    assert live.run("open") == 0 and live_ledger.read_ledger(new).current is None


def test_a_strict_pilot_uses_the_existing_enter_command_and_preserves_the_read_permit(live, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading import paper_pilot

    pilot = "d" * 64
    permit = live.desk.folders["permits"] / "live-permit.json"
    before = permit.read_bytes()
    args = ("enter", "--pilot", pilot, "--paper-trading-dir", str(live.paper.paths.folder))
    assert live.run(*args) == 1
    assert live.state() == (["opened"], None, None)
    assert permit.read_bytes() == before
    seen = []

    def qualified(sources, calendar, identifier, current, *, today, last_day):
        assert sources.paths == live.paper.paths
        assert identifier == pilot and current is None
        seen.extend((today, last_day))
        target = {
            "attempt": 90, "experiment_id": EXP1, "settings_id": "5" * 64,
            "allocation": {"rule": "equal_weight", "trial": 7, "roll_start": "2019-01-02"},
        }
        return target, bm.read_bundle(target, sources)

    monkeypatch.setattr(paper_pilot, "check_strict_entry", qualified)
    assert live.run(*args) == 0
    assert len(seen) == 2 and permit.read_bytes() == before
    found = live_ledger.read_ledger(live.ledger).current
    assert found is not None and found.by == "pilot" and found.pilot == pilot and found.month is None
    assert live.state() == (["opened", "planned", "entered"], EXP1, True)


def test_soft_pilot_entry_binds_the_proof_without_changing_order_permit(live, monkeypatch):
    """완화 증거가 없으면 거절하고, 있으면 같은 증거와 모델만 장부에 기록한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    import hashlib
    from types import SimpleNamespace

    from roboframework.experiments.allocation import AllocationSetting
    from roboframework.experiments.live_pointer import LivePointer, PointerKind
    from roboframework.experiments.portfolio_choice import PortfolioChoice
    from roboframework.experiments.targets import ChosenPolicy, _rule_setting
    from roboframework.trading import paper_import, soft_live_evidence

    pilot, evidence_id, settings = "a" * 64, "b" * 64, "5" * 64
    permit = live.desk.folders["permits"] / "live-permit.json"
    before = permit.read_bytes()
    args = ("enter", "--soft-pilot", pilot, "--paper-trading-dir", str(live.paper.paths.folder))

    def unqualified(*args, **kwargs):
        raise ValueError("paper reconciliation is incomplete")

    monkeypatch.setattr(soft_live_evidence, "export_soft_live_evidence", unqualified)
    assert live.run(*args) == 1
    assert live.state() == (["opened"], None, None)
    assert permit.read_bytes() == before

    day = date(2026, 12, 1)
    copies = live.paper.paths.service_targets_dir
    copies.mkdir(parents=True, exist_ok=True)
    target = copies / f"{day}.json"
    allocation = AllocationSetting(rule="grpo", portfolios={"top": PortfolioChoice(strategy="cost_aware_top_equal")})
    policy = ChosenPolicy(trial=7, setting=allocation, learned_on={"experiment_id": EXP1})
    content = json.dumps({
        "account": "paper", "day": day.isoformat(), "attempt": 90, "experiment_id": EXP1, "chosen_by": "fixed",
        "settings_id": settings, "allocation": {
            "rule": "grpo", "trial": 7, "roll_start": "2019-01-02", "weights": {"top": "1"},
            "choices": allocation.choices(), "rule_setting": _rule_setting(policy),
        },
    }).encode()
    target.write_bytes(content)
    target.chmod(0o600)
    copies.chmod(0o700)
    evidence = SimpleNamespace(id=evidence_id, manifest={
        "candidate": {"prediction_attempt": 90, "prediction_experiment_id": EXP1, "settings_id": settings,
                      "trial": 7, "roll_start": "2019-01-02"},
        "sessions": [{"day": day.isoformat(), "target_sha256": hashlib.sha256(content).hexdigest()}],
    })
    monkeypatch.setattr(soft_live_evidence, "export_soft_live_evidence", lambda *args, **kwargs: evidence)
    monkeypatch.setattr(paper_import, "admitted_target", lambda *args: (target, hashlib.sha256(content).hexdigest()))
    seen = []
    real = live_change._records

    def records(environ):
        return real(environ) | {"settings": SimpleNamespace(id=settings)}

    def write(folder, pointer, **kwargs):
        seen.append(pointer)
        (folder / "current.json").write_text(json.dumps(pointer.to_document()))

    monkeypatch.setattr(live_change, "_records", records)
    monkeypatch.setattr(live_change, "write_live_pointer", write)
    assert live.run(*args) == 0
    assert permit.read_bytes() == before
    assert len(seen) == 1 and isinstance(seen[0], LivePointer)
    assert seen[0].kind is PointerKind.PILOT and seen[0].pilot.evidence_id == evidence_id
    current = live_ledger.read_ledger(live.ledger).current
    assert current is not None and current.pilot == pilot and current.is_pointer(seen[0].to_document())
