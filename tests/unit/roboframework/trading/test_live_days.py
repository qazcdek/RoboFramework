"""기록에서 세는 허가의 조건: 시험 회차 세 날, 오늘의 자격, 승인해서 매매한 날. 모두 임시 폴더이고 증권사를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import pytest

from roboframework.services.trading import TradingDays, TradingDayState
from roboframework.trading import OrderJournal, live_commands, live_days
from roboframework.trading import bundle_month as bm
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_ledger import open_ledger, read_ledger
from roboframework.trading.live_permit import read_permit
from roboframework.trading.live_stop import LiveStop

from .test_bundle_month import EXP1, EXP2
from .test_live_buttons import qualified  # noqa: F401 - 픽스처다
from .test_live_change import NIGHT, _put, live  # noqa: F401 - 픽스처다
from .test_live_permit import desk  # noqa: F401 - 픽스처다

# 4월 6일은 지어낸 휴장일이다.
DAYS = (date(2027, 4, 1), date(2027, 4, 2), date(2027, 4, 5))


def _at(day: date, hour: int = 8, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC) - timedelta(hours=9)


def _listed(live, day: date, **changes: object) -> None:  # noqa: F811
    asked = {"request_id": f"live-trade-{day}-abcdef01", "sent_at": _at(day).isoformat(), "expires_at": _at(day, 9).isoformat()}
    given = {"approval": "expired", "order": {"status": "skipped", "detail": "expired"}, "confirmation": asked} | changes
    TradingDays(live.paths.folder, "live").write(TradingDayState(day=day, account="live", **given))


def _traded(live, day: date, *, status: str = "done", error: bool = False, decisions=(True,), release: object = 1, **changes: object) -> None:  # noqa: F811
    done = {"status": "done", "exit_code": 0, "at": _at(day, 9, 5).isoformat()}
    _listed(live, day, **({"approval": "approved", "order": done} | changes))
    journal, run, at = OrderJournal(live.paths.folder), f"{day}-daily", _at(day, 9, 1)
    journal.append("run_started", at=at, run=run, day=str(day), **({} if release is None else {"release": release}))
    for approved in decisions:
        journal.append("decision", at=at, run=run, approved=approved)
    if error:
        journal.append("error", at=at, run=run, error="after")
    if status:
        journal.append("run_finished", at=at, run=run, status=status, placed=len(decisions))


def test_three_listed_days_are_the_trial(live) -> None:  # noqa: F811
    """목록을 보내고 물은 거래일 셋이면 지난다. 둘이면 모자라고, 그날 어떻게 답했는지는 보지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    assert "0일" in live_days.trial_problem(live.env, NIGHT)
    for day in DAYS[:2]:
        _listed(live, day)
    assert "2일" in live_days.trial_problem(live.env, NIGHT)
    _listed(live, DAYS[2], approval=None, order=None)
    assert live_days.trial_problem(live.env, NIGHT) is None
    # 아직 오지 않은 날은 세지 않는다.
    assert "2일" in live_days.trial_problem(live.env, _at(DAYS[2], 7, 59))


def _asked(day: date, **changes: object) -> dict[str, object]:
    return {"request_id": f"live-trade-{day}-abcdef01", "sent_at": _at(day).isoformat()} | changes


NOT_LISTED: dict[str, Callable] = {
    "holiday": lambda live: _listed(live, date(2027, 4, 6)),
    "preview failed": lambda live: _listed(live, DAYS[2], confirmation={"status": "failed", "detail": "x"}),
    "failed after asking": lambda live: _listed(live, DAYS[2], confirmation=_asked(DAYS[2], status="failed")),
    "not asked": lambda live: _listed(live, DAYS[2], confirmation=None),
    "paper name": lambda live: _listed(live, DAYS[2], confirmation=_asked(DAYS[2], request_id="trade-2027-04-05")),
    "another day": lambda live: _listed(live, DAYS[2], confirmation=_asked(DAYS[1])),
    "sent on another day": lambda live: _listed(live, DAYS[2], confirmation=_asked(DAYS[2], sent_at=_at(DAYS[1]).isoformat())),
    "no time": lambda live: _listed(live, DAYS[2], confirmation={"request_id": f"live-trade-{DAYS[2]}-abcdef01"}),
    "no zone": lambda live: _listed(live, DAYS[2], confirmation=_asked(DAYS[2], sent_at="2027-04-05T08:00:00")),
    "broken": lambda live: (live.paths.service_days_dir / f"{DAYS[2]}.json").write_text("{", encoding="utf-8"),
    "paper day": lambda live: TradingDays(live.paths.folder).write(TradingDayState(day=DAYS[2], confirmation=_asked(DAYS[2]))),
    "copied name": lambda live: (live.paths.service_days_dir / f"{DAYS[2]}.json").write_bytes(
        (live.paths.service_days_dir / f"{DAYS[1]}.json").read_bytes()
    ),
}


