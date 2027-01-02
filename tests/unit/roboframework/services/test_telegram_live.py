"""실전의 창구(Deploy.md 14.9)와 실전 매매 서비스의 글과 답(13.15)의 단위 테스트. 진짜 연결에 가짜 HTTP를 잇고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.marketdata.http import HttpResponse
from roboframework.notify.live import LIVE_HEAD, account_of_request
from roboframework.notify.telegram import TelegramBot
from roboframework.risk.cli import main as risk_main
from roboframework.services import telegram_folder, telegram_live, telegram_service
from roboframework.services.commands import CommandResult
from roboframework.services.live_start import write_watch
from roboframework.services.targets import result_path
from roboframework.services.telegram_folder import AnswerFileError, TelegramFolder, read_small_text
from roboframework.services.telegram_live import LiveDesk
from roboframework.services.telegram_service import BotLoop
from roboframework.services.trading import TradingDays, TradingLoop, TradingServiceSettings, TradingStateError
from roboframework.services.trading_live import locked_notice
from roboframework.trading import live_change
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_guard import LiveGuard, LiveInputs, LivePermit, PermitLevel
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change, read_ledger
from roboframework.trading.live_permit import record_account
from roboframework.trading.live_stop import LiveStop

KST = Market.KR.timezone
DAY = date(2027, 1, 4)
NOW = datetime(2027, 1, 4, 8, 0, tzinfo=KST)
OPEN = datetime(2027, 1, 4, 9, 0, tzinfo=KST)
CHAT = 777
PAPER_ID, LIVE_ID = f"trade-{DAY}", f"live-trade-{DAY}-0a1b2c3d"
ROOT = Path(__file__).parents[4]
is_root = pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한을 보지 않는다")


class World:
    """두 계좌의 폴더를 보는 봇 하나. 보낸 것은 calls에, 받을 것은 batches에 있다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """

    def __init__(self, root: Path, *, live: bool = True, feedback: bool = False) -> None:
        self.root = root
        for name in ("telegram", "risk", "trading", "live-telegram", "live-halt"):
            (root / name).mkdir()
        (root / "risk" / "risk.toml").write_text('max_order_value = "1000000"\n')
        self.paper, self.live = TelegramFolder(root / "telegram"), TelegramFolder(root / "live-telegram")
        self.environ = {
            "ROBOFRAMEWORK_RISK_SETTINGS": str(root / "risk" / "risk.toml"),
            "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": str(root / "live-telegram"),
            "ROBOFRAMEWORK_LIVE_HALT_DIR": str(root / "live-halt"),
        }
        self.calls: list[tuple[str, dict]] = []
        self.batches: list[list[dict]] = []
        self.commands: list[tuple[str, ...]] = []
        self.now = NOW
        self.seconds = 0.0
        self.update = 5
        self.paper.state_file.write_text('{"offset": 5, "confirmations": {}}')
        self.start(live=live, feedback=feedback)

    def start(self, *, live: bool = True, feedback: bool = False) -> None:
        """봇을 (다시) 켠다."""
        self.bot = TelegramBot(
            token="123456:test-token-not-real", chat_id=CHAT, state_path=self.paper.state_file, call_interval=timedelta(0),
            http=self._http, clock=lambda: self.now, sleep=lambda seconds: None, max_rate_limit_retries=0,
        )  # fmt: skip
        desk = None
        if feedback:
            from roboframework.services.telegram_feedback import FeedbackDesk

            desk = FeedbackDesk(
                self.bot, self.paper, self.root / "trading", chat_id=CHAT, clock=lambda: self.now, monotonic=lambda: self.seconds
            )
            desk.start()
        self.loop = BotLoop(
            self.bot, self.paper, self.run, threading.Event(), clock=lambda: self.now, monotonic=lambda: self.seconds,
            feedback=desk, live=LiveDesk.from_env(self.environ, self.paper) if live else None,
            account=self.environ.get("ROBOFRAMEWORK_ACCOUNT"),
        )  # fmt: skip

    def _http(self, request: Any) -> HttpResponse:
        method = request.url.rsplit("/", 1)[1]
        self.calls.append((method, json.loads(request.body) if request.body else {}))
        result: object = True
        if method == "getUpdates":
            result = self.batches.pop(0) if self.batches else []
        elif method == "sendMessage":
            result = {"message_id": 10 + len(self.sent()), "chat": {"id": CHAT}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    def run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        """위험 관리 명령은 진짜로, 그 밖은 적기만 한다."""
        self.commands.append((module, *args))
        if module == "roboframework.risk":
            return CommandResult(risk_main(args, environ=self.environ, now=self.now), f"{args[0]} ran\n", "")
        return CommandResult(0, "ok\n", "")

    def sent(self) -> list[dict]:
        return [body for method, body in self.calls if method == "sendMessage"]

    def texts(self) -> list[str]:
        """보낸 글에서 MarkdownV2의 역슬래시를 뗀 것."""
        return [re.sub(r"\\([^\\])", r"\1", body["text"]) for body in self.sent()]

    def buttons(self) -> list[tuple[str, str]]:
        """보낸 승인 버튼의 (글, 값)."""
        rows = [body["reply_markup"]["inline_keyboard"][0][0] for body in self.sent() if "reply_markup" in body]
        return [(cell["text"], cell["callback_data"]) for cell in rows]

    def press(self, *pressed: str) -> None:
        """버튼들을 한 묶음으로 누르고 한 바퀴 돈다."""
        self._receive([
            {"callback_query": {"id": f"cb{number}", "data": data, "message": {"message_id": 11, "chat": self._chat()}}}
            for number, data in enumerate(pressed)
        ])  # fmt: skip

    def say(self, text: str) -> str:
        """글이나 명령 하나를 보내고 마지막 답을 돌려준다."""
        self._receive([{"message": {"message_id": 50 + self.update, "date": int(self.now.timestamp()), "chat": self._chat(),
                                    "from": {"id": CHAT}, "text": text}}])  # fmt: skip
        return self.texts()[-1]

    def _chat(self) -> dict:
        return {"id": CHAT, "type": "private"}

    def _receive(self, updates: list[dict]) -> None:
        batch = []
        for update in updates:
            batch.append({"update_id": self.update, **update})
            self.update += 1
        self.batches = [batch]
        self.loop.step()

    def ask_both(self) -> None:
        self.paper.post_confirmation(PAPER_ID, "[모의매매] 오늘 주문을 승인할까요?", expires_at=OPEN)
        self.live.post_confirmation(LIVE_ID, f"{LIVE_HEAD} 실제 돈으로 하는 주문이에요. 승인할까요?", expires_at=OPEN)
        self.loop.step()


def _files(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _decision(folder: TelegramFolder, name: str) -> str | None:
    answer = folder.read_answer(name)
    return None if answer is None else answer.decision


@pytest.mark.parametrize("feedback", [False, True])
@pytest.mark.parametrize("first", ["paper", "live"])
def test_answers_of_two_accounts_do_not_cross(tmp_path: Path, feedback: bool, first: str) -> None:
    """같은 날 두 계좌에 묻고 엇갈리게 누른다. 답은 저마다의 폴더에만 있고 버튼의 글도 다르다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path, feedback=feedback)
    world.ask_both()
    assert world.buttons() == [("승인", f"a:{PAPER_ID}"), ("실전 승인", f"a:{LIVE_ID}")]
    pressed = [f"r:{PAPER_ID}", f"a:{LIVE_ID}"]
    world.press(*(pressed if first == "paper" else pressed[::-1]))
    assert (_decision(world.live, LIVE_ID), _decision(world.live, PAPER_ID)) == ("approved", None)
    assert (_decision(world.paper, PAPER_ID), _decision(world.paper, LIVE_ID)) == ("rejected", None)
    world.press(f"r:{LIVE_ID}", f"a:{PAPER_ID}")  # 처음 답만 남는다
    assert (_decision(world.live, LIVE_ID), _decision(world.paper, PAPER_ID)) == ("approved", "rejected")
    assert [path.name for path in (world.live.folder / "answers").iterdir()] == [f"{LIVE_ID}.json"]
    assert [path.name for path in (world.paper.folder / "answers").iterdir()] == [f"{PAPER_ID}.json"]


@pytest.mark.parametrize("feedback", [False, True])
@pytest.mark.parametrize(
    "name", ["live-trade-2027-01-04-ffffffff", "live-trade-2027-01-04", "live-trade-2027-13-04-0a1b2c3d", "other-1"]
)
def test_unknown_answers_are_written_nowhere(tmp_path: Path, name: str, feedback: bool) -> None:
    """실전 폴더가 묻지 않은 요청, 꼴이 틀린 요청의 답은 어디에도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path, feedback=feedback)
    world.ask_both()
    world.press(f"a:{name}")
    assert not list(tmp_path.glob("*/answers/*"))
    assert "답을 적지 않았어요" in world.texts()[-1]


def test_a_request_must_come_from_its_own_folder(tmp_path: Path) -> None:
    """모의의 보낼 함에 든 실전 이름, 실전의 보낼 함에 든 모의 이름은 보내지 않고, 눌러도 답이 남지 않는다.
    실전의 아침 목록(`order_list`)은 `[실전매매]` 머리말로 보내고 보낸 표시를 실전 폴더에만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.paper.post_confirmation(LIVE_ID, f"{LIVE_HEAD} 승인할까요?", expires_at=OPEN)
    world.live.post_confirmation(PAPER_ID, "[모의매매] 승인할까요?", expires_at=OPEN)
    world.live.post_order_list(f"list-{DAY}", ["목록"], expires_at=OPEN)
    world.loop.step()
    assert len(world.sent()) == 1
    assert "실전매매" in world.sent()[0]["text"] and "목록" in world.sent()[0]["text"]
    assert world.live.list_sent(f"list-{DAY}") and not world.paper.list_sent(f"list-{DAY}")
    assert len(list(tmp_path.glob("telegram/failed/*"))) == 1 and len(list(tmp_path.glob("live-telegram/failed/*"))) == 1
    world.press(f"a:{LIVE_ID}")
    assert not list(tmp_path.glob("*/answers/*"))


def test_answers_survive_a_restart_and_expiry(tmp_path: Path) -> None:
    """봇을 다시 켜도 실전의 답을 받는다. 만료 뒤의 답은 만료로 남아 승인이 아니다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.ask_both()
    world.start()
    world.now = OPEN + timedelta(seconds=1)
    world.press(f"a:{LIVE_ID}")
    answer = world.live.read_answer(LIVE_ID)
    assert answer is not None and answer.expired


def test_live_texts_always_say_live(tmp_path: Path) -> None:
    """실전의 보낼 함의 글은 나눈 조각까지 실전의 글머리로 시작하고, 모의의 글은 그대로다. 두 함에 같은 이름의 파일이 있어도 된다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    paper = world.paper.post_text("[모의매매] 모의의 글")
    live = world.live.post_text("머리 없는 글")
    os.replace(live, live.with_name(paper.name))
    world.live.post_text(f"{LIVE_HEAD} 긴 글\n" + "가나다라\n" * 1500)
    world.loop.step()
    texts = world.texts()
    assert texts[0].startswith("[모의매매] 모의의 글") and len(texts) >= 4
    assert all(text.startswith(LIVE_HEAD) and text.count(LIVE_HEAD) == 1 for text in texts[1:])
    assert not list(tmp_path.glob("*/outbox/*"))


