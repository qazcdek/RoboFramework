"""텔레그램 봇 서비스: 연결을 쥐는 유일한 프로세스. 보낼 함을 보내고 명령과 버튼 응답을 받는다.

봇은 긴급 정지를 켜고 끄며 상태를 보이고 자동 투자를 끄고 켜는 요청을 넘길 뿐이고, 한도·실전 사용·주문을 바꾸는 명령은 없다.

@doc: knowledge/semantic/design/Deploy.md#14-텔레그램-봇-서비스
"""

import fcntl
import logging
import os
import re
import stat
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol

from roboframework.market import Market, require_aware
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.order_preview import LIST_LAST_LINES, read_names
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import (
    TELEGRAM_DIR_ENV,
    AutoRequest,
    OutboxItem,
    StoredAnswer,
    TelegramFolder,
)

if TYPE_CHECKING:
    from roboframework.broker.client import AccountMode
    from roboframework.notify.telegram import ChatMessage, ConfirmationAnswer, TelegramError
    from roboframework.services.halt_watch import HaltWatch
    from roboframework.services.telegram_agents import AgentsDesk
    from roboframework.services.telegram_agents_bot import AgentsReceiver
    from roboframework.services.telegram_feedback import FeedbackDesk
    from roboframework.services.telegram_live import LiveDesk
    from roboframework.services.telegram_live_buttons import LiveButtons
    from roboframework.services.telegram_retrain import RetrainDesk

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
POLL_TIMEOUT = 10
COMMAND_TIMEOUT = 30.0
CONFLICT_WAIT = 60.0
FIRST_BACKOFF = 5.0
MAX_BACKOFF = 60.0
_CONFLICT = 409
_BAD_REQUEST = 400
_REPLY_LIMIT = 3900
_RATE_LIMITED = 429
# 보내기 하나의 전체 시간 한도. 넘으면 보냈는지 모르는 실패다(14.2).
SEND_TIMEOUT = 10.0
# 명령이 아닌 글에 하는 안내 답의 시간 한도(14.5).
CHAT_SEND_TIMEOUT = 5.0
# 한 바퀴에서 보낼 함을 보내는 데 쓰는 시간. 넘으면 남은 것은 다음 바퀴에 보낸다(14.2).
OUTBOX_BUDGET = 15.0
# 같은 파일이 보냈는지 모르는 실패를 낸 뒤의 시도의 시간 한도(14.2).
LONG_SEND_TIMEOUT = 25.0
# 버튼 응답의 답(알림, 메시지 고치기)의 시간 한도(14.2).
BUTTON_TIMEOUT = 3.0
# 보내기를 멈추는 가장 긴 때. 429의 retry_after가 길어도 이만큼 뒤에 다시 해 본다(14.2).
HOLD_LIMIT = 300.0
# `/halt`의 답이 모의를 멈춘 뒤 실전의 정지를 더 기다리는 시간(14.9).
LIVE_HALT_WAIT = 3.0
# 같은 파일이 잇달아 이만큼 실패하면 맨 뒤로 돌리고 따로 기다리게 한다(14.2).
ROTATE_AFTER = 3
# 뒤로 돌린 파일의 기다림: 1분, 2분, 그 뒤 5분마다.
ROTATED_WAITS = (60.0, 120.0, 300.0)
# 승인 요청이 아닌 파일의 보냈는지 모르는 실패(받기가 되는 동안 센 것)가 이만큼이면 한 시간마다로 늦춘다(14.2).
MAYBE_SENT_LIMIT = 10
# 늦춘 파일의 기다림. 둔 날(KST)의 끝과 둔 뒤 KEEP_AT_LEAST 가운데 늦은 때가 지나면 failed/로 옮긴다.
SLOW_WAIT = 3600.0
KEEP_AT_LEAST = timedelta(hours=12)
# 그때가 지나도 남는 긴급 정지의 글(지금 상태와 맞는 것)의 기다림과, 그만 보내는 때(14.11).
HALT_SLOW_WAIT = 86400.0
HALT_KEEP = timedelta(days=7)
# 둔 뒤 이만큼 지나 보내는 글에는 만든 때를 붙인다(14.2).
LATE_AFTER = timedelta(minutes=5)
# 긴 글을 봇이 나누는 조각의 길이(UTF-16 단위). 연결의 한도(4096)보다 작게 둔다.
PIECE_LIMIT = 3500
HELP_TEXT = (
    "쓸 수 있는 명령\n"
    "모의투자 조회\n"
    "/paper_portfolio [쪽 번호] · 마지막으로 저장된 보유 종목명과 조회 시각\n"
    "/paper_fills · 오늘 모의 주문의 체결 확인\n"
    "기존 /fills도 같은 모의 체결 조회입니다.\n\n"
    "계좌 상태·제어\n"
    "/status · 주문 기록과 위험 관리 상태\n"
    "/paper_halt [까닭] · 모의 계좌 긴급 정지\n"
    "/paper_resume · 모의 계좌 긴급 정지 풀기\n"
    "/halt [까닭] · 연결된 모든 계좌 긴급 정지\n"
    "/resume · 긴급 정지 풀기\n"
    "/auto · 자동 투자 상태\n"
    "/auto off [까닭], /auto on · 자동 투자 끄기와 켜기\n"
    "/transfer [모의|실전] <+금액|-금액> [메모] · 입출금 장부 기록\n"
    "긴급 정지는 지금 모든 주문을 바로 막고, 자동 투자 끄기는 앞으로 매일의 새 매매를 하지 않는 평소의 설정이다."
)
_HALT_COMMANDS = ("halt", "paper_halt")
_RESUME_COMMANDS = ("resume", "paper_resume")
_PORTFOLIO_PAGE_SIZE = 20
_PORTFOLIO_NAME_LIMIT = 60
_PORTFOLIO_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_PORTFOLIO_QUANTITY = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
AUTO_HANDED = "[자동 투자] 요청을 매매 서비스에 넘겼다. 30초 안에 바꾸고 알린다."
AUTO_OFF_HANDED = (
    AUTO_HANDED + " 주문이나 시험 회차가 도는 중이면 끝난 뒤에 바뀐다. 지금 막으려면 /halt를 쓴다."
)
AUTO_ON_HELD = "[자동 투자] 끄기 요청이 아직 처리되지 않아 켜기를 넘기지 않았다. 30초 뒤에 다시 보낸다."
_BY_TEXT = {"app": "앱", "telegram": "텔레그램", "command": "명령"}
# 명령이 아닌 글에 하는 답(14.5). 아침 목록 요약의 끝 두 줄과 같다.
CHAT_REPLY_TEXT = "\n".join(LIST_LAST_LINES)
# 이 시간 안에 이만큼까지만 답한다(14.5).
CHAT_REPLY_LIMIT = 3
CHAT_REPLY_WINDOW = timedelta(minutes=10)
# 글 받기(14.6.4): 연결이 결과를 받지 않아 버튼이 남는 결과로 정할 때의 note.
SUPERSEDED_NOTE_FALLBACK = "이 버튼은 지금 받을 수 없어요"
# 답한 메시지를 기억하는 수(두 번 답하지 않게).
_CHAT_REMEMBERED = 1000


class TelegramInUseError(Exception):
    """다른 봇 서비스가 같은 텔레그램 폴더를 쓰고 있다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """


class Bot(Protocol):
    """봇 서비스가 쓰는 텔레그램 연결의 부분. 시험에서는 가짜를 준다.

    @doc: knowledge/semantic/design/Deploy.md#14-텔레그램-봇-서비스
    """

    def send_text(self, text: str, *, quick: bool = ..., timeout_seconds: float | None = ...) -> object: ...

    def send_confirmation(
        self,
        request_id: str,
        text: str,
        *,
        expires_at: datetime,
        buttons: tuple[str, str] = ...,
        quick: bool = ...,
        timeout_seconds: float | None = ...,
    ) -> object: ...

    def poll(
        self, timeout: int = ..., *, quick: bool = ..., send_timeout_seconds: float | None = ...
    ) -> tuple[object, ...]: ...


# 실전의 단추를 이만큼 적지 못하면 글만 보낸다.
# @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
MARK_TRIES = 3
_NO_LIVE_BUTTON = (
    "\n(단추를 적어 두지 못해 달지 못했어요. 봇이 실전 텔레그램 폴더의 buttons 폴더에 쓸 수 있는지, 디스크가 찼는지 봐 주세요.)"
)


@dataclass(slots=True)
class _Tries:
    """보낼 함의 파일 하나를 보내 본 기록(메모리에만 둔다, 14.2)."""

    failures: int = 0  # 429와 400이 아닌 실패가 잇달아 난 수
    maybe_sent: int = 0  # 보냈는지 모르는 실패 가운데 앞 시도 뒤로 받기가 된 것의 수
    long_timeout: bool = False  # 보냈는지 모르는 실패를 낸 뒤의 시도는 25초 한도
    polls_at_attempt: int | None = None  # 앞 시도 때까지 받기가 성공한 수
    pieces: list[str] | None = None  # 나눈 조각(처음 보낼 때 정한다)
    pieces_done: int = 0  # 보낸 조각의 수
    unmarked: int = 0  # 실전의 단추를 적지 못한 수(14.12)
    rotated: bool = False
    not_before: float | None = None
    is_slow_halt: bool = False  # 한 시간이나 하루마다로 늦춘 긴급 정지의 글(14.11)
    day_slowed_at: float | None = None  # 하루마다로 늦춘 긴급 정지의 글을 마지막으로 보내 본 때
    early_tries: int = 0  # 다른 글이 가서 하루를 기다리지 않고 당긴 수


class _HaltAnswer(str):
    """긴급 정지를 켜거나 푼 명령의 답. 받으면 사용자가 알게 될 것을 계좌마다 지닌다(14.11)."""

    said: "dict[AccountMode, Any]"


