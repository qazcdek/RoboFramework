"""매매 서비스: 거래일 아침에 목표 서비스가 만든 목표를 받아, 처음 며칠은 승인을 받고, 모의투자 계좌로 하루 한 회 주문한다.

목표는 목표 서비스의 결과 파일로 받고, 주문은 주문 명령을 새 프로세스로 부르기만 한다. 알림과 확인 요청은 텔레그램 폴더에 둔다.

@doc: knowledge/semantic/design/Deploy.md#13-매매-서비스
"""

import errno
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import Market, require_aware
from roboframework.services.asked_targets import AskedTargets, AskedTargetsError, is_writable
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.order_preview import (
    OrderPreview,
    PreviewError,
    goes_on,
    is_put_off,
    limit_text,
    list_summary_message,
    loss_notes,
    order_list_messages,
    read_names,
    read_preview,
    read_previous_day,
    reason_names,
    summary_message,
    target_method,
    unsplittable_text,
)
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.session_check import (
    BEFORE_SYNC,
    MORNING,
    STOPPED,
    SessionCheck,
    morning_due,
)
from roboframework.services.session_check import HUMAN as SESSION_HUMAN
from roboframework.services.targets import (
    ACCOUNT_ENV,
    LIVE,
    NO_POLICY,
    PAPER,
    TARGETS_DIR_ENV,
    WAITED_FOR,
    WAITING,
    another_account,
    chosen_account,
    existing_path,
    read_result,
)
from roboframework.services.telegram_folder import (
    TELEGRAM_DIR_ENV,
    AutoRequest,
    AutoRequestError,
    TelegramFolder,
    sync_folder,
)
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import AutoSwitchError, read_auto_switch, set_auto_switch
from roboframework.trading.journal import JournalError, OrderJournal
from roboframework.trading.paper_holdings import PAPER_HOLDINGS_DIR_ENV, paper_holdings_path
from roboframework.trading.split import parent_order_id

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
RISK_SETTINGS_ENV = "ROBOFRAMEWORK_RISK_SETTINGS"
APPROVAL_DAYS_ENV = "ROBOFRAMEWORK_APPROVAL_DAYS"
DEFAULT_APPROVAL_DAYS = 3

