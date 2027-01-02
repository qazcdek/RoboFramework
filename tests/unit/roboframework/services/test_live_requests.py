"""실전의 단추(Deploy.md 14.12)와 그 요청의 처리(13.15), 실전과 함께 도는 달의 글(14.8.2)의 단위 테스트.

봇은 진짜 연결에 가짜 HTTP를 잇고, 처리는 진짜 장부와 엔진의 진짜 함수로 한다. 모두 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
"""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents.retrain_state import RetrainPlaces, tell_again, tell_change, tell_later
from roboframework.experiments.live_pointer import LivePointer, LivePolicy, LivePrediction
from roboframework.market import Market
from roboframework.marketdata.http import HttpResponse
from roboframework.notify.live import LIVE_HEAD
from roboframework.notify.telegram import TelegramBot
from roboframework.risk.cli import main as risk_main
from roboframework.services import agent_schedule, live_requests, retrain_notices, telegram_live_buttons, trading_live
from roboframework.services.commands import CommandResult
from roboframework.services.live_requests import LiveRequests
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_live import LiveDesk
from roboframework.services.telegram_live_buttons import LiveButton, LiveButtons, parse_live_button
from roboframework.services.telegram_retrain import RetrainBotSettings, RetrainDesk, RetrainReceiver
from roboframework.services.telegram_service import BotLoop
from roboframework.services.trading import TradingLoop, TradingServiceSettings
from roboframework.trading import live_buttons, live_change
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.live_buttons import LiveAnswer
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change, pointer_digest, read_ledger
from roboframework.trading.live_offer import OFFER_FILE, LiveOffer
from roboframework.trading.live_permit import record_account

KST = Market.KR.timezone
EVENING = datetime(2027, 3, 2, 18, 30, tzinfo=KST)
CHAT = 777
A, B, C = "a" * 64, "b" * 64, "c" * 64
NAMES = {A: f"2026-12-{A[:12]}", B: f"2027-01-{B[:12]}", C: f"2027-02-{C[:12]}"}
ENTER = f"rt:s:2027-02:{C[:16]}:l"