def test_halt_stops_both_accounts_and_resume_never_frees_live(tmp_path: Path) -> None:
    """`/halt`는 두 정지 파일을 만든다. `/resume`은 계좌를 물으며, 어떤 말로도 실전을 풀지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    paper, live = tmp_path / "risk" / "HALT", tmp_path / "live-halt" / "HALT"
    assert "모두 멈췄어요" in world.say("/halt 무서워서")
    assert paper.exists() and "무서워서" in live.read_text()
    before = live.read_bytes()
    assert "모두 멈췄어요" in world.say("/halt")  # 이미 켜져 있어도 멈춘 것이다
    for text in ("/resume", "/resume 실전", "/resume live", "/resume 실전 모의", "/resume 모의 실전", "/resume 전부"):
        world.say(text)
        assert paper.exists() and live.read_bytes() == before, text
    assert "긴급 정지: 켜짐" in world.say("/status")
    world.say("/resume 모의")
    assert not paper.exists() and live.read_bytes() == before


@pytest.mark.parametrize("attached", [False, True])
def test_paper_halt_and_resume_leave_the_live_account_alone(tmp_path: Path, attached: bool) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#144-명령"""
    world = World(tmp_path, live=attached)
    if not attached:
        world.environ.pop("ROBOFRAMEWORK_LIVE_HALT_DIR")
        world.environ.pop("ROBOFRAMEWORK_LIVE_TELEGRAM_DIR")
    paper, live = tmp_path / "risk" / "HALT", tmp_path / "live-halt" / "HALT"
    live.write_text("live halt")
    before = live.read_bytes()

    assert "모의매매" in world.say("/paper_halt 점검")
    assert "점검" in paper.read_text() and live.read_bytes() == before
    assert "인자 없이" in world.say("/paper_resume 실전")
    assert paper.exists() and live.read_bytes() == before
    assert "모의매매" in world.say("/paper_resume")
    assert not paper.exists() and live.read_bytes() == before

    live.unlink()
    assert "모의매매" in world.say("/paper_halt")
    assert paper.exists() and not live.exists()


def test_paper_commands_refuse_a_live_bot(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#144-명령"""
    world = World(tmp_path)
    world.environ["ROBOFRAMEWORK_ACCOUNT"] = "live"
    world.start()
    for command in ("/paper_halt", "/paper_resume"):
        assert "모의 계좌에서만" in world.say(command)
    assert world.commands == []


@pytest.mark.parametrize("misconfigured", ["absolute", "live_link", "paper_link", "shared_folder", "live_settings", "other_live_file", "uncertain_live_folder"])
def test_paper_commands_refuse_an_unseparated_halt(tmp_path: Path, misconfigured: str) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#144-명령"""
    world = World(tmp_path)
    paper, live = tmp_path / "risk" / "HALT", tmp_path / "live-halt" / "HALT"
    settings = tmp_path / "risk" / "risk.toml"
    if misconfigured == "live_link":
        live.symlink_to(paper)
    elif misconfigured == "paper_link":
        paper.symlink_to(live)
    elif misconfigured == "shared_folder":
        (tmp_path / "risk" / "stop").symlink_to(live.parent)
        settings.write_text('halt_file = "stop/HALT"')
    elif misconfigured == "live_settings":
        settings.write_text('account = "live"\nhalt_file = "halt/HALT"\n')
    elif misconfigured == "other_live_file":
        another = tmp_path / "live-risk" / "halt" / "HALT"
        another.parent.mkdir(parents=True)
        another.write_text("separate live halt")
        settings.write_text(f'halt_file = "{another}"')
    elif misconfigured == "uncertain_live_folder":
        world.environ["ROBOFRAMEWORK_LIVE_HALT_DIR"] = str(tmp_path / "missing-live-halt")
        world.start()
    else:
        settings.write_text(f'halt_file = "{live}"')

    assert "모의매매" in world.say("/paper_halt")
    assert not paper.exists() and not live.exists()
    if misconfigured == "live_link":
        paper.write_text("sentinel")
    else:
        live.write_text("sentinel")
    before = live.read_bytes()
    assert "모의매매" in world.say("/paper_resume")
    assert live.read_bytes() == before
    if misconfigured == "paper_link":
        assert paper.is_symlink()
    if misconfigured == "other_live_file":
        assert another.read_text() == "separate live halt"


@pytest.mark.parametrize("attached", [False, True])
@pytest.mark.parametrize("halted", [False, True])
def test_live_emergency_commands_only_return_a_mock_notice(tmp_path: Path, attached: bool, halted: bool) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#144-명령"""
    world = World(tmp_path, live=attached)
    paper, live = tmp_path / "risk" / "HALT", tmp_path / "live-halt" / "HALT"
    if halted:
        paper.write_text("paper sentinel")
        live.write_text("live sentinel")
    for command in ("/live_halt", "/live_resume"):
        assert "준비 중" in world.say(command)
    assert world.commands == []
    if halted:
        assert paper.read_text() == "paper sentinel" and live.read_text() == "live sentinel"
    else:
        assert not paper.exists() and not live.exists()
    assert "/live_halt" not in world.say("/help") and "/live_resume" not in world.say("/help")


@pytest.mark.parametrize("broken", ["live", "paper", "both"])
def test_halt_makes_the_other_file_and_shows_the_commands(tmp_path: Path, broken: str) -> None:
    """한쪽 정지 파일을 만들지 못해도 다른 쪽은 만들고, 못 멈춘 쪽의 명령이 글에 그대로 나온다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    if broken != "paper":
        (tmp_path / "live-halt").rmdir()
    if broken != "live":
        (tmp_path / "risk" / "risk.toml").write_text("깨진 = [")
    text = world.say("/halt")
    assert (tmp_path / "live-halt" / "HALT").exists() == (broken == "paper")
    assert (tmp_path / "risk" / "HALT").exists() == (broken == "live")
    lines = text.splitlines()
    assert "멈추지 못했어요!" in lines[0]
    assert ("docker stop roboframework-trading-live-trading-1" in lines) == (broken != "paper")
    assert ("docker stop roboframework-trading-trading-1" in lines) == (broken != "live")
    assert "(가림)" not in text and str(tmp_path) not in text


@is_root
def test_an_unseen_halt_file_is_not_a_halt(tmp_path: Path) -> None:
    """정지 폴더를 볼 수 없으면 `halt`는 "이미 켜짐"이라 하지만, 봇은 멈췄다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    (tmp_path / "live-halt").chmod(0)
    try:
        text = world.say("/halt")
        assert "실제 돈을 멈추지 못했어요!" in text and (tmp_path / "risk" / "HALT").exists()
        assert "긴급 정지: 모름" in world.say("/status")
    finally:
        (tmp_path / "live-halt").chmod(0o700)


def test_halt_survives_errors_of_either_side(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """한쪽이 예외를 내도 다른 쪽을 멈추고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    monkeypatch.setattr(world.loop, "_run_module", lambda *given: (_ for _ in ()).throw(OSError("no process")))
    assert "[모의매매]를 멈추지 못했어요!" in world.say("/halt")
    assert (tmp_path / "live-halt" / "HALT").exists()
    monkeypatch.undo()
    monkeypatch.setattr(telegram_live, "halt", lambda *given, **named: (_ for _ in ()).throw(RuntimeError("bug")))
    assert "실제 돈을 멈추지 못했어요!" in world.say("/halt")
    assert (tmp_path / "risk" / "HALT").exists()
    monkeypatch.setattr(threading.Thread, "start", lambda self: (_ for _ in ()).throw(RuntimeError("no thread")))
    text = world.loop.answer_command("halt", ())
    assert "실제 돈을 멈추지 못했어요!" in text and "[모의매매]는 멈췄어요" in text


def _pipe(path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    os.mkfifo(path)


def _huge(path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"kind": "text", "text": "x", "pad": "가" * 1024 * 1024}))


def _link_to_pipe(path: Path) -> None:
    _pipe(path.parent.parent / "pipe")
    path.parent.mkdir(exist_ok=True)
    path.symlink_to(path.parent.parent / "pipe")


@pytest.mark.parametrize("make", [_pipe, _huge, _link_to_pipe])
@pytest.mark.parametrize("side", ["telegram", "live-telegram"])
def test_a_file_that_never_ends_does_not_hold_the_bot(tmp_path: Path, side: str, make: Callable[[Path], None]) -> None:
    """파이프나 너무 큰 파일이 어느 폴더의 어디에 있어도 봇은 서지 않고 `/halt`와 승인을 다룬다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    world = World(tmp_path)
    world.ask_both()
    folder = tmp_path / side
    (folder / "asked" / f"{LIVE_ID}.json").unlink(missing_ok=True)
    make(folder / "outbox" / "0-1-1.json")
    for path in (folder / "auto_request.json", folder / "asked" / f"{LIVE_ID}.json"):
        _pipe(path)

    def work() -> None:
        assert "모두 멈췄어요" in world.say("/halt")
        world.say("/auto")
        world.press(f"a:{LIVE_ID}", f"a:{PAPER_ID}")

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(20)
    assert not thread.is_alive()
    assert (tmp_path / "risk" / "HALT").exists() and _decision(world.paper, PAPER_ID) == "approved"
    assert [path.name for path in (folder / "failed").iterdir()] == ["0-1-1.json"]
    assert _decision(world.live, LIVE_ID) == (None if side == "live-telegram" else "approved")


def test_many_live_files_are_read_a_part_at_a_time(tmp_path: Path) -> None:
    """실전의 파일이 쌓여도 한 바퀴에 읽는 수가 정해져 있고, 다음 바퀴에 이어서 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    for number in range(130):
        world.live.post_text(f"{LIVE_HEAD} {number}")
    world.loop.step()
    assert len(world.texts()) == 100
    world.loop.step()
    assert len(world.texts()) == 130


def test_a_slow_live_halt_does_not_hold_paper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전의 정지가 끝나지 않아도 모의는 바로 멈추고, 답은 아직 확인하지 못했다고 하며 할 일을 적는다. 또 보내도 스레드는 하나다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world, let_go = World(tmp_path), threading.Event()
    monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 0.05)
    reasons: list[str] = []

    def halt(self: LiveDesk, reason: str, now: datetime) -> bool:
        reasons.append(reason)
        return let_go.wait(30) and real(self, reason, now)

    real = LiveDesk.halt
    monkeypatch.setattr(LiveDesk, "halt", halt)
    try:
        started = time.monotonic()
        for _ in range(4):
            text = world.say("/halt")
            assert "아직 확인하지 못했어요" in text and "실제 돈을 멈추지 못했어요" not in text and "모두 멈췄어요" not in text
            assert "docker stop roboframework-trading-live-trading-1" in text and "trading-trading-1" not in text
        assert (tmp_path / "risk" / "HALT").exists() and time.monotonic() - started < 15
        assert len(reasons) == 1 and [thread.name for thread in threading.enumerate()].count("live-halt") == 1
        (tmp_path / "risk" / "risk.toml").write_text("망가짐")
        text = world.say("/halt")
        assert "아직 확인하지 못했어요" in text and "[모의매매]는 멈추지 못했어요!" in text
        assert "docker stop roboframework-trading-trading-1" in text
    finally:
        let_go.set()
    monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 10.0)
    # 기다리던 여러 번은 새 정지 한 번으로 모인다. 마지막 것이 거기 모였는지는 때에 달렸다.
    assert "아직" not in world.say("/halt 다시") and len(reasons) in (2, 3)


def _wait_for(is_so: Callable[[], bool]) -> None:
    end = time.monotonic() + 10
    while not is_so() and time.monotonic() < end:
        time.sleep(0.005)
    assert is_so()


@pytest.mark.parametrize("is_second_quick", [True, False])
def test_an_earlier_live_halt_does_not_answer_a_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_second_quick: bool
) -> None:
    """앞의 정지가 멈춘 뒤 풀렸으면, 그것을 기다린 /halt는 새로 멈춘다. 새 정지가 늦으면 멈췄다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world, gates = World(tmp_path), [threading.Event(), threading.Event()]
    real, calls = LiveDesk.halt, []
    path = tmp_path / "live-halt" / "HALT"

    def halt(self: LiveDesk, reason: str, now: datetime) -> bool:
        gate = gates[len(calls)]
        calls.append(reason)
        assert gate.wait(30)
        done = real(self, reason, now)
        if len(calls) == 1:
            path.unlink()  # 멈춘 바로 뒤에 다른 곳에서 풀었다
        return done

    monkeypatch.setattr(LiveDesk, "halt", halt)
    monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 0.05)
    try:
        assert "아직 확인하지 못했어요" in world.say("/halt 하나")
        run = world.loop._run_module

        def slow(*given: Any) -> CommandResult:
            gates[0].set()
            if is_second_quick:
                gates[1].set()
                _wait_for(path.exists)
            else:
                _wait_for(lambda: len(calls) == 2)
            return run(*given)

        monkeypatch.setattr(world.loop, "_run_module", slow)
        monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 10.0 if is_second_quick else 0.05)
        text = world.say("/halt 둘")
        assert calls == ["telegram: 하나", "telegram: 둘"] and path.exists() is is_second_quick
        assert ("모두 멈췄어요" if is_second_quick else "아직 확인하지 못했어요") in text
    finally:
        for gate in gates:
            gate.set()


