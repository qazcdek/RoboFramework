"""한국투자증권 실전 계좌의 BrokerClient 구현. 조회하고, 코드 안의 상수가 풀렸을 때만 주문하고 취소한다.

실전 계좌의 거래 코드는 이 모듈에만 둔다. 주문의 자물쇠는 요청을 만들기 앞과 보내기 바로 앞에서 본다.

@doc: knowledge/semantic/design/Connectors.md#56-한국투자증권-실전-계좌
@doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
"""

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable
from pathlib import Path

from roboframework.broker.client import AccountMode, Order, OrderRequest, OrderSide
from roboframework.broker.kis_account import (
    KST,
    KisBrokerError,
    KisQueryCodes,
    UnsupportedOrderError,
    optional,
    read_named,
    split_account,
)
from roboframework.broker.kis_orders import KisOrderAccount, KisOrderCodes
from roboframework.market import require_aware
from roboframework.marketdata.http import HttpRequest, require_callable
from roboframework.marketdata.kis import KisEnvironment, KisReply, KisSession

_LOG = logging.getLogger(__name__)

_QUERIES = KisQueryCodes(balance="TTTC8434R", buyable="TTTC8908R", orders="TTTC0081R")
# 실전 계좌 연결이 보낼 수 있는 조회(방법, 거래 ID, 경로) 전부.
# @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
LIVE_ACCOUNT_QUERIES: frozenset[tuple[str, str, str]] = _QUERIES.calls

_ORDERS = KisOrderCodes(buy="TTTC0012U", sell="TTTC0011U", cancel="TTTC0013U")
# 자물쇠가 모두 풀렸을 때만 보내는 주문과 취소 전부. 조회의 표에는 넣지 않는다.
# @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
LIVE_ORDER_CALLS: frozenset[tuple[str, str, str]] = _ORDERS.calls
# 허가의 단계마다 보낼 수 있는 거래 ID. 여기 없는 단계(read 등)는 아무것도 보내지 못한다.
_PERMITTED: dict[str, frozenset[str]] = {
    "ask": frozenset({_ORDERS.buy, _ORDERS.sell, _ORDERS.cancel}),
    "run": frozenset({_ORDERS.buy, _ORDERS.sell, _ORDERS.cancel}),
    "sell": frozenset({_ORDERS.sell, _ORDERS.cancel}),
}

APP_KEY_NAME = "KIS_LIVE_ORDER_APP_KEY"
APP_SECRET_NAME = "KIS_LIVE_ORDER_APP_SECRET"
ACCOUNT_NAME = "KIS_LIVE_ORDER_ACCOUNT_NO"
# 토큰 파일에 적는 주인.
_TOKEN_OWNER_NAME = "live-account"
_TOKEN_PATH = "/oauth2/tokenP"


class LiveOrderRefusedError(UnsupportedOrderError):
    """자물쇠가 실전 주문이나 취소를 막았다. 그 주문이나 취소는 나가지 않았다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """


def _is_released() -> bool:
    """코드 안의 상수가 정확히 True인가. 부를 때마다 새로 보고, 읽지 못하면 거짓이다."""
    try:
        from roboframework.trading.live_release import LIVE_ORDERS_RELEASED
    except Exception:
        return False
    return LIVE_ORDERS_RELEASED is True


def _no_permit() -> None:
    return None


def _check_order_lock(tr_id: object, permit: Callable[[], str | None]) -> None:
    """이 거래 ID의 주문이나 취소를 지금 보내도 되는지 상수와 허가를 새로 본다. 안 되면 예외다."""
    if not _is_released():
        raise LiveOrderRefusedError("live orders are not released in the code; the order was not sent")
    try:
        level = permit()
    except Exception as error:
        # 원인 예외의 글에 값이 있을 수 있으므로 종류만 적는다.
        raise LiveOrderRefusedError(
            f"cannot read the live permit ({type(error).__name__}); the order was not sent"
        ) from None
    if not isinstance(level, str) or level not in _PERMITTED:
        raise LiveOrderRefusedError("there is no live permit to order; the order was not sent")
    if tr_id not in _PERMITTED[level]:
        raise LiveOrderRefusedError(f"the live permit ({level}) does not allow this order; the order was not sent")


class _LiveAccountSession(KisSession):
    """실전 계좌의 연결. 시세 표 대신 계좌 조회 표를 쓰고, 다른 연결의 토큰 파일을 건드리지 않는다."""

    _live_queries = LIVE_ACCOUNT_QUERIES
    # 구현이 만든 뒤에 넣는다. 넣지 않으면 허가가 없다.
    order_permit: Callable[[], str | None] = staticmethod(_no_permit)

    def __init__(self, *, app_key: str, **options: object) -> None:
        super().__init__(app_key=app_key, **options)  # type: ignore[arg-type]
        # 같은 키로 만든 시세 연결의 토큰과도 섞이지 않게 표시를 따로 둔다.
        self._fingerprint = hashlib.sha256(f"LIVE-ACCOUNT:{app_key}".encode()).hexdigest()

    def _is_allowed(self, asked: tuple[str, str, str]) -> bool:
        return super()._is_allowed(asked) or (asked in LIVE_ORDER_CALLS and _is_released())

    def _before_send(self, request: HttpRequest) -> None:
        # call을 거치지 않은 요청과, 기다리거나 다시 보내는 사이에 잠긴 것도 여기서 막는다.
        # 주소를 풀어 읽지 않고 글자 그대로 견준다. 인자(?)는 조회에만 붙을 수 있다.
        address = request.url.partition("?")[0] if request.method == "GET" else request.url
        home = KisEnvironment.LIVE.domain
        if not address.startswith(home + "/"):
            raise LiveOrderRefusedError("this request is not for the live server; it was not sent")
        tr_id = request.headers.get("tr_id")
        asked = (request.method, tr_id, address.removeprefix(home))
        if asked in LIVE_ACCOUNT_QUERIES:
            return
        if asked == ("POST", None, _TOKEN_PATH):
            super()._before_send(request)
            return
        if asked not in LIVE_ORDER_CALLS or self.environment is not KisEnvironment.LIVE:
            raise LiveOrderRefusedError("this request is not in the live tables; it was not sent")
        _check_order_lock(tr_id, self.order_permit)

    def _is_foreign_token(self, stored: object) -> bool:
        # 자기 것이 확실한 파일만 쓰고 덮고 지운다. 읽지 못하는 파일도 남의 것으로 본다.
        return not (
            isinstance(stored, dict)
            and stored.get("owner") == _TOKEN_OWNER_NAME
            and stored.get("key_fingerprint") == self._fingerprint
        )

    def _token_text(self, token: object) -> str:
        return json.dumps({**json.loads(super()._token_text(token)), "owner": _TOKEN_OWNER_NAME})  # type: ignore[arg-type]