class World:
    """실전의 장부(A 다음에 B), 봇, 실전 매매 고리가 같은 폴더를 보는 하나.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.now, self.update, self.seconds = root, EVENING, 5, 0.0
        for name in ("telegram", "risk", "live-telegram", "live-halt", "account", "targets", "ledger", "pointer/previous",
                     "retrain/live/policies", "retrain/requests"):
            (root / name).mkdir(parents=True, mode=0o700)
        for name in ("retrain", "pointer"):  # 남이 쓸 수 있는 폴더의 제안은 엔진이 읽지 않는다
            (root / name).chmod(0o700)
        for name in NAMES.values():
            (root / "retrain/live/policies" / name).mkdir()
        (root / "risk" / "risk.toml").write_text('max_order_value = "1000000"\n')
        (root / "holidays.json").write_text(json.dumps({"2027": []}))
        self.paper, self.live = TelegramFolder(root / "telegram"), TelegramFolder(root / "live-telegram")
        self.paper.state_file.write_text('{"offset": 5, "confirmations": {}}')
        self.requests = root / "live-telegram" / "live_requests"
        self.environ = {
            "ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_TRADING_DIR": str(root / "account"),
            "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(root / "ledger"), "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(root / "pointer"),
            "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(root / "holidays.json"), "ROBOFRAMEWORK_RETRAIN_DIR": str(root / "retrain"),
        }
        record_account(AccountPaths(root / "account").account_file, "0" * 64)
        at = EVENING - timedelta(days=60)
        open_ledger(root / "ledger", at=at)
        for number, (print_, by) in enumerate(((A, "command"), (B, "button"))):
            day = at + timedelta(days=30 * number)
            pointer = LivePointer(
                changed_at=day,
                prediction=LivePrediction(attempt=33, experiment_id="e" * 64, settings_id="f" * 64,
                                          roll_start=date(2026, 10, 1), full_history=True),
                policy=LivePolicy(name=NAMES[print_], fingerprint=print_, test_id="1" * 64, setting_id="2" * 64,
                                  training_end=date(2026, 11, 30), month=NAMES[print_][:7]),
            )
            bundle = Bundle(experiment_id="e" * 64, rule="policy", trial=4, choices=("{}",), setting="{}")
            planned = plan_change(root / "ledger", bundle=bundle, first_day=day.date() + timedelta(days=1), by=by, at=day,
                                  pointer=pointer_digest(pointer.to_document()), month=f"2027-0{number + 1}")
            document = {**pointer.to_document(), "planned": planned.sha256}
            (root / ("pointer/previous/1.json" if number == 0 else "pointer/current.json")).write_text(json.dumps(document))
            enter_change(root / "ledger", planned.number, at=day)
        self.back = f"rt:b:2027-02:{read_ledger(root / 'ledger').entered[0].sha256[:16]}:l"
        self.changes: list[str] = []

        def write(folder: Path, new: LivePointer, **_: Any) -> None:
            """가리키는 파일의 쓰기. 시도 기록과 견주는 것은 엔진의 시험이 본다."""
            self.changes.append(new.policy.name if new.policy else "cash")
            (folder / "current.json").write_text(json.dumps(new.to_document()))

        monkeypatch.setattr(live_change, "write_live_pointer", write)
        monkeypatch.setattr(live_change, "_records", lambda environ: {})
        self.calls: list[tuple[str, dict]] = []
        self.batches: list[list[dict]] = []
        self.start()
        self.serve()

    def start(self, *, live: bool = True, retrain: bool = True) -> None:
        """봇을 (다시) 켠다."""
        bot = TelegramBot(
            token="123456:test-token-not-real", chat_id=CHAT, state_path=self.paper.state_file, call_interval=timedelta(0),
            http=self._http, clock=lambda: self.now, sleep=lambda seconds: None, max_rate_limit_retries=0, button_prefixes=("rt",),
        )
        desk = buttons = None
        if live:
            desk = LiveDesk.from_env({
                "ROBOFRAMEWORK_RISK_SETTINGS": str(self.root / "risk" / "risk.toml"),
                "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": str(self.root / "live-telegram"),
                "ROBOFRAMEWORK_LIVE_HALT_DIR": str(self.root / "live-halt")}, self.paper)
            assert desk is not None
            buttons = LiveButtons(desk, bot, retrain=self.root / "retrain" if retrain else None, clock=lambda: self.now,
                                  monotonic=time.process_time, takes_all=not retrain)
        self.buttons = buttons
        told = RetrainDesk(RetrainBotSettings(self.root / "retrain", True), self.paper, bot, clock=lambda: self.now,
                           monotonic=time.process_time, has_live=live) if retrain else None
        self.bot = BotLoop(RetrainReceiver(bot), self.paper, self._run, threading.Event(), clock=lambda: self.now,
                           monotonic=lambda: self.seconds, retrain=told, live=desk, live_buttons=buttons)

    def serve(self) -> None:
        """실전 매매 고리를 (다시) 켠다."""
        settings = TradingServiceSettings(
            trading_dir=self.root / "account", targets_dir=self.root / "targets", risk_settings=self.root / "risk" / "risk.toml",
            telegram_dir=self.root / "live-telegram", holidays_file=self.root / "holidays.json", approval_days=0, account="live",
        )
        self.loop = TradingLoop(settings, self._run, threading.Event(), clock=lambda: self.now, background=lambda work: work(),
                                environ=self.environ)
        assert self.loop._live_requests is not None
        self.watch: LiveRequests = self.loop._live_requests

    def _run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if module == "roboframework.risk":
            environ = {"ROBOFRAMEWORK_RISK_SETTINGS": str(self.root / "risk" / "risk.toml")}
            return CommandResult(risk_main(args, environ=environ, now=self.now), "ran\n", "")
        return CommandResult(1, "", "no")

    def _http(self, request: Any) -> HttpResponse:
        method = request.url.rsplit("/", 1)[1]
        self.calls.append((method, json.loads(request.body) if request.body else {}))
        result: object = True
        if method == "getUpdates":
            result = self.batches.pop(0) if self.batches else []
        elif method == "sendMessage":
            result = {"message_id": len(self.calls), "chat": {"id": CHAT}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    def turn(self, *updates: dict) -> None:
        """받은 것을 다루고, 다음 고리에서 새 글을 보낸다."""
        batch = []
        for update in updates:
            batch.append({"update_id": self.update, **update})
            self.update += 1
        for given in (batch, []):
            self.batches.append(given)
            self.bot.step()
            self.bot.live_buttons_round()
            self.bot.retrain_round()
        self.batches.append([])
        self.bot.step()

    def press(self, *pressed: str, sender: int = CHAT, kind: str = "private") -> str | None:
        """단추들을 한 묶음으로 누르고 뜬 짧은 알림을 준다."""
        before = len(self.calls)
        self.turn(*(press(data, sender=sender, kind=kind) for data in pressed))
        shown = [body["text"] for method, body in self.calls[before:] if method == "answerCallbackQuery" and body.get("text")]
        return shown[-1] if shown else None

    def confirm(self, data: str) -> str | None:
        """누르고 확인까지 누른다."""
        self.press(data)
        return self.press(f"{data}y")

    def texts(self) -> list[str]:
        return [re.sub(r"\\([^\\])", r"\1", body["text"]) for method, body in self.calls if method == "sendMessage"]

    def keyboards(self) -> list[list[tuple[str, str]]]:
        """보낸 글마다의 (단추의 글, 값)."""
        return [[(cell["text"], cell["callback_data"]) for row in body.get("reply_markup", {}).get("inline_keyboard", [])
                 for cell in row] for method, body in self.calls if method == "sendMessage"]

    def asked(self) -> dict[str, dict]:
        if not self.requests.is_dir():
            return {}
        return {path.stem: json.loads(path.read_text()) for path in sorted(self.requests.iterdir())}

    def outbox(self) -> list[dict]:
        """실전의 보낼 함에서 단추의 글만. 그 저녁의 매매의 알림은 뺀다."""
        found = [item.content or {} for item in self.live.outbox()]
        return [content for content in found if "단추" in content["text"] or "요청을 아직" in content["text"]]

    def offer(self, **changes: Any) -> None:
        values = {"month": "2027-02", "policy": NAMES[C], "fingerprint": C, "live_fingerprint": B,
                  "offered_at": self.now.isoformat(), "until": "2027-03-09", **changes}
        path = self.root / "retrain" / OFFER_FILE
        path.write_text(json.dumps(LiveOffer(**values).to_document()))
        path.chmod(0o600)

    def show_rollback(self) -> None:
        """서비스가 되돌리기 단추가 있는 글을 두고 봇이 보낸다."""
        assert self.watch.offer_rollback("[매매] 되돌릴 수 있어요.")
        self.turn()

    def ledger(self) -> tuple[int, str]:
        entered = read_ledger(self.root / "ledger").entered
        return len(entered), entered[-1].by


def press(data: str, *, sender: int = CHAT, kind: str = "private") -> dict:
    """텔레그램이 주는 단추 누름 하나.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    return {"callback_query": {"id": "cb", "data": data, "from": {"id": sender, "is_bot": False},
                               "message": {"message_id": 5, "date": 0, "chat": {"id": CHAT, "type": kind}}}}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """시험마다의 새 폴더들.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    return World(tmp_path, monkeypatch)


def _files(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


# ---- 봇의 단추


def test_an_offer_is_shown_once_and_asks_twice(world: World) -> None:
    """열린 제안은 실전의 글로 한 번 가고, 누르면 무엇이 무엇으로 바뀌는지 보이며 다시 묻고, 확인해야 요청이 생긴다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.offer()
    world.turn()
    world.start()
    world.turn()
    (card,), (keys,) = world.texts(), world.keyboards()
    assert card.startswith(LIVE_HEAD) and keys == [("실전에 넣기", ENTER)]
    assert NAMES[B] in card and NAMES[C] in card and "2027-03-09" in card
    assert world.press(ENTER) == telegram_live_buttons.ASKED and world.asked() == {}
    question, answers = world.texts()[-1], world.keyboards()[-1]
    assert question.startswith(LIVE_HEAD) and "모의" in question
    assert question.index(f"지금 실전: {NAMES[B]}") < question.index(f"바꿀 것: {NAMES[C]}")
    assert answers == [("네, 실전에 넣어요", f"{ENTER}y"), ("그만두기", f"{ENTER}n")]
    world.now += timedelta(minutes=9)
    number = world.update
    assert world.press(f"{ENTER}y") == telegram_live_buttons.TAKEN
    assert world.asked() == {f"tg-{number:012d}": {
        "action": "enter", "month": "2027-02", "fingerprint": C[:16], "asked_at": world.now.isoformat()}}
    assert "맡겼어요" in world.texts()[-1] and world.texts()[-1].startswith(LIVE_HEAD)
    assert all(len(data.encode()) <= 64 for keys in world.keyboards() for _, data in keys)
    assert not list((world.root / "retrain" / "requests").iterdir())  # 모의의 요청이 되지 않는다


