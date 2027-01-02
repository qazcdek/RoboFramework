"""텔레그램 봇 하나로 알림과 확인 요청을 보내고 명령과 버튼 응답을 받는 연결과 시험 명령.

봇은 받은 것을 정해진 모양으로 돌려줄 뿐이고 주문·한도·실전 사용을 바꾸지 않는다.

@doc: knowledge/semantic/design/Connectors.md#8-텔레그램-봇
"""

import argparse
import enum
import json
import logging
import math
import os
import re
import sys
import threading
import time as _time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from roboframework.market import Market, require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.pacing import CallPacer, require_duration
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.notify.live import (
    LIVE_BUTTONS,
    LIVE_HEAD,
    LIVE_REQUEST_START,
    PAPER_BUTTONS,
    account_of_request,
)

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone
_API = "https://api.telegram.org"
_MESSAGE_LIMIT = 4096
_MAX_POLL_TIMEOUT = 25
_MAX_RETRY_AFTER = 60
_MAX_SEND_TIMEOUT = 300
_KEEP_ANSWERED = timedelta(days=7)
# close_confirmation의 고치기가 실패했을 때 다시 해 보는 간격(Connectors.md 8.3): 5초부터 두 배씩, 많아야 5분.
_CLOSE_RETRY_FIRST = timedelta(seconds=5)
_CLOSE_RETRY_MAX = timedelta(minutes=5)
_ALLOWED_UPDATES = ["message", "edited_message", "callback_query"]
_TOKEN_NAME = "TELEGRAM_BOT_TOKEN"
_CHAT_NAME = "TELEGRAM_CHAT_ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9_.-]{1,60}")
_MARKDOWN_SPECIAL = re.compile(r"([\\_*\[\]()~`>#+\-=|{}.!])")
_NOT_MODIFIED = "message is not modified"
_BUTTON_PREFIX = re.compile(r"[a-z0-9_]{1,16}")
_COMMAND_WORD = re.compile(r"[a-z0-9_]{1,32}")
_APPROVAL_PREFIXES = ("a", "r")
_BUTTON_DATA_BYTES = 64
# 더 받는 버튼의 답이 다음 받기(/halt)를 늦추지 않게 두는 한도(Connectors.md 8.3).
# 답은 poll 하나에 한 번이고, 호출 간격 1초와 더해 3.9초를 넘지 않는다.
_PRESS_ANSWER_SECONDS = 2.9
_PRESS_NOTICE_LIMIT = 200
# getUpdates가 한 번에 주는 최대 수(limit의 기본값).
_UPDATES_LIMIT = 100


