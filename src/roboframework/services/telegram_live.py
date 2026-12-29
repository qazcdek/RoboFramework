"""텔레그램 봇이 보는 실전의 폴더 둘: 보낼 함과 답, 정지 파일. 설정하지 않으면 만들지 않는다.

여기에는 실전의 정지를 풀거나 자동 투자를 켜는 길이 없다. 실전 폴더의 어떤 실패도 봇을 멈추지 않는다.

@doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
"""

import json
import logging
import os
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.broker.client import AccountMode
from roboframework.notify.live import LIVE_HEAD, PAPER_HEAD, account_of_request, auto_off_answer, halt_answer
from roboframework.risk.emergency import halt, is_same_file
from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME, SETTINGS_ENV
from roboframework.services.halt_place import halt_file_of
from roboframework.services.live_start import write_watch
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import (
    AutoRequest,
    OutboxItem,
    StoredAnswer,
    TelegramFolder,
    _write_private,
    read_small_text,
)

if TYPE_CHECKING:
    from roboframework.notify.telegram import ConfirmationAnswer

_LOG = logging.getLogger(LOGGER_NAME)
LIVE_TELEGRAM_DIR_ENV = "ROBOFRAMEWORK_LIVE_TELEGRAM_DIR"
# @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
LIVE_HALT_DIR_ENV = "ROBOFRAMEWORK_LIVE_HALT_DIR"
_PAPER_WORDS = ("모의", "paper")
_LIVE_WORDS = ("실전", "live")
_MESSAGES, _HALTS = "실전의 보낼 함과 답의 폴더", "실전의 정지 파일의 폴더"

# 사람이 컴퓨터에 그대로 옮겨 칠 명령. 컨테이너의 이름은 구성의 이름과 서비스의 이름으로 정해진다(EngineLive.md 4.1).
STOP_LIVE = "docker stop roboframework-trading-live-trading-1"
STOP_PAPER = "docker stop roboframework-trading-trading-1"
_STOP_NOTE = "도는 회차가 있으면 끝나기를 기다려요. 멈춘 뒤 증권사 앱에서 주문을 확인하세요."
# 한 번에 보낼 것으로 고를 실전의 파일 수이자, 종류를 알려고 새로 읽는 파일 수. 파일이 끝없이 쌓여도 모의의 일이 늦지 않게 한다.
_ITEMS_LIMIT = 100
_WATCH_EVERY = timedelta(minutes=1)
HELP_LINES = (
    "실전투자 조회\n"
    "/live_portfolio [쪽 번호] · 마지막으로 저장된 보유 종목명과 조회 시각\n"
    "계좌가 둘이에요. /halt 와 /auto off 는 두 계좌 모두에 들어요.\n"
    "/resume 모의, /auto off 모의, /auto off 실전 처럼 계좌를 적을 수 있어요.\n"
    "실전의 긴급 정지를 풀거나 자동 투자를 켜는 것은 컴퓨터에서만 돼요."
)
RESUME_LIVE_REFUSED = (
    f"{LIVE_HEAD} 실제 돈의 긴급 정지는 텔레그램에서 풀 수 없어요. 바뀐 것은 없어요. 컴퓨터에서 풀어요."
)
RESUME_SHARED_REFUSED = (
    f"{PAPER_HEAD}의 긴급 정지를 풀지 않았어요. 정지 파일이 {LIVE_HEAD}의 것과 같은 파일이라, 풀면 실제 돈의 정지도 풀려요.\n"
    "바뀐 것은 없어요. 컴퓨터에서 두 계좌의 정지 파일을 나눈 뒤에 풀어요."
)

# 아직 확인하지 못했다고 답한 정지가 뒤늦게 실패했을 때의 알림.
LATE_HALT_FAILED = (
    f"{LIVE_HEAD} 실제 돈을 멈추지 못했어요! 확인하지 못했다고 답한 /halt 가 실패로 끝났어요. 주문이 나갈 수 있어요.\n"
    f"컴퓨터에서 바로 할 일:\n{STOP_LIVE}\n{_STOP_NOTE}"
)