def test_presses_that_change_nothing(world: World) -> None:
    """확인 없이 누른 네, 두 번 누름, 그만두기, 늦은 확인, 낯선 사람, 단체 대화, 옛 달, 모의의 꼴은 새 요청을 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    said = telegram_live_buttons
    assert world.press(ENTER) == said.STALE  # 보인 적이 없는 단추
    world.offer()
    world.turn()
    assert world.press(f"{ENTER}y") == said.LATE
    assert world.press(f"rt:s:2027-01:{C[:16]}:l") == said.STALE == world.press(f"rt:s:2027-02:{A[:16]}:l")
    for data in (ENTER[:-2], f"rt:b:2027-02:{A[:16]}", f"{ENTER}x"):  # 모의의 꼴과 틀린 꼴
        assert world.press(data) != said.TAKEN
    assert world.press(ENTER, sender=1) is None is world.press(ENTER, kind="group")
    count = len(world.texts())
    world.press(ENTER, ENTER)
    assert len(world.texts()) == count + 1  # 두 번 눌러도 한 번 묻는다
    assert world.press(f"{ENTER}n") == said.NOT_TAKEN
    assert world.press(f"{ENTER}y") == said.LATE
    world.press(ENTER)
    world.now += said.CONFIRM_KEEP + timedelta(seconds=1)
    assert world.press(f"{ENTER}y") == said.LATE
    assert world.asked() == {}
    world.press(ENTER)
    assert world.press(f"{ENTER}y", f"{ENTER}y") == said.WAITING
    assert world.press(ENTER) == said.WAITING and len(world.asked()) == 1
    next(world.requests.iterdir()).unlink()  # 서비스가 처리했다
    assert world.press(f"{ENTER}y") == said.LATE and world.asked() == {}  # 한 번 물은 것으로 두 번 맡기지 않는다


@pytest.mark.parametrize("change", [{"stage": "expired"}, {"until": "2027-03-01"}, {"month": "2027-03"}, None])
def test_an_offer_that_is_over_is_not_taken(world: World, change: dict | None) -> None:
    """물은 뒤 제안이 닫히거나 기한이 지나거나 바뀌거나 없어지면 확인해도 요청이 없다. 읽지 못하면 봇이 버리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.offer()
    world.turn()
    world.press(ENTER)
    path = world.root / "retrain" / OFFER_FILE
    path.unlink() if change is None else world.offer(**change)
    assert world.press(f"{ENTER}y") == telegram_live_buttons.STALE and world.asked() == {}
    path.write_text("{")
    # 달이 바뀐 새 제안은 그 글이 이미 가서 앞의 단추가 지난 것이 됐다.
    is_replaced = change == {"month": "2027-03"}
    assert world.press(f"{ENTER}y") == (telegram_live_buttons.STALE if is_replaced else telegram_live_buttons.TAKEN)


def test_a_paper_message_never_carries_a_live_button(world: World) -> None:
    """모의의 보낼 함의 글에는 실전의 단추가 붙지 않고, 실전의 글에는 모의의 단추가 붙지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    button = {"action": "enter", "month": "2027-02", "fingerprint": C[:16], "now": "가", "next": "나"}
    world.paper.post_text("모의의 글", buttons=[[["실전에 넣기", ENTER]]], live_button=button)
    world.live.post_text("실전의 글", buttons=[[["되돌리기", f"rt:b:2027-02:{A[:16]}"]]])
    for broken in ({**button, "action": ["enter"]}, {**button, "next": ""}, {**button, "month": 3}, "x"):
        world.live.post_text("틀린 단추", live_button=broken)  # type: ignore[arg-type]
    world.turn()
    assert len(world.texts()) == 6 and not any(world.keyboards())
    assert world.press(ENTER) == telegram_live_buttons.STALE


def test_only_the_last_shown_button_is_heard(world: World) -> None:
    """새 글이 가면 앞 글의 단추는 지난 단추다. 늦게 다시 보내는 앞의 글이나 늦은 확인 글에는 단추가 없다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.show_rollback()
    assert world.keyboards()[-1] == [("실전을 이전 모델로 되돌리기", world.back)]
    old = {"action": "rollback", "month": "2027-01", "fingerprint": "9" * 16, "now": "가", "next": "나"}
    path = world.live.post_text("앞의 글", live_button=old)
    os.replace(path, path.with_name("0" * 19 + "1-1-000000.json"))
    world.turn()
    assert world.keyboards()[-1] == [] and "뒤에 온 글이 있어" in world.texts()[-1]
    assert world.press(f"rt:b:2027-01:{'9' * 16}:l") == telegram_live_buttons.STALE
    assert world.press(world.back) == telegram_live_buttons.ASKED
    now = {"action": "rollback", "month": "2027-02", "fingerprint": world.back[13:29]}
    world.live.post_text("앞의 확인", live_button={**now, "asked_at": (world.now - timedelta(minutes=2)).isoformat()})
    world.turn()
    assert world.keyboards()[-1] == [] and "단추를 달지 않았어요" in world.texts()[-1]