@pytest.mark.parametrize("error", [SystemExit(1), KeyboardInterrupt(), GeneratorExit(), RuntimeError("x")])
def test_a_live_halt_that_died_does_not_answer_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    """실전의 정지가 어떻게 끝났든 멈추지 못했다고 바로 답하고, 다음 /halt는 실전을 새로 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world, real, calls = World(tmp_path), LiveDesk.halt, []

    def halt(self: LiveDesk, reason: str, now: datetime) -> bool:
        calls.append(reason)
        if len(calls) < 3:
            raise error
        return real(self, reason, now)

    monkeypatch.setattr(LiveDesk, "halt", halt)
    for _ in range(2):
        text = world.say("/halt")
        assert "실제 돈을 멈추지 못했어요" in text and "아직" not in text and (tmp_path / "risk" / "HALT").exists()
    assert "모두 멈췄어요" in world.say("/halt") and (tmp_path / "live-halt" / "HALT").exists() and len(calls) == 3


@pytest.mark.parametrize("is_answered_later", [False, True])
def test_a_live_halt_that_fails_late_is_told_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_answered_later: bool
) -> None:
    """확인하지 못했다고 답한 정지가 뒤늦게 실패하면 한 번 알린다. 그 뒤의 /halt가 멈췄다고 답했으면 옛 실패를 말하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world, let_go = World(tmp_path), threading.Event()
    real, calls = LiveDesk.halt, []

    def halt(self: LiveDesk, reason: str, now: datetime) -> bool:
        calls.append(reason)
        return real(self, reason, now) if len(calls) > 1 else not let_go.wait(30)

    monkeypatch.setattr(LiveDesk, "halt", halt)
    monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 0.05)
    try:
        assert "아직 확인하지 못했어요" in world.say("/halt")
        world.loop.halt_round()
        assert list(world.paper.outbox()) == []
    finally:
        let_go.set()
    _wait_for(world.loop._late_stops[0].is_done.is_set)
    if is_answered_later:
        monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 10.0)
        assert "모두 멈췄어요" in world.say("/halt")
        world.loop.halt_round()
        assert list(world.paper.outbox()) == []
        return
    with monkeypatch.context() as patch:
        patch.setattr(TelegramFolder, "post_text", lambda *given, **more: (_ for _ in ()).throw(OSError(28, "full")))
        world.loop.halt_round()
    for _ in range(3):
        world.loop.halt_round()
    (item,) = world.paper.outbox()
    assert item.content is not None and item.content["halts"] == {"live": False}
    assert item.content["text"].startswith("[실전매매] 실제 돈을 멈추지 못했어요!")
    assert "docker stop roboframework-trading-live-trading-1" in item.content["text"]


@pytest.mark.parametrize("texts", [99, 100, 350])
def test_a_request_is_picked_before_piled_up_texts(tmp_path: Path, texts: int) -> None:
    """보내지지 않는 글이 쌓여도 확인 요청을 먼저 보낸다. 요청이 글보다 먼저 있었든 뒤에 있었든 같다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    ask = f"{LIVE_HEAD} 실제 돈으로 하는 주문이에요. 승인할까요?"
    for number in range(texts):
        world.live.post_text(f"글 {number}")
    world.live.post_confirmation(LIVE_ID, ask, expires_at=OPEN)
    desk = world.loop._live
    assert desk is not None
    for _ in range(3):
        items = desk.items()
        assert len(items) == 100 and items[0].content is not None and items[0].content["kind"] == "confirmation"
        assert [item.content["text"] for item in items[1:4] if item.content] == ["글 0", "글 1", "글 2"]
    world.loop.step()
    assert world.buttons() == [("실전 승인", f"a:{LIVE_ID}")]


def test_an_old_request_under_new_texts_is_found_in_later_rounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """가운데 묻힌 요청도 몇 바퀴 안에 찾는다. 읽지 못하던 파일은 읽히면 요청인 줄 안다. 한 번에 읽는 수에는 한도가 있다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    for number in range(400):
        if number == 180:
            asked = world.live.post_confirmation(LIVE_ID, f"{LIVE_HEAD} 승인할까요?", expires_at=OPEN)
        world.live.post_text(f"글 {number}")
    content = asked.read_text()
    asked.write_text("{")
    desk = world.loop._live
    assert desk is not None
    reads: list[Path] = []
    real = telegram_folder.read_small_text
    monkeypatch.setattr(telegram_folder, "read_small_text", lambda path: (reads.append(path), real(path))[1])
    for _ in range(5):
        reads.clear()
        assert all(item.path != asked for item in desk.items())
        assert len(reads) <= 200
    asked.write_text(content)
    assert desk.items()[0].path == asked
    asked.unlink()
    assert all(item.path != asked for item in desk.items()) and asked.name not in desk._asks


@pytest.mark.parametrize("feedback", [False, True])
def test_a_deep_live_answer_does_not_stop_the_bot(tmp_path: Path, feedback: bool) -> None:
    """너무 깊은 답 파일이 먼저 있어도 봇은 서지 않고, 적었다고 하지 않으며, 모의의 답은 적는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path, feedback=feedback)
    world.ask_both()
    path = tmp_path / "live-telegram" / "answers" / f"{LIVE_ID}.json"
    path.parent.mkdir()
    path.write_text("[" * 200_000)
    world.press(f"a:{LIVE_ID}", f"a:{PAPER_ID}")
    assert "답을 적지 않았어요" in world.texts()[-1] and _decision(world.paper, PAPER_ID) == "approved"
    assert path.read_text() == "[" * 200_000
    with pytest.raises(AnswerFileError):
        world.live.read_answer_checked(LIVE_ID)
    with pytest.raises(RecursionError):
        world.live.read_answer(LIVE_ID)


def test_only_small_regular_files_are_read(tmp_path: Path) -> None:
    """쓰는 쪽이 열려 있는 파이프, 폴더, 한도보다 1바이트 큰 파일은 OSError이고 한도까지의 파일은 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    pipe, exact, large = tmp_path / "pipe", tmp_path / "exact", tmp_path / "large"
    os.mkfifo(pipe)
    exact.write_text("a" * 1024 * 1024)
    large.write_text("a" * (1024 * 1024 + 1))
    writer = os.open(pipe, os.O_RDWR)
    try:
        os.write(writer, b"{}")
        for path in (pipe, tmp_path, large):
            with pytest.raises(OSError):
                read_small_text(path)
    finally:
        os.close(writer)
    assert len(read_small_text(exact)) == 1024 * 1024


@pytest.mark.parametrize("how", ["absolute", "live_link", "paper_link", "folder_link"])
def test_one_halt_file_for_both_is_not_a_live_halt(tmp_path: Path, how: str) -> None:
    """두 정지 파일이 같은 파일이면 모의는 멈추되 실전을 멈췄다고 하지 않고, `/resume 모의`는 지우지 않는다. 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    world = World(tmp_path)
    paper, live, settings = tmp_path / "risk" / "HALT", tmp_path / "live-halt" / "HALT", tmp_path / "risk" / "risk.toml"
    if how == "absolute":
        settings.write_text(f'halt_file = "{live}"')
    elif how == "live_link":
        live.symlink_to(paper)
    elif how == "paper_link":
        paper.symlink_to(live)
    else:
        (tmp_path / "risk" / "stop").symlink_to(tmp_path / "live-halt")
        settings.write_text('halt_file = "stop/HALT"')
    world.loop.step()
    world.loop.step()
    assert sum("같은 파일" in text for text in world.texts()) == 1
    if how in ("live_link", "paper_link"):
        paper.touch()  # 이미 걸린 정지. 이어진 채로 남는다
    text = world.say("/halt")
    assert "실제 돈을 멈추지 못했어요!" in text and "docker stop roboframework-trading-trading-1" not in text
    before = live.stat().st_ino
    assert "풀지 않았어요" in world.say("/resume 모의")
    assert live.stat().st_ino == before
    assert ("roboframework.risk", "resume") not in world.commands


@pytest.mark.parametrize("name", ["outbox", "answers"])
def test_linked_folders_of_two_accounts_are_not_used(tmp_path: Path, name: str) -> None:
    """실전의 `outbox`나 `answers`가 모의의 것과 이어져 있으면 실전의 것으로 보내지 않고 알린다. 모의는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    (tmp_path / "telegram" / name).mkdir()
    (tmp_path / "live-telegram" / name).symlink_to(tmp_path / "telegram" / name)
    world.paper.post_text("모의의 글")
    world.loop.step()
    world.loop.step()
    texts = world.texts()
    assert sum("모의의 것과 같은 곳" in text for text in texts) == 1
    assert sum(text.startswith("모의의 글") for text in texts) == 1 and not any(f"{LIVE_HEAD} 모의의" in text for text in texts)


