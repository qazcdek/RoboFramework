"""봇의 글 받기(피드백 F5): 글을 남기고, 버튼을 그날의 승인과 어긋나지 않게 다루고, 버튼 메시지의 보낸 표시를 쓴다.

판단은 roboframework.feedback.decide의 함수를, 파일은 roboframework.feedback.files의 함수를 그대로 부른다. 이 모듈은
파일을 읽어 값을 만들고 결과대로 쓰기만 한다. 켜는 설정(`ROBOFRAMEWORK_TELEGRAM_FEEDBACK=on`)이 있을 때만 쓰인다.

@doc: knowledge/semantic/design/Deploy.md#146-글-받기피드백-f5-켤-때만
"""

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from roboframework.feedback import files as feedback_files
from roboframework.feedback.decide import (
    BLOCK_PATH,
    BOT_REPLIES,
    BUTTON_UNREADABLE_REPLY,
    FEEDBACK_CUTOFF_BEFORE_OPEN,
    Answer,
    BotTextState,
    ButtonAction,
    DayKind,
    RequestKind,
    RequestState,
    decide_button,
    decide_text,
    next_request_id,
    reask_fields,
    recover_sent,
    request_day,
    request_kind,
    texts_processing,
    valid_request,
)
from roboframework.feedback.files import FeedbackFileError, FeedbackPaths, HeldMark, InboxText, SentMark
from roboframework.feedback.message import bot_confirm_message
from roboframework.market import Market, require_aware
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import AnswerFileError, StoredAnswer, TelegramFolder

if TYPE_CHECKING:
    from roboframework.notify.telegram import ChatMessage, ConfirmationAnswer

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
# 켜는 설정(14.1).
FEEDBACK_ENV = "ROBOFRAMEWORK_TELEGRAM_FEEDBACK"
# 버튼 응답의 답과 닫기의 시간 한도(14.2의 BUTTON_TIMEOUT과 같다).
_BUTTON_TIMEOUT = 3.0
# -k 보내기의 시간 한도(14.2의 SEND_TIMEOUT과 같다).
_SEND_TIMEOUT = 10.0
# 받기에 성공한 때를 남기는 가장 짧은 사이(초).
POLLED_EVERY = 60.0
POLLED_FORMAT = "roboframework.feedback-bot-polled"
POLLED_FORMAT_VERSION = 1
_POLLED_NAME = "bot_polled.json"
_REFUSED_NAME = "start_refused.json"
_REQUEST_STATUSES = ("queued", "put", "discarded")
_SKIP_DETAIL = "feedback_skip"

SUPERSEDED_NOTE = "이 안은 아래의 다른 안으로 바뀌었어요"
REASKED_NOTE = "보낸 글이 아직 반영되지 않아 아래에서 다시 물어요"
CLOSED_NOTE = "다른 안을 아래에 보냈어요."
WAITING_NOTE = "이 요청은 다시 보내는 중이에요. 새로 온 메시지에서 답해 주세요."
NOT_TEXT_REPLY = (
    "글만 읽어요. 사진이나 스티커 같은 것은 읽지 않았어요. 오늘은 버튼으로 고른 안만 주문해요. "
    "버튼을 누르지 않으면 오늘은 주문하지 않아요."
)
REASK_FAILED_REPLY = f"지금 다시 묻는 메시지를 보내지 못했어요. 잠시 뒤 다시 눌러 주세요. {BLOCK_PATH}"
ANSWER_FAILED_REPLY = (
    f"지금 답을 저장하지 못해 이 버튼을 받지 못했어요. 이 버튼으로는 주문하지 않아요. {BLOCK_PATH}"
)
HELD_FAILED_REPLY = f"글을 저장하지 못해 오늘 주문에 반영할 수 없어요. 저장 공간을 확인해 주세요. {BLOCK_PATH}"
INBOX_FAILED_REPLY = (
    "글을 저장하지 못해 읽지 못했어요. 오늘은 버튼으로 고른 안만 주문해요. "
    f"버튼을 누르지 않으면 오늘은 주문하지 않아요. {BLOCK_PATH}"
)


