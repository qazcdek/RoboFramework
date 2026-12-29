"""봇의 글 받기(Deploy.md 14.6, 피드백 F5). 텔레그램 연결은 두 함수(confirmations, close_confirmation)를 가진
가짜로 둔다. 받기 위치, 미뤄 둔 응답, 확인 요청은 프로세스 밖(FakeServer)에 두어 다시 켜도 남는다.

@doc: knowledge/semantic/design/Deploy.md#1467-시험
"""

import json
import random
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.feedback import files as feedback_files
from roboframework.feedback.decide import (
    BOT_REPLIES,
    BUTTON_UNREADABLE_REPLY,
    Answer,
    DayKind,
    DayState,
    Plan,
    RequestState,
    decide_order,
)
from roboframework.feedback.files import (
    ClosedMark,
    DoneMark,
    FeedbackContext,
    FeedbackPaths,
    Interpreted,
    SentMark,
)
from roboframework.market import Market
from roboframework.notify.telegram import (
    AnswerOutcome,
    ChatMessage,
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    MessageContent,
    TelegramError,
    TelegramNotSent,
)
from roboframework.notify.telegram import FailureKind
from roboframework.services import telegram_feedback
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_feedback import (
    ANSWER_FAILED_REPLY,
    CLOSED_NOTE,
    HELD_FAILED_REPLY,
    NOT_TEXT_REPLY,
    REASKED_NOTE,
    SUPERSEDED_NOTE,
    UNWRITTEN_REPLY,
    FeedbackDesk,
    FeedbackStartRefused,
    feedback_enabled,
)
from roboframework.services.telegram_folder import StoredAnswer, TelegramFolder
from roboframework.services.telegram_service import BotLoop, TelegramServiceSettings

KST = Market.KR.timezone
DAY = "2027-01-05"
OPEN = datetime(2027, 1, 5, 9, 0, tzinfo=KST)
NOW = datetime(2027, 1, 5, 8, 10, tzinfo=KST).astimezone(UTC)
CHAT = 4242
SHA = "a" * 64


class Killed(BaseException):
    """시험이 프로세스를 죽인 것.

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """


# ---- 가짜 연결


@dataclass
class _Pending:
    message_id: int
    expires_at: datetime
    decision: str | None = None
    closed: bool = False
    note: str | None = None  # close_confirmation으로 닫음(연결과 같음)


@dataclass
class FakeServer:
    """연결의 상태 파일과 텔레그램 쪽(프로세스가 죽어도 남는다).

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """

    now: datetime = NOW
    offset: int = 0
    updates: list[tuple[int, tuple]] = field(default_factory=list)
    confirmations: dict[str, _Pending] = field(default_factory=dict)
    state_exists: bool = True
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    messages: int = 100
    kill_at: int | None = None
    points: int = 0
    rng: random.Random | None = None
    kill_chance: float = 0.0
    storage_fails: int = 0
    resolve_storage_fails: int = 0

    def maybe_kill(self, label: str) -> None:
        self.points += 1
        if self.kill_at is not None and self.points == self.kill_at:
            self.log.append(f"killed at {label}")
            raise Killed(label)
        if self.rng is not None and self.rng.random() < self.kill_chance:
            self.log.append(f"killed at {label}")
            raise Killed(label)

    def push(self, event: tuple) -> int:
        update_id = (self.updates[-1][0] + 1) if self.updates else 1
        self.updates.append((update_id, event))
        return update_id

    def texts(self) -> list[str]:
        return [text for kind, _, text in self.sent if kind == "text"]


class FakeClient:
    """한 프로세스의 연결. 저장하지 않은 받기 위치와 미뤄 둔 응답은 여기에만 있다.

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """

    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.chat_id = CHAT
        self._unsaved: int | None = None
        self._deferred: dict[int, str] = {}
        self.poll_calls: list[dict[str, object]] = []

    def poll(self, timeout=10, *, save_offset=True, quick=False, send_timeout_seconds=None, defer_answers=False):
        self.poll_calls.append(
            {"timeout": timeout, "save_offset": save_offset, "quick": quick,
             "send_timeout_seconds": send_timeout_seconds, "defer_answers": defer_answers}
        )
        if self._unsaved is not None:
            raise RuntimeError("call save_offset() before the next poll")
        self._deferred.clear()
        server = self.server
        events = []
        last = server.offset - 1
        for update_id, event in server.updates:
            if update_id < server.offset:
                continue
            last = update_id
            kind = event[0]
            if kind == "text":
                _, text, extra = event
                events.append(
                    ChatMessage(
                        update_id=update_id, message_id=update_id + 1000, sent_at=server.now,
                        text=text, content=extra.get("content", MessageContent.TEXT),
                        sender_id=extra.get("sender", CHAT), private=extra.get("private", True),
                        forwarded=extra.get("forwarded", False), edited=False,
                    )
                )
            elif kind == "command":
                _, name, args = event
                events.append(Command(name=CommandName(name), args=args, message_id=update_id + 1000,
                                      sent_at=server.now, update_id=update_id))
            elif kind == "button":
                _, request_id, approve = event
                pending = server.confirmations.get(request_id)
                if pending is not None and pending.decision is not None:
                    continue
                if any(rid == request_id for rid in self._deferred.values()):
                    continue
                expired = pending is None or server.now >= pending.expires_at
                withdrawn = pending is not None and pending.note is not None
                decision = Decision.APPROVED if approve and not expired and not withdrawn else Decision.REJECTED
                self._deferred[update_id] = request_id
                events.append(ConfirmationAnswer(request_id=request_id, decision=decision, expired=expired,
                                                 answered_at=server.now, update_id=update_id, withdrawn=withdrawn))
        if defer_answers:
            assert not save_offset
        if save_offset:
            server.offset = last + 1
        else:
            self._unsaved = last + 1
        return tuple(events)

    def save_offset(self):
        if self._deferred:
            raise RuntimeError("resolve() every deferred answer before save_offset()")
        if self._unsaved is None:
            return
        self.server.maybe_kill("save_offset")
        self.server.offset = self._unsaved
        self.server.log.append(f"save_offset {self._unsaved}")
        self._unsaved = None

    def resolve(self, answer, outcome, *, note=None, quick=False, timeout_seconds=None, already_recorded=False):
        server = self.server
        outcome = AnswerOutcome(outcome)
        if self._deferred.get(answer.update_id) != answer.request_id:
            raise ValueError("this answer is not waiting to be resolved")
        pending = server.confirmations.get(answer.request_id)
        withdrawn = answer.withdrawn or (pending is not None and pending.note is not None)
        if outcome is AnswerOutcome.APPROVED and (
            pending is None or ((answer.expired or withdrawn) and not already_recorded)
        ):
            raise ValueError("an expired, closed or unknown confirmation cannot be approved")
        if server.resolve_storage_fails:
            server.resolve_storage_fails -= 1
            raise TelegramError("cannot save the bot state", kind=FailureKind.STORAGE)
        server.maybe_kill("resolve")
        keep_open = (outcome is AnswerOutcome.UNAVAILABLE and pending is not None and not answer.expired
                     and not withdrawn)
        if withdrawn and note is None:
            # 연결은 note가 없으면 닫은 글을 기본 글로 바꾼다. 봇은 늘 note를 준다.
            server.log.append(f"default note for {answer.request_id}")
        if pending is not None and not keep_open:
            pending.decision = "approved" if outcome is AnswerOutcome.APPROVED else "rejected"
            pending.closed = True
        del self._deferred[answer.update_id]
        server.log.append(f"resolve {answer.request_id} {outcome} {note or ''}".strip())

    def send_text(self, text, *, quick=False, timeout_seconds=None):
        self.server.maybe_kill("send_text")
        self.server.sent.append(("text", "", text))
        return _Sent(self._next_id())

    def send_confirmation(self, request_id, text, *, expires_at, quick=False, timeout_seconds=None):
        server = self.server
        assert quick
        if request_id in server.confirmations:
            raise ValueError(f"confirmation {request_id} was already sent")
        server.maybe_kill("send_confirmation")
        message_id = self._next_id()
        server.confirmations[request_id] = _Pending(message_id, expires_at)
        server.sent.append(("confirmation", request_id, text))
        server.log.append(f"send {request_id}")
        server.maybe_kill("after send_confirmation")
        return _Sent(message_id)

    def confirmations(self):
        server = self.server
        if server.storage_fails:
            server.storage_fails -= 1
            raise TelegramError("cannot read the bot state", kind=FailureKind.STORAGE)
        if not server.state_exists:
            return None
        return {name: pending.message_id for name, pending in server.confirmations.items()}

    def close_confirmation(self, request_id, note, *, quick=False, timeout_seconds=None):
        """연결과 같다: 모르는 이름은 ValueError, 답한 요청은 거짓, 아니면 닫은 글을 남기고 참."""
        pending = self.server.confirmations.get(request_id)
        if pending is None:
            raise ValueError(f"confirmation {request_id} is not in the bot state")
        if pending.decision is not None:
            return False
        pending.note, pending.closed = note, True
        self.server.closed.append(request_id)
        self.server.log.append(f"close {request_id} {note}")
        return True

    def _next_id(self) -> int:
        self.server.messages += 1
        return self.server.messages