def test_auto_off_goes_to_both_and_on_only_to_paper(tmp_path: Path) -> None:
    """`/auto off`는 두 폴더에, 계좌를 적으면 그쪽에만 넘긴다. 켜기는 실전에 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)

    def taken() -> tuple[object, object]:
        found = []
        for folder in (world.paper, world.live):
            request = folder.take_auto_request()
            found.append(None if request is None else (request.enabled, request.reason))
            folder.finish_auto_request()
        return found[0], found[1]

    text = world.say("/auto off 쉬자")
    assert "끄라고 맡겼어요" in text and text.count("30초") == text.count("/halt") == 1 and "껐어요" not in text
    assert "처리를 기다리는 요청: 끄기" in world.say("/auto")
    assert taken() == ((False, "쉬자"), (False, "쉬자"))
    world.say("/auto off 모의 이유")
    assert taken() == ((False, "이유"), None)
    text = world.say("/auto off 실전")
    assert "실제 돈의 자동 투자를 끄라고 맡겼어요" in text and "/halt" in text
    assert taken() == (None, (False, None))
    world.say("/auto on")
    assert taken() == ((True, None), None)
    assert "텔레그램에서 켤 수 없어요" in world.say("/auto on 실전")
    assert taken() == (None, None)
    (tmp_path / "live-telegram").rename(tmp_path / "gone")
    for order in ("/auto off", "/auto off 실전"):
        text = world.say(order)
        assert "실제 돈의 자동 투자를 끄라고 맡기지 못했어요!" in text
        assert "docker stop roboframework-trading-live-trading-1" in text.splitlines()
    assert world.paper.peek_auto_request() is not None


def test_a_missing_live_folder_is_told_once_and_paper_goes_on(tmp_path: Path) -> None:
    """실전 폴더가 사라져도 모의의 보내기, 답, 정지는 그대로다. 한 번 알리고, 풀렸다 다시 막히면 또 알린다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.ask_both()
    (tmp_path / "live-telegram").rename(tmp_path / "gone")
    for _ in range(3):
        world.loop.step()
    problems = [text for text in world.texts() if "쓸 수 없어요" in text]
    assert len(problems) == 1 and problems[0].startswith(LIVE_HEAD)
    world.press(f"a:{LIVE_ID}", f"a:{PAPER_ID}")
    assert _decision(world.paper, PAPER_ID) == "approved" and not (tmp_path / "live-telegram").exists()
    assert "답을 적지 않았어요" in world.texts()[-1]
    (tmp_path / "gone").rename(tmp_path / "live-telegram")
    world.loop.step()
    (tmp_path / "live-telegram").rename(tmp_path / "gone")
    world.loop.step()
    assert sum("쓸 수 없어요" in text for text in world.texts()) == 2


@is_root
@pytest.mark.parametrize("closed", ["live-telegram", "live-telegram/outbox", "live-telegram/answers"])
@pytest.mark.parametrize("mode", [0o000, 0o500])
def test_an_unusable_live_folder_sends_nothing_of_live(tmp_path: Path, closed: str, mode: int) -> None:
    """읽거나 쓸 수 없는 실전 폴더의 것은 보내지 않는다(답을 적을 수 없으므로). 모의의 것은 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    (tmp_path / "live-telegram" / "answers").mkdir()
    world.live.post_text(f"{LIVE_HEAD} 글")
    world.paper.post_text("모의의 글")
    (tmp_path / closed).chmod(mode)
    try:
        for _ in range(3):
            world.loop.step()
        assert [text for text in world.texts() if "쓸 수 없어요" not in text][0].startswith("모의의 글")
        assert len(world.texts()) == 2
    finally:
        (tmp_path / closed).chmod(0o700)
    world.loop.step()
    assert world.texts()[-1].startswith(f"{LIVE_HEAD} 글")


@is_root
def test_broken_live_files_do_not_stop_the_bot(tmp_path: Path) -> None:
    """실전의 보낼 함에 너무 깊은 파일이 있거나 폴더의 위를 볼 수 없어도 모의의 승인은 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.live.post_text("글").write_text("[" * 200_000)
    hidden = tmp_path / "hidden"
    (hidden / "halt").mkdir(parents=True)
    world.environ["ROBOFRAMEWORK_LIVE_HALT_DIR"] = str(hidden / "halt")
    world.start()
    hidden.chmod(0)
    try:
        world.paper.post_confirmation(PAPER_ID, "[모의매매] 승인할까요?", expires_at=OPEN)
        world.loop.step()
        world.press(f"a:{PAPER_ID}")
        assert _decision(world.paper, PAPER_ID) == "approved"
    finally:
        hidden.chmod(0o700)


def test_a_sent_file_that_cannot_be_removed_is_not_sent_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전의 보낸 파일을 지우지 못해도 바퀴마다 다시 보내지 않고 봇도 죽지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.live.post_text(f"{LIVE_HEAD} 글")
    monkeypatch.setattr(TelegramFolder, "remove", lambda self, item: (_ for _ in ()).throw(OSError("read-only")))
    for _ in range(3):
        world.loop.step()
    assert len(world.texts()) == 1


def test_a_request_that_cannot_be_marked_is_not_asked(tmp_path: Path) -> None:
    """물었다고 적지 못하면 실전의 확인 요청을 보내지 않고, 뒤의 글과 모의의 일은 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    (tmp_path / "live-telegram" / "asked").mkdir()
    real = LiveDesk.mark_asked
    LiveDesk.mark_asked = lambda self, name, at: (_ for _ in ()).throw(OSError("full"))  # type: ignore[method-assign]
    try:
        world.ask_both()
        world.live.post_text(f"{LIVE_HEAD} 뒤의 글")
        world.loop.step()
        assert world.buttons() == [("승인", f"a:{PAPER_ID}")] and world.texts()[-1].startswith(f"{LIVE_HEAD} 뒤의 글")
    finally:
        LiveDesk.mark_asked = real  # type: ignore[method-assign]
    world.seconds += 10
    world.loop.step()
    assert world.buttons()[-1] == ("실전 승인", f"a:{LIVE_ID}")


@pytest.mark.parametrize(
    "change",
    [
        {"ROBOFRAMEWORK_LIVE_HALT_DIR": ""},
        {"ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": ""},
        {"ROBOFRAMEWORK_LIVE_HALT_DIR": "relative"},
        {"ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": "telegram"},
        {"ROBOFRAMEWORK_LIVE_HALT_DIR": "risk"},
    ],
)
def test_wrong_live_settings_do_not_stop_the_bot(tmp_path: Path, change: dict[str, str]) -> None:
    """실전의 설정이 틀리거나 모의와 같은 곳이어도 봇은 뜨고 한 번 알리며, 모의는 그대로다. 실전을 멈췄다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path)
    world.environ |= {name: str(tmp_path / value) if value in ("telegram", "risk") else value for name, value in change.items()}
    world.start()
    world.paper.post_confirmation(PAPER_ID, "[모의매매] 승인할까요?", expires_at=OPEN)
    world.loop.step()
    world.loop.step()
    assert sum("쓸 수 없어요" in text for text in world.texts()) == 1
    world.press(f"a:{PAPER_ID}")
    assert _decision(world.paper, PAPER_ID) == "approved"
    is_halt = "ROBOFRAMEWORK_LIVE_HALT_DIR" in change
    assert ("실제 돈을 멈추지 못했어요!" in world.say("/halt")) == is_halt
    assert (tmp_path / "risk" / "HALT").exists()


def test_texts_reach_only_the_paper_account(tmp_path: Path) -> None:
    """글 받기를 켠 봇에 적은 글은 모의의 폴더에만 남는다. 실전 폴더의 바이트는 하나도 바뀌지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path, feedback=True)
    world.ask_both()
    before = _files(tmp_path / "live-telegram") | _files(tmp_path / "live-halt")
    for text in ("실전 전부 팔아줘", "실전 승인"):
        world.say(text)
    assert _files(tmp_path / "live-telegram") | _files(tmp_path / "live-halt") == before
    assert _decision(world.live, LIVE_ID) is None


def test_without_live_settings_the_bot_is_as_before(tmp_path: Path) -> None:
    """실전의 변수가 없으면 창구도 없고 그 모듈을 가져오지 않는다. 명령의 답은 앞의 글 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world = World(tmp_path, live=False)
    for empty in ({}, {"ROBOFRAMEWORK_LIVE_TELEGRAM_DIR": " ", "ROBOFRAMEWORK_LIVE_HALT_DIR": ""}):
        assert LiveDesk.from_env(empty, world.paper) is None
    world.paper.post_confirmation(PAPER_ID, "승인할까요?", expires_at=OPEN)
    world.loop.step()
    assert world.buttons() == [("승인", f"a:{PAPER_ID}")]
    assert world.say("/halt 까닭") == "[긴급 정지]\nhalt ran"
    assert world.say("/resume") == "[긴급 정지 끄기]\nresume ran"
    assert world.commands == [
        ("roboframework.risk", "halt", "--reason", "telegram: 까닭"), ("roboframework.risk", "resume"),
    ]  # fmt: skip
    assert world.say("/auto off 실전").startswith("[자동 투자] 요청을 매매 서비스에 넘겼다.")
    request = world.paper.peek_auto_request()
    assert request is not None and request.reason == "실전"
    world.press(f"a:{LIVE_ID}", f"a:{PAPER_ID}")
    assert [path.name for path in tmp_path.glob("*/answers/*")] == [f"{PAPER_ID}.json"]
    assert not list((tmp_path / "live-telegram").iterdir()) and not list((tmp_path / "live-halt").iterdir())
    code = (
        "import sys\nimport roboframework.services.cli, roboframework.services.telegram_service, roboframework.services.trading\n"
        "assert not {'roboframework.services.telegram_live', 'roboframework.services.trading_live'} & set(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_the_bot_command_reads_the_live_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`run telegram`이 두 변수로 창구를 만들어 고리에 준다. 변수가 없으면 주지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    from roboframework.services import telegram_service
    from roboframework.services.cli import main

    given: list[object] = []

    class Loop(telegram_service.BotLoop):
        def __init__(self, *args: Any, **named: Any) -> None:
            given.append(named["live"])
            super().__init__(*args, **named)

    monkeypatch.setattr(telegram_service, "BotLoop", Loop)
    (tmp_path / "telegram").mkdir()
    stop = threading.Event()
    stop.set()
    environ = {
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram"), "TELEGRAM_BOT_TOKEN": "123456:test-token-not-real",
        "TELEGRAM_CHAT_ID": str(CHAT), "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "none.key"), "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "none.json"),
    }  # fmt: skip
    assert main(["run", "telegram"], environ=environ, stop=stop) == 0
    assert main(["run", "telegram"], environ={**environ, "ROBOFRAMEWORK_LIVE_HALT_DIR": "/x"}, stop=stop) == 0
    assert given[0] is None and isinstance(given[1], LiveDesk)