def account_word(text: str) -> str | None:
    """명령에 적은 계좌의 말. `paper`나 `live`이고, 계좌가 아니면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    word = text.lower()
    return "paper" if word in _PAPER_WORDS else "live" if word in _LIVE_WORDS else None


def halt_text(*, paper_stopped: bool, live_stopped: bool | None) -> str:
    """`/halt`의 답. 멈추지 못한 쪽마다 컴퓨터에서 칠 명령을 적는다. live_stopped가 None이면 아직 확인하지 못한 것이다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    steps = _steps(paper=paper_stopped, live=live_stopped is True)
    return halt_answer(paper_stopped=paper_stopped, live_stopped=live_stopped, steps=steps)


def auto_off_text(*, paper_off: bool, live_off: bool) -> str:
    """계좌를 적지 않은 `/auto off`의 답.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    return auto_off_answer(paper_off=paper_off, live_off=live_off, steps=_steps(paper=paper_off, live=live_off))


def auto_off_live_text(is_off: bool) -> str:
    """`/auto off 실전`의 답.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    if is_off:
        return (
            f"{LIVE_HEAD} 실제 돈의 자동 투자를 끄라고 맡겼어요. 30초 안에 꺼져요. {PAPER_HEAD}는 그대로예요.\n"
            "이미 도는 회차는 끝난 뒤에 꺼져요. 그 전에는 주문이 나갈 수 있으니 지금 막으려면 /halt 를 보내세요."
        )
    return (
        f"{LIVE_HEAD} 실제 돈의 자동 투자를 끄라고 맡기지 못했어요! 주문이 나갈 수 있어요.\n"
        f"컴퓨터에서 바로 할 일:\n{_steps(paper=True, live=False)}"
    )


def _steps(*, paper: bool, live: bool) -> str:
    commands = [command for is_done, command in ((live, STOP_LIVE), (paper, STOP_PAPER)) if not is_done]
    return "\n".join([*commands, _STOP_NOTE]) if commands else ""


