"""실전 매매 서비스의 글, 요청의 이름과 파일, 뜨면 안 되는 설정. 실전 서비스는 아직 뜨지 않는다.

@doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
"""

import json
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.broker import AccountMode, OrderSide
from roboframework.marketdata.files import write_private_file
from roboframework.notify.live import LIVE_HEAD, LiveOrder, live_approval, live_not_approved
from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME, RiskSettingsError, load_settings
from roboframework.services.halt_place import is_outside
from roboframework.services.order_preview import OrderPreview
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_guard import ASK_DAYS_AFTER_CHANGE, live_request_id

if TYPE_CHECKING:
    from roboframework.services.trading import TradingServiceSettings

__all__ = [
    "AUTO_OFF_LIVE_TEXT", "LIVE_HEAD", "approval_text", "live_not_approved", "live_problems", "live_request_id", "service_problems",
    "write_request",
]  # fmt: skip

LIVE_HALT_DIR_ENV = "ROBOFRAMEWORK_LIVE_HALT_DIR"
AUTO_OFF_LIVE_TEXT = "자동 투자가 꺼져 있어 주문하지 않았다. 실전은 컴퓨터의 명령으로만 켠다."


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