def feedback_enabled(environ: Mapping[str, str]) -> bool:
    """켜는 설정을 읽는다. `on`이면 참, 비었거나 `off`면 거짓, 그 밖은 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#141-설정
    """
    raw = environ.get(FEEDBACK_ENV, "").strip().lower()
    if raw in ("", "off"):
        return False
    if raw == "on":
        return True
    raise ValueError(f"{FEEDBACK_ENV} must be on or off")


class FeedbackStartRefused(Exception):
    """켤 때 연결의 상태를 믿을 수 없어 봇을 켜지 않는다(14.6.1).

    @doc: knowledge/semantic/design/Deploy.md#1461-켤-때
    """


class FeedbackBot(Protocol):
    """글 받기가 쓰는 텔레그램 연결의 부분(14.6). confirmations와 close_confirmation은 연결이 낼 것이다.

    @doc: knowledge/semantic/design/Deploy.md#146-글-받기피드백-f5-켤-때만
    """

    def send_text(self, text: str, *, quick: bool = ..., timeout_seconds: float | None = ...) -> object: ...

    def send_confirmation(
        self, request_id: str, text: str, *, expires_at: datetime, quick: bool = ...,
        timeout_seconds: float | None = ...,
    ) -> object: ...

    def confirmations(self) -> Mapping[str, int] | None: ...

    def close_confirmation(
        self, request_id: str, note: str, *, quick: bool = ..., timeout_seconds: float | None = ...
    ) -> None: ...


@dataclass(frozen=True)
class ButtonResult:
    """버튼 하나의 결과: resolve에 줄 것과 새 메시지로 보낼 답.

    @doc: knowledge/semantic/design/Deploy.md#1464-버튼
    """

    outcome: str
    note: str | None = None
    already_recorded: bool = False
    reply: str | None = None
    # 텔레그램이 -k를 받지 않은 실패(BotLoop가 429를 보고 보내기를 멈춘다).
    error: Exception | None = None


@dataclass(frozen=True)
class TextResult:
    """글 하나의 답. important면 10분에 3번의 한도 없이 보낸다(받았다는 답과 저장 실패).

    @doc: knowledge/semantic/design/Deploy.md#1463-글
    """

    reply: str | None
    important: bool = False


@dataclass
class _DayView:
    day: str
    day_kind: DayKind
    base_id: str | None
    requests: tuple[RequestState, ...] = ()
    valid: RequestState | None = None
    unreadable: bool = False
    skipped: bool = False
    closed: bool = False
    text_requests: tuple[str, ...] = ()
    marks: Mapping[str, SentMark] = field(default_factory=dict)

    @property
    def morning_sent(self) -> bool:
        return self.base_id is not None

    def state_of(self, request_id: str) -> RequestState | None:
        return next((r for r in self.requests if r.request_id == request_id), None)