class LiveDesk:
    """실전의 폴더 둘. 부르는 쪽(봇의 고리)은 여기서 난 실패로 모의의 일을 멈추지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """

    def __init__(
        self,
        telegram_dir: str,
        halt_dir: str,
        *,
        paper: TelegramFolder,
        paper_risk: Path | None = None,
    ) -> None:
        self._telegram_dir, self._telegram_problem = _place(telegram_dir, LIVE_TELEGRAM_DIR_ENV)
        self._halt_dir, self._halt_problem = _place(halt_dir, LIVE_HALT_DIR_ENV)
        self._paper_dir, self._paper_risk = paper.folder, paper_risk
        # 틀린 자리면 아무도 쓰지 않는 이름만 쥔다. ready()가 거짓이라 읽거나 쓰지 않는다.
        self.folder = TelegramFolder(self._telegram_dir or Path("/nonexistent"))
        self._told: set[str] = set()
        # 보냈는데 지우지 못한 파일. 켜져 있는 동안 다시 보내지 않는다.
        self._done: set[str] = set()
        # 이번 바퀴에 준 실전의 파일. 두 폴더가 같은 곳이어도 모의의 것을 실전의 것으로 다루지 않는다.
        self._mine: set[Path] = set()
        # 보고 있다고 마지막으로 적은 때(13.15.1).
        self._watched_at: datetime | None = None
        # 보낼 함의 파일 이름마다 확인 요청인지. 읽지 못했으면 None이고 뒤에 다시 읽는다.
        self._asks: dict[str, bool | None] = {}

    @classmethod
    def from_env(cls, environ: Mapping[str, str], paper: TelegramFolder) -> "LiveDesk | None":
        """두 변수가 모두 비었으면 None이다. 틀린 값이어도 예외를 내지 않는다(긴급 정지를 잃지 않게).

        @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
        """
        telegram, halts = (environ.get(name, "").strip() for name in (LIVE_TELEGRAM_DIR_ENV, LIVE_HALT_DIR_ENV))
        if not telegram and not halts:
            return None
        risk = environ.get(SETTINGS_ENV, "").strip()
        return cls(telegram, halts, paper=paper, paper_risk=Path(risk) if risk else None)

    def new_problems(self) -> list[str]:
        """이번에 새로 막힌 것을 알릴 글. 막혀 있는 동안 한 번이고, 풀렸다가 다시 막히면 또 준다."""
        found = {
            _MESSAGES: self._messages_problem(),
            _HALTS: self._halts_problem(),
        }
        told, self._told = self._told, {name for name, problem in found.items() if problem is not None}
        effects = {
            _MESSAGES: "실전의 글과 승인 요청을 보내지 못하고 답도 적지 못해요.",
            _HALTS: "/halt 를 보내도 실전을 멈추지 못해요.",
        }
        return [
            f"{LIVE_HEAD} {name}를 쓸 수 없어요: {problem}. {effects[name]} {PAPER_HEAD}는 그대로 돌아요."
            for name, problem in found.items()
            if problem is not None and name not in told
        ]

    def mark_watching(self, now: datetime) -> None:
        """두 폴더를 모두 쓸 수 있으면 보고 있다고 1분에 한 번 적는다. 실전 매매 서비스가 뜨기 앞에 본다(13.15.1)."""
        if self._watched_at is not None and timedelta(0) <= now - self._watched_at < _WATCH_EVERY:
            return
        if self._telegram_dir is None or self._halt_dir is None or not self.ready() or self._halts_problem() is not None:
            return
        self._watched_at = now  # 쓰지 못해도 1분 뒤에 다시 한다
        try:
            write_watch(self._telegram_dir, self._halt_dir, now)
        except OSError as error:
            _LOG.error("cannot note that the live folders are watched: %s", type(error).__name__)

    def ready(self) -> bool:
        """지금 실전의 보낼 함을 읽고 답을 쓸 수 있는가."""
        return self._messages_problem() is None

    def _messages_problem(self) -> str | None:
        if self._telegram_problem is not None or self._telegram_dir is None:
            return self._telegram_problem
        if _is_same(self._telegram_dir, self._paper_dir):
            return "모의의 폴더와 같은 곳임"
        # 글을 모의의 것으로 보내거나 답을 모의에 적게 되므로, 안의 폴더가 모의의 것과 이어져 있어도 쓰지 않는다.
        for name in ("outbox", "answers"):
            if _is_same(self._telegram_dir / name, self._paper_dir / name):
                return f"안의 {name}이 모의의 것과 같은 곳임"
        inside = [self._telegram_dir / name for name in ("outbox", "answers", "asked")]
        return next(
            (
                problem
                for path in (self._telegram_dir, *inside)
                if (path == self._telegram_dir or os.path.lexists(path)) and (problem := _access_problem(path)) is not None
            ),
            None,
        )

    def _halts_problem(self) -> str | None:
        if self._halt_problem is not None:
            return self._halt_problem
        if self._paper_risk is not None and _is_same(self._halt_dir, self._paper_risk.parent):
            return "모의의 폴더와 같은 곳임"
        if self.shares_halt_file():
            return "정지 파일이 모의의 것과 같은 파일임"
        return _access_problem(self._halt_dir)

    def shares_halt_file(self) -> bool:
        """두 계좌의 정지 파일이 링크를 풀면 같은 파일인가. 그러면 모의를 풀 때 실전도 풀린다."""
        if self._halt_dir is None:
            return False
        return is_same_file(self._halt_dir / DEFAULT_HALT_FILE_NAME, halt_file_of(self._paper_risk))

    def items(self) -> list[OutboxItem]:
        """보낼 것. 확인 요청을 먼저, 그다음 둔 순으로 준다. 막혔으면 비었다."""
        found: list[OutboxItem] = []
        if self.ready():
            try:
                names = self._pick([name for name in self.folder.outbox_names() if name not in self._done])
                found = [item for name in names if (item := self.folder.outbox_item(name)) is not None]
            except Exception as error:  # noqa: BLE001 - 깨진 파일 하나가 모의의 승인과 정지를 막지 않게 한다.
                _LOG.error("cannot read the live outbox: %s", type(error).__name__)
        self._mine = {item.path for item in found}
        return found

    def _pick(self, names: list[str]) -> list[str]:
        """이번에 볼 파일. 보내지지 않는 글이 쌓여도 확인 요청이 뒤에 묻히지 않게 먼저 고른다.

        종류를 모르는 파일은 새것부터 몇 개만 읽는다. 기한이 있는 요청은 대개 새것이고, 남은 것은 다음 바퀴에 읽는다.
        """
        self._asks = {name: self._asks[name] for name in names if name in self._asks}
        new = [name for name in reversed(names) if name not in self._asks]
        unread = [name for name, asks in self._asks.items() if asks is None]
        for name in [*new, *unread][:_ITEMS_LIMIT]:
            item = self.folder.outbox_item(name)
            content = None if item is None else item.content
            self._asks.pop(name, None)  # 읽지 못한 것끼리는 돌아가며 다시 읽는다
            self._asks[name] = None if content is None else content.get("kind") == "confirmation"
        return sorted(names, key=lambda name: self._asks.get(name) is not True)[:_ITEMS_LIMIT]

    def owns(self, item: OutboxItem) -> bool:
        """이 파일이 실전의 보낼 함의 것인가."""
        return item.path in self._mine

    def drop(self, item: OutboxItem, *, sent: bool) -> None:
        """보낸 것을 지우거나 보낼 수 없는 것을 옮긴다. 하지 못하면 이름을 기억해 되풀이하지 않는다."""
        try:
            if sent:
                self.folder.remove(item)
            else:
                self.folder.move_to_failed(item)
        except OSError as error:
            self._done.add(item.path.name)
            _LOG.error("cannot clear %s of the live outbox: %s", item.path.name, type(error).__name__)

    def mark_asked(self, request_id: str, at: datetime) -> None:
        """이 폴더가 물은 요청이라고 보내기 앞에 적는다. 쓰지 못하면 OSError다."""
        path = self._asked_path(request_id)
        if not path.exists():
            _write_private(path, {"request_id": request_id, "asked_at": at.isoformat()})

    def was_asked(self, request_id: str) -> bool:
        """이 폴더가 물은 실전의 요청인가. 읽지 못하면 아니다."""
        if account_of_request(request_id) is not AccountMode.LIVE:
            return False
        try:
            data = json.loads(read_small_text(self._asked_path(request_id)))
        except (OSError, ValueError, RecursionError):
            return False
        return isinstance(data, dict) and data.get("request_id") == request_id

    def record(self, answer: "ConfirmationAnswer") -> tuple[StoredAnswer | None, str | None]:
        """버튼의 답을 실전 폴더에 쓴다. (폴더에 남은 답, 사용자에게 할 말)이고, 쓰지 않았으면 앞이 None이다."""
        name = answer.request_id
        if not self.ready():
            _LOG.error("the answer for %s is not written: the live folder is not usable", name)
            return None, _not_written("실전의 폴더를 쓸 수 없어서")
        if answer.withdrawn or not self.was_asked(name):
            _LOG.error("the answer for %s is not written: the live folder did not ask it", name)
            return None, _not_written("실전이 지금 묻고 있는 요청이 아니어서")
        try:
            self.folder.write_answer(
                StoredAnswer(
                    request_id=name, decision=str(answer.decision), expired=answer.expired, answered_at=answer.answered_at
                )
            )
        except OSError as error:
            _LOG.error("cannot write the live answer for %s: %s", name, type(error).__name__)
            return None, _not_written("파일을 쓰지 못해서")
        _LOG.info("live answer %s for %s", answer.decision, name)
        try:
            return self.folder.read_answer(name), None
        except RecursionError:  # 앞서 있던 너무 깊은 파일. 봇의 고리를 멈추지 않는다.
            _LOG.error("the live answer for %s cannot be read", name)
            return None, _not_written("남아 있는 답 파일을 읽지 못해서")

    def halt(self, reason: str, now: datetime) -> bool:
        """실전의 정지 파일을 만든다. 파일이 정말 있는 것을 본 때만 참이다."""
        if self._halt_dir is None:
            return False
        path = self._halt_dir / DEFAULT_HALT_FILE_NAME
        shared = self.shares_halt_file()
        try:
            halt(path, reason=reason, now=now)
            # 매매 서비스가 볼 파일이 정말 있는지 다시 본다.
            os.stat(path)
        except (OSError, ValueError) as error:
            _LOG.error("cannot make the live halt file: %s", type(error).__name__)
            return False
        _LOG.warning("live emergency halt on")
        # 모의와 같은 파일이면 모의를 풀 때 함께 풀리므로 멈췄다고 하지 않는다.
        folder = None if self._paper_risk is None else self._paper_risk.parent
        return not (shared or self.shares_halt_file() or _is_same(self._halt_dir, folder))

    def request_auto_off(self, reason: str | None, at: datetime) -> bool:
        """실전의 매매 서비스에 자동 투자 끄기를 넘긴다. 켜기를 넘기는 길은 없다."""
        if not self.ready():
            return False
        try:
            self.folder.write_auto_request(AutoRequest(enabled=False, reason=reason, requested_at=at))
        except OSError as error:
            _LOG.error("cannot leave the live auto trading request: %s", type(error).__name__)
            return False
        return True

    def auto_line(self) -> str:
        """`/auto`에 붙일 줄."""
        if not self.ready():
            return f"{LIVE_HEAD} 폴더를 쓸 수 없어 모름"
        waiting = self.folder.peek_auto_request()
        return f"{LIVE_HEAD} 처리를 기다리는 요청: {'없음' if waiting is None else '끄기'}. 스위치는 컴퓨터에서 봐요."

    def halt_file(self) -> Path | None:
        """실전의 정지 파일의 자리. 폴더를 쓸 수 없으면 None이다."""
        if self._halt_dir is None or self._halts_problem() is not None:
            return None
        return self._halt_dir / DEFAULT_HALT_FILE_NAME

    def halt_line(self) -> str:
        """`/status`에 붙일 줄. 볼 수 없으면 꺼짐이라고 하지 않는다."""
        state = "모름"
        if self._halt_dir is not None and self._halts_problem() is None:
            state = "켜짐" if os.path.lexists(self._halt_dir / DEFAULT_HALT_FILE_NAME) else "꺼짐"
        return f"{LIVE_HEAD} 긴급 정지: {state}"

    def _asked_path(self, request_id: str) -> Path:
        return self.folder.folder / "asked" / f"{request_id}.json"


def _not_written(why: str) -> str:
    return f"{LIVE_HEAD} 이 버튼의 답을 적지 않았어요({why}). 승인이 없으면 실제 돈의 주문은 나가지 않아요."


def _place(raw: str, name: str) -> tuple[Path | None, str | None]:
    """(폴더, 고칠 수 없는 까닭). 폴더가 있는지와 모의와 같은 곳인지는 쓸 때마다 본다."""
    if not raw:
        return None, f"{name}이 비어 있음"
    path = Path(raw)
    return (path, None) if path.is_absolute() else (None, f"{name}이 절대 경로가 아님")


def _is_same(path: Path | None, paper: Path | None) -> bool:
    """붙인 자리나 링크를 따라가도 같은 폴더인가."""
    try:
        return path is not None and paper is not None and os.path.samefile(path, paper)
    except OSError:
        return False


def _access_problem(path: Path | None) -> str | None:
    if path is None:
        return "자리를 모름"
    if not os.path.isdir(path):  # 볼 권한이 없어도 예외를 내지 않는다
        return "폴더가 없거나 볼 수 없음"
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        return "읽거나 쓸 권한이 없음"
    return None