class TelegramError(Exception):
    """텔레그램 연결의 실패. kind는 실패의 종류, code는 응답의 error_code나 HTTP 상태다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """

    def __init__(
        self,
        message: str,
        *,
        kind: FailureKind = FailureKind.UNKNOWN,
        code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self._kind = kind
        self._code = code
        self._retry_after = retry_after

    @property
    def retry_after(self) -> int | None:
        """429면 다시 보내도 되기까지의 초(응답의 parameters.retry_after). 그 밖은 None."""
        return self._retry_after

    @property
    def kind(self) -> FailureKind:
        """실패의 종류."""
        return self._kind

    @property
    def code(self) -> int | None:
        """응답의 error_code나 HTTP 상태. 없으면 None."""
        return self._code


class TelegramNotSent(TelegramError):
    """텔레그램이 받지 않은 실패(429, 4xx). 다시 보내도 두 번 가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """


class TelegramMaybeSent(TelegramError):
    """보냈는지 알 수 없는 실패(연결 실패, 시간 초과, 5xx, 모양이 틀린 답). 다시 보내면 두 번 갈 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """


class CommandName(enum.StrEnum):
    """받은 명령의 이름.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    STATUS = "status"
    HALT = "halt"
    RESUME = "resume"
    PAPER_HALT = "paper_halt"
    PAPER_RESUME = "paper_resume"
    LIVE_HALT = "live_halt"
    LIVE_RESUME = "live_resume"
    AUTO = "auto"
    FILLS = "fills"
    PAPER_PORTFOLIO = "paper_portfolio"
    LIVE_PORTFOLIO = "live_portfolio"
    TRANSFER = "transfer"
    HELP = "help"
    UNKNOWN = "unknown"


_COMMANDS = {
    "status": CommandName.STATUS,
    "halt": CommandName.HALT,
    "resume": CommandName.RESUME,
    "paper_halt": CommandName.PAPER_HALT,
    "paper_resume": CommandName.PAPER_RESUME,
    "live_halt": CommandName.LIVE_HALT,
    "live_resume": CommandName.LIVE_RESUME,
    "auto": CommandName.AUTO,
    "fills": CommandName.FILLS,
    "paper_fills": CommandName.FILLS,
    "paper_portfolio": CommandName.PAPER_PORTFOLIO,
    "live_portfolio": CommandName.LIVE_PORTFOLIO,
    "transfer": CommandName.TRANSFER,
    "help": CommandName.HELP,
    "start": CommandName.HELP,
}


class Decision(enum.StrEnum):
    """확인 요청의 답.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    APPROVED = "approved"
    REJECTED = "rejected"


class AnswerOutcome(enum.StrEnum):
    """봇이 정한 버튼 응답의 결과. 알림과 메시지에 보일 것을 정한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    APPROVED = "approved"
    REJECTED = "rejected"
    RETRY = "retry"
    UNAVAILABLE = "unavailable"


_OUTCOME_NOTICES = {
    AnswerOutcome.APPROVED: "승인함",
    AnswerOutcome.REJECTED: "거절함",
    AnswerOutcome.RETRY: "다시 확인 필요",
    AnswerOutcome.UNAVAILABLE: "지금 받을 수 없음",
}
_NOTE_LIMIT = 200


@dataclass(frozen=True, slots=True, kw_only=True)
class _Deferred:
    # 미뤄 둔 버튼 응답 하나. 같은 요청의 뒤 응답들의 콜백 id도 함께 둔다.
    callback_id: str
    request_id: str
    extra_callbacks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class SentMessage:
    """보낸 메시지 하나.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """

    message_id: int
    chat_id: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Command:
    """대화에서 받은 명령 하나.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    name: CommandName
    args: tuple[str, ...]
    message_id: int
    sent_at: datetime
    # poll이 낸 사건에는 늘 있다. 다시 온 업데이트를 거르는 데 쓴다.
    update_id: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmationAnswer:
    """확인 요청에 대한 답. 만료 뒤의 답과 모르는 요청은 거절이다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    request_id: str
    decision: Decision
    expired: bool
    answered_at: datetime
    update_id: int | None = None
    # close_confirmation으로 닫은 요청에 온 응답이다. decision은 늘 REJECTED다.
    withdrawn: bool = False


class MessageContent(enum.StrEnum):
    """명령이 아닌 메시지의 종류. 텔레그램 Message의 같은 이름 칸이 있는지로 정한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    TEXT = "text"
    ANIMATION = "animation"
    PHOTO = "photo"
    STICKER = "sticker"
    DOCUMENT = "document"
    VOICE = "voice"
    VIDEO = "video"
    VIDEO_NOTE = "video_note"
    AUDIO = "audio"
    LOCATION = "location"
    CONTACT = "contact"
    POLL = "poll"
    OTHER = "other"


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatMessage:
    """허락한 대화에서 받은 명령이 아닌 메시지 하나. 글은 repr에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    update_id: int
    message_id: int
    sent_at: datetime
    text: str | None = field(repr=False)
    content: MessageContent
    sender_id: int | None
    private: bool
    forwarded: bool
    edited: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ButtonPress:
    """button_prefixes로 켠 앞말의 버튼을 누른 것 하나. 뜻은 부르는 쪽이 정한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    data: str
    message_id: int | None
    pressed_at: datetime
    update_id: int
    sender_id: int | None
    sender_is_bot: bool | None
    chat_type: str | None
    callback_id: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExtraCommand:
    """extra_commands로 켠 이름의 명령 하나.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    name: str
    args: tuple[str, ...]
    message_id: int
    sent_at: datetime
    update_id: int
    sender_id: int | None
    sender_is_bot: bool | None
    chat_type: str | None


# poll이 돌려주는 사건이다. 뒤의 둘은 켰을 때만 나온다.
TelegramEvent = Command | ConfirmationAnswer | ChatMessage | ButtonPress | ExtraCommand


@dataclass(frozen=True, slots=True, kw_only=True)
class _Pending:
    expires_at: datetime
    message_id: int
    decision: Decision | None = None
    # 보낸 글(만료 줄 포함). 이 기능 전의 상태 파일에는 없다.
    text: str | None = None
    # 답 없이 만료되어 메시지를 고쳤다. note가 있으면 close_confirmation의 고치기를 마쳤다.
    closed: bool = False
    # close_confirmation의 닫은 글. 있으면 답 없이 닫은 요청이다.
    note: str | None = None
    # 닫기의 고치기가 실패한 수와 다음에 해 볼 시각. 실패한 적이 없으면 0과 None이다.
    close_retries: int = 0
    close_retry_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _State:
    offset: int | None
    confirmations: Mapping[str, _Pending]

    def to_json(self, now: datetime) -> str:
        kept = {
            request_id: _pending_json(pending)
            for request_id, pending in self.confirmations.items()
            if pending.expires_at + _KEEP_ANSWERED >= now
        }
        return json.dumps({"offset": self.offset, "confirmations": kept})

    @classmethod
    def from_json(cls, data: object) -> "_State":
        if not isinstance(data, dict):
            raise ValueError("state must be an object")
        offset = data.get("offset")
        if offset is not None and (isinstance(offset, bool) or not isinstance(offset, int)):
            raise ValueError("offset must be an integer")
        raw = data.get("confirmations")
        if not isinstance(raw, dict):
            raise ValueError("confirmations must be an object")
        confirmations = {}
        for request_id, item in raw.items():
            if not isinstance(item, dict):
                raise ValueError("confirmation must be an object")
            expires_at = datetime.fromisoformat(item["expires_at"])
            if expires_at.utcoffset() is None:
                raise ValueError("expiry has no time zone")
            message_id = item["message_id"]
            if isinstance(message_id, bool) or not isinstance(message_id, int):
                raise ValueError("message_id must be an integer")
            decision = item.get("decision")
            text = item.get("text")
            if text is not None and not isinstance(text, str):
                raise ValueError("text must be a string")
            closed = item.get("closed", False)
            if not isinstance(closed, bool):
                raise ValueError("closed must be a boolean")
            note = item.get("note")
            if note is not None and not isinstance(note, str):
                raise ValueError("note must be a string")
            retries = item.get("close_retries", 0)
            if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
                raise ValueError("close_retries must be a non-negative integer")
            raw_retry_at = item.get("close_retry_at")
            retry_at = None if raw_retry_at is None else datetime.fromisoformat(raw_retry_at)
            if retry_at is not None and retry_at.utcoffset() is None:
                raise ValueError("close_retry_at has no time zone")
            confirmations[request_id] = _Pending(
                expires_at=expires_at,
                message_id=message_id,
                decision=None if decision is None else Decision(decision),
                text=text,
                closed=closed,
                note=note,
                close_retries=retries,
                close_retry_at=retry_at,
            )
        return cls(offset=offset, confirmations=confirmations)


def _pending_json(pending: _Pending) -> dict[str, object]:
    item: dict[str, object] = {
        "expires_at": pending.expires_at.isoformat(),
        "message_id": pending.message_id,
        "decision": None if pending.decision is None else str(pending.decision),
        "text": pending.text,
        "closed": pending.closed,
    }
    if pending.note is not None:
        # 닫은 요청에만 쓴다. 닫지 않으면 파일이 이 칸 전과 바이트까지 같다.
        item["note"] = pending.note
    if pending.close_retry_at is not None:
        # 닫기의 고치기가 실패했을 때만 쓴다.
        item["close_retries"] = pending.close_retries
        item["close_retry_at"] = pending.close_retry_at.isoformat()
    return item


def escape_markdown(text: str) -> str:
    """MarkdownV2에서 글자 그대로 보이게 특수 문자 앞에 \\를 붙인다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    return _MARKDOWN_SPECIAL.sub(r"\\\1", text)


class TelegramBot:
    """텔레그램 봇 하나와 대화 하나. 보내기, 확인 요청, 메시지 고치기, 긴 폴링 받기를 한다.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """

    def __init__(
        self,
        *,
        token: str,
        chat_id: int,
        state_path: str | os.PathLike[str],
        call_interval: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 3,
        button_prefixes: Sequence[str] = (),
        extra_commands: Sequence[str] = (),
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._token = require_secret(token, "token")
        if isinstance(chat_id, bool) or not isinstance(chat_id, int):
            raise TypeError(f"chat_id must be int, got {type(chat_id).__name__}")
        if not isinstance(state_path, str | os.PathLike):
            raise TypeError(f"state_path must be a path, got {type(state_path).__name__}")
        if isinstance(max_rate_limit_retries, bool) or not isinstance(max_rate_limit_retries, int):
            raise TypeError(
                f"max_rate_limit_retries must be int, got {type(max_rate_limit_retries).__name__}"
            )
        if max_rate_limit_retries < 0:
            raise ValueError(
                f"max_rate_limit_retries must not be negative, got {max_rate_limit_retries}"
            )
        self._button_prefixes = _names(button_prefixes, "button_prefixes", _BUTTON_PREFIX, _APPROVAL_PREFIXES)
        self._extra_commands = _names(extra_commands, "extra_commands", _COMMAND_WORD, _COMMANDS)
        # 이 poll 뒤에 answer_press를 아직 보낼 수 있는지.
        self._press_answer_left = False
        self._caught_up = False
        self._chat_id = chat_id
        self._state_path = Path(state_path)
        self._max_rate_limit_retries = max_rate_limit_retries
        self._http = require_callable(http, "http") or urllib_http
        self._clock = require_callable(clock, "clock") or _utc_now
        self._sleep = require_callable(sleep, "sleep") or _time.sleep
        self._pacer = CallPacer(
            require_duration(call_interval, "call_interval"), monotonic=monotonic, sleep=sleep
        )
        self._state: _State | None = None
        # poll(save_offset=False)로 받았으나 아직 상태 파일에 남기지 않은 위치.
        self._unsaved_offset: int | None = None
        # defer_answers로 미뤄 둔, 아직 정하지 않은 버튼 응답(update_id로 찾는다).
        self._deferred: dict[int, _Deferred] = {}

    @classmethod
    def from_env(
        cls,
        *,
        state_path: str | os.PathLike[str],
        lookup: Callable[[str], str | None] | None = None,
        environ: Mapping[str, str] | None = None,
        **options: object,
    ) -> "TelegramBot":
        """토큰은 get_secret("TELEGRAM_BOT_TOKEN"), 대화 id는 환경 변수 TELEGRAM_CHAT_ID로 만든다.

        @doc: knowledge/semantic/design/Connectors.md#81-만들기
        """
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        try:
            token = lookup(_TOKEN_NAME)
        except Exception as error:
            # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣는다.
            raise TelegramError(f"cannot read {_TOKEN_NAME}: {type(error).__name__}") from None
        if not isinstance(token, str) or not token.strip():
            raise TelegramError(f"{_TOKEN_NAME} is not set")
        raw = (os.environ if environ is None else environ).get(_CHAT_NAME, "").strip()
        if not raw:
            raise TelegramError(f"{_CHAT_NAME} is not set")
        try:
            chat_id = int(raw)
        except ValueError:
            raise TelegramError(f"{_CHAT_NAME} must be an integer") from None
        return cls(
            token=token.strip(),
            chat_id=chat_id,
            state_path=state_path,
            **options,  # type: ignore[arg-type]
        )

    def __repr__(self) -> str:
        return f"TelegramBot(chat_id={self._chat_id})"

    @property
    def chat_id(self) -> int:
        """알림을 보내고 명령을 받는 대화."""
        return self._chat_id

    @property
    def caught_up(self) -> bool:
        """마지막 poll이 쌓인 업데이트를 다 받았는지. poll 전이거나 실패했으면 거짓이다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        return self._caught_up

    def send_text(
        self, text: str, *, quick: bool = False, timeout_seconds: float | None = None
    ) -> tuple[SentMessage, ...]:
        """글을 그대로 보이게 보낸다. 한도보다 길면 줄바꿈에서 나눠 차례로 보낸다.

        quick이면 429에서 기다리지 않고 TelegramNotSent를 낸다. timeout_seconds는 호출 하나의 전체 한도다.

        @doc: knowledge/semantic/design/Connectors.md#82-보내기
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(text, str):
            raise TypeError(f"text must be str, got {type(text).__name__}")
        chunks = _split_text(text, _MESSAGE_LIMIT)
        if not chunks:
            raise ValueError("text must not be empty")
        return tuple(self._send(escape_markdown(chunk), **options) for chunk in chunks)

    def send_buttons(
        self,
        text: str,
        buttons: Sequence[Sequence[tuple[str, str]]],
        *,
        plain: bool = False,
        link_preview: bool = True,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> tuple[SentMessage, ...]:
        """글을 send_text처럼 보내고 마지막 글에 버튼을 단다. buttons는 줄마다 (글, data)이고 data는 켠 앞말로 시작한다.
        plain이면 서식 없이 나누지 않고 한 통으로 보낸다. link_preview가 거짓이면 링크 미리 보기를 끈다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(text, str):
            raise TypeError(f"text must be str, got {type(text).__name__}")
        if not isinstance(plain, bool) or not isinstance(link_preview, bool):
            raise TypeError("plain and link_preview must be bool")
        rows = []
        for row in buttons:
            cells = []
            for label, data in row:
                if not isinstance(label, str) or not isinstance(data, str):
                    raise TypeError("a button must be a (text, data) pair of str")
                if not label.strip():
                    raise ValueError("button text must not be empty")
                if not self._takes_button(data) or not data.partition(":")[2] or len(data.encode()) > _BUTTON_DATA_BYTES:
                    raise ValueError(
                        f"button data must start with an enabled prefix and fit in {_BUTTON_DATA_BYTES} bytes"
                    )
                cells.append({"text": label, "callback_data": data})
            if not cells:
                raise ValueError("a button row must not be empty")
            rows.append(cells)
        if not rows:
            raise ValueError("buttons must not be empty")
        if plain:
            if not text.strip() or _utf16_length(text) > _MESSAGE_LIMIT:
                raise ValueError(f"plain text must be 1-{_MESSAGE_LIMIT} characters")
            chunks = [text]
        else:
            chunks = _split_text(text, _MESSAGE_LIMIT)
        if not chunks:
            raise ValueError("text must not be empty")
        last = len(chunks) - 1
        return tuple(
            self._send(
                chunk if plain else escape_markdown(chunk),
                plain=plain,
                link_preview=link_preview,
                reply_markup={"inline_keyboard": rows} if index == last else None,
                **options,
            )
            for index, chunk in enumerate(chunks)
        )

    def answer_press(self, press: ButtonPress, text: str) -> bool:
        """더 받은 버튼에 짧은 글을 띄운다. 띄웠으면 참이다. 실패는 예외가 아니라 거짓이다.

        승인과 /halt를 늦추지 않게 한다: 정하지 않은 승인 응답이 있으면 RuntimeError, 기다리지 않고 호출 하나는 2.9초까지,
        poll 하나에 한 번만 보낸다(그 뒤는 보내지 않고 거짓).

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        if not isinstance(press, ButtonPress):
            raise TypeError("press must be ButtonPress")
        if not isinstance(text, str):
            raise TypeError(f"text must be str, got {type(text).__name__}")
        if not text.strip():
            raise ValueError("text must not be empty")
        if self._deferred:
            raise RuntimeError("resolve() every deferred answer before answer_press()")
        if not self._press_answer_left:
            return False
        self._press_answer_left = False
        try:
            self._call(
                "answerCallbackQuery",
                {"callback_query_id": press.callback_id, "text": _cut(text.strip(), _PRESS_NOTICE_LIMIT)},
                quick=True,
                timeout_seconds=_PRESS_ANSWER_SECONDS,
            )
        except TelegramError as error:
            _LOG.warning("cannot answer a button press: %s", error.kind)
            return False
        return True

    def send_markdown(
        self, markdown: str, *, quick: bool = False, timeout_seconds: float | None = None
    ) -> SentMessage:
        """MarkdownV2로 쓴 글을 그대로 보낸다. 나누지 않으므로 한도보다 길면 ValueError다."""
        options = _send_options(quick, timeout_seconds)
        if not isinstance(markdown, str):
            raise TypeError(f"markdown must be str, got {type(markdown).__name__}")
        if not markdown.strip():
            raise ValueError("markdown must not be empty")
        if _utf16_length(markdown) > _MESSAGE_LIMIT:
            raise ValueError(f"markdown must fit in {_MESSAGE_LIMIT} characters")
        return self._send(markdown, **options)

    def send_confirmation(
        self,
        request_id: str,
        text: str,
        *,
        expires_at: datetime,
        buttons: tuple[str, str] = PAPER_BUTTONS,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> SentMessage:
        """승인·거절 버튼이 달린 확인 요청을 보내고 상태 파일에 남긴다. quick과 timeout_seconds는 send_text와 같다.
        buttons는 (승인, 거절) 버튼의 글이다. 실전의 요청은 LIVE_BUTTONS와 실전의 글머리가 있어야 보낸다.

        @doc: knowledge/semantic/design/Connectors.md#82-보내기
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("request_id must be 1-60 letters, digits, '_', '.' or '-'")
        if not isinstance(text, str):
            raise TypeError(f"text must be str, got {type(text).__name__}")
        if not text.strip():
            raise ValueError("text must not be empty")
        approve, reject = _confirmation_labels(request_id, text, buttons)
        require_aware(expires_at, "expires_at")
        now = self._now()
        if expires_at <= now:
            raise ValueError("expires_at must be in the future")
        state = self._load_state()
        if request_id in state.confirmations:
            raise ValueError(f"confirmation {request_id} was already sent")
        local = expires_at.astimezone(_KST).strftime("%Y-%m-%d %H:%M")
        full = f"{text}\n\n(만료: {local} KST)"
        if _utf16_length(full) > _MESSAGE_LIMIT:
            raise ValueError(f"text must fit in {_MESSAGE_LIMIT} characters with the expiry")
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": approve, "callback_data": f"a:{request_id}"},
                    {"text": reject, "callback_data": f"r:{request_id}"},
                ]
            ]
        }
        sent = self._send(escape_markdown(full), reply_markup=keyboard, **options)
        pending = _Pending(expires_at=expires_at, message_id=sent.message_id, text=full)
        updated = replace(state, confirmations={**state.confirmations, request_id: pending})
        self._save_state(updated, now)
        return sent

    def edit_message(
        self, message_id: int, text: str, *, quick: bool = False, timeout_seconds: float | None = None
    ) -> None:
        """보낸 메시지의 글을 바꾸고 빈 키보드를 보내 버튼을 없앤다. 글이 같으면 성공으로 본다.

        @doc: knowledge/semantic/design/Connectors.md#82-보내기
        """
        options = _send_options(quick, timeout_seconds)
        if isinstance(message_id, bool) or not isinstance(message_id, int):
            raise TypeError(f"message_id must be int, got {type(message_id).__name__}")
        if not isinstance(text, str):
            raise TypeError(f"text must be str, got {type(text).__name__}")
        if not text.strip() or _utf16_length(text) > _MESSAGE_LIMIT:
            raise ValueError(f"text must be 1-{_MESSAGE_LIMIT} characters")
        try:
            self._call(
                "editMessageText",
                {
                    "chat_id": self._chat_id,
                    "message_id": message_id,
                    "text": escape_markdown(text),
                    "parse_mode": "MarkdownV2",
                    "reply_markup": {"inline_keyboard": []},
                },
                **options,
            )
        except TelegramError as error:
            if error.code == 400 and _NOT_MODIFIED in str(error):
                return
            raise

    def poll(
        self,
        timeout: int = _MAX_POLL_TIMEOUT,
        *,
        save_offset: bool = True,
        quick: bool = False,
        send_timeout_seconds: float | None = None,
        defer_answers: bool = False,
    ) -> tuple[TelegramEvent, ...]:
        """getUpdates를 한 번 불러 이 대화의 명령, 버튼 응답, 명령이 아닌 메시지를 돌려준다.

        save_offset이 참이면 받기 위치를 먼저 남긴다. 거짓이면 위치는 메모리에만 두고 save_offset()이 남긴다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        if isinstance(timeout, bool) or not isinstance(timeout, int):
            raise TypeError(f"timeout must be int, got {type(timeout).__name__}")
        if not 0 <= timeout <= _MAX_POLL_TIMEOUT:
            raise ValueError(f"timeout must be 0-{_MAX_POLL_TIMEOUT} seconds")
        if not isinstance(save_offset, bool):
            raise TypeError("save_offset must be bool")
        if not isinstance(defer_answers, bool):
            raise TypeError("defer_answers must be bool")
        if defer_answers and save_offset:
            # 정하기 전에 죽었을 때 응답을 잃지 않으려면 위치를 정한 뒤에 남겨야 한다.
            raise ValueError("defer_answers needs save_offset=False")
        # 버튼 응답에 대한 답(answerCallbackQuery, 메시지 고치기)에 쓴다.
        answer_options = _send_options(quick, send_timeout_seconds)
        if self._unsaved_offset is not None:
            # 더 큰 offset으로 받으면 텔레그램이 앞의 업데이트를 지우므로 저장하기 전에는 받지 않는다.
            raise RuntimeError("call save_offset() before the next poll")
        # 남은 미룬 응답은 앞 poll이 상태를 쓰지 못한 것이다. 같은 업데이트로 다시 오므로 버린다.
        self._deferred.clear()
        self._press_answer_left = True
        self._caught_up = False
        state = self._load_state()
        if state.offset is None:
            return self._skip_backlog(state)
        start = state.offset
        updates = self._updates(
            {"offset": start, "timeout": timeout, "allowed_updates": _ALLOWED_UPDATES}
        )
        now = self._now()
        offset = start
        confirmations = dict(state.confirmations)
        events: list[TelegramEvent] = []
        # 더 받는 버튼과 명령. 긴급 정지와 승인보다 앞서지 않게 묶음의 맨 뒤에 붙인다.
        extras: list[ButtonPress | ExtraCommand] = []
        notices: list[tuple[str, str]] = []
        # 고칠 확인 요청과 붙일 결과 줄. 상태 파일을 쓰고 알림을 띄운 뒤에 고친다.
        edits: list[tuple[str, _Pending, str]] = []
        for update_id, update in updates:
            offset = max(offset, update_id + 1)
            if "message" in update or "edited_message" in update:
                edited = "message" not in update
                message = update["edited_message"] if edited else update["message"]
                event = self._message(update_id, message, edited=edited)
                if isinstance(event, ExtraCommand):
                    extras.append(event)
                elif event is not None:
                    events.append(event)
            elif (
                self._button_prefixes
                and (press := self._press(update_id, update.get("callback_query"), now)) is not None
            ):
                extras.append(press)
            elif "callback_query" in update and defer_answers:
                deferred = self._defer(update_id, update["callback_query"], confirmations, now, notices)
                if deferred is not None:
                    events.append(deferred)
            elif "callback_query" in update:
                handled = self._answer(update_id, update["callback_query"], confirmations, now)
                if handled is not None:
                    event, notice = handled
                    notices.append(notice)
                    if event is not None:
                        events.append(event)
                        pending = confirmations.get(event.request_id)
                        if pending is not None and not event.withdrawn:
                            edits.append((event.request_id, pending, _result_line(event)))
        undecided = {deferred.request_id for deferred in self._deferred.values()}
        # close_confirmation이 남긴 고치기(앞에서 죽었거나 텔레그램이 끊김).
        owed = [
            request_id
            for request_id, pending in confirmations.items()
            if request_id not in undecided
            and _close_owed(pending)
            and _close_due(pending, now)
        ]
        for request_id, pending in confirmations.items():
            if request_id in undecided or pending.note is not None:
                continue
            if pending.decision is None and not pending.closed and now >= pending.expires_at:
                closed = replace(pending, closed=True)
                confirmations[request_id] = closed
                edits.append((request_id, closed, "⌛ 만료됨"))
        if save_offset:
            self._save_state(_State(offset=offset, confirmations=confirmations), now)
            self._unsaved_offset = None
        else:
            # 파일의 위치는 그대로 두고 답만 남긴다. 받은 위치는 save_offset()이 남긴다.
            self._save_state(_State(offset=state.offset, confirmations=confirmations), now)
            self._unsaved_offset = offset
        for callback_id, text in notices:
            try:
                self._call(
                    "answerCallbackQuery",
                    {"callback_query_id": callback_id, "text": text},
                    **answer_options,
                )
            except TelegramError as error:
                _LOG.warning("cannot answer a callback query: %s", error.kind)
        for request_id, pending, line in edits:
            self._close_message(request_id, pending, line, answer_options)
        for request_id in owed:
            self._finish_close(request_id, answer_options)
        self._caught_up = len(updates) < _UPDATES_LIMIT
        return (*events, *extras)

    def save_offset(self) -> None:
        """poll(save_offset=False)로 받은 위치를 상태 파일에 남긴다. 남길 것이 없으면 아무것도 하지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        if self._deferred:
            raise RuntimeError("resolve() every deferred answer before save_offset()")
        if self._unsaved_offset is None:
            return
        state = self._load_state()
        self._save_state(replace(state, offset=self._unsaved_offset), self._now())
        self._unsaved_offset = None

    def _close_message(
        self, request_id: str, pending: _Pending, line: str, options: Mapping[str, object]
    ) -> bool | None:
        """확인 요청 메시지의 버튼을 없애고 결과 줄을 붙인다. 실패하면 경고만 남긴다.

        고쳤으면 참, 다시 해도 안 되는 거절(400)이면 None, 다시 해 볼 만한 실패면 거짓이다.
        """
        suffix = f"\n\n{line}"
        original = pending.text if pending.text is not None else f"확인 요청 {request_id}"
        room = _MESSAGE_LIMIT - _utf16_length(suffix)
        try:
            self.edit_message(pending.message_id, _cut(original, room) + suffix, **options)  # type: ignore[arg-type]
        except TelegramError as error:
            _LOG.warning("cannot close confirmation %s: %s", request_id, error.kind)
            return None if error.code == 400 else False
        return True

    def confirmations(self) -> Mapping[str, int] | None:
        """상태 파일의 확인 요청 이름과 메시지 번호. 파일이 없으면 None이고, 아무것도 바꾸지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        try:
            text = self._state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise TelegramError(
                f"cannot read the bot state: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        try:
            state = _State.from_json(json.loads(text))
        except (ValueError, TypeError, KeyError) as error:
            raise TelegramError(
                f"bot state is malformed: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        return MappingProxyType(
            {request_id: pending.message_id for request_id, pending in state.confirmations.items()}
        )

    def close_confirmation(
        self,
        request_id: str,
        note: str,
        *,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> bool:
        """답을 받지 않은 확인 요청을 답 없이 닫는다. 닫은 글을 먼저 남기고 메시지에 note를 붙여 버튼을 없앤다.

        이미 답한 요청이면 아무것도 바꾸지 않고 거짓이다. 모르는 이름이면 ValueError다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise ValueError("request_id must be 1-60 letters, digits, '_', '.' or '-'")
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= _NOTE_LIMIT:
            raise ValueError(f"note must be 1-{_NOTE_LIMIT} characters")
        state = self._load_state()
        pending = state.confirmations.get(request_id)
        if pending is None:
            raise ValueError(f"confirmation {request_id} is not in the bot state")
        if pending.decision is not None:
            return False
        if pending.note is None:
            if pending.closed:
                # 답 없이 만료되어 이미 버튼을 없앴다.
                return True
            closing = replace(pending, note=note.strip())
            self._save_state(
                replace(state, confirmations={**state.confirmations, request_id: closing}),
                self._now(),
            )
        if _close_owed(self._load_state().confirmations[request_id]):
            self._finish_close(request_id, options)
        return True

    def _finish_close(self, request_id: str, options: Mapping[str, object]) -> None:
        """close_confirmation이 남긴 고치기를 하고, 되었으면 닫은 표시를 남긴다."""
        pending = self._load_state().confirmations.get(request_id)
        if pending is None or pending.note is None:
            return
        if self._close_message(request_id, pending, pending.note, options) is False:
            self._delay_close(request_id)
            return
        state = self._load_state()
        current = state.confirmations.get(request_id)
        if current is None or not _close_owed(current):
            return
        done = replace(current, closed=True, close_retries=0, close_retry_at=None)
        confirmations = {**state.confirmations, request_id: done}
        try:
            self._save_state(replace(state, confirmations=confirmations), self._now())
        except TelegramError as error:
            # 고치기는 되었다. 표시를 못 남기면 다음에 같은 글로 다시 고친다(글이 같아 성공으로 본다).
            _LOG.warning("cannot record that confirmation %s is closed: %s", request_id, error.kind)

    def _delay_close(self, request_id: str) -> None:
        """닫기의 고치기가 실패했다. 실패 수를 하나 올리고 다음 시각을 늦춰 상태 파일에 남긴다."""
        state = self._load_state()
        current = state.confirmations.get(request_id)
        if current is None or not _close_owed(current):
            return
        retries = current.close_retries + 1
        wait = min(_CLOSE_RETRY_FIRST * 2 ** min(retries - 1, 16), _CLOSE_RETRY_MAX)
        now = self._now()
        later = replace(current, close_retries=retries, close_retry_at=now + wait)
        try:
            self._save_state(replace(state, confirmations={**state.confirmations, request_id: later}), now)
        except TelegramError as error:
            # 다음 시각을 못 남기면 다음 poll이 다시 해 본다.
            _LOG.warning("cannot record the next try for confirmation %s: %s", request_id, error.kind)

    def _skip_backlog(self, state: _State) -> tuple[TelegramEvent, ...]:
        """처음 켤 때 쌓인 업데이트를 버리고 받기 위치만 정한다."""
        updates = self._updates({"offset": -1, "timeout": 0, "allowed_updates": _ALLOWED_UPDATES})
        offset = max((update_id + 1 for update_id, _ in updates), default=0)
        if updates:
            _LOG.info("skipped the update backlog up to %d", offset - 1)
        self._save_state(replace(state, offset=offset), self._now())
        self._caught_up = True
        return ()

    def _message(
        self, update_id: int, message: object, *, edited: bool
    ) -> Command | ChatMessage | ExtraCommand | None:
        if not isinstance(message, dict) or not self._from_our_chat(update_id, message):
            return None
        text = message.get("text")
        message_id, sent = message.get("message_id"), message.get("date")
        sent_at = _timestamp(sent)
        if not _is_int(message_id) or sent_at is None:
            # 이상한 메시지 하나가 받기를 멈추지 않게 버리고 위치는 올린다.
            _LOG.warning("dropped update %d: message without a usable id or date", update_id)
            return None
        if not isinstance(text, str) or not text.startswith("/"):
            return _chat_message(update_id, message, message_id, sent_at, edited=edited)
        if edited:
            # 명령은 처음 보낸 글로만 정한다. 고친 명령은 버린다.
            return None
        words = text.split()
        name = words[0][1:].split("@", 1)[0].lower()
        if name in self._extra_commands:
            return ExtraCommand(
                name=name,
                args=tuple(words[1:]),
                message_id=message_id,
                sent_at=sent_at,
                update_id=update_id,
                sender_id=_sender_id(message),
                sender_is_bot=_sender_is_bot(message),
                chat_type=_chat_type(message),
            )
        return Command(
            name=_COMMANDS.get(name, CommandName.UNKNOWN),
            args=tuple(words[1:]),
            message_id=message_id,
            sent_at=sent_at,
            update_id=update_id,
        )

    def _takes_button(self, data: str) -> bool:
        prefix, colon, _ = data.partition(":")
        return bool(colon) and prefix in self._button_prefixes

    def _press(self, update_id: int, query: object, now: datetime) -> ButtonPress | None:
        """켠 앞말의 버튼이면 사건으로 바꾼다. 아니거나 모양이 틀리면 None이고, 그때는 전과 같은 길로 간다."""
        if not isinstance(query, dict):
            return None
        data, callback_id, message = query.get("data"), query.get("id"), query.get("message")
        if not isinstance(data, str) or not self._takes_button(data) or not isinstance(callback_id, str):
            return None
        if not isinstance(message, dict) or not self._is_our_chat(message):
            return None
        message_id = message.get("message_id")
        return ButtonPress(
            data=data,
            message_id=message_id if _is_int(message_id) else None,
            pressed_at=now,
            update_id=update_id,
            sender_id=_sender_id(query),
            sender_is_bot=_sender_is_bot(query),
            chat_type=_chat_type(message),
            callback_id=callback_id,
        )

    def _answer(
        self,
        update_id: int,
        query: object,
        confirmations: dict[str, _Pending],
        now: datetime,
    ) -> tuple[ConfirmationAnswer | None, tuple[str, str]] | None:
        """버튼 응답 하나를 사건과 띄울 알림으로 바꾸고 confirmations에 답을 남긴다."""
        if not isinstance(query, dict):
            return None
        message = query.get("message")
        if not isinstance(message, dict) or not self._from_our_chat(update_id, message):
            return None
        callback_id, data = query.get("id"), query.get("data")
        if not isinstance(callback_id, str) or not isinstance(data, str):
            return None
        choice, _, request_id = data.partition(":")
        if choice not in ("a", "r") or not request_id:
            return None
        pending = confirmations.get(request_id)
        if pending is not None and pending.decision is not None:
            return None, (callback_id, "이미 응답함")
        expired = pending is None or now >= pending.expires_at
        if pending is not None and pending.note is not None:
            # 답 없이 닫은 요청: 답을 남기지 않고 승인으로 받지 않는다.
            answer = ConfirmationAnswer(
                request_id=request_id,
                decision=Decision.REJECTED,
                expired=expired,
                answered_at=now,
                update_id=update_id,
                withdrawn=True,
            )
            return answer, (callback_id, "이미 닫힌 요청")
        decision = Decision.APPROVED if choice == "a" and not expired else Decision.REJECTED
        if pending is not None:
            confirmations[request_id] = replace(pending, decision=decision)
        if expired:
            notice = "만료되어 거절함"
        else:
            notice = "승인함" if decision is Decision.APPROVED else "거절함"
        answer = ConfirmationAnswer(
            request_id=request_id, decision=decision, expired=expired, answered_at=now, update_id=update_id
        )
        return answer, (callback_id, notice)

    def _defer(
        self,
        update_id: int,
        query: object,
        confirmations: Mapping[str, _Pending],
        now: datetime,
        notices: list[tuple[str, str]],
    ) -> ConfirmationAnswer | None:
        """버튼 응답 하나를 미룬다. 알림도 고치기도 답 남기기도 하지 않고 사건만 만든다."""
        scratch = dict(confirmations)
        handled = self._answer(update_id, query, scratch, now)
        if handled is None:
            return None
        answer, (callback_id, notice) = handled
        if answer is None:
            # 이미 답이 남은 요청: 지금처럼 바로 "이미 응답함".
            notices.append((callback_id, notice))
            return None
        for key, deferred in self._deferred.items():
            if deferred.request_id == answer.request_id:
                # 같은 요청의 뒤 응답은 첫 응답을 정할 때 "이미 응답함"으로 답한다.
                self._deferred[key] = replace(
                    deferred, extra_callbacks=(*deferred.extra_callbacks, callback_id)
                )
                return None
        self._deferred[update_id] = _Deferred(callback_id=callback_id, request_id=answer.request_id)
        return answer

    def resolve(
        self,
        answer: ConfirmationAnswer,
        outcome: AnswerOutcome,
        *,
        note: str | None = None,
        quick: bool = False,
        timeout_seconds: float | None = None,
        already_recorded: bool = False,
    ) -> None:
        """미뤄 둔 버튼 응답의 결과를 정한다. 답을 남기고, 알림을 띄우고, 메시지를 고쳐 버튼을 없앤다.

        UNAVAILABLE은 만료 전이면 알림만 띄우고 요청을 열어 둔다. already_recorded는 봇이 이미 기록한 승인을
        만료 뒤에도 화면에 맞추는 데 쓴다.

        @doc: knowledge/semantic/design/Connectors.md#83-받기
        """
        options = _send_options(quick, timeout_seconds)
        if not isinstance(answer, ConfirmationAnswer):
            raise TypeError("answer must be ConfirmationAnswer")
        outcome = AnswerOutcome(outcome)
        if not isinstance(already_recorded, bool):
            raise TypeError("already_recorded must be bool")
        if already_recorded and outcome is not AnswerOutcome.APPROVED:
            raise ValueError("already_recorded is only for APPROVED")
        if note is not None and (not isinstance(note, str) or not 1 <= len(note.strip()) <= _NOTE_LIMIT):
            raise ValueError(f"note must be 1-{_NOTE_LIMIT} characters")
        deferred = self._deferred.get(answer.update_id) if answer.update_id is not None else None
        if deferred is None or deferred.request_id != answer.request_id:
            raise ValueError("this answer is not waiting to be resolved")
        state = self._load_state()
        pending = state.confirmations.get(answer.request_id)
        withdrawn = answer.withdrawn or (pending is not None and pending.note is not None)
        if outcome is AnswerOutcome.APPROVED and (
            pending is None or ((answer.expired or withdrawn) and not already_recorded)
        ):
            raise ValueError("an expired, closed or unknown confirmation cannot be approved")
        now = self._now()
        keep_open = (
            outcome is AnswerOutcome.UNAVAILABLE
            and pending is not None
            and not answer.expired
            and not withdrawn
            and now < pending.expires_at
        )
        if pending is not None and not keep_open:
            decision = Decision.APPROVED if outcome is AnswerOutcome.APPROVED else Decision.REJECTED
            closed = replace(pending, decision=decision, closed=True, close_retries=0, close_retry_at=None)
            confirmations = {**state.confirmations, answer.request_id: closed}
            # 화면에 띄우기 전에 답을 남긴다. 못 남기면 아무것도 띄우지 않는다.
            self._save_state(replace(state, confirmations=confirmations), now)
        del self._deferred[answer.update_id]
        notices = [(deferred.callback_id, _OUTCOME_NOTICES[outcome])]
        # 열어 둔 요청이면 같은 묶음의 뒤 응답에도 같은 알림을 띄운다.
        extra_notice = _OUTCOME_NOTICES[outcome] if keep_open else "이미 응답함"
        notices += [(extra, extra_notice) for extra in deferred.extra_callbacks]
        for callback_id, text in notices:
            try:
                self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text}, **options)
            except TelegramError as error:
                _LOG.warning("cannot answer a callback query: %s", error.kind)
        if pending is not None and not keep_open:
            if note is not None:
                line = note.strip()
            elif pending.note is not None:
                # 답 없이 닫은 요청: 닫을 때 남긴 글을 다시 쓴다(다시 켠 뒤에도 상태 파일에 있다).
                line = pending.note
            else:
                line = _outcome_line(outcome, now)
            self._close_message(answer.request_id, pending, line, options)

    def _from_our_chat(self, update_id: int, message: Mapping[str, object]) -> bool:
        if self._is_our_chat(message):
            return True
        chat = message.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        _LOG.warning("dropped update %d from another chat %s", update_id, chat_id)
        return False

    def _is_our_chat(self, message: Mapping[str, object]) -> bool:
        chat = message.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        return chat_id == self._chat_id and _is_int(chat_id)

    def _updates(self, payload: Mapping[str, object]) -> list[tuple[int, dict[str, object]]]:
        result = self._call("getUpdates", payload)
        if not isinstance(result, list):
            raise _malformed("getUpdates result must be a list")
        updates = []
        for update in result:
            update_id = update.get("update_id") if isinstance(update, dict) else None
            if not _is_int(update_id):
                raise _malformed("update has no update_id")
            updates.append((update_id, update))
        return sorted(updates, key=lambda item: item[0])

    def _send(
        self,
        text: str,
        *,
        reply_markup: object = None,
        plain: bool = False,
        link_preview: bool = True,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> SentMessage:
        payload: dict[str, object] = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "MarkdownV2",
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if plain:
            del payload["parse_mode"]
        if not link_preview:
            payload["link_preview_options"] = {"is_disabled": True}
        result = self._call("sendMessage", payload, quick=quick, timeout_seconds=timeout_seconds)
        message_id = result.get("message_id") if isinstance(result, dict) else None
        chat = result.get("chat") if isinstance(result, dict) else None
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        if not _is_int(message_id) or not _is_int(chat_id):
            # 텔레그램은 받았을 수 있다.
            raise TelegramMaybeSent(
                "sendMessage result has no message id or chat id", kind=FailureKind.MALFORMED
            )
        return SentMessage(message_id=message_id, chat_id=chat_id)

    def _call(
        self,
        method: str,
        payload: Mapping[str, object],
        *,
        quick: bool = False,
        timeout_seconds: float | None = None,
    ) -> object:
        request = HttpRequest(
            method="POST",
            url=f"{_API}/bot{self._token}/{method}",
            headers={"content-type": "application/json"},
            body=json.dumps(payload, ensure_ascii=False).encode(),
        )
        retries = 0
        while True:
            self._pacer.wait()
            try:
                if timeout_seconds is None:
                    response = send_request(self._http, request, label=method, hide=self._hide)
                else:
                    response = self._send_within(request, method, timeout_seconds)
            except MarketDataError as error:
                # 요청이 닿았는지 모른다.
                raise TelegramMaybeSent(self._hide(str(error)), kind=error.kind) from None
            try:
                data: object = json.loads(response.body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                data = None
            if isinstance(data, dict) and data.get("ok") is True and "result" in data:
                return data["result"]
            status = response.status
            details = data if isinstance(data, dict) else {}
            error_code = details.get("error_code")
            code = error_code if _is_int(error_code) else status
            if code == 429 and not quick and retries < self._max_rate_limit_retries:
                retries += 1
                wait = _retry_after(details)
                _LOG.warning(
                    "%s rate limited, retry %d of %d after %ds",
                    method,
                    retries,
                    self._max_rate_limit_retries,
                    wait,
                )
                self._sleep(wait)
                continue
            description = details.get("description")
            text = self._hide(description) if isinstance(description, str) else ""
            message = f"{method} failed: HTTP {status} {text}".rstrip()
            if status == 200 and code == 200:
                raise TelegramMaybeSent(message, kind=FailureKind.MALFORMED, code=code)
            kind = _failure_kind(code)
            if code == 429:
                raise TelegramNotSent(message, kind=kind, code=code, retry_after=_raw_retry_after(details))
            if 400 <= code < 500:
                raise TelegramNotSent(message, kind=kind, code=code)
            if code >= 500:
                raise TelegramMaybeSent(message, kind=kind, code=code)
            raise TelegramError(message, kind=kind, code=code)

    def _send_within(self, request: HttpRequest, method: str, seconds: float) -> HttpResponse:
        # 주소 찾기, 연결, 읽기를 합친 전체에 벽시계 한도를 건다. 넘으면 그 스레드는 버린다.
        box: list[HttpResponse | MarketDataError] = []

        def run() -> None:
            try:
                box.append(send_request(self._http, request, label=method, hide=self._hide))
            except MarketDataError as error:
                box.append(error)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(seconds)
        if not box:
            raise TelegramMaybeSent(
                f"{method} failed: timed out after {seconds:g} s", kind=FailureKind.TRANSIENT
            )
        if isinstance(box[0], MarketDataError):
            raise box[0]
        return box[0]

    def _load_state(self) -> _State:
        if self._state is not None:
            return self._state
        try:
            text = self._state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._state = _State(offset=None, confirmations={})
            return self._state
        except OSError as error:
            raise TelegramError(
                f"cannot read the bot state: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        try:
            self._state = _State.from_json(json.loads(text))
        except (ValueError, TypeError, KeyError) as error:
            raise TelegramError(
                f"bot state is malformed: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        return self._state

    def _save_state(self, state: _State, now: datetime) -> None:
        try:
            write_private_file(self._state_path, state.to_json(now))
        except OSError as error:
            raise TelegramError(
                f"cannot save the bot state: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        self._state = state

    def _hide(self, text: str) -> str:
        return text.replace(self._token, "***")

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")


def _close_due(pending: "_Pending", now: datetime) -> bool:
    """다시 고칠 때가 되었는지. 다음 시각이 간격의 최대(5분)보다 먼 앞날이면 시계가 튀었던 것이라 때가 된 것으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    at = pending.close_retry_at
    return at is None or now >= at or at - now > _CLOSE_RETRY_MAX


def _close_owed(pending: _Pending) -> bool:
    """close_confirmation으로 닫았으나 메시지 고치기가 남았는지."""
    return pending.note is not None and pending.decision is None and not pending.closed


def _timestamp(value: object) -> datetime | None:
    # 정수가 아니거나 시각으로 바꿀 수 없으면 None.
    if not _is_int(value):
        return None
    try:
        return datetime.fromtimestamp(value, UTC)  # type: ignore[arg-type]
    except (OverflowError, OSError, ValueError):
        return None


def _chat_message(
    update_id: int, message: Mapping[str, object], message_id: int, sent_at: datetime, *, edited: bool
) -> ChatMessage:
    text = message.get("text")
    if not isinstance(text, str):
        caption = message.get("caption")
        text = caption if isinstance(caption, str) else None
    content = MessageContent.TEXT if isinstance(message.get("text"), str) else MessageContent.OTHER
    if content is MessageContent.OTHER:
        # animation인 메시지에는 document도 함께 오므로 animation을 먼저 본다.
        for kind in MessageContent:
            if kind not in (MessageContent.TEXT, MessageContent.OTHER) and kind.value in message:
                content = kind
                break
    chat = message.get("chat")
    private = isinstance(chat, dict) and chat.get("type") == "private"
    return ChatMessage(
        update_id=update_id,
        message_id=message_id,
        sent_at=sent_at,
        text=text,
        content=content,
        sender_id=_sender_id(message),
        private=private,
        forwarded="forward_origin" in message or "forward_date" in message,
        edited=edited,
    )


def _sender_id(item: Mapping[str, object]) -> int | None:
    sender = item.get("from")
    sender_id = sender.get("id") if isinstance(sender, dict) else None
    return sender_id if _is_int(sender_id) else None


def _sender_is_bot(item: Mapping[str, object]) -> bool | None:
    sender = item.get("from")
    is_bot = sender.get("is_bot") if isinstance(sender, dict) else None
    return is_bot if isinstance(is_bot, bool) else None


def _chat_type(message: Mapping[str, object]) -> str | None:
    chat = message.get("chat")
    kind = chat.get("type") if isinstance(chat, dict) else None
    return kind if isinstance(kind, str) else None


def _names(
    values: object, label: str, pattern: re.Pattern[str], reserved: Mapping[str, object] | Sequence[str]
) -> frozenset[str]:
    """더 받을 버튼의 앞말이나 명령의 이름을 검사한다. 승인과 이미 있는 명령의 이름은 받지 않는다."""
    if isinstance(values, str | bytes) or not isinstance(values, Sequence):
        raise TypeError(f"{label} must be a sequence of str")
    names = tuple(values)
    for name in names:
        if not isinstance(name, str):
            raise TypeError(f"{label} must hold str, got {type(name).__name__}")
        if pattern.fullmatch(name) is None:
            raise ValueError(f"{label} must match {pattern.pattern}, got {name!r}")
        if name in reserved:
            raise ValueError(f"{label} must not hold the built-in name {name!r}")
    if len(set(names)) != len(names):
        raise ValueError(f"{label} must not repeat a name")
    return frozenset(names)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _send_options(quick: object, timeout_seconds: object) -> dict[str, object]:
    if not isinstance(quick, bool):
        raise TypeError("quick must be bool")
    if timeout_seconds is not None:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise TypeError("timeout_seconds must be a number of seconds")
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= _MAX_SEND_TIMEOUT:
            raise ValueError(f"timeout_seconds must be more than 0 and at most {_MAX_SEND_TIMEOUT} seconds")
        timeout_seconds = float(timeout_seconds)
    return {"quick": quick, "timeout_seconds": timeout_seconds}


def _raw_retry_after(details: Mapping[str, object]) -> int:
    # 위쪽 끝으로 자르지 않은 값. 없거나 틀리면 1.
    parameters = details.get("parameters")
    seconds = parameters.get("retry_after") if isinstance(parameters, dict) else None
    return seconds if _is_int(seconds) and seconds >= 1 else 1


def _retry_after(details: Mapping[str, object]) -> int:
    parameters = details.get("parameters")
    seconds = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if not _is_int(seconds) or seconds < 1:
        return 1
    return min(seconds, _MAX_RETRY_AFTER)


def _failure_kind(code: int) -> FailureKind:
    if code in (401, 403, 404):
        return FailureKind.AUTH
    if code == 429:
        return FailureKind.RATE_LIMIT
    if code >= 500:
        return FailureKind.TRANSIENT
    return FailureKind.UNKNOWN


def _malformed(message: str) -> TelegramError:
    return TelegramError(message, kind=FailureKind.MALFORMED)


def _confirmation_labels(request_id: str, text: str, buttons: tuple[str, str]) -> tuple[str, str]:
    """버튼의 글을 검사한다. 실전의 요청이 모의처럼 보이거나 거꾸로 보이면 ValueError다."""
    if not isinstance(buttons, tuple) or len(buttons) != 2 or not all(isinstance(label, str) for label in buttons):
        raise TypeError("buttons must be a tuple of two str")
    if not all(label.strip() for label in buttons):
        raise ValueError("button text must not be empty")
    if request_id.startswith(LIVE_REQUEST_START):
        if account_of_request(request_id) is None:
            raise ValueError("the live request_id has a wrong form")
        if buttons != LIVE_BUTTONS or not text.startswith(LIVE_HEAD):
            raise ValueError(f"a live request needs the live buttons and a text that starts with {LIVE_HEAD}")
    elif any("실전" in label for label in buttons):
        raise ValueError("live buttons need a live request_id")
    return buttons


def _utf16_length(text: str) -> int:
    # 텔레그램은 글 길이를 UTF-16 단위로 센다.
    return len(text.encode("utf-16-le")) // 2


def _split_text(text: str, limit: int) -> list[str]:
    """줄바꿈에서 나누고 한도보다 긴 줄은 한도에서 자른다. 공백뿐인 조각은 뺀다."""
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while _utf16_length(line) > limit:
            head = _cut(line, limit)
            chunks.extend([current, head])
            current = ""
            line = line[len(head) :]
        if _utf16_length(current) + _utf16_length(line) > limit:
            chunks.append(current)
            current = line
        else:
            current += line
    chunks.append(current)
    return [chunk.rstrip("\n") for chunk in chunks if chunk.strip()]


def _cut(line: str, limit: int) -> str:
    size = 0
    for index, character in enumerate(line):
        size += _utf16_length(character)
        if size > limit:
            return line[:index]
    return line


def _result_line(answer: ConfirmationAnswer) -> str:
    if answer.expired:
        return "⌛ 만료되어 거절함"
    at = answer.answered_at.astimezone(_KST).strftime("%H:%M")
    if answer.decision is Decision.APPROVED:
        return f"✅ 승인함 {at}"
    return f"❌ 거절함 {at}"


def _outcome_line(outcome: AnswerOutcome, now: datetime) -> str:
    at = now.astimezone(_KST).strftime("%H:%M")
    return {
        AnswerOutcome.APPROVED: f"✅ 승인함 {at}",
        AnswerOutcome.REJECTED: f"❌ 거절함 {at}",
        AnswerOutcome.RETRY: "🔁 다시 확인 필요",
        AnswerOutcome.UNAVAILABLE: "⚠️ 지금 받을 수 없음",
    }[outcome]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str] | None = None,
    *,
    lookup: Callable[[str], str | None] | None = None,
    environ: Mapping[str, str] | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
) -> int:
    """시험 명령. send-test는 시험 글과 확인 요청을 보내고 poll은 한 번 받아 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#86-시험-명령
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.notify.telegram")
    commands = parser.add_subparsers(dest="command", required=True)
    send_test = commands.add_parser("send-test", help="send a test message and confirmation")
    send_test.add_argument("--state-path", required=True, type=Path)
    poll = commands.add_parser("poll", help="receive updates once and print them")
    poll.add_argument("--state-path", required=True, type=Path)
    poll.add_argument("--timeout", type=int, default=_MAX_POLL_TIMEOUT)
    arguments = parser.parse_args(argv)
    try:
        bot = TelegramBot.from_env(
            state_path=arguments.state_path, lookup=lookup, environ=environ, http=http
        )
        if arguments.command == "send-test":
            now = datetime.now(UTC)
            (sent,) = bot.send_text("RoboFramework 텔레그램 시험 메시지입니다.")
            print(f"sent message {sent.message_id}")
            confirmation = bot.send_confirmation(
                f"send-test-{now.strftime('%Y%m%dT%H%M%S')}",
                "시험 확인 요청입니다. 아무 버튼이나 눌러 보세요.",
                expires_at=now + timedelta(minutes=5),
            )
            print(f"sent confirmation {confirmation.message_id}")
        else:
            for event in bot.poll(arguments.timeout):
                print(_describe(event))
    except (TelegramError, ValueError) as error:
        kind = getattr(error, "kind", None)
        label = type(error).__name__ if kind is None else f"{type(error).__name__} {kind}"
        print(f"error: {label}: {error}", file=sys.stderr)
        return 1
    return 0


def _describe(event: TelegramEvent) -> str:
    if isinstance(event, ChatMessage):
        # 글은 찍지 않는다.
        length = 0 if event.text is None else len(event.text)
        return (
            f"message {event.content} length {length} private={event.private} "
            f"forwarded={event.forwarded} edited={event.edited} update {event.update_id} "
            f"at {event.sent_at.isoformat()}"
        )
    if isinstance(event, Command):
        args = " ".join(event.args)
        return f"command {event.name} [{args}] message {event.message_id} at {event.sent_at.isoformat()}"
    return (
        f"answer {event.request_id} {event.decision} expired={event.expired} "
        f"at {event.answered_at.isoformat()}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
