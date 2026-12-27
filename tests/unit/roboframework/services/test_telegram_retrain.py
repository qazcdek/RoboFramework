"""텔레그램 봇의 다시 학습 창구(Deploy.md 14.8): 알릴 일을 글로, 버튼을 요청 파일로.

알릴 일, 보고, 가리키는 파일은 다시 학습의 코드가 쓰는 함수로 만들고, 요청도 그 코드로 읽어 두 쪽의 약속이 맞는지 본다.
텔레그램에는 닿지 않는다(가짜 HTTP).

@doc: knowledge/semantic/design/Deploy.md#1485-시험
"""

import datetime as dt
import errno
import itertools
import json
import os
import shutil
import stat
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.agents import retrain_change
from roboframework.agents.files import write_json
from roboframework.agents.retrain_change import Changes, check_at
from roboframework.agents.retrain_judge import Report, write_report
from roboframework.agents.retrain_pointer import Pointer
from roboframework.agents.retrain_state import RetrainPlaces, tell_change, tell_later, tell_once, tell_untold
from roboframework.marketdata.http import HttpResponse
from roboframework.notify.telegram import TelegramBot
from roboframework.services import retrain_notices as notices
from roboframework.services import telegram_folder, telegram_retrain
from roboframework.services.cli import EXIT_BAD_SETTINGS, _run_telegram
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_agents import AgentsDesk
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_retrain import (
    NOT_WRITTEN,
    REPORT_WAIT,
    STALE,
    TAKEN,
    RetrainBotSettings,
    RetrainDesk,
    RetrainReceiver,
    find_trouble,
)
from roboframework.services.telegram_service import BotLoop

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2027, 3, 2, 18, 30, tzinfo=KST)
SLOT = "2027-03-02 evening"
OURS = 1001
OLD, USED, NEXT = "a" * 64, "b" * 64, "c" * 64
BLOCK, ROLLBACK = f"rt:n:2027-02:{NEXT[:16]}", f"rt:b:2027-01:{OLD[:16]}"


@pytest.fixture(autouse=True)
def _posted_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함 파일 이름의 시각을 시험의 `NOW`로 맞춘다(늦게 보낸 글의 줄이 붙지 않게)."""
    count = itertools.count()
    monkeypatch.setattr(telegram_folder, "time", SimpleNamespace(
        time_ns=lambda: int(NOW.timestamp()) * 10**9 + next(count)))


class World:
    """임시 다시 학습 폴더와 텔레그램 폴더, 가짜 HTTP로 만든 연결과 봇 고리. restart는 봇을 다시 켠다.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """

    def __init__(self, tmp_path: Path, *, is_auto: bool = True, agents: bool = False) -> None:
        self.root, self.base, self.now = tmp_path / "retrain", tmp_path, NOW
        self.is_auto, self.agents = is_auto, agents
        for name in ("retrain/requests", "telegram"):
            (tmp_path / name).mkdir(parents=True, exist_ok=True)
        self.places = RetrainPlaces(
            root=self.root, data_dir=tmp_path, journal_dir=tmp_path / "journal", allocation_dir=tmp_path,
            settings_file=tmp_path / "x", agents_dir=tmp_path / "agents", is_auto=is_auto)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.batches: list[list[dict[str, Any]]] = []
        self.refuse: int | None = None
        self.commands: list[str] = []
        self.restart()
        self.loop.step()  # 처음 받기는 밀린 것을 건너뛴다

    def restart(self) -> None:
        folder = TelegramFolder(self.base / "telegram")
        prefixes = ("ag", "rt") if self.agents else ("rt",)
        bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=folder.state_file, http=self._http,
                          call_interval=dt.timedelta(0), clock=lambda: self.now, max_rate_limit_retries=0,
                          button_prefixes=prefixes)
        # 한 고리의 시간 몫(0.5초)을 CPU 시간으로 잰다. 디스크나 컴퓨터가 바빠 몫을 넘기면 창구는 뜻대로 남은 버튼과 알릴 일을
        # 다음 고리로 넘기는데(14.8.6), 그러면 답과 글의 수를 보는 시험이 흔들린다.
        self.desk = RetrainDesk(RetrainBotSettings(self.root, self.is_auto), folder, bot, clock=lambda: self.now,
                                monotonic=time.process_time)
        self.child = AgentsDesk(folder.folder, lambda *_: (0, "{}"), threading.Event(), clock=lambda: self.now) \
            if self.agents else None
        self.folder = folder
        self.loop = BotLoop(RetrainReceiver(bot), folder, self._run, threading.Event(),
                            clock=lambda: self.now, agents=self.child, retrain=self.desk, monotonic=lambda: 0.0)

    def _run(self, *args: Any) -> CommandResult:
        self.commands.append(str(args))
        return CommandResult(0, "ok", "")

    def _http(self, request: Any) -> HttpResponse:
        method, payload = request.url.rsplit("/", 1)[1], json.loads(request.body)
        self.calls.append((method, payload))
        if method == "sendMessage" and self.refuse:
            return HttpResponse(status=self.refuse, body=b'{"ok": false, "error_code": 500, "description": "no"}')
        result: object = True
        if method == "getUpdates":
            result = self.batches.pop(0) if self.batches else []
        elif method == "sendMessage":
            result = {"message_id": len(self.calls), "chat": {"id": OURS}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    def turn(self, *events: dict[str, Any]) -> None:
        """받은 것을 다루고 새 알릴 일을 옮긴 뒤, 다음 고리에서 보낸다."""
        for batch in (list(events), []):
            self.batches.append(batch)
            self.loop.step()
            self.loop.retrain_round()

    def sent(self) -> list[dict[str, Any]]:
        return [payload for method, payload in self.calls if method == "sendMessage"]

    def answers(self) -> list[str]:
        return [payload.get("text", "") for method, payload in self.calls if method == "answerCallbackQuery"]

    def requests(self) -> dict[str, Any]:
        return {path.name: json.loads(path.read_text()) for path in (self.root / "requests").iterdir()}

    def engine(self) -> Changes:
        check = check_at(self.now)
        assert check is not None
        return Changes(self.places, check, holidays={2027: frozenset()}, now=lambda: self.now)


def press(data: str, update_id: int = 7, *, sender: int = OURS, kind: str = "private", is_bot: bool = False) -> dict[str, Any]:
    """텔레그램이 주는 버튼 누름 하나.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "data": data, "from": {"id": sender, "is_bot": is_bot},
        "message": {"message_id": 5, "date": 0, "chat": {"id": OURS, "type": kind}}}}


