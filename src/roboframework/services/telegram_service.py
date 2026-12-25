"""텔레그램 봇 서비스: 연결을 쥐는 유일한 프로세스. 보낼 함을 보내고 명령과 버튼 응답을 받는다.

봇은 긴급 정지를 켜고 끄며 상태를 보일 뿐이고, 한도·실전 사용·주문을 바꾸는 명령은 없다.

@doc: knowledge/semantic/design/Deploy.md#14-텔레그램-봇-서비스
"""

import fcntl
import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Protocol

from roboframework.market import require_aware
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import (
    TELEGRAM_DIR_ENV,
    OutboxItem,
    StoredAnswer,
    TelegramFolder,
)

_LOG = logging.getLogger(LOGGER_NAME)
POLL_TIMEOUT = 10
COMMAND_TIMEOUT = 30.0
CONFLICT_WAIT = 60.0
FIRST_BACKOFF = 5.0
MAX_BACKOFF = 60.0
_CONFLICT = 409
_BAD_REQUEST = 400
_REPLY_LIMIT = 3900
HELP_TEXT = (
    "쓸 수 있는 명령:\n"
    "/status 주문 기록과 위험 관리 상태\n"
    "/halt [까닭] 긴급 정지를 켠다\n"
    "/resume 긴급 정지를 끈다"
)


class TelegramInUseError(Exception):
    """다른 봇 서비스가 같은 텔레그램 폴더를 쓰고 있다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """


class Bot(Protocol):
    """봇 서비스가 쓰는 텔레그램 연결의 부분. 시험에서는 가짜를 준다.

    @doc: knowledge/semantic/design/Deploy.md#14-텔레그램-봇-서비스
    """

    def send_text(self, text: str) -> object: ...

    def send_confirmation(self, request_id: str, text: str, *, expires_at: datetime) -> object: ...

    def poll(self, timeout: int = ...) -> tuple[object, ...]: ...


