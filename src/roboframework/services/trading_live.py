"""실전 매매 서비스의 글, 요청의 이름과 파일, 뜨면 안 되는 설정. 구성은 있지만 켜지 않았다.

@doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
"""

import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.broker import AccountMode, OrderSide
from roboframework.market import Market
from roboframework.marketdata.files import write_private_file
from roboframework.notify.live import LIVE_HEAD, LiveOrder, _one_line, live_approval, live_not_approved
from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME, RiskSettingsError, load_settings
from roboframework.services.halt_place import is_outside
from roboframework.services.market_days import MarketCalendar, MarketCalendarError
from roboframework.services.order_preview import OrderPreview
from roboframework.services.runner import LOGGER_NAME
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalError, OrderJournal
from roboframework.trading.live_guard import ASK_DAYS_AFTER_CHANGE, NO_PERMIT, LivePermitError, PermitLevel, live_request_id

if TYPE_CHECKING:
    from roboframework.services.trading import TradingServiceSettings

__all__ = [
    "ALREADY_RAN_TEXT", "AUTO_OFF_LIVE_TEXT", "LIVE_HEAD", "LIVE_PERMIT_REFUSED", "LeaveUnknown", "LeaveWatch",
    "LivePermitDecision", "approval_text", "clean_line", "live_not_approved", "live_permit_decision",
    "live_problems", "live_request_id", "lock_refusal", "locked_listing", "locked_notice", "locked_preview_text",
    "locked_text", "service_problems", "trouble_text", "write_request",
]  # fmt: skip

_LOG = logging.getLogger(LOGGER_NAME)

LIVE_HALT_DIR_ENV = "ROBOFRAMEWORK_LIVE_HALT_DIR"
LIVE_PERMIT_REFUSED = "live_permit_refused"
AUTO_OFF_LIVE_TEXT = "자동 투자가 꺼져 있어 주문하지 않았다. 실전은 컴퓨터의 명령으로만 켠다."

# 스스로 잠긴 뒤의 회차가 `live_refused`로 끝날 때 메시지의 앞(trading/live_stop.py의 글).
LOCKED_MESSAGE = "live trading is locked"
_UNTIL_CLEAR = "까닭을 본 뒤 `live clear`를 하기 전에는 다음 날에도 주문하지 않아요."
# 끝나지 않은 회차가 주문 기록에 있으면 `live clear`가 거절된다(trading/live_commands.py).
_ADOPT_FIRST = " 끝나지 않은 회차가 남아 있어 `adopt`(계좌를 다시 받아들이기)를 먼저 해야 `live clear`가 돼요."
# 엔진이 이상을 만났지만 잠그지 못했을 때 까닭에 붙이는 말(trading/cli.py).
_NOT_LOCKED = "NOT locked"
# 앞의 회차가 시작만 남기고 죽은 뒤 다시 불러 `already_ran`으로 끝났을 때의 글. 결과가 남지 않아 무엇을 냈는지 모른다.
ALREADY_RAN_TEXT = "오늘의 회차가 앞서 시작돼 다시 주문하지 않았어요. 앞의 회차에서 주문이 나갔을 수 있어요."
_CAUSE_LIMIT = 300
_LOCKED_SINCE = re.compile(r"live trading is locked since (\S+): (.*)", re.DOTALL)
_LOCKED_UNFINISHED = re.compile(r"live trading is locked: (.+) started at (\S+) and did not finish")
# 끝나지 않은 일이 있는데 이상이 나 까닭이 바뀐 때 엔진이 그 앞에 적는 이름들.
_UNFINISHED_BEFORE = re.compile(r"\(unfinished: ([^)]*)\) ")

# 낮에 친 물러나기를 끝맺는 때(EngineLive.md 7.2). 엔진은 07:00~18:00에 묶음을 바꾸지 않는다.
LEAVE_FROM, LEAVE_UNTIL = time(18, 10), time(7, 0)
LEAVE_RETRY = timedelta(minutes=30)
# 아침에 요청이 있는지 볼 수 없으면 이만큼 고리마다 다시 본다. 승인할 틈을 남기도록 개장에 이만큼 다가가면 그친다.
LEAVE_LOOK_FOR = timedelta(minutes=10)
LEAVE_LOOK_MARGIN = timedelta(minutes=2)
# 주문 직전에는 잠깐씩만 다시 본다(모두 2초).
ORDER_LOOKS = 3
ORDER_LOOK_WAIT = 1.0