def pointed(places: RetrainPlaces, **changes: Any) -> Pointer:
    """지금 쓰는 모델(2027-01에 배움)과 앞 모델을 가리키는 파일을 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """
    old = Pointer(
        policy=f"base-{OLD[:12]}", fingerprint=OLD, test_id="t", setting_id="s", training_end="2026-11-30", month="2026-12",
        prediction={"attempt": 33, "experiment_id": "e", "settings_id": "s", "roll_start": "2026-10-01"}, stage="settled",
        changed_at=NOW.isoformat(), changed_by="register", used_from="2027-01-04", registered_from="2027-01-04",
        base=f"base-{OLD[:12]}")
    now = replace(old, policy=f"2027-01-{USED[:12]}", fingerprint=USED, month="2027-01", changed_by="add", previous=old)
    now = replace(now, **changes)
    write_json(places.live / "current.json", now.to_document())
    return now


def judged(places: RetrainPlaces, **changes: Any) -> Report:
    """2027-02의 판정: 후보가 이겨 더한다. 알릴 일을 먼저 적고 보고를 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """
    verdict = {"won": True, "reason": None, "days": 18, "traded_days": None, "first_return": 0.012, "second_return": 0.019,
               "difference": 0.007, "luck_width": 0.013}
    report = replace(Report(
        month="2027-02", stage="judged", slot=SLOT, at=NOW.isoformat(), used=USED, used_stage="settled", trial_count=3,
        action="add", next=NEXT, candidate=verdict,
        notes={"attempt": 33, "days_off": 2, "mean_difference": 0.051, "max_weight_gap": None, "flags": ["big_change"]},
    ), **changes)
    tell_once(places, f"judged:{report.month}:{report.slot}", report.action, NOW)
    write_report(places, report)
    return report


def keyboard(payload: dict[str, Any]) -> list[str]:
    """보낸 글의 버튼의 값들.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """
    rows = payload.get("reply_markup", {}).get("inline_keyboard", [])
    return [cell["callback_data"] for row in rows for cell in row]


def test_the_month_is_told_once_with_its_numbers_and_buttons(tmp_path: Path) -> None:
    """판정은 두 순수익, 차이, 우연의 폭, 견준 날과 두 버튼을 담아 한 번 가고, 봇을 다시 켜도 다시 가지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    pointed(world.places)
    judged(world.places)
    world.turn()
    (message,) = world.sent()
    text = message["text"].replace("\\", "")
    for part in ("2027-02", "새로 배운 모델을 더한다", "오늘 20:55", "새 모델 +1.9%, 이전 모델 +1.2%, 차이 +0.7%", "±1.3%",
                 "견준 날 18일", "매매하지 않은 날 2일", "비중이 많이 바뀐다", "시도 33번"):
        assert part in text
    assert keyboard(message) == [BLOCK, ROLLBACK]
    world.turn()
    world.restart()
    world.turn()
    assert len(world.sent()) == 1


@pytest.mark.parametrize(("more", "told", "untold"), [
    ({}, [], ["실제 수익", "순위 1위"]),
    ({"account_return": -0.0123, "account_from": "2027-01-29", "account_to": "2027-02-26", "top_attempt": 41},
     ["실제 수익(참고) -1.2% (2027-01-29부터 2027-02-26까지, 입출금은 뺌)", "1층은 시도 33번 (지금 순위 1위는 시도 41번)"], []),
    ({"account_return": 0.0, "account_from": "2027-01-29", "account_to": "2027-02-26", "top_attempt": 33},
     ["실제 수익(참고) +0.0%"], ["순위 1위", "어림"]),
    *(({"account_return": 0.01, "account_from": "2027-01-29", "account_to": "2027-02-26", "account_transferred": moved},
       ["2027-02-26까지, 입출금은 뺌)" + (". 그 사이 입출금이 있어 어림이다.\n" if moved is True else "\n")],
       [] if moved is True else ["어림"]) for moved in (True, False, None, "yes")),
    ({"account_return": None, "account_from": None, "account_to": None, "account_transferred": True},
     ["실제 수익(참고)은 알 수 없다"], ["어림"]),
    (dict.fromkeys(("account_return", "account_from", "account_to", "top_attempt")),
     ["실제 수익(참고)은 알 수 없다", "(순위 1위는 알 수 없음)"], []),
    ({"account_return": 10**400, "account_from": ["x"], "account_to": 3, "top_attempt": {"a": 1}},
     ["실제 수익(참고)은 알 수 없다", "(순위 1위는 알 수 없음)"], []),
])
def test_the_month_tells_the_account_and_the_top(tmp_path: Path, more: dict, told: list[str], untold: list[str]) -> None:
    """달의 알림에 계좌의 실제 수익과 순위 1위를 싣고, 모르면 모른다고 적는다. 칸이 없는 옛 보고의 글은 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    judged(world.places)
    path = world.root / "reports" / "2027-02.json"
    report = json.loads(path.read_text())
    report["notes"] |= more
    path.write_text(json.dumps(report))
    world.turn()
    text = world.sent()[0]["text"].replace("\\", "")
    assert "1층은 시도 33번" in text
    assert all(words in text for words in told) and not any(words in text for words in untold)