class FeedbackDesk:
    """봇의 글 받기. BotLoop가 켰을 때만 만들어 부른다.

    @doc: knowledge/semantic/design/Deploy.md#146-글-받기피드백-f5-켤-때만
    """

    def __init__(
        self,
        bot: FeedbackBot,
        folder: TelegramFolder,
        trading_dir: Path,
        *,
        chat_id: int,
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
    ) -> None:
        self._bot = bot
        self._folder = folder
        self._trading_dir = Path(trading_dir)
        self._chat_id = chat_id
        self._clock = clock
        self._monotonic = monotonic
        self.paths = FeedbackPaths(folder.folder / "feedback")
        # 쓰지 못해 고리마다 다시 쓸 표시(14.6.5, 14.6.6).
        self._unwritten_sent: dict[str, SentMark] = {}
        self._unwritten_held: dict[str, HeldMark] = {}
        self._closed: set[str] = set()
        self._polled_at: float | None = None

    # ---- 켤 때(14.6.1)

    def start(self) -> None:
        """받기 전에 한 번: 보낸 뒤 표시를 쓰기 전에 죽은 것을 메운다. 믿을 수 없으면 FeedbackStartRefused.

        @doc: knowledge/semantic/design/Deploy.md#1461-켤-때
        """
        from roboframework.notify.telegram import TelegramError

        day = self._today()
        if not callable(getattr(self._bot, "confirmations", None)) or not callable(
            getattr(self._bot, "close_confirmation", None)
        ):
            self._refuse(day, "텔레그램 연결에 confirmations와 close_confirmation이 없어 글 받기를 켤 수 없어요.")
        try:
            messages = self._bot.confirmations()
        except TelegramError as error:
            self._refuse(day, f"텔레그램 연결의 상태 파일을 읽지 못해 봇을 켜지 않았어요({error.kind}).")
        try:
            scan = feedback_files.scan_sent(self.paths, day)
        except FeedbackFileError:
            _LOG.error("cannot list the sent marks of %s; nothing is filled in", day)
            return
        if messages is None:
            if scan.marks or not scan.readable:
                self._refuse(
                    day,
                    "텔레그램 연결의 상태 파일이 사라졌는데 오늘 보낸 버튼 메시지의 표시가 있어 봇을 켜지 않았어요.",
                )
            return
        if not scan.readable:
            _LOG.error("some sent marks of %s are unreadable; nothing is filled in", day)
            return
        now = require_aware(self._clock(), "clock()")
        for mark in recover_sent(day=day, bot_messages=messages, sent=scan.marks, now=now):
            feedback_files.write_sent(self.paths, mark)
            _LOG.warning("filled in the sent mark of %s as %s", mark.request_id, mark.status)

    def _refuse(self, day: str, text: str) -> None:
        marker = self.paths.root / _REFUSED_NAME
        try:
            told = feedback_files.read_json_file(marker, 4096)
        except FeedbackFileError:
            told = None
        if not (isinstance(told, dict) and told.get("day") == day):
            try:
                self._bot.send_text(f"[텔레그램 봇] {text}", quick=True, timeout_seconds=_SEND_TIMEOUT)
                feedback_files.write_json_file(marker, {"day": day})
            except Exception as error:  # noqa: BLE001 - 알리지 못해도 켜지 않는 것은 같다.
                _LOG.error("cannot tell that the bot did not start: %s", type(error).__name__)
        raise FeedbackStartRefused(text)

    # ---- 고리마다

    def retry_unwritten(self) -> None:
        """쓰지 못한 표시를 다시 쓴다(14.6.5, 14.6.6).

        @doc: knowledge/semantic/design/Deploy.md#1466-파일이-깨지거나-디스크가-가득-찰-때
        """
        for request_id, mark in list(self._unwritten_sent.items()):
            try:
                feedback_files.write_sent(self.paths, mark)
            except OSError:
                continue
            del self._unwritten_sent[request_id]
            self._close_others(request_day(request_id), keep={request_id})
        for day, held in list(self._unwritten_held.items()):
            try:
                feedback_files.write_held(self.paths, held)
            except OSError:
                continue
            del self._unwritten_held[day]

    def polled(self) -> None:
        """받기에 성공한 때를 길어야 POLLED_EVERY마다 남긴다(9.1의 F5).

        @doc: knowledge/semantic/design/Deploy.md#1462-한-묶음의-차례
        """
        now = self._monotonic()
        if self._polled_at is not None and now - self._polled_at < POLLED_EVERY:
            return
        self._polled_at = now
        record = {"format": POLLED_FORMAT, "format_version": POLLED_FORMAT_VERSION,
                  "polled_at": require_aware(self._clock(), "clock()").isoformat()}
        try:
            feedback_files.write_json_file(self.paths.root / _POLLED_NAME, record)
        except OSError as error:
            _LOG.warning("cannot record the last poll: %s", type(error).__name__)

    # ---- 글(14.6.3)

    def handle_text(self, message: "ChatMessage") -> TextResult:
        """글 하나를 2.6의 차례로 다룬다. held를 먼저, 받으면 inbox를 쓰고 답을 정한다.

        @doc: knowledge/semantic/design/Deploy.md#1463-글
        """
        from roboframework.notify.telegram import MessageContent

        registered = (
            message.private and not message.forwarded and not message.edited and message.sender_id == self._chat_id
        )
        if not registered:
            _LOG.info("chat message %s is not a private message of the user; not taken", message.update_id)
            return TextResult(None)
        now = require_aware(self._clock(), "clock()")
        day = self._today()
        text = message.text if message.content is MessageContent.TEXT and (message.text or "").strip() else None
        view = self._view(day)
        decision = decide_text(
            BotTextState(
                registered=True,
                now=now,
                morning_sent=view.morning_sent,
                day_kind=view.day_kind,
                unreadable=view.unreadable,
                valid_answer=view.valid.answer if view.valid is not None else None,
                skipped=view.skipped,
                closed=view.closed,
                cutoff_at=self._cutoff_at(day),
                revisions_sent=sum(1 for r in view.requests if r.kind is RequestKind.REVISION and r.sent == "sent"),
                calls_used=feedback_files.read_calls_used(self.paths, day),
                text_length=len(text) if text is not None else 0,
            )
        )
        _LOG.info("chat message %s: row %d (%s)", message.update_id, decision.row, decision.reply)
        if decision.write_held:
            reason = decision.held_reason or "unreadable"
            if text is None and decision.accept:
                reason = "unreadable"
            held = HeldMark(day, now, reason)
            try:
                feedback_files.write_held(self.paths, held)
            except OSError as error:
                _LOG.error("cannot write held for %s: %s", day, type(error).__name__)
                # 글은 남지 않았다. 다시 쓰는 held는 읽지 못한 글의 날이다(14.6.6).
                self._unwritten_held[day] = HeldMark(day, now, "unreadable")
                return TextResult(HELD_FAILED_REPLY, important=True)
            self._unwritten_held.pop(day, None)
        if decision.accept and text is not None:
            try:
                feedback_files.write_inbox(
                    self.paths,
                    InboxText(day, message.update_id, message.message_id, sent_at=message.sent_at, text=text),
                )
            except (OSError, ValueError) as error:
                _LOG.error("cannot write the inbox text %s: %s", message.update_id, type(error).__name__)
                return TextResult(INBOX_FAILED_REPLY, important=True)
        if decision.write_held:
            # held를 쓴 뒤에 closed를 읽는다(2.5의 겹침).
            try:
                overlap = feedback_files.read_closed(self.paths, day) is not None
            except FeedbackFileError:
                overlap = True
            if overlap:
                return TextResult(BOT_REPLIES["overlap"], important=True)
        if text is None and decision.accept:
            return TextResult(NOT_TEXT_REPLY)
        return TextResult(decision.reply_text, important=decision.accept)

    # ---- 버튼(14.6.4)

    def handle_button(self, answer: "ConfirmationAnswer", *, waiting_in_outbox: bool) -> ButtonResult:
        """버튼 하나를 decide_button대로 다룬다. 답 파일이나 -k와 그 표시를 쓴 뒤 resolve에 줄 결과를 돌려준다.

        @doc: knowledge/semantic/design/Deploy.md#1464-버튼
        """
        from roboframework.notify.telegram import AnswerOutcome

        request_id = answer.request_id
        approved = str(answer.decision) == "approved" and not answer.expired
        pressed = Answer.APPROVED if approved else Answer.REJECTED
        if getattr(answer, "withdrawn", False) or request_id in self._closed:
            # close_confirmation으로 닫은 요청의 늦은 버튼이다(같은 묶음에서 이 봇이 막 닫은 것 포함). 거절로도 쓰지
            # 않는다. 닫은 글이 기본 글로 바뀌지 않게 note를 늘 준다.
            _LOG.info("button for the closed request %s; not written", request_id)
            return ButtonResult(AnswerOutcome.RETRY, note=SUPERSEDED_NOTE)
        if answer.expired and waiting_in_outbox:
            # 보낼 함에 남은 확인 요청의 버튼이다. 다시 보낼 메시지의 답을 잃지 않게 쓰지 않는다(14.2).
            _LOG.warning("expired answer for %s while its confirmation is still waiting; not written", request_id)
            return ButtonResult(AnswerOutcome.RETRY, note=WAITING_NOTE)
        if not _is_feedback_id(request_id):
            return self._write_answer(answer)
        day = request_day(request_id)
        view = self._view(day)
        processing, inbox_unreadable = self._processing(view)
        action = decide_button(
            request_id=request_id,
            valid_id=view.valid.request_id if view.valid is not None else None,
            answer=pressed,
            processing=processing,
            unreadable=view.unreadable or inbox_unreadable or view.base_id is None,
        )
        _LOG.info("button %s %s: %s", pressed, request_id, action)
        if action is ButtonAction.SUPERSEDED:
            return ButtonResult(AnswerOutcome.RETRY, note=SUPERSEDED_NOTE)
        if action is ButtonAction.UNREADABLE:
            return ButtonResult(AnswerOutcome.UNAVAILABLE, reply=BUTTON_UNREADABLE_REPLY)
        if action is ButtonAction.SEND_BOT_CONFIRM:
            return self._reask(view, request_id)
        return self._write_answer(answer)

    def _write_answer(self, answer: "ConfirmationAnswer") -> ButtonResult:
        from roboframework.notify.telegram import AnswerOutcome

        try:
            existing = self._folder.read_answer_checked(answer.request_id)
        except (AnswerFileError, ValueError):
            return ButtonResult(AnswerOutcome.UNAVAILABLE, reply=ANSWER_FAILED_REPLY)
        if existing is not None:
            if existing.decision == "approved":
                return ButtonResult(AnswerOutcome.APPROVED, already_recorded=True)
            return ButtonResult(AnswerOutcome.REJECTED)
        try:
            self._folder.write_answer(
                StoredAnswer(
                    request_id=answer.request_id,
                    decision=str(answer.decision),
                    expired=answer.expired,
                    answered_at=answer.answered_at,
                )
            )
        except (OSError, ValueError) as error:
            _LOG.error("cannot write the answer for %s: %s", answer.request_id, type(error).__name__)
            return ButtonResult(AnswerOutcome.UNAVAILABLE, reply=ANSWER_FAILED_REPLY)
        _LOG.info("answer %s for %s", answer.decision, answer.request_id)
        if str(answer.decision) == "approved" and not answer.expired:
            return ButtonResult(AnswerOutcome.APPROVED)
        return ButtonResult(AnswerOutcome.REJECTED)

    def _reask(self, view: _DayView, request_id: str) -> ButtonResult:
        """처리 중 누른 승인을 -k로 다시 묻는다. 보내고 표시를 쓴 뒤에 RETRY다."""
        from roboframework.notify.telegram import AnswerOutcome, TelegramError

        unavailable = ButtonResult(AnswerOutcome.UNAVAILABLE, reply=REASK_FAILED_REPLY)
        pressed = view.state_of(request_id)
        context_cutoff = self._cutoff_at(view.day)
        if pressed is None or view.base_id is None or context_cutoff is None:
            return unavailable
        try:
            reasks, plan, adjust_sha256 = reask_fields(pressed)
            names = self._bot.confirmations()
        except (ValueError, TelegramError) as error:
            _LOG.warning("cannot re-ask %s: %s", request_id, type(error).__name__)
            return unavailable
        if names is None:
            return unavailable
        open_at = context_cutoff + FEEDBACK_CUTOFF_BEFORE_OPEN
        now = require_aware(self._clock(), "clock()")
        if now >= open_at:
            return unavailable
        used = sorted({r.request_id for r in view.requests} | set(view.marks) | set(self._unwritten_sent))
        try:
            new_id = next_request_id(view.base_id, "k", used, bot_ids=tuple(names))
        except ValueError:
            return unavailable
        text = bot_confirm_message(
            header=f"{self._tag()} {view.day}",
            deadline=open_at.astimezone(_KST).strftime("%H:%M"),
            revised=plan == "revised",
        )
        try:
            sent = self._bot.send_confirmation(
                new_id, text, expires_at=open_at, quick=True, timeout_seconds=_SEND_TIMEOUT
            )
        except (TelegramError, ValueError) as error:
            _LOG.warning("cannot send the re-ask %s: %s", new_id, type(error).__name__)
            self._mark_quietly(SentMark(new_id, "not_sent", reason="send_failed"))
            return ButtonResult(AnswerOutcome.UNAVAILABLE, reply=REASK_FAILED_REPLY, error=error)
        mark = SentMark(
            new_id, "sent", sent_at=require_aware(self._clock(), "clock()"), message_id=_message_id(sent),
            reasks=reasks, plan=plan, adjust_sha256=adjust_sha256,
        )
        try:
            feedback_files.write_sent(self.paths, mark)
        except OSError as error:
            # 그 -k는 유효한 요청이 되지 않는다(다시 켜면 unrecorded로 메운다). 누른 버튼은 남긴다.
            _LOG.error("sent %s but cannot mark it sent: %s", new_id, type(error).__name__)
            return ButtonResult(AnswerOutcome.UNAVAILABLE, reply=ANSWER_FAILED_REPLY)
        _LOG.info("re-asked %s as %s (%s)", request_id, new_id, plan)
        self._close_others(view.day, keep={new_id, request_id})
        return ButtonResult(AnswerOutcome.RETRY, note=REASKED_NOTE)

    # ---- 보낼 함의 버튼 메시지(14.6.5)

    def may_send(self, content: Mapping[str, Any]) -> bool:
        """그날의 유효한 요청이나 supersedes에 답이 있으면 보내지 않고 not_sent/answered를 쓴다.

        @doc: knowledge/semantic/design/Deploy.md#1465-보낼-함의-버튼-메시지
        """
        request_id = content.get("request_id")
        if not isinstance(request_id, str) or not _is_feedback_id(request_id):
            return True
        view = self._view(request_day(request_id))
        answered = view.valid is not None and view.valid.answer is not None
        supersedes = content.get("supersedes")
        if not answered and isinstance(supersedes, str):
            try:
                answered = self._folder.read_answer_checked(supersedes) is not None
            except (AnswerFileError, ValueError):
                answered = False
        if not answered:
            return True
        _LOG.info("%s is not sent: the live request is answered", request_id)
        self._mark_quietly(SentMark(request_id, "not_sent", reason="answered"))
        return False

    def sent(self, content: Mapping[str, Any], result: object) -> None:
        """버튼 메시지를 보냈다. sent 표시를 쓰고 그 뒤에 그날의 다른 버튼을 닫는다.

        @doc: knowledge/semantic/design/Deploy.md#1465-보낼-함의-버튼-메시지
        """
        request_id = content.get("request_id")
        if not isinstance(request_id, str) or not _is_feedback_id(request_id):
            return
        mark = SentMark(
            request_id, "sent", sent_at=require_aware(self._clock(), "clock()"), message_id=_message_id(result)
        )
        try:
            feedback_files.write_sent(self.paths, mark)
        except OSError as error:
            _LOG.error("sent %s but cannot mark it sent yet: %s", request_id, type(error).__name__)
            self._unwritten_sent[request_id] = mark
            return
        self._close_others(request_day(request_id), keep={request_id})

    def dropped(self, content: Mapping[str, Any] | None) -> None:
        """보내지 못하고 failed/로 옮긴 버튼 메시지. 표시가 없으면 not_sent/send_failed를 쓴다.

        @doc: knowledge/semantic/design/Deploy.md#1465-보낼-함의-버튼-메시지
        """
        if content is None or content.get("kind") != "confirmation":
            return
        request_id = content.get("request_id")
        if not isinstance(request_id, str) or not _is_feedback_id(request_id) or request_id in self._unwritten_sent:
            return
        from roboframework.notify.telegram import TelegramError

        try:
            if feedback_files.read_sent(self.paths, request_id) is not None:
                return
            names = self._bot.confirmations() or {}
        except (FeedbackFileError, TelegramError):
            return
        if request_id in names:
            # 연결의 상태 파일에는 보낸 것으로 남았다(보낸 뒤 지우기 전에 죽음). 보낸 것으로 적는다.
            self.sent(content, _Sent(names[request_id]))
            return
        self._mark_quietly(SentMark(request_id, "not_sent", reason="send_failed"))

    # ---- 그날의 상태(14.6.3)

    def _view(self, day: str) -> _DayView:
        from roboframework.services.trading import TradingDays, TradingStateError

        unreadable = False
        day_kind = DayKind.APPROVAL
        skipped = False
        state_requests: list[dict[str, Any]] = []
        try:
            state = TradingDays(self._trading_dir).read(date.fromisoformat(day))
            day_kind = DayKind.APPROVAL if state.needs_approval else DayKind.LIST
            skipped = (state.order or {}).get("detail") == _SKIP_DETAIL
            state_requests = self._state_requests(day)
        except (TradingStateError, ValueError, OSError):
            unreadable = True
        try:
            scan = feedback_files.scan_sent(self.paths, day)
            marks = dict(scan.marks)
            unreadable = unreadable or not scan.readable
        except FeedbackFileError:
            marks, unreadable = {}, True
        hashes = {r["request_id"]: r.get("adjust_sha256") for r in state_requests}
        ids = sorted({*hashes, *marks})
        requests = []
        for request_id in ids:
            mark = marks.get(request_id)
            try:
                stored = self._folder.read_answer_checked(request_id)
            except (AnswerFileError, ValueError):
                stored, unreadable = None, True
            sha = hashes.get(request_id) if request_kind(request_id) is RequestKind.REVISION else None
            if mark is not None and mark.adjust_sha256 is not None:
                sha = mark.adjust_sha256
            try:
                requests.append(
                    RequestState(
                        request_id,
                        sent=mark.status if mark is not None else None,
                        sent_at=mark.sent_at if mark is not None and mark.status == "sent" else None,
                        answer=Answer(stored.decision) if stored is not None else None,
                        adjust_sha256=sha,
                        reasks=mark.reasks if mark is not None else None,
                        reask_plan=mark.plan if mark is not None else None,
                    )
                )
            except (ValueError, TypeError):
                unreadable = True
        base_id = next(
            (r.request_id for r in requests if r.kind in (RequestKind.TRADE, RequestKind.LIST) and r.sent == "sent"),
            None,
        )
        valid = None
        if base_id is not None:
            day_kind = DayKind.APPROVAL if request_kind(base_id) is RequestKind.TRADE else DayKind.LIST
            valid = valid_request(requests, base_id)
            unreadable = unreadable or valid is None
        try:
            closed = feedback_files.read_closed(self.paths, day) is not None
        except FeedbackFileError:
            closed, unreadable = False, True
        text_requests = tuple(
            r["request_id"] for r in state_requests
            if request_kind(r["request_id"]) in (RequestKind.REVISION, RequestKind.CONFIRM_ORIGINAL)
            and r["status"] in ("queued", "put")
        )
        return _DayView(
            day=day, day_kind=day_kind, base_id=base_id, requests=tuple(requests), valid=valid,
            unreadable=unreadable, skipped=skipped, closed=closed, text_requests=text_requests, marks=marks,
        )

    def _state_requests(self, day: str) -> list[dict[str, Any]]:
        """매매 서비스의 상태 파일의 requests[](읽기만). 없으면 빈 목록, 모양이 틀리면 ValueError."""
        path = self._trading_dir / "service" / "days" / f"{day}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        raw = data.get("requests", []) if isinstance(data, dict) else None
        if not isinstance(raw, list):
            raise ValueError("requests must be a list")
        out = []
        for item in raw:
            if not isinstance(item, dict) or item.get("status") not in _REQUEST_STATUSES:
                raise ValueError("bad request entry")
            request_id = feedback_files.require_request_id(item.get("request_id"))
            if request_day(request_id) != day:
                raise ValueError("request of another day")
            sha = item.get("adjust_sha256")
            if sha is not None and not isinstance(sha, str):
                raise ValueError("adjust_sha256 must be a str")
            out.append({"request_id": request_id, "status": item["status"], "adjust_sha256": sha})
        return out

    def _processing(self, view: _DayView) -> tuple[bool, bool]:
        """(처리 중인지, 그것을 정하는 파일을 읽지 못했는지)."""
        scan = feedback_files.scan_inbox(self.paths, view.day)
        unreadable = scan.skipped > 0
        handled: set[int] = set()
        for item in feedback_files.read_interpreted(self.paths, view.day):
            try:
                if feedback_files.read_done(self.paths, view.day, item.seq) is not None:
                    handled.update(item.update_ids)
            except FeedbackFileError:
                unreadable = True
        try:
            processing = texts_processing(
                inbox_ids={text.update_id for text in scan.texts},
                handled_ids=handled,
                text_requests=view.text_requests,
                sent=view.marks,
            )
        except ValueError:
            return True, True
        return processing or scan.over_limit, unreadable

    def _cutoff_at(self, day: str) -> datetime | None:
        try:
            context = feedback_files.read_context(self.paths, day)
        except FeedbackFileError:
            return None
        if context is None or context.day != day:
            return None
        return context.cutoff_at

    def _close_others(self, day: str, *, keep: set[str]) -> None:
        """그날의 다른 확인 요청(답 파일이 없는 것)의 버튼을 닫는다. 실패해도 경고만 남긴다."""
        from roboframework.notify.telegram import TelegramError

        try:
            names = self._bot.confirmations() or {}
        except TelegramError as error:
            _LOG.warning("cannot list confirmations to close: %s", error.kind)
            return
        for name in sorted(names):
            if name in keep or name in self._closed or not _is_feedback_id(name) or request_day(name) != day:
                continue
            try:
                if self._folder.read_answer_checked(name) is not None:
                    continue
            except (AnswerFileError, ValueError):
                continue
            try:
                self._bot.close_confirmation(name, CLOSED_NOTE, quick=True, timeout_seconds=_BUTTON_TIMEOUT)
            except (TelegramError, ValueError) as error:
                _LOG.warning("cannot close %s: %s", name, type(error).__name__)
                continue
            self._closed.add(name)

    def _mark_quietly(self, mark: SentMark) -> None:
        try:
            feedback_files.write_sent(self.paths, mark)
        except OSError as error:
            _LOG.error("cannot write the sent mark of %s: %s", mark.request_id, type(error).__name__)

    def _tag(self) -> str:
        from roboframework.services.trading import account_tag

        return account_tag(self._trading_dir)

    def _today(self) -> str:
        return require_aware(self._clock(), "clock()").astimezone(_KST).date().isoformat()


@dataclass(frozen=True)
class _Sent:
    message_id: int


def _is_feedback_id(request_id: str) -> bool:
    try:
        feedback_files.require_request_id(request_id)
    except ValueError:
        return False
    return True


def _message_id(result: object) -> int | None:
    value = getattr(result, "message_id", None)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