@dataclass(frozen=True, slots=True)
class TelegramServiceSettings:
    """텔레그램 봇 서비스의 설정. 토큰과 대화는 연결이 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#141-설정
    """

    telegram_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TelegramServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#141-설정
        """
        raw = environ.get(TELEGRAM_DIR_ENV, "").strip()
        if not raw:
            raise ValueError(f"{TELEGRAM_DIR_ENV} is required")
        path = Path(raw).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"{TELEGRAM_DIR_ENV}={raw!r} must be an existing absolute folder")
        return cls(path)


class TelegramLock:
    """같은 텔레그램 폴더의 봇을 하나만 돌게 한다. 프로세스가 끝나면 저절로 풀린다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """

    def __init__(self, folder: TelegramFolder) -> None:
        self._path = folder.lock_file
        self._descriptor: int | None = None

    def __enter__(self) -> "TelegramLock":
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            raise TelegramInUseError(f"another telegram bot service is using {self._path.parent}") from None
        self._descriptor = descriptor
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None


class BotLoop:
    """보낼 함을 보내고, 받고, 명령에 답하기를 되풀이한다.

    @doc: knowledge/semantic/design/Deploy.md#14-텔레그램-봇-서비스
    """

    def __init__(
        self,
        bot: Bot,
        folder: TelegramFolder,
        run_module: RunModule,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
        trading_dir: Path | None = None,
    ) -> None:
        self._bot = bot
        # 계좌 폴더(읽기 전용). 있으면 /status에 회원 로그인 확인의 상태를 붙인다(13.9).
        self._trading_dir = trading_dir
        self._folder = folder
        self._run_module = run_module
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._backoff = FIRST_BACKOFF

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            wait = self.step()
            if wait:
                self._stop.wait(wait)

    def step(self) -> float:
        """한 바퀴를 돈다. 다음 바퀴 전에 기다릴 초를 돌려준다."""
        from roboframework.notify.telegram import TelegramError

        try:
            self.send_outbox()
            events = self._bot.poll(POLL_TIMEOUT)
        except TelegramError as error:
            if error.code == _CONFLICT:
                _LOG.error("another process is polling this bot (409); trying again in a minute")
                return CONFLICT_WAIT
            wait, self._backoff = self._backoff, min(self._backoff * 2, MAX_BACKOFF)
            _LOG.warning("telegram failed: %s (code %s); trying again in %.0fs", error.kind, error.code, wait)
            return wait
        self._backoff = FIRST_BACKOFF
        for event in events:
            self.handle(event)
        return 0.0

    def send_outbox(self) -> None:
        """보낼 함을 둔 순서로 보낸다. 연결이 실패하면 남은 것을 두고 TelegramError를 낸다."""
        from roboframework.notify.telegram import TelegramError

        for item in self._folder.outbox():
            try:
                self._send(item)
            except (ValueError, TypeError, KeyError) as error:
                _LOG.error("cannot send %s: %s; moved to failed", item.path.name, type(error).__name__)
                self._folder.move_to_failed(item)
                continue
            except TelegramError as error:
                if error.code == _BAD_REQUEST:
                    _LOG.error("telegram refused %s (400); moved to failed", item.path.name)
                    self._folder.move_to_failed(item)
                    continue
                raise
            self._folder.remove(item)

    def handle(self, event: object) -> None:
        """명령에 답하고 버튼 응답을 답 파일에 쓴다."""
        from roboframework.notify.telegram import Command, ConfirmationAnswer

        if isinstance(event, ConfirmationAnswer):
            self._folder.write_answer(
                StoredAnswer(
                    request_id=event.request_id,
                    decision=str(event.decision),
                    expired=event.expired,
                    answered_at=event.answered_at,
                )
            )
            _LOG.info("answer %s for %s", event.decision, event.request_id)
        elif isinstance(event, Command):
            self._reply(self.answer_command(str(event.name), event.args))

    def answer_command(self, name: str, args: tuple[str, ...]) -> str:
        """명령 하나의 답 글."""
        if name == "status":
            trading = self._run_module("roboframework.trading", ["status"], COMMAND_TIMEOUT, True)
            risk = self._run_module("roboframework.risk", ["status"], COMMAND_TIMEOUT, True)
            text = f"[주문 기록]\n{_shown(trading)}\n\n[위험 관리]\n{_shown(risk)}"
            if self._trading_dir is not None:
                from roboframework.services.session_check import status_line

                text += f"\n\n[이력 올리기]\n{status_line(self._trading_dir)}"
            return text
        if name == "halt":
            reason = "telegram: " + (" ".join(args) or "no reason")
            result = self._run_module(
                "roboframework.risk", ["halt", "--reason", reason], COMMAND_TIMEOUT, True
            )
            return f"[긴급 정지]\n{_shown(result)}"
        if name == "resume":
            result = self._run_module("roboframework.risk", ["resume"], COMMAND_TIMEOUT, True)
            return f"[긴급 정지 끄기]\n{_shown(result)}"
        return HELP_TEXT

    def _send(self, item: OutboxItem) -> None:
        content = item.content
        if content is None:
            raise ValueError("malformed outbox file")
        if content["kind"] == "text":
            self._bot.send_text(content["text"])
            return
        if content["kind"] != "confirmation":
            raise ValueError("unknown kind")
        expires_at = require_aware(datetime.fromisoformat(content["expires_at"]), "expires_at")
        if expires_at <= require_aware(self._clock(), "clock()"):
            raise ValueError("the confirmation expired before it was sent")
        self._bot.send_confirmation(content["request_id"], content["text"], expires_at=expires_at)

    def _reply(self, text: str) -> None:
        from roboframework.notify.telegram import TelegramError

        try:
            self._bot.send_text(text[:_REPLY_LIMIT])
        except TelegramError as error:
            _LOG.warning("cannot reply: %s (code %s)", error.kind, error.code)


def _shown(result: CommandResult) -> str:
    text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.code is None:
        return (text + "\n" if text else "") + "(시간 안에 끝나지 않음)"
    if result.code != 0:
        return (text + "\n" if text else "") + f"(종료 코드 {result.code})"
    return text or "(출력 없음)"