def test_the_overlay_gives_only_two_folders_to_the_bot() -> None:
    """덧붙임 구성은 봇에만 둘을 붙인다. 계좌 폴더, 한도, 허가, 키는 없다. 다른 구성은 이 변수를 모른다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    files = {path.name: path.read_text(encoding="utf-8") for path in (ROOT / "deploy").glob("*.yaml")}
    name = "compose.trading.live-telegram.yaml"
    wanted = {"ROBOFRAMEWORK_LIVE_TELEGRAM_DIR", "ROBOFRAMEWORK_LIVE_HALT_DIR"}
    others = {file for file, text in files.items() if any(word in text for word in wanted)} - {name}
    assert others == {"compose.trading-live.yaml"}  # 실전 매매 서비스의 구성. 정지 파일의 폴더를 읽기만 한다
    text = files[name]
    assert [line for line in text.splitlines() if line.startswith("  ") and not line.startswith("   ")] == ["  telegram:"]
    assert text.count("type: bind") == text.count("create_host_path: false") == 2 and "read_only" not in text
    assert set(re.findall(r"ROBOFRAMEWORK_[A-Z_]+", text)) == wanted


# ---- 실전 매매 서비스(13.15). 설정이 막아 뜨지 않으므로 고리를 바로 만든다.


class Trading:
    """실전으로 정한 매매 고리 하나와 가짜 주문 명령.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """

    def __init__(self, root: Path, account: str | None = "live") -> None:
        for name in ("account", "targets", "messages", "ledger"):
            (root / name).mkdir()
        self.environ = {"ROBOFRAMEWORK_ACCOUNT": "live", "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(root / "ledger")}
        (root / "holidays.json").write_text(json.dumps({"2027": []}))
        (root / "risk.toml").write_text("")
        (root / "account").chmod(0o700)  # 남이 쓸 수 있는 폴더는 엔진이 잠긴 것으로 본다
        self.settings = TradingServiceSettings(
            trading_dir=root / "account", targets_dir=root / "targets", risk_settings=root / "risk.toml",
            telegram_dir=root / "messages", holidays_file=root / "holidays.json", approval_days=0, account=account,
        )  # fmt: skip
        self.now = NOW
        self.rounds: list[tuple[str, ...]] = []
        self.code = 0
        self.stdout = self.stderr = ""
        self.has_orders, self.dies, self.status = True, False, ""
        self.folder = TelegramFolder(root / "messages")
        self.restart()

    def restart(self) -> None:
        self.loop = TradingLoop(self.settings, self.run, threading.Event(), clock=lambda: self.now, background=lambda work: work(),
                                environ=self.environ)

    def targets(self, text: str) -> str:
        """그날의 목표를 두고 실전 요청의 이름을 돌려준다."""
        content = json.dumps({"account": "live", "text": text})
        (self.settings.targets_dir / f"{DAY}.json").write_text(content)
        path = result_path(self.settings.targets_dir, DAY)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"day": str(DAY), "status": "done", "file": f"{DAY}.json", "account": "live"}))
        return f"live-trade-{DAY}-{hashlib.sha256(content.encode()).hexdigest()[:8]}"

    def run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        """시험 회차는 미리 보기를 쓰고, 진짜 회차는 부른 것만 적는다."""
        if "--dry-run" in args and self.code == 0:
            order = {"side": "buy", "quantity": "3", "price": "72000", "amount": "216000", "held_before": "0",
                     "target_weight": "0.02"}  # fmt: skip
            Path(args[args.index("--preview-out") + 1]).write_text(json.dumps({
                "format": "roboframework.order-preview", "format_version": 1, "day": str(DAY), "price_day": "2027-01-01",
                "attempt": 33, "equity": "10000000", "cash_before": "10000000", "cash_after": "9000000", "target_cash": "0.1",
                "orders": [order | {"symbol": "005930", "approved": True, "reasons": []},
                           order | {"symbol": "000660", "approved": False, "reasons": ["order_value"]}],
                "unfilled": [], "issues": [],
            } | ({} if self.has_orders else {"orders": []})))  # fmt: skip
        elif "--dry-run" not in args and args[0] == "run":
            self.rounds.append(tuple(args))
            if self.dies:
                raise KeyboardInterrupt
            if self.status:
                record = {"at": self.now.isoformat(), "status": self.status, "message": "run already started"}
                (self.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
        return CommandResult(self.code, self.stdout, self.stderr)

    def at(self, moment: datetime) -> None:
        self.now = moment
        self.loop.tick()

    def outbox(self) -> list[dict]:
        return [item.content or {} for item in self.folder.outbox()]


def _guard(trading: Trading) -> LiveGuard:
    from decimal import Decimal

    permit = LivePermit(level=PermitLevel.ASK, max_account_value=Decimal(10**7), first=DAY, until=DAY)
    # leaving은 엔진이 막 더하는 칸이다(EngineLive.md 7.2). 없는 판에서도 돈다.
    more: dict[str, Any] = {"leaving": lambda: None} if hasattr(LiveInputs, "leaving") else {}
    inputs = LiveInputs(permit=lambda: permit, wrong_account=lambda: None, **more)
    settings = trading.settings
    return LiveGuard(
        paths=AccountPaths(settings.trading_dir), inputs=inputs, holidays=settings.holidays_file, telegram=settings.telegram_dir
    )


@pytest.mark.parametrize(("press", "orders"), [("a", 1), ("r", 0), (None, 0)])
def test_the_live_loop_asks_and_reads_its_own_answer(tmp_path: Path, press: str | None, orders: int) -> None:
    """실전 고리가 묻고, 진짜 봇이 보내고 답을 쓰고, 주문 명령의 검사까지 같은 이름과 파일로 이어진다. 승인한 날 수와 상관없이 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading, bot_root = Trading(tmp_path), tmp_path / "bot"
    bot_root.mkdir()
    world = World(bot_root)
    world.environ["ROBOFRAMEWORK_LIVE_TELEGRAM_DIR"] = str(trading.settings.telegram_dir)
    world.start()
    name = trading.targets("첫째")
    trading.at(NOW - timedelta(minutes=30))
    trading.at(NOW)
    listing, ask = trading.outbox()
    assert listing["text"].startswith(LIVE_HEAD) and "000660" in listing["text"]
    assert ask["request_id"] == name and account_of_request(name) == "live"
    assert ask["text"].startswith(f"{LIVE_HEAD} 실제 돈으로 하는") and "005930 3주" in ask["text"] and "000660" not in ask["text"]
    assert "글로" not in ask["text"]
    world.loop.step()
    assert world.buttons() == [("실전 승인", f"a:{name}")]
    world.now = NOW + timedelta(minutes=5)
    if press is not None:
        world.press(f"{press}:{name}")
    trading.at(OPEN + timedelta(minutes=1))
    assert len(trading.rounds) == orders
    digest = hashlib.sha256((trading.settings.targets_dir / f"{DAY}.json").read_bytes()).hexdigest()
    refusal = _guard(trading).refusal(now=trading.now, targets_sha256=digest, cash_only=False, dry_run=False)
    assert (refusal is None) == bool(orders)
    texts = [item["text"] for item in trading.outbox()]
    assert texts and all(text.startswith(LIVE_HEAD) for text in texts)
    state = json.loads((trading.settings.trading_dir / "service" / "days" / f"{DAY}.json").read_text())
    assert state["account"] == "live"


def _lock(trading: Trading, *, is_running: bool = False) -> LiveStop:
    paths = AccountPaths(trading.settings.trading_dir)
    paths.account_file.write_text("{}")
    stop = LiveStop(paths)
    if is_running:
        assert stop.arm(f"{DAY}-daily", OPEN)
    else:
        stop.lock("run-1", "place_failed", "order of 12345678-01 failed", NOW - timedelta(days=1))
    return stop


@pytest.mark.parametrize("has_orders", [True, False])
def test_a_locked_morning_shows_the_list_without_asking(tmp_path: Path, has_orders: bool) -> None:
    """잠긴 아침: 목록은 보이고, 나가지 않는다는 말과 까닭과 푸는 법을 적고, 단추 없이 그날을 끝낸다. 그날 풀어도 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.has_orders = has_orders
    name = trading.targets("첫째")
    stop = _lock(trading)
    trading.at(NOW)
    listing, told = trading.outbox()
    assert {listing["kind"], told["kind"]} == {"text"} and not {"request_id", "offer"} & {*listing, *told}
    lines = listing["text"].splitlines()
    assert lines[0].startswith(f"{LIVE_HEAD} {DAY} 주문 목록") and lines[1].startswith("실전이 잠겨 있어 이 주문은 나가지 않아요.")
    assert ("005930 매수 3주" in listing["text"]) is has_orders and ("주문 없음" in listing["text"]) is not has_orders
    assert told["text"].startswith(f"{LIVE_HEAD} {DAY} 실전이 잠겨 있어 오늘은 주문하지 않아요.")
    assert "place_failed: order of (가림) failed" in told["text"] and "live clear --reason" in told["text"]
    assert "12345678" not in told["text"] and "승인할까요" not in told["text"]
    assert not AccountPaths(trading.settings.trading_dir).live_request_file(name).exists()
    stop.clear("보았다", NOW)
    trading.restart()
    for minutes in (1, 61, 62):
        trading.at(NOW + timedelta(minutes=minutes))
    assert trading.rounds == [] and len(trading.outbox()) == 2


def test_a_failed_preview_of_a_locked_day_says_it_is_locked(tmp_path: Path) -> None:
    """잠긴 날의 미리 보기가 실패해도 잠긴 것을 말한다. 엔진이 메시지 뒤에 이은 잠금의 글은 그대로 옮기지 않고, 오류 줄은 가린다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    said = {}
    refused = "run None: live_refused (dry run), exit code 1\nprices from x\nmessage: there is no live permit"
    for name, out, error in (
        ("permit", f"{refused}; live trading is locked since x: y: 12345678-01; no order goes out until live clear\n", ""),
        ("down", "", f"stopped: BrokerError: account 12345678-01 {'x ' * 400}\n"),
    ):
        (tmp_path / name).mkdir()
        trading = Trading(tmp_path / name)
        trading.targets("첫째")
        trading.code, trading.stdout, trading.stderr = 1, out, error
        _lock(trading)
        trading.at(NOW)
        (item,) = trading.outbox()
        said[name] = item["text"]
        assert said[name].count("실전이 잠겨 있어요.") == 1 and "12345678" not in said[name] and len(said[name]) < 900
        assert "live trading is locked" not in said[name] and "place_failed" in said[name]
    assert "there is no live permit\n" in said["permit"] and "BrokerError: account (가림)" in said["down"]