@dataclass(frozen=True)
class _Sent:
    message_id: int


class FakeCommands:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.calls: list[tuple[str, list[str]]] = []

    def __call__(self, module, args, timeout, capture):
        self.calls.append((module, list(args)))
        self.server.log.append(f"run {module} {' '.join(args)}")
        return CommandResult(code=0, stdout="ok", stderr="")


# ---- 세계


class World:
    """텔레그램 폴더, 계좌 폴더, 가짜 서버. restart가 새 프로세스를 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """

    def __init__(self, tmp_path: Path, server: FakeServer | None = None) -> None:
        self.tmp = tmp_path
        self.telegram_dir = tmp_path / "telegram"
        self.telegram_dir.mkdir(parents=True, exist_ok=True)
        self.trading_dir = tmp_path / "account"
        (self.trading_dir / "service" / "days").mkdir(parents=True, exist_ok=True)
        self.folder = TelegramFolder(self.telegram_dir)
        self.paths = FeedbackPaths(self.telegram_dir / "feedback")
        self.server = server or FakeServer()
        self.mono = [0.0]
        self.commands = FakeCommands(self.server)
        self.restarts = 0
        self.client: FakeClient | None = None
        self.loop: BotLoop | None = None

    def clock(self) -> datetime:
        return self.server.now

    def monotonic(self) -> float:
        self.mono[0] += 0.01
        return self.mono[0]

    def restart(self) -> None:
        """새 프로세스: 켤 때의 일을 하고 고리를 만든다. 켤 때 죽으면 다시 켠다."""
        for _ in range(20):
            self.client = FakeClient(self.server)
            desk = FeedbackDesk(self.client, self.folder, self.trading_dir, chat_id=CHAT, clock=self.clock,
                                monotonic=self.monotonic)
            try:
                desk.start()
            except Killed:
                self.restarts += 1
                continue
            self.loop = BotLoop(self.client, self.folder, self.commands, threading.Event(), clock=self.clock,
                                trading_dir=self.trading_dir, monotonic=self.monotonic, feedback=desk)
            return
        raise AssertionError("could not start")

    def step(self) -> None:
        assert self.loop is not None
        self.server.now += timedelta(seconds=1)  # 보낸 시각이 겹치지 않게 시계가 간다
        try:
            self.loop.step()
        except Killed:
            self.restarts += 1
            self.restart()

    def settle(self, rounds: int = 12) -> None:
        """받을 업데이트와 보낼 함이 빌 때까지 돈다."""
        for _ in range(rounds):
            self.step()
            pending = any(update_id >= self.server.offset for update_id, _ in self.server.updates)
            if not pending and not list(self.folder.outbox()):
                return
        raise AssertionError(f"did not settle: {self.server.log}")

    # 매매 서비스 쪽의 파일

    def day_state(self, **extra) -> None:
        data = {"day": DAY, "approval_needed": True, "notices": [], **extra}
        (self.trading_dir / "service" / "days" / f"{DAY}.json").write_text(json.dumps(data), encoding="utf-8")

    def context(self, cutoff: datetime | None = OPEN - timedelta(minutes=15)) -> None:
        feedback_files.write_context(self.paths, FeedbackContext(DAY, (), cutoff_at=cutoff))

    def morning(self, kind: str = "trade") -> None:
        """아침 메시지를 보낸 날(봇의 sent 표시와 연결의 확인 요청)."""
        request_id = f"{kind}-{DAY}"
        if kind == "trade":
            self.server.confirmations[request_id] = _Pending(7, OPEN)
            feedback_files.write_sent(self.paths, SentMark(request_id, "sent", sent_at=NOW - timedelta(minutes=9),
                                                           message_id=7))
            self.day_state()
        else:
            self.folder.write_list_sent(request_id, sent_at=NOW - timedelta(minutes=9))
            self.day_state(approval_needed=False)

    def answer(self, request_id: str) -> str | None:
        stored = self.folder.read_answer(request_id)
        return stored.decision if stored else None

    def mark(self, request_id: str) -> SentMark | None:
        return feedback_files.read_sent(self.paths, request_id)

    def order(self) -> "object":
        """주문 단계에서 매매 서비스가 읽을 판단(decide_order)."""
        scan = feedback_files.scan_sent(self.paths, DAY)
        requests = []
        for request_id, mark in scan.marks.items():
            stored = self.folder.read_answer(request_id)
            requests.append(RequestState(
                request_id, sent=mark.status, sent_at=mark.sent_at if mark.status == "sent" else None,
                answer=Answer(stored.decision) if stored else None, adjust_sha256=mark.adjust_sha256,
                reasks=mark.reasks, reask_plan=mark.plan,
            ))
        kind = DayKind.APPROVAL if f"trade-{DAY}" in scan.marks else DayKind.LIST
        return decide_order(DayState(DAY, kind, tuple(requests),
                                     held=feedback_files.read_held(self.paths, DAY) is not None,
                                     unreadable=not scan.readable))