@pytest.mark.parametrize("name", list(NOT_LISTED))
def test_a_day_without_a_list_is_not_a_trial(live, name: str) -> None:  # noqa: F811
    """시험 회차가 끝까지 가지 않았거나, 모의의 것이거나, 읽을 수 없는 날은 세지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    for day in DAYS[:2]:
        _listed(live, day)
    NOT_LISTED[name](live)
    told = live_days.trial_problem(live.env, NIGHT + timedelta(days=3))
    assert told is not None and "2일" in told
    assert ("읽을 수 없어" in told) is (name in ("broken", "paper day", "copied name"))


def test_unknown_records_are_no_trial(live) -> None:  # noqa: F811
    """달력, 계좌 폴더, 주문 기록을 읽지 못하거나 모의의 폴더면 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    for day in DAYS:
        _listed(live, day)
    assert live_days.trial_problem(live.env, NIGHT) is None
    for name in ("ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_MARKET_HOLIDAYS"):
        assert "알 수 없다" in live_days.trial_problem({**live.env, name: ""}, NIGHT)
    live.holidays.write_text("{", encoding="utf-8")
    assert "알 수 없다" in live_days.trial_problem(live.env, NIGHT)
    good = live.paths.journal_file.read_bytes()
    for content in (good + b"{", good.replace(b'"live"', b'"paper"')):
        live.paths.journal_file.write_bytes(content)
        for problem in (live_days.trial_problem, live_days.approved_problem):
            assert "알 수 없다" in problem(live.env, NIGHT)
        assert "알 수 없다" in live_days.release_problem(live.env, NIGHT, 1)


def test_the_approved_days_are_counted(live, monkeypatch) -> None:  # noqa: F811
    """승인하고 탈 없이 끝난 날만 센다. 정한 수가 없으면 몇 날이든 `run`이 아니고, 번호마다 따로 센다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    assert live_days.APPROVED_DAYS is None  # 사용자가 아직 정하지 않았다
    _traded(live, DAYS[0], release=1)
    _traded(live, DAYS[1], decisions=(), release=1)
    _traded(live, DAYS[2], decisions=(True, False), release=2, order={"status": "done", "exit_code": 3})
    assert live_days.approved_days(live.paths, live.env, NIGHT).releases == {DAYS[0]: 1, DAYS[1]: 1, DAYS[2]: 2}
    assert "정하지 않았다" in live_days.approved_problem(live.env, NIGHT)
    monkeypatch.setattr(live_days, "APPROVED_DAYS", 3)
    assert live_days.approved_problem(live.env, NIGHT) is None
    monkeypatch.setattr(live_days, "APPROVED_DAYS", 4)
    assert "3일" in live_days.approved_problem(live.env, NIGHT)
    assert [live_days.release_problem(live.env, NIGHT, number) is None for number in (1, 2)] == [False, False]
    assert "2일" in live_days.release_problem(live.env, NIGHT, 1)
    _traded(live, date(2027, 4, 7), release=1)
    assert live_days.release_problem(live.env, NIGHT + timedelta(days=2), 1) is None
    assert "2일" in live_days.release_problem(live.env, NIGHT, 1)  # 앞날은 세지 않는다


NOT_TRADED: dict[str, dict[str, object]] = {
    "not approved": {"approval": None},
    "rejected": {"approval": "rejected"},
    "expired": {"approval": "expired"},
    "error": {"error": True},
    "place failed": {"status": "place_failed"},
    "unfinished": {"status": ""},
    "all rejected": {"decisions": (False, False)},
    "exit 1": {"order": {"status": "done", "exit_code": 1}},
    "exit unknown": {"order": {"status": "done", "exit_code": None}},
    "never told": {"order": {"status": "started"}},
}


@pytest.mark.parametrize("name", list(NOT_TRADED))
def test_a_day_with_trouble_is_not_counted(live, name: str) -> None:  # noqa: F811
    """승인이 없거나, 탈이 났거나, 모두 거부된 날은 세지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    _traded(live, DAYS[0])
    _traded(live, DAYS[1], **NOT_TRADED[name])
    assert list(live_days.approved_days(live.paths, live.env, NIGHT).releases) == [DAYS[0]]