def test_the_candidate_refused_together_is_told() -> None:
    """후보와 쓰는 모델이 함께 거부된 까닭은 후보만 거부된 것과 다른 쉬운 말이다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    assert notices.reason_text("candidate_refused") == "후보와 쓰는 모델이 함께 거부된 날이 있음"
    assert notices.reason_text("only_candidate_refused") == "후보만 거부된 날이 있음"


def test_a_lost_answer_names_the_model_in_use(tmp_path: Path) -> None:
    """답이 빠졌을 수 있다는 글은 지금 쓰는 모델의 이름을 싣고, 모르면 모른다고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    notice = notices.Notice("untold_broken:2027-03-02", "broken", NOW)
    assert "지금 쓰는 모델은 알 수 없다" in notices.write_up(notice, world.root, is_auto=True)[0]
    now = pointed(world.places)
    assert f"지금 쓰는 모델은 {now.policy}({now.month}에 배운 것)다." in notices.write_up(notice, world.root, is_auto=True)[0]


def test_switched_off_says_it_would_have_changed(tmp_path: Path) -> None:
    """저절로 바꾸기가 꺼졌으면 바꿨을 것이라고만 적고 막기 버튼은 없다. 되돌리기는 있다. 그대로 두는 판정도 막을 것이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path, is_auto=False)
    pointed(world.places)
    judged(world.places)
    world.turn()
    (message,) = world.sent()
    assert "켜 두었다면 바꿨을 것" in message["text"] and "20:55" not in message["text"]
    assert keyboard(message) == [ROLLBACK]
    on = World(tmp_path / "on")
    pointed(on.places, previous=None)
    judged(on.places, action="keep")
    on.turn()
    assert keyboard(on.sent()[0]) == [] and "20:55" not in on.sent()[0]["text"]


def test_a_judgement_waits_for_its_report_but_is_not_lost(tmp_path: Path) -> None:
    """알릴 일만 있고 보고가 아직이면 잠깐 기다리고, 끝내 없으면 수익 없이라도 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    tell_once(world.places, f"judged:2027-02:{SLOT}", "add", NOW)
    world.turn()
    assert world.sent() == []
    world.now = NOW + REPORT_WAIT
    world.turn()
    assert "수익은 싣지 못한다" in world.sent()[0]["text"]