@pytest.fixture
def world(tmp_path: Path) -> World:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    w = World(tmp_path)
    w.restart()
    return w


def text(body: str = "삼성전자 빼줘", **extra) -> tuple:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    return ("text", body, extra)


# ---- 설정과 끈 때


def test_feedback_setting_is_off_unless_on(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    assert feedback_enabled({}) is False
    assert feedback_enabled({"ROBOFRAMEWORK_TELEGRAM_FEEDBACK": "off"}) is False
    assert feedback_enabled({"ROBOFRAMEWORK_TELEGRAM_FEEDBACK": "ON"}) is True
    with pytest.raises(ValueError):
        feedback_enabled({"ROBOFRAMEWORK_TELEGRAM_FEEDBACK": "yes"})
    base = {"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path)}
    assert TelegramServiceSettings.from_env(base).feedback is False
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_TRADING_DIR"):
        TelegramServiceSettings.from_env({**base, "ROBOFRAMEWORK_TELEGRAM_FEEDBACK": "on"})
    on = TelegramServiceSettings.from_env(
        {**base, "ROBOFRAMEWORK_TELEGRAM_FEEDBACK": "on", "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}
    )
    assert on.feedback is True


def test_off_polls_and_answers_as_before(tmp_path: Path) -> None:
    """끄면 받기의 인자, 안내 답, 답 파일이 이 기능 전과 같고 피드백 폴더를 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """
    server = FakeServer()
    client = FakeClient(server)
    folder = TelegramFolder(tmp_path)
    loop = BotLoop(client, folder, FakeCommands(server), threading.Event(), clock=lambda: NOW)
    server.confirmations[f"trade-{DAY}"] = _Pending(7, OPEN)
    server.push(text())
    server.push(("button", f"trade-{DAY}", True))
    loop.step()
    assert client.poll_calls == [
        {"timeout": 10, "save_offset": True, "quick": True, "send_timeout_seconds": 3.0, "defer_answers": False}
    ]
    assert folder.read_answer(f"trade-{DAY}").decision == "approved"
    from roboframework.services.telegram_service import CHAT_REPLY_TEXT

    assert server.texts() == [CHAT_REPLY_TEXT]
    assert not (tmp_path / "feedback").exists()


def test_on_polls_without_saving_and_saves_after_files(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.server.push(text())
    world.step()
    assert world.client.poll_calls[-1] == {
        "timeout": 10, "save_offset": False, "quick": True, "send_timeout_seconds": 3.0, "defer_answers": True
    }
    assert world.server.offset == 2
    assert feedback_files.read_held(world.paths, DAY).reason == "text"
    assert [t.text for t in feedback_files.read_inbox(world.paths, DAY)] == ["삼성전자 빼줘"]
    assert world.server.texts() == [BOT_REPLIES["accepted"]]
    assert json.loads((world.paths.root / "bot_polled.json").read_text())["polled_at"]


# ---- 2.6의 차례


def _reply_for(world: World, message: tuple) -> str | None:
    before = len(world.server.texts())
    world.server.push(message)
    world.step()
    after = world.server.texts()
    return after[-1] if len(after) > before else None


def test_row1_strangers_and_forwards_get_nothing(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    assert _reply_for(world, text(private=False)) is None
    assert _reply_for(world, text(forwarded=True)) is None
    assert _reply_for(world, text(sender=999)) is None
    assert feedback_files.read_held(world.paths, DAY) is None
    assert world.server.offset == 4


def test_row2_unreadable_state_holds(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    (world.trading_dir / "service" / "days" / f"{DAY}.json").write_text("{broken", encoding="utf-8")
    assert _reply_for(world, text()) == BOT_REPLIES["unreadable"]
    assert feedback_files.read_held(world.paths, DAY).reason == "unreadable"
    assert feedback_files.read_inbox(world.paths, DAY) == ()


def test_row3_answer_comes_before_time(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.folder.write_answer(StoredAnswer(request_id=f"trade-{DAY}", decision="approved", expired=False,
                                           answered_at=NOW))
    world.server.now = OPEN - timedelta(minutes=5)  # 바꿀 시각이 지났어도 답이 먼저다
    reply = _reply_for(world, text())
    assert reply == BOT_REPLIES["approved"]
    assert "/halt" in reply and "/auto off" in reply
    assert feedback_files.read_held(world.paths, DAY) is None


def test_row4_rejected(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.folder.write_answer(StoredAnswer(request_id=f"trade-{DAY}", decision="rejected", expired=False,
                                           answered_at=NOW))
    assert _reply_for(world, text()) == BOT_REPLIES["no_order"]


def test_row5_closed(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    feedback_files.write_closed(world.paths, ClosedMark(DAY, NOW))
    assert _reply_for(world, text()) == BOT_REPLIES["closed"]
    assert feedback_files.read_held(world.paths, DAY) is None


def test_row6_no_morning_message(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.day_state()
    assert _reply_for(world, text()) == BOT_REPLIES["no_morning"]
    assert feedback_files.read_held(world.paths, DAY) is None


def test_row7_after_cutoff_holds(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning("list")
    world.context()
    world.server.now = OPEN - timedelta(minutes=10)
    reply = _reply_for(world, text())
    assert reply == BOT_REPLIES["cutoff"]
    assert "오늘은 주문하지 않아요" in reply
    assert feedback_files.read_held(world.paths, DAY).reason == "cutoff"
    assert world.order().plan is Plan.NONE


def test_row8_without_context_holds_and_list_day_does_not_ask_for_buttons(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning("list")
    reply = _reply_for(world, text())
    assert reply == BOT_REPLIES["limit_list"]
    assert "버튼으로 답해" not in reply
    assert feedback_files.read_held(world.paths, DAY).reason == "limit"


def test_row9_too_long(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    assert _reply_for(world, text("가" * 501)) == BOT_REPLIES["too_long"]
    assert feedback_files.read_held(world.paths, DAY).reason == "too_long"
    assert feedback_files.read_inbox(world.paths, DAY) == ()


def test_row10_list_day_text_stops_the_as_is_order(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning("list")
    world.context()
    assert world.order().reason == "list_as_is"
    assert _reply_for(world, text("사지 마")) == BOT_REPLIES["accepted"]
    assert world.order().plan is Plan.NONE


def test_photo_is_not_taken_but_holds(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning("list")
    world.context()
    assert _reply_for(world, text(None, content=MessageContent.PHOTO)) == NOT_TEXT_REPLY
    assert feedback_files.read_held(world.paths, DAY).reason == "unreadable"
    assert feedback_files.read_inbox(world.paths, DAY) == ()


def test_closed_seen_after_held_gives_overlap(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    real = feedback_files.write_held

    def held_then_closed(paths, mark):
        path = real(paths, mark)
        feedback_files.write_closed(paths, ClosedMark(DAY, NOW))  # 매매 서비스가 그 사이에 주문 단계를 시작함
        return path

    monkeypatch.setattr(feedback_files, "write_held", held_then_closed)
    assert _reply_for(world, text()) == BOT_REPLIES["overlap"]


def test_text_is_not_logged(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    caplog.set_level("DEBUG")
    _reply_for(world, text("비밀스러운 글 12345"))
    assert "비밀스러운" not in caplog.text


# ---- 버튼


def _processing(world: World) -> None:
    """받은 글이 아직 처리 중이다(done이 없는 inbox)."""
    world.morning()
    world.context()
    world.server.push(text())
    world.step()


def test_approval_while_processing_is_reasked(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _processing(world)
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") is None
    mark = world.mark(f"trade-{DAY}-k1")
    assert (mark.status, mark.reasks, mark.plan, mark.adjust_sha256) == ("sent", f"trade-{DAY}", "original", None)
    assert world.server.sent[-1][0:2] == ("confirmation", f"trade-{DAY}-k1")
    assert "원래대로 주문할까요" in world.server.sent[-1][2]
    # 표시를 쓴 뒤에 누른 버튼을 RETRY로 정하고, 그 뒤에 받기 위치를 남긴다.
    log = world.server.log
    assert log.index(f"send trade-{DAY}-k1") < log.index(f"resolve trade-{DAY} retry {REASKED_NOTE}")
    assert log.index(f"resolve trade-{DAY} retry {REASKED_NOTE}") < len(log) - 1
    assert log[-1].startswith("save_offset")
    assert world.order().plan is Plan.NONE
    # -k의 승인은 바로 쓴다. 그것이 원래 안의 승인이다.
    world.server.push(("button", f"trade-{DAY}-k1", True))
    world.step()
    assert world.answer(f"trade-{DAY}-k1") == "approved"
    decision = world.order()
    assert (decision.plan, decision.request_id) == (Plan.ORIGINAL, f"trade-{DAY}-k1")


def test_rejection_while_processing_is_written(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _processing(world)
    world.server.push(("button", f"trade-{DAY}", False))
    world.step()
    assert world.answer(f"trade-{DAY}") == "rejected"
    assert world.mark(f"trade-{DAY}-k1") is None


def test_approval_after_done_is_written(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _processing(world)
    feedback_files.write_interpreted(world.paths, Interpreted.failed(DAY, 1, (1,), "network"))
    feedback_files.write_done(world.paths, DoneMark(DAY, 1, NOW, "confirm_original"))
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") == "approved"


def test_revision_approval_while_processing_is_reasked_with_its_hash(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.day_state(requests=[{"request_id": f"trade-{DAY}-r1", "kind": "revision", "adjust_sha256": SHA,
                               "status": "put"}])
    world.server.confirmations[f"trade-{DAY}-r1"] = _Pending(8, OPEN)
    feedback_files.write_sent(world.paths, SentMark(f"trade-{DAY}-r1", "sent", sent_at=NOW - timedelta(minutes=5),
                                                    message_id=8))
    world.server.push(text("카카오도 빼"))
    world.step()
    world.server.push(("button", f"trade-{DAY}-r1", True))
    world.step()
    mark = world.mark(f"trade-{DAY}-k1")
    assert (mark.reasks, mark.plan, mark.adjust_sha256) == (f"trade-{DAY}-r1", "revised", SHA)
    assert "앞의 바뀐 안대로" in world.server.sent[-1][2]
    world.server.push(("button", f"trade-{DAY}-k1", True))
    world.step()
    world.day_state(requests=[{"request_id": f"trade-{DAY}-r1", "kind": "revision", "adjust_sha256": SHA,
                               "status": "put"}])
    # 매매 서비스는 -r의 해시를 상태 파일에서 읽는다. 여기서는 sent 표시의 -k 해시와 -r의 해시를 맞춘다.
    scan = feedback_files.scan_sent(world.paths, DAY)
    requests = []
    for request_id, m in scan.marks.items():
        stored = world.folder.read_answer(request_id)
        sha = SHA if request_id.endswith("-r1") else m.adjust_sha256
        requests.append(RequestState(request_id, sent=m.status, sent_at=m.sent_at, adjust_sha256=sha,
                                     answer=Answer(stored.decision) if stored else None, reasks=m.reasks,
                                     reask_plan=m.plan))
    decision = decide_order(DayState(DAY, DayKind.APPROVAL, tuple(requests), held=True))
    assert (decision.plan, decision.adjust_sha256) == (Plan.REVISED, SHA)


def test_superseded_button_is_not_written(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.server.confirmations[f"trade-{DAY}-c1"] = _Pending(8, OPEN)
    feedback_files.write_sent(world.paths, SentMark(f"trade-{DAY}-c1", "sent", sent_at=NOW, message_id=8))
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") is None
    assert f"resolve trade-{DAY} retry {SUPERSEDED_NOTE}" in world.server.log


def test_unreadable_state_refuses_approval_and_writes_rejection(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    (world.paths.root / "sent" / f"trade-{DAY}-c9.json").write_text("{bad", encoding="utf-8")
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") is None
    assert world.server.texts()[-1] == BUTTON_UNREADABLE_REPLY
    assert f"resolve trade-{DAY} unavailable" in world.server.log
    world.server.confirmations[f"trade-{DAY}"].decision = None
    world.server.push(("button", f"trade-{DAY}", False))
    world.step()
    assert world.answer(f"trade-{DAY}") == "rejected"


@pytest.mark.parametrize(("name", "args"), [("halt", "halt"), ("paper_halt", "--paper-only halt")])
def test_halt_runs_before_buttons(world: World, name: str, args: str) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _processing(world)
    world.server.push(("button", f"trade-{DAY}", False))
    world.server.push(("command", name, ("멈춰",)))
    world.step()
    log = world.server.log
    assert log.index(f"run roboframework.risk {args} --reason telegram: 멈춰") < log.index(
        f"resolve trade-{DAY} rejected"
    )


@pytest.mark.parametrize("resume", ["paper_resume", "resume"])
def test_paper_halt_keeps_a_later_stop_effective(world: World, resume: str) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1462-한-묶음의-차례"""
    world.server.push(("command", resume, ()))
    world.server.push(("command", "paper_halt", ("멈춰",)))
    world.step()
    assert "run roboframework.risk --paper-only halt --reason telegram: 멈춰" in world.server.log
    assert not any(line.startswith("run roboframework.risk ") and "resume" in line for line in world.server.log)
    assert any("앞선 정지 해제는 건너뛰었어요" in text for text in world.server.texts())

    world.server.push(("command", "paper_halt", ("멈춰",)))
    world.server.push(("command", "paper_resume", ()))
    world.step()
    assert "run roboframework.risk --paper-only resume" in world.server.log


def test_resolve_storage_failure_is_retried_before_receiving(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.server.resolve_storage_fails = 3
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") == "approved"
    assert world.server.offset == 0  # 받기 위치를 남기지 않았다
    polls = len(world.client.poll_calls)
    world.step()
    assert len(world.client.poll_calls) == polls  # 남은 resolve를 하지 못한 동안은 받지 않는다
    world.step()
    assert len(world.client.poll_calls) == polls + 1  # 남은 resolve와 받기 위치를 먼저 하고 받는다
    assert f"resolve trade-{DAY} approved" in world.server.log
    assert world.server.offset == 2
    assert world.server.confirmations[f"trade-{DAY}"].decision == "approved"


def test_answer_write_failure_is_not_an_approval(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()

    def full(self, answer):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(TelegramFolder, "write_answer", full)
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.answer(f"trade-{DAY}") is None
    assert world.server.texts()[-1] == ANSWER_FAILED_REPLY
    assert world.order().plan is Plan.NONE


def test_held_write_failure_tells_and_retries(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning("list")
    world.context()
    real = feedback_files.write_held
    fails = [True]

    def full(paths, mark):
        if fails[0]:
            raise OSError(28, "No space left on device")
        return real(paths, mark)

    monkeypatch.setattr(feedback_files, "write_held", full)
    assert _reply_for(world, text("사지 마")) == HELD_FAILED_REPLY
    assert feedback_files.read_inbox(world.paths, DAY) == ()
    fails[0] = False
    world.step()
    assert feedback_files.read_held(world.paths, DAY).reason == "unreadable"
    assert world.order().plan is Plan.NONE


def test_reask_429_holds_sending_and_keeps_buttons(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _processing(world)

    def limited(*args, **kwargs):
        raise TelegramNotSent("429", code=429, retry_after=30)

    monkeypatch.setattr(world.client, "send_confirmation", limited)
    world.server.push(("button", f"trade-{DAY}", True))
    world.step()
    assert world.mark(f"trade-{DAY}-k1").reason == "send_failed"
    assert f"resolve trade-{DAY} unavailable" in world.server.log
    assert world.answer(f"trade-{DAY}") is None
    assert world.loop._sending_blocked()


# ---- 보낼 함의 버튼 메시지


def test_answered_live_request_blocks_the_next_button_message(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.folder.write_answer(StoredAnswer(request_id=f"trade-{DAY}", decision="approved", expired=False,
                                           answered_at=NOW))
    path = world.folder.post_confirmation(f"trade-{DAY}-c1", "원래 안 확인", expires_at=OPEN)
    world.step()
    assert not path.exists() and (world.telegram_dir / "failed" / path.name).exists()
    assert world.mark(f"trade-{DAY}-c1") == SentMark(f"trade-{DAY}-c1", "not_sent", reason="answered")
    assert f"trade-{DAY}-c1" not in world.server.confirmations


def test_a_request_for_remade_targets_is_sent_over_an_old_answer(world: World) -> None:
    """목표가 바뀌어 다시 묻는 것(`again`)은 앞 요청에 답이 있어도 보내고 표시한다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world.morning()
    world.context()
    world.folder.write_answer(StoredAnswer(request_id=f"trade-{DAY}", decision="approved", expired=False,
                                           answered_at=NOW))
    world.folder.post_confirmation(f"trade-{DAY}-c1", "새 주문", expires_at=OPEN, again=True)
    world.step()
    assert world.mark(f"trade-{DAY}-c1").status == "sent" and f"trade-{DAY}-c1" in world.server.confirmations


def test_sent_button_message_marks_and_closes_the_others(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.folder.post_confirmation(f"trade-{DAY}-c1", "원래 안 확인", expires_at=OPEN)
    world.step()
    mark = world.mark(f"trade-{DAY}-c1")
    assert mark.status == "sent" and mark.message_id == world.server.confirmations[f"trade-{DAY}-c1"].message_id
    assert world.server.closed == [f"trade-{DAY}"]
    assert f"close trade-{DAY} {CLOSED_NOTE}" in world.server.log
    assert world.server.confirmations[f"trade-{DAY}"].decision is None


def test_unsent_button_message_keeps_the_previous_request(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    path = world.folder.post_confirmation(f"trade-{DAY}-c1", "원래 안 확인", expires_at=OPEN)
    world.server.now = OPEN + timedelta(seconds=1)
    world.step()
    assert (world.telegram_dir / "failed" / path.name).exists()
    assert world.mark(f"trade-{DAY}-c1").reason == "send_failed"
    world.folder.write_answer(StoredAnswer(request_id=f"trade-{DAY}", decision="approved", expired=False,
                                           answered_at=NOW))
    assert world.order().plan is Plan.ORIGINAL


def test_sent_mark_write_failure_is_retried_and_not_valid_meanwhile(world: World,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    real = feedback_files.write_sent
    full = [True]

    def write(paths, mark):
        if full[0]:
            raise OSError(28, "No space left on device")
        return real(paths, mark)

    monkeypatch.setattr(feedback_files, "write_sent", write)
    world.folder.post_confirmation(f"trade-{DAY}-c1", "원래 안 확인", expires_at=OPEN)
    world.step()
    assert world.mark(f"trade-{DAY}-c1") is None
    # 표시가 없는 동안 그 버튼은 유효한 요청이 아니어서 승인으로 쓰지 않는다.
    world.server.push(("button", f"trade-{DAY}-c1", True))
    world.step()
    assert world.answer(f"trade-{DAY}-c1") is None
    full[0] = False
    world.step()
    assert world.mark(f"trade-{DAY}-c1").status == "sent"
    assert f"trade-{DAY}" in world.server.closed


def test_full_disk_at_start_keeps_the_bot_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """켤 때 디스크가 가득 차 sent 표시를 메우지 못해도 켜기를 멈추지 않고 /halt를 듣는다. 표시를 쓰지 못한 버튼은
    UNAVAILABLE로 남기고, 디스크가 돌아와 표시를 메우면 앞 버튼을 닫는다(9.1의 F5 다듬기).

    @doc: knowledge/semantic/design/Deploy.md#1461-켤-때
    """
    world = World(tmp_path)
    world.morning()
    world.context()
    request_id = f"trade-{DAY}-c1"
    world.server.confirmations[request_id] = _Pending(8, OPEN)  # 보낸 뒤 표시를 쓰기 전에 죽음
    real = feedback_files.write_sent
    full = [True]

    def write(paths, mark):
        if full[0]:
            raise OSError(28, "No space left on device")
        return real(paths, mark)

    monkeypatch.setattr(feedback_files, "write_sent", write)
    world.restart()
    assert world.restarts == 0 and world.mark(request_id) is None
    world.server.push(("button", request_id, True))
    world.step()
    assert world.answer(request_id) is None
    assert f"resolve {request_id} unavailable" in world.server.log
    assert UNWRITTEN_REPLY in world.server.texts()
    assert not world.server.confirmations[request_id].closed  # 버튼을 남긴다
    world.server.push(("command", "halt", ("멈춰",)))
    world.step()
    assert "run roboframework.risk halt --reason telegram: 멈춰" in world.server.log
    assert world.server.closed == []
    full[0] = False
    world.step()
    assert world.mark(request_id).status == "sent"
    assert world.server.closed == [f"trade-{DAY}"]


def test_start_closes_the_previous_button_after_filling(world: World) -> None:
    """켤 때 표시를 메운 요청이 있으면 그 밖의 버튼을 닫는다(보낸 뒤 닫기 전에 죽은 판).

    @doc: knowledge/semantic/design/Deploy.md#1461-켤-때
    """
    world.morning()
    world.context()
    world.server.confirmations[f"trade-{DAY}-c1"] = _Pending(8, OPEN)
    world.restart()
    assert world.mark(f"trade-{DAY}-c1").status == "sent"
    assert world.server.closed == [f"trade-{DAY}"]


def test_close_confirmation_runs_only_with_feedback_on(world: World, tmp_path: Path) -> None:
    """매매 서비스의 쉬기(close_confirmation): 켠 봇은 그날의 버튼을 그 글로 닫고, 끈 봇은 지금처럼 모르는 종류로 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#1465-보낼-함의-버튼-메시지
    """
    world.morning()
    world.context()
    world.folder.post_close_confirmation(f"trade-{DAY}", "오늘은 쉬기로 했어요")
    world.step()
    assert world.server.closed == [f"trade-{DAY}"]
    assert world.server.confirmations[f"trade-{DAY}"].note == "오늘은 쉬기로 했어요"
    assert list(world.folder.outbox()) == []

    off_dir = tmp_path / "off"
    server = FakeServer()
    folder = TelegramFolder(off_dir)
    loop = BotLoop(FakeClient(server), folder, FakeCommands(server), threading.Event(), clock=lambda: NOW)
    server.confirmations[f"trade-{DAY}"] = _Pending(7, OPEN)
    path = folder.post_close_confirmation(f"trade-{DAY}", "오늘은 쉬기로 했어요")
    loop.step()
    assert server.closed == [] and (off_dir / "failed" / path.name).exists()
    assert not (off_dir / "feedback").exists()


def test_late_button_on_a_closed_request_is_not_written(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.context()
    world.folder.post_confirmation(f"trade-{DAY}-c1", "원래 안 확인", expires_at=OPEN)
    world.step()
    assert world.server.confirmations[f"trade-{DAY}"].note == CLOSED_NOTE
    world.server.push(("button", f"trade-{DAY}", True))  # 닫히기 전 화면에서 누름
    world.step()
    assert world.answer(f"trade-{DAY}") is None
    assert f"resolve trade-{DAY} retry {SUPERSEDED_NOTE}" in world.server.log
    assert world.server.confirmations[f"trade-{DAY}"].decision == "rejected"
    assert not any(line.startswith("default note") for line in world.server.log)


def test_button_on_a_request_closed_in_the_same_batch_is_not_written(world: World) -> None:
    """같은 묶음에서 -k를 보내며 닫은 요청의 버튼은 거절로도 쓰지 않고, note를 주어 닫은 글을 지킨다.

    @doc: knowledge/semantic/design/Deploy.md#1464-버튼
    """
    world.morning()
    world.context()
    world.server.confirmations[f"trade-{DAY}-c1"] = _Pending(8, OPEN)
    feedback_files.write_sent(world.paths, SentMark(f"trade-{DAY}-c1", "not_sent", reason="send_failed"))
    world.server.push(text())
    world.server.push(("button", f"trade-{DAY}", True))
    world.server.push(("button", f"trade-{DAY}-c1", False))
    world.step()
    assert world.mark(f"trade-{DAY}-k1").status == "sent"
    assert world.server.confirmations[f"trade-{DAY}-c1"].note == CLOSED_NOTE
    assert world.answer(f"trade-{DAY}-c1") is None
    assert f"resolve trade-{DAY}-c1 retry {SUPERSEDED_NOTE}" in world.server.log
    assert not any(line.startswith("default note") for line in world.server.log)
    assert world.order().plan is Plan.NONE


# ---- 켤 때


def test_start_fills_in_marks_of_sent_confirmations(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.day_state()
    world.server.confirmations[f"trade-{DAY}"] = _Pending(7, OPEN)
    world.server.confirmations[f"trade-{DAY}-k1"] = _Pending(9, OPEN)
    world.server.confirmations["other-request"] = _Pending(5, OPEN)
    world.restart()
    trade = world.mark(f"trade-{DAY}")
    assert (trade.status, trade.message_id) == ("sent", 7)
    assert world.mark(f"trade-{DAY}-k1") == SentMark(f"trade-{DAY}-k1", "not_sent", reason="unrecorded")
    # 메운 -k의 버튼은 유효한 요청이 아니다.
    world.context()
    world.server.push(("button", f"trade-{DAY}-k1", True))
    world.step()
    assert world.answer(f"trade-{DAY}-k1") is None
    assert f"resolve trade-{DAY}-k1 retry {SUPERSEDED_NOTE}" in world.server.log


def test_start_refuses_when_state_is_gone_but_marks_exist(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.morning()
    world.server.state_exists = False
    for _ in range(2):
        desk = FeedbackDesk(FakeClient(world.server), world.folder, world.trading_dir, chat_id=CHAT,
                            clock=world.clock, monotonic=world.monotonic)
        with pytest.raises(FeedbackStartRefused):
            desk.start()
    assert len(world.server.texts()) == 1  # 그날 한 번만 알린다
    assert "사라졌는데" in world.server.texts()[0]


def test_start_refuses_on_storage_failure_and_without_the_connector_functions(world: World) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    world.server.storage_fails = 1
    desk = FeedbackDesk(FakeClient(world.server), world.folder, world.trading_dir, chat_id=CHAT,
                        clock=world.clock, monotonic=world.monotonic)
    with pytest.raises(FeedbackStartRefused):
        desk.start()

    class OldBot(FakeClient):
        confirmations = None  # type: ignore[assignment]

    desk = FeedbackDesk(OldBot(world.server), world.folder, world.trading_dir, chat_id=CHAT, clock=world.clock,
                        monotonic=world.monotonic)
    with pytest.raises(FeedbackStartRefused):
        desk.start()


# ---- 아무 때나 죽이기


def _scenario(world: World, kind: str) -> None:
    """아침 메시지 → 글 → 처리 중 승인 → (보냈으면) -k 승인. 사이마다 다 될 때까지 돈다."""
    world.day_state(approval_needed=kind == "trade")
    world.context()
    if kind == "trade":
        world.folder.post_confirmation(f"trade-{DAY}", "오늘 주문을 승인할까요?", expires_at=OPEN)
    else:
        world.folder.post_order_list(f"list-{DAY}", ["오늘은 이렇게 주문해요."], expires_at=OPEN)
    world.settle()
    world.server.push(text("삼성전자는 사지 마"))
    if kind == "trade":
        world.server.push(("button", f"trade-{DAY}", True))
    world.settle()
    bot_confirms = sorted(
        (pending.message_id, name) for name, pending in world.server.confirmations.items()
        if "-k" in name and pending.decision is None and not pending.closed
    )
    if bot_confirms:
        world.server.push(("button", bot_confirms[-1][1], True))
        world.settle()


def _check_no_unwanted_order(world: World, kind: str) -> None:
    approved_by_user = {
        event[1] for _, event in world.server.updates if event[0] == "button" and event[2]
    }
    # 처리 중에 누른 원래 요청의 승인은 답 파일에 승인으로 적히지 않는다(S70).
    assert world.answer(f"trade-{DAY}") != "approved", world.server.log
    assert feedback_files.read_held(world.paths, DAY) is not None, world.server.log
    decision = world.order()
    if decision.plan is not Plan.NONE:
        assert decision.request_id in approved_by_user and "-k" in decision.request_id, world.server.log
        mark = world.mark(decision.request_id)
        assert (mark.reasks, mark.plan) == (f"trade-{DAY}", "original")
    if kind == "list":
        assert decision.reason != "list_as_is"


def _points(tmp_path: Path, kind: str) -> int:
    world = World(tmp_path / f"count-{kind}")
    world.restart()
    _scenario(world, kind)
    # 죽이지 않으면: 승인하는 날은 다시 물은 -k의 승인으로 원래 안, 목록 날은 글을 보냈으니 주문하지 않음.
    decision = world.order()
    if kind == "trade":
        assert (decision.plan, decision.request_id) == (Plan.ORIGINAL, f"trade-{DAY}-k1"), world.server.log
    else:
        assert decision.reason == "held_no_answer"
    return world.server.points


@pytest.mark.parametrize("kind", ["trade", "list"])
def test_killing_at_every_point_never_orders_what_the_user_did_not_approve(tmp_path: Path, kind: str,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _kill_points_in_files(monkeypatch)
    total = _points(tmp_path, kind)
    assert total > 5
    for kill_at in range(1, total + 1):
        world = World(tmp_path / f"{kind}-{kill_at}", FakeServer(kill_at=kill_at))
        world.restart()
        _scenario(world, kind)
        _check_no_unwanted_order(world, kind)


@pytest.mark.parametrize("seed", range(40))
def test_killing_at_random_never_orders_what_the_user_did_not_approve(tmp_path: Path, seed: int,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    _kill_points_in_files(monkeypatch)
    kind = "trade" if seed % 2 == 0 else "list"
    world = World(tmp_path, FakeServer(rng=random.Random(seed), kill_chance=0.08))
    world.restart()
    _scenario(world, kind)
    world.server.rng = None
    world.settle()
    _check_no_unwanted_order(world, kind)


def _kill_points_in_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """파일 쓰기의 앞뒤를 죽을 수 있는 곳으로 만든다(쓰기 자체는 임시 파일과 이름 바꾸기라 반쯤 쓴 파일은 없다)."""
    for name in ("write_held", "write_inbox", "write_sent"):
        real = getattr(feedback_files, name)

        def wrapped(paths, item, _real=real, _name=name):
            server = _CURRENT[0]
            server.maybe_kill(f"before {_name}")
            path = _real(paths, item)
            server.maybe_kill(f"after {_name}")
            return path

        monkeypatch.setattr(feedback_files, name, wrapped)
    real_answer = TelegramFolder.write_answer

    def answer(self, stored, _real=real_answer):
        server = _CURRENT[0]
        server.maybe_kill("before write_answer")
        _real(self, stored)
        server.maybe_kill("after write_answer")

    monkeypatch.setattr(TelegramFolder, "write_answer", answer)
    real_init = World.__init__

    def init(self, tmp_path, server=None, _real=real_init):
        _real(self, tmp_path, server)
        _CURRENT[0] = self.server

    monkeypatch.setattr(World, "__init__", init)


_CURRENT: list[FakeServer] = [FakeServer()]


def test_module_does_not_import_order_paths() -> None:
    """@doc: knowledge/semantic/design/Deploy.md#1467-시험"""
    source = Path(telegram_feedback.__file__).read_text(encoding="utf-8")
    assert "roboframework.broker" not in source and "roboframework.risk" not in source


# ---- 진짜 연결과 가짜 HTTP


def test_real_connector_takes_text_reasks_and_records_the_reask_approval(tmp_path: Path) -> None:
    """진짜 `TelegramBot`(confirmations, close_confirmation, 미룬 응답)과 가짜 HTTP로: 아침 요청을 보내고, 글과 곧
    누른 승인을 한 묶음으로 받아 글을 남기고 승인은 -k로 다시 물으며, -k의 승인을 답 파일에 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1467-시험
    """
    from roboframework.marketdata.http import HttpResponse
    from roboframework.notify.telegram import TelegramBot

    world = World(tmp_path)
    world.day_state()
    world.context()
    chat = {"id": CHAT, "type": "private"}
    batches = [
        [],
        [
            {"update_id": 5, "message": {"message_id": 50, "date": 1_800_000_000, "chat": chat,
                                         "from": {"id": CHAT}, "text": "삼성전자 빼줘"}},
            {"update_id": 6, "callback_query": {"id": "cb6", "data": f"a:trade-{DAY}",
                                                "message": {"message_id": 11, "chat": chat}}},
        ],
    ]
    calls: list[tuple[str, dict]] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        body = json.loads(request.body) if request.body else {}
        calls.append((method, body))
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
        elif method == "sendMessage":
            result = {"message_id": 10 + sum(1 for m, _ in calls if m == "sendMessage"), "chat": {"id": CHAT},
                      "date": 0}
        else:
            result = True
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    world.folder.state_file.write_text('{"offset": 5, "confirmations": {}}')
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=CHAT, state_path=world.folder.state_file,
                      call_interval=timedelta(0), http=http, clock=lambda: NOW, sleep=lambda s: None,
                      max_rate_limit_retries=0)
    desk = FeedbackDesk(bot, world.folder, world.trading_dir, chat_id=CHAT, clock=lambda: NOW,
                        monotonic=world.monotonic)
    desk.start()
    loop = BotLoop(bot, world.folder, world.commands, threading.Event(), clock=lambda: NOW,
                   trading_dir=world.trading_dir, monotonic=world.monotonic, feedback=desk)
    world.folder.post_confirmation(f"trade-{DAY}", "오늘 주문을 승인할까요?", expires_at=OPEN)
    loop.step()
    assert world.mark(f"trade-{DAY}").message_id == 11
    later = NOW + timedelta(seconds=30)
    desk._clock = lambda: later  # -k는 아침 요청보다 늦게 보낸다
    loop._clock = lambda: later
    loop.step()
    assert [t.text for t in feedback_files.read_inbox(world.paths, DAY)] == ["삼성전자 빼줘"]
    assert feedback_files.read_held(world.paths, DAY).reason == "text"
    assert world.answer(f"trade-{DAY}") is None
    mark = world.mark(f"trade-{DAY}-k1")
    assert (mark.status, mark.reasks, mark.plan) == ("sent", f"trade-{DAY}", "original")
    assert set(bot.confirmations()) == {f"trade-{DAY}", f"trade-{DAY}-k1"}
    state = json.loads(world.folder.state_file.read_text())
    assert state["offset"] == 7  # 파일을 쓰고 resolve한 뒤에 남겼다
    batches.append([
        {"update_id": 7, "callback_query": {"id": "cb7", "data": f"a:trade-{DAY}-k1",
                                            "message": {"message_id": mark.message_id, "chat": chat}}},
    ])
    loop.step()
    assert world.answer(f"trade-{DAY}-k1") == "approved"
    assert world.order().plan is Plan.ORIGINAL


def test_real_connector_closes_the_previous_request_and_ignores_its_late_button(tmp_path: Path) -> None:
    """진짜 연결과 가짜 HTTP로: 새 버튼 메시지를 보내면 앞 요청을 close_confirmation으로 닫고, 닫힌 요청의 늦은
    승인(withdrawn)은 답 파일에 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1465-보낼-함의-버튼-메시지
    """
    from roboframework.marketdata.http import HttpResponse
    from roboframework.notify.telegram import TelegramBot

    world = World(tmp_path)
    world.day_state()
    world.context()
    chat = {"id": CHAT, "type": "private"}
    batches: list[list[dict]] = [[], []]
    calls: list[tuple[str, dict]] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        body = json.loads(request.body) if request.body else {}
        calls.append((method, body))
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
        elif method == "sendMessage":
            result = {"message_id": 10 + sum(1 for m, _ in calls if m == "sendMessage"), "chat": {"id": CHAT},
                      "date": 0}
        else:
            result = True
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    world.folder.state_file.write_text('{"offset": 5, "confirmations": {}}')
    clock = [NOW]
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=CHAT, state_path=world.folder.state_file,
                      call_interval=timedelta(0), http=http, clock=lambda: clock[0], sleep=lambda s: None,
                      max_rate_limit_retries=0)
    desk = FeedbackDesk(bot, world.folder, world.trading_dir, chat_id=CHAT, clock=lambda: clock[0],
                        monotonic=world.monotonic)
    desk.start()
    loop = BotLoop(bot, world.folder, world.commands, threading.Event(), clock=lambda: clock[0],
                   trading_dir=world.trading_dir, monotonic=world.monotonic, feedback=desk)
    world.folder.post_confirmation(f"trade-{DAY}", "오늘 주문을 승인할까요?", expires_at=OPEN)
    loop.step()
    clock[0] += timedelta(seconds=30)
    world.folder.post_confirmation(f"trade-{DAY}-c1", "원래대로 주문할까요?", expires_at=OPEN)
    loop.step()
    edits = [body for method, body in calls if method == "editMessageText"]
    assert edits and edits[-1]["message_id"] == 11 and edits[-1]["reply_markup"] == {"inline_keyboard": []}
    assert world.mark(f"trade-{DAY}-c1").status == "sent"
    batches.append([
        {"update_id": 5, "callback_query": {"id": "cb5", "data": f"a:trade-{DAY}",
                                            "message": {"message_id": 11, "chat": chat}}},
    ])
    loop.step()
    assert world.answer(f"trade-{DAY}") is None
    assert json.loads(world.folder.state_file.read_text())["offset"] == 6
    assert world.order().plan is Plan.NONE
