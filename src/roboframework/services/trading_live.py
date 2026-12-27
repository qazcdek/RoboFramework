"""실전 매매 서비스의 글, 요청의 이름과 파일, 뜨면 안 되는 설정. 실전 서비스는 아직 뜨지 않는다.

@doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
"""

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.broker import AccountMode, OrderSide
from roboframework.market import Market
from roboframework.marketdata.files import write_private_file
from roboframework.notify.live import LIVE_HEAD, LiveOrder, _one_line, live_approval, live_not_approved
from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME, RiskSettingsError, load_settings
from roboframework.services.halt_place import is_outside
from roboframework.services.order_preview import OrderPreview
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_guard import ASK_DAYS_AFTER_CHANGE, live_request_id

if TYPE_CHECKING:
    from roboframework.services.trading import TradingServiceSettings

__all__ = [
    "AUTO_OFF_LIVE_TEXT", "LIVE_HEAD", "approval_text", "live_not_approved", "live_problems", "live_request_id",
    "locked_text", "service_problems", "trouble_text", "write_request",
]  # fmt: skip

LIVE_HALT_DIR_ENV = "ROBOFRAMEWORK_LIVE_HALT_DIR"
AUTO_OFF_LIVE_TEXT = "자동 투자가 꺼져 있어 주문하지 않았다. 실전은 컴퓨터의 명령으로만 켠다."

# 스스로 잠긴 뒤의 회차가 `live_refused`로 끝날 때 메시지의 앞(trading/live_stop.py의 글).
LOCKED_MESSAGE = "live trading is locked"
_UNTIL_CLEAR = "까닭을 본 뒤 `live clear`를 하기 전에는 다음 날에도 주문하지 않아요."
_CAUSE_LIMIT = 300
_LOCKED_SINCE = re.compile(r"live trading is locked since (\S+): (.*)", re.DOTALL)
_LOCKED_UNFINISHED = re.compile(r"live trading is locked: (\S+) started at (\S+) and did not finish")


def locked_text(stopped: object, message: object) -> str | None:
    """실전이 이번에 스스로 잠갔거나(stopped) 이미 잠겨 거절했을(message) 때의 글. 둘 다 아니면 None이다.

    까닭은 계좌번호와 키 꼴을 가린 뒤 자른다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    if isinstance(stopped, str):
        return f"실전이 스스로 잠겼어요. {_UNTIL_CLEAR}\n까닭: {_cause(stopped)}"
    if not isinstance(message, str) or not message.startswith(LOCKED_MESSAGE):
        return None
    return f"실전이 스스로 잠긴 채라 주문하지 않았어요. {_UNTIL_CLEAR}\n까닭: {_locked_cause(message)}"


def trouble_text(trading_dir: Path) -> str:
    """실전의 주문 명령이나 체결 적기가 끝나지 못한 뒤의 글. 잠금 파일을 보고 잠겼는지와 할 일을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.trading.live_stop import LiveStop

    look = "증권사 앱에서 오늘의 주문과 체결을 확인하세요."
    refusal = LiveStop(AccountPaths(trading_dir)).refusal()
    if refusal is None:
        return f"{look} 실전은 잠기지 않았어요. 다음 거래일의 회차가 주문하기 앞에 기록과 증권사를 다시 견줘요."
    return f"실전이 잠겨 있어요. {look} {_UNTIL_CLEAR}\n까닭: {_locked_cause(refusal)}"


def _locked_cause(message: str) -> str:
    if found := _LOCKED_UNFINISHED.fullmatch(message):
        risk = "" if found[1].startswith("fills-") else " 그때 주문이 나갔을 수 있어요."
        return f"{_when(found[2])}에 시작한 {_cause(found[1])} 이 끝나지 않은 채 남았어요.{risk}"
    if found := _LOCKED_SINCE.fullmatch(message):
        return f"{_when(found[1])}에 잠김, {_cause(found[2])}"
    return _cause(message.removeprefix(LOCKED_MESSAGE).removeprefix(": "))


def _cause(text: str) -> str:
    line = _one_line(text) or "적지 않음"
    return line if len(line) <= _CAUSE_LIMIT else line[:_CAUSE_LIMIT] + "…"


def _when(text: str) -> str:
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return "알 수 없는 때"
    return f"{at.astimezone(Market.KR.timezone):%m-%d %H:%M}" if at.tzinfo is not None else "알 수 없는 때"


def service_problems(settings: "TradingServiceSettings") -> list[str]:
    """실전 서비스가 켜면 안 되는 기능 가운데 켜진 것의 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    found = {
        "ROBOFRAMEWORK_TELEGRAM_FEEDBACK is on: texts must not change live orders": settings.feedback,
        "ROBOFRAMEWORK_SYNC_ALIAS is set: the live history is not uploaded": settings.sync_alias is not None,
        "ROBOFRAMEWORK_BUNDLE_SETTLE is on: that is for the paper account": settings.bundle_settle,
    }
    return [problem for problem, is_on in found.items() if is_on]


def live_problems(settings: "TradingServiceSettings", environ: Mapping[str, str]) -> list[str]:
    """실전 서비스가 뜨면 안 되는 까닭 모두: 켜면 안 되는 기능과, 봇의 정지 파일을 보지 않는 한도 파일.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    problems = service_problems(settings)
    halts = environ.get(LIVE_HALT_DIR_ENV, "").strip()
    if not halts:
        return [*problems, f"{LIVE_HALT_DIR_ENV} is not set, so /halt of the bot may not stop this account"]
    try:
        watched = load_settings(settings.risk_settings).halt_file
    except RiskSettingsError:
        return [*problems, "the risk settings cannot be read, so the halt file is unknown"]
    if watched != Path(halts) / DEFAULT_HALT_FILE_NAME:
        problems.append(f"the halt file of the risk settings is not {DEFAULT_HALT_FILE_NAME} of {LIVE_HALT_DIR_ENV}")
    if is_outside(settings.risk_settings):
        problems.append("the halt file is outside the folder of the risk settings")
    return problems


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
    return live_approval(day, expires_at, orders, changed_day=shown)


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