def test_a_live_folder_out_of_reach_takes_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """요청의 폴더가 링크이거나 쓸 수 없으면 맡았다고 하지 않는다. 보인 것을 적지 못하면 글을 보내지 않고 뒤에 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    real = telegram_live_buttons._write_private
    monkeypatch.setattr(telegram_live_buttons, "_write_private", lambda *_: (_ for _ in ()).throw(OSError(28, "full")))
    world.offer()
    world.turn()
    world.turn()
    assert world.texts() == [] and len(world.outbox()) == 1  # 표시를 쓰지 못해도 글을 되풀이해 두지 않는다
    monkeypatch.setattr(telegram_live_buttons, "_write_private", real)
    world.seconds += 60
    world.turn()
    world.press(ENTER)
    (world.root / "elsewhere").mkdir()
    world.requests.symlink_to(world.root / "elsewhere")
    assert world.press(f"{ENTER}y") == telegram_live_buttons.NOT_WRITTEN
    assert not list((world.root / "elsewhere").iterdir())
    world.requests.unlink()
    assert world.press(f"{ENTER}y") == telegram_live_buttons.TAKEN


def test_piled_up_buttons_do_not_hold_the_halt(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """단추 수백 개와 함께 온 /halt는 단추의 파일을 하나도 보기 앞에 두 계좌를 멈춘다. 단추의 탈도 정지를 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.offer()
    world.turn()
    seen: list[bool] = []
    real = LiveButtons._answer

    def answer(self: LiveButtons, given: Any) -> str:
        seen.append((world.root / "live-halt" / "HALT").exists() and (world.root / "risk" / "HALT").exists())
        world.seconds += 1.0
        return real(self, given)

    monkeypatch.setattr(LiveButtons, "_answer", answer)
    monkeypatch.setattr(world.buttons, "_monotonic", lambda: world.seconds)
    halt = {"message": {"message_id": 9, "date": int(world.now.timestamp()), "chat": {"id": CHAT, "type": "private"},
                        "from": {"id": CHAT}, "text": "/halt"}}
    batch = [{"update_id": world.update + number, **item} for number, item in enumerate([press(ENTER)] * 300 + [halt])]
    world.batches = [batch]
    world.bot.step()
    assert seen == [] and (world.root / "live-halt" / "HALT").exists() and "모두 멈췄어요" in world.texts()[-1]
    world.bot.live_buttons_round()
    assert seen == [True]  # 시간 몫을 넘기면 한 고리에 하나씩만 한다
    monkeypatch.setattr(LiveButtons, "take", lambda *_: (_ for _ in ()).throw(RuntimeError("bug")))
    world.press(ENTER)


def test_the_parser_reads_only_live_values() -> None:
    """단추의 값은 끝에 실전의 글자가 있을 때만 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    button = LiveButton("rollback", "2027-02", "0123456789abcdef")
    assert [parse_live_button(button.data(end)) for end in ("", "y", "n")] == [(button, ""), (button, "y"), (button, "n")]
    for data in ("rt:b:2027-02:0123456789abcdef", "rt:b:2027-02:0123456789abcdef:p", "rt:n:2027-02:0123456789abcdef:l",
                 "rt:b:2027-13:0123456789abcdef:l", "rt:b:2027-02:0123456789ABCDEF:l", "rt:b:2027-02:0123456789abcdef:l\n"):
        assert parse_live_button(data) is None and (data[-1] == "f" or retrain_notices.parse_button(data) is None)
    assert live_requests.REQUESTS_FOLDER == telegram_live_buttons.REQUESTS_FOLDER


# ---- 맡긴 뒤의 그만두기


def _entrust(world: World, hour: int, minute: int = 0) -> None:
    world.now = EVENING.replace(hour=hour, minute=minute)
    world.offer()
    world.turn()
    assert world.confirm(ENTER) == telegram_live_buttons.TAKEN and len(world.asked()) == 1


@pytest.mark.parametrize("together", [False, True])
def test_giving_up_in_the_day_takes_the_request_back(world: World, monkeypatch: pytest.MonkeyPatch, together: bool) -> None:
    """낮의 네 뒤에 그만두면(한 묶음이어도) 요청이 사라지고 저녁에 아무것도 바뀌지 않는다. 다시 누르면 새로 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    said = telegram_live_buttons
    if together:
        world.now = EVENING.replace(hour=12)
        world.offer()
        world.turn()
        world.press(ENTER)
        assert world.press(f"{ENTER}y", f"{ENTER}n") == said.GIVEN_UP
    else:
        _entrust(world, 7)
        assert "17:55 앞에" in world.texts()[-1]
        world.now = EVENING.replace(hour=17, minute=54)
        assert world.press(f"{ENTER}n") == said.GIVEN_UP
    assert world.asked() == {} and "그만뒀어요. 실전은 그대로" in world.texts()[-1]
    count = len(world.texts())
    assert world.press(f"{ENTER}n", f"{ENTER}n") == said.NOT_TAKEN and len(world.texts()) == count
    assert world.press(f"{ENTER}y") == said.LATE and world.asked() == {}
    assert world.press(f"{ENTER}n", f"{ENTER}y") == said.LATE and world.asked() == {}
    called: list[int] = []
    monkeypatch.setattr(live_buttons, "answer_requests", lambda *_: called.append(1) or ())
    now, world.now = world.now, EVENING
    world.loop.tick()
    assert not called and world.ledger() == (2, "button")
    world.now = now
    assert world.press(ENTER) == said.ASKED
    assert world.press(f"{ENTER}y") == said.TAKEN and len(world.asked()) == 1


@pytest.mark.parametrize(
    ("asked", "pressed"),
    [((6, 59), (0, 7, 1)), ((12, 0), (0, 17, 55)), ((12, 0), (0, 18, 30)), ((18, 30), (0, 18, 31)), ((12, 0), (1, 12, 0)),
     ((18, 30), (1, 9, 0)), ((12, 0), (0, 11, 59))],
)
def test_a_request_that_may_have_begun_is_not_taken_back(
    world: World, asked: tuple[int, int], pressed: tuple[int, int, int]
) -> None:
    """저녁과 밤, 앞날이나 새벽에 맡긴 것, 시계가 뒤로 간 때에는 지우지 않고 멈출 수 없다고 할 일과 함께 답한다. 글은 한 번이다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    _entrust(world, *asked)
    if asked[0] == 18:
        assert "마음이 바뀌면" not in world.texts()[-1]
    before = world.asked()
    days, hour, minute = pressed
    world.now = (EVENING + timedelta(days=days)).replace(hour=hour, minute=minute)
    assert world.press(f"{ENTER}n") == telegram_live_buttons.TOO_LATE == world.press(f"{ENTER}n")
    told = [text for text in world.texts() if "멈출 수 없어요" in text]
    assert world.asked() == before and len(told) == 1 and "/halt" in told[0] and "되돌리기" in told[0]


def test_giving_up_is_said_only_when_it_is_sure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """지우지 못했거나, 폴더에 내리지 못했거나, 읽지 못하는 요청이 있거나, 폴더에 닿지 못하면 그만뒀다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    said = telegram_live_buttons
    _entrust(world, 12)
    world.requests.chmod(0o500)
    assert world.press(f"{ENTER}n") == said.UNKNOWN and len(world.asked()) == 1
    world.requests.chmod(0o700)
    with monkeypatch.context() as patch:
        patch.setattr(LiveDesk, "ready", lambda self: False)
        assert world.press(f"{ENTER}n") == said.UNKNOWN
    with monkeypatch.context() as patch:
        patch.setattr(said, "sync_folder", lambda folder: (_ for _ in ()).throw(OSError("io")))
        assert world.press(f"{ENTER}n") == said.UNKNOWN
    world.press(ENTER)
    assert world.press(f"{ENTER}y") == said.TAKEN
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", lambda self, missing_ok=False: None)  # 지웠다는데 남아 있다
        assert world.press(f"{ENTER}n") == said.UNKNOWN and len(world.asked()) == 1
    next(world.requests.iterdir()).unlink()
    (world.requests / "tg-9.json").write_text("{broken")
    assert world.press(f"{ENTER}n") == said.UNKNOWN
    (world.requests / "tg-9.json").unlink()
    assert world.press(f"{ENTER}n") == said.PAST  # 요청이 없어도 무엇이 됐는지 모르면 실전이 그대로라고 하지 않는다


