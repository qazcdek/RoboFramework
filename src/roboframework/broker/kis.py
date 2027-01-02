"""한국투자증권 모의투자 계좌에 연결하는 BrokerClient 구현과 확인 명령.

모의투자 주소와 모의 거래 코드만 쓴다. 실전 계좌로 가는 길은 두지 않는다.

@doc: knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌
"""

import argparse
import logging
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path

from roboframework.broker.client import AccountMode, BrokerError, Order, OrderStatus, Position
from roboframework.broker.kis_account import (
    KST,
    ORDERS_PATH,
    KisBrokerError,
    KisQueryCodes,
    UnsupportedOrderError,
    kst_time,
    optional,
    read_named,
    split_account,
)
from roboframework.broker.kis_orders import DuplicateOrderError, JournalEntry, KisOrderAccount, KisOrderCodes
from roboframework.market import Instrument, require_aware
from roboframework.marketdata.http import HttpRequest, HttpResponse, require_callable
from roboframework.marketdata.kis import KisEnvironment, KisSession

__all__ = [
    "PAPER_CALLS",
    "DuplicateOrderError",
    "KisBrokerError",
    "KisPaperBroker",
    "UnsupportedOrderError",
    "main",
]

_LOG = logging.getLogger(__name__)

_QUERIES = KisQueryCodes(balance="VTTC8434R", buyable="VTTC8908R", orders="VTTC0081R")
_ORDERS = KisOrderCodes(sell="VTTC0011U", buy="VTTC0012U", cancel="VTTC0013U")
# 모의 계좌 연결이 보낼 수 있는 요청(방법, 거래 ID, 경로) 전부.
# @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
PAPER_CALLS: frozenset[tuple[str, str, str]] = _QUERIES.calls | _ORDERS.calls

_APP_KEY_NAME = "KIS_PAPER_APP_KEY"
_APP_SECRET_NAME = "KIS_PAPER_APP_SECRET"
_ACCOUNT_NAME = "KIS_PAPER_ACCOUNT_NO"
_DAY = re.compile(r"[0-9]{8}")


class _PaperAccountSession(KisSession):
    """읽기 전용 모의 계좌 조회의 일시 오류도 다시 시도한다."""

    _recoverable_paper_queries = _QUERIES.calls