@pytest.mark.parametrize("release", [None, True, "1", 1.0, 900_001])
def test_a_day_of_an_unknown_release_is_not_of_this_release(live, release: object) -> None:  # noqa: F811
    """번호가 없거나 정수가 아니면 지금의 번호로 매매한 날이 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    for day in DAYS:
        _traded(live, day, release=release)
    assert "0일" in live_days.release_problem(live.env, NIGHT, 1)


def test_a_cleared_trouble_starts_the_count_again(live) -> None:  # noqa: F811
    """사람이 잠금을 푼 뒤의 날만 센다. 잠겨 있거나 푼 기록을 읽을 수 없으면 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    for day in DAYS:
        _traded(live, day)
    LiveStop(live.paths).lock("x", "place_failed", "까닭", _at(DAYS[1], 10))
    with pytest.raises(LivePermitError, match="locked"):
        live_days.approved_days(live.paths, live.env, NIGHT)
    LiveStop(live.paths).clear("고침", _at(DAYS[1], 11))
    assert list(live_days.approved_days(live.paths, live.env, NIGHT).releases) == [DAYS[2]]
    good = live.paths.live_clears_file.read_text(encoding="utf-8")
    for wrong in (good + "{", good[:-1], good + "{}\n", good + '{"at": "2027-04-01"}\n'):
        live.paths.live_clears_file.write_text(wrong, encoding="utf-8")
        with pytest.raises(LivePermitError, match="live_clears"):
            live_days.approved_days(live.paths, live.env, NIGHT)


def test_after_leaving_the_count_starts_again(live, monkeypatch) -> None:  # noqa: F811
    """현금으로 물러난 뒤 다시 넣은 묶음의 첫날부터 처음부터 센다. 현금인 동안, 물러나는 중, 장부를 모를 때는 모름이다.

    @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
    """
    monkeypatch.setattr(live_days, "APPROVED_DAYS", 1)

    def answers() -> tuple[str | None, ...]:
        return live_days.trial_problem(live.env, NIGHT), live_days.approved_problem(live.env, NIGHT), live_days.release_problem(live.env, NIGHT, 1)

    for day in DAYS:
        _traded(live, day)
    assert answers() == (None, None, None)
    _put(live, EXP1, _at(date(2027, 3, 30), 20))
    _put(live, EXP2, _at(DAYS[0], 20))  # 묶음을 바꾼 것만으로는 다시 세지 않는다
    assert answers() == (None, None, None)
    request = live.ledger / "leave.request.json"
    request.write_text("{}", encoding="utf-8")
    assert all("물러나기가 끝나지 않았거나" in answer for answer in answers())
    request.unlink()
    assert live.leave(at=_at(DAYS[0], 21)) == 1  # 허가는 만들지 못해도 장부는 현금이다
    assert live.state()[1] == "cash" and all("현금이다" in answer for answer in answers())
    _put(live, EXP1, _at(DAYS[1], 20))
    trial, approved, released = answers()
    assert "1일이다" in trial and approved is None and "1일이다" in released
    assert list(live_days.approved_days(live.paths, live.env, NIGHT).releases) == [DAYS[2]]
    good = (live.ledger / "bundles.jsonl").read_bytes()
    (live.ledger / "bundles.jsonl").write_bytes(good[:-5])
    assert all("언제 물러났는지 모른다" in answer for answer in answers())
    (live.ledger / "bundles.jsonl").write_bytes(good)
    live.env.pop("ROBOFRAMEWORK_LIVE_LEDGER_DIR")
    assert all("알 수 없다" in answer for answer in answers())