def test_a_request_whose_folder_was_not_synced_is_left(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """요청이 남았는데 디스크에 내리기만 실패했으면 맡기지 못했다고 답하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    real = telegram_live_buttons._write_private

    def write(path: Path, content: dict) -> None:
        real(path, content)
        if path.parent == world.requests:
            raise OSError("io")

    monkeypatch.setattr(telegram_live_buttons, "_write_private", write)
    _entrust(world, 12)


def test_a_done_rollback_is_not_asked_again(world: World) -> None:
    """되돌린 뒤 같은 단추, 네, 그만두기를 눌러도 묻지 않고 이미 했다고 답한다. 봇을 다시 켜도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.show_rollback()
    assert world.confirm(world.back) == telegram_live_buttons.TAKEN
    world.loop.tick()
    assert world.ledger() == (3, "rollback") and world.asked() == {}
    world.start()
    world.turn()
    count = len(world.texts())
    for data in (world.back, f"{world.back}y", f"{world.back}n"):
        assert world.press(data) == telegram_live_buttons.DONE
    assert len(world.texts()) == count and world.asked() == {}


@pytest.mark.parametrize("answered", [True, False])
def test_only_a_request_taken_back_says_live_is_the_same(world: World, answered: bool) -> None:
    """실전이 그대로라는 말은 요청을 지운 답에만 있다. 이미 했다는 표시가 없어도 옛 단추가 그렇게 말하지 않고, 새로 맡기거나
    끝나면 그만둔 것의 기록이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    said = telegram_live_buttons
    words = [text for name, text in vars(said).items() if name.isupper() and isinstance(text, str) and "실전은 그대로" in text]
    assert words == [said.GIVEN_UP]
    noted = world.root / "live-telegram/buttons/given_up.json"
    world.now = EVENING.replace(hour=12)
    world.show_rollback()
    world.press(world.back)
    assert world.press(f"{world.back}n") == said.NOT_TAKEN and noted.exists()
    assert world.confirm(world.back) == said.TAKEN and not noted.exists()
    if answered:
        noted.write_text("{}")
        world.now = EVENING
        world.loop.tick()
        assert world.ledger() == (3, "rollback") and not noted.exists()
        (noted.parent / "done-rollback.json").unlink()  # 적지 못한 것과 같다
        assert world.press(f"{world.back}n") == said.PAST
        assert world.press(f"{world.back}y") == said.LATE


def test_a_button_that_cannot_be_noted_goes_as_a_text(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """단추를 세 번 적지 못하면 단추 없이 까닭을 붙여 글만 한 번 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    def rows(*_: Any) -> Any:
        raise OSError("full")

    monkeypatch.setattr(world.buttons, "rows", rows)
    assert world.watch.offer_rollback("[매매] 되돌릴 수 있어요.")
    for number in range(8):
        world.turn()
        if number == 0:
            assert world.texts() == []
        world.seconds += 3600
    (text,), (keys,) = world.texts(), world.keyboards()
    assert "되돌릴 수 있어요" in text and "단추를 적어 두지 못해" in text and keys == []


def test_small_numbers_and_the_cut_end_tell_causes_apart(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """종료 코드만 다르거나 300자 뒤만 다른 까닭은 따로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.requests.mkdir()
    (world.requests / "tg-1.json").write_text("{}")
    causes = ["종료 코드 1", "종료 코드 137", "가" * 400 + " 하나", "가" * 400 + " 둘"]
    for number, text in enumerate([*causes, *causes]):
        world.now = EVENING + timedelta(minutes=31 * number)
        answer = LiveAnswer(name="tg-1", action="rollback", code="failed", text=text)
        monkeypatch.setattr(live_buttons, "answer_requests", lambda *_, given=answer: (given,))
        world.loop.tick()
    assert len(world.outbox()) == 4


def test_the_hours_of_giving_up_are_inside_the_quiet_hours() -> None:
    """그만둘 수 있는 때는 서비스와 엔진이 요청을 다루지 않는 때의 안쪽이다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    first, last = telegram_live_buttons.GIVE_UP_FROM, telegram_live_buttons.GIVE_UP_UNTIL
    assert trading_live.LEAVE_UNTIL <= first < last < trading_live.LEAVE_FROM
    assert live_change._is_closed(EVENING.replace(hour=first.hour, minute=first.minute))
    assert live_change._is_closed(EVENING.replace(hour=last.hour, minute=last.minute) + timedelta(minutes=4))


# ---- 실전 매매 서비스의 처리


def test_a_rollback_goes_from_the_button_to_the_ledger(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """되돌리기를 확인하면 낮에는 기다리고 18:10 뒤에 물러나기 다음에 장부를 한 번 바꾸고 한 번 답한 뒤 요청을 지운다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.now = EVENING.replace(hour=12)
    world.show_rollback()
    world.confirm(world.back)
    assert "운용 시도 4번의 묶음(2027-02 판정" in world.texts()[-1] and len(world.asked()) == 1
    order: list[str] = []
    real = live_buttons.answer_requests

    def answer(environ: Any, clock: Any, requests: Path, retrain: Path | None) -> Any:
        order.append("buttons")
        before = clock()
        world.now += timedelta(seconds=1)
        assert clock() > before and requests == world.requests and retrain == world.root / "retrain"  # 멎은 시계가 아니다
        return real(environ, clock, requests, retrain)

    monkeypatch.setattr(live_buttons, "answer_requests", answer)
    monkeypatch.setattr(world.loop._leaving, "tick", lambda: order.append("leave"))
    for hour, minute in ((12, 1), (18, 9)):
        world.now = EVENING.replace(hour=hour, minute=minute)
        world.loop.tick()
    assert order == ["leave", "leave"] and world.ledger() == (2, "button")
    world.now = EVENING.replace(minute=10)
    world.loop.tick()
    assert order[2:] == ["leave", "buttons"] and world.ledger() == (3, "rollback") and world.changes == [NAMES[A]]
    assert world.asked() == {}
    for _ in range(3):
        world.loop.tick()
    (told,) = world.outbox()
    assert told["text"].startswith(f"{LIVE_HEAD} '실전을 이전 모델로 되돌리기' 단추의 답이에요. 실전을 앞 묶음으로 되돌렸다.")
    assert "모의는 그대로다" in told["text"] and "live_button" not in told
    world.turn()
    assert world.press(world.back) != telegram_live_buttons.TAKEN
    assert not world.watch.offer_rollback("또")  # 이미 되돌렸다


@pytest.mark.parametrize("broken", ["engine", "post", "note", "forget"])
def test_a_cut_at_any_step_changes_once_and_answers(world: World, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    """바꾼 뒤, 답을 두기 앞, 답했다고 적기 앞, 지우기 앞에 끊겨도 장부는 한 번 바뀌고 답은 빠지지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.show_rollback()
    world.confirm(world.back)
    world.turn()

    def die(*_: Any, **__: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if broken == "engine":
            real = live_buttons.answer_requests
            patch.setattr(live_buttons, "answer_requests", lambda *given: (real(*given), die()))
        elif broken == "post":
            patch.setattr(TelegramFolder, "post_text", die)
        elif broken == "note":
            patch.setattr(live_requests, "write_private_file", die)
        else:
            patch.setattr(live_buttons, "forget_request", die)
        with pytest.raises(KeyboardInterrupt):
            world.loop.tick()
    assert world.ledger() == (3, "rollback") and len(world.asked()) == 1
    world.serve()
    for _ in range(3):
        world.loop.tick()
    assert world.ledger() == (3, "rollback") and world.asked() == {}
    texts = [item["text"] for item in world.outbox()]
    assert len(texts) == (2 if broken == "note" else 1) and all("되돌렸다" in text for text in texts)


def test_an_answer_waits_for_the_outbox_and_the_file(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함에 두지 못하면 요청을 지우지 않는다. 답한 요청을 지우지 못하면 답을 되풀이하지 않고 지우기만 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.show_rollback()
    world.confirm(world.back)
    world.turn()
    with monkeypatch.context() as patch:
        patch.setattr(TelegramFolder, "post_text", lambda *_, **__: (_ for _ in ()).throw(OSError(28, "full")))
        world.loop.tick()
    assert len(world.asked()) == 1 and world.outbox() == []
    with monkeypatch.context() as patch:
        patch.setattr(live_buttons, "forget_request", lambda *_: (_ for _ in ()).throw(PermissionError(13, "no")))
        for _ in range(3):
            world.loop.tick()
        assert len(world.asked()) == 1 and len(world.outbox()) == 1
        world.serve()
        world.loop.tick()
    world.now = EVENING.replace(hour=23)
    world.loop.tick()
    assert world.asked() == {} and len(world.outbox()) == 1 and world.ledger() == (3, "rollback")


def test_the_same_failure_is_told_once_for_days(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """고칠 수 없는 장부로 며칠 못 해도, 다시 켜도, 까닭이 번갈아도 까닭마다 한 번만 알린다. 30분마다 다시 하고 되면 답한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.requests.mkdir()
    ask = {"action": "rollback", "month": "2027-02", "fingerprint": world.back[13:29], "asked_at": world.now.isoformat()}
    (world.requests / "tg-1.json").write_text(json.dumps(ask))
    ledger = world.root / "ledger" / live_change.LEDGER_FILE_NAME
    whole = ledger.read_bytes()
    ledger.write_bytes(whole[:-20])
    tries: list[datetime] = []
    real = live_buttons.answer_requests
    monkeypatch.setattr(live_buttons, "answer_requests", lambda *given: tries.append(world.now) or real(*given))
    for minutes in range(0, 121, 5):
        world.now = EVENING + timedelta(minutes=minutes)
        world.loop.tick()
    assert len(tries) == 5
    for day in range(1, 4):
        world.serve()
        for minutes in (0, 30, 300):
            world.now = EVENING + timedelta(days=day, minutes=minutes)
            world.loop.tick()
    (told,) = world.outbox()
    assert told["text"].startswith(f"{LIVE_HEAD} '실전을 이전 모델로 되돌리기' 요청을 아직 끝내지 못했어요")
    assert "live repair" in told["text"] and len(world.asked()) == 1
    answers = [LiveAnswer(name="tg-1", action="rollback", code="failed", text=text)
               for text in ("2027-03-06T18:10:01.5+09:00에 다른 까닭, 12345678번", "2027-03-07 06:00에 다른 까닭, 987654번", "셋째")]
    for number, answer in enumerate([*answers, *answers]):
        world.now = EVENING + timedelta(days=4, minutes=31 * number)
        monkeypatch.setattr(live_buttons, "answer_requests", lambda *_, given=answer: (given,))
        world.loop.tick()
    assert len(world.outbox()) == 3
    monkeypatch.setattr(live_buttons, "answer_requests", real)
    ledger.write_bytes(whole)
    world.now = EVENING + timedelta(days=5)
    world.loop.tick()
    assert world.asked() == {} and len(world.outbox()) == 4 and world.ledger() == (3, "rollback")
    assert json.loads((world.root / "account/service/live_requests.json").read_text())["told"] == {}


def test_a_new_request_does_not_wait_for_a_failed_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """못 한 요청이 30분을 기다리는 사이에 온 새 요청은 바로 한다. 다른 명령이 쥐고 있어 답이 없으면 다음 tick에 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.requests.mkdir()
    codes = {"one": "failed", "two": "busy"}
    calls: list[int] = []

    def answer(*_: Any) -> tuple[LiveAnswer, ...]:
        calls.append(1)
        return tuple(LiveAnswer(name=name, action=None, code=codes[name], text="글") for name in sorted(world.asked())
                     if codes[name] != "busy")

    monkeypatch.setattr(live_buttons, "answer_requests", answer)
    (world.requests / "one.json").write_text("{}")
    world.loop.tick()
    world.loop.tick()
    assert len(calls) == 1
    (world.requests / "two.json").write_text("{}")
    world.loop.tick()
    codes["two"] = "stale"
    world.loop.tick()
    world.loop.tick()
    assert len(calls) == 3 and set(world.asked()) == {"one"}
    assert "바뀐 것은 없어요" in world.outbox()[-1]["text"]


@pytest.mark.parametrize("missing", ["unset", "absent"])
def test_without_the_retrain_folder_only_entering_is_refused(world: World, missing: str) -> None:
    """다시 학습 폴더가 없거나 비었으면 넣기만 거절되고 되돌리기는 된다. 읽을 수 없는 요청은 아무것도 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.environ.pop("ROBOFRAMEWORK_RETRAIN_DIR")
    if missing == "absent":
        world.environ["ROBOFRAMEWORK_RETRAIN_DIR"] = str(world.root / "gone")
    world.requests.mkdir()
    at = {"asked_at": world.now.isoformat()}
    enter = {"action": "enter", "month": "2027-02", "fingerprint": C[:16], **at}
    (world.requests / "a.json").write_text(json.dumps(enter))
    (world.requests / "b.json").write_text("{")
    (world.requests / "낯선 이름.json").write_text("{}")
    world.loop.tick()
    first, second = (item["text"] for item in world.outbox())
    assert "'실전에 넣기' 단추의 답" in first and "다시 학습의 폴더를 알 수 없어" in first and "바뀐 것은 없어요" in first
    assert "읽을 수 없는 요청" in second and world.ledger() == (2, "button") and set(world.asked()) == {"낯선 이름"}
    (world.requests / "c.json").write_text(json.dumps({**enter, "action": "rollback", "fingerprint": world.back[13:29]}))
    world.loop.tick()
    assert world.ledger() == (3, "rollback")


def test_an_entered_answer_offers_the_way_back(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전에 넣은 답에는 되돌리기 단추가 붙고, 모델의 이름은 남고 계좌번호와 키 꼴은 글과 로그에서 가려진다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.requests.mkdir()
    (world.requests / "a.json").write_text("{}")
    name, account, key = "2027-02-123456789012", "12345678-01", "K" * 40
    text = f"실전에 새 모델({name})을 넣었다. 계좌 {account} {key} ROBOFRAMEWORK_LIVE_LEDGER_DIR 2027-02-1234567890123"
    monkeypatch.setattr(live_buttons, "answer_requests",
                        lambda *_: (LiveAnswer(name="a", action="enter", code="entered", text=text),))
    world.loop.tick()
    (told,) = world.outbox()
    assert f"새 모델({name})을 넣었다. 계좌 (가림)" in told["text"] and "LIVE_LEDGER_DIR" in told["text"]
    assert account not in told["text"] and key not in told["text"] and "1234567890123" not in told["text"]
    world.turn()
    assert [keys for keys in world.keyboards() if keys] == [[("실전을 이전 모델로 되돌리기", world.back)]]
    assert any("주문을 켜지 않아요" in text for text in world.texts())


def test_a_failing_watch_does_not_stop_the_loop(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """엔진이 예외를 내면 까닭을 한 번 알리고 매매 고리는 이어진다. 깊은 상태 파일도 서비스를 막지 않는다. 비밀은 로그에 없다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world.requests.mkdir()
    (world.requests / "a.json").write_text("{}")
    note = world.root / "account" / "service" / "live_requests.json"
    note.parent.mkdir(exist_ok=True)
    note.write_text("[" * 100_000)
    world.serve()
    secret = "12345678-01"
    tries: list[int] = []
    monkeypatch.setattr(live_buttons, "answer_requests",
                        lambda *_: (tries.append(1), (_ for _ in ()).throw(RuntimeError(f"계좌 {secret}"))))
    with caplog.at_level(logging.DEBUG):
        for minutes in (0, 5, 31, 62):
            world.now = EVENING + timedelta(minutes=minutes)
            world.loop.tick()
        monkeypatch.setattr(world.watch, "tick", lambda: (_ for _ in ()).throw(RuntimeError(secret)))
        world.loop.tick()
    (told,) = world.outbox()
    assert len(tries) == 3  # 30분마다
    assert "계좌 (가림)" in told["text"] and secret not in caplog.text and len(world.asked()) == 1


def test_a_refused_morning_offers_the_live_rollback(world: World) -> None:
    """실전의 목표를 만들지 못한 아침에는 실전의 되돌리기 단추가 붙은 글이 간다. 모의의 단추가 아니다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    from roboframework.services.targets import NO_POLICY, result_path

    day = date(2027, 3, 3)
    world.now = datetime(2027, 3, 3, 8, 0, tzinfo=KST)
    path = result_path(world.root / "targets", day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"day": str(day), "status": "failed", "detail": "no", "reason": NO_POLICY, "account": "live"}))
    world.loop.tick()
    world.turn()
    assert [keys for keys in world.keyboards() if keys] == [[("실전을 이전 모델로 되돌리기", world.back)]]


# ---- 실전이 없을 때와 모의


def test_without_a_live_desk_nothing_changes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전의 창구가 없는 봇은 제안을 보지 않고 실전의 단추를 요청으로 쓰지 않는다. 모의 고리는 요청의 폴더를 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.start(live=False)
    world.offer()
    before = _files(world.root / "live-telegram")
    world.press(ENTER, f"{ENTER}y", world.back)
    assert world.texts() == [] and _files(world.root / "live-telegram") == before and world.asked() == {}
    assert not list((world.root / "retrain" / "requests").iterdir())
    settings = TradingServiceSettings(
        trading_dir=world.root / "account", targets_dir=world.root / "targets", risk_settings=world.root / "risk" / "risk.toml",
        telegram_dir=world.root / "telegram", holidays_file=world.root / "holidays.json", approval_days=0,
    )
    assert TradingLoop(settings, world._run, threading.Event())._live_requests is None


def test_a_live_only_bot_answers_every_retraining_button(world: World) -> None:
    """다시 학습의 창구 없이 실전의 창구만 켜도 되돌리기가 되고, 모의의 옛 단추에는 지난 단추라고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    world.start(retrain=False)
    world.offer()
    world.show_rollback()
    assert len(world.texts()) == 1  # 제안의 글은 다시 학습의 창구가 있을 때만이다
    assert world.press(f"rt:b:2027-02:{A[:16]}") == telegram_live_buttons.STALE
    assert world.confirm(world.back) == telegram_live_buttons.TAKEN and len(world.asked()) == 1


@pytest.mark.parametrize("has_live", [False, True])
def test_the_bot_command_turns_the_buttons_on_with_the_live_desk(
    world: World, monkeypatch: pytest.MonkeyPatch, has_live: bool
) -> None:
    """`run telegram`은 실전의 창구를 켰을 때만 실전의 단추를 만들고 연결에 앞말을 준다.

    @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
    """
    from roboframework.services import telegram_service
    from roboframework.services.cli import main

    given: list[Any] = []
    prefixes: list[Any] = []

    class Loop(telegram_service.BotLoop):
        def __init__(self, *args: Any, **named: Any) -> None:
            given.append((args[0], named["live_buttons"]))
            super().__init__(*args, **named)

    real = TelegramBot.from_env.__func__  # type: ignore[attr-defined]
    monkeypatch.setattr(TelegramBot, "from_env", classmethod(
        lambda cls, **named: (prefixes.append(named.get("button_prefixes")), real(cls, **named))[1]))
    monkeypatch.setattr(telegram_service, "BotLoop", Loop)
    stop = threading.Event()
    stop.set()
    environ = {
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(world.root / "telegram"), "TELEGRAM_BOT_TOKEN": "123456:test-token-not-real",
        "TELEGRAM_CHAT_ID": str(CHAT), "ROBOFRAMEWORK_HEARTBEAT_FILE": str(world.root / "heartbeat"),
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(world.root / "none.key"), "ROBOFRAMEWORK_SECRETS_FILE": str(world.root / "none.json"),
    }
    if has_live:
        environ["ROBOFRAMEWORK_LIVE_TELEGRAM_DIR"] = str(world.root / "live-telegram")
    assert main(["run", "telegram"], environ=environ, stop=stop) == 0
    ((bot, buttons),) = given
    assert prefixes == [("rt",) if has_live else None]
    assert isinstance(buttons, LiveButtons) == isinstance(bot, RetrainReceiver) == has_live


# ---- 실전과 함께 도는 달의 글


def _places(world: World) -> RetrainPlaces:
    root = world.root
    return RetrainPlaces(root=root / "retrain", data_dir=root, journal_dir=root / "journal", allocation_dir=root,
                         settings_file=root / "x", agents_dir=root / "agents")


def test_an_unknown_live_model_is_told_again_with_its_todo(world: World) -> None:
    """실전을 모르는 까닭 여섯마다 할 일이 다르고, 같은 줄이 새 때로 다시 적히면 다시 간다. 다시 알면 그것도 간다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    places, todo = _places(world), {
        "unset": "ROBOFRAMEWORK_LIVE_LEDGER_DIR", "unfinished": "저녁과 밤에 다시", "cut": "live repair", "ledger": "백업",
        "pointer": "live repair", "policy": "live rollback"}
    for number, (why, part) in enumerate(todo.items()):
        world.now = EVENING + timedelta(minutes=number)
        tell_change(places, "live", f"live_unknown:{why}", world.now)
        world.turn()
        text = world.texts()[-1]
        assert len(world.texts()) == number + 1 and text.startswith("[다시 학습]") and why not in text
        assert "실전" in text and "모의" in text and part in text.partition("할 일: ")[2]
    world.turn()
    assert len(world.texts()) == 6
    tell_again(places, "live", "live_unknown:policy", world.now + timedelta(days=7))
    world.turn()
    assert len(world.texts()) == 7 and world.texts()[-1].split("\n(만든")[0] == text.split("\n(만든")[0]
    tell_change(places, "live", None, world.now + timedelta(days=8))
    world.turn()
    assert "다시 알게 되었다" in world.texts()[-1]
    assert all(retrain_notices.reason_text(code) != code for code in ("live_unknown", "live_changed"))
    assert retrain_notices.reason_text("live_unknown:cut") == "실전 장부의 마지막 줄이 쓰다가 끊겼다"


@pytest.mark.parametrize(("key", "code", "part"), [
    ("live_offer:2027-02", "entered", "실전에 들어갔다"), ("live_offer:2027-02", "expired", "날이 지나 닫았다"),
    ("live_offer:2027-02", "closed", "물러나 닫았다"), ("live_offer_file", "broken", "할 일"),
    (f"settled_live:{NAMES[C]}", "settle", f"모델 {NAMES[C]}가 실전에 들어가"),
])
def test_the_live_notices_say_both_accounts(world: World, key: str, code: str, part: str) -> None:
    """제안이 끝난 글, 깨진 제안, 실전을 따라 굳힌 글은 실전과 모의가 저마다 어떻게 되는지 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    tell_later(_places(world), key, code, world.now)
    world.turn()
    (text,) = world.texts()
    assert part in text and "실전" in text and "모의" in text and code not in text.replace("live-offer.json", "")
    assert not any(world.keyboards())


def test_the_verdict_says_where_the_live_button_is(world: World) -> None:
    """실전과 함께 도는 달의 판정은 이 글의 단추가 모의의 것이라 하고, 열린 제안은 실전의 글로 이끈다. 실전이 없으면 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    world.offer()
    retrain = world.root / "retrain"
    (retrain / "reports").mkdir()
    report = {"month": "2027-02", "slot": "s", "stage": "judged", "action": "settle", "next": C, "notes": {"attempt": 33}}

    def told(has_live: bool, **notes: Any) -> str:
        (retrain / "reports" / "2027-02.json").write_text(json.dumps({**report, "notes": {**report["notes"], **notes}}))
        notice = retrain_notices.Notice("judged:2027-02:s", "settle", EVENING)
        return retrain_notices.write_up(notice, retrain, is_auto=True, has_live=has_live)[0]

    alone = told(True)
    assert alone == told(False) and "실전" not in alone
    assert told(True, live=B).startswith(alone) and "[실전매매] 글의 단추" in told(True, live=B)
    assert "창구가 없어" in told(False, live=B)
    world.offer(stage="closed")
    assert "모의의 것" in told(True, live=B) and NAMES[C] not in told(True, live=B)


def test_the_schedule_gives_the_live_places_only_to_the_retraining() -> None:
    """실전 장부와 가리키는 파일의 폴더는 다시 학습의 두 단위만 받는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    live = {"ROBOFRAMEWORK_LIVE_LEDGER_DIR", "ROBOFRAMEWORK_LIVE_POLICY_POINTER"}
    assert all(live <= set(agent_schedule.allowed_names(job)) for job in agent_schedule.RETRAIN_JOBS)
    assert not any(live & set(agent_schedule.allowed_names(job)) for job in agent_schedule.JOBS)