def locked_text(
    stopped: object, message: object, *, is_locked: bool = True, trading_dir: Path | None = None
) -> str | None:
    """실전이 이번에 스스로 잠갔거나(stopped) 이미 잠겨 거절했을(message) 때의 글. 둘 다 아니면 None이다.

    까닭은 계좌번호와 키 꼴을 가린 뒤 자른다. `is_locked`가 거짓이거나 까닭이 잠그지 못했다고 하면 잠겼다고 하지 않는다.
    계좌 폴더를 주면 `live clear` 앞에 `adopt`가 필요한지도 본다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    if isinstance(stopped, str):
        if not is_locked or _NOT_LOCKED in stopped:
            return (
                "실전에 이상이 있었는데 스스로 잠그지 못했어요. 지금 /halt를 보내 주문을 막고 까닭을 보세요.\n"
                f"까닭: {_cause(stopped)}"
            )
        return f"실전이 스스로 잠겼어요. {_until_clear(trading_dir)}\n까닭: {_cause(stopped)}"
    if not isinstance(message, str) or not message.startswith(LOCKED_MESSAGE):
        return None
    return f"실전이 스스로 잠긴 채라 주문하지 않았어요. {_until_clear(trading_dir)}\n까닭: {_locked_cause(message)}"


def trouble_text(trading_dir: Path) -> str:
    """실전의 주문 명령이나 체결 적기가 끝나지 못한 뒤의 글. 잠금 파일을 보고 잠겼는지와 할 일을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    look = "증권사 앱에서 오늘의 주문과 체결을 확인하세요."
    refusal = lock_refusal(trading_dir)
    if refusal is None:
        return f"{look} 실전은 잠기지 않았어요. 다음 거래일의 회차가 주문하기 앞에 기록과 증권사를 다시 견줘요."
    return f"실전이 잠겨 있어요. {look} {_until_clear(trading_dir)}\n까닭: {_locked_cause(refusal)}"


def lock_refusal(trading_dir: Path) -> str | None:
    """지금 실전이 스스로 잠겨 있으면 엔진의 까닭. 읽을 수 없는 것도 잠긴 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.trading.live_stop import LiveStop

    return LiveStop(AccountPaths(trading_dir)).refusal()


def locked_notice(refusal: str, trading_dir: Path | None = None) -> str:
    """잠겨 있다는 것과 까닭. 다른 글의 뒤나 저녁의 알림에 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    return f"실전이 잠겨 있어요. {_until_clear(trading_dir)}\n까닭: {_locked_cause(refusal)}"


def locked_listing(text: str) -> str:
    """잠긴 날의 주문 목록. 첫 줄 바로 아래에 나가지 않는 주문이라고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    head, line, rest = text.partition("\n")
    return f"{head}\n실전이 잠겨 있어 이 주문은 나가지 않아요. 잠기지 않았다면 냈을 주문이에요.{line}{rest}"


def locked_preview_text(day: date, refusal: str, trading_dir: Path | None = None) -> str:
    """잠긴 날 아침에 승인 글 대신 보내는 글. 승인 단추가 없으므로 할 일을 여기서 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    adopt = "`adopt`로 계좌를 다시 받아들인 뒤 " if _has_unfinished_run(trading_dir) else ""
    return (
        f"{LIVE_HEAD} {day} 실전이 잠겨 있어 오늘은 주문하지 않아요. 승인도 묻지 않아요.\n"
        f"까닭: {_locked_cause(refusal)}\n"
        f"푸는 법: 증권사 앱과 기록에서 까닭을 확인하고, 컴퓨터의 터미널에서 {adopt}`live clear --reason <까닭>`을 하세요. "
        "오늘 풀면 다음 거래일부터 다시 물어요."
    )