def test_two_runs_of_a_day_are_unknown(live) -> None:  # noqa: F811
    """실전은 하루 한 회차다. 기록에 둘이면 무엇이 매매인지 모른다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    _traded(live, DAYS[0])
    OrderJournal(live.paths.folder).append("run_started", at=_at(DAYS[0], 10), run=f"{DAYS[0]}-other", day=str(DAYS[0]))
    with pytest.raises(LivePermitError, match="two runs"):
        live_days.approved_days(live.paths, live.env, NIGHT)


def test_the_bundle_is_judged_today(qualified, monkeypatch) -> None:  # noqa: F811
    """장부의 지금 묶음을 오늘의 판으로 본다. 처음 든 묶음에는 시도 33의 조건을 보지 않기로 한 답이 그대로 듣는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    env = qualified.live.env
    assert "목표가 아직 없어" in live_days.qualified_problem(env, NIGHT)
    qualified.copy("2027-04-02")
    qualified.asked.clear()
    assert live_days.qualified_problem(env, NIGHT) is None
    ((day, file),) = qualified.asked[0].items()
    assert day == NIGHT.date() and file["allocation"] == {"trial": 7, "fingerprint": None}
    qualified.answer = bm.Qualification(is_qualified=False, reasons=(bm.REPLACEMENT_REASON,))
    assert bm.REPLACEMENT_REASON in live_days.qualified_problem(env, NIGHT)
    monkeypatch.setattr(bm, "FIRST_NEEDS_REPLACEMENT", False)
    assert live_days.qualified_problem(env, NIGHT) is None
    qualified.answer = bm.Qualification(is_qualified=False, reasons=(bm.REPLACEMENT_REASON,), unknown=("portfolio:ledger",))
    assert live_days.qualified_problem(env, NIGHT)
    for answer in (bm.Qualification(is_qualified=False, reasons=("gone",)), bm.Qualification(is_qualified=None), None):
        qualified.answer = answer
        assert live_days.qualified_problem(env, NIGHT)


def test_a_later_bundle_needs_the_replacement(qualified, monkeypatch) -> None:  # noqa: F811
    """둘째로 든 묶음부터는 시도 33의 조건을 늘 본다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(bm, "FIRST_NEEDS_REPLACEMENT", False)
    _put(qualified.live, EXP2)
    qualified.made = read_ledger(qualified.live.ledger).current.bundle
    qualified.copy("2027-04-02")
    qualified.answer = bm.Qualification(is_qualified=False, reasons=(bm.REPLACEMENT_REASON,))
    assert bm.REPLACEMENT_REASON in live_days.qualified_problem(qualified.live.env, NIGHT)


@pytest.mark.parametrize("name", ["never", "cash", "cut", "pointer", "no pointer", "no folder"])
def test_an_unknown_ledger_is_not_qualified(qualified, name: str) -> None:  # noqa: F811
    """묶음이 없거나, 현금이거나, 장부와 가리키는 파일이 맞지 않으면 까닭이 있다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    live, env = qualified.live, dict(qualified.live.env)  # noqa: F811
    qualified.copy("2027-04-02")
    assert live_days.qualified_problem(env, NIGHT) is None
    book, pointer = live.ledger / "bundles.jsonl", live.pointer / "current.json"
    if name == "never":
        for file in live.ledger.iterdir():
            file.unlink()
        open_ledger(live.ledger, at=NIGHT)
    elif name == "cash":
        assert live.leave() == 1  # 현금은 되고 sell 허가는 아직 만들지 못한다
    elif name == "cut":
        book.write_bytes(book.read_bytes()[:-1])
    elif name == "pointer":
        document = json.loads(pointer.read_text(encoding="utf-8"))
        document["changed_at"] = "2027-04-04T00:00:00+00:00"
        pointer.write_text(json.dumps(document), encoding="utf-8")
    elif name == "no pointer":
        pointer.unlink()
    else:
        env.pop("ROBOFRAMEWORK_LIVE_LEDGER_DIR")
    assert live_days.qualified_problem(env, NIGHT)
    assert {"never": "든 묶음이 없다", "cash": "현금", "pointer": "지금 것이 아니다"}.get(name, "") in live_days.qualified_problem(env, NIGHT)


def _permit(live, level: str, *answers: str) -> int:  # noqa: F811
    words = ("--level", level, "--max-account-value", "3600000", "--until", "2027-04-30", "--image", "robo:1", "--reason", "다음")
    return live.run("permit", *words, answers=answers)