class KisLiveBroker(KisOrderAccount):
    """한국투자증권 실전 계좌 하나. allow_live가 거짓이면 조회도 하지 않고, 자물쇠가 잠겨 있으면 주문과 취소를 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#561-만들기
    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """

    _codes = _QUERIES
    _order_codes = _ORDERS
    _environment = KisEnvironment.LIVE
    _allowed = LIVE_ACCOUNT_QUERIES
    _session_type = _LiveAccountSession
    _log = _LOG
    # 증권사 앱의 주문은 대체거래소로도 가므로 거래소를 모두 묻는다.
    _exchange = "ALL"
    _balance_page = 50
    _orders_page = 100
    _strict = True

    def __init__(
        self,
        *,
        order_permit: Callable[[], str | None] | None = None,
        order_journal_path: str | os.PathLike[str] | None = None,
        **options: object,
    ) -> None:
        if order_journal_path is not None and not isinstance(order_journal_path, str | os.PathLike):
            raise TypeError(f"order_journal_path must be a path, got {type(order_journal_path).__name__}")
        self._journal_path = None if order_journal_path is None else Path(order_journal_path)
        self._order_permit = require_callable(order_permit, "order_permit") or _no_permit
        super().__init__(**options)  # type: ignore[arg-type]
        self._session.order_permit = self._order_permit  # type: ignore[attr-defined]

    @classmethod
    def from_env(
        cls,
        *,
        token_path: str | os.PathLike[str],
        lookup: Callable[[str], str | None],
        **options: object,
    ) -> "KisLiveBroker":
        """lookup으로 정한 이름의 키를 읽어 만든다. 키를 스스로 찾지 않으므로 lookup은 기본값이 없다.

        @doc: knowledge/semantic/design/Connectors.md#561-만들기
        """
        account_number, product_code = split_account(read_named(lookup, ACCOUNT_NAME), ACCOUNT_NAME)
        return cls(
            app_key=read_named(lookup, APP_KEY_NAME),
            app_secret=read_named(lookup, APP_SECRET_NAME),
            account_number=account_number,
            product_code=product_code,
            token_path=token_path,
            **options,  # type: ignore[arg-type]
        )

    def __repr__(self) -> str:
        return f"KisLiveBroker(mode={AccountMode.LIVE.name})"

    @property
    def mode(self) -> AccountMode:
        """실전 주소에만 연결하므로 늘 LIVE다."""
        return AccountMode.LIVE

    def _call(self, tr_id: str, path: str, **options: object) -> KisReply:
        # 공개 메서드를 거치지 않은 조회도 허락 없이는 보내지 않는다.
        self._ensure_usable()
        reply = super()._call(tr_id, path, **options)
        self._check_status(tr_id, reply)
        return reply

    def _get_open_orders(self) -> Iterable[Order]:
        # 앱에서 정정한 주문은 새 번호의 줄에 남으므로 정정 줄까지 모두 본다.
        today = require_aware(self._clock(), "clock()").astimezone(KST).date()
        return tuple(item.order for item in self._get_day_orders(today) if item.order.status.is_open)

    def _place_order(self, request: OrderRequest) -> Order:
        codes = self._order_codes
        self._check_lock(codes.sell if request.side is OrderSide.SELL else codes.buy)
        return super()._place_order(request)

    def _cancel_order(self, order_id: str) -> Order:
        # 긴급 정지는 보지 않는다. 상수와 허가는 주문과 똑같이 본다.
        self._check_lock(self._order_codes.cancel)
        return super()._cancel_order(order_id)

    def _check_lock(self, tr_id: str) -> None:
        _check_order_lock(tr_id, self._order_permit)
        if self._journal_path is None:
            raise LiveOrderRefusedError("there is no order journal; the order was not sent")

    def _find_today_order(self, order_id: str) -> tuple[Order, dict[str, object]]:
        today = require_aware(self._clock(), "clock()").astimezone(KST).date()
        for item, row in self._day_orders_and_rows(today):
            if item.order.order_id != order_id:
                continue
            ours = (today.strftime("%Y%m%d"), order_id) in self._journal_index()
            # 우리 주문은 KRX로만 낸다. 앱에서 다른 거래소로 낸 주문을 KRX의 것으로 취소하지 않는다.
            exchange = optional({name.lower(): value for name, value in row.items()}, "excg_id_dvsn_cd")
            if not ours and exchange != "KRX":
                raise UnsupportedOrderError(f"order {order_id} is not known to be a KRX order; cancel it in the broker's app")
            return item.order, row
        raise KisBrokerError(f"order {order_id} is not among today's orders")