def test_a_cut_between_the_outbox_and_the_mark_repeats_rather_than_loses(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함에 둔 뒤 표시하기 앞에 꺼지면 다시 켠 뒤 한 번 더 가고, 두기 앞에 꺼지면 그때 간다. 표시를 적지 못하는 동안에는
    더 옮기지 않고, 적을 수 있게 되면 이어서 한 번씩만 간다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    tell_once(world.places, "error:2027-02-01", "error:ValueError", NOW - dt.timedelta(days=29))
    world.turn()  # 오래된 줄뿐이라 표시만 적는다
    for number in range(3):
        tell_once(world.places, f"error:2027-03-0{number + 1}", "error:ValueError", NOW)
    real = RetrainDesk._write_told

    def full(desk: RetrainDesk) -> None:
        desk._is_written = False
        raise OSError("no space")

    monkeypatch.setattr(RetrainDesk, "_write_told", full)
    world.turn()
    world.turn()
    assert len(world.sent()) == 1
    monkeypatch.setattr(RetrainDesk, "_write_told", real)
    world.restart()
    world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert len(texts) == 4 and texts[0] == texts[1] and len(set(texts)) == 3


def test_a_notice_that_could_not_be_sent_goes_later(tmp_path: Path) -> None:
    """보내다 실패하면 보낼 함에 남아, 봇을 다시 켠 뒤에 버튼과 함께 간다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    pointed(world.places)
    judged(world.places)
    world.refuse = 500
    world.turn()
    world.refuse = None
    before = len(world.sent())
    world.restart()
    world.turn()
    assert before >= 1 and len(world.sent()) == before + 1 and keyboard(world.sent()[-1]) == [BLOCK, ROLLBACK]


def test_the_first_start_skips_only_what_is_old(tmp_path: Path) -> None:
    """처음 켤 때 이레보다 오래된 알릴 일은 보내지 않고, 표시가 깨졌을 때도 같다. 깨진 줄과 쓰다 만 줄은 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    tell_once(world.places, "skipped:2027-01", "disk", NOW - dt.timedelta(days=8))
    tell_once(world.places, "skipped:2027-02", "disk", NOW - dt.timedelta(days=6))
    with (world.root / "notices.jsonl").open("a") as stream:
        stream.write('{"key": 3}\n[]\nnot json\n{"key": "half')
    world.turn()
    assert ["2027-02" in item["text"].replace("\\", "") for item in world.sent()] == [True, False]
    assert "읽지 못한 줄" in world.sent()[1]["text"]
    (tmp_path / "telegram" / "retrain" / "told.json").write_text("{")
    world.restart()
    world.turn()
    assert len(world.sent()) == 3


def test_an_answer_kept_aside_is_told_once(tmp_path: Path) -> None:
    """`notices.jsonl`이 깨져 옆에 둔 답도 가고, 고쳐진 뒤 옮겨 적혀도 다시 가지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    (world.root / "notices.jsonl").write_text("broken\n")
    tell_later(world.places, "request:tg-1", "stale", NOW)
    world.turn()
    (world.root / "notices.jsonl").write_text("")
    tell_untold(world.places, NOW)
    world.turn()
    assert not (world.root / "untold.jsonl").exists() and (world.root / "notices.jsonl").read_text()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert len(texts) == 2 and "지난 버튼" in texts[0]
    assert "읽지 못한 줄이 있다(notices.jsonl). 읽은 것은 모두 보내고 버튼도 그대로 듣는다." in texts[1]
    assert "다시 띄운다" not in texts[1] and "듣지 못한다" not in texts[1]


def test_the_same_gate_is_told_each_time_it_changes(tmp_path: Path) -> None:
    """관문은 닫힘, 풀림, 다시 닫힘마다 한 번씩 간다(같은 이름의 줄이라도 때가 다르다).

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    for hour, code in enumerate(("gate_missing", None, "gate_missing")):
        tell_change(world.places, "gate", code, NOW - dt.timedelta(hours=9 - hour))
    world.turn()
    assert ["닫혔다" in item["text"] for item in world.sent()] == [True, False, True]


@pytest.mark.parametrize(("key", "code", "part", "rows"), [
    (f"applied:2027-02:{SLOT}", "add", "새로 배운 모델로 바꿨다", 1),
    (f"held:2027-02:{SLOT}", "rollback", "켜 두었다면 바꿨을 것", 1),
    ("registered:register-1", "base-0123456789ab", "base-0123456789ab", 1),
    ("request:tg-1", "rolled_back:base-0123456789ab", "base-0123456789ab로 되돌렸다", 1),
    ("request:tg-1", "blocked", "이번에는 바꾸지 않는다", 0),
    ("request:tg-1", "stale", "지난 버튼", 0),
    ("request:tg-1", "broken", "읽을 수 없어", 0),
    (f"blocked:2027-02:{SLOT}", "add", "막았다", 0),
    (f"dropped:2027-02:{SLOT}", "gate_missing", "통과 표시가 없음", 0),
    ("waiting:2027-02:2027-03-02", "low_memory", "메모리가 모자람", 0),
    ("skipped:2027-02", "not_finished", "다 배우지 못함", 0),
    ("closed:2027-02", "check:changed", "검사를 지나지 못함(changed)", 0),
    ("registration", "settings_changed", "사람이 고쳐야", 0),
    ("registration_dropped:register-1", "rolled_back", "되돌리라고 했다", 0),
    ("registration_dropped:2027-03-02 evening", "broken", "읽을 수 없었다", 0),
    ("untold_broken:2027-03-02", "broken", "빠졌을 수 있다. 지금 쓰는 모델은", 0),
    ("shadow", "low_memory", "함께 굴리지 못하고 있다: 남은 메모리", 0),
    ("shadow", "refused", "명령이 거절됨. 매매는 그대로다", 0),
    ("shadow", "stale_quotes", "결정하는 날의 원주가를 아직 받지 못함", 0),
    ("shadow", "stale_new_kind", "있다: stale_new_kind.", 0),
    ("shadow", "ok", "다시 된다", 0),
    (f"blocked:2027-02:{SLOT}", "report_broken", "보고를 읽을 수 없었음", 0),
    ("pending", "test_missing", "아직 쓰지 못한다", 0),
    ("no_retrain_lock:2027-03-02", "no_retrain_lock", "잠금을 쥐지 못함", 0),
    ("holidays_unknown:2027-03-02", "holidays_unknown", "휴장일", 0),
    ("unit:retrain-evening:2027-03-02", "timeout", "시간 한도", 0),
    ("something_new:1", "what", "something_new:1: what", 0),
])
def test_every_notice_has_words(tmp_path: Path, key: str, code: str, part: str, rows: int) -> None:
    """알릴 일마다 사람의 말이 있고, 모르는 것도 이름 그대로 간다. 되돌리기 버튼은 바꿨다는 알림과 꺼져 있어 바꾸지 않은
    알림에 붙는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    pointed(World(tmp_path).places)
    text, found = notices.write_up(notices.Notice(key, code, NOW), tmp_path / "retrain", is_auto=True)
    assert part in text and len(found) == rows


def test_a_press_becomes_a_request_the_trusted_code_takes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """막기와 되돌리기가 요청 파일이 되고, 믿는 코드가 읽어 하고, 답이 글로 돌아온다. 요청 밖에는 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path)
    pointed(world.places)
    judged(world.places)
    world.turn()
    before = {path for path in world.root.rglob("*")}
    world.turn(press(BLOCK, 7))
    assert world.answers() == [TAKEN]
    assert world.requests() == {"tg-000000000007.json": {"action": "block", "month": "2027-02", "fingerprint": NEXT[:16]}}
    assert {path.name for path in set(world.root.rglob("*")) - before} == {"tg-000000000007.json"}
    world.now += dt.timedelta(hours=3)
    world.engine()._take_requests()
    assert world.requests() == {}
    world.turn(press(ROLLBACK, 8))
    written: list[Pointer] = []
    monkeypatch.setattr(retrain_change, "write_pointer", lambda places, pointer: written.append(pointer))
    world.engine()._take_requests()
    assert [item.fingerprint for item in written] == [OLD]
    world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert any("이번에는 바꾸지 않는다" in text for text in texts) and f"base-{OLD[:12]}로 되돌렸다" in texts[-1]