# 주문 명령이 까닭 앞에 붙이는 머리말. 실전의 거절은 까닭이 온전한 문장이다.
_STOPPED = re.compile(r"^stopped: (?:Live\w+: )?")


def clean_line(text: str) -> str:
    """명령의 오류 줄이나 메시지를 계좌번호와 키 꼴을 가리고 자른 한 줄로 만든다. 명령이 멈췄다는 머리말은 뗀다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    return _cause(_STOPPED.sub("", text))


def _locked_cause(message: str) -> str:
    if found := _LOCKED_UNFINISHED.fullmatch(message):
        names, risk = _runs(found[1])
        since = "부터" if "," in names else "에 시작한"
        return f"{_when(found[2])}{since} {names} 이 끝나지 않은 채 남았어요.{risk}"
    if found := _LOCKED_SINCE.fullmatch(message):
        cause = found[2]
        if left := _UNFINISHED_BEFORE.search(cause):
            names, risk = _runs(left[1])
            cause = cause[: left.start()] + cause[left.end() :]
            return f"{_when(found[1])}에 잠김, {_cause(cause)}\n끝나지 않은 채 남은 일: {names}.{risk}"
        return f"{_when(found[1])}에 잠김, {_cause(cause)}"
    return _cause(message.removeprefix(LOCKED_MESSAGE).removeprefix(": "))


def _runs(names: str) -> tuple[str, str]:
    """빈칸으로 이은 일들의 이름과, 그 가운데 주문하는 회차가 있으면 붙일 말."""
    found = names.split()
    is_only_fills = all(name.startswith("fills-") for name in found)
    return _cause(", ".join(found)), "" if is_only_fills else " 그때 주문이 나갔을 수 있어요."


def _until_clear(trading_dir: Path | None) -> str:
    return _UNTIL_CLEAR + (_ADOPT_FIRST if _has_unfinished_run(trading_dir) else "")


def _has_unfinished_run(trading_dir: Path | None) -> bool:
    """주문 기록에 끝나지 않은 회차가 있는가. 읽을 수 없으면 모르므로 말하지 않는다."""
    if trading_dir is None:
        return False
    try:
        return bool(OrderJournal(trading_dir).view().unfinished)
    except (JournalError, OSError, ValueError):
        return False


def _cause(text: str) -> str:
    line = _one_line(text) or "적지 않음"
    return line if len(line) <= _CAUSE_LIMIT else line[:_CAUSE_LIMIT] + "…"


def _when(text: str) -> str:
    try:
        at = datetime.fromisoformat(text)
        return f"{at.astimezone(Market.KR.timezone):%m-%d %H:%M}" if at.tzinfo is not None else "알 수 없는 때"
    except (ValueError, OverflowError):  # 한국 시각으로 바꾸면 달력을 넘치는 시각도 있다
        return "알 수 없는 때"


# 거절의 글에 붙이는 할 일. 고칠 사람이 읽으므로 한국어로 적는다.
_EMPTY_TODO = " -> 실전의 설정에서 그 줄을 비우세요"
_HALT_TODO = " -> 실전의 한도 파일에 `halt_file = \"halt/HALT\"`라고 적으세요"


def service_problems(settings: "TradingServiceSettings") -> list[str]:
    """실전 서비스가 켜면 안 되는 기능 가운데 켜진 것의 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    found = {
        f"ROBOFRAMEWORK_TELEGRAM_FEEDBACK is on: texts must not change live orders{_EMPTY_TODO}": settings.feedback,
        f"ROBOFRAMEWORK_SYNC_ALIAS is set: the live history is not uploaded{_EMPTY_TODO}": settings.sync_alias is not None,
        f"ROBOFRAMEWORK_BUNDLE_SETTLE is on: that is for the paper account{_EMPTY_TODO}": settings.bundle_settle,
    }
    return [problem for problem, is_on in found.items() if is_on]