TARGETS_TIME = time(7, 30)
# 목표 서비스가 새 종가를 기다린다고 알린 것(상태 파일의 notices, 13.3).
WAITING_NOTICE = "waiting_close"
CONFIRM_TIME = time(8, 0)
# 승인 만료는 개장 시각(보통 09:00), 주문은 개장 1분 뒤다. 늦게 여는 날은 휴장일 파일이 개장 시각을 준다.
ORDER_DELAY = timedelta(minutes=1)
# 개장 뒤 이만큼 지나면 그날은 더 하지 않는다. 장중에 늦게 낸 주문이 아침의 목표와 멀어지지 않게 한다.
DEADLINE_AFTER_OPEN = timedelta(minutes=30)
ORDER_TIMEOUT = 600.0
CHECK_INTERVAL = timedelta(seconds=30)
DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
SYNC_ALIAS_ENV = "ROBOFRAMEWORK_SYNC_ALIAS"
# 승인한 사본(13.3)이 생기기 전의 판이 쓴 상태 파일.
OLD_STATE_REASON = "목표의 사본이 없는 옛 상태 파일"
# 장 마감 뒤 체결 적기와 투자 이력 올리기(13.8).
AFTER_CLOSE_DELAY = timedelta(hours=7)
_EARLY_FILLS_END = time(15, 30)
_EARLY_FILLS_DELAY = timedelta(minutes=30)
_EARLY_FILLS_TIMEOUT = 20.0
AFTER_CLOSE_RETRY = timedelta(minutes=30)
AFTER_CLOSE_ATTEMPTS = 4
AFTER_CLOSE_END = time(22, 0)
FILLS_TIMEOUT = 120.0
_PAPER_HOLDINGS_TIMEOUT = 20.0
SYNC_TIMEOUT = 300.0
SIGN_IN_HINT = "run sign-in first"
SIGN_IN_COMMAND = (
    "docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml "
    "run --rm --entrypoint python trading -m roboframework.trading sign-in --email <회원 이메일>"
)
# 계좌 폴더의 주문 기록(EngineTrading.md 8절). 머리말의 계좌 종류를 마지막 adopted 줄에서 읽는다.
JOURNAL_FILE_NAME = "journal.jsonl"
PAPER_TAG = "[모의매매]"
LIVE_TAG = "[매매]"
UNKNOWN_TAG = "[매매: 계좌 종류 모름]"
_TAGS = {"paper": PAPER_TAG, "live": LIVE_TAG}
_DRY_RUN_OK = (0, 3)
PAPER_UNPAID = "paper_unpaid"
# 실전 주문 명령의 설명에서 바뀌는 것은 회차 이름과 장부의 줄 번호뿐이다.
_EXPLAIN_RUN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}-daily"
_EXPLAIN_NEXT = r"그다음 컴퓨터의 터미널에서 `python -m roboframework\.trading status`를 보고 "
_EXPLAIN_FORMATS = {
    "interrupted (dry run), exit code 1": re.compile(
        rf"앞의 회차\((?P<runs>앞의 회차|{_EXPLAIN_RUN}(?:, {_EXPLAIN_RUN})*)\)가 도중에 멈춰 끝나지 않았어요\. "
        rf"그때 주문이 나갔을 수 있으니 증권사 앱에서 주문과 체결을 확인하세요\. {_EXPLAIN_NEXT}"
        r"`adopt`로 계좌를 다시 받아들이세요\."
    ),
    "journal_error (dry run), exit code 1": re.compile(
        r"주문 기록의 (?:[0-9]+번째 줄이 깨졌어요|읽을 수 없거나 마지막 줄이 끊겼어요)\. "
        rf"고치거나 지우지 말고 먼저 사본을 남기세요\. {_EXPLAIN_NEXT}까닭을 확인하세요\."
    ),
}
# 자동 투자 스위치(13.10). 주문 명령의 종료 코드 4(EngineTrading.md 9.5의 EXIT_AUTO_OFF)로 안다.
AUTO_OFF_EXIT = 4
AUTO_OFF = "auto_off"
# 자동 투자 꺼짐을 알린 날(상태 파일의 notices). 끈 첫날과 그 뒤 이만큼마다 한 번 알린다.
AUTO_OFF_TOLD = "auto_off_told"
AUTO_OFF_REPEAT = timedelta(days=7)
# 받은 끄기를 개장 30분 뒤까지 스위치에 쓰지 못해 건너뛴 날(상태 파일의 order.detail).
AUTO_OFF_UNWRITTEN = "auto_off_unwritten"
# 자동 투자 요청 파일을 가져오지 못해 막힘(끄기를 받았는지 모름, 13.10).
AUTO_REQUEST_UNREADABLE = "auto_request_unreadable"
AUTO_REQUEST_UNREADABLE_TEXT = "자동 투자 요청을 읽지 못해"
AUTO_OFF_TEXT = "자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다."
# 목록 날의 꺼짐 알림에 더하는 줄(13.5.2). 그날을 끝냈으므로 다시 켜도 진짜 회차를 부르지 않는다.
AUTO_OFF_LIST_DAY_TEXT = "오늘은 다시 켜도 주문하지 않아요."
# 이보다 오래된 텔레그램 켜기는 적용하지 않는다(서비스나 봇이 꺼져 있던 동안의 것). 끄기는 늦어도 적용한다.
AUTO_REQUEST_LIMIT = timedelta(minutes=10)
# 이보다 더 미래 시각의 켜기는 거른다(시계가 조금 어긋나는 것만 받아 준다).
AUTO_REQUEST_SKEW = timedelta(minutes=1)
_BY_TEXT = {"app": "앱", "telegram": "텔레그램", "command": "명령"}
# 아침 목록(13.5.2). 승인이 필요 없는 거래일에 버튼 없이 보내고 그대로 주문한다.
ORDER_LIST = "order_list"
LIST_FAILED = "list_failed"
LIST_NOT_SENT_TEXT = "아침 목록을 보내지 못한 채 주문했어요."
# 낸 주문이 없는 날의 첫 줄(13.5.2).
LIST_NOT_SENT_NO_ORDER_TEXT = "아침 목록을 보내지 못했어요."
# 목표가 바뀌어 다시 묻거나 목록을 다시 보낼 때 그 앞에 보내는 글(13.5.3).
# @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
REMADE_ASK_TEXT = "오늘의 목표가 바뀌었다. 앞서 보낸 승인 요청과 거기에 한 답은 쓰지 않는다. 아래의 새 요청에 다시 답해야 주문한다."
# @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
REMADE_LIST_TEXT = "오늘의 목표가 바뀌었다. 앞서 보낸 주문 목록과 답은 쓰지 않는다. 아래의 새 목록을 본다."
# 목록 날의 시험 회차 시간 한도(초). 개장까지 남은 시간이 더 짧으면 그것을 쓴다(13.5.2).
LIST_DRY_RUN_TIMEOUT = 300.0
LIST_TOO_LATE = "too late"
LIST_TOO_LATE_TO_SEND = "too late to send"
LIST_DRY_RUN_STALLED = "시험 회차가 시간 한도 안에 끝나지 않음"
# 결과 알림에 적는 늦음의 까닭.
_LIST_DETAIL_TEXT = {LIST_TOO_LATE: "개장이 지나 만들지 않음", LIST_TOO_LATE_TO_SEND: "개장이 지나 보내지 않음"}
# 피드백 반영(13.11)의 켜는 설정. 봇과 같은 변수다(14.1).
FEEDBACK_ENV = "ROBOFRAMEWORK_TELEGRAM_FEEDBACK"
# 끈 판이 켠 판의 날을 만났을 때의 order.detail(13.11.4).
FEEDBACK_SWITCHED_OFF = "feedback_switched_off"
# 켜거나 끈 판이 다른 판의 `started`를 만나 다시 부르지 않았고, 주문이 나갔는지 모르는 날(13.11.4).
# @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
ORDER_UNCONFIRMED = "order_unconfirmed"
# 상태 파일의 requests[](13.4). 피드백을 켰을 때만 적는다.
REQUEST_STATUSES = ("queued", "put", "discarded")
REQUEST_KINDS = ("revision", "confirm_original")
# 해석 없이 넣은 원래 안 확인의 까닭(13.11.2).
REQUEST_REASONS = ("not_read", "no_service")
# 앞서 보인 목표와 다른 목표를 다시 보여 주지 못해 주문하지 않은 날의 order.detail(13.5.3).
# @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
TARGETS_REMADE = "targets_remade"
# 보일 목표의 기록을 쓰지 못해 묻지 못한 날의 confirmation.detail(13.5.3).
# @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
ASKED_UNWRITTEN = "asked targets unwritten"
# 그날을 끝낸다는 것을 상태 파일에 적지 못했고 아직 이어 갈 시간이 있을 때 알림에 붙이는 글(13.5.3).
# @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
RESTART_TEXT = "상태를 적지 못했으므로 서비스를 다시 띄우면 이어 간다."
# 하루 손실로 막힌 날의 회차가 돈 뒤. 그 회차가 평가액을 적어 다음 거래일의 기준이 된다(EngineTrading.md 5.1).
_FREED_AFTER_RUN = "오늘의 평가액을 적었으므로 더 잃지 않으면 다음 거래일에 풀린다."
WRONG_ACCOUNT = "wrong_account"
# 주문 명령의 회차 상태 wrong_account(EngineTrading.md 8.1)의 글.
# @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
WRONG_ACCOUNT_TEXT = "목표, 주문 기록, 증권사 연결 가운데 정한 계좌의 것이 아닌 것이 있어 주문하지 않고 멈췄다"
# 주문 명령의 회차 상태 live_refused(EngineTrading.md 8.2)의 글. 주문을 내는 도중에 걸릴 수도 있다.
LIVE_REFUSED = "live_refused"
# 앞의 회차가 시작만 남긴 뒤 다시 부른 회차의 상태(EngineTrading.md 9.5). 종료 코드는 0이다.
ALREADY_RAN = "already_ran"
# 실전이 스스로 잠긴 날의 확인 단계를 끝낸 까닭(13.15).
LIVE_LOCKED = "live trading is locked"
# 실전의 저녁 글을 보낸 날(상태 파일의 notices, 13.15).
EVENING_TOLD = "evening_told"
# 실전의 물러나기가 끝나지 않아 주문하지 않은 날의 까닭(13.15).
LEAVE_PENDING = "leave_pending"
# @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
LIVE_REFUSED_TEXT = "실전에서만 보는 검사(허가, 승인, 거래일, 시각 따위)에 걸려 더는 주문하지 않고 멈췄다"
# 체결 적기가 틀린 계좌라고 멈춘 때의 표준 오류 마지막 줄의 앞(trading/fills.py, trading/journal.py의 글)과 알림의 글.
_WRONG_FILLS = ("stopped: refusing to read fills of a ", "stopped: the journal belongs to ")
_WRONG_FILLS_TEXT = "주문 기록이나 증권사 연결이 정한 계좌의 것이 아니다"
_APPROVALS = (None, "approved", "rejected", "expired", "skipped")
_FEEDBACK_REQUEST_ID = re.compile(r"(?:trade|list)-([0-9]{4}-[0-9]{2}-[0-9]{2})-([rc])[1-9][0-9]{0,2}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True, kw_only=True)
class TradingServiceSettings:
    """매매 서비스의 설정.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """

    trading_dir: Path
    targets_dir: Path
    risk_settings: Path
    telegram_dir: Path
    holidays_file: Path
    approval_days: int = DEFAULT_APPROVAL_DAYS
    # 승인 요청의 종목 이름만 읽는다. 없거나 틀리면 코드만 적는다(13.5.1).
    data_dir: Path | None = None
    # 투자 이력을 올릴 계좌 별칭. 없으면 올리기를 끈다(13.8).
    sync_alias: str | None = None
    # 피드백 반영(13.11). 끄면(기본) 이 기능 전과 같다.
    feedback: bool = False
    # 지난달의 묶음 굳히기(13.13). 끄면(기본) 이 기능 전과 같다.
    bundle_settle: bool = False
    # 굳히기 앞에 있는지 볼 기록의 폴더들(bundle_settle의 RecordFolders). 켰을 때만 있다.
    bundle_records: Any = None
    # 계좌의 이름. None이면 모의로 본다(13.7.6). 실전은 from_env가 뜨면 안 되는 까닭을 모두 본다(13.15.1).
    account: str | None = None
    paper_holdings_file: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TradingServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#131-설정
        """
        settings = cls(
            trading_dir=existing_path(environ, TRADING_DIR_ENV, folder=True),
            targets_dir=existing_path(environ, TARGETS_DIR_ENV, folder=True),
            risk_settings=existing_path(environ, RISK_SETTINGS_ENV, folder=False),
            telegram_dir=existing_path(environ, TELEGRAM_DIR_ENV, folder=True),
            holidays_file=existing_path(environ, HOLIDAYS_ENV, folder=False),
            approval_days=_approval_days(environ),
            data_dir=_data_dir(environ),
            sync_alias=environ.get(SYNC_ALIAS_ENV, "").strip() or None,
            feedback=_feedback(environ),
            bundle_settle=(settles := _bundle_settle(environ)),
            bundle_records=_bundle_records(environ) if settles else None,
            account=chosen_account(environ),
            paper_holdings_file=paper_holdings_path(environ),
        )
        if settings.account == LIVE:
            if settings.paper_holdings_file is not None:
                raise ValueError(f"{PAPER_HOLDINGS_DIR_ENV} is only for the paper account")
            from roboframework.services.trading_live import live_problems

            if problems := live_problems(settings, environ, datetime.now(UTC)):
                raise ValueError("; ".join(problems))
        elif os.path.lexists(marker := AccountPaths(settings.trading_dir).account_file):
            # 실전 계좌 폴더에만 있는 파일이다. 모의가 그 폴더에 그날의 상태를 적으면 실전의 그날을 건너뛸 수 있다.
            raise ValueError(f"{TRADING_DIR_ENV} has {marker.name}, so it is the folder of a live account, not of {PAPER}")
        return settings


def _feedback(environ: Mapping[str, str]) -> bool:
    """켜는 설정(13.1). 비었으면 피드백 모듈을 가져오지도 않고 끈다."""
    if not environ.get(FEEDBACK_ENV, "").strip():
        return False
    from roboframework.services.telegram_feedback import feedback_enabled

    return feedback_enabled(environ)


def _bundle_settle(environ: Mapping[str, str]) -> bool:
    """켜는 설정(13.1). 비었으면 그 모듈을 가져오지도 않고 끈다."""
    if not environ.get("ROBOFRAMEWORK_BUNDLE_SETTLE", "").strip():
        return False
    from roboframework.services.bundle_settle import settle_enabled

    return settle_enabled(environ)


def _bundle_records(environ: Mapping[str, str]) -> Any:
    from roboframework.services.bundle_settle import RecordFolders

    return RecordFolders.from_env(environ)


def _data_dir(environ: Mapping[str, str]) -> Path | None:
    raw = environ.get(DATA_DIR_ENV, "").strip()
    try:
        return Path(raw).expanduser() if raw else None
    except RuntimeError:
        return None


def _approval_days(environ: Mapping[str, str]) -> int:
    raw = environ.get(APPROVAL_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_APPROVAL_DAYS
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        raise ValueError(f"{APPROVAL_DAYS_ENV}={raw!r} must be a whole number of days, 0 or more")
    return value


class TradingStateError(Exception):
    """상태 파일이 깨졌다. 덮어쓰지 않고 그날은 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class TradingDayState:
    """거래일 하루의 진행. 단계마다 상태 파일에 적는다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """

    day: date
    targets: dict[str, Any] | None = None
    approval_needed: bool | None = None
    confirmation: dict[str, Any] | None = None
    approval: str | None = None
    order: dict[str, Any] | None = None
    notices: tuple[str, ...] = field(default=())
    after_close: dict[str, Any] | None = None
    # 피드백의 버튼 메시지들(13.4, 13.11). 비었으면 파일에 적지 않는다.
    requests: tuple[dict[str, Any], ...] = field(default=())
    # 계좌의 이름. 이름을 정한 서비스만 적고, None이면 파일에 적지 않으며 모의의 것이다(13.4).
    account: str | None = None

    @property
    def request_id(self) -> str:
        digest = (self.targets or {}).get("sha256")
        if self.account == LIVE and isinstance(digest, str):
            from roboframework.services.trading_live import live_request_id

            return live_request_id(self.day, digest)
        return f"trade-{self.day.isoformat()}"

    @property
    def list_id(self) -> str:
        """아침 목록의 요청 이름(13.5.2)."""
        return f"list-{self.day.isoformat()}"

    @property
    def asked_id(self) -> str | None:
        """보낸 승인 요청이나 아침 목록의 이름. 목표가 바뀌어 다시 물었으면 새 이름이다(13.5.3). 보내지 않았으면 None이다."""
        name = (self.confirmation or {}).get("request_id")
        return name if isinstance(name, str) else None

    @property
    def is_asked_again(self) -> bool:
        """목표가 바뀌어 새 이름으로 다시 물은 날인지(13.5.3)."""
        return self.asked_id not in (None, self.request_id, self.list_id)

    @property
    def needs_approval(self) -> bool:
        """승인이 필요한 날인지. 모르면(`null`, 읽을 수 없음) 필요한 날로 본다(13.4)."""
        return self.approval_needed is not False

    @property
    def auto_off(self) -> bool:
        """자동 투자가 꺼져 있어 그날 주문하지 않았는지(그날을 끝낸 까닭, 13.10)."""
        return (self.order or {}).get("detail") == AUTO_OFF

    @property
    def is_over(self) -> bool:
        """그날 할 일이 더 없는지."""
        stopped = (self.targets or {}).get("status") == "failed"
        stopped = stopped or (self.confirmation or {}).get("status") == "failed"
        return stopped or (self.order or {}).get("status") in ("done", "skipped")

    def to_json(self) -> str:
        data = asdict(self)
        data["day"] = self.day.isoformat()
        data["notices"] = list(self.notices)
        if self.requests:
            data["requests"] = [dict(item) for item in self.requests]
        else:
            del data["requests"]  # 끈 판과 바이트까지 같게(13.4)
        if self.account is None:
            del data["account"]  # 계좌의 이름을 정하지 않은 판과 바이트까지 같게(13.4)
        return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "TradingDayState":
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("state must be an object")
        for name in ("targets", "confirmation", "order", "after_close"):
            if data.get(name) is not None and not isinstance(data[name], dict):
                raise ValueError(f"{name} must be an object")
        if data.get("approval") not in _APPROVALS:
            raise ValueError("approval is unknown")
        needed = data.get("approval_needed")
        if not isinstance(needed, bool):
            needed = None  # 읽을 수 없으면 승인이 필요한 날로 본다(13.4)
        notices = data.get("notices", [])
        if not isinstance(notices, list) or not all(isinstance(item, str) for item in notices):
            raise ValueError("notices must be a list of names")
        day = date.fromisoformat(data["day"])
        account = data.get("account")
        if account not in (None, PAPER, LIVE) or ("account" in data and account is None):
            raise ValueError("account is unknown")
        return cls(
            account=account,
            day=day,
            targets=data.get("targets"),
            approval_needed=needed,
            confirmation=data.get("confirmation"),
            approval=data.get("approval"),
            order=data.get("order"),
            notices=tuple(notices),
            after_close=data.get("after_close"),
            requests=_requests(data.get("requests", []), day),
        )


def _requests(raw: object, day: date) -> tuple[dict[str, Any], ...]:
    """상태 파일의 requests[]를 본다(13.4): 그날의 `-r`·`-c` 이름, 겹치지 않음, 상태, 바뀐 안만 해시. 틀리면 ValueError."""
    if not isinstance(raw, list):
        raise ValueError("requests must be a list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or item.get("status") not in REQUEST_STATUSES:
            raise ValueError("bad request entry")
        request_id = item.get("request_id")
        matched = _FEEDBACK_REQUEST_ID.fullmatch(request_id) if isinstance(request_id, str) else None
        if matched is None or matched.group(1) != day.isoformat() or request_id in seen:
            raise ValueError("request must be a -r or -c of the day, once")
        seen.add(request_id)
        kind = "revision" if matched.group(2) == "r" else "confirm_original"
        if item.get("kind", kind) != kind:
            raise ValueError("request kind does not match its name")
        sha = item.get("adjust_sha256")
        if (kind == "revision") != isinstance(sha, str) or (sha is not None and not _SHA256.fullmatch(sha)):
            raise ValueError("adjust_sha256 goes with a revision only")
        entry: dict[str, Any] = {"request_id": request_id, "kind": kind, "status": item["status"]}
        if sha is not None:
            entry["adjust_sha256"] = sha
        seq = item.get("seq")
        if seq is not None:
            if isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= 999:
                raise ValueError("seq must be a whole number from 1 to 999")
            entry["seq"] = seq
        reason = item.get("reason")
        if reason is not None:
            if reason not in REQUEST_REASONS or kind != "confirm_original":
                raise ValueError("reason goes with a confirm_original without a result only")
            entry["reason"] = reason
        out.append(entry)
    return tuple(out)


class TradingDays:
    """`<계좌 폴더>/service/days/<날짜>.json`의 상태 파일들.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """

    def __init__(self, trading_dir: Path, account: str | None = None) -> None:
        self._folder = Path(trading_dir) / "service" / "days"
        self._account = account

    def path(self, day: date) -> Path:
        return self._folder / f"{day.isoformat()}.json"

    def read(self, day: date) -> TradingDayState:
        """그날 상태. 없으면 빈 상태이고, 깨졌으면 TradingStateError다."""
        path = self.path(day)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return TradingDayState(day=day, account=self._account)
        except (OSError, UnicodeDecodeError) as error:
            raise TradingStateError(f"cannot read {path}: {type(error).__name__}") from None
        try:
            state = TradingDayState.from_json(text)
        except (ValueError, KeyError, TypeError) as error:
            raise TradingStateError(f"{path} is broken: {error}") from None
        if state.day != day:
            raise TradingStateError(f"{path} is for {state.day}")
        if (state.account or PAPER) != (self._account or PAPER):
            raise TradingStateError(f"{path} is of the {state.account or PAPER} account, not {self._account or PAPER}")
        # 이름을 정한 서비스가 옛 파일을 이어 쓰면 그때부터 이름을 적는다.
        return state if self._account is None else replace(state, account=self._account)

    def write(self, state: TradingDayState, *, durable: bool = False) -> None:
        """상태 파일을 임시 파일에 써서 바꾼다. `durable`(피드백의 requests[], 13.11.2)이면 바꾸기 전에 fsync한다."""
        path = self.path(state.day)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".day-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(state.to_json())
                if durable:
                    stream.flush()
                    os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def approved_before(self, day: date) -> int:
        """day 앞의 날 가운데 승인한 날의 수. 깨진 파일은 세지 않는다.

        @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
        """
        count = 0
        try:
            names = sorted(os.listdir(self._folder))
        except FileNotFoundError:
            return 0
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                past = date.fromisoformat(name.removesuffix(".json"))
                if past < day and self.read(past).approval == "approved":
                    count += 1
            except (ValueError, TradingStateError):
                _LOG.warning("trading state %s is unreadable and not counted", name)
        return count

    def last_auto_off_notice(self, day: date) -> date | None:
        """day 앞으로 이어진 자동 투자 꺼짐의 날들 가운데 마지막으로 알린 날. 이어지지 않으면 None이다.

        주문 단계가 정해지지 않은 날(목표 실패 등)과 깨진 파일은 건너뛴다.

        @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
        """
        try:
            names = sorted(os.listdir(self._folder), reverse=True)
        except FileNotFoundError:
            return None
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                past = date.fromisoformat(name.removesuffix(".json"))
                if past >= day:
                    continue
                state = self.read(past)
            except (ValueError, TradingStateError):
                _LOG.warning("trading state %s is unreadable and skipped", name)
                continue
            if state.auto_off:
                if AUTO_OFF_TOLD in state.notices:
                    return past
                continue
            if (state.order or {}).get("status") in ("done", "skipped"):
                return None
        return None


class TradingLoop:
    """거래일마다 목표, 확인 요청, 주문을 차례로 한다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """

    def __init__(
        self,
        settings: TradingServiceSettings,
        run_module: RunModule,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
        background: Callable[[Callable[[], None]], None] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if settings.account == LIVE:
            from roboframework.services.trading_live import service_problems

            if problems := service_problems(settings):
                raise ValueError("; ".join(problems))
        self._settings = settings
        self._run_module = run_module
        self._stop = stop
        self._environ = os.environ if environ is None else environ
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._calendar = MarketCalendar(settings.holidays_file)
        self._days = TradingDays(settings.trading_dir, settings.account)
        self._asked = AskedTargets(settings.trading_dir)
        self._folder = TelegramFolder(settings.telegram_dir)
        # 상태 파일에 적을 수 없을 때 같은 알림을 되풀이하지 않으려고 기억한다.
        self._told: set[tuple[date, str]] = set()
        # 그만두기로 했는데 알리지 못했거나 상태 파일에 적지 못한 날. 같은 일을 tick마다 되풀이하지 않는다(13.5.3).
        self._ended: dict[date, _Ended] = {}
        # 실전에서만 쓴다(13.15). 상태 파일에 적지 못한 장 마감 뒤의 진행과, 낮에 친 물러나기를 끝맺는 것.
        self._steps: dict[date, dict[str, Any]] = {}
        self._leaving = None
        if settings.account == LIVE:
            from roboframework.services.trading_live import LeaveWatch

            self._leaving = LeaveWatch(
                os.environ if environ is None else environ, self._now, self._post, settings.trading_dir
            )
        # 텔레그램의 실전 단추의 요청(13.15). 실전에서만 가져온다.
        self._live_requests = None
        if settings.account == LIVE:
            from roboframework.services.live_requests import LiveRequests

            self._live_requests = LiveRequests(
                os.environ if environ is None else environ, self._now, self._post, settings.telegram_dir, settings.trading_dir
            )
        # 그날의 만료, 주문, 마감 시각. tick이 휴장일 파일의 개장 시각으로 정한다.
        self._expires_at = self._order_at = self._deadline = datetime.min.replace(tzinfo=UTC)
        # 회원 로그인 확인(13.9). 올리기가 켜졌을 때만 한다. 아침 확인은 따로 된 스레드에서 한다.
        self._session = (
            SessionCheck(settings.trading_dir, run_module, self._post, self._now, stop)
            if settings.sync_alias is not None
            else None
        )
        self._background = background if background is not None else _run_in_thread
        self._live_portfolio = None
        if settings.account == LIVE:
            from roboframework.services.portfolio_snapshot import LivePortfolioWriter

            self._live_portfolio = LivePortfolioWriter(settings.trading_dir, settings.telegram_dir)
        self._checking = threading.Event()
        self._fills_running = threading.Event()
        self._early_fills_no_order: date | None = None
        # 수동 조회의 알림을 쓰지 못하면 명령 대신 그 답만 다시 보낸다. 빈 글은 요청 파일을 지우는 일만 남겼다.
        self._fills_notice: str | None = None
        # 받은 끄기를 아직 스위치에 쓰지 못함(13.10). 그동안 확인 요청과 주문을 부르지 않는다.
        self._blocked: str | None = None
        # 요청 파일을 가져오지 못해 막힘(끄기를 받았는지 모름). 막힌 동안 한 번만 알린다.
        self._unreadable = False
        self._unreadable_told = False
        # 피드백 반영(13.11). 켰을 때만 만들고 가져온다.
        self._feedback = None
        if settings.feedback:
            from roboframework.services.trading_feedback import TradingFeedback

            self._feedback = TradingFeedback(self)
        # 지난달의 묶음 굳히기(13.13). 켰을 때만 만들고 가져온다. 따로 된 스레드에서 돈다.
        self._bundles = None
        if settings.bundle_settle:
            from roboframework.services.bundle_settle import BundleSettler

            self._bundles = BundleSettler(
                settings.trading_dir, self._calendar, run_module, self._post, stop, settings.bundle_records
            )
        self._settling = threading.Event()
        self._settle_day: date | None = None

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(CHECK_INTERVAL.total_seconds())

    def tick(self) -> None:
        """지금 할 때가 된 단계를 한다."""
        local = self._local()
        day = local.date()
        self._settle_ended()
        # 끄기를 스위치에 쓰지 못했거나 요청을 가져오지 못한 tick에는 확인 요청과 주문을 부르지 않는다(13.10).
        self._blocked = self._auto_request()
        self._transfer_requests()
        self._morning_session_check(local)
        if self._leaving is not None:
            try:
                self._leaving.tick()
            except Exception:  # noqa: BLE001 - 물러나기의 실패가 매매 고리를 멈추면 안 된다(13.15).
                _LOG.exception("the leave watch failed")
        if self._live_requests is not None:
            try:
                self._live_requests.tick()
            except Exception as error:  # noqa: BLE001 - 단추의 실패가 매매 고리를 멈추면 안 된다(13.15).
                _LOG.error("the live requests failed: %s", type(error).__name__)
        if self._live_portfolio is not None:
            try:
                self._live_portfolio.tick(local, self._background)
            except Exception as error:  # noqa: BLE001 - 보유 조회의 실패가 매매 고리를 멈추면 안 된다(14.9).
                _LOG.error("cannot check the live portfolio: %s", type(error).__name__)
        if local.time() < TARGETS_TIME:
            self._refresh_paper_fills(local)
            return
        try:
            if not self._calendar.is_trading_day(day):
                self._refresh_paper_fills(local)
                return
            opening = datetime.combine(day, self._calendar.open_time(day), _KST)
        except MarketCalendarError as error:
            self._tell_once(day, "calendar", f"[매매] {day} 휴장일을 알 수 없어 오늘은 주문하지 않는다: {error}")
            self._refresh_paper_fills(local)
            return
        self._trade(day, local, opening)
        if local >= opening + AFTER_CLOSE_DELAY:
            try:
                self._after_close(day)
            except Exception:  # noqa: BLE001 - 기록 단계의 실패가 매매 고리를 멈추면 안 된다(13.8).
                _LOG.exception("the after-close step of %s failed", day)
        self._refresh_paper_fills(self._local(), opening)
        if self._bundles is not None:
            try:
                self._settle_bundle(day, local)
            except Exception:  # noqa: BLE001 - 굳히기의 실패가 매매 고리를 멈추면 안 된다(13.13).
                _LOG.exception("cannot start settling the last month on %s", day)

    def _settle_bundle(self, day: date, local: datetime) -> None:
        """저녁에 지난달의 묶음 굳히기를 따로 된 스레드에 맡긴다. 장 마감 뒤 단계가 끝난 뒤이고 하루 한 번이다(13.13)."""
        from roboframework.services.bundle_settle import SETTLE_TIME

        bundles = self._bundles
        if bundles is None or local.time() < SETTLE_TIME or self._settling.is_set() or self._settle_day == day:
            return
        if local.time() < AFTER_CLOSE_END:
            try:
                step = self._days.read(day).after_close or {}
            except TradingStateError:
                step = {"status": "failed"}  # 상태 파일이 깨진 날은 장 마감 뒤 단계도 하지 않는다.
            if step.get("status") not in ("done", "failed"):
                return
        self._settle_day = day
        if not bundles.due(day):
            return
        self._settling.set()

        def work() -> None:
            try:
                bundles.run(day)
            except Exception:  # noqa: BLE001 - 다음 거래일 저녁에 다시 한다.
                _LOG.exception("settling the last month on %s failed", day)
            finally:
                self._settling.clear()

        try:
            self._background(work)
        except Exception as error:  # noqa: BLE001 - 스레드를 못 띄워도 매매는 그대로다.
            self._settling.clear()
            _LOG.warning("cannot start settling the last month: %s", type(error).__name__)

    def _morning_session_check(self, local: datetime) -> None:
        """아침의 회원 로그인 확인을 따로 된 스레드에 맡긴다. 쉬는 날에도 한 번 한다(13.9)."""
        session = self._session
        if session is None or not morning_due(local) or self._checking.is_set():
            return
        day = local.date()
        if session.morning_done(day):
            return
        self._checking.set()

        def work() -> None:
            try:
                if session.check(MORNING) != STOPPED:
                    session.mark_morning(day)
            finally:
                self._checking.clear()

        try:
            self._background(work)
        except Exception as error:  # noqa: BLE001 - 스레드를 못 띄워도 매매는 그대로다(13.9).
            self._checking.clear()
            session.mark_morning(day)
            _LOG.warning("cannot start the morning session check: %s", type(error).__name__)

    def _trade(self, day: date, local: datetime, opening: datetime) -> None:
        """목표, 확인 요청, 주문 가운데 할 때가 된 단계를 한다."""
        if day in self._ended:
            return
        try:
            state = self._days.read(day)
        except TradingStateError as error:
            self._tell_once(day, "state", f"[매매] {day} 상태 파일이 깨져 오늘은 멈춘다: {error}")
            return
        if state.is_over:
            if self._feedback is not None:
                # 쉬기를 적은 뒤 알리기 전에 죽었으면 마저 한다(13.11.2).
                self._feedback.finish(state)
            return
        self._expires_at = opening
        self._order_at = opening + ORDER_DELAY
        self._deadline = opening + DEADLINE_AFTER_OPEN
        if state.targets is None:
            state = self._read_targets(state)
            if state.is_over:
                return
        if local >= self._deadline and not _order_started(state):
            if state.targets is None:
                self._post(
                    f"[매매] {day} 목표가 개장 30분 뒤까지 오지 않아 오늘은 주문하지 않는다. "
                    "목표 서비스를 본다."
                )
                detail = "not arrived"
                self._days.write(replace(state, targets={"status": "failed", "detail": detail}))
            elif self._blocked is not None and self._unreadable:
                self._post(
                    f"[매매] {day} {AUTO_REQUEST_UNREADABLE_TEXT} 개장 30분 뒤가 지나 "
                    f"오늘은 주문하지 않았다: {self._blocked}"
                )
                self._days.write(replace(state, order={"status": "skipped", "detail": AUTO_REQUEST_UNREADABLE}))
            elif self._blocked is not None:
                self._post(
                    f"[매매] {day} 받은 자동 투자 끄기를 스위치에 쓰지 못한 채 개장 30분 뒤가 지나 "
                    f"오늘은 주문하지 않았다: {self._blocked}"
                )
                self._days.write(replace(state, order={"status": "skipped", "detail": AUTO_OFF_UNWRITTEN}))
            elif "late" not in state.notices:
                self._post(f"[매매] {day} 늦게 켜져 오늘은 하지 않았다.")
                self._days.write(replace(state, notices=(*state.notices, "late")))
            return
        if state.targets is None or self._blocked is not None:
            return
        if state.confirmation is None:
            if self._local().time() < CONFIRM_TIME:
                return
            if state.needs_approval:
                state = self._confirm(state)
                if state.is_over or (self._leaving is not None and state.confirmation is None):
                    return  # 뒤의 것은 물러나기의 요청이 있는지 볼 수 없어 다음 고리에 다시 보는 때다(13.15)
            elif not _order_started(state):
                # 아침 목록(13.5.2). 시험 회차를 부른 tick에서는 주문하지 않고, 다음 tick이 끄기와 늦음을 다시 본 뒤
                # 주문한다. 부르지 않은 tick(늦음 등)은 시간이 흐르지 않았으므로 같은 tick에서 주문 단계로 간다.
                # 시작만 적힌 주문이 있으면(다시 켬) 목록 없이 그 주문을 다시 부른다.
                state, waited = self._send_list(state)
                if waited or state.is_over:
                    return
        if self._feedback is not None and not _order_started(state) and self._now() < self._order_at:
            # 받은 글의 해석으로 안을 바꾸어 다시 묻는다(13.11.2). 시험 회차를 부른 tick은 거기서 끝낸다.
            state, waited = self._feedback.tick(state)
            if waited or state.is_over:
                return
        if self._now() >= self._order_at:
            self._order(state)

    # ---- 단계 ----

    def _read_targets(self, state: TradingDayState) -> TradingDayState:
        """목표 서비스의 결과 파일을 본다. 아직 없으면 state를 그대로 돌려준다."""
        day = state.day
        settings = self._settings
        imported_path = expected_digest = None
        result = None
        if not self._is_live:
            from roboframework.trading.live_permit import LivePermitError
            from roboframework.trading.paper_import import scheduled_target

            try:
                scheduled = scheduled_target(AccountPaths(settings.trading_dir), day, self._calendar)
            except (LivePermitError, MarketCalendarError, OSError, ValueError) as error:
                result = {"status": "failed", "detail": str(error)}
            else:
                if scheduled is not None:
                    if scheduled[1] is None:
                        return state
                    imported_path, expected_digest = scheduled[1]
                    result = {"status": "done", "file": imported_path.name}
        if result is None:
            result = read_result(settings.targets_dir, day, settings.account)
        if result is None:
            return state
        if result["status"] == WAITING:
            # 목표 서비스가 새 종가를 기다려 다시 만든다(13.7.2). 그날을 끝내지 않고 한 번만 알린다.
            if WAITING_NOTICE not in state.notices:
                until = _clock_text(result.get("retry_until"))
                waited = WAITED_FOR.get(str(result.get("reason")), WAITED_FOR["stale_calendar"])
                self._post(
                    f"[매매] {day} {waited}를 기다리는 중이다. "
                    f"{until}까지 오면 목표를 다시 만든다: {result['detail']}"
                )
                state = replace(state, notices=(*state.notices, WAITING_NOTICE))
                self._days.write(state)
            return state
        now = self._now().isoformat()
        name = result.get("file")
        if result["status"] == "done" and not _is_plain_file_name(name):
            result = {"status": "failed", "detail": f"결과 파일의 목표 파일 이름 {name!r}이 파일 이름이 아님"}
        path = imported_path or settings.targets_dir / str(result.get("file", ""))
        # 원본을 한 번만 읽어 계좌 폴더의 사본에 쓴다. 미리 보기와 주문은 사본만 쓴다(E997).
        copy = self._copy_file(day)
        digest = _copy_targets(path, copy) if result["status"] == "done" else None
        if expected_digest is not None and digest != expected_digest:
            result = {"status": "failed", "detail": "등록한 모의 검증 목표의 파일 지문이 바뀜"}
        if result["status"] == "done" and digest is not None and (problem := another_account(copy, settings.account)) is not None:
            # 목표 서비스가 이미 보았어도 주문에 쓸 사본을 여기서 따로 본다(13.7.6).
            result = {"status": "failed", "detail": f"목표 파일이 {problem}"}
        if result["status"] == "done" and digest is not None:
            approved = self._days.approved_before(day)
            approval_needed = approved < settings.approval_days
            if self._is_live:
                approval_needed = self._live_permit(day).approval_needed
            state = replace(
                state,
                targets={"status": "done", "path": str(path), "copy": str(copy), "at": now, "sha256": digest},
                approval_needed=approval_needed,
            )
            self._days.write(state)
            _LOG.info("targets of %s are %s", day, path)
            return state
        detail = result["detail"] if result["status"] == "failed" else f"목표 파일 {path}이 없음"
        # 다시 배운 정책이 거부된 날이면 봇이 되돌리기 버튼을 단다(14.8.4). 그 밖의 알림은 앞과 같다.
        offer = {"offer": "rollback"} if result.get("reason") == NO_POLICY else {}
        self._post(f"[매매] {day} 목표를 만들지 못해 오늘은 주문하지 않는다: {detail}", **offer)
        if offer and self._live_requests is not None:
            self._live_requests.offer_rollback(
                f"[매매] {day} 실전의 모델로 목표를 만들지 못했어요. 이어지면 아래 단추로 실전을 이전 모델로 되돌릴 수 있어요. "
                "누르면 한 번 더 물어요. 누르지 않으면 실전은 그대로예요."
            )
        state = replace(state, targets={"status": "failed", "detail": detail, "at": now})
        self._days.write(state)
        _LOG.error("targets of %s failed: %s", day, detail)
        return state

    def _confirm(self, state: TradingDayState) -> TradingDayState:
        day = state.day
        if self._is_live and (refusal := self._live_permit(day).refusal) is not None:
            return self._end_live_permit_refused(state, refusal)
        expires_at = self._expires_at
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": "too late"})
            self._days.write(state)
            return state
        if (left := self._end_leaving(state)) is not None:
            return left
        try:
            request_id = self._ask_id(state)
        except AskedTargetsError as error:
            return self._asked_unreadable(state, error)
        path = str((state.targets or {}).get("copy", ""))
        tag = self._tag()
        if tag == UNKNOWN_TAG:
            self._post(f"{UNKNOWN_TAG} {day} 계좌 종류를 알 수 없어 승인 요청을 보내지 않고 오늘은 주문하지 않는다.")
            state = replace(state, confirmation={"status": "failed", "detail": "unknown account mode"})
            self._days.write(state)
            return state
        # 사본이 없거나 받은 뒤 바뀌었으면 미리 보기를 부르지 않는다(13.3).
        refusal = self._copy_problem(state)
        if refusal is not None:
            self._post(self._with_lock(f"[매매] {day} 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: {refusal}"))
            state = replace(state, confirmation={"status": "failed", "detail": refusal})
            self._days.write(state)
            return state
        preview_file = self._preview_file(day, state.request_id)
        result = self._dry_run(path, preview_file, self._seconds_until_deadline())
        if self._stop.is_set() and result.code is None:
            return state
        if result.code == AUTO_OFF_EXIT:
            return self._end_auto_off(state)
        if (ended := self._end_unpaid_preview(state, result)) is not None:
            return ended
        if result.code not in _DRY_RUN_OK:
            detail = _dry_run_failure(result, is_live=self._is_live)
            self._post(self._with_lock(f"[매매] {day} 주문 미리 보기가 실패해 오늘은 주문하지 않는다: {detail}"))
            state = replace(state, confirmation={"status": "failed", "detail": detail})
            self._days.write(state)
            return state
        nth = self._days.approved_before(day) + 1
        try:
            if not self._targets_unchanged(state):
                raise PreviewError("목표 파일이 목표를 받은 뒤 바뀜")
            preview = read_preview(preview_file, day)
            method = target_method(Path(path))
            names = read_names(self._settings.data_dir, day)
            previous = read_previous_day(self._settings.trading_dir / JOURNAL_FILE_NAME, day)
            listing = order_list_messages(preview, names, tag=tag)
            if self._is_live and (refusal := self._lock_refusal()) is not None:
                return self._show_locked(state, listing, refusal)
            if self._is_live:
                from roboframework.services.trading_live import approval_text

                changed_day = self._live_permit(day).changed_day
                summary, cash_notice = _approval_summary(
                    preview, lambda shown: approval_text(shown, names, day, expires_at, changed_day=changed_day)
                )
            else:
                tail = self._feedback.tail(state) if self._feedback is not None else ()
                summary, cash_notice = _approval_summary(
                    preview,
                    lambda shown: summary_message(
                        shown,
                        names,
                        nth=nth,
                        total=self._settings.approval_days,
                        expires_at=expires_at,
                        method=method,
                        listed=len(listing),
                        tag=tag,
                        previous=previous,
                        tail=tail,
                    ),
                )
        except (PreviewError, ArithmeticError, ValueError, TypeError) as error:
            # 내용을 모르는 채 승인받지 않게 확인 요청을 보내지 않는다.
            detail = str(error) if isinstance(error, PreviewError) else f"메시지를 만들 수 없음: {error!r}"
            self._post(self._with_lock(f"[매매] {day} 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: {detail}"))
            state = replace(state, confirmation={"status": "failed", "detail": detail})
            self._days.write(state)
            return state
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": "too late"})
        elif (left := self._end_leaving(state)) is not None:  # 시험 회차가 도는 사이에 쳤을 수 있다
            return left
        else:
            again = request_id != state.request_id
            try:
                if self._is_live:
                    again = self._write_live_request(state, request_id)
                self._remember_asked(state, request_id)
            except (OSError, AskedTargetsError) as error:
                head = "목표가 바뀌어 다시 물어야 하는데 " if again else ""
                return self._end_day(
                    replace(state, confirmation={"status": "failed", "detail": ASKED_UNWRITTEN}),
                    f"[매매] {day} {head}승인 요청에 앞서 남길 기록을 쓰지 못해 승인을 묻지 못했다. "
                    f"오늘은 주문하지 않는다: {_write_problem(error)}",
                    can_resume=not again,
                )
            if self._feedback is not None:
                self._feedback.write_context(state, preview_file, names, again=again)
            if again:
                self._post(f"[매매] {day} {REMADE_ASK_TEXT}")
            for text in listing:
                self._folder.post_text(text)
            self._folder.post_confirmation(request_id, summary, expires_at=expires_at, again=again)
            if cash_notice is not None:
                self._post(f"[매매] {day} {cash_notice}")
            if again and self._feedback is not None:
                state = self._feedback.asked_again(state, request_id)
            state = replace(
                state,
                confirmation={
                    "request_id": request_id,
                    "sent_at": self._now().isoformat(),
                    "expires_at": expires_at.isoformat(),
                },
            )
        self._days.write(state)
        return state

    def _end_leaving(self, state: TradingDayState) -> TradingDayState | None:
        """실전의 물러나기가 끝나지 않았으면 그날을 끝낸 상태, 볼 수 없어 다음 고리에 다시 볼 것이면 그대로의 상태다(13.15).
        물어도 되면 None이고, 모의는 늘 None이다."""
        if self._leaving is None:
            return None
        from roboframework.services.trading_live import LeaveUnknown

        try:
            why = self._leaving.asking_refusal(state.day, self._expires_at)
        except LeaveUnknown as error:
            _LOG.warning("cannot look for a leave request before asking; looking again: %s", error)
            return state
        if why is None:
            return None
        ended = replace(state, confirmation={"status": "failed", "detail": LEAVE_PENDING})
        return self._end_day(ended, self._with_lock(why))

    def _show_locked(self, state: TradingDayState, listing: Sequence[str], refusal: str) -> TradingDayState:
        """실전이 스스로 잠긴 날(13.15): 목록은 보이고, 승인을 묻지 않고 그날을 끝낸다."""
        from roboframework.services.trading_live import locked_listing, locked_preview_text

        for text in listing:
            self._post(locked_listing(text))
        ended = replace(state, confirmation={"status": "failed", "detail": LIVE_LOCKED})
        return self._end_day(ended, locked_preview_text(state.day, refusal, self._settings.trading_dir))

    def _send_list(self, state: TradingDayState) -> tuple[TradingDayState, bool]:
        """아침 목록을 만들어 버튼 없이 보낸다(13.5.2). 만들지 못해도 그날을 멈추지 않고 주문 단계로 간다.

        시험 회차를 불렀는지도 돌려준다. 부른 tick에서는 주문하지 않는다.
        """
        if self._is_live and (refusal := self._live_permit(state.day).refusal) is not None:
            return self._end_live_permit_refused(state, refusal), False
        expires_at = self._expires_at
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": LIST_TOO_LATE})
            self._days.write(state)
            return state, False
        path = str((state.targets or {}).get("copy", ""))
        tag = self._tag()
        problem = "계좌 종류를 알 수 없음" if tag == UNKNOWN_TAG else self._copy_problem(state)
        if problem is not None:
            return self._list_failed(state, problem), False
        try:
            list_id = self._ask_id(state)
        except AskedTargetsError as error:
            return self._asked_unreadable(state, error), False
        return self._make_list(state, path, tag, list_id), True

    def _make_list(self, state: TradingDayState, path: str, tag: str, list_id: str) -> TradingDayState:
        """시험 회차를 불러 목록을 만들고 보낼 함에 둔다."""
        day = state.day
        expires_at = self._expires_at
        preview_file = self._preview_file(day, state.list_id)
        # 멈춘 시험 회차가 매매 고리를 개장 뒤까지 붙잡지 않게 짧게 끊는다(13.5.2).
        timeout = min(LIST_DRY_RUN_TIMEOUT, (expires_at - self._now()).total_seconds())
        result = self._dry_run(path, preview_file, timeout)
        if self._stop.is_set() and result.code is None:
            return state
        if result.code is None:
            return self._list_failed(state, LIST_DRY_RUN_STALLED)
        if result.code == AUTO_OFF_EXIT:
            return self._end_auto_off(state, list_day=True)
        if (ended := self._end_unpaid_preview(state, result)) is not None:
            return ended
        if result.code not in _DRY_RUN_OK:
            return self._list_failed(state, f"주문 미리 보기가 실패함: {_dry_run_failure(result)}")
        try:
            if not self._targets_unchanged(state):
                raise PreviewError("목표 파일이 목표를 받은 뒤 바뀜")
            preview = read_preview(preview_file, day)
            names = read_names(self._settings.data_dir, day)
            listing = order_list_messages(preview, names, tag=tag)
            summary = list_summary_message(
                preview,
                names,
                order_at=self._order_at,
                method=target_method(Path(path)),
                listed=len(listing),
                tag=tag,
                previous=read_previous_day(self._settings.trading_dir / JOURNAL_FILE_NAME, day),
                **({"last_lines": self._feedback.tail(state)} if self._feedback is not None else {}),
            )
        except (PreviewError, ArithmeticError, ValueError, TypeError) as error:
            detail = str(error) if isinstance(error, PreviewError) else f"메시지를 만들 수 없음: {error!r}"
            return self._list_failed(state, detail)
        if self._now() >= expires_at:
            state = replace(state, confirmation={"status": "skipped", "detail": LIST_TOO_LATE_TO_SEND})
            self._days.write(state)
            return state
        try:
            self._remember_asked(state, list_id)
        except (OSError, AskedTargetsError) as error:
            # 바뀌지 않은 날은 목록을 만들지 못한 날처럼 간다. 목표가 바뀐 날은 주문 단계가 막는다(_not_shown).
            why = f"보일 목표의 기록을 쓰지 못함: {_write_problem(error)}"
            try:
                return self._list_failed(state, why)
            except OSError:
                return self._end_day(
                    replace(state, confirmation={"status": "failed", "detail": ASKED_UNWRITTEN}),
                    f"[매매] {day} 상태를 적지 못해 오늘은 주문하지 않는다: {why}",
                    can_resume=list_id == state.list_id,
                    # 바뀌지 않은 목록 날은 개장 뒤에도 목록 없이 이어 갈 수 있다(13.5.2).
                    until=self._deadline if list_id == state.list_id else None,
                )
        if self._feedback is not None:
            self._feedback.write_context(state, preview_file, names, again=list_id != state.list_id)
        try:
            if list_id != state.list_id:
                self._post(f"[매매] {day} {REMADE_LIST_TEXT}")
            self._folder.post_order_list(list_id, [*listing, summary], expires_at=expires_at)
        except (OSError, ValueError) as error:
            return self._list_failed(state, f"보낼 함에 두지 못함: {type(error).__name__}")
        state = replace(
            state,
            confirmation={
                "kind": ORDER_LIST,
                "request_id": list_id,
                "sent_at": self._now().isoformat(),
                "expires_at": expires_at.isoformat(),
            },
        )
        self._days.write(state)
        _LOG.info("left the morning order list of %s in the outbox", day)
        return state

    def _list_failed(self, state: TradingDayState, detail: str) -> TradingDayState:
        """아침 목록을 만들지 못했다. 알리지 않고 적기만 한다(주문 결과 알림이 함께 알린다)."""
        _LOG.warning("cannot make the morning order list of %s: %s", state.day, detail)
        state = replace(state, confirmation={"status": LIST_FAILED, "detail": detail})
        self._days.write(state)
        return state

    def _end_unpaid_preview(self, state: TradingDayState, result: CommandResult) -> TradingDayState | None:
        if self._is_live or result.code not in (0, 1, 3):
            return None
        first, _, rest = result.stdout.partition("\n")
        if not first.startswith(f"run {state.day}-daily: ") or not first.endswith(f" (dry run), exit code {result.code}"):
            return None
        name, _, value = rest.partition("\n")[0].partition(": ")
        amount = _unpaid_amount(value) if name == "unpaid" else None
        if amount is None:
            return None
        text = _unpaid_text(state.day, amount)
        if result.code not in _DRY_RUN_OK:
            text = f"{PAPER_TAG} {state.day} 주문 미리 보기가 실패했다: {_dry_run_failure(result)}\n{text}"
        ended = replace(state, confirmation={"status": "failed", "detail": PAPER_UNPAID})
        return self._end_day(ended, text)

    def _dry_run(self, path: str, preview_file: Path, timeout: float, *, adjust: Path | None = None) -> CommandResult:
        """시험 회차를 불러 미리 보기 파일을 쓰게 한다. 지난 회차의 파일로 메시지를 만들지 않게 먼저 지운다.

        `adjust`는 피드백의 바뀐 안(13.11.2)에만 준다.
        """
        try:
            preview_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            preview_file.unlink(missing_ok=True)
        except OSError as error:
            _LOG.error("cannot clear the preview file: %s", type(error).__name__)
        return self._run_module(
            "roboframework.trading",
            [
                "run", "--targets", path, "--dry-run", "--preview-out", str(preview_file),
                *(["--adjust", str(adjust)] if adjust is not None else []),
            ],
            timeout,
            True,
        )

    def _end_auto_off(self, state: TradingDayState, *, list_day: bool = False) -> TradingDayState:
        """시험 회차가 자동 투자 꺼짐이다(13.10). 묻거나 알리지 않고 그날을 끝낸다. 다시 켜도 진짜 회차를 부르지 않는다."""
        state = replace(
            state,
            confirmation={"status": AUTO_OFF},
            order={"status": "skipped", "detail": AUTO_OFF, "at": self._now().isoformat()},
        )
        if self._is_live and self._lock_refusal() is not None:
            # 꺼짐은 이레에 한 번 말하지만 잠긴 것은 날마다 말한다(13.15).
            from roboframework.services.trading_live import AUTO_OFF_LIVE_TEXT

            self._post(self._with_lock(f"[매매] {state.day} {AUTO_OFF_LIVE_TEXT}"))
            state = replace(state, notices=(*state.notices, AUTO_OFF_TOLD))
        else:
            state = self._tell_auto_off(state, list_day=list_day)
        self._days.write(state)
        return state

    def _list_note(self, state: TradingDayState, *, ordered: bool = True) -> str | None:
        """아침 목록의 날인데 봇이 보낸 표시가 없으면 결과 알림의 첫 줄에 붙일 글. 아니면 None이다.

        낸 주문이 없으면(`ordered`가 거짓) "보내지 못했어요"로 쓴다(13.5.2).
        """
        if state.needs_approval:
            return None
        if self._folder.list_sent(self.shown_name(state) or state.list_id):
            return None
        confirmation = state.confirmation or {}
        detail = confirmation.get("detail") if confirmation.get("status") in (LIST_FAILED, "skipped") else None
        detail = _LIST_DETAIL_TEXT.get(str(detail), detail) if detail else None
        head = LIST_NOT_SENT_TEXT if ordered else LIST_NOT_SENT_NO_ORDER_TEXT
        return head + (f"\n까닭: {detail}" if detail else "")

    def _ask_id(self, state: TradingDayState) -> str:
        """이 목표를 물을 요청(목록 날은 목록)의 이름(13.5.3).

        처음이면 늘 쓰는 이름이다. 앞서 다른 목표를 보였으면 새 이름이라, 앞의 단추에 한 답이 섞이지 않는다.
        """
        base = state.request_id if state.needs_approval else state.list_id
        asked = self._asked.read(state.day)
        if self._is_live:
            return base  # 이름에 목표의 해시가 있어, 목표가 바뀌면 이름도 바뀐다(13.15).
        # 승인 요청은 원래 안 확인의 꼴이라 피드백을 켠 판과 봇이 그 요청의 답으로 읽는다. 목록은 단추가 없으므로
        # 피드백의 요청이 아닌 이름을 쓴다(피드백의 이름이면 답이 없는 날이 되어 S65대로 주문하지 못한다).
        prefix = f"{base}-c" if state.needs_approval else f"re{base}-"
        if not asked and not self._asked_without_record(state):
            return base
        if asked and asked[-1].targets_sha256 == (state.targets or {}).get("sha256"):
            if asked[-1].request_id == base or asked[-1].request_id.startswith(prefix):
                return asked[-1].request_id  # 적은 뒤 죽었거나 같은 목표다
        used = {item.request_id for item in asked}
        if self._feedback is not None:
            used |= self._feedback.sent_ids(state.day)
        tails = [name.removeprefix(prefix) for name in used if name.startswith(prefix)]
        return f"{prefix}{max((int(tail) for tail in tails if tail.isdecimal()), default=0) + 1}"

    def _asked_without_record(self, state: TradingDayState) -> bool:
        """이 기록이 없는 판이 오늘 이미 물었는가. 답이나 보낸 표시가 있는데 상태 파일에는 물은 적이 없을 때다."""
        return (
            self._folder.has_answer(state.request_id)
            or self._folder.list_sent(state.list_id)
            or (self._feedback is not None and bool(self._feedback.sent_ids(state.day)))
        )

    def _write_live_request(self, state: TradingDayState, request_id: str) -> bool:
        """주문 명령이 볼 요청 파일을 쓴다. 오늘 다른 목표를 이미 물었는지 돌려준다(13.15)."""
        from roboframework.services.trading_live import write_request

        earlier = any(item.request_id != request_id for item in self._asked.read(state.day))
        write_request(
            self._settings.trading_dir,
            request_id,
            day=state.day,
            targets_sha256=str((state.targets or {}).get("sha256")),
            asked_at=self._now(),
            expires_at=self._expires_at,
        )
        return earlier

    def _remember_asked(self, state: TradingDayState, request_id: str) -> None:
        digest = (state.targets or {}).get("sha256")
        if isinstance(digest, str):
            self._asked.add(state.day, request_id, digest)

    def _asked_unreadable(self, state: TradingDayState, error: AskedTargetsError) -> TradingDayState:
        return self._end_day(
            replace(state, confirmation={"status": "failed", "detail": "asked targets unreadable"}),
            f"[매매] {state.day} 앞서 보인 목표의 기록을 읽지 못해 오늘은 주문하지 않는다: {error}",
        )

    def _end_day(
        self, state: TradingDayState, text: str, *, can_resume: bool = False, until: datetime | None = None
    ) -> TradingDayState:
        """알리고 그날을 끝낸다. 알리거나 적지 못해도(자리 부족 등) 죽지 않고, 켜져 있는 동안 다시 하지 않는다.

        `can_resume`은 아직 아무것도 묻지 않았고 목표도 바뀌지 않은 날이다. `until`은 이어 갈 수 있는 끝(없으면 개장)이다.
        """
        self._finish_ended(_Ended(state=state, text=text, can_resume=can_resume, until=until or self._expires_at))
        return state

    def _finish_ended(self, ended: "_Ended") -> None:
        """알린 뒤에만 상태 파일에 적는다. 적은 뒤 알리지 못하고 죽으면 말없이 주문하지 않는 날이 되기 때문이다."""
        day = ended.state.day
        can_write = self._can_write_day(day)
        tail = "" if can_write or self._now() >= ended.until else f"\n{RESTART_TEXT}"
        if not self._post(f"{ended.text}{tail}"):
            self._ended[day] = ended
            return
        self._ended[day] = replace(ended, text=None)
        if not can_write:
            return
        try:
            self._days.write(ended.state)
            del self._ended[day]
        except OSError as error:
            _LOG.error("cannot write the ended day %s: %s", day, type(error).__name__)

    def _settle_ended(self) -> None:
        """알리지 못하고 끝낸 날을 마저 한다. 다시 쓸 수 있으면 묻기부터 이어 가고, 그럴 수 없는 날은 한 번 알린다."""
        for day, ended in list(self._ended.items()):
            if ended.text is None or not is_writable(self._settings.telegram_dir / "outbox"):
                continue
            can_resume = ended.can_resume and self._now() < ended.until
            if can_resume and self._asked.is_writable() and self._can_write_day(day):
                # 묻기 전에 멈췄고 알리지도 않았으므로 다시 띄운 것과 같다. 상태 파일에는 물은 적도 주문한 적도 없다.
                del self._ended[day]
                _LOG.info("the folders of %s can be written again; going on", day)
                continue
            self._finish_ended(ended)

    def _can_write_day(self, day: date) -> bool:
        """그날의 상태 파일을 쓸 수 있는가. 지금 내용을 그대로 다시 써 본다."""
        try:
            self._days.write(self._days.read(day))
        except (OSError, TradingStateError):
            return False
        return True

    def shown_name(self, state: TradingDayState) -> str | None:
        """지금의 목표를 보인(보이려 한) 요청이나 목록의 이름. 상태 파일에 적기 전에 죽었거나 보내지 못했으면
        기록의 마지막 이름이다. 둘 다 없으면 None이다."""
        if state.asked_id is not None:
            return state.asked_id
        try:
            asked = self._asked.read(state.day)
        except AskedTargetsError:
            return None
        return asked[-1].request_id if asked else None

    def is_asked_again(self, state: TradingDayState) -> bool:
        """목표가 바뀌어 새 이름으로 다시 물은(물으려 한) 날인지.

        @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
        """
        return self.shown_name(state) not in (None, state.request_id, state.list_id)

    def _not_shown(self, state: TradingDayState) -> str | None:
        """지금의 목표를 사람에게 다시 보여야 하는데 보이지 못했으면 알릴 글. 바뀌지 않은 날은 늘 None이다(13.5.3)."""
        try:
            asked = self._asked.read(state.day)
        except AskedTargetsError as error:
            return f"앞서 보인 목표의 기록을 읽지 못해 오늘은 주문하지 않았다: {error}"
        if asked:
            remade = asked[-1].targets_sha256 != (state.targets or {}).get("sha256")
        else:
            remade = state.asked_id is None and self._asked_without_record(state)
        head = "목표가 바뀌어 앞의 승인과 목록은 쓰지 않는다. 새 목표로는 오늘 주문하지 않았다"
        if remade:
            return f"{head}: 새 목표의 주문을 다시 보이지 못함"
        if self.is_asked_again(state) and not state.needs_approval:
            if not self._folder.list_sent(str(self.shown_name(state))):
                return f"{head}: 새 목표의 주문 목록을 보냈는지 확인하지 못함"
        return None

    def _order(self, state: TradingDayState) -> None:
        if self._leaving is not None and (why := self._leaving.order_refusal(state.day, self._stop.wait)) is not None:
            order: dict[str, Any] = {"status": "skipped", "detail": LEAVE_PENDING}
            if _order_started(state):
                # 주문 명령을 부른 뒤 죽었다 다시 켜졌다. 나갔는지 모르므로 다시 부르지 않고 그렇게 말한다.
                from roboframework.services.trading_live import ALREADY_RAN_TEXT, trouble_text

                order["previous"] = dict(state.order or {})
                why = f"{why}\n{ALREADY_RAN_TEXT} {trouble_text(self._settings.trading_dir)}"
            else:
                why = self._with_lock(why)
            self._end_day(replace(state, order=order), why)
            return
        if not _order_started(state) and (why := self._not_shown(state)) is not None:
            if self._feedback is not None:
                self._feedback.close(state.day)
            order = {"status": "skipped", "detail": TARGETS_REMADE}
            self._end_day(replace(state, order=order), f"[매매] {state.day} {why}")
            return
        if self._feedback is not None:
            # 피드백을 켰으면 2.5의 표(decide_order)로 무엇을 주문할지 정한다(13.11.3).
            self._feedback.order(state)
            return
        day = state.day
        if (state.order or {}).get("plan") == "revised" or state.requests:
            # 켠 판이 그날의 요청을 다루던 날이다. 끈 판은 원래 안으로 다시 부르지 않는다(13.11.4).
            if _order_started(state):
                # 켠 판이 주문 명령을 부른 뒤 죽었다. 나갔을 수 있으므로 "주문하지 않았다"고 말하지 않는다.
                self.tell_unconfirmed(state)
                return
            self._post(
                f"[매매] {day} 피드백을 켠 판이 오늘의 요청을 다루던 날이라 피드백을 끈 지금은 주문하지 않았다. "
                "확인한 뒤 내일부터 이어 간다."
            )
            self._days.write(replace(state, order={"status": "skipped", "detail": FEEDBACK_SWITCHED_OFF}))
            return
        if self._is_live and not _order_started(state) and (refusal := self._live_permit(day).refusal) is not None:
            self._end_live_permit_refused(state, refusal)
            return
        if state.needs_approval and state.approval is None:
            state = replace(state, approval=self._approval(state))
            self._days.write(state)
        if state.needs_approval and state.approval != "approved":
            why = "거절" if state.approval == "rejected" else "만료"
            text = f"[매매] {day} 승인이 없어({why}) 오늘은 주문하지 않았다."
            if self._is_live:
                from roboframework.services.trading_live import live_not_approved

                text = live_not_approved(day, rejected=state.approval == "rejected")
            self._post(text)
            self._days.write(replace(state, order={"status": "skipped", "detail": state.approval}))
            return
        self._place_order(state)

    def tell_unconfirmed(self, state: TradingDayState) -> None:
        """다른 판이 남긴 `started`를 다시 부르지 않고, 주문이 나갔는지 모른다고 알린 뒤 `order_unconfirmed`로 적는다.

        @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
        """
        self._post(
            f"[매매] {state.day} 주문 단계를 시작한 기록이 남아 있는데 피드백 설정이 바뀌어 다시 부르지 않았다. "
            "주문이 나갔는지 확인하지 못했으니 증권사 앱에서 확인한다."
        )
        previous = dict(state.order or {})
        self._days.write(
            replace(state, order={"status": "skipped", "detail": ORDER_UNCONFIRMED, "previous": previous})
        )

    def _place_order(
        self,
        state: TradingDayState,
        *,
        extra_args: tuple[str, ...] = (),
        order_fields: Mapping[str, Any] | None = None,
        extra_note: str | None = None,
    ) -> None:
        """사본을 본 뒤 주문 회차를 부르고 결과를 알린다. 셋째 인자들은 피드백을 켰을 때만 준다(13.11.3).

        `extra_args`는 주문 명령에 더할 인자, `order_fields`는 `started`에 더 적을 것, `extra_note`는 결과 알림의
        첫 줄에 붙일 글이다(아침 목록을 보내지 못한 날의 글이 없을 때만).
        """
        day = state.day
        if not self._is_live and self._recover_unpaid_order(state):
            return
        if "copy" not in (state.targets or {}):
            self._post(f"[매매] {day} {OLD_STATE_REASON}이라 오늘은 주문하지 않았다.")
            self._days.write(replace(state, order={"status": "skipped", "detail": "no approved copy"}))
            return
        if not self._targets_unchanged(state):
            self._post(f"[매매] {day} 목표 파일이 목표를 받은 뒤 바뀌어 오늘은 주문하지 않았다.")
            self._days.write(replace(state, order={"status": "skipped", "detail": "targets changed"}))
            return
        started = self._now()
        state = replace(state, order={"status": "started", "at": started.isoformat(), **(order_fields or {})})
        self._days.write(state)
        path = str((state.targets or {}).get("copy", ""))
        _LOG.info("running the order round of %s", day)
        result = self._run_module(
            "roboframework.trading", ["run", "--targets", path, *extra_args], ORDER_TIMEOUT, False
        )
        finished = self._now()
        order: dict[str, Any] = {"status": "done", "exit_code": result.code, "at": finished.isoformat()}
        record = _read_result(self._settings.trading_dir / "last_result.json", started)
        if not self._is_live:
            paper = self._paper_order_result(day, started, finished, record)
            if paper is not None and (amount := _result_unpaid(paper)) is not None:
                self._finish_unpaid_order(state, order, amount, result, started, paper)
                return
        if not self._is_live and record is not None and record.get("status") == ALREADY_RAN:
            if original := self._paper_finished_at(day, finished):
                order["early_fills_from"] = original.isoformat()
        if result.code == AUTO_OFF_EXIT:
            # 자동 투자가 꺼짐(13.10). 고장으로 알리지 않는다.
            order["detail"] = AUTO_OFF
            state = replace(state, order=order)
            if record is not None and record.get("orders"):
                text = self._result_text(day, result, started)
                note = self._list_note(state) or extra_note
                head = f"[매매] {day} {note}\n" if note else f"[매매] {day} "
                today = "" if state.needs_approval else f"\n{AUTO_OFF_LIST_DAY_TEXT}"
                self._post(f"{head}자동 투자가 꺼져 남은 주문을 내지 않았다.{today}\n{text}")
                state = replace(state, notices=(*state.notices, AUTO_OFF_TOLD))
            else:
                state = self._tell_auto_off(state, list_day=not state.needs_approval)
            self._days.write(state)
        else:
            text = self._result_text(day, result, started)
            note = self._list_note(state, ordered=bool(record and record.get("orders"))) or extra_note
            if note is not None:
                # 첫 줄을 바꾸고, 원래 첫 줄은 머리말 없이 둘째 줄로 둔다(13.5.2).
                text = f"[매매] {day} {note}\n" + text.removeprefix(f"[매매] {day} ")
            self._post(text)
            self._days.write(replace(state, order=order))
        _LOG.info("order round of %s ended with exit code %s", day, result.code)

    def _recover_unpaid_order(self, state: TradingDayState) -> bool:
        """회차가 미수 결과를 쓴 뒤 서비스가 멈췄으면 결과로 알리고 다시 주문을 부르지 않는다."""
        if not _order_started(state):
            return False
        try:
            started = require_aware(datetime.fromisoformat((state.order or {})["at"]), "at")
        except (KeyError, TypeError, ValueError):
            return False
        alias = _read_result(self._settings.trading_dir / "last_result.json", started)
        record = self._paper_order_result(state.day, started, self._now(), alias)
        if record is None or (amount := _result_unpaid(record)) is None:
            return False
        code = record.get("exit_code")
        if type(code) is not int:
            return False
        order = {"status": "done", "exit_code": code, "at": record["at"]}
        self._finish_unpaid_order(state, order, amount, CommandResult(code, "", ""), started, record)
        return True

    def _paper_order_result(
        self, day: date, started: datetime, finished: datetime, alias: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """회차별 결과가 먼저 쓰인다. 공용 파일보다 우선하고 이번 모의 회차의 시각만 받는다."""
        run_id = f"{day}-daily"
        path = AccountPaths(self._settings.trading_dir).results_dir / f"{run_id}.json"
        for record in (_read_result(path, started), alias):
            if record is None or record.get("run_id") != run_id or record.get("dry_run") is not False:
                continue
            at = datetime.fromisoformat(record["at"])
            if record.get("account") in (None, PAPER) and at <= finished and at.astimezone(_KST).date() == day:
                return record
        return None

    def _finish_unpaid_order(
        self, state: TradingDayState, order: dict[str, Any], amount: Decimal, result: CommandResult, started: datetime,
        record: dict[str, Any],
    ) -> None:
        order["detail"] = PAPER_UNPAID
        notice = _unpaid_text(state.day, amount)
        if result.code not in _DRY_RUN_OK:
            notice = f"{self._result_text(state.day, result, started, record=record)}\n{notice}"
        self._end_day(replace(state, order=order), notice, until=self._deadline)

    def _tell_auto_off(self, state: TradingDayState, *, list_day: bool = False) -> TradingDayState:
        """자동 투자 꺼짐을 끈 첫날과 그 뒤 7일마다 한 번 알린다. 알렸으면 notices에 남긴 상태를 돌려준다."""
        if AUTO_OFF_TOLD in state.notices:
            return state
        last = self._days.last_auto_off_notice(state.day)
        if last is not None and state.day - last < AUTO_OFF_REPEAT:
            _LOG.info("auto trading is off on %s; told on %s, not again", state.day, last)
            return state
        tail = f"\n{AUTO_OFF_LIST_DAY_TEXT}" if list_day else ""
        text = AUTO_OFF_TEXT
        if self._is_live:
            from roboframework.services.trading_live import AUTO_OFF_LIVE_TEXT as text
        self._post(f"[매매] {state.day} {text}{tail}")
        return replace(state, notices=(*state.notices, AUTO_OFF_TOLD))

    def _auto_request(self) -> str | None:
        """텔레그램의 `/auto off`·`/auto on` 요청을 스위치에 옮긴다. 그날의 단계보다 먼저 부른다(13.10).

        받은 끄기를 쓰지 못했거나 요청을 가져오지 못했으면 그 까닭을 돌려준다(그 tick은 주문하지 않는다).
        """
        try:
            request = self._folder.take_auto_request()
        except AutoRequestError as error:
            self._post(f"[자동 투자] 요청 파일을 읽지 못해 지웠다. 다시 보낸다: {error}")
            return None
        except OSError as error:
            _LOG.error("cannot take the auto trading request: %s", type(error).__name__)
            reason = f"요청 파일을 가져오지 못함({type(error).__name__})"
            self._unreadable = True
            if not self._unreadable_told:
                # 처음 막혔을 때 한 번 알려 개장 전에 고칠 수 있게 한다.
                self._unreadable_told = True
                self._post(
                    f"[매매] {AUTO_REQUEST_UNREADABLE_TEXT} 풀릴 때까지 확인 요청과 주문을 부르지 않는다. "
                    f"텔레그램 폴더의 권한을 본다: {reason}"
                )
            return reason
        self._unreadable = self._unreadable_told = False
        if request is None:
            return None
        text = self._turn_off(request) if not request.enabled else self._turn_on(request)
        if text is None:
            # 끄기를 쓰지 못했다. 요청을 남겨 다음 tick에 다시 한다.
            return "끄기를 스위치에 쓰지 못함"
        self._post(text)
        try:
            self._folder.finish_auto_request()
        except OSError as error:
            _LOG.error("cannot remove the auto trading request: %s", type(error).__name__)
        return None

    def _transfer_requests(self) -> None:
        """텔레그램 `/transfer` 대기열의 입출금 요청을 주문 기록에 반영하고 결과를 알린다."""
        from roboframework.services.transfer_requests import finish_transfer_request, take_transfer_requests
        from roboframework.trading.accounts import AccountPaths, foreign_folder
        from roboframework.trading.journal import JournalError, JournalLockedError, OrderJournal, other_account, view_records

        try:
            items = take_transfer_requests(self._folder.folder)
        except OSError as error:
            _LOG.warning("cannot read transfer requests: %s", type(error).__name__)
            return
        head = "[실전매매]" if self._is_live else "[모의매매]"
        paths = AccountPaths(self._settings.trading_dir)
        journal = OrderJournal(paths.folder)
        for taking_path, request, problem in items:
            if problem is not None or request is None:
                self._post(f"{head} 입출금 요청 파일을 읽지 못해 치웠습니다: {problem}")
                try:
                    finish_transfer_request(taking_path)
                except OSError:
                    pass
                continue
            try:
                if (foreign := foreign_folder(paths, self._mode)) is not None:
                    raise ValueError(f"다른 계좌의 폴더에는 적을 수 없습니다: {foreign}")
                duplicate = False
                with journal.lock():
                    records = journal.records()
                    wrong = other_account(records, self._mode)
                    if wrong is not None:
                        raise ValueError(f"다른 계좌의 기록에는 적을 수 없습니다: {wrong}")
                    if not view_records(records).adopted:
                        raise ValueError("계좌를 먼저 받아들인 뒤에 입출금을 기록할 수 있습니다")
                    if any(r.get("type") == "transfer" and r.get("request_id") == request.request_id for r in records):
                        duplicate = True
                    else:
                        journal.append(
                            "transfer",
                            at=self._now(),
                            amount=str(request.amount),
                            note=request.note,
                            request_id=request.request_id,
                            requested_at=request.requested_at.isoformat(),
                        )
            except JournalLockedError:
                _LOG.info("journal locked; deferring transfer request %s", request.request_id)
                continue
            except OSError as error:
                _LOG.warning("cannot write transfer %s: %s", request.request_id, type(error).__name__)
                continue
            except (JournalError, ValueError) as error:
                self._post(f"{head} 입출금 기록을 쓰지 못해 요청을 치웠습니다: {error}")
                try:
                    finish_transfer_request(taking_path)
                except OSError:
                    pass
                continue
            if not duplicate:
                kind = "입금" if request.amount > 0 else "출금"
                memo = f" ({request.note})" if request.note else ""
                self._post(f"{head} {kind} {request.amount:+,.0f}원{memo}을 장부에 기록했습니다.")
            try:
                finish_transfer_request(taking_path)
            except OSError as error:
                _LOG.error("cannot remove finished transfer request %s: %s", request.request_id, type(error).__name__)

    def _turn_off(self, request: AutoRequest) -> str | None:
        """끄기는 오래되어도 적용한다. 스위치를 쓰지 못하면 한 번 알리고 None(다시 함)이다."""
        now = self._now()
        late = now - request.requested_at > AUTO_REQUEST_LIMIT
        try:
            paths = AccountPaths(self._settings.trading_dir)
            current = read_auto_switch(paths, self._mode)
            if current.problem is None and not current.enabled:
                return "[자동 투자] 이미 꺼져 있다."
            set_auto_switch(paths, enabled=False, by="telegram", reason=request.reason, at=now, account=self._mode)
        except AutoSwitchError as error:
            key = (now.date(), f"auto-off-{request.requested_at.isoformat()}")
            if key not in self._told:
                self._told.add(key)
                self._post(f"[자동 투자] 끄지 못했다. 30초마다 다시 한다. 지금 막으려면 /halt를 쓴다: {error}")
            return None
        except (ValueError, TypeError) as error:
            return f"[자동 투자] 바꾸지 못했다: {error}"
        _LOG.info("auto trading turned off from telegram")
        why = f"(까닭: {request.reason})." if request.reason else "."
        if late:
            return f"[자동 투자] 요청이 늦게 닿았지만({_moment(request.requested_at)}) 껐다{why}"
        return f"[자동 투자] 껐다{why}"

    def _turn_on(self, request: AutoRequest) -> str:
        """켜기는 늦은 것, 스위치가 그 뒤에 바뀐 것, 미래 시각의 것을 거른다."""
        now = self._now()
        at = _moment(request.requested_at)
        if now - request.requested_at > AUTO_REQUEST_LIMIT:
            return f"[자동 투자] 켜기 요청이 늦게 닿아({at}) 켜지 않았다. 다시 보낸다."
        if request.requested_at - now > AUTO_REQUEST_SKEW:
            return "[자동 투자] 켜기 요청의 시각이 미래라 켜지 않았다."
        try:
            paths = AccountPaths(self._settings.trading_dir)
            current = read_auto_switch(paths, self._mode)
            if current.problem is None and current.enabled:
                return "[자동 투자] 이미 켜져 있다."
            if current.changed_at is not None and request.requested_at < current.changed_at:
                by = _BY_TEXT.get(current.changed_by or "", current.changed_by or "다른 곳")
                return f"[자동 투자] 켜기 요청({at})보다 뒤에 {by}에서 바꿔 켜지 않았다."
            set_auto_switch(paths, enabled=True, by="telegram", reason=None, at=now, account=self._mode)
        except (AutoSwitchError, ValueError, TypeError) as error:
            return f"[자동 투자] 바꾸지 못했다: {error}"
        _LOG.info("auto trading turned on from telegram")
        return "[자동 투자] 켰다."

    def _refresh_paper_fills(self, local: datetime, opening: datetime | None = None) -> None:
        """당일 모의 체결 확인을 맡긴다. 상태 파일은 이 고리에서만 바꾼다."""
        if self._is_live or self._fills_running.is_set() or self._stop.is_set():
            return
        day = local.date()
        requested = self._flush_paper_fills_notice() and self._take_paper_fills(local)
        if opening is None or opening.date() != day or local < opening:
            if requested:
                self._finish_paper_fills("지금 확인할 수 있는 모의 주문이 없어요.")
            return
        in_market = local.time() < _EARLY_FILLS_END
        if not requested and not in_market:
            return
        try:
            state = self._days.read(day)
        except TradingStateError:
            if requested:
                self._finish_paper_fills("모의 주문 상태를 읽지 못해 체결을 확인하지 않았어요.")
            return
        order = state.order or {}
        try:
            done = require_aware(datetime.fromisoformat(order.get("early_fills_from", order["at"])), "order time")
        except (KeyError, TypeError, ValueError):
            done = None
        automatic = (
            order.get("status") == "done" and "early_fills_at" not in order and done is not None
            and opening <= done <= local - _EARLY_FILLS_DELAY and in_market
        )
        if not requested and (not automatic or self._early_fills_no_order == day):
            return
        if not self._paper_order_placed(day, opening, local):
            if automatic:
                self._early_fills_no_order = day
            if requested:
                self._finish_paper_fills("오늘 접수된 모의 주문을 확인하지 못했어요.")
            return
        if automatic:
            try:
                order = {**order, "early_fills_at": local.isoformat()}
                self._days.write(replace(state, order=order), durable=True)
                sync_folder(self._days.path(day).parent)
            except OSError as error:
                _LOG.warning("cannot save the paper fills attempt of %s: %s", day, type(error).__name__)
                if requested:
                    self._finish_paper_fills("모의 체결 확인 시도를 기록하지 못했어요.")
                return
        self._start_paper_fills(day, requested)

    def _paper_order_placed(self, day: date, opening: datetime, local: datetime) -> bool:
        """당일에 증권사 주문 번호를 얻은 모의 회차인지 주문 기록이나 결과에서 확인한다."""
        paths = AccountPaths(self._settings.trading_dir)
        if os.path.lexists(paths.account_file):
            return False
        try:
            records = OrderJournal(paths.folder).records()
        except JournalError:
            return False
        mode = next((entry.get("snapshot") for entry in reversed(records) if entry["type"] == "adopted"), None)
        if not isinstance(mode, dict) or mode.get("mode") != PAPER:
            return False
        run = f"{day}-daily"
        started = any(
            entry["type"] == "run_started" and entry.get("run") == run and entry.get("day") == day.isoformat()
            for entry in records
        )
        if started and any(
            entry["type"] == "placed" and entry.get("run") == run and _broker_order_id(entry.get("order"))
            for entry in records
        ):
            return True
        for path in (paths.results_dir / f"{run}.json", paths.last_result_file):
            try:
                result = _read_result(path, opening)
            except RecursionError:
                continue
            if result is None or result.get("account", PAPER) != PAPER or result.get("dry_run") is not False:
                continue
            if result.get("run_id") != run or datetime.fromisoformat(result["at"]) > local:
                continue
            orders = result.get("orders")
            if isinstance(orders, list) and any(_broker_order_id(order) for order in orders):
                return True
        return False

    def _paper_finished_at(self, day: date, finished: datetime) -> datetime | None:
        """재시작 때 이미 마친 회차라면 장부에 남은 원래 완료 시각을 읽는다."""
        try:
            records = OrderJournal(self._settings.trading_dir).records()
        except JournalError:
            return None
        run = f"{day}-daily"
        for entry in reversed(records):
            if entry["type"] != "run_finished" or entry.get("run") != run:
                continue
            try:
                at = require_aware(datetime.fromisoformat(entry["at"]), "finished time")
                return at if at <= finished and at.astimezone(_KST).date() == day else None
            except (KeyError, TypeError, ValueError, OverflowError):
                return None
        return None

    def _take_paper_fills(self, local: datetime) -> bool:
        try:
            at = self._folder.take_fills_request()
        except (OSError, ValueError) as error:
            _LOG.warning("cannot take the paper fills request: %s", type(error).__name__)
            self._post(f"{PAPER_TAG} 체결 확인 요청을 읽지 못했어요.")
            return False
        if at is None:
            return False
        if at.astimezone(_KST).date() != local.date() or at > local:
            self._finish_paper_fills("오늘 받은 요청만 처리해요. /paper_fills를 다시 보내세요.")
            return False
        return True

    def _finish_paper_fills(self, message: str) -> None:
        self._fills_notice = message
        self._flush_paper_fills_notice()

    def _flush_paper_fills_notice(self) -> bool:
        message = self._fills_notice
        if message is None:
            return True
        if message and not self._post(f"{PAPER_TAG} {message}"):
            return False
        self._fills_notice = ""
        try:
            self._folder.finish_fills_request()
        except OSError as error:
            _LOG.warning("cannot finish the paper fills request: %s", type(error).__name__)
            return False
        self._fills_notice = None
        return True

    def _start_paper_fills(self, day: date, requested: bool) -> None:
        self._fills_running.set()

        def work() -> None:
            message = "모의 체결을 확인하지 못했어요. 주문 접수 기록은 그대로예요."
            try:
                if self._stop.is_set():
                    return
                result = self._run_module(
                    "roboframework.trading", ["fills", "--date", day.isoformat()], _EARLY_FILLS_TIMEOUT, True
                )
                if result.code == 0:
                    message = "모의 체결을 확인했어요. 새로 확인된 체결만 주문 기록에 반영했어요."
                else:
                    _LOG.warning("paper fills refresh of %s ended with code %s", day, result.code)
            except Exception as error:  # noqa: BLE001 - 체결 조회 오류가 주문이나 마감에 영향을 주지 않는다.
                _LOG.warning("paper fills refresh of %s failed: %s", day, type(error).__name__)
            finally:
                try:
                    local = self._local()
                    joined = self._fills_notice is None and local.date() == day
                    if not self._stop.is_set() and (requested or (joined and self._take_paper_fills(local))):
                        self._finish_paper_fills(message)
                finally:
                    self._fills_running.clear()

        try:
            self._background(work)
        except Exception as error:  # noqa: BLE001 - 스레드를 못 띄워도 매매는 그대로다.
            self._fills_running.clear()
            _LOG.warning("cannot start the paper fills refresh of %s: %s", day, type(error).__name__)
            if requested:
                self._finish_paper_fills("모의 체결 확인을 시작하지 못했어요.")

    def _after_close(self, day: date) -> None:
        """장 마감 뒤의 단계를 하고, 실전이면 저녁의 글을 한 번 보낸다."""
        if self._fills_running.is_set():
            return
        try:
            self._run_after_close(day)
        finally:
            if self._is_live:
                self._tell_evening(day)

    def _tell_evening(self, day: date) -> None:
        """실전의 저녁 글(13.15): 끝내 못 한 기록이나 잠긴 것을 그날 한 번 말한다. 보내지 못했으면 다음 tick에 다시 한다."""
        if (day, EVENING_TOLD) in self._told:
            return
        try:
            state = self._days.read(day)
        except TradingStateError:
            return
        if EVENING_TOLD in state.notices:
            return
        step = self._steps.get(day) or state.after_close or {}
        if step.get("status") == "failed":
            text = self._failed_text(day, step)
        else:
            if step.get("status") == "done":
                head = "오늘의 체결은 적었다."
            elif not step.get("attempts") and self._local().time() >= AFTER_CLOSE_END:
                head = "오늘의 체결을 적지 못했다."
            else:
                return
            text = f"[매매] {day} {head}"
            if (told := self._with_lock(text)) == text:
                return
            text = told
        if not self._post(text):
            return
        self._told.add((day, EVENING_TOLD))
        try:
            self._days.write(replace(state, notices=(*state.notices, EVENING_TOLD)))
        except OSError as error:
            _LOG.error("cannot note the evening notice of %s: %s", day, type(error).__name__)

    def _save_step(self, day: date, step: dict[str, Any]) -> None:
        """장 마감 뒤의 진행을 적는다. 실전은 적지 못하면 기억해, tick마다 증권사를 다시 부르지 않는다."""
        try:
            self._days.write(replace(self._days.read(day), after_close=step))
        except (OSError, TradingStateError) as error:
            if not self._is_live:
                raise
            _LOG.error("cannot write the after-close step of %s: %s", day, type(error).__name__)
            self._steps[day] = step
        else:
            self._steps.pop(day, None)

    def _run_after_close(self, day: date) -> None:
        """장 마감 뒤 체결을 적고 투자 이력을 올린다. 실패하면 정한 간격으로 다시 하고 끝내 안 되면 한 번 알린다.

        @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
        """
        try:
            state = self._days.read(day)
        except TradingStateError:
            return  # 주문 단계가 이미 알렸다.
        step = dict(self._steps.get(day) or state.after_close or {})
        if step.get("status") in ("done", "failed"):
            return
        attempts = int(step.get("attempts", 0))
        last = step.get("at")
        if last is not None and self._now() < datetime.fromisoformat(last) + AFTER_CLOSE_RETRY:
            return
        if self._local().time() >= AFTER_CLOSE_END:
            if attempts:
                self._after_close_failed(state, step, attempts)
            # 한 번도 하지 못했으면 알리지 않는다(잠긴 실전은 _tell_evening이 말한다). 다음 거래일의 올리기가 함께 올린다.
            return
        if (
            self._session is not None
            and self._settings.sync_alias is not None
            and "session" not in step
            and self._checking.is_set()
        ):
            # 아침 확인이 도는 중이면 다음 tick으로 미룬다. 두 확인이 겹치면 같은 알림이 두 번 나간다(13.9).
            _LOG.info("waiting for the morning session check before the after-close step of %s", day)
            return
        attempts += 1
        failures: list[str] = []
        if step.get("fills") != 0:
            _LOG.info("recording the fills of %s", day)
            fills = self._run_module(
                "roboframework.trading", ["fills", "--date", day.isoformat(), "--adjust-small-cash"], FILLS_TIMEOUT, True
            )
            step["fills"] = fills.code
            if fills.code == 0:
                for line in fills.stdout.splitlines():
                    if line.startswith(("[자동보정]", "[현금 경고]")):
                        self._post(f"[매매] {day} {line}")
            else:
                is_wrong = fills.code == 1 and fills.last_error_line.startswith(_WRONG_FILLS)
                why = _WRONG_FILLS_TEXT if is_wrong else _command_failure(fills, is_live=self._is_live)
                failures.append(f"체결 적기: {why}")
        output = self._settings.paper_holdings_file
        if not self._is_live and output is not None and step.get("fills") == 0 and "holdings" not in step:
            self._publish_paper_holdings(day, output, step)
        final = False
        alias = self._settings.sync_alias
        if alias is not None and self._session is not None and "session" not in step:
            # 그날 첫 시도에서만 올리기 전에 확인한다(13.9).
            status = self._session.check(BEFORE_SYNC)
            if status == STOPPED:
                return  # 멈춤 신호에 끊겼다. 이 시도는 세지 않고 다음에 켤 때 다시 한다.
            step["session"] = status
        if alias is None:
            step["sync"] = "off"
        elif step.get("session") in SESSION_HUMAN:
            # 사람이 할 일이면 sync도 같은 까닭으로 실패하므로 부르지 않는다. 알림은 확인이 한다.
            step["sync"] = f"skipped: {step['session']}"
        else:
            _LOG.info("uploading the trading history of %s", day)
            sync = self._run_module("roboframework.trading", ["sync", "--alias", alias], SYNC_TIMEOUT, True)
            step["sync"] = sync.code
            if SIGN_IN_HINT in sync.stderr:
                step["login"] = True
                final = True
                failures.append("올리기: 회원 로그인이 풀림")
            elif sync.code == 2:
                final = True
                failures.append(f"올리기: {_command_failure(sync)}")
            elif sync.code != 0:
                failures.append(f"올리기: {_command_failure(sync)}")
        step |= {"attempts": attempts, "at": self._now().isoformat(), "detail": "\n".join(failures)}
        if not failures:
            step["status"] = "done"
            self._save_step(day, step)
            _LOG.info("after-close step of %s is done", day)
            return
        _LOG.warning("after-close attempt %s of %s failed: %s", attempts, day, "; ".join(failures))
        step["status"] = "pending"
        if final or attempts >= AFTER_CLOSE_ATTEMPTS:
            self._after_close_failed(state, step, attempts)
            return
        self._save_step(day, step)

    def _publish_paper_holdings(self, day: date, output: Path, step: dict[str, Any]) -> None:
        """체결 적기가 끝난 날 한 번 시도한다. 조회가 안 되어도 저녁 정산은 이어 간다."""
        step["holdings"] = "attempted"
        try:
            # 정산 중에 다시 띄워도 같은 날 보유를 두 번 읽지 않는다.
            self._save_step(day, step)
            result = self._run_module(
                "roboframework.trading", ["paper-holdings", "--output", str(output)], _PAPER_HOLDINGS_TIMEOUT, True
            )
        except Exception as error:  # noqa: BLE001 - 보유 자료의 실패와 체결·이력의 실패를 나눈다.
            step["holdings"] = "failed"
            _LOG.warning("cannot publish paper holdings of %s: %s", day, type(error).__name__)
            return
        step["holdings"] = "done" if result.code == 0 else "failed"
        if result.code != 0:
            _LOG.warning("paper holdings of %s ended with code %s", day, result.code)

    def _after_close_failed(self, state: TradingDayState, step: dict[str, Any], attempts: int) -> None:
        """그날 장 마감 뒤 단계를 실패로 적고 한 번만 알린다."""
        day = state.day
        step = {**step, "status": "failed", "attempts": attempts}
        self._save_step(day, step)
        if self._is_live:
            self._tell_evening(day)
        else:
            self._post(self._failed_text(day, step))

    def _failed_text(self, day: date, step: Mapping[str, Any]) -> str:
        if step.get("login"):
            text = (
                f"[매매] {day} 투자 이력을 올리지 못했다: 회원 로그인이 풀렸다. "
                "서버에서 다시 로그인한 뒤에는 다음 거래일에 함께 올린다.\n"
                f"{SIGN_IN_COMMAND}"
            )
        else:
            detail = step.get("detail") or "시도할 시간이 지남"
            # 틀린 계좌면 다음 날의 주문 명령도 같은 까닭으로 멈춘다. 그대로 한다고 하지 않는다(13.7.6).
            after = (
                f"고치지 않으면 다음 날 매매도 멈춘다. 계좌 폴더와 {ACCOUNT_ENV}를 본다."
                if _WRONG_FILLS_TEXT in detail
                else "주문과 다음 날 매매는 그대로 한다."
            )
            if self._is_live:
                from roboframework.services.trading_live import trouble_text

                after = trouble_text(self._settings.trading_dir)
            text = f"[매매] {day} 장 마감 뒤 기록을 마치지 못했다({step['attempts']}번 시도). {after}\n{detail}"
        return text

    def _copy_problem(self, state: TradingDayState) -> str | None:
        """미리 보기 전에 사본을 본다. 없으면 옛 상태 파일, 해시가 다르면 바뀜이다. 괜찮으면 None이다."""
        if "copy" not in (state.targets or {}):
            return OLD_STATE_REASON
        if not self._targets_unchanged(state):
            return "목표 파일이 목표를 받은 뒤 바뀜"
        problem = another_account(self._copy_file(state.day), self._settings.account)
        return None if problem is None else f"목표 파일이 {problem}"

    def _targets_unchanged(self, state: TradingDayState) -> bool:
        """목표 파일이 목표를 받을 때 잰 SHA-256과 같은지. 값이 없거나 잴 수 없으면 아니다."""
        targets = state.targets or {}
        expected = targets.get("sha256")
        copy = targets.get("copy")
        return isinstance(expected, str) and isinstance(copy, str) and _sha256(Path(copy)) == expected

    def _copy_file(self, day: date) -> Path:
        return self._settings.trading_dir / "service" / "targets" / f"{day}.json"

    def _preview_file(self, day: date, request_id: str) -> Path:
        """요청마다 따로 된 미리 보기 파일(13.4)."""
        return self._settings.trading_dir / "service" / "previews" / f"{day}-{request_id}.json"

    def _approval(self, state: TradingDayState) -> str:
        if not state.confirmation or "request_id" not in state.confirmation:
            return "expired"
        answer = self._folder.read_answer(state.confirmation["request_id"])
        if answer is None or answer.expired:
            return "expired"
        return "approved" if answer.decision == "approved" else "rejected"

    def _result_text(
        self, day: date, result: CommandResult, started: datetime, *, record: dict[str, Any] | None = None,
    ) -> str:
        if record is None:
            record = _read_result(self._settings.trading_dir / "last_result.json", started)
        code = result.code if result.code is not None else "없음(시간 초과)"
        clean = self._clean
        if record is None:
            reason = clean(result.last_error_line) if result.last_error_line else "결과 파일이 없음"
            text = f"[매매] {day} 주문 결과: 끝나지 못함 (종료 코드 {code})\n{reason}"
            if self._is_live:
                from roboframework.services.trading_live import trouble_text

                text += f"\n주문이 나갔을 수 있어요. {trouble_text(self._settings.trading_dir)}"
            return text
        lines = [f"[매매] {day} 주문 결과: {record.get('status')} (종료 코드 {code})"]
        if record.get("status") == WRONG_ACCOUNT:
            lines.append(f"{WRONG_ACCOUNT_TEXT}. 저절로 풀리지 않으니 계좌 폴더와 목표 폴더, {ACCOUNT_ENV}를 본다.")
        refusal = self._lock_refusal() if self._is_live else None
        locked = _locked_text(
            record.get("status"), record.get("stopped"), record.get("message"),
            is_locked=not self._is_live or refusal is not None, trading_dir=self._settings.trading_dir,
        )  # fmt: skip
        if self._is_live and locked is None and record.get("status") == ALREADY_RAN:
            from roboframework.services.trading_live import ALREADY_RAN_TEXT, trouble_text

            lines.append(f"{ALREADY_RAN_TEXT} {trouble_text(self._settings.trading_dir)}")
        if locked is not None:
            lines.append(locked)  # 까닭이 메시지를 대신한다
        elif record.get("status") == LIVE_REFUSED:
            lines.append(f"{LIVE_REFUSED_TEXT}. 까닭은 아래의 메시지다.")
        if record.get("message") and locked is None:
            lines.append(f"메시지: {clean(str(record['message'])) if self._is_live else record['message']}")
        refused = [item for item in record.get("decisions") or [] if not item.get("approved", True)]
        lines += loss_notes(
            [str(reason) for item in refused for reason in item.get("reasons") or []], _FREED_AFTER_RUN, is_past=True
        )
        split = _split_lines(record)
        for order in record.get("orders") or []:
            if (whole := _whole_name(order)) is not None:
                lines += split.pop(whole, [])
                continue
            lines.append(
                f"주문 {order.get('symbol')} {order.get('side')} {order.get('quantity')}: "
                f"{order.get('status')}"
            )
        for decision in record.get("decisions") or []:
            if not decision.get("approved", True):
                if (whole := _whole_name(decision)) is not None:
                    lines += split.pop(whole, [])
                    continue
                if decision.get("unsplittable") is True and decision.get("side") == "sell":
                    lines.append(
                        f"오늘 못 판 {decision.get('symbol')} sell {decision.get('quantity')}: "
                        f"{unsplittable_text(decision.get('reasons') or [])}."
                    )
                    continue
                if is_put_off(decision.get("side"), decision.get("quantity"), decision.get("reasons") or []):
                    lines.append(
                        f"오늘 못 판 {decision.get('symbol')} {decision.get('side')} {decision.get('quantity')}: "
                        f"{limit_text(decision['reasons'])}.{_later(record)}"
                    )
                    continue
                reasons = reason_names(decision.get("reasons") or [])
                lines.append(
                    f"거부 {decision.get('symbol')} {decision.get('side')} "
                    f"{decision.get('quantity')}: {reasons}"
                )
        for left in split.values():  # 하나도 내지 못한 나눈 매도
            lines += left
        for issue in record.get("issues") or []:
            detail = clean(str(issue.get("detail"))) if self._is_live else issue.get("detail")
            lines.append(f"문제 {issue.get('kind')} {issue.get('symbol') or '-'}: {detail}")
        if result.code not in (0, 3) and result.last_error_line:
            lines.append(clean(result.last_error_line))
        text = "\n".join(lines)
        return text if locked is not None or record.get("status") == ALREADY_RAN else self._with_lock(text)

    # ---- 도움 ----

    def _post(self, text: str, **offer: Any) -> bool:
        """알림을 보낼 함에 둔다. 두지 못했으면 거짓이다. offer는 봇이 달 버튼이다(14.8.4, 14.12)."""
        if self._is_live:
            text = self._live_text(text)
        elif text.startswith(f"{LIVE_TAG} "):
            text = account_tag(self._settings.trading_dir) + text[len(LIVE_TAG) :]
        try:
            self._folder.post_text(text, **offer)
        except OSError as error:
            _LOG.error("cannot leave a notice in the telegram folder: %s", type(error).__name__)
            return False
        finally:
            _LOG.info("notice: %s", text.splitlines()[0])
        return True

    @property
    def _is_live(self) -> bool:
        return self._settings.account == LIVE

    def _lock_refusal(self) -> str | None:
        """실전이 스스로 잠겨 있으면 엔진의 까닭(13.15). 실전에서만 부른다."""
        from roboframework.services.trading_live import lock_refusal

        return lock_refusal(self._settings.trading_dir)

    def _with_lock(self, text: str) -> str:
        """실전이 잠겨 있고 글이 아직 말하지 않았으면 잠긴 것을 뒤에 붙인다. 모의의 글은 그대로다."""
        if not self._is_live or (refusal := self._lock_refusal()) is None:
            return text
        from roboframework.services.trading_live import locked_notice

        return f"{text}\n{locked_notice(refusal, self._settings.trading_dir)}"

    def _clean(self, line: str) -> str:
        """실전이면 오류 줄의 계좌번호와 키 꼴을 가리고 자른다. 모의의 줄은 그대로다."""
        if not self._is_live:
            return line
        from roboframework.services.trading_live import clean_line

        return clean_line(line)

    def _tag(self) -> str:
        """메시지의 머리말. 실전으로 정한 서비스는 주문 기록이 아직 없어도 실전이다(13.15)."""
        if self._is_live:
            from roboframework.services.trading_live import LIVE_HEAD

            return LIVE_HEAD
        return account_tag(self._settings.trading_dir)

    def _live_permit(self, day: date) -> Any:
        from roboframework.services.trading_live import live_permit_decision

        return live_permit_decision(self._environ, self._now(), day, self._calendar)

    def _end_live_permit_refused(self, state: TradingDayState, refusal: str) -> TradingDayState:
        from roboframework.services.trading_live import LIVE_HEAD, LIVE_PERMIT_REFUSED

        ended = replace(state, order={"status": "skipped", "detail": LIVE_PERMIT_REFUSED})
        return self._end_day(ended, self._with_lock(f"{LIVE_HEAD} {state.day} {refusal}"))

    def _live_text(self, text: str) -> str:
        """실전 서비스의 글은 모두 실전의 글머리로 시작한다(13.15)."""
        from roboframework.services.trading_live import LIVE_HEAD

        return text if text.startswith(LIVE_HEAD) else f"{LIVE_HEAD} {text.removeprefix(f'{LIVE_TAG} ')}"

    def _tell_once(self, day: date, key: str, text: str) -> None:
        if (day, key) in self._told:
            return
        self._told.add((day, key))
        self._post(text)

    @property
    def _mode(self) -> AccountMode:
        # 정하지 않으면 모의다. 스위치 파일이 없을 때의 뜻이 계좌마다 다르다(모의는 켜짐, 실전은 꺼짐).
        return AccountMode(self._settings.account or PAPER)

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")

    def _local(self) -> datetime:
        return self._now().astimezone(_KST)

    def _seconds_until_deadline(self) -> float:
        return (self._deadline - self._now()).total_seconds()


def _clock_text(value: object) -> str:
    """ISO 시각을 한국 시각의 `HH:MM`으로. 읽지 못하면 "마지막 시각"이다."""
    try:
        return datetime.fromisoformat(str(value)).astimezone(_KST).strftime("%H:%M")
    except (TypeError, ValueError):
        return "마지막 시각"


def _run_in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="trading-background", daemon=True).start()


def account_tag(trading_dir: Path) -> str:
    """머리말. 주문 기록의 마지막 adopted 줄의 계좌 종류로 정하고, 모르면 UNKNOWN_TAG다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    mode = None
    try:
        with (trading_dir / JOURNAL_FILE_NAME).open(encoding="utf-8") as stream:
            for line in stream:
                if '"adopted"' not in line:
                    continue
                record = json.loads(line)
                if isinstance(record, dict) and record.get("type") == "adopted":
                    snapshot = record.get("snapshot")
                    mode = snapshot.get("mode") if isinstance(snapshot, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return UNKNOWN_TAG
    return _TAGS.get(mode, UNKNOWN_TAG) if isinstance(mode, str) else UNKNOWN_TAG


def _copy_targets(source: Path, copy: Path) -> str | None:
    """원본을 한 번 읽어 사본에 권한 600으로 쓰고 그 내용의 SHA-256을 돌려준다. 못 하면 None이다."""
    try:
        content = source.read_bytes()
        copy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=copy.parent, prefix=".targets-", suffix=".part")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
            os.replace(temporary, copy)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as error:
        _LOG.error("cannot copy the targets file: %s", type(error).__name__)
        return None
    return hashlib.sha256(content).hexdigest()


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _is_plain_file_name(name: object) -> bool:
    """경로 구분자나 `..` 없는 파일 이름인지. 결과 파일이 목표 폴더 밖을 가리키지 못하게 한다."""
    return (
        isinstance(name, str)
        and name not in ("", ".")
        and ".." not in name
        and "/" not in name
        and "\\" not in name
        and "\0" not in name
    )


def _moment(at: datetime) -> str:
    return at.astimezone(_KST).strftime("%m-%d %H:%M")


@dataclass(frozen=True, slots=True, kw_only=True)
class _Ended:
    """그만두기로 한 날. `text`는 아직 알리지 못한 글이고, 알렸으면 None이다(13.5.3)."""

    state: TradingDayState
    text: str | None
    can_resume: bool
    until: datetime


def _write_problem(error: Exception) -> str:
    """기록을 쓰지 못한 까닭. 경로는 싣지 않는다."""
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
        return "디스크 자리 부족"
    return type(error).__name__


def _order_started(state: TradingDayState) -> bool:
    return (state.order or {}).get("status") == "started"


def _whole_name(item: Mapping[str, Any]) -> str | None:
    """나눠 판 매도의 조각이면 나누기 앞의 이름. 아니면 None이다."""
    name = item.get("client_order_id")
    if not isinstance(name, str) or "." not in name:
        return None
    whole = parent_order_id(name)
    return None if whole == name else whole


def _split_lines(record: Mapping[str, Any]) -> dict[str, list[str]]:
    """나눠 판 매도마다 결과 알림의 줄(13.5). 나눈 것이 없으면 비었다."""
    orders: dict[str, list[Mapping[str, Any]]] = {}
    decisions: dict[str, list[Mapping[str, Any]]] = {}
    for found, items in ((orders, record.get("orders") or []), (decisions, record.get("decisions") or [])):
        for item in items:
            if (whole := _whole_name(item)) is not None:
                found.setdefault(whole, []).append(item)
    lines = {}
    for whole in dict.fromkeys([*orders, *decisions]):
        placed, judged = orders.get(whole, []), decisions.get(whole, [])
        first = (placed or judged)[0]
        about = f"{first.get('symbol')} {first.get('side')}"
        told = []
        if placed:
            counts: dict[str, int] = {}
            for order in placed:
                counts[str(order.get("status"))] = counts.get(str(order.get("status")), 0) + 1
            shown = ", ".join(f"{status} {n}" for status, n in counts.items())
            told.append(f"주문 {about} {_quantity(placed)} (주문 {len(placed)}개로 나눔): {shown}")
        names = {order.get("client_order_id") for order in placed}
        lost = [item for item in judged if item.get("approved", True) and item.get("client_order_id") not in names]
        if lost:
            # 내지 않았거나 답을 모르는 것이다. 어느 쪽인지는 결과 파일이 가르지 않는다.
            told.append(f"{'- ' if placed else f'주문 {about}: '}낸 기록이 없는 주문 {len(lost)}개, {_quantity(lost)}주")
        refused = [item for item in judged if not item.get("approved", True)]
        if refused:
            reasons = list(dict.fromkeys(str(reason) for item in refused for reason in item.get("reasons") or []))
            if not placed and not lost:
                told.append(f"거부 {about} {_quantity(refused)}: {', '.join(reasons)}")
            else:
                later = _later(record) if goes_on(reasons) else ""
                told.append(f"- 오늘 못 판 {_quantity(refused)}주: {limit_text(reasons)}.{later}")
        lines[whole] = told
    return lines


def _later(record: Mapping[str, Any]) -> str:
    # 멈춘 날에는 저절로 이어지지 않는다. 사람이 풀어야 다음 거래일의 회차가 돈다.
    start = {"halted": "긴급 정지를 풀면 ", "auto_off": "자동 투자를 다시 켜면 "}.get(str(record.get("status")), "")
    return f" {start}다음 거래일에 다시 셈해 이어 판다."


def _quantity(items: Sequence[Mapping[str, Any]]) -> str:
    try:
        return f"{sum((Decimal(str(item.get('quantity'))) for item in items), Decimal(0)).normalize():f}"
    except ArithmeticError:
        return "?"


def _locked_text(
    status: object, stopped: object, message: object, *, is_locked: bool = True, trading_dir: Path | None = None
) -> str | None:
    """실전이 스스로 잠근 것의 글(13.15). 모의의 결과에는 없는 것이라 실전의 모듈도 가져오지 않는다."""
    if stopped is None and status != LIVE_REFUSED:
        return None
    from roboframework.services.trading_live import locked_text

    return locked_text(stopped, message, is_locked=is_locked, trading_dir=trading_dir)


def _approval_summary(preview: OrderPreview, render: Callable[[OrderPreview], str]) -> tuple[str, str | None]:
    """위험 관리와 주문을 모두 담은 원래 요약이 들어갈 때만 현금 한 줄을 따로 보낼 수 있다."""
    try:
        return render(preview), None
    except (PreviewError, ValueError):
        if preview.cash_warning is None:
            raise
        return render(replace(preview, cash_warning=None)), preview.cash_warning


def _dry_run_failure(result: CommandResult, *, is_live: bool = False) -> str:
    # 이 두 상태는 오류 출력이 비고 표준 출력의 첫 줄에만 상태가 있다.
    first, _, rest = result.stdout.partition("\n")
    if result.code == 1 and f": {WRONG_ACCOUNT} " in first:
        return WRONG_ACCOUNT_TEXT
    if result.code == 1 and f": {LIVE_REFUSED} " in first:
        why = next((line for line in rest.splitlines() if line.startswith("message: ")), "").removeprefix("message: ")
        if is_live and why:
            from roboframework.services.trading_live import LOCKED_MESSAGE, clean_line

            # 엔진이 까닭 뒤에 이어 적은 잠금은 부르는 쪽이 파일을 보고 우리말로 붙인다.
            why = clean_line(why.partition(f"; {LOCKED_MESSAGE}")[0])
        return _locked_text(LIVE_REFUSED, None, why) or LIVE_REFUSED_TEXT + (f": {why}" if why else "")
    if is_live and result.code == 1 and first.startswith("run "):
        pattern = _EXPLAIN_FORMATS.get(first.partition(": ")[2])
        if pattern is not None:
            notes = [line.removeprefix("explain: ") for line in rest.split("\n") if line.startswith("explain: ")]
            if len(notes) == 1 and (found := pattern.fullmatch(notes[0])):
                from roboframework.services.trading_live import _CAUSE_LIMIT, clean_line

                # 줄 번호가 8자리 이상이면 날짜처럼 보이는 계좌와 구별할 수 없다. 회차의 날짜에는 붙임표가 있다.
                note = re.sub(r"[0-9]{8,}", "(가림)", notes[0])
                if len(note) > _CAUSE_LIMIT and (runs := found.groupdict().get("runs")):
                    first_run, *others = runs.split(", ")
                    note = note.replace(runs, f"{first_run} 외 {len(others)}회차", 1)
                return clean_line(note)
    return _command_failure(result, is_live=is_live)


def _command_failure(result: CommandResult, *, is_live: bool = False) -> str:
    if result.code is None:
        return "시간 안에 끝나지 않음"
    line = result.last_error_line
    if line and is_live:
        from roboframework.services.trading_live import clean_line

        line = clean_line(line)
        return line if result.code == 1 else f"{line} (종료 코드 {result.code})"
    return f"종료 코드 {result.code}" + (f", {line}" if line else "")


def _read_result(path: Path, started: datetime) -> dict[str, Any] | None:
    """이번 회차가 쓴 결과 파일. 아니면 None이다."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(record["at"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return None
    if at.utcoffset() is None or at < started:
        return None
    return record if isinstance(record, dict) else None


def _unpaid_amount(value: object) -> Decimal | None:
    if not isinstance(value, str) or len(value) > 80 or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", value) is None:
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount > 0 else None


def _result_unpaid(record: Mapping[str, Any]) -> Decimal | None:
    return _unpaid_amount(record.get("unpaid")) if record.get("orders") == [] else None


def _unpaid_text(day: date, amount: Decimal) -> str:
    return (
        f"{PAPER_TAG} {day} 원화 미수금 {amount:,}원이 확인돼 오늘은 매수·매도 주문을 내지 않았다. "
        "증권사 앱에서 D+2 예수금을 확인한다."
    )


def _broker_order_id(order: object) -> bool:
    order_id = order.get("order_id") if isinstance(order, dict) else None
    return isinstance(order_id, str) and bool(order_id.strip())