def test_a_repeated_press_is_one_request(tmp_path: Path) -> None:
    """같은 버튼을 거듭 누르거나 같은 누름이 다시 와도 요청은 하나다. 누른 때(파일의 고친 때)는 마지막 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path)
    pointed(world.places)
    world.turn(press(ROLLBACK, 7), press(ROLLBACK, 8))
    path = world.root / "requests" / "tg-000000000007.json"
    os.utime(path, (0, 0))
    world.turn(press(ROLLBACK, 9))
    assert list(world.requests()) == ["tg-000000000007.json"] and path.stat().st_mtime > 0


@pytest.mark.parametrize("event", [
    press(ROLLBACK, sender=2002), press(ROLLBACK, kind="group"), press(ROLLBACK, is_bot=True),
])
def test_a_stranger_is_ignored(tmp_path: Path, event: dict[str, Any]) -> None:
    """등록한 1:1 대화의 사용자가 아니면 요청도 답도 없다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path)
    pointed(world.places)
    world.turn(event)
    assert world.requests() == {} and world.answers() == []


def test_an_old_button_is_ignored(tmp_path: Path) -> None:
    """달이나 지문이 지금의 상태와 맞지 않거나 모양이 틀린 버튼은 요청이 되지 않고 지난 버튼이라고 답한다. 바뀐 뒤의 막기는
    아직 살아 있고, 그 뒤 모델이 또 바뀌면 지난 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path)
    pointed(world.places)
    judged(world.places)
    old = [f"rt:b:2026-12:{OLD[:16]}", f"rt:b:2027-01:{USED[:16]}", f"rt:n:2027-02:{OLD[:16]}", "rt:s:2027-02:" + NEXT[:16],
           "rt:", "rt:b:2027-01:../../x"]
    for number, data in enumerate(old):
        world.turn(press(data, 10 + number))
    assert world.requests() == {} and world.answers() == [STALE] * len(old)
    judged(world.places, stage="applied")
    pointed(world.places, fingerprint=NEXT, judged_month="2027-02")
    assert notices.is_stale(world.root, notices.Button("block", "2027-02", NEXT[:16])) is False
    pointed(world.places, fingerprint=OLD, judged_month="2027-02")
    assert notices.is_stale(world.root, notices.Button("block", "2027-02", NEXT[:16])) is True
    judged(world.places, stage="dropped")
    assert notices.is_stale(world.root, notices.Button("block", "2027-02", NEXT[:16])) is True
    # 상태를 읽지 못하면 봇이 버리지 않고 믿는 코드에 맡긴다.
    (world.root / "live" / "current.json").write_text("{")
    assert notices.is_stale(world.root, notices.Button("rollback", "2027-01", OLD[:16])) is False


def test_a_request_that_cannot_be_written_is_said(tmp_path: Path) -> None:
    """요청을 쓰지 못하면 받았다고 답하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path)
    pointed(world.places)
    os.chmod(world.root / "requests", 0o500)
    world.turn(press(ROLLBACK))
    os.chmod(world.root / "requests", 0o700)
    assert world.answers() == [NOT_WRITTEN]


def test_it_works_next_to_the_agents_desk(tmp_path: Path) -> None:
    """에이전트 창구를 함께 켜도 버튼이 섞이지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    world = World(tmp_path, agents=True)
    pointed(world.places)
    world.turn(press("ag:stop:2026-W53", 1), press(ROLLBACK, 2))
    assert list(world.requests()) == ["tg-000000000002.json"]
    assert world.child is not None and world.child._jobs.get_nowait() == ("button", "--data", "ag:stop:2026-W53")
    assert world.child._jobs.empty()


def test_a_broken_folder_does_not_stop_the_bot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """다시 학습 폴더를 읽지 못하거나 창구가 예외를 내도 고리는 돌고 매매의 알림은 간다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    (world.root / "notices.jsonl").symlink_to(tmp_path / "elsewhere")
    world.folder.post_text("매매의 알림")
    world.turn()
    monkeypatch.setattr(RetrainDesk, "post_new", lambda desk: 1 / 0)
    world.folder.post_text("둘째 알림")
    world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert [text for text in texts if "[다시 학습]" not in text] == ["매매의 알림", "둘째 알림"]
    assert sum("알릴 일을 읽지 못했다" in text for text in texts) == 1


def halt(update_id: int) -> dict[str, Any]:
    """텔레그램이 주는 긴급 정지 명령 하나.

    @doc: knowledge/semantic/design/Deploy.md#1485-시험
    """
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": int(NOW.timestamp()), "chat": {"id": OURS, "type": "private"},
        "from": {"id": OURS, "is_bot": False}, "text": "/halt test"}}


@pytest.mark.parametrize("broken", ["root_gone", "root_closed", "root_file", "requests_gone", "requests_closed",
                                    "requests_file", "disk_full", "write_fails"])