def test_the_three_conditions_reach_the_permit(qualified, monkeypatch, capsys) -> None:  # noqa: F811
    """연습을 지난 것으로 하면 세 조건이 모두 맞을 때만 `ask`와 `run`이 만들어진다. 하나라도 어긋나면 묻지도, 이미지를 띄우지도 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    live = qualified.live  # noqa: F811
    monkeypatch.setattr(live_commands, "NOT_BUILT", {})
    monkeypatch.setitem(live_commands._CONDITIONS, PermitLevel.ASK, live_commands._CONDITIONS[PermitLevel.ASK][1:])
    monkeypatch.setitem(live_commands._CONDITIONS, PermitLevel.RUN, live_commands._CONDITIONS[PermitLevel.RUN][1:])
    asks = ("5432", *("확인", "보았다") * 2)
    file, called = live.desk.folders["permits"], live.desk.called

    def level() -> PermitLevel:
        return read_permit(file, now=NIGHT).permit.level

    assert _permit(live, "ask") == 1 and level() is PermitLevel.READ
    qualified.copy("2027-04-02")
    for day in DAYS:
        _traded(live, day)
    qualified.answer = bm.Qualification(is_qualified=False, reasons=("gone",))
    assert _permit(live, "ask") == 1 and called == []
    qualified.answer = bm.Qualification(is_qualified=True)
    assert _permit(live, "ask", *asks) == 0 and level() is PermitLevel.ASK and called == ["robo:1"]
    called.clear()
    assert _permit(live, "run") == 1 and called == [] and "정하지 않았다" in capsys.readouterr().out
    monkeypatch.setattr(live_days, "APPROVED_DAYS", 3)
    monkeypatch.setattr(live_commands, "read_image_release", lambda image: called.append(image) or ("sha256:" + "b" * 64, 2))
    assert _permit(live, "run") == 1 and called == ["robo:1"] and "번호 2로" in capsys.readouterr().out
    called.clear()

    def broken(image: str) -> tuple[str, int]:
        raise LivePermitError("no image")

    monkeypatch.setattr(live_commands, "read_image_release", broken)
    assert _permit(live, "run") == 1 and level() is PermitLevel.ASK
    monkeypatch.setattr(live_commands, "read_image_release", lambda image: called.append(image) or ("sha256:" + "b" * 64, 1))
    assert _permit(live, "run", "5432", "확인", "보았다") == 0 and level() is PermitLevel.RUN and called == ["robo:1"]


@pytest.mark.parametrize(("state", "told"), [("on", "켜짐"), ("off", "꺼짐"), ("unset", "모름(")])
def test_a_permit_tells_the_halt_of_the_bot(live, state: str, told: str, tmp_path, monkeypatch, capsys) -> None:  # noqa: F811
    """호스트에서 쳐도 봇이 멈춘 자리를 보고, 묻기 앞과 끝에 말한다. 어디인지 모르면 모른다고 한다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(live_commands, "conditions", lambda *_: ())
    halts = tmp_path / "halts"
    halts.mkdir()
    live.env["ROBOFRAMEWORK_LIVE_HALT_DIR"] = "" if state == "unset" else str(halts)
    if state == "on":
        (halts / "HALT").touch()
    before: list[str] = []
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: before.append(capsys.readouterr().out) or live.desk.answers.pop(0))
    assert _permit(live, "sell", "5432", "확인", "모두 판다") == 0
    assert f"긴급 정지: {told}" in before[0] and f"긴급 정지: {told}" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["on", "off", "none", "broken", "no folder"])
def test_a_permit_tells_the_switch_first(live, state: str, monkeypatch, capsys) -> None:  # noqa: F811
    """묻기 앞과 끝에 스위치가 켜졌는지, 꺼졌는지, 모르는지 말한다. 켜져 있으면 언제 켰는지와 무엇이 이어서 도는지도 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    monkeypatch.setattr(live_commands, "conditions", lambda *_: ())
    file = live.paths.auto_trading_file
    if state == "none":
        file.unlink()
    elif state == "broken":
        file.write_text("{", encoding="utf-8")
    else:
        saved = {"enabled": state != "off", "changed_at": "2027-01-04T08:00:00+09:00", "changed_by": "command", "reason": "지난번"}
        file.write_text(json.dumps(saved), encoding="utf-8")
    if state == "no folder":
        live.env.pop("ROBOFRAMEWORK_TRADING_DIR")
    before: list[str] = []
    monkeypatch.setattr("roboframework.trading.terminal.ask", lambda question: before.append(capsys.readouterr().out) or live.desk.answers.pop(0))
    assert _permit(live, "sell", "5432", "확인", "모두 판다") == 0
    text = {"on": "켜짐(2027-01-04 08:00에 켬, 까닭: 지난번)", "off": "꺼짐", "none": "꺼짐", "broken": "모름(", "no folder": "모름("}[state]
    after = capsys.readouterr().out
    assert f"자동 투자 스위치: {text}" in before[0] and f"자동 투자 스위치: {text}" in after
    assert ("승인 없이 모두 팔고" in before[0]) is (state == "on")