@pytest.mark.parametrize("is_locked", [True, False])
def test_a_round_that_already_ran_says_orders_may_be_out(tmp_path: Path, is_locked: bool) -> None:
    """주문 도중 서비스와 명령이 함께 죽었다 다시 켜진 날. 종료 코드가 0이어도 주문이 나갔을 수 있다는 것과 잠금을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.telegram_folder import StoredAnswer

    trading = Trading(tmp_path)
    name = trading.targets("첫째")
    trading.at(NOW)
    trading.folder.write_answer(StoredAnswer(request_id=name, decision="approved", expired=False, answered_at=NOW))
    trading.dies = True
    with pytest.raises(KeyboardInterrupt):
        trading.at(OPEN + timedelta(minutes=1))
    if is_locked:
        _lock(trading, is_running=True)
    trading.dies = False
    trading.status = "already_ran"
    trading.restart()
    trading.at(OPEN + timedelta(minutes=3))
    text = trading.outbox()[-1]["text"]
    assert "주문 결과: already_ran (종료 코드 0)" in text and "주문이 나갔을 수 있어요" in text and "증권사 앱에서" in text
    assert ("실전이 잠겨 있어요" in text, "잠기지 않았어요" in text) == (is_locked, not is_locked)
    assert (f"{DAY}-daily 이 끝나지 않은 채" in text) is is_locked and text.count("까닭:") == is_locked


def test_a_quiet_evening_still_says_it_is_locked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """저녁의 체결 적기가 탈 없이 끝나도 잠겨 있으면 한 번 말한다. 두지 못했으면 다시 하고, 잠기지 않았으면 말이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    evening = OPEN + timedelta(hours=10)
    for name in ("free", "locked", "full"):
        (tmp_path / name).mkdir()
        trading = Trading(tmp_path / name)
        if name != "free":
            _lock(trading)
        with monkeypatch.context() as patch:
            if name == "full":
                patch.setattr(TelegramFolder, "post_text", lambda *args, **more: (_ for _ in ()).throw(OSError("full")))
            trading.loop._clock = lambda: evening
            trading.loop._after_close(DAY)
        state = trading.loop._days.read(DAY).after_close or {}
        assert (state["status"], state["fills"], state["attempts"]) == ("done", 0, 1)
        trading.loop._clock = lambda: evening + timedelta(minutes=40)
        trading.loop._after_close(DAY)
        texts = [item["text"] for item in trading.outbox()]
        assert len(texts) == (name != "free")
        for text in texts:
            assert text.startswith(f"{LIVE_HEAD} {DAY} 오늘의 체결은 적었다.\n실전이 잠겨 있어요.") and "place_failed" in text
        assert (trading.loop._days.read(DAY).after_close or {})["status"] == "done"


def test_an_evening_that_was_missed_says_it_is_locked_once(tmp_path: Path) -> None:
    """체결을 한 번도 적지 못한 채 저녁이 지났어도 잠겨 있으면 한 번 말한다. 잠기지 않았으면 앞과 같이 말이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    for name, is_locked in (("free", False), ("locked", True)):
        (tmp_path / name).mkdir()
        trading = Trading(tmp_path / name)
        if is_locked:
            _lock(trading)
        trading.loop._clock = lambda: OPEN.replace(hour=23, minute=50)
        for _ in range(2):
            trading.loop._after_close(DAY)
        texts = [item["text"] for item in trading.outbox()]
        assert len(texts) == is_locked and all("체결을 적지 못했다.\n실전이 잠겨 있어요." in text for text in texts)


def _refuse(*args: object, **more: object) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("hour", [16, 23])
@pytest.mark.parametrize("fills", [0, 1])
def test_the_evening_notice_is_sent_exactly_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hour: int, fills: int) -> None:
    """저녁의 글은 보낼 때까지 다시 하고, 보낸 뒤에는 다시 켜도 또 보내지 않는다. 22시 뒤의 글도, 체결을 끝내 적지 못한 글도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    _lock(trading)
    trading.code = fills
    trading.now = OPEN.replace(hour=hour)
    with monkeypatch.context() as patch:
        patch.setattr(TelegramFolder, "post_text", _refuse)
        for _ in range(5):
            trading.at(trading.now + timedelta(minutes=31 if hour == 16 else 1))
    assert trading.outbox() == []
    for _ in range(3):
        trading.at(trading.now + timedelta(minutes=1))
        trading.restart()
    (text,) = [item["text"] for item in trading.outbox() if "늦게 켜져" not in item["text"] and "목표가" not in item["text"]]
    first = "체결을 적지 못했다" if hour == 23 else "마치지 못했다(4번" if fills else "체결은 적었다"
    assert first in text and text.count("실전이 잠겨 있어요.") == 1


@pytest.mark.parametrize("fills", [0, 1])
def test_an_unwritable_state_does_not_repeat_the_evening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fills: int) -> None:
    """상태 파일을 쓰지 못해도 같은 글을 되풀이하지 않고, 체결 적기도 tick마다 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading, calls = Trading(tmp_path), []
    _lock(trading)
    real = trading.run
    monkeypatch.setattr(trading.loop, "_run_module", lambda *args: calls.append(args[1][0]) or real(*args))
    trading.code = fills
    days = trading.loop._days
    days.write(replace(days.read(DAY), targets={"status": "failed"}))
    monkeypatch.setattr(TradingDays, "write", _refuse)
    for minutes in range(0, 300, 5):
        trading.at(OPEN.replace(hour=16) + timedelta(minutes=minutes))
    assert calls == ["fills"] * (4 if fills else 1) and len(trading.outbox()) == 1


def test_a_late_failed_try_is_told_once_after_its_last_wait(tmp_path: Path) -> None:
    """22시 바로 앞에 실패한 체결 적기는 기다리는 동안 다른 글로 먼저 알리지 않고, 끝난 뒤 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    _lock(trading)
    trading.code = 1
    late, told = OPEN.replace(hour=21, minute=50), []
    for minutes in (0, 11, 31, 32):
        trading.loop._clock = lambda minutes=minutes: late + timedelta(minutes=minutes)
        trading.loop._after_close(DAY)
        told.append(len(trading.outbox()))
    assert told == [0, 0, 1, 1] and "마치지 못했다(1번 시도)" in trading.outbox()[0]["text"]


@pytest.mark.parametrize("why", ["auto off", "bad preview"])
def test_a_locked_morning_that_cannot_show_the_list_still_says_it_is_locked(tmp_path: Path, why: str) -> None:
    """자동 투자가 꺼져 있거나 미리 보기 파일을 읽지 못한 아침에도 잠긴 것을 말한다. 꺼짐을 어제 알렸어도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    for is_locked in (True, False):
        root = tmp_path / str(is_locked)
        root.mkdir()
        trading = Trading(root)
        trading.targets("첫째")
        days = TradingDays(trading.settings.trading_dir, "live")
        days.write(replace(days.read(DAY - timedelta(days=3)), order={"status": "skipped", "detail": "auto_off"},
                           notices=("auto_off_told",)))  # fmt: skip
        if is_locked:
            _lock(trading)
        if why == "auto off":
            trading.code = 4
        else:
            real = trading.run

            def broken(*args: Any, real: Any = real) -> CommandResult:
                done = real(*args)
                Path(args[1][args[1].index("--preview-out") + 1]).write_text("[")
                return done

            trading.loop._run_module = broken  # type: ignore[assignment]
        trading.at(NOW)
        texts = [item["text"] for item in trading.outbox()]
        assert len(texts) == (is_locked or why == "bad preview")
        assert all(("실전이 잠겨 있어요." in text and "place_failed" in text) is is_locked for text in texts)


def test_two_unfinished_things_are_told_in_plain_words(tmp_path: Path) -> None:
    """끝나지 않은 일이 둘이어도, 그 뒤에 이상이 나 까닭이 바뀌어도 우리말로 말하고 주문이 나갔을 수 있다고 한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    stop = _lock(trading, is_running=True)
    assert stop.arm(f"fills-{DAY}", OPEN + timedelta(hours=7))
    text = locked_notice(stop.refusal() or "")
    assert f"까닭: 01-04 09:00부터 {DAY}-daily, fills-{DAY} 이 끝나지 않은 채 남았어요. 그때 주문이 나갔을 수 있어요." in text
    stop.lock(f"fills-{DAY}", "reconcile_stopped", "unknown order", OPEN + timedelta(hours=7))
    text = locked_notice(stop.refusal() or "")
    assert text.endswith(f"reconcile_stopped: unknown order\n끝나지 않은 채 남은 일: {DAY}-daily. 그때 주문이 나갔을 수 있어요.")
    stop.clear("보았다", OPEN)
    assert stop.arm(f"fills-{DAY}", OPEN) and stop.arm("fills-2027-01-05", OPEN)
    assert "나갔을 수" not in locked_notice(stop.refusal() or "")


@pytest.mark.parametrize("is_unfinished", [True, False])
def test_the_day_after_a_dead_round_says_adopt_comes_first(tmp_path: Path, is_unfinished: bool) -> None:
    """주문 기록에 끝나지 않은 회차가 있으면 아침과 저녁의 글이 `adopt`를 먼저 하라고 한다. 없으면 말하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    lines = [{"type": "run_started", "run": "2027-01-01-daily", "day": "2027-01-01", "at": NOW.isoformat()}]
    if not is_unfinished:
        lines.append({"type": "run_finished", "run": "2027-01-01-daily", "status": "done", "at": NOW.isoformat()})
    (trading.settings.trading_dir / "journal.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    assert OrderJournal(trading.settings.trading_dir).view().unfinished == (("2027-01-01-daily",) if is_unfinished else ())
    _lock(trading)
    trading.at(NOW)
    trading.at(OPEN.replace(hour=16))
    morning, evening = [item["text"] for item in trading.outbox()][-2:]
    for text in (morning, evening):
        assert ("`adopt`" in text) is is_unfinished and "live clear" in text
    if is_unfinished:
        assert morning.index("`adopt`") < morning.index("`live clear") and "먼저 해야 `live clear`가 돼요" in evening


class Leaving:
    """실전 장부에 묶음 하나가 든 폴더들과, 낮에 친 물러나기.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """

    def __init__(self, root: Path) -> None:
        self.trading = Trading(root)
        self.ledger, self.pointer = root / "ledger", root / "pointer"
        self.pointer.mkdir(mode=0o700)
        self.ledger.chmod(0o700)
        self.trading.environ |= {
            "ROBOFRAMEWORK_TRADING_DIR": str(self.trading.settings.trading_dir),
            "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(self.pointer),
            "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(self.trading.settings.holidays_file),
        }
        record_account(AccountPaths(self.trading.settings.trading_dir).account_file, "0" * 64)
        at = OPEN - timedelta(days=3)
        open_ledger(self.ledger, at=at)
        bundle = Bundle(experiment_id="e" * 8, rule="equal_weight", trial=1, choices=("{}",), setting="{}")
        planned = plan_change(
            self.ledger, bundle=bundle, first_day=DAY, pointer="1" * 64, by="command", at=at, month="2026-12"
        )  # fmt: skip
        enter_change(self.ledger, planned.number, at=at)

    def ask(self) -> None:
        at = OPEN.replace(hour=12)
        assert live_change.leave(live_change.open_desk(self.trading.environ, lambda: at), "그만둔다") is False

    @property
    def request(self) -> Path:
        return self.ledger / live_change.LEAVE_REQUEST_FILE

    def texts(self) -> list[str]:
        return [item["text"] for item in self.trading.outbox() if "물러나기" in item["text"]]


@pytest.mark.parametrize("day", [DAY, DAY + timedelta(days=5)])
def test_a_leave_asked_in_the_day_is_finished_in_the_evening(tmp_path: Path, day: date) -> None:
    """낮의 요청을 18:10부터 끝맺고 한 번 알린다. 낮에는 건드리지 않고, 쉬는 날에도 한다. 요청이 없으면 말이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.trading.at(datetime.combine(day, OPEN.replace(hour=18, minute=10).timetz()))
    assert live.texts() == [] and not (live.pointer / "current.json").exists()
    live.ask()
    for hour, minute in ((12, 1), (18, 9)):
        live.trading.at(datetime.combine(day, OPEN.replace(hour=hour, minute=minute).timetz()))
        assert live.request.exists() and live.texts() == []
    for minute in (10, 11, 50):
        live.trading.at(datetime.combine(day, OPEN.replace(hour=18, minute=minute).timetz()))
    current = read_ledger(live.ledger).current
    assert current is not None and current.bundle is None and (live.pointer / "current.json").exists()
    assert not live.request.exists()
    (text,) = live.texts()
    assert text.startswith(LIVE_HEAD) and "끝맺었어요" in text and "승인하면 팔아요" in text and "묻지 않" not in text