def test_the_halt_is_heard_whatever_the_folder_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    """도는 중에 폴더가 없어지거나 닫히거나 가득 차도 긴급 정지와 매매의 알림은 그대로고, 까닭은 다시 켜도 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    pointed(world.places)
    requests, target = world.root / "requests", world.root / "requests"
    if broken.startswith("root"):
        target = world.root
    if broken.endswith(("gone", "file")):
        shutil.rmtree(target)
    if broken.endswith("file"):
        target.write_text("")
    if broken.endswith("closed"):
        os.chmod(target, 0)
    if broken == "disk_full":
        real = os.statvfs(tmp_path)
        monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_bavail=0, f_files=real.f_files, f_favail=1))
    if broken in ("disk_full", "write_fails"):
        write = telegram_retrain._write_private

        def full(path: Path, content: dict[str, Any]) -> None:
            if path.parent == requests:
                raise OSError(errno.ENOSPC, "full")
            write(path, content)

        monkeypatch.setattr(telegram_retrain, "_write_private", full)
    for round_ in range(3):
        world.restart()
        world.folder.post_text(f"매매의 알림 {round_}")
        world.turn(press(ROLLBACK, 100 + 2 * round_), halt(101 + 2 * round_))
        world.turn()
    os.chmod(target, 0o700) if broken.endswith("closed") else None
    assert len(world.commands) == 3 and all("halt" in command for command in world.commands)
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert sum(text.startswith("매매의 알림") for text in texts) == 3
    assert sum(text.startswith("[다시 학습]") and "/halt" in text for text in texts) == 1
    assert any("가득 찼다" in text for text in texts) == (broken == "disk_full")
    assert TAKEN not in world.answers()
    if broken.endswith("gone"):
        assert not target.exists()  # 봇이 폴더를 만들지 않는다.


def _bad_action(world: World) -> None:
    write_json(world.root / "reports" / "2027-02.json", {
        "month": "2027-02", "next": NEXT, "action": ["add"], "stage": {"judged": 1}, "slot": SLOT})


def _nested(world: World) -> None:
    (world.root / "live" / "current.json").write_text("[" * 200_000)


def _odd_folders(world: World) -> None:
    for name in ("tg-000000000001.json", "tg-000000000090.json"):
        os.mkfifo(world.root / "requests" / name)
    (world.root / "requests" / "tg-000000000002.json").symlink_to(world.root / "pipe")
    os.mkfifo(world.root / "pipe")
    os.mkfifo(world.root / "notices.jsonl")


@pytest.mark.parametrize("spoil", [_bad_action, _nested, _odd_folders])
def test_odd_files_never_lose_the_halt(tmp_path: Path, spoil: Any) -> None:
    """같은 묶음의 긴급 정지는 보고, 가리키는 파일, 요청 폴더에 무엇이 있어도 실행되고 고리는 돈다. 파이프와 링크는 열지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    pointed(world.places)
    spoil(world)
    world.turn(press(BLOCK, 90), press(ROLLBACK, 91), halt(92))
    assert len(world.commands) == 1 and len(world.answers()) == 1
    if spoil is _odd_folders:
        assert stat.S_ISFIFO(os.lstat(world.root / "requests" / "tg-000000000001.json").st_mode)
        assert (world.root / "requests" / "tg-000000000002.json").is_symlink()
        asked = json.loads((world.root / "requests" / "tg-000000000091.json").read_text())
        assert asked["action"] == "rollback"


