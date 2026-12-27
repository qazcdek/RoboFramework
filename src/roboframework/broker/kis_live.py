"""한국투자증권 실전 계좌를 조회만 하는 BrokerClient 구현. 주문과 취소는 없다.

실전 계좌의 거래 코드는 이 모듈에만 둔다. 조회 코드뿐이고 주문 코드는 저장소 어디에도 없다.

@doc: knowledge/semantic/design/Connectors.md#56-한국투자증권-실전-계좌조회만
"""

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable

from roboframework.broker.client import AccountMode, Order, OrderRequest
from roboframework.broker.kis_account import (
    KST,
    KisAccount,
    KisQueryCodes,
    UnsupportedOrderError,
    read_named,
    split_account,
)
from roboframework.market import require_aware
from roboframework.marketdata.kis import KisEnvironment, KisReply, KisSession

_LOG = logging.getLogger(__name__)

_QUERIES = KisQueryCodes(balance="TTTC8434R", buyable="TTTC8908R", orders="TTTC0081R")
# 실전 계좌 연결이 보낼 수 있는 요청(방법, 거래 ID, 경로) 전부. 모두 조회다.
# @doc: knowledge/semantic/design/Connectors.md#562-조회만-부르기
LIVE_ACCOUNT_QUERIES: frozenset[tuple[str, str, str]] = _QUERIES.calls

APP_KEY_NAME = "KIS_LIVE_ORDER_APP_KEY"
APP_SECRET_NAME = "KIS_LIVE_ORDER_APP_SECRET"
ACCOUNT_NAME = "KIS_LIVE_ORDER_ACCOUNT_NO"
# 토큰 파일에 적는 주인.
_TOKEN_OWNER_NAME = "live-account"


class _LiveAccountSession(KisSession):
    """실전 계좌 조회의 연결. 시세 표 대신 계좌 조회 표를 쓰고, 다른 연결의 토큰 파일을 건드리지 않는다."""

    _live_queries = LIVE_ACCOUNT_QUERIES

    def __init__(self, *, app_key: str, **options: object) -> None:
        super().__init__(app_key=app_key, **options)  # type: ignore[arg-type]
        # 같은 키로 만든 시세 연결의 토큰과도 섞이지 않게 표시를 따로 둔다.
        self._fingerprint = hashlib.sha256(f"LIVE-ACCOUNT:{app_key}".encode()).hexdigest()

    def _is_foreign_token(self, stored: object) -> bool:
        # 자기 것이 확실한 파일만 쓰고 덮고 지운다. 읽지 못하는 파일도 남의 것으로 본다.
        return not (
            isinstance(stored, dict)
            and stored.get("owner") == _TOKEN_OWNER_NAME
            and stored.get("key_fingerprint") == self._fingerprint
        )

    def _token_text(self, token: object) -> str:
        return json.dumps({**json.loads(super()._token_text(token)), "owner": _TOKEN_OWNER_NAME})  # type: ignore[arg-type]


class KisLiveBroker(KisAccount):
    """한국투자증권 실전 계좌 하나의 조회. allow_live가 거짓이면 조회도 하지 않고, 주문과 취소는 늘 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#561-만들기
    @doc: knowledge/semantic/design/Connectors.md#562-조회만-부르기
    """

    _codes = _QUERIES
    _environment = KisEnvironment.LIVE
    _allowed = LIVE_ACCOUNT_QUERIES
    _session_type = _LiveAccountSession
    _log = _LOG
    # 증권사 앱의 주문은 대체거래소로도 가므로 거래소를 모두 묻는다.
    _exchange = "ALL"
    _balance_page = 50
    _orders_page = 100
    _strict = True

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
        raise UnsupportedOrderError("live orders are not implemented; nothing was sent")

    def _cancel_order(self, order_id: str) -> Order:
        raise UnsupportedOrderError("live cancels are not implemented; nothing was sent")