class KisPaperBroker(KisOrderAccount):
    """한국투자증권 모의투자 계좌 하나. 조회, 주문, 취소를 모의 주소로만 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """

    _codes = _QUERIES
    _order_codes = _ORDERS
    _environment = KisEnvironment.PAPER
    _allowed = PAPER_CALLS
    _session_type = _PaperAccountSession
    _log = _LOG
    _balance_page = 20
    _orders_page = 15

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        account_number: str,
        product_code: str = "01",
        token_path: str | os.PathLike[str],
        order_journal_path: str | os.PathLike[str],
        instrument_for: Callable[[str], Instrument] | None = None,
        call_interval: timedelta | None = None,
        rate_limit_wait: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 3,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if not isinstance(order_journal_path, str | os.PathLike):
            raise TypeError(
                f"order_journal_path must be a path, got {type(order_journal_path).__name__}"
            )
        self._journal_path = Path(order_journal_path)
        super().__init__(
            app_key=app_key,
            app_secret=app_secret,
            account_number=account_number,
            product_code=product_code,
            token_path=token_path,
            instrument_for=instrument_for,
            call_interval=call_interval,
            rate_limit_wait=rate_limit_wait,
            max_rate_limit_retries=max_rate_limit_retries,
            http=http,
            clock=clock,
            monotonic=monotonic,
            sleep=sleep,
        )

    @classmethod
    def from_env(
        cls,
        *,
        token_path: str | os.PathLike[str],
        order_journal_path: str | os.PathLike[str],
        lookup: Callable[[str], str | None] | None = None,
        **options: object,
    ) -> "KisPaperBroker":
        """키를 이름(KIS_PAPER_APP_KEY, KIS_PAPER_APP_SECRET, KIS_PAPER_ACCOUNT_NO)으로 읽어 만든다.

        @doc: knowledge/semantic/design/Connectors.md#551-만들기
        """
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        account_number, product_code = split_account(read_named(lookup, _ACCOUNT_NAME), _ACCOUNT_NAME)
        return cls(
            app_key=read_named(lookup, _APP_KEY_NAME),
            app_secret=read_named(lookup, _APP_SECRET_NAME),
            account_number=account_number,
            product_code=product_code,
            token_path=token_path,
            order_journal_path=order_journal_path,
            **options,  # type: ignore[arg-type]
        )

    def __repr__(self) -> str:
        return f"KisPaperBroker(mode={AccountMode.PAPER.name})"

    @property
    def mode(self) -> AccountMode:
        """모의투자 주소에만 연결하므로 늘 PAPER다."""
        return AccountMode.PAPER

    def get_positions_for_export(self) -> tuple[Position, ...]:
        """빈 보유와 불완전한 응답을 가려 모의 보유 자료를 읽는다.

        @doc: knowledge/semantic/design/Connectors.md#553-조회
        """
        self._ensure_usable()
        return self._get_positions(strict=True)

    def _get_open_orders(self) -> Iterable[Order]:
        return tuple(order for order, _ in self._today_orders() if order.status.is_open)

    def _today_orders(self) -> list[tuple[Order, dict[str, object]]]:
        today = require_aware(self._clock(), "clock()").astimezone(KST).date()
        params = self._orders_params(today, filled="00", order="00")
        journal = self._journal_index()
        orders: dict[str, tuple[Order, dict[str, object]]] = {}
        for payload in self._pages(
            self._codes.orders, ORDERS_PATH, params, full_page=self._orders_page
        ):
            for row in self._rows(payload, "output1"):
                # 정정·취소 주문 자체의 행이다. 그 결과는 원주문 행의 수량에 나타난다.
                if optional(row, "orgn_odno") is not None:
                    continue
                order = self._order_from_row(row, journal)
                if order.order_id in orders:
                    raise self._malformed(f"order {order.order_id} appears twice")
                orders[order.order_id] = (order, row)
        return list(orders.values())

    def _find_today_order(self, order_id: str) -> tuple[Order, dict[str, object]]:
        for order, row in self._today_orders():
            if order.order_id == order_id:
                return order, row
        raise KisBrokerError(f"order {order_id} is not among today's orders")

    def _order_from_row(
        self, row: dict[str, object], journal: Mapping[tuple[str, str], JournalEntry]
    ) -> Order:
        day = self._field(row, "ord_dt")
        order_id = self._field(row, "odno")
        symbol = self._field(row, "pdno")
        quantity = self._number(row, "ord_qty")
        filled = self._number(row, "tot_ccld_qty")
        remaining = self._number(row, "rmn_qty", blank_is_zero=True)
        rejected = self._number(row, "rjct_qty", blank_is_zero=True)
        if not _DAY.fullmatch(day):
            raise self._malformed(f"order {order_id} has a bad date")
        if quantity <= 0 or not 0 <= filled <= quantity:
            raise self._malformed(f"order {order_id} has filled {filled} of {quantity}")
        if remaining > 0 and optional(row, "cncl_yn") != "Y":
            status = OrderStatus.PENDING if filled == 0 else OrderStatus.PARTIALLY_FILLED
        elif filled == quantity:
            status = OrderStatus.FILLED
        elif filled == 0 and rejected > 0:
            status = OrderStatus.REJECTED
        else:
            status = OrderStatus.CANCELLED
        entry = journal.get((day, order_id))
        if (
            entry is not None
            and entry.request.instrument.symbol == symbol
            and entry.request.quantity == quantity
        ):
            request = entry.request
        else:
            request = self._request_from_row(row, day, order_id, symbol, quantity)
        order_day = date(int(day[:4]), int(day[4:6]), int(day[6:]))
        submitted_at = kst_time(order_day, optional(row, "ord_tmd"))
        if submitted_at is None:
            raise self._malformed(f"order {order_id} has a bad time")
        return self._value(
            lambda: Order(
                order_id=order_id,
                request=request,
                status=status,
                filled_quantity=filled,
                submitted_at=submitted_at,
            )
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    lookup: Callable[[str], str | None] | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
) -> int:
    """확인 명령. 모의 계좌의 잔고, 보유, 미체결만 조회해 찍고 주문은 내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#556-확인-명령
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.broker.kis")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="query the paper account without placing orders")
    check.add_argument("--token-path", required=True, type=Path)
    check.add_argument("--journal-path", required=True, type=Path)
    arguments = parser.parse_args(argv)
    try:
        broker = KisPaperBroker.from_env(
            token_path=arguments.token_path,
            order_journal_path=arguments.journal_path,
            lookup=lookup,
            http=http,
        )
        snapshot = broker.snapshot()
    except (BrokerError, ValueError) as error:
        kind = getattr(error, "kind", None)
        label = type(error).__name__ if kind is None else f"{type(error).__name__} {kind}"
        print(f"error: {label}: {error}", file=sys.stderr)
        return 1
    print(f"mode: {snapshot.mode.name}")
    for balance in snapshot.balances:
        print(f"cash {balance.currency}: {balance.cash} (available {balance.available})")
    print(f"positions: {len(snapshot.positions)}")
    for position in snapshot.positions:
        print(
            f"  {position.instrument.symbol} quantity {position.quantity} "
            f"average {position.average_price}"
        )
    print(f"open orders: {len(snapshot.open_orders)}")
    for order in snapshot.open_orders:
        request = order.request
        print(
            f"  {order.order_id} {request.instrument.symbol} {request.side} {request.quantity} "
            f"filled {order.filled_quantity} {order.status}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