class _LiveStop:
    """실전의 정지 한 번의 부탁과 그 결과."""

    def __init__(self, reason: str, now: datetime) -> None:
        self.reason, self.now = reason, now
        self.is_done, self.is_stopped = threading.Event(), False


class _LiveStops:
    """실전의 정지를 스레드 하나로 차례대로 한다. 부탁한 뒤에 시작한 정지의 결과만 그 부탁의 답이 된다(14.9)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_working = False
        self._waiting: _LiveStop | None = None

    def ask(self, live: "LiveDesk", reason: str, now: datetime) -> _LiveStop:
        """정지를 부탁한다. 앞의 것이 돌고 있으면 그 뒤에 새로 한 번 하고, 아직 시작하지 않은 것이 있으면 그것을 함께 기다린다."""
        with self._lock:
            if self._waiting is not None:
                return self._waiting
            stop = _LiveStop(reason, now)
            if self._is_working:
                _LOG.error("an earlier live halt is still running; halting again after it")
                self._waiting = stop
                return stop
            self._is_working = True
        try:
            threading.Thread(target=self._work, args=(live, stop), name="live-halt", daemon=True).start()
        except RuntimeError as error:  # 모의는 꼭 멈춘다.
            _LOG.error("cannot start halting the live account: %s", type(error).__name__)
            with self._lock:
                self._is_working = False
            stop.is_done.set()
        return stop

    def _work(self, live: "LiveDesk", stop: _LiveStop | None) -> None:
        while stop is not None:
            try:
                stop.is_stopped = live.halt(stop.reason, stop.now) is True
            except BaseException as error:  # noqa: BLE001 - SystemExit이어도 실패로 세고 다음 부탁을 받는다.
                _LOG.error("halting the live account failed: %s", type(error).__name__)
            stop.is_done.set()
            with self._lock:
                stop, self._waiting = self._waiting, None
                self._is_working = stop is not None


class _NotingBot:
    """에이전트의 창구에 주는 연결. 글이 제대로 가면 봇에 알린다(14.11)."""

    def __init__(self, bot: Any, sent: Callable[[], None]) -> None:
        self._bot, self._sent = bot, sent

    def send_text(self, *given: Any, **options: Any) -> object:
        result = self._bot.send_text(*given, **options)
        self._sent()
        return result

    def send_buttons(self, *given: Any, **options: Any) -> object:
        result = self._bot.send_buttons(*given, **options)
        self._sent()
        return result


class _BudgetUsed(Exception):
    """보낼 함의 시간 몫을 다 써 조각 사이에서 멈춘다."""


class _NotSending(Exception):
    """글 받기(14.6.5): 그날 살아 있는 요청에 답이 있어 버튼 메시지를 보내지 않는다."""


class _CannotMark(Exception):
    """실전 폴더가 물었다고 적지 못해 확인 요청을 보내지 않는다(14.9)."""


@dataclass(frozen=True, slots=True)
class TelegramServiceSettings:
    """텔레그램 봇 서비스의 설정. 토큰과 대화는 연결이 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#141-설정
    """

    telegram_dir: Path
    # 글 받기(14.6). 켜면 계좌 폴더가 꼭 있다.
    feedback: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TelegramServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#141-설정
        """
        from roboframework.services.telegram_feedback import FEEDBACK_ENV, feedback_enabled

        raw = environ.get(TELEGRAM_DIR_ENV, "").strip()
        if not raw:
            raise ValueError(f"{TELEGRAM_DIR_ENV} is required")
        path = Path(raw).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"{TELEGRAM_DIR_ENV}={raw!r} must be an existing absolute folder")
        feedback = feedback_enabled(environ)
        if feedback:
            trading = environ.get("ROBOFRAMEWORK_TRADING_DIR", "").strip()
            if not trading or not Path(trading).is_absolute() or not Path(trading).is_dir():
                raise ValueError(f"{FEEDBACK_ENV}=on needs ROBOFRAMEWORK_TRADING_DIR (an existing absolute folder)")
        return cls(path, feedback)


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
        data_dir: Path | None = None,
        monotonic: Callable[[], float] | None = None,
        feedback: "FeedbackDesk | None" = None,
        agents: "AgentsDesk | None" = None,
        retrain: "RetrainDesk | None" = None,
        account: str | None = None,
        live: "LiveDesk | None" = None,
        halts: "HaltWatch | None" = None,
        live_buttons: "LiveButtons | None" = None,
    ) -> None:
        self._bot = bot
        # 정지 파일을 보고 켜짐과 풀림을 알린다(14.11). None이면 보지 않는다.
        self._halts = halts
        # 실전의 창구(14.9). None이면(끈 때) 이 기능 전과 같다.
        self._live = live
        # 실전의 단추(14.12). 실전의 창구가 있을 때만 있다.
        self._live_buttons = live_buttons
        # 아직 끝나지 않았을 수 있는 실전의 정지: 하는 스레드와 그 결과(14.9).
        self._live_stops = _LiveStops()
        self._late_stops: list[_LiveStop] = []  # 아직 확인하지 못했다고 답한 것
        # 환경 변수에 적힌 계좌의 이름 그대로. 틀려도 봇은 뜨고(긴급 정지를 잃지 않게) 스위치의 상태만 모른다고 답한다.
        self._account = account
        # 다시 학습의 창구(14.8). None이면(끈 때) 이 기능 전과 같다. 켰으면 bot은 그 버튼을 가리는 받기(RetrainReceiver)다.
        self._retrain = retrain
        # 에이전트 창구(14.7). None이면(끈 때) 이 기능 전과 같다.
        self._agents = agents
        self._receiver: "AgentsReceiver | None" = None
        if agents is not None:
            from roboframework.services.telegram_agents_bot import AgentsReceiver

            self._receiver = AgentsReceiver(bot, clock=clock)  # type: ignore[arg-type]
        # 글 받기(14.6). None이면(끈 때) 이 기능 전과 같다.
        self._desk = feedback
        # 글 받기: 상태 파일에 남기지 못한 resolve와 받기 위치(다음 고리에 받기 전에 다시 한다).
        self._unresolved: "list[tuple[ConfirmationAnswer, object, str | None, bool]]" = []
        # 계좌 폴더(읽기 전용). 있으면 /status에 회원 로그인 확인의 상태를 붙인다(13.9).
        self._trading_dir = trading_dir
        self._data_dir = data_dir
        self._folder = folder
        self._run_module = run_module
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._backoff = FIRST_BACKOFF
        # 보내기(14.2): 이 시각(monotonic) 전에는 보낼 함을 보내지 않는다. 보내기가 실패한 뒤의 기다림이다.
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self._send_after: float | None = None
        self._send_backoff = FIRST_BACKOFF
        self._tries: dict[str, _Tries] = {}
        # 받기가 성공한 수와 받기가 끊겨 있는지(14.2: 끊긴 동안의 실패는 세지 않고, 다시 되면 다음 고리에서 보낸다).
        self._polls_ok = 0
        self._receiving_down = False
        self._hold_is_rate_limit = False
        # 명령이 아닌 글(14.5): 답한 메시지와 최근 답한 시각.
        self._chat_seen: deque[tuple[int, int]] = deque(maxlen=_CHAT_REMEMBERED)
        self._chat_replies: deque[datetime] = deque()

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            wait = self.step()
            self.halt_round()
            if self._agents is not None and not wait:
                self.agents_round()
            if self._live_buttons is not None:
                self.live_buttons_round()
            if self._retrain is not None:
                self.retrain_round()
            if wait:
                self._stop.wait(wait)

    def step(self) -> float:
        """한 바퀴를 돈다. 다음 바퀴 전에 기다릴 초를 돌려준다.

        보내기는 기다리지 않는다: 보낼 함이 막히면 다음에 보낼 시각만 적고 받기로 간다. 받은 한 묶음에서는
        버튼 응답과 명령을 모두 다룬 뒤에 명령의 답을, 맨 뒤에 명령이 아닌 글의 안내 답을 보낸다(14.2, 14.5).
        """
        from roboframework.notify.telegram import ChatMessage, TelegramError

        if self._live is not None:
            self._tell_live_problems()
        if self._desk is not None:
            return self._feedback_step()
        self.send_outbox()
        try:
            events = (self._receiver or self._bot).poll(POLL_TIMEOUT, quick=True, send_timeout_seconds=BUTTON_TIMEOUT)
        except TelegramError as error:
            return self._poll_failed(error)
        reconnected = self._polled()
        chats = [event for event in events if isinstance(event, ChatMessage)]
        replies = [self._act(event) for event in events if not isinstance(event, ChatMessage)]
        for reply in replies:
            if reply is not None:
                self._reply(reply)
        for chat in chats:
            self.answer_chat(chat)
        if reconnected:
            self._reconnected()
        return 0.0

    def _feedback_step(self) -> float:
        """글 받기를 켰을 때의 한 바퀴(14.6.2).

        받기 위치를 남기지 않고 받고 버튼 응답을 미룬다. 긴급 정지 명령을 먼저 실행하고, 그 밖은 온 차례대로 버튼마다 답 파일
        (또는 `-k`와 그 표시)을 쓴 뒤 `resolve`하고, 글마다 `held` → `inbox`를 쓴다. 그 뒤에 받기 위치를 남기고 답을 보낸다.
        """
        from roboframework.notify.telegram import ChatMessage, Command, ConfirmationAnswer, TelegramError

        assert self._desk is not None
        self._desk.retry_unwritten()
        self.send_outbox()
        if not self._finish_batch():
            wait, self._backoff = self._backoff, min(self._backoff * 2, MAX_BACKOFF)
            _LOG.warning("the last batch is not finished; receiving again in %.0fs", wait)
            return wait
        try:
            events = (self._receiver or self._bot).poll(
                POLL_TIMEOUT, save_offset=False, defer_answers=True, quick=True, send_timeout_seconds=BUTTON_TIMEOUT
            )
        except TelegramError as error:
            return self._poll_failed(error)
        reconnected = self._polled()
        self._desk.polled()
        halts = [
            (index, event) for index, event in enumerate(events)
            if isinstance(event, Command) and event.name in _HALT_COMMANDS
        ]
        replies = [self._act(event) for _, event in halts]
        last_halt = halts[-1][0] if halts else -1
        texts = []
        # 정지를 앞당겨도 같은 묶음에서 더 옛날의 해제가 그 정지를 풀지 않게 한다.
        # 그 밖은 온 차례대로 한다. 버튼 앞에 온 글은 그 버튼보다 먼저 남는다(S70).
        for index, event in enumerate(events):
            if isinstance(event, Command):
                if event.name in _HALT_COMMANDS:
                    continue
                if index < last_halt and event.name in _RESUME_COMMANDS:
                    replies.append("뒤에 받은 긴급 정지가 있어 앞선 정지 해제는 건너뛰었어요.")
                    continue
            if isinstance(event, ChatMessage):
                texts.append((event, self._desk.handle_text(event)))
            elif isinstance(event, ConfirmationAnswer):
                replies.append(self._feedback_button(event))
            else:
                replies.append(self._act(event))
        finished = self._finish_batch()
        for reply in replies:
            if reply is not None:
                self._reply(reply)
        for message, result in texts:
            if result.reply is not None:
                self._feedback_chat_reply(message, result.reply, important=result.important)
        if reconnected:
            self._reconnected()
        if not finished:
            wait, self._backoff = self._backoff, min(self._backoff * 2, MAX_BACKOFF)
            return wait
        return 0.0

    def _tell_live_problems(self) -> None:
        """실전의 폴더가 새로 막혔으면 모의의 보낼 함으로 알린다(14.9). 모의의 일은 그대로 한다."""
        assert self._live is not None
        for text in self._live.new_problems():
            _LOG.error("the live folders have a problem: %s", text)
            try:
                self._folder.post_text(text)
            except OSError as error:
                _LOG.error("cannot leave the notice of the live folders: %s", type(error).__name__)
        self._live.mark_watching(self._clock())

    def _is_paper_answer(self, request_id: str) -> bool:
        """이 답을 모의의 폴더에 쓸 것인가. 실전의 창구가 없으면 실전 이름의 답만 거른다(14.9)."""
        from roboframework.notify.live import AccountMode, account_of_request

        account = account_of_request(request_id)
        if self._live is None:
            return account is not AccountMode.LIVE
        return account is AccountMode.PAPER

    def _live_answer(self, answer: "ConfirmationAnswer") -> tuple[StoredAnswer | None, str | None]:
        """모의의 것이 아닌 답. 실전의 폴더가 물은 것만 그 폴더에 쓴다. (남은 답, 할 말)이다(14.9)."""
        if self._live is None:
            _LOG.error("the live answer for %s is not written: no live folder is set", answer.request_id)
            return None, None
        if answer.expired and self._confirmation_waiting(answer.request_id):
            _LOG.warning("expired answer for %s while it is still waiting in the live outbox; not written", answer.request_id)
            return None, None
        return self._live.record(answer)

    def _live_feedback_button(self, answer: "ConfirmationAnswer") -> str | None:
        """글 받기를 켠 봇의 실전 버튼. 글 받기를 거치지 않고 쓴 뒤 `resolve`한다(14.9)."""
        from roboframework.notify.telegram import AnswerOutcome

        stored, reply = self._live_answer(answer)
        outcome = AnswerOutcome.UNAVAILABLE
        if stored is not None and stored.decision == "rejected":
            outcome = AnswerOutcome.REJECTED
        elif stored is not None and not stored.expired:
            outcome = AnswerOutcome.APPROVED
        self._resolve(answer, outcome, None, outcome is AnswerOutcome.APPROVED)
        return reply

    def _feedback_button(self, answer: "ConfirmationAnswer") -> str | None:
        """버튼 하나: 글 받기가 정한 대로 쓴 뒤 `resolve`한다. 새 메시지로 보낼 답을 돌려준다(14.6.4)."""
        assert self._desk is not None
        if not self._is_paper_answer(answer.request_id):
            return self._live_feedback_button(answer)
        waiting = answer.expired and self._confirmation_waiting(answer.request_id)
        result = self._desk.handle_button(answer, waiting_in_outbox=waiting)
        if result.error is not None:
            self._note_rate_limit(result.error)
        self._resolve(answer, result.outcome, result.note, result.already_recorded)
        return result.reply

    def _resolve(self, answer: "ConfirmationAnswer", outcome: object, note: str | None, already: bool) -> None:
        """미뤄 둔 버튼 응답을 정한다. 상태 파일을 쓰지 못하면 남겨 두고 받기 전에 다시 한다."""
        from roboframework.notify.telegram import AnswerOutcome, TelegramError

        try:
            self._bot.resolve(  # type: ignore[attr-defined]
                answer, outcome, note=note, quick=True, timeout_seconds=BUTTON_TIMEOUT, already_recorded=already
            )
        except TelegramError as error:
            _LOG.error("cannot resolve the answer for %s: %s; trying again", answer.request_id, error.kind)
            self._unresolved.append((answer, outcome, note, already))
        except ValueError as error:
            # 연결이 그 결과를 받지 않는다(만료되었거나 모르는 요청의 승인). 버튼이 남는 결과로 정한다.
            _LOG.warning("cannot resolve %s as %s: %s", answer.request_id, outcome, error)
            if outcome != AnswerOutcome.UNAVAILABLE:
                # 닫힌 요청이면 연결이 메시지를 고친다. 닫은 글이 기본 글로 바뀌지 않게 note를 그대로 준다.
                self._resolve(answer, AnswerOutcome.UNAVAILABLE, note or SUPERSEDED_NOTE_FALLBACK, False)

    def _finish_batch(self) -> bool:
        """남은 `resolve`와 받기 위치 남기기를 한다. 다 했으면 참이다(14.6.2)."""
        from roboframework.notify.telegram import TelegramError

        pending, self._unresolved = self._unresolved, []
        for answer, outcome, note, already in pending:
            self._resolve(answer, outcome, note, already)
        if self._unresolved:
            return False
        try:
            self._bot.save_offset()  # type: ignore[attr-defined]
        except (TelegramError, RuntimeError) as error:
            _LOG.error("cannot save the receiving position: %s", type(error).__name__)
            return False
        return True

    def _feedback_chat_reply(self, message: "ChatMessage", text: str, *, important: bool) -> None:
        """글의 답. 같은 글에 한 번, 받았다는 답이 아니면 10분에 3번까지(14.6.3)."""
        key = (message.update_id, message.message_id)
        if any(seen_update == key[0] or seen_message == key[1] for seen_update, seen_message in self._chat_seen):
            _LOG.info("chat message %s was answered already", message.update_id)
            return
        now = require_aware(self._clock(), "clock()")
        if not important:
            while self._chat_replies and now - self._chat_replies[0] >= CHAT_REPLY_WINDOW:
                self._chat_replies.popleft()
            if len(self._chat_replies) >= CHAT_REPLY_LIMIT:
                _LOG.info("chat message %s not answered: %s replies in 10 minutes", message.update_id, CHAT_REPLY_LIMIT)
                return
            self._chat_replies.append(now)
        self._chat_seen.append(key)
        self._reply(text)

    def _poll_failed(self, error: "TelegramError") -> float:
        """받기의 실패. 다음 바퀴 전에 기다릴 초(14.2)."""
        retry_after = getattr(error, "retry_after", None)
        if error.code == _RATE_LIMITED and isinstance(retry_after, int) and retry_after > 0:
            wait = min(float(retry_after), HOLD_LIMIT)
            _LOG.warning("receiving is rate limited (429); trying again in %.0fs", wait)
            return wait
        if error.code == _CONFLICT:
            _LOG.error("another process is polling this bot (409); trying again in a minute")
            return CONFLICT_WAIT
        self._receiving_down = True
        wait, self._backoff = self._backoff, min(self._backoff * 2, MAX_BACKOFF)
        _LOG.warning("telegram failed: %s (code %s); trying again in %.0fs", error.kind, error.code, wait)
        return wait

    def _polled(self) -> bool:
        """받기가 성공했다. 끊겼다가 다시 이어졌는지 돌려준다."""
        self._backoff = FIRST_BACKOFF
        self._polls_ok += 1
        reconnected, self._receiving_down = self._receiving_down, False
        return reconnected

    def _reconnected(self) -> None:
        """끊겼던 받기가 다시 되었다. 기다림만 지우고 보내기는 다음 고리에 맡긴다(14.2).

        한 시간마다로 늦춘 파일은 지우지 않는다(자주 끊겼다 이어져도 같은 글이 수백 번 가지 않게).
        """
        for tries in self._tries.values():
            if tries.maybe_sent < MAYBE_SENT_LIMIT:
                tries.not_before = None
        if not self._hold_is_rate_limit:
            self._send_after = None
            self._send_backoff = FIRST_BACKOFF
        _LOG.info("receiving works again; sending the outbox in the next round")

    def send_outbox(self) -> None:
        """보낼 함을 둔 순서로 보낸다. 기다리지 않는다(14.2).

        보내기가 실패하면 그 파일과 뒤의 것을 남기고 다음에 보낼 시각을 적는다. 그 전에는 보내지 않는다.
        텔레그램이 받지 않은 `429`는 `retry_after`(길어야 5분) 뒤에, 그 밖은 5초부터 두 배씩 길어야 60초 뒤에 다시 보낸다.
        같은 파일이 잇달아 3번 실패하면 맨 뒤로 돌려 따로 기다리게 한다. 받기가 되는 동안의 보냈는지 모르는 실패가
        10번이면 승인 요청이 아닌 알림은 한 시간마다로 늦추고 둔 날의 끝과 둔 뒤 12시간 가운데
        늦은 때가 지나면 failed/로 옮긴다(승인 요청은 만료까지).
        """
        from roboframework.notify.telegram import TelegramError, TelegramMaybeSent

        if self._sending_blocked():
            return
        started = self._monotonic()
        items = list(self._folder.outbox())
        live = self._live.items() if self._live is not None else []
        present = {_key(item) for item in (*items, *live)}
        for name in [name for name in self._tries if name not in present]:
            del self._tries[name]
        # 실전의 것(14.9)은 모의의 것 뒤에 남은 시간 몫으로 보낸다.
        for item in [*self._rotated_last(items), *self._rotated_last(live)]:
            if self._monotonic() - started >= OUTBOX_BUDGET:
                _LOG.info("outbox time budget used; the rest is sent in the next round")
                return
            tries = self._tries_of(item)
            if tries.not_before is not None and self._monotonic() < tries.not_before:
                continue
            if self._past_its_day(item, tries):
                _LOG.error(
                    "gave up %s: %d failures that may have been sent and its day is over; moved to failed",
                    item.path.name,
                    tries.maybe_sent,
                )
                self._drop(item)
                continue
            counted_before, tries.polls_at_attempt = tries.polls_at_attempt, self._polls_ok
            try:
                result = self._send(item, tries, started)
            except _BudgetUsed:
                _LOG.info("outbox time budget used inside %s; the rest is sent in the next round", item.path.name)
                return
            except _NotSending:
                self._tries.pop(_key(item), None)
                self._folder.move_to_failed(item)
                continue
            except _CannotMark as error:
                tries.not_before = self._monotonic() + FIRST_BACKOFF
                _LOG.error("cannot mark %s as asked by the live folder: %s; not sent", item.path.name, error)
                continue
            except (ValueError, TypeError, KeyError) as error:
                _LOG.error("cannot send %s: %s; moved to failed", item.path.name, type(error).__name__)
                self._drop(item)
                continue
            except TelegramError as error:
                if error.code == _BAD_REQUEST:
                    _LOG.error("telegram refused %s (400); moved to failed", item.path.name)
                    self._drop(item)
                    continue
                if self._note_rate_limit(error):
                    self._log_hold(error, item.path.name)
                    return
                tries.failures += 1
                if isinstance(error, TelegramMaybeSent):
                    tries.long_timeout = True
                    # 앞 시도 뒤로 받기가 한 번이라도 되었을 때만 센다. 인터넷이 끊긴 동안은 세지 않는다.
                    since = counted_before if counted_before is not None else self._polls_ok - 1
                    if self._polls_ok > since and not self._receiving_down:
                        tries.maybe_sent += 1
                if tries.failures >= ROTATE_AFTER:
                    # 뒤로 돌려 이 파일만 기다리게 하고 뒤의 파일은 보낸다.
                    tries.rotated = True
                    wait = ROTATED_WAITS[min(tries.failures - ROTATE_AFTER, len(ROTATED_WAITS) - 1)]
                    if tries.maybe_sent >= MAYBE_SENT_LIMIT and _kind(item) != "confirmation":
                        # 닿았을 수 있는 알림이 수십 번 가지 않게 한 시간마다로 늦춘다. 승인 요청은 만료까지 5분마다.
                        wait = SLOW_WAIT
                        if _halts(item):
                            tries.is_slow_halt = True
                            if self._is_day_over(item):
                                wait, tries.day_slowed_at = HALT_SLOW_WAIT, self._monotonic()
                    tries.not_before = self._monotonic() + wait
                    _LOG.warning(
                        "cannot send %s %d times in a row (%s, code %s); moved behind, trying again in %.0fs",
                        item.path.name,
                        tries.failures,
                        type(error).__name__,
                        error.code,
                        wait,
                    )
                    continue
                self._hold_sending(error, item.path.name)
                return
            if self._desk is not None and not self._is_live(item) and _kind(item) == "confirmation" and item.content is not None:
                self._desk.sent(item.content, result)
            self._drop(item, sent=True)
            self._send_backoff = FIRST_BACKOFF
            if _kind(item) != "close_confirmation":  # 쉬기는 아무것도 보내지 않을 수 있다
                self._hurry_halts()

    def _hurry_halts(self) -> None:
        """글 하나가 제대로 갔다. 하루마다로 늦춘 긴급 정지의 글을 당겨 보낸다(14.11).

        처음은 곧, 그래도 못 보내면 앞 시도의 1시간, 2시간, 4시간… 뒤다. 그 글만 이어서 못 보내도 자주 가지 않는다.
        """
        for tries in self._tries.values():
            if tries.day_slowed_at is None or tries.not_before is None:
                continue
            soon = tries.day_slowed_at + (SLOW_WAIT * 2 ** (tries.early_tries - 1) if tries.early_tries else 0.0)
            if soon < tries.not_before:
                tries.not_before = soon
                tries.early_tries += 1

    def halt_round(self) -> None:
        """긴급 정지가 켜지거나 풀렸으면 보낼 함에 알림을 둔다. 받은 명령과 버튼을 모두 다룬 뒤에 하고, 보내기는 다음 고리가 한다.

        어떤 실패도 고리를 멈추지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
        """
        try:
            self._tell_late_stop()
        except Exception as error:  # noqa: BLE001 - 다음 고리에 다시 한다.
            _LOG.error("cannot tell the failed live halt: %s", type(error).__name__)
        if self._halts is None:
            return
        try:
            self._halts.look()
        except Exception as error:  # noqa: BLE001 - 알리지 못해도 정지와 승인은 그대로 돈다. 다음 고리에 다시 한다.
            _LOG.error("cannot watch or tell the emergency halt: %s", type(error).__name__)

    def _halt_answer(self, text: str, *, halted: bool, paper: bool = True, live: bool = False) -> str:
        """성공한 명령의 답에 그 답이 말하는 켜짐이나 풀림을 단다. 보낸 뒤에 `_reply`가 적는다. 실패해도 답은 그대로 한다."""
        if self._halts is None:
            return text
        from roboframework.broker.client import AccountMode

        answer = _HaltAnswer(text)
        answer.said = {}
        for account, is_said in ((AccountMode.PAPER, paper), (AccountMode.LIVE, live)):
            if is_said:
                try:
                    answer.said[account] = self._halts.said(account, halted=halted)
                except Exception as error:  # noqa: BLE001 - 한 번 더 알릴 뿐이다.
                    _LOG.error("cannot note the answered halt: %s", type(error).__name__)
        return answer

    def _halt_answered(self, text: str) -> None:
        """그 답을 보냈거나 보낼 함에 두었다. 이제 겹쳐 알리지 않는다."""
        if self._halts is None or not isinstance(text, _HaltAnswer):
            return
        for account, said in text.said.items():
            try:
                self._halts.answered(account, said)
            except Exception as error:  # noqa: BLE001 - 다음 바퀴가 다시 쓰거나 한 번 더 알린다.
                _LOG.error("cannot note the answered halt: %s", type(error).__name__)

    def _halt_now(self, item: OutboxItem) -> str:
        """긴급 정지를 말하는 글을 보내는 지금의 상태가 글과 다르면 붙일 줄. 그 밖의 글에는 비었다."""
        halts = _halts(item)
        if not halts:
            return ""
        try:
            return "" if self._halts is None else self._halts.now_text(halts)
        except Exception as error:  # noqa: BLE001 - 상태를 모른 채 지난 글만 보내지 않는다.
            _LOG.error("cannot look at the emergency halt while sending: %s", type(error).__name__)
            return "\n지금 상태는 /status 로 확인하세요."

    def agents_round(self) -> None:
        """에이전트 창구의 호출을 하나 한다: 버튼의 짧은 알림이나 글 하나. 받기가 되고, 보내기가 멈춰 있지 않고, 매매의 보낼 함이 비었을 때만이다.

        창구의 어떤 실패도 고리를 멈추지 않는다. 텔레그램이 받지 않은 `429`만 모든 보내기의 멈춤으로 적는다(14.2).

        @doc: knowledge/semantic/design/Deploy.md#1473-보내기
        """
        if self._agents is None or self._receiver is None or self._receiving_down or self._sending_blocked() or self._unresolved:
            return
        # 늦춘 긴급 정지의 글이 기다리는 동안에는 창구를 세우지 않는다(14.11).
        if any(not self._is_resting(tries) for tries in self._tries.values()):
            return
        try:
            if any(not self._is_resting(self._tries.get(_key(item))) for item in self._folder.outbox()):
                return
            # 이 묶음의 긴급 정지와 승인은 모두 다뤘고 답도 보냈다. 알림을 띄웠으면 글은 다음 바퀴에 보낸다.
            if self._receiver.show_notice():
                return
            error = self._agents.send_one(_NotingBot(self._bot, self._hurry_halts))
        except Exception as failure:  # noqa: BLE001 - 창구가 망가져도 승인과 정지는 그대로 돈다(14.7).
            _LOG.error("the agents desk failed while sending: %s", type(failure).__name__)
            return
        if error is not None:
            self._note_rate_limit(error)

    def retrain_round(self) -> None:
        """다시 학습의 창구의 일: 버튼의 짧은 알림을 띄우고 새 알릴 일을 보낼 함에 옮긴다. 보내기는 다음 고리가 한다.

        창구의 어떤 실패도 고리를 멈추지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
        """
        self._ask_retrain("answer_presses", None)
        if not self._receiving_down and not self._sending_blocked():
            self._ask_retrain("show_notice", None)
        self._ask_retrain("post_new", None)

    def live_buttons_round(self) -> None:
        """실전의 단추의 일: 누른 것을 다루고 짧은 알림을 띄우고 새 제안의 글을 둔다. 어떤 실패도 고리를 멈추지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#1412-실전의-단추켤-때만
        """
        self._ask_live_buttons("answer_presses")
        if not self._receiving_down and not self._sending_blocked():
            self._ask_live_buttons("show_notice")
        self._ask_live_buttons("post_offer")

    def _ask_live_buttons(self, name: str, *given: object) -> bool:
        """실전의 단추를 부르는 한 자리. 없거나 예외를 내면 거짓이다. 긴급 정지와 승인이 단추에 묶이지 않는다."""
        if self._live_buttons is None:
            return False
        try:
            return bool(getattr(self._live_buttons, name)(*given))
        except Exception as failure:  # noqa: BLE001 - 단추가 망가져도 고리는 그대로 돈다(14.12).
            _LOG.error("the live buttons failed in %s: %s", name, type(failure).__name__)
            return False

    def _ask_retrain(self, name: str, otherwise: Any, *given: object) -> Any:
        """창구를 부르는 한 자리. 끈 때와 창구의 어떤 예외에도 otherwise를 준다. 긴급 정지와 승인이 창구에 묶이지 않는다."""
        if self._retrain is None:
            return otherwise
        try:
            return getattr(self._retrain, name)(*given)
        except Exception as failure:  # noqa: BLE001 - 창구가 망가져도 고리는 그대로 돈다(14.8.6).
            _LOG.error("the retraining desk failed in %s: %s", name, type(failure).__name__)
            return otherwise

    def _past_its_day(self, item: OutboxItem, tries: _Tries) -> bool:
        """늦춘 알림(승인 요청이 아님)이 때를 넘겨 그만 보낼 것인가.

        긴급 정지의 글은 지금 상태와 다를 때만 그렇고, 맞거나 볼 수 없으면 7일까지 둔다(14.11).
        """
        if tries.maybe_sent < MAYBE_SENT_LIMIT or _kind(item) == "confirmation" or not self._is_day_over(item):
            return False
        if not (halts := _halts(item)):
            return True
        try:
            if self._halts is not None and self._halts.is_past(halts):
                return True
        except Exception as error:  # noqa: BLE001 - 볼 수 없으면 아직 버리지 않는다.
            _LOG.error("cannot look at the emergency halt before giving up: %s", type(error).__name__)
        posted = _posted_at(item)
        now = require_aware(self._clock(), "clock()")
        return posted is not None and now >= posted + HALT_KEEP

    def _is_resting(self, tries: _Tries | None) -> bool:
        """여러 번 보내 본 긴급 정지의 글이 다음 때를 기다리는 중인가."""
        return tries is not None and tries.is_slow_halt and tries.not_before is not None and self._monotonic() < tries.not_before

    def _is_day_over(self, item: OutboxItem) -> bool:
        """둔 날(KST)의 끝과 둔 뒤 12시간 가운데 늦은 때를 넘겼는가."""
        posted = _posted_at(item)
        if posted is None:
            return False
        now = require_aware(self._clock(), "clock()")
        local = posted.astimezone(_KST)
        day_end = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=_KST)
        return now >= max(day_end, posted + KEEP_AT_LEAST)

    def _tries_of(self, item: OutboxItem) -> _Tries:
        return self._tries.setdefault(_key(item), _Tries())

    def _rotated_last(self, items: list[OutboxItem]) -> list[OutboxItem]:
        return sorted(items, key=lambda item: self._tries_of(item).rotated)

    def _is_live(self, item: OutboxItem) -> bool:
        return self._live is not None and self._live.owns(item)

    def _drop(self, item: OutboxItem, *, sent: bool = False) -> None:
        self._tries.pop(_key(item), None)
        if self._live is not None and self._live.owns(item):
            self._live.drop(item, sent=sent)
            return
        if sent:
            self._folder.remove(item)
        else:
            self._folder.move_to_failed(item)
            if self._desk is not None:
                self._desk.dropped(item.content)

    def handle(self, event: object) -> None:
        """명령에 답하고 버튼 응답을 답 파일에 쓰고, 명령이 아닌 글에 안내로 답한다."""
        from roboframework.notify.telegram import ChatMessage

        if isinstance(event, ChatMessage):
            self.answer_chat(event)
            return
        reply = self._act(event)
        if reply is not None:
            self._reply(reply)

    def _act(self, event: object) -> str | None:
        """버튼 응답을 답 파일에 쓰거나 명령을 실행한다. 보내지 않고 명령의 답 글을 돌려준다."""
        from roboframework.notify.telegram import Command, ConfirmationAnswer

        if self._agents is not None and self._agents.take(event):
            # 에이전트 창구의 버튼과 명령은 줄에 넣기만 한다. 답은 창구가 뒤에 보낸다(14.7.2).
            return None
        if self._ask_live_buttons("take", event):
            return None
        if self._ask_retrain("take", False, event):
            return None
        if isinstance(event, ConfirmationAnswer):
            if not self._is_paper_answer(event.request_id):
                return self._live_answer(event)[1]
            if event.expired and self._confirmation_waiting(event.request_id):
                # 보냈는지 모르게 실패한 승인 요청의 버튼이다. 다시 보낼 메시지의 답을 잃지 않게 쓰지 않는다(14.2).
                _LOG.warning(
                    "expired answer for %s while its confirmation is still waiting in the outbox; not written",
                    event.request_id,
                )
                return None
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
            return self.answer_command(str(event.name), event.args, sent_at=event.sent_at)
        return None

    def _confirmation_waiting(self, request_id: str) -> bool:
        """그 `request_id`의 확인 요청이 보낼 함에 있고 만료 전인가."""
        now = require_aware(self._clock(), "clock()")
        for item in (*self._folder.outbox(), *(self._live.items() if self._live is not None else ())):
            content = item.content
            if content is None or content.get("kind") != "confirmation" or content.get("request_id") != request_id:
                continue
            try:
                expires_at = require_aware(datetime.fromisoformat(str(content["expires_at"])), "expires_at")
            except (KeyError, TypeError, ValueError):
                continue
            if expires_at > now:
                return True
        return False

    def answer_chat(self, message: "ChatMessage") -> None:
        """명령이 아닌 글에 안내로 답한다. 1:1이고 전달·고친 글이 아닐 때만, 같은 글에 한 번, 10분에 3번까지.

        글의 내용은 로그와 파일에 남기지 않는다. 보내지 못해도 예외를 내지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
        """
        update_id = message.update_id
        if not message.private or message.forwarded:
            _LOG.info("chat message %s is not a private message of the user; not answered", update_id)
            return
        if message.edited:
            _LOG.info("chat message %s is an edit; not answered", update_id)
            return
        key = (update_id, message.message_id)
        if any(seen_update == key[0] or seen_message == key[1] for seen_update, seen_message in self._chat_seen):
            _LOG.info("chat message %s was answered already", update_id)
            return
        now = require_aware(self._clock(), "clock()")
        while self._chat_replies and now - self._chat_replies[0] >= CHAT_REPLY_WINDOW:
            self._chat_replies.popleft()
        if len(self._chat_replies) >= CHAT_REPLY_LIMIT:
            _LOG.info("chat message %s not answered: %s replies in 10 minutes", update_id, CHAT_REPLY_LIMIT)
            return
        # 보내기 전에 적어, 보내지 못해도 같은 글에 다시 답하지 않는다.
        self._chat_seen.append(key)
        if self._sending_blocked():
            _LOG.info("chat message %s not answered: sending is on hold", update_id)
            return
        self._chat_replies.append(now)
        try:
            # 429에서 기다리지도 다시 보내지도 않고 한 번만 보낸다(14.5).
            self._bot.send_text(CHAT_REPLY_TEXT, quick=True, timeout_seconds=CHAT_SEND_TIMEOUT)
        except Exception as error:  # noqa: BLE001 - 답을 못 보내도 버튼과 명령은 그대로 돈다(14.5).
            self._note_rate_limit(error)
            _LOG.warning("cannot answer chat message %s: %s", update_id, type(error).__name__)
            return
        self._hurry_halts()
        _LOG.info("answered chat message %s", update_id)

    def answer_command(self, name: str, args: tuple[str, ...], *, sent_at: datetime | None = None) -> str:
        """명령 하나의 답 글. sent_at은 메시지의 보낸 시각이다(없으면 지금)."""
        if name == "status":
            trading = self._run_module("roboframework.trading", ["status"], COMMAND_TIMEOUT, True)
            risk = self._run_module("roboframework.risk", ["status"], COMMAND_TIMEOUT, True)
            text = f"[주문 기록]\n{_shown(trading)}\n\n[위험 관리]\n{_shown(risk)}"
            if self._trading_dir is not None:
                from roboframework.services.session_check import status_line

                text += f"\n\n[이력 올리기]\n{status_line(self._trading_dir)}"
            return text if self._live is None else f"{text}\n\n{self._live.halt_line()}"
        if name in ("live_halt", "live_resume"):
            return "[실전매매] 이 명령은 준비 중입니다. 계좌 상태는 그대로입니다."
        paper_only = name in ("paper_halt", "paper_resume")
        if paper_only and (self._account or "").strip() not in ("", "paper"):
            return "[모의매매] 모의 전용 명령은 모의 계좌에서만 사용할 수 있어요."
        if name in _HALT_COMMANDS:
            reason = "telegram: " + (" ".join(args) or "no reason")
            if self._live is not None and not paper_only:
                return self._halt_both(self._live, reason)
            command = ["--paper-only", "halt"] if paper_only else ["halt"]
            result = self._run_module("roboframework.risk", [*command, "--reason", reason], COMMAND_TIMEOUT, True)
            head = "[모의매매] 긴급 정지" if paper_only else "[긴급 정지]"
            text = f"{head}\n{_shown(result)}"
            return self._halt_answer(text, halted=True) if result.code == 0 else text
        if name in _RESUME_COMMANDS:
            if paper_only and args:
                return "[모의매매] 모의 긴급 정지를 풀려면 인자 없이 /paper_resume을 보내세요."
            if self._live is not None and not paper_only:
                if (refusal := _resume_refusal(args)) is not None:
                    return refusal
                if self._live.shares_halt_file():
                    from roboframework.services.telegram_live import RESUME_SHARED_REFUSED

                    return RESUME_SHARED_REFUSED
            untold = self._untold_halt()
            command = ["--paper-only", "resume"] if paper_only else ["resume"]
            result = self._run_module("roboframework.risk", command, COMMAND_TIMEOUT, True)
            head = "[모의매매] 긴급 정지 해제" if paper_only else "[긴급 정지 끄기]"
            text = f"{head}\n{_shown(result)}"
            if result.code != 0:
                return text
            return self._halt_answer(text if untold is None else f"{text}\n{untold}", halted=False)
        if name == "auto":
            return self.answer_auto(args, sent_at=sent_at)
        if name == "transfer":
            return self.answer_transfer(args, sent_at=sent_at)
        if name == "fills":
            return self._answer_fills(args, sent_at)
        if name in ("paper_portfolio", "live_portfolio"):
            return self._answer_portfolio(name, args)
        text = HELP_TEXT
        if self._live is not None:
            from roboframework.services.telegram_live import HELP_LINES as LIVE_HELP_LINES

            text = f"{text}\n{LIVE_HELP_LINES}"
        if self._agents is not None:
            from roboframework.services.telegram_agents import HELP_LINES

            text = f"{text}\n{HELP_LINES}"
        return text

    def _answer_fills(self, args: tuple[str, ...], sent_at: datetime | None) -> str:
        if args:
            return "[모의매매] 체결을 확인하려면 인자 없이 /paper_fills를 보내세요."
        if (self._account or "").strip() not in ("", "paper"):
            return "[모의매매] 체결 확인은 모의 매매에서만 요청할 수 있어요."
        now = require_aware(self._clock(), "clock()")
        at = require_aware(sent_at if sent_at is not None else now, "sent_at")
        if at.astimezone(Market.KR.timezone).date() != now.astimezone(Market.KR.timezone).date():
            return "[모의매매] 지난 날짜의 요청은 처리하지 않아요. 오늘의 체결은 /paper_fills를 다시 보내 확인하세요."
        try:
            queued = self._folder.write_fills_request(at)
        except OSError:
            return "[모의매매] 체결 확인 요청을 접수하지 못했어요."
        if queued:
            return "[모의매매] 체결 확인을 요청했어요. 확인 결과를 따로 알려드릴게요."
        return "[모의매매] 체결 확인 요청을 이미 받았어요."

    def _answer_portfolio(self, command: str, args: tuple[str, ...]) -> str:
        """마지막으로 저장한 보유를 계좌별로 읽고 종목명과 수량을 보여준다."""
        paper = command == "paper_portfolio"
        name = "[모의매매]" if paper else "[실전매매]"
        page_text = args[0] if args else "1"
        if len(args) > 1 or re.fullmatch(r"[0-9]{1,9}", page_text) is None or (page := int(page_text)) < 1:
            return f"{name} /{command} 또는 /{command} 2처럼 양의 쪽 번호 하나를 보내세요."
        if paper:
            return self._answer_paper_portfolio(page)

        from roboframework.services.portfolio_snapshot import read_live_portfolio

        if self._live is None:
            return f"{name} 실전 텔레그램 창구가 설정되지 않아 보유 종목을 확인할 수 없어요."
        broken = f"{name} 실전 계좌의 보유 종목을 읽지 못했어요."
        try:
            if not self._live.ready():
                return broken
            snapshot = read_live_portfolio(self._live.folder.folder)
        except (OSError, ValueError, RecursionError):
            return broken
        if snapshot is None:
            return f"{name} 저장된 실전 계좌 조회 기록이 아직 없어요."
        rows = [(row.symbol, row.quantity) for row in snapshot.positions]
        return self._show_portfolio(command, name, snapshot.as_of.astimezone(_KST), rows, page)

    def _answer_paper_portfolio(self, page: int) -> str:
        """앱이 읽는 로컬 계좌 기록에서 모의 조회만 가져온다."""
        from roboframework.api import reading
        from roboframework.trading.accounts import AccountPaths

        name = "[모의매매]"
        account_only = f"{name} 보유 종목은 모의 계좌에서만 확인할 수 있어요."
        if (self._account or "").strip() not in ("", "paper"):
            return account_only
        if self._trading_dir is None:
            return f"{name} 모의 계좌 폴더가 설정되지 않아 보유 종목을 확인할 수 없어요."
        missing = f"{name} 저장된 모의 계좌 조회 기록이 아직 없어요."
        broken = f"{name} 모의 계좌의 보유 종목을 읽지 못했어요."
        try:
            paths = AccountPaths(self._trading_dir)
            if os.path.lexists(paths.account_file):
                return account_only
            if not stat.S_ISREG(paths.journal_file.lstat().st_mode):
                return broken
            account = reading.account(reading.read_journal(paths.folder), None, self._clock())
            if account["status"] == "empty":
                return missing
            if account["mode"] != "paper":
                return account_only
            at = datetime.fromisoformat(account["as_of"]).astimezone(_KST)
            rows = [(row["symbol"], row["quantity"]) for row in account["positions"]]
        except FileNotFoundError:
            return missing
        except (reading.BrokenData, OSError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError):
            return broken
        return self._show_portfolio("paper_portfolio", name, at, rows, page)

    def _show_portfolio(
        self, command: str, name: str, at: datetime, positions: Sequence[tuple[str, str]], page: int
    ) -> str:
        """코드 순으로 페이지를 나누고, 확인된 종목명과 수량을 적는다."""
        head = f"{name} 보유 종목\n조회 기준 {at:%Y-%m-%d %H:%M:%S} (한국 시각)"
        pages = max(1, (len(positions) + _PORTFOLIO_PAGE_SIZE - 1) // _PORTFOLIO_PAGE_SIZE)
        if page > pages:
            return f"{head}\n{page}쪽은 없어요. 1~{pages}쪽 중에서 골라 보내세요."
        if not positions:
            return f"{head}\n보유 종목이 없어요."
        start = (page - 1) * _PORTFOLIO_PAGE_SIZE
        names = read_names(self._data_dir, at.date())
        lines = [head, f"{page}/{pages}쪽 · 총 {len(positions)}종목"]
        unreadable = 0
        for code, quantity in positions[start : start + _PORTFOLIO_PAGE_SIZE]:
            if not (
                _PORTFOLIO_SYMBOL.fullmatch(code) and len(quantity) <= 32 and _PORTFOLIO_QUANTITY.fullmatch(quantity)
            ):
                unreadable += 1
                continue
            label = names.get(code)
            shown = label[:_PORTFOLIO_NAME_LIMIT] if label and label.isprintable() else code
            lines.append(f"{shown}  {quantity}주")
        if unreadable:
            lines.append(f"이 쪽의 보유 항목 {unreadable}개는 읽지 못했어요.")
        if page < pages:
            lines.append(f"다음 쪽 /{command} {page + 1}")
        return "\n".join(lines)

    def _untold_halt(self) -> str | None:
        """풀려는 정지가 아직 알리지 않은 것이면 답에 더할 줄. 보지 못해도 풀기는 그대로 한다."""
        if self._halts is None:
            return None
        from roboframework.broker.client import AccountMode

        try:
            return self._halts.untold_line(AccountMode.PAPER)
        except Exception as error:  # noqa: BLE001 - 덧붙이는 줄일 뿐이다.
            _LOG.error("cannot look at the halt before resuming: %s", type(error).__name__)
            return None

    def _halt_both(self, live: "LiveDesk", reason: str) -> str:
        """두 계좌를 나란히 멈춘다. 한쪽이 실패하거나 느려도 다른 쪽을 막지 않는다(14.9)."""
        from roboframework.services.telegram_live import halt_text

        stop = self._live_stops.ask(live, reason, require_aware(self._clock(), "clock()"))
        try:
            result = self._run_module("roboframework.risk", ["halt", "--reason", reason], COMMAND_TIMEOUT, True)
            paper_stopped, detail = result.code == 0, _shown(result)
        except Exception as error:  # noqa: BLE001 - 실전을 멈췄는지는 꼭 답한다.
            _LOG.error("halting the paper account failed: %s", type(error).__name__)
            paper_stopped, detail = False, type(error).__name__
        # 끝나지 않았으면 None이다. 멈추지 못한 것과 다르다.
        live_stopped = stop.is_stopped if stop.is_done.wait(LIVE_HALT_WAIT) else None
        if live_stopped is None:
            _LOG.error("the live halt is not confirmed in time")
            if stop not in self._late_stops:
                self._late_stops.append(stop)
        else:
            self._late_stops.clear()  # 앞의 것보다 뒤에 한 정지의 결과를 지금 답한다
        text = halt_text(paper_stopped=paper_stopped, live_stopped=live_stopped)
        if not paper_stopped:
            text = f"{text}\n\n[모의의 명령]\n{detail}"
        return self._halt_answer(text, halted=True, paper=paper_stopped, live=live_stopped is True)

    def _tell_late_stop(self) -> None:
        """아직 확인하지 못했다고 답한 실전의 정지가 뒤늦게 실패했으면 한 번 알린다. 켜졌으면 14.11의 보기가 알린다."""
        finished = [stop for stop in self._late_stops if stop.is_done.is_set()]
        if not finished or self._live is None:
            return
        if not finished[-1].is_stopped:
            from roboframework.risk.emergency import halt_state
            from roboframework.services.telegram_live import LATE_HALT_FAILED

            path = self._live.halt_file()
            self._folder.post_text(LATE_HALT_FAILED, halts={"live": None if path is None else halt_state(path)})
        self._late_stops = [stop for stop in self._late_stops if stop not in finished]

    def answer_auto(self, args: tuple[str, ...], *, sent_at: datetime | None = None) -> str:
        """`/auto`의 답. 상태는 스위치 파일을 읽기만 하고, 끄고 켜기는 텔레그램 폴더에 요청을 둔다.

        요청 시각은 메시지의 보낸 시각이다. 처리되지 않은 끄기가 있으면 켜기로 덮지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#144-명령
        """
        from roboframework.trading.auto_switch import require_reason

        action = args[0].lower() if args else "status"
        if action not in ("on", "off", "status"):
            return "[자동 투자] /auto, /auto off [까닭], /auto on 가운데 하나를 쓴다."
        if action == "status":
            return self._auto_status() if self._live is None else f"{self._auto_status()}\n{self._live.auto_line()}"
        account = None
        if self._live is not None and len(args) > 1:
            from roboframework.services.telegram_live import account_word

            if (account := account_word(args[1])) is not None:
                args = (args[0], *args[2:])
        if action == "on" and account == "live":
            from roboframework.notify.live import live_auto_on_refused

            return live_auto_on_refused()
        reason = " ".join(args[1:]) or None
        if action == "on":
            reason = None
        try:
            require_reason(reason)
        except (TypeError, ValueError) as error:
            return f"[자동 투자] 까닭이 틀려 넘기지 않았다: {error}"
        at = require_aware(sent_at if sent_at is not None else self._clock(), "sent_at")
        if self._live is not None and action == "off" and account != "paper":
            return self._auto_off(self._live, reason, at, live_only=account == "live")
        if action == "on":
            pending = self._folder.peek_auto_request()
            if pending is not None and not pending.enabled:
                return AUTO_ON_HELD
        try:
            self._folder.write_auto_request(AutoRequest(enabled=action == "on", reason=reason, requested_at=at))
        except OSError as error:
            return f"[자동 투자] 요청을 두지 못했다: {type(error).__name__}"
        text = AUTO_HANDED if action == "on" else AUTO_OFF_HANDED
        return text if self._live is None else f"[모의매매] {text}\n실전의 자동 투자는 바뀌지 않아요."

    def answer_transfer(self, args: tuple[str, ...], *, sent_at: datetime | None = None) -> str:
        """`/transfer [모의|실전] <금액> [메모]` 요청을 해당 계좌의 텔레그램 폴더 대기열에 둔다.

        @doc: knowledge/semantic/design/Deploy.md#144-명령
        """
        from roboframework.services.telegram_live import LIVE_HEAD, account_word
        from roboframework.services.transfer_requests import (
            parse_transfer_amount,
            validate_transfer_note,
            write_transfer_request,
        )

        if not args:
            return "[입출금] 사용법: /transfer 모의 +1000000 [메모] 또는 /transfer 실전 -500000 [메모]"
        account = None
        rest = args
        if (parsed_account := account_word(args[0])) is not None:
            account = parsed_account
            rest = args[1:]
        if self._live is not None and account is None:
            return "[입출금] 실전이 연결되어 있어 계좌를 꼭 적어야 합니다. 예: /transfer 모의 +1000000 [메모]"
        if account is None:
            account = "paper"
        if account == "live" and (self._live is None or not self._live.ready()):
            return f"{LIVE_HEAD} 실전 텔레그램 폴더를 쓸 수 없어 입출금 요청을 넘기지 못했습니다."
        if not rest:
            return "[입출금] 금액을 입력하세요. 예: +1000000(입금) 또는 -500000(출금)"
        try:
            amount = parse_transfer_amount(rest[0], allow_commas=True)
            note = validate_transfer_note(" ".join(rest[1:]))
        except ValueError as error:
            return f"[입출금] 요청을 넘기지 못했습니다: {error}"
        at = require_aware(sent_at if sent_at is not None else self._clock(), "sent_at")
        target_dir = self._live.folder.folder if account == "live" and self._live is not None else self._folder.folder
        head = LIVE_HEAD if account == "live" else "[모의매매]"
        kind = "입금" if amount > 0 else "출금"
        try:
            write_transfer_request(target_dir, amount=amount, note=note, requested_at=at)
        except OSError as error:
            return f"{head} 입출금 요청을 두지 못했습니다: {type(error).__name__}"
        memo = f" ({note})" if note else ""
        return f"{head} {kind} {amount:+,.0f}원{memo} 요청을 매매 서비스에 넘겼습니다. 30초 안에 장부에 적고 알립니다."

    def _auto_off(self, live: "LiveDesk", reason: str | None, at: datetime, *, live_only: bool) -> str:
        """두 계좌(또는 실전만)에 끄기를 넘긴다. 한쪽의 실패가 다른 쪽을 막지 않는다(14.9)."""
        from roboframework.services.telegram_live import auto_off_live_text, auto_off_text

        live_off = live.request_auto_off(reason, at)
        if live_only:
            return auto_off_live_text(live_off)
        try:
            self._folder.write_auto_request(AutoRequest(enabled=False, reason=reason, requested_at=at))
        except OSError as error:
            _LOG.error("cannot leave the auto trading request: %s", type(error).__name__)
            return auto_off_text(paper_off=False, live_off=live_off)
        return auto_off_text(paper_off=True, live_off=live_off)

    def _auto_status(self) -> str:
        from roboframework.trading.accounts import ACCOUNT_ENV, AccountPaths, named_account
        from roboframework.trading.auto_switch import read_auto_switch

        if self._trading_dir is None:
            return "[자동 투자] 계좌 폴더가 설정되지 않아 상태를 알 수 없다."
        try:
            named = named_account({ACCOUNT_ENV: self._account or ""})
            paths = AccountPaths(self._trading_dir)
            switch = read_auto_switch(paths) if named is None else read_auto_switch(paths, named)
        except ValueError as error:
            return f"[자동 투자] 상태를 읽지 못했다: {error}"
        if switch.problem is not None:
            text = f"[자동 투자] 꺼짐 (스위치 파일이 망가짐: {switch.problem})"
        elif switch.enabled:
            text = "[자동 투자] 켜짐"
        else:
            parts = [_BY_TEXT.get(switch.changed_by or "", switch.changed_by or "-")]
            if switch.changed_at is not None:
                parts.append(switch.changed_at.astimezone(_KST).strftime("%Y-%m-%d %H:%M"))
            if switch.reason:
                parts.append(f"까닭: {switch.reason}")
            text = f"[자동 투자] 꺼짐 ({', '.join(parts)})"
        pending = self._folder.peek_auto_request()
        if pending is not None:
            text += f"\n처리를 기다리는 요청: {'켜기' if pending.enabled else '끄기'}"
        return text

    def _send(self, item: OutboxItem, tries: _Tries, started: float) -> object:
        content = item.content
        if content is None:
            raise ValueError("malformed outbox file")
        timeout = LONG_SEND_TIMEOUT if tries.long_timeout else SEND_TIMEOUT
        if self._is_live(item):
            return self._send_live(item, content, tries, started, timeout)
        if content["kind"] == "text":
            text = content["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("malformed text")
            line, rows = self._ask_retrain("buttons", ("", []), content)
            if tries.pieces is None or tries.pieces_done == 0:  # 첫 조각을 보낼 때의 늦음으로 정한다
                tries.pieces = _pieces([text + line + self._late_note(item) + self._halt_now(item)])
            self._send_pieces(tries.pieces, tries, started, timeout, rows)
            return None
        if content["kind"] == "order_list":
            self._send_order_list(content, tries, started, timeout)
            return None
        if content["kind"] == "close_confirmation" and self._desk is not None:
            # 매매 서비스의 쉬기(Deploy.md 13.11.2). 글 받기를 켰을 때만 다룬다. 끈 봇은 모르는 종류로 옮긴다.
            self._desk.close_day(content)
            return None
        if content["kind"] != "confirmation":
            raise ValueError("unknown kind")
        if str(content["request_id"]).startswith("live-"):
            raise ValueError("a live request in the paper outbox")
        expires_at = require_aware(datetime.fromisoformat(content["expires_at"]), "expires_at")
        if expires_at <= require_aware(self._clock(), "clock()"):
            raise ValueError("the confirmation expired before it was sent")
        if self._desk is not None and not self._desk.may_send(content):
            raise _NotSending
        return self._bot.send_confirmation(
            content["request_id"], content["text"], expires_at=expires_at, quick=True, timeout_seconds=timeout
        )

    def _send_live(self, item: OutboxItem, content: Mapping[str, Any], tries: _Tries, started: float, timeout: float) -> object:
        """실전의 보낼 함의 것 하나. 글, 아침 목록, 확인 요청을 받고 글머리와 버튼을 실전의 것으로 한다(14.9)."""
        from roboframework.notify.live import LIVE_BUTTONS, LIVE_HEAD, AccountMode, account_of_request

        assert self._live is not None
        if content["kind"] == "order_list":
            self._send_order_list(content, tries, started, timeout, folder=self._live.folder, head=LIVE_HEAD)
            return None
        text = content["text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("malformed text")
        if content["kind"] == "text":
            line, rows = "", []
            if self._live_buttons is not None and "live_button" in content:
                try:
                    line, rows = self._live_buttons.rows(content, _posted_at(item))
                except OSError as error:  # 보인 단추를 적지 못하면 눌러도 듣지 못한다. 뒤에 다시 보낸다.
                    tries.unmarked += 1
                    if tries.unmarked < MARK_TRIES:
                        raise _CannotMark(type(error).__name__) from None
                    _LOG.error("cannot mark the live button of %s: %s; sent without it", item.path.name, type(error).__name__)
                    line = _NO_LIVE_BUTTON
            if tries.pieces is None or tries.pieces_done == 0:
                pieces = _pieces([text + line + self._late_note(item)])
                tries.pieces = [piece if piece.startswith(LIVE_HEAD) else f"{LIVE_HEAD} {piece}" for piece in pieces]
            self._send_pieces(tries.pieces, tries, started, timeout, rows)
            return None
        if content["kind"] != "confirmation":
            raise ValueError("unknown kind")
        request_id = content["request_id"]
        if account_of_request(request_id) is not AccountMode.LIVE:
            raise ValueError("a request of another account in the live outbox")
        now = require_aware(self._clock(), "clock()")
        expires_at = require_aware(datetime.fromisoformat(content["expires_at"]), "expires_at")
        if expires_at <= now:
            raise ValueError("the confirmation expired before it was sent")
        try:
            self._live.mark_asked(request_id, now)
        except OSError as error:
            # 물었다고 적지 못하면 답도 받을 수 없다. 이 파일만 조금 뒤에 다시 한다.
            raise _CannotMark(type(error).__name__) from None
        return self._bot.send_confirmation(
            request_id, text, expires_at=expires_at, quick=True, timeout_seconds=timeout, buttons=LIVE_BUTTONS
        )

    def _late_note(self, item: OutboxItem) -> str:
        """둔 뒤 5분이 지나 보내는 글에 붙일 만든 때의 줄. 늦은 급락 알림이 언제의 것인지 알게 한다(14.2)."""
        posted = _posted_at(item)
        if posted is None or require_aware(self._clock(), "clock()") - posted < LATE_AFTER:
            return ""
        return f"\n(만든 때 {posted.astimezone(_KST):%Y-%m-%d %H:%M} KST, 늦게 보냄)"

    def _send_pieces(self, pieces: list[str], tries: _Tries, started: float, timeout: float,
                     rows: list[list[list[str]]] | None = None) -> None:
        """조각을 남은 것부터 하나씩 보낸다. 조각 사이에서 시간 몫을 보고, 다 쓰면 `_BudgetUsed`. rows는 마지막 조각에 단다."""
        while tries.pieces_done < len(pieces):
            if tries.pieces_done and self._monotonic() - started >= OUTBOX_BUDGET:
                raise _BudgetUsed
            piece = pieces[tries.pieces_done]
            if rows and tries.pieces_done == len(pieces) - 1:
                buttons = [[(label, data) for label, data in row] for row in rows]
                self._bot.send_buttons(piece, buttons, quick=True, timeout_seconds=timeout)  # type: ignore[attr-defined]
            else:
                self._bot.send_text(piece, quick=True, timeout_seconds=timeout)
            tries.pieces_done += 1

    def _send_order_list(
        self,
        content: Mapping[str, object],
        tries: _Tries,
        started: float,
        timeout: float,
        *,
        folder: TelegramFolder | None = None,
        head: str | None = None,
    ) -> None:
        """아침 목록을 버튼 없이 차례로 보내고, 다 보내면 보낸 표시를 쓴다(13.5.2). 만료가 지났으면 보내지 않는다."""
        target_folder = self._folder if folder is None else folder
        request_id, texts = content["request_id"], content["texts"]
        if not isinstance(request_id, str) or not isinstance(texts, list) or not texts:
            raise ValueError("malformed order list")
        if not all(isinstance(text, str) and text.strip() for text in texts):
            raise ValueError("malformed order list")
        if target_folder.list_sent(request_id):
            # 이미 보냈다(표시를 쓴 뒤 지우기 전에 꺼졌거나 같은 목록을 다시 둠). 두 번 보내지 않는다(14.3).
            _LOG.info("the morning order list %s was sent already; not sent again", request_id)
            return
        expires_at = require_aware(datetime.fromisoformat(str(content["expires_at"])), "expires_at")
        if expires_at <= require_aware(self._clock(), "clock()"):
            raise ValueError("the order list expired before it was sent")
        pieces = _pieces(texts)
        if head is not None:
            pieces = [piece if piece.startswith(head) else f"{head} {piece}" for piece in pieces]
        self._send_pieces(pieces, tries, started, timeout)
        try:
            target_folder.write_list_sent(request_id, sent_at=require_aware(self._clock(), "clock()"))
        except OSError as error:
            # 표시가 없으면 매매 서비스는 그래도 주문하고 결과 알림에 적는다. 다시 보내지는 않는다.
            _LOG.error("sent %s but cannot mark it sent: %s", request_id, type(error).__name__)
            return
        _LOG.info("sent the morning order list %s", request_id)

    def _reply(self, text: str) -> None:
        """명령의 답을 기다리지 않고 보낸다. 텔레그램이 받지 않았으면(429) 보낼 함에 두어 뒤에 보낸다(14.2).

        보냈는지 모르는 실패는 다시 보내지 않는다(명령은 이미 실행되었고 답만 잃는다). 긴급 정지의 답을 잃으면 14.11이 알린다.
        """
        from roboframework.notify.telegram import TelegramError, TelegramNotSent

        answer, text = text, text[:_REPLY_LIMIT]
        if not self._sending_blocked():
            try:
                self._bot.send_text(text, quick=True, timeout_seconds=SEND_TIMEOUT)
                self._hurry_halts()
                self._halt_answered(answer)
                return
            except TelegramError as error:
                _LOG.warning("cannot reply: %s (code %s)", error.kind, error.code)
                self._note_rate_limit(error)
                if not (isinstance(error, TelegramNotSent) and error.code == _RATE_LIMITED):
                    return
        said = answer.said if isinstance(answer, _HaltAnswer) else {}
        try:
            self._folder.post_text(text, halts={account.value: seen.halted for account, seen in said.items()})
        except OSError as error:
            _LOG.error("cannot keep the reply for later: %s", type(error).__name__)
            return
        self._halt_answered(answer)
        _LOG.info("the reply is kept in the outbox and sent later")

    def _sending_blocked(self) -> bool:
        return self._send_after is not None and self._monotonic() < self._send_after

    def _hold_sending(self, error: "TelegramError", name: str) -> None:
        """보내기가 실패했다. 다음에 보낼 시각만 적고 돌아간다(기다리지 않는다)."""
        wait, self._send_backoff = self._send_backoff, min(self._send_backoff * 2, MAX_BACKOFF)
        self._send_after = self._monotonic() + wait
        self._hold_is_rate_limit = False
        self._log_hold(error, name)

    def _log_hold(self, error: "TelegramError", name: str) -> None:
        _LOG.warning(
            "cannot send %s: %s %s (code %s); trying again in %.0fs",
            name,
            type(error).__name__,
            error.kind,
            error.code,
            max(0.0, (self._send_after or 0.0) - self._monotonic()),
        )

    def _note_rate_limit(self, error: BaseException) -> bool:
        """텔레그램이 받지 않은 429면 `retry_after`(없으면 5초) 뒤까지 보내기를 멈춘다."""
        from roboframework.notify.telegram import TelegramNotSent

        if not isinstance(error, TelegramNotSent) or error.code != _RATE_LIMITED:
            return False
        seconds = error.retry_after if error.retry_after is not None else FIRST_BACKOFF
        self._send_after = self._monotonic() + min(max(1.0, float(seconds)), HOLD_LIMIT)
        self._hold_is_rate_limit = True
        return True


def _shown(result: CommandResult) -> str:
    text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.code is None:
        return (text + "\n" if text else "") + "(시간 안에 끝나지 않음)"
    if result.code != 0:
        return (text + "\n" if text else "") + f"(종료 코드 {result.code})"
    return text or "(출력 없음)"


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _pieces(texts: list[str]) -> list[str]:
    """글들을 줄바꿈에서 `PIECE_LIMIT`까지의 조각으로 나눈다. 한도보다 긴 줄은 한도에서 자른다(14.2)."""
    pieces: list[str] = []
    for text in texts:
        current = ""
        for line in text.splitlines(keepends=True):
            while _utf16_length(line) > PIECE_LIMIT:
                cut = _cut_at(line, PIECE_LIMIT)
                if current.strip():
                    pieces.append(current.rstrip("\n"))
                pieces.append(line[:cut])
                current, line = "", line[cut:]
            if current and _utf16_length(current) + _utf16_length(line) > PIECE_LIMIT:
                pieces.append(current.rstrip("\n"))
                current = ""
            current += line
        if current.strip():
            pieces.append(current.rstrip("\n"))
    return [piece for piece in pieces if piece.strip()]


def _cut_at(line: str, limit: int) -> int:
    """`line[:k]`가 UTF-16으로 `limit`을 넘지 않는 가장 큰 k(적어도 1)."""
    size = 0
    for index, character in enumerate(line):
        size += _utf16_length(character)
        if size > limit:
            return max(index, 1)
    return len(line)


def _resume_refusal(args: tuple[str, ...]) -> str | None:
    """실전의 창구를 켠 봇의 `/resume`. 모의라고 적었을 때만 풀므로 그때 None이고, 아니면 답할 글이다(14.9)."""
    from roboframework.notify.live import resume_which_account
    from roboframework.services.telegram_live import RESUME_LIVE_REFUSED, account_word

    account = account_word(args[0]) if len(args) == 1 else None
    if account == "paper":
        return None
    return RESUME_LIVE_REFUSED if account == "live" else resume_which_account()


def _key(item: OutboxItem) -> str:
    # 두 계좌의 보낼 함에 같은 이름의 파일이 있을 수 있다.
    return str(item.path)


def _kind(item: OutboxItem) -> object:
    return item.content.get("kind") if item.content is not None else None


def _halts(item: OutboxItem) -> object:
    return item.content.get("halts") if item.content is not None else None


def _posted_at(item: OutboxItem) -> datetime | None:
    """보낼 함 파일을 둔 때(이름의 앞 20자리가 나노초다, 14.3). 읽을 수 없으면 None."""
    head = item.path.name.split("-", 1)[0]
    if len(head) != 20 or not head.isdigit():
        return None
    return datetime.fromtimestamp(int(head) / 1e9, UTC)