@pytest.mark.parametrize("name", ["take", "answer_presses", "show_notice", "post_new", "buttons"])
def test_no_failure_of_the_desk_leaves_its_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """창구의 어느 함수가 어떤 예외를 내도 고리는 끝나지 않고, 긴급 정지와 매매의 알림은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    pointed(world.places)

    def broken(*args: Any) -> None:
        raise RuntimeError("any")

    monkeypatch.setattr(RetrainDesk, name, broken)
    world.folder.post_text("매매의 알림", offer="rollback")
    world.turn(press(ROLLBACK, 90), halt(91))
    assert len(world.commands) == 1
    assert any("매매의 알림" in item["text"] for item in world.sent())


@pytest.mark.parametrize("junk", ["many", "braces", "one_line", "quoted"])
def test_a_flood_does_not_hold_the_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, junk: str) -> None:
    """새 알릴 일 3,000줄이나 16MB의 쓰레기가 있어도 한 고리는 2초 안에 끝나고, 매매의 알림이 밀리지 않으며, 뒤의 것은 이어서 간다.

    바쁜 디스크에 흔들리지 않게 CPU 시간으로 재고, 거기에 보이지 않는 기다림은 디스크에 내리는 수와 잠으로 본다. 잠금이나 자식
    프로세스를 기다리는 늦음은 벽시계에서 디스크에 내린 시간을 뺀 값에 넉넉한 한도를 두어 본다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    syncs, sync = [], os.fsync

    def timed(number: int) -> None:
        began = time.monotonic()
        sync(number)
        syncs.append(time.monotonic() - began)

    monkeypatch.setattr(os, "fsync", timed)
    monkeypatch.setattr(time, "sleep", lambda seconds: pytest.fail("the loop slept"))
    good = "".join(json.dumps({"key": f"error:{number}", "code": "x", "at": NOW.isoformat()}) + "\n" for number in range(3000))
    size = 16 * 1024 * 1024
    text = {"many": good, "braces": "{\n" * (size // 2), "one_line": "{" * size + "\n", "quoted": '{"\n' * (size // 24)}[junk]
    if junk != "many":
        text += json.dumps({"key": "gate", "code": "disk", "at": NOW.isoformat()}) + "\n"
    (world.root / "notices.jsonl").write_text(text)
    slowest = 0.0
    for number in range(4):
        started, began = time.process_time(), time.monotonic()
        syncs.clear()
        world.turn(halt(100 + number))  # 고리 둘
        slowest = max(slowest, time.process_time() - started)
        assert time.monotonic() - began - sum(syncs) < 15
        assert len(syncs) <= 60  # 고리 둘에 알릴 일 열을 옮기면 마흔둘이다
        assert len(world.commands) == number + 1
        assert len(list(world.folder.outbox())) <= telegram_retrain.OUTBOX_ROOM
    assert slowest < 4  # 고리 하나에 2초
    if junk == "many":
        assert len(world.sent()) == 4 + 7 * telegram_retrain.POSTS_PER_ROUND
        return
    for _ in range(200):
        if any("디스크" in item["text"] for item in world.sent()):
            break
        world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert sum("남은 디스크가 모자람" in text for text in texts) == 1
    assert sum("읽지 못한 줄이 있다" in text for text in texts) == 1


def test_a_stuck_outbox_and_a_long_file_are_left_for_later(tmp_path: Path) -> None:
    """보내지 못하는 동안 보낼 함에 정한 수까지만 쌓이고, 읽기는 정한 때에 멈췄다가 그 자리에서 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    world.refuse = 500
    line = json.dumps({"key": "error:1", "code": "x", "at": NOW.isoformat()})
    lines = [line.replace("error:1", f"error:{number}") + "\n" for number in range(5000)]
    (world.root / "notices.jsonl").write_text("".join(lines))
    for _ in range(5):
        world.turn()
    assert len(list(world.folder.outbox())) == telegram_retrain.OUTBOX_ROOM
    ticks = itertools.count()
    reader = notices.NoticeReader(world.root, monotonic=lambda: float(next(ticks)))
    first = reader.read(2.0)
    assert 0 < len(first) < 5000
    assert [notice.key for notice in [*first, *reader.read(10**9)]] == [f"error:{number}" for number in range(5000)]


def test_one_odd_notice_does_not_stop_the_next(tmp_path: Path) -> None:
    """글로 만들 수 없는 알릴 일도 이름만이라도 가고, 읽지 못한 줄은 사람이 알며, 뒤의 것이 막히지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    judged(world.places)
    report = json.loads((world.root / "reports" / "2027-02.json").read_text())
    for name in ("trial", "candidate"):
        report[name] = {"won": True, "days": 10**400, **dict.fromkeys(
            ("second_return", "first_return", "difference", "luck_width"), 10**400)}
    (world.root / "reports" / "2027-02.json").write_text(json.dumps(report))
    with (world.root / "notices.jsonl").open("ab") as stream:
        stream.write(b'{"key": "gate", "code": 1' + b"0" * 400 + b', "at": "x"}\n{"key": "\xff\xfe"}\n')
        stream.write(json.dumps({"key": "gate\ud800", "code": "disk", "at": NOW.isoformat()}).encode() + b"\n")
        later = (NOW + dt.timedelta(seconds=1)).isoformat()
        stream.write(json.dumps({"key": "error:2027-03-02", "code": "error:ValueError", "at": later}).encode() + b"\n")
    world.now = NOW + dt.timedelta(minutes=5)
    for _ in range(3):
        world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert any("2027-02 모의 계좌의 판정" in text for text in texts)
    assert any("살핌에서 탈이 났다" in text for text in texts)
    assert sum("읽지 못한 줄이 있다(notices.jsonl)" in text for text in texts) == 1


def test_a_notice_that_cannot_be_written_up_goes_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """글 만들기가 어떤 예외를 내도 받은 이름이 가고 다음 알릴 일이 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world = World(tmp_path)
    real = notices.write_up

    def odd(notice: notices.Notice, *args: Any, **options: Any) -> Any:
        if notice.key == "strange:1":
            raise OverflowError
        return real(notice, *args, **options)

    monkeypatch.setattr(notices, "write_up", odd)
    tell_once(world.places, "strange:1", "why", NOW)
    tell_once(world.places, "error:2027-03-02", "error:ValueError", NOW)
    world.turn()
    texts = [item["text"].replace("\\", "") for item in world.sent()]
    assert len(texts) == 2 and "strange:1: why" in texts[0] and "살핌에서 탈이 났다" in texts[1]


def test_a_mended_folder_works_again_and_old_notices_stay_old(tmp_path: Path) -> None:
    """빈 폴더로 떴다가 고쳐지면 저절로 다시 쓴다. 이레보다 오래된 줄은 그때도 보내지 않는다. 같은 탈은 하루 뒤에만 다시 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    requests = world.root / "requests"
    requests.rmdir()
    world.turn()
    requests.mkdir()
    tell_once(world.places, "no_retrain_lock:old", "no_retrain_lock", NOW - dt.timedelta(days=8))
    tell_once(world.places, "no_retrain_lock:new", "no_retrain_lock", NOW)
    pointed(world.places)
    world.turn(press(ROLLBACK, 50))
    assert len(world.requests()) == 1 and world.answers() == [TAKEN]
    assert len(world.sent()) == 2
    shutil.rmtree(requests)
    world.turn()
    assert len(world.sent()) == 2
    requests.mkdir()
    world.turn()
    requests.rmdir()
    world.now = NOW + dt.timedelta(days=2)
    world.turn()
    assert len(world.sent()) == 3


# 봇은 Linux 컨테이너에서만 돈다. Mac의 파일 시스템은 지운 폴더의 링크 수를 0으로 내지 않는다.
@pytest.mark.skipif(sys.platform != "linux", reason="지운 폴더의 링크 수가 0인 것은 Linux에서만이다")
def test_a_folder_removed_under_the_mount_is_a_trouble(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """붙인 뒤 호스트에서 지운 폴더(링크 수가 0)는 보여도 쓸 수 없는 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    world = World(tmp_path)
    assert find_trouble(world.root) is None
    held = os.open(world.root / "requests", os.O_RDONLY)
    (world.root / "requests").rmdir()
    (world.root / "requests").mkdir()  # 컨테이너에서는 지운 폴더의 자리가 그대로 보인다
    monkeypatch.setattr(telegram_retrain.os, "lstat", lambda path, real=os.stat, **options: real(
        held if str(path).endswith("requests") else path, **options))
    assert "requests/" in str(find_trouble(world.root))
    os.close(held)


def test_the_morning_refusal_gets_the_button(tmp_path: Path) -> None:
    """`offer`가 있는 글에는 되돌리기 버튼과 그 뜻이 붙는다. 돌아갈 모델이 없으면 글만 간다. 창구를 끈 봇은 글 그대로 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
    """
    world = World(tmp_path)
    pointed(world.places)
    world.folder.post_text("목표를 만들지 못해", offer="rollback")
    world.turn()
    pointed(world.places, previous=None)
    world.folder.post_text("목표를 만들지 못해", offer="rollback")
    world.turn()
    first, second = world.sent()
    assert keyboard(first) == [ROLLBACK] and f"base-{OLD[:12]}" in first["text"].replace("\\", "")
    assert second["text"] == "목표를 만들지 못해" and keyboard(second) == []
    world.loop._retrain = None
    world.folder.post_text("목표를 만들지 못해", offer="rollback")
    world.loop.step()
    assert world.sent()[-1] == second


def test_settings_are_checked_before_the_bot_runs(tmp_path: Path) -> None:
    """켜지 않으면 None이고 값의 모양이 틀리면 까닭을 말한다. 폴더가 없는 것은 봇을 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1481-켜기와-붙이는-폴더
    """
    root = tmp_path / "retrain"
    on = {"ROBOFRAMEWORK_TELEGRAM_RETRAIN": "on", "ROBOFRAMEWORK_RETRAIN_DIR": str(root)}
    for value in ("", "off"):
        assert RetrainBotSettings.from_env({**on, "ROBOFRAMEWORK_TELEGRAM_RETRAIN": value}) is None
    for wrong in ("", "retrain"):
        with pytest.raises(ValueError, match="RETRAIN_DIR"):
            RetrainBotSettings.from_env({**on, "ROBOFRAMEWORK_RETRAIN_DIR": wrong})
    assert RetrainBotSettings.from_env(on) == RetrainBotSettings(root, False)
    assert RetrainBotSettings.from_env({**on, "ROBOFRAMEWORK_RETRAIN_SWAP": "auto"}) == RetrainBotSettings(root, True)
    for name in ("ROBOFRAMEWORK_TELEGRAM_RETRAIN", "ROBOFRAMEWORK_RETRAIN_SWAP"):
        with pytest.raises(ValueError, match=name):
            RetrainBotSettings.from_env({**on, name: "maybe"})


@pytest.mark.parametrize("value", ["", "off", "on"])
def test_the_connection_hears_the_buttons_only_when_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """`run telegram`은 켰을 때만 연결에 앞말 `rt`를 준다. 변수가 비면 창구의 모듈을 가져오지 않고 부르는 인자가 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1481-켜기와-붙이는-폴더
    """
    given: list[dict[str, Any]] = []

    def from_env(**options: Any) -> None:
        given.append(options)
        raise ValueError("stop here")

    monkeypatch.setattr(TelegramBot, "from_env", from_env)
    monkeypatch.delitem(sys.modules, "roboframework.services.telegram_retrain")
    (tmp_path / "retrain" / "requests").mkdir(parents=True)
    (tmp_path / "telegram").mkdir()
    environ = {"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram"), "ROBOFRAMEWORK_TELEGRAM_RETRAIN": value,
               "ROBOFRAMEWORK_RETRAIN_DIR": str(tmp_path / "retrain")}
    assert _run_telegram(None, environ, threading.Event()) == EXIT_BAD_SETTINGS  # type: ignore[arg-type]
    base = {"state_path", "environ", "lookup", "max_rate_limit_retries"}
    assert set(given[0]) == base | ({"button_prefixes"} if value == "on" else set())
    assert given[0].get("button_prefixes", ("rt",)) == ("rt",)
    assert ("roboframework.services.telegram_retrain" in sys.modules) == bool(value)


def test_wrong_settings_turn_off_only_the_desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """창구의 설정이 틀려도 봇은 창구를 끈 것처럼 뜨고, 까닭은 거듭 켜도 한 번만 보낼 함에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#1486-폴더의-탈이-봇을-막지-않게
    """
    given: list[dict[str, Any]] = []

    def from_env(**options: Any) -> None:
        given.append(options)
        raise ValueError("stop here")

    monkeypatch.setattr(TelegramBot, "from_env", from_env)
    (tmp_path / "telegram").mkdir()
    environ = {"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram"), "ROBOFRAMEWORK_TELEGRAM_RETRAIN": "on",
               "ROBOFRAMEWORK_RETRAIN_DIR": "retrain"}
    for _ in range(2):
        _run_telegram(None, environ, threading.Event())  # type: ignore[arg-type]
    assert len(given) == 2 and all("button_prefixes" not in options for options in given)
    posted = [item.content for item in TelegramFolder(tmp_path / "telegram").outbox()]
    assert len(posted) == 1 and "ROBOFRAMEWORK_RETRAIN_DIR" in posted[0]["text"]
