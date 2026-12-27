"""한국투자증권 모의투자 계좌에 연결하는 BrokerClient 구현과 확인 명령.

모의투자 주소와 모의 거래 코드만 쓴다. 실전 계좌로 가는 길은 두지 않는다.

@doc: knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌
"""

import argparse
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.broker.client import (
    AccountMode,
    BrokerError,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
)
from roboframework.broker.kis_account import (
    KST,
    ORDERS_PATH,
    KisAccount,
    KisBrokerError,
    KisQueryCodes,
    UnsupportedOrderError,
    kst_time,
    optional,
    read_named,
    split_account,
)
from roboframework.market import AssetClass, Instrument, Market, require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.http import HttpRequest, HttpResponse, require_callable
from roboframework.marketdata.kis import KisEnvironment
from roboframework.marketdata.source import FailureKind

_LOG = logging.getLogger(__name__)

_QUERIES = KisQueryCodes(balance="VTTC8434R", buyable="VTTC8908R", orders="VTTC0081R")
_SELL_TR_ID = "VTTC0011U"
_BUY_TR_ID = "VTTC0012U"
_ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
_CANCEL_TR_ID = "VTTC0013U"
_CANCEL_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
# 모의 계좌 연결이 보낼 수 있는 요청(방법, 거래 ID, 경로) 전부.
# @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
PAPER_CALLS: frozenset[tuple[str, str, str]] = frozenset(
    {
        *_QUERIES.calls,
        ("POST", _SELL_TR_ID, _ORDER_PATH),
        ("POST", _BUY_TR_ID, _ORDER_PATH),
        ("POST", _CANCEL_TR_ID, _CANCEL_PATH),
    }
)

_JOURNAL_DAYS = 30
_TRADABLE = frozenset({AssetClass.STOCK, AssetClass.ETF})

_APP_KEY_NAME = "KIS_PAPER_APP_KEY"
_APP_SECRET_NAME = "KIS_PAPER_APP_SECRET"
_ACCOUNT_NAME = "KIS_PAPER_ACCOUNT_NO"
_DAY = re.compile(r"[0-9]{8}")