def live_problems(settings: "TradingServiceSettings", environ: Mapping[str, str], now: datetime) -> list[str]:
    """실전 서비스가 뜨면 안 되는 까닭과 할 일 모두: 켜면 안 되는 기능, 모의의 자리, 실전을 보지 않는 봇, 어긋난 정지 파일.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    from roboframework.services.live_start import account_problem, store_problem, targets_problem, watch_problem

    places = (account_problem(settings.trading_dir), targets_problem(settings.targets_dir), store_problem(environ))
    problems = [*service_problems(settings), *_leave_problems(environ), *(problem for problem in places if problem)]
    halts = environ.get(LIVE_HALT_DIR_ENV, "").strip()
    if not halts:
        return [
            *problems,
            f"{LIVE_HALT_DIR_ENV} is not set, so /halt of the bot may not stop this account"
            " -> deploy/compose.trading-live.yaml로 띄우세요",
        ]
    if (problem := watch_problem(settings.telegram_dir, Path(halts), now)) is not None:
        problems.append(problem)
    try:
        watched = load_settings(settings.risk_settings).halt_file
    except RiskSettingsError:
        return [
            *problems, "the risk settings cannot be read, so the halt file is unknown -> 실전의 한도 파일을 고치세요"
        ]
    if watched != Path(halts) / DEFAULT_HALT_FILE_NAME:
        problems.append(
            f"the halt file of the risk settings is not {DEFAULT_HALT_FILE_NAME} of {LIVE_HALT_DIR_ENV}{_HALT_TODO}"
        )
    if is_outside(settings.risk_settings):
        problems.append(f"the halt file is outside the folder of the risk settings{_HALT_TODO}")
    return problems


def _leave_problems(environ: Mapping[str, str]) -> list[str]:
    from roboframework.trading.live_access import LEDGER_DIR_ENV, POINTER_DIR_ENV

    folders = {name: environ.get(name, "").strip() for name in (LEDGER_DIR_ENV, POINTER_DIR_ENV)}
    return [
        f"{name} is not a folder this service can write, so a leave asked during the day cannot be finished"
        " -> 그 폴더가 있고, 주인이 ROBOFRAMEWORK_COLLECTION_USER이고, 쓰기로 붙었는지 보세요"
        for name, folder in folders.items()
        if not (os.path.isabs(folder) and os.path.isdir(folder) and os.access(folder, os.W_OK | os.X_OK))
    ]


class LeaveUnknown(Exception):
    """물러나기의 요청이 있는지 볼 수 없다. 글은 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """


class LeaveWatch:
    """낮에 친 `live leave`의 요청을 저녁에 끝맺고, 남아 있는 아침에는 주문하지 않을 까닭을 준다. 증권사를 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """

    def __init__(
        self, environ: Mapping[str, str], clock: Callable[[], datetime], post: Callable[[str], bool], trading_dir: Path
    ) -> None:
        self._environ, self._clock, self._post = environ, clock, post
        self._next: datetime | None = None
        self._unseen_since: datetime | None = None
        # 끝맺기를 시작했고 아직 끝을 알리지 않음(is_open), 끝맺지 못한다고 알린 밤들(told). 다시 켜도 이어 간다.
        self._file = AccountPaths(trading_dir).folder / "service" / "leave.json"
        self._note = _read_note(self._file)

    def has_request(self) -> bool:
        """장부의 폴더에 요청이 있는가. 볼 수 없으면 LeaveUnknown이다."""
        from roboframework.trading.live_change import LEAVE_REQUEST_FILE, NotChanged, ledger_folder

        try:
            os.lstat(ledger_folder(self._environ) / LEAVE_REQUEST_FILE)
        except FileNotFoundError:
            return False
        except NotChanged as error:
            raise LeaveUnknown(_clean_names(str(error))) from None
        except OSError as error:
            raise LeaveUnknown(f"실전 장부의 폴더를 볼 수 없다({type(error).__name__})") from None
        return True

    def asking_refusal(self, day: date, expires_at: datetime) -> str | None:
        """승인을 묻기 앞에 본다. 주문하지 않을 날이면 그 글이다. 볼 수 없지만 더 볼 틈이 있으면 LeaveUnknown이고, 다음 고리에
        다시 부른다."""
        try:
            is_asked = self.has_request()
        except LeaveUnknown as error:
            now = self._clock()
            self._unseen_since = self._unseen_since or now
            if now < min(self._unseen_since + LEAVE_LOOK_FOR, expires_at - LEAVE_LOOK_MARGIN):
                raise
            self._unseen_since = None  # 다음 거래일에는 처음부터 다시 본다
            return self._unknown_text(day, error)
        self._unseen_since = None
        return self._asked_text(day) if is_asked else None

    def order_refusal(self, day: date, wait: Callable[[float], object]) -> str | None:
        """주문 직전에 본다. 주문하지 않을 까닭의 글이거나 None이다. 볼 수 없으면 잠깐씩만 다시 본다."""
        for look in range(1, ORDER_LOOKS + 1):
            try:
                return self._asked_text(day) if self.has_request() else None
            except LeaveUnknown as error:
                unknown = self._unknown_text(day, error)
            if look < ORDER_LOOKS:
                wait(ORDER_LOOK_WAIT)
        return unknown

    def _unknown_text(self, day: date, error: LeaveUnknown) -> str:
        return (
            f"[매매] {day} 물러나기(`live leave`)의 요청이 있는지 볼 수 없어 오늘은 주문하지 않아요.\n까닭: {error}\n"
            "할 일: 실전 장부의 폴더가 붙어 있고 읽히는지 보세요. 다음 거래일 아침에 다시 봐요."
        )

    def _asked_text(self, day: date) -> str:
        head = f"[매매] {day} 낮에 친 물러나기(`live leave`)가 끝나지 않아 오늘은 주문하지 않아요. "
        if self._is_cash():
            return (
                f"{head}실전의 묶음은 이미 현금이고 요청 파일만 남았어요.\n"
                "할 일: 장부의 폴더에서 `leave.request.json`을 지우세요. 그러면 다음 거래일 아침에 파는 주문을 보이고 물어요. "
                "쓸 수 있는 허가가 없으면 팔지 않아요."
            )
        return (
            f"{head}앞의 묶음으로 사지 않으려고 막았어요.\n"
            "할 일: 오늘 18:10에 저절로 다시 끝맺어요. 되지 않으면 18:00 뒤에 컴퓨터의 터미널에서 `live leave`를 다시 치세요. "
            "요청 파일만 지워서는 물러나기가 취소되지 않아요."
        )

    def tick(self) -> None:
        """저녁과 밤이면 요청을 끝맺는다. 하지 못하면 그 밤에 한 번 알리고 30분마다 다시 한다. 끝난 것은 보낼 때까지 알린다."""
        now = self._clock()
        if self._next is not None and now < self._next:
            return
        self._next = None
        try:
            is_asked = self.has_request()
        except LeaveUnknown as error:
            # 이 폴더가 없으면 서비스가 뜨지 않으므로(live_problems) 도중에 사라진 때다. 아침에는 주문하지 않는다.
            self._next = now + LEAVE_RETRY
            _LOG.error("cannot look for a leave request: %s", error)
            return
        if not is_asked:
            if self._note["is_open"]:
                self._tell_done(now)
            return
        if LEAVE_UNTIL <= now.astimezone(Market.KR.timezone).time() < LEAVE_FROM:
            return
        if not self._note["is_open"]:
            # 끝맺은 뒤 알리기 전에 죽어도 다시 켠 서비스가 알리도록 먼저 적는다.
            self._keep(is_open=True)
        from roboframework.trading.live_change import LeaveRequestLeft, NotChanged, finish_leave

        try:
            if finish_leave(self._environ, self._clock):
                self._tell_done(now)
        except Exception as error:  # noqa: BLE001 - 무엇이 틀렸든 알리고 다음에 다시 한다
            self._next = now + LEAVE_RETRY
            _LOG.error("cannot finish the leave: %s", type(error).__name__)
            why = str(error) if isinstance(error, NotChanged) else f"{type(error).__name__}: {error}"
            self._tell_failure(why, now, is_only_file=isinstance(error, LeaveRequestLeft))

    def _tell_done(self, now: datetime) -> None:
        """요청이 없어졌다. 장부가 현금이면 끝맺었다고 알린다. 사람이 요청을 지웠으면 말하지 않는다."""
        is_cash = self._is_cash()
        if is_cash is None:
            self._next = now + LEAVE_RETRY
            return
        text = (
            "[매매] 낮에 친 물러나기(`live leave`)를 끝맺었어요. 실전의 묶음은 이제 현금이라 새로 사지 않아요.\n"
            "다음 거래일 아침에 파는 주문을 보이고 물어요. 승인하면 팔아요. 쓸 수 있는 허가가 없으면 팔지 않아요. "
            "컴퓨터에서 `live leave`를 다시 치면 허가부터 이어서 해요."
        )
        if not is_cash or self._post(text):
            self._keep(is_open=False)

    def _tell_failure(self, why: str, now: datetime, *, is_only_file: bool) -> None:
        """그 밤에 한 번 알린다. is_only_file은 현금으로 바꿨고 요청 파일만 남았다는 것이다."""
        night = f"{(now.astimezone(Market.KR.timezone) - timedelta(hours=12)).date()}{' file' if is_only_file else ''}"
        if night in self._note["told"]:
            return
        cause = f"까닭: {_clean_names(why)}\n"
        if is_only_file:
            text = (
                "[매매] 낮에 친 물러나기(`live leave`)로 실전의 묶음은 현금이 됐는데 요청 파일을 지우지 못했어요.\n"
                f"{cause}파일이 남아 있는 동안에는 아침에 묻지도 팔지도 않아요. 장부의 폴더에서 `leave.request.json`을 지우세요."
            )
        else:
            text = (
                "[매매] 낮에 친 물러나기(`live leave`)를 아직 끝맺지 못했어요. 07:00까지 30분마다 다시 해요.\n"
                f"{cause}그때까지 되지 않으면 다음 거래일에는 주문하지 않아요. 앞의 묶음으로 사지도, 가진 것을 팔지도 않아요. "
                "컴퓨터의 터미널에서 `live leave`를 다시 치세요."
            )
        if self._post(text):
            self._keep(told=[*self._note["told"], night][-4:])

    def _is_cash(self) -> bool | None:
        """장부의 지금 묶음이 현금인가. 장부를 모르면 None이다."""
        from roboframework.trading.live_change import NotChanged, ledger_folder
        from roboframework.trading.live_ledger import LiveLedgerError, read_ledger

        try:
            current = read_ledger(ledger_folder(self._environ)).current
        except (LiveLedgerError, NotChanged, OSError, RecursionError):
            return None
        return current is not None and current.bundle is None

    def _keep(self, **changes: Any) -> None:
        self._note = {**self._note, **changes}
        try:
            self._file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private_file(self._file, json.dumps(self._note) + "\n")
        except OSError as error:  # 켜져 있는 동안은 기억한다
            _LOG.error("cannot note the leave: %s", type(error).__name__)


def _read_note(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return {"is_open": found["is_open"] is True, "told": [str(night) for night in found["told"]]}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):  # 깨진 파일이 서비스를 막지 않는다
        return {"is_open": False, "told": []}


def _clean_names(text: str) -> str:
    # 환경 변수의 이름은 길어서 키로 보고 가린다. 앞머리를 떼어 어느 것인지 남긴다.
    return clean_line(text.replace("ROBOFRAMEWORK_", ""))


def approval_text(
    preview: OrderPreview, names: Mapping[str, str], day: date, expires_at: datetime, *, changed_day: int | None = None
) -> str:
    """실전의 승인 글. 위험 관리가 받아들인 주문만 적는다. 다 적을 수 없으면 ValueError다.

    `changed_day`는 묶음이 바뀐 뒤 몇째 거래일인지다. 넷째 날부터는 글에 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    orders = [
        LiveOrder(
            name=names.get(order.symbol, order.symbol),
            side=OrderSide(order.side),
            quantity=order.quantity,
            amount=order.amount,
        )
        for order in preview.orders
        if order.approved
    ]
    shown = changed_day if changed_day is not None and 1 <= changed_day <= ASK_DAYS_AFTER_CHANGE else None
    cash = getattr(preview, "cash_warning", None)
    warnings = (cash,) if cash is not None else ()
    return live_approval(day, expires_at, orders, changed_day=shown, warnings=warnings)


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePermitDecision:
    """실전 서비스가 오늘 허가와 장부를 보고 정한 승인 필요 여부와 거절 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """

    approval_needed: bool
    refusal: str | None = None
    changed_day: int | None = None