def test_a_leave_that_fails_is_told_and_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """끝맺지 못하면 까닭과 할 일을 그 밤에 한 번 알리고 30분마다 다시 한다. 다 되었는데 알리지 못했으면 알리기만 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.ask()
    evening, tries = OPEN.replace(hour=18, minute=10), []
    real = live_change.finish_leave
    monkeypatch.setattr(live_change, "finish_leave", lambda *args: tries.append(1) or real(*args))
    away = live.pointer.rename(tmp_path / "away")
    for minutes in range(0, 60, 5):
        live.trading.at(evening + timedelta(minutes=minutes))
    (text,) = live.texts()
    assert len(tries) == 2 and live.request.exists()
    live.trading.restart()
    live.trading.at(evening + timedelta(hours=7))  # 자정을 넘고 다시 켜도 같은 밤이다
    assert len(tries) == 3 and len(live.texts()) == 1
    assert "아직 끝맺지 못했어요" in text and "까닭: LIVE_POLICY_POINTER는" in text and "다음 거래일에는 주문하지 않아요" in text
    live.trading.at(evening + timedelta(hours=18))
    live.trading.at(evening + timedelta(days=1))
    assert len(live.texts()) == 2  # 다음 밤에는 다시 말한다
    away.rename(live.pointer)
    with monkeypatch.context() as patch:
        patch.setattr(TelegramFolder, "post_text", _refuse)
        live.trading.at(evening + timedelta(days=1, minutes=30))
    assert not live.request.exists() and len(live.texts()) == 2
    live.trading.restart()
    for minutes in (31, 32):
        live.trading.at(evening + timedelta(days=1, minutes=minutes))
    assert len(live.texts()) == 3 and "끝맺었어요" in live.texts()[-1]


def test_a_cash_ledger_with_a_leftover_request_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """현금으로 바꿨는데 요청만 지우지 못했으면 저녁에도 아침에도 그 파일을 지우라고 말한다. 지우면 끝맺었다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.ask()
    live.trading.targets("첫째")
    evening = OPEN.replace(hour=18, minute=10) - timedelta(days=1)
    real = os.unlink

    def stuck(path: Any, *args: Any, **more: Any) -> None:
        if str(path).endswith(live_change.LEAVE_REQUEST_FILE):
            raise PermissionError(13, "no")
        real(path, *args, **more)

    monkeypatch.setattr(live_change.os, "unlink", stuck)
    for minutes in (0, 30):
        live.trading.at(evening + timedelta(minutes=minutes))
    (text,) = live.texts()
    assert "현금이 됐는데 요청 파일을 지우지 못했어요" in text and "`leave.request.json`을 지우세요" in text
    live.trading.at(NOW)
    assert "이미 현금이고 요청 파일만 남았어요" in live.texts()[-1] and len(live.texts()) == 2
    monkeypatch.undo()
    live.request.unlink()
    live.trading.at(NOW + timedelta(minutes=1))
    assert "끝맺었어요" in live.texts()[-1] and len(live.texts()) == 3