class DuplicateOrderError(BrokerError):
    """같은 client_order_id의 주문을 이미 보냈다. 증권사를 부르기 전에 낸다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class _JournalEntry:
    day: str
    order_id: str
    orgno: str | None
    request: OrderRequest

    def to_json(self) -> dict[str, object]:
        request = self.request
        return {
            "date": self.day,
            "order_id": self.order_id,
            "orgno": self.orgno,
            "client_order_id": request.client_order_id,
            "symbol": request.instrument.symbol,
            "asset_class": str(request.instrument.asset_class),
            "side": str(request.side),
            "quantity": str(request.quantity),
            "order_type": str(request.order_type),
            "limit_price": None if request.limit_price is None else str(request.limit_price),
        }

    @classmethod
    def from_json(cls, data: object) -> "_JournalEntry":
        if not isinstance(data, dict):
            raise ValueError("journal entry must be an object")
        day, order_id = data.get("date"), data.get("order_id")
        if not isinstance(day, str) or not _DAY.fullmatch(day):
            raise ValueError("journal entry has no date")
        if not isinstance(order_id, str) or not order_id:
            raise ValueError("journal entry has no order id")
        orgno = data.get("orgno")
        if orgno is not None and not isinstance(orgno, str):
            raise ValueError("journal entry has a bad orgno")
        limit_price = data.get("limit_price")
        request = OrderRequest(
            instrument=Instrument(
                market=Market.KR,
                symbol=_text(data, "symbol"),
                asset_class=AssetClass(_text(data, "asset_class")),
            ),
            side=OrderSide(_text(data, "side")),
            quantity=Decimal(_text(data, "quantity")),
            order_type=OrderType(_text(data, "order_type")),
            limit_price=None if limit_price is None else Decimal(_text(data, "limit_price")),
            client_order_id=_text(data, "client_order_id"),
        )
        return cls(day=day, order_id=order_id, orgno=orgno, request=request)


def _text(data: Mapping[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


class KisPaperBroker(KisAccount):
    """한국투자증권 모의투자 계좌 하나. 조회, 주문, 취소를 모의 주소로만 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """

    _codes = _QUERIES
    _environment = KisEnvironment.PAPER
    _allowed = PAPER_CALLS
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

    def _get_open_orders(self) -> Iterable[Order]:
        return tuple(order for order, _ in self._today_orders() if order.status.is_open)

    def _place_order(self, request: OrderRequest) -> Order:
        self._check_order(request)
        journal = self._read_journal()
        if any(e.request.client_order_id == request.client_order_id for e in journal):
            raise DuplicateOrderError(
                f"client_order_id {request.client_order_id!r} was already sent"
            )
        body = {
            **self._account(),
            "PDNO": request.instrument.symbol,
            "ORD_DVSN": "01" if request.order_type is OrderType.MARKET else "00",
            "ORD_QTY": _integer_text(request.quantity),
            "ORD_UNPR": "0" if request.limit_price is None else _integer_text(request.limit_price),
            "EXCG_ID_DVSN_CD": "KRX",
        }
        if request.side is OrderSide.SELL:
            body["SLL_TYPE"] = "01"
        tr_id = _SELL_TR_ID if request.side is OrderSide.SELL else _BUY_TR_ID
        reply = self._call(tr_id, _ORDER_PATH, method="POST", body=body)
        outputs = self._rows(reply.payload, "output")
        order_id = _either(outputs[0], "ODNO") if outputs else None
        if order_id is None:
            raise self._malformed("order was accepted but the response has no order number")
        now = require_aware(self._clock(), "clock()").astimezone(KST)
        submitted_at = kst_time(now.date(), _either(outputs[0], "ORD_TMD")) or now
        entry = _JournalEntry(
            day=now.strftime("%Y%m%d"),
            order_id=order_id,
            orgno=_either(outputs[0], "KRX_FWDG_ORD_ORGNO"),
            request=request,
        )
        try:
            self._write_journal([*journal, entry], now.date())
        except OSError as error:
            raise KisBrokerError(
                f"order {order_id} was placed but the order journal could not be saved: "
                f"{type(error).__name__}",
                kind=FailureKind.STORAGE,
            ) from None
        _LOG.info("placed order %s (%s)", order_id, request.client_order_id)
        return Order(
            order_id=order_id,
            request=request,
            status=OrderStatus.PENDING,
            filled_quantity=Decimal(0),
            submitted_at=submitted_at,
        )

    def _cancel_order(self, order_id: str) -> Order:
        order, row = self._find_today_order(order_id)
        if not order.status.is_open:
            raise BrokerError(f"order {order_id} is {order.status} and cannot be cancelled")
        entry = self._journal_index().get((self._field(row, "ord_dt"), order_id))
        orgno = (entry.orgno if entry is not None else None) or optional(row, "ord_gno_brno")
        if orgno is None:
            raise self._malformed(f"order {order_id} has no exchange order organization number")
        body = {
            **self._account(),
            "KRX_FWDG_ORD_ORGNO": orgno,
            "ORGN_ODNO": order_id,
            "ORD_DVSN": optional(row, "ord_dvsn_cd") or "00",
            "RVSE_CNCL_DVSN_CD": "02",
            "ORD_QTY": _integer_text(order.remaining_quantity),
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "Y",
            "EXCG_ID_DVSN_CD": "KRX",
        }
        self._call(_CANCEL_TR_ID, _CANCEL_PATH, method="POST", body=body)
        _LOG.info("sent cancel of order %s", order_id)
        cancelled, _ = self._find_today_order(order_id)
        return cancelled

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
        self, row: dict[str, object], journal: Mapping[tuple[str, str], _JournalEntry]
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

    def _check_order(self, request: OrderRequest) -> None:
        instrument = request.instrument
        if instrument.market is not Market.KR or instrument.asset_class not in _TRADABLE:
            raise UnsupportedOrderError(
                f"only domestic stocks and ETFs can be ordered, got {instrument.asset_class}"
            )
        if request.quantity != request.quantity.to_integral_value():
            raise UnsupportedOrderError(f"quantity must be whole shares, got {request.quantity}")
        price = request.limit_price
        if price is not None and price != price.to_integral_value():
            raise UnsupportedOrderError(f"limit_price must be whole won, got {price}")

    def _read_journal(self) -> list[_JournalEntry]:
        try:
            text = self._journal_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as error:
            raise KisBrokerError(
                f"cannot read the order journal: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        try:
            data = json.loads(text)
            if not isinstance(data, dict) or not isinstance(data.get("orders"), list):
                raise ValueError("order journal must hold an orders list")
            return [_JournalEntry.from_json(item) for item in data["orders"]]
        except (ValueError, TypeError, InvalidOperation) as error:
            raise KisBrokerError(
                f"order journal is malformed: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None

    def _journal_index(self) -> dict[tuple[str, str], _JournalEntry]:
        return {(entry.day, entry.order_id): entry for entry in self._read_journal()}

    def _sent_requests(self) -> Mapping[tuple[str, str], OrderRequest]:
        return {key: entry.request for key, entry in self._journal_index().items()}

    def _write_journal(self, entries: Sequence[_JournalEntry], today: date) -> None:
        oldest = (today - timedelta(days=_JOURNAL_DAYS)).strftime("%Y%m%d")
        kept = [entry.to_json() for entry in entries if entry.day >= oldest]
        write_private_file(self._journal_path, json.dumps({"orders": kept}, ensure_ascii=False))


def _either(row: Mapping[str, object], name: str) -> str | None:
    """문서의 표와 예가 대소문자를 달리 적은 필드를 둘 다 받는다."""
    return optional(row, name) or optional(row, name.lower())


def _integer_text(value: Decimal) -> str:
    return str(int(value))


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