def live_permit_decision(
    environ: Mapping[str, str], now: datetime, day: date, calendar: MarketCalendar
) -> LivePermitDecision:
    """허가 파일과 실전 장부의 지금 묶음 첫날로 승인 필요 여부와 거절 까닭을 정한다.

    `ROBOFRAMEWORK_LIVE_PERMIT_DIR`가 비어 있으면(허가 폴더 없는 시험) 매일 묻는 안전 기본값만 돌려준다.
    `run`은 바뀐 뒤 세 거래일까지 묻고 넷째 거래일부터 묻지 않는다. `sell`은 묻지 않는다.
    알 수 없으면 묻는 쪽으로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.trading.live_access import LEDGER_DIR_ENV
    from roboframework.trading.live_ledger import LiveLedgerError, read_ledger
    from roboframework.trading.live_permit import PERMIT_DIR_ENV, permit_folder, read_permit

    if not environ.get(PERMIT_DIR_ENV, "").strip():
        return LivePermitDecision(approval_needed=True)
    try:
        permit = read_permit(permit_folder(environ), now=now).permit
    except LivePermitError as error:
        return LivePermitDecision(approval_needed=True, refusal=f"{NO_PERMIT}. 까닭: {error}")
    if day > permit.until:
        return LivePermitDecision(
            approval_needed=True,
            refusal=f"실전 허가의 기간이 {permit.until}에 끝나 멈췄어요. 이어 가려면 컴퓨터의 터미널에서 `live permit`으로 다시 만드세요",
        )
    if day < permit.first:
        return LivePermitDecision(
            approval_needed=True,
            refusal=f"실전 허가는 {permit.first}부터라 멈췄어요. 그날까지 기다리거나 `live permit`으로 다시 만드세요",
        )
    if permit.level is PermitLevel.SELL:
        return LivePermitDecision(approval_needed=False)
    if permit.level is not PermitLevel.RUN:
        return LivePermitDecision(approval_needed=True)
    ledger_dir = environ.get(LEDGER_DIR_ENV, "").strip()
    if not ledger_dir:
        return LivePermitDecision(approval_needed=True)
    try:
        current = read_ledger(Path(ledger_dir)).current
        if current is None or current.first_day > day:
            return LivePermitDecision(approval_needed=True)
        count = 0
        cursor = day
        while cursor >= current.first_day:
            if calendar.is_trading_day(cursor):
                count += 1
                if count > ASK_DAYS_AFTER_CHANGE:
                    return LivePermitDecision(approval_needed=False)
            cursor -= timedelta(days=1)
        return LivePermitDecision(approval_needed=True, changed_day=count)
    except (LiveLedgerError, MarketCalendarError, OSError, ValueError, RecursionError):
        return LivePermitDecision(approval_needed=True)


def write_request(
    trading_dir: Path, request_id: str, *, day: date, targets_sha256: str, asked_at: datetime, expires_at: datetime
) -> None:
    """주문 명령이 답과 함께 볼 요청 파일을 묻기 앞에 쓴다. 쓰지 못하면 OSError다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    path = AccountPaths(trading_dir).live_request_file(request_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = {
        "format": "roboframework.live-request",
        "format_version": 1,
        "request_id": request_id,
        "account": AccountMode.LIVE.value,
        "day": day.isoformat(),
        "targets_sha256": targets_sha256,
        "asked_at": asked_at.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    write_private_file(path, json.dumps(content, ensure_ascii=False, sort_keys=True) + "\n")