def test_the_leftover_file_is_told_even_after_another_trouble(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """같은 밤에 끝맺지 못한다고 알린 뒤 현금으로는 바뀌었으면, 할 일이 달라졌으므로 그것도 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.ask()
    other = live_change.NotChanged("현금으로 바꿨지만 이라고 시작하는 다른 까닭")
    leftover = live_change.LeaveRequestLeft("지우지 못했다")
    troubles = [other, leftover, other, leftover]  # 글이 아니라 예외의 종류로 가른다

    def fail(*_: Any) -> bool:
        raise troubles.pop(0)

    monkeypatch.setattr(live_change, "finish_leave", fail)
    for minutes in (10, 40, 70, 100):
        live.trading.at(OPEN.replace(hour=18, minute=0) + timedelta(minutes=minutes))
    first, second = live.texts()
    assert not troubles and "아직 끝맺지 못했어요" in first and "요청 파일을 지우지 못했어요" in second


def test_a_request_taken_back_is_not_called_done(tmp_path: Path) -> None:
    """끝맺지 못한 요청을 사람이 지웠으면 장부가 현금이 아니므로 끝맺었다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.ask()
    live.pointer.rename(tmp_path / "away")
    live.trading.at(OPEN.replace(hour=18, minute=10))
    live.request.unlink()
    for minutes in (45, 90):
        live.trading.at(OPEN.replace(hour=18, minute=10) + timedelta(minutes=minutes))
    assert len(live.texts()) == 1


@pytest.mark.parametrize("trouble", ["asked", "folder gone", "folder closed"])
def test_a_morning_with_an_unfinished_leave_asks_nothing(tmp_path: Path, trouble: str) -> None:
    """물러나기의 요청이 남았거나 볼 수 없는 아침에는 묻지도, 요청 파일을 쓰지도 않고 까닭과 할 일을 말하고 그날을 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    trading, real, calls = live.trading, live.trading.run, []

    def run(*args: Any) -> CommandResult:
        calls.append(args)
        return real(*args)

    trading.run = run  # type: ignore[method-assign]
    trading.restart()
    name = trading.targets("첫째")
    if trouble == "asked":
        live.ask()
    elif trouble == "folder gone":
        live.ledger.rename(tmp_path / "away")
    else:
        live.ledger.chmod(0o000)
    try:
        trading.at(NOW)
        if trouble == "asked":
            live.request.unlink()  # 오늘 지워도 오늘은 묻지 않는다
        trading.restart()
        for minutes in (1, 12, 61, 62):
            trading.at(NOW + timedelta(minutes=minutes))
    finally:
        if trouble == "folder closed":
            live.ledger.chmod(0o700)
    (item,) = trading.outbox()
    assert item["kind"] == "text" and "오늘은 주문하지 않아요" in item["text"] and "할 일:" in item["text"]
    assert ("앞의 묶음으로 사지 않으려고" in item["text"]) is (trouble == "asked")
    assert ("취소되지 않아요" in item["text"]) is (trouble == "asked") and "지우세요" not in item["text"]
    assert not AccountPaths(trading.settings.trading_dir).live_request_file(name).exists() and calls == []


@pytest.mark.parametrize(("start", "gone", "asks"), [(0, 9, True), (0, 11, False), (55, 57, True), (55, 59, False)])
def test_a_ledger_out_of_sight_is_looked_at_again_before_the_day_ends(
    tmp_path: Path, start: int, gone: int, asks: bool
) -> None:
    """요청이 있는지 볼 수 없으면 10분, 늦어도 개장 2분 앞까지 다시 본다. 보이면 묻고, 끝까지 볼 수 없으면 한 번 말하고 그날을 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    ledger = tmp_path / "ledger"
    ledger.rename(tmp_path / "away")
    for seconds in range(start * 60, gone * 60, 30):
        trading.at(NOW + timedelta(seconds=seconds))
    (tmp_path / "away").rename(ledger)
    for minutes in range(gone, 63):
        trading.at(NOW + timedelta(minutes=minutes))
    kinds = [item["kind"] for item in trading.outbox()]
    assert ("confirmation" in kinds) is asks
    assert sum("볼 수 없어 오늘은" in item["text"] for item in trading.outbox()) == (not asks) and trading.rounds == []


def test_a_new_day_looks_again_from_the_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """어제 끝까지 볼 수 없었어도 다음 날은 처음부터 다시 본다. 한 번의 탈에 그날을 끝내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services import trading_live

    now = [NOW]
    watch = trading_live.LeaveWatch({}, lambda: now[0], lambda text: True, tmp_path)

    def unseen() -> bool:
        raise trading_live.LeaveUnknown("볼 수 없다")

    monkeypatch.setattr(watch, "has_request", unseen)
    for days in (0, 1):
        now[0] = NOW + timedelta(days=days)
        with pytest.raises(trading_live.LeaveUnknown):
            watch.asking_refusal(now[0].date(), OPEN + timedelta(days=days))
        now[0] += trading_live.LEAVE_LOOK_FOR
        assert watch.asking_refusal(now[0].date(), OPEN + timedelta(days=days))


@pytest.mark.parametrize("seen_at", [2, None])
def test_an_order_waits_only_a_moment_for_a_ledger_out_of_sight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seen_at: int | None
) -> None:
    """주문 직전에 볼 수 없으면 1초 사이로 세 번만 본다. 그 안에 보이면 주문하고, 끝까지 볼 수 없으면 주문하지 않고 그날을 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.telegram_folder import StoredAnswer

    trading = Trading(tmp_path)
    name = trading.targets("첫째")
    trading.at(NOW)
    trading.folder.write_answer(StoredAnswer(request_id=name, decision="approved", expired=False, answered_at=NOW))
    ledger, waits = tmp_path / "ledger", []
    ledger.rename(tmp_path / "away")

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        if len(waits) == seen_at:
            (tmp_path / "away").rename(ledger)
        return False

    monkeypatch.setattr(trading.loop, "_stop", SimpleNamespace(wait=wait, is_set=lambda: False))
    for minutes in (1, 2):
        trading.at(OPEN + timedelta(minutes=minutes))
    assert waits == [1.0, 1.0] and len(trading.rounds) == (seen_at is not None)
    assert any("볼 수 없어 오늘은 주문하지 않아요" in item["text"] for item in trading.outbox()) is (seen_at is None)


def test_a_deep_note_does_not_stop_the_service(tmp_path: Path) -> None:
    """알린 것을 적은 파일이 아주 깊은 JSON이어도 서비스가 뜨고 승인을 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    note = AccountPaths(trading.settings.trading_dir).folder / "service" / "leave.json"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("[" * 200_000)
    trading.restart()
    trading.at(NOW)
    assert "confirmation" in [item["kind"] for item in trading.outbox()]


@pytest.mark.parametrize("when", ["during the preview", "after asking", "after the round died"])
def test_a_leave_asked_late_in_the_morning_stops_the_order(tmp_path: Path, when: str) -> None:
    """시험 회차가 도는 사이나 승인을 물은 뒤에 물러나기를 쳐도 주문 명령을 부르지 않는다. 회차가 죽었으면 나갔을 수 있다고 한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.telegram_folder import StoredAnswer

    live = Leaving(tmp_path)
    trading, real = live.trading, live.trading.run
    name = trading.targets("첫째")

    def run(*args: Any) -> CommandResult:
        live.ask()
        return real(*args)

    if when == "during the preview":
        trading.loop._run_module = run  # type: ignore[assignment]
    trading.at(NOW)
    asked = [item for item in trading.outbox() if item["kind"] == "confirmation"]
    assert len(asked) == (when != "during the preview")
    trading.folder.write_answer(StoredAnswer(request_id=name, decision="approved", expired=False, answered_at=NOW))
    if when == "after the round died":
        trading.dies = True
        with pytest.raises(KeyboardInterrupt):
            trading.at(OPEN + timedelta(minutes=1))
        trading.dies = False
        trading.restart()
    if when != "during the preview":
        live.ask()
    rounds = len(trading.rounds)
    for minutes in (2, 3):
        trading.at(OPEN + timedelta(minutes=minutes))
    (text,) = live.texts()
    assert len(trading.rounds) == rounds == (when == "after the round died") and "끝나지 않아 오늘은 주문하지 않아요" in text
    assert ("주문이 나갔을 수 있어요" in text) is (when == "after the round died")


def test_a_paper_loop_never_looks_for_a_leave(tmp_path: Path) -> None:
    """모의의 고리는 물러나기의 요청을 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    live = Leaving(tmp_path)
    live.ask()
    live.trading.settings = replace(live.trading.settings, account=None)
    live.trading.restart()
    live.trading.at(OPEN.replace(hour=18, minute=10))
    assert live.request.exists() and live.texts() == []


def test_a_paper_answer_or_an_old_answer_is_not_a_live_approval(tmp_path: Path) -> None:
    """모의의 이름의 승인과, 바뀌기 앞의 목표에 한 승인으로는 실전을 주문하지 않는다. 바뀐 목표는 새 이름으로 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.telegram_folder import StoredAnswer

    trading = Trading(tmp_path)
    old = trading.targets("첫째")
    trading.at(NOW)
    for name in (PAPER_ID, old):
        trading.folder.write_answer(StoredAnswer(request_id=name, decision="approved", expired=False, answered_at=NOW))
    (trading.settings.trading_dir / "service" / "days" / f"{DAY}.json").unlink()
    new = trading.targets("둘째")
    trading.restart()
    trading.at(NOW + timedelta(minutes=10))
    assert new != old and trading.outbox()[-1]["request_id"] == new
    assert any("목표가 바뀌었다" in item["text"] for item in trading.outbox())
    trading.at(OPEN + timedelta(minutes=1))
    assert trading.rounds == [] and "주문하지 않아요" in trading.outbox()[-1]["text"]


def test_the_live_loop_asks_nothing_when_it_cannot_write_the_request(tmp_path: Path) -> None:
    """요청 파일을 쓰지 못하면 묻지 않고 그날을 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    (trading.settings.trading_dir / "service").mkdir()
    (trading.settings.trading_dir / "service" / "requests").write_text("폴더가 아님")
    trading.at(NOW)
    trading.at(OPEN + timedelta(minutes=1))
    assert not [item for item in trading.outbox() if item["kind"] == "confirmation"] and trading.rounds == []


def test_the_live_auto_off_text_does_not_offer_telegram(tmp_path: Path) -> None:
    """꺼진 실전의 알림은 텔레그램에서 켜라고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    trading.code = 4
    trading.at(NOW)
    text = trading.outbox()[-1]["text"]
    assert text.startswith(LIVE_HEAD) and "컴퓨터의 명령으로만" in text and "/auto on" not in text


@pytest.mark.parametrize("day", [1, 3, 4, 0, None])
def test_changed_days_are_told_only_for_three_days(day: int | None) -> None:
    """묶음이 바뀐 뒤의 날은 1~3만 글에 넘긴다. 넷째 날에도 승인 글은 만들어진다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.trading_live import approval_text

    text = approval_text(SimpleNamespace(orders=()), {}, DAY, OPEN, changed_day=day)  # type: ignore[arg-type]
    assert ("번째 거래일" in text) == (day in (1, 3))


def _environ(root: Path, trading: Trading) -> dict[str, str]:
    settings = trading.settings
    return {
        "ROBOFRAMEWORK_TRADING_DIR": str(settings.trading_dir), "ROBOFRAMEWORK_TARGETS_DIR": str(settings.targets_dir),
        "ROBOFRAMEWORK_RISK_SETTINGS": str(settings.risk_settings), "ROBOFRAMEWORK_TELEGRAM_DIR": str(settings.telegram_dir),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(settings.holidays_file), "ROBOFRAMEWORK_LIVE_HALT_DIR": str(root),
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(root), "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(root),
    }  # fmt: skip


def test_live_does_not_start_and_says_every_reason(tmp_path: Path) -> None:
    """피드백 따위를 켰거나, 봇이 보고 있지 않거나, 봇의 정지 파일을 보지 않으면 뜨지 않고 까닭을 모두 말한다. 맞으면 뜬다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    trading = Trading(tmp_path)
    environ = _environ(tmp_path, trading) | {"ROBOFRAMEWORK_ACCOUNT": "live"}

    def why(**more: str) -> str:
        with pytest.raises(ValueError, match=" -> ") as raised:
            TradingServiceSettings.from_env(environ | more)
        return str(raised.value)

    assert "the bot has not said" in why() and ";" not in why()
    write_watch(trading.settings.telegram_dir, tmp_path, datetime.now(UTC))
    assert TradingServiceSettings.from_env(environ).account == "live"
    assert "ROBOFRAMEWORK_TELEGRAM_FEEDBACK is on" in why(ROBOFRAMEWORK_TELEGRAM_FEEDBACK="on")
    assert "ROBOFRAMEWORK_SYNC_ALIAS" in why(ROBOFRAMEWORK_SYNC_ALIAS="a")
    assert "not HALT of" in why(ROBOFRAMEWORK_LIVE_HALT_DIR=str(tmp_path / "other"))
    assert "is not set" in why(ROBOFRAMEWORK_LIVE_HALT_DIR="")
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o500)
    for name in ("ROBOFRAMEWORK_LIVE_LEDGER_DIR", "ROBOFRAMEWORK_LIVE_POLICY_POINTER"):
        for folder in ("", "relative", str(tmp_path / "nowhere"), str(closed)):
            assert f"{name} is not a folder this service can write" in why(**{name: folder})
    trading.settings.risk_settings.write_text(f'halt_file = "{tmp_path.parent}/HALT"')
    assert "outside the folder" in why(ROBOFRAMEWORK_LIVE_HALT_DIR=str(tmp_path.parent))
    trading.settings.risk_settings.write_text("깨진 = [")
    assert "halt file is unknown" in why()
    for change in ({"feedback": True}, {"sync_alias": "a"}, {"bundle_settle": True}):
        with pytest.raises(ValueError, match="ROBOFRAMEWORK_"):
            TradingLoop(replace(trading.settings, **change), trading.run, threading.Event())  # type: ignore[arg-type]


@pytest.mark.parametrize("account", ["", "paper"])
@pytest.mark.parametrize("make", [Path.touch, lambda path: path.symlink_to("/nonexistent")])
def test_paper_does_not_start_in_a_live_folder(tmp_path: Path, account: str, make: Callable[[Path], None]) -> None:
    """계좌 폴더에 `account.json`이 있으면(깨진 링크라도) 모의는 뜨지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """
    trading = Trading(tmp_path)
    environ = _environ(tmp_path, trading) | {"ROBOFRAMEWORK_ACCOUNT": account}
    assert TradingServiceSettings.from_env(environ).account == (account or None)
    make(trading.settings.trading_dir / "account.json")
    with pytest.raises(ValueError, match="account.json"):
        TradingServiceSettings.from_env(environ)


def test_day_files_belong_to_one_account(tmp_path: Path) -> None:
    """이름을 정한 서비스만 계좌를 적는다. 칸이 없는 파일은 모의의 것이고, 다른 계좌의 파일은 덮어쓰지 않고 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    unnamed, paper, live = (TradingDays(tmp_path, account) for account in (None, "paper", "live"))
    old = replace(unnamed.read(DAY), approval="approved")
    unnamed.write(old)
    path = unnamed.path(DAY)
    assert "account" not in json.loads(path.read_text())
    assert paper.read(DAY).approval == "approved" and unnamed.approved_before(DAY + timedelta(days=1)) == 1
    with pytest.raises(TradingStateError, match="of the paper account"):
        live.read(DAY)
    assert live.approved_before(DAY + timedelta(days=1)) == 0
    paper.write(paper.read(DAY))
    assert json.loads(path.read_text())["account"] == "paper" and unnamed.read(DAY).account == "paper"
    live.write(replace(live.read(DAY + timedelta(days=1)), approval="approved"))
    with pytest.raises(TradingStateError, match="of the live account"):
        unnamed.read(DAY + timedelta(days=1))
    for wrong in (None, "real", 1, ["live"]):
        path.write_text(json.dumps({"day": str(DAY), "account": wrong}))
        with pytest.raises(TradingStateError):
            unnamed.read(DAY)


def test_the_live_loop_stops_on_a_paper_day_file(tmp_path: Path) -> None:
    """모의가 `done`이라 적은 파일을 실전이 제 것으로 읽어 그날을 조용히 건너뛰지 않는다. 알리고 덮어쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    trading = Trading(tmp_path)
    trading.targets("첫째")
    days = TradingDays(trading.settings.trading_dir)
    days.write(replace(days.read(DAY), order={"status": "done", "exit_code": 0}))
    before = days.path(DAY).read_bytes()
    trading.at(NOW)
    trading.at(OPEN + timedelta(minutes=1))
    assert days.path(DAY).read_bytes() == before and trading.rounds == []
    (text,) = [item["text"] for item in trading.outbox()]
    assert text.startswith(LIVE_HEAD) and "상태 파일이 깨져" in text


def test_a_live_halt_that_ends_well_late_is_not_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """확인하지 못했다고 답한 정지가 뒤늦게 되었으면 실패라고 알리지 않는다. 켜진 것은 14.11의 보기가 알린다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    world, let_go, real = World(tmp_path), threading.Event(), LiveDesk.halt
    monkeypatch.setattr(LiveDesk, "halt", lambda *given: let_go.wait(30) and real(*given))
    monkeypatch.setattr(telegram_service, "LIVE_HALT_WAIT", 0.05)
    try:
        assert "아직 확인하지 못했어요" in world.say("/halt")
    finally:
        let_go.set()
    _wait_for(world.loop._late_stops[0].is_done.is_set)
    world.loop.halt_round()
    assert (tmp_path / "live-halt" / "HALT").exists()
    assert list(world.paper.outbox()) == [] and world.loop._late_stops == []
