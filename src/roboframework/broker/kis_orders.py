"""한국투자증권 국내 주식의 주문과 취소, 주문 기록. 모의와 실전 구현이 함께 쓴다.

거래 코드는 구현이 정한다. 실전에서 주문을 보내도 되는지는 이 모듈이 보지 않고 실전 구현이 본다.

@doc: knowledge/semantic/design/Connectors.md#5511-모의와-실전이-함께-쓰는-주문
"""

import json
import re
from abc import abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import ClassVar

from roboframework.broker.client import BrokerError, Order, OrderRequest, OrderSide, OrderStatus, OrderType
from roboframework.broker.kis_account import (
    KST,
    KisAccount,
    KisBrokerError,
    UnsupportedOrderError,
    kst_time,
    optional,
)
from roboframework.market import AssetClass, Instrument, Market, require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.source import FailureKind

ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
CANCEL_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"

_JOURNAL_DAYS = 30
_TRADABLE = frozenset({AssetClass.STOCK, AssetClass.ETF})
_DAY = re.compile(r"[0-9]{8}")


@dataclass(frozen=True, slots=True, kw_only=True)
class KisOrderCodes:
    """매수, 매도, 취소의 거래 ID. 모의와 실전이 다르다.

    @doc: knowledge/semantic/design/Connectors.md#5511-모의와-실전이-함께-쓰는-주문
    """

    buy: str
    sell: str
    cancel: str

    @property
    def calls(self) -> frozenset[tuple[str, str, str]]:
        """허용 표의 줄(방법, 거래 ID, 경로)."""
        return frozenset(
            {("POST", self.buy, ORDER_PATH), ("POST", self.sell, ORDER_PATH), ("POST", self.cancel, CANCEL_PATH)}
        )


class DuplicateOrderError(BrokerError):
    """같은 client_order_id의 주문을 이미 보냈다. 증권사를 부르기 전에 낸다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class JournalEntry:
    """주문 기록의 한 줄.

    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """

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
    def from_json(cls, data: object) -> "JournalEntry":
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


class KisOrderAccount(KisAccount):
    """조회에 주문과 취소를 더한 계좌. 구현이 거래 코드와 오늘의 주문을 찾는 법을 정한다.

    @doc: knowledge/semantic/design/Connectors.md#5511-모의와-실전이-함께-쓰는-주문
    """

    _order_codes: ClassVar[KisOrderCodes]
    # None이면 기록이 없다. 그때는 주문하지 않는 구현만 쓴다.
    _journal_path: Path | None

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
        codes = self._order_codes
        tr_id = codes.sell if request.side is OrderSide.SELL else codes.buy
        reply = self._call(tr_id, ORDER_PATH, method="POST", body=body)
        outputs = self._rows(reply.payload, "output")
        order_id = _either(outputs[0], "ODNO") if outputs else None
        if order_id is None:
            raise self._malformed("order was accepted but the response has no order number")
        now = require_aware(self._clock(), "clock()").astimezone(KST)
        submitted_at = kst_time(now.date(), _either(outputs[0], "ORD_TMD")) or now
        entry = JournalEntry(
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
        self._log.info("placed order %s (%s)", order_id, request.client_order_id)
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
        self._call(self._order_codes.cancel, CANCEL_PATH, method="POST", body=body)
        self._log.info("sent cancel of order %s", order_id)
        cancelled, _ = self._find_today_order(order_id)
        return cancelled

    @abstractmethod
    def _find_today_order(self, order_id: str) -> tuple[Order, dict[str, object]]:
        """오늘의 주문 하나와 그 응답 줄. 없으면 KisBrokerError다."""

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

    def _read_journal(self) -> list[JournalEntry]:
        if self._journal_path is None:
            return []
        try:
            raw = self._journal_path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as error:
            raise KisBrokerError(
                f"cannot read the order journal: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None
        try:
            data = json.loads(raw.decode("utf-8"))
            # 다시 쓸 수 없는 글자가 있으면 주문한 뒤에 기록이 실패한다. 주문하기 앞에 거절한다.
            json.dumps(data, ensure_ascii=False).encode()
            if not isinstance(data, dict) or not isinstance(data.get("orders"), list):
                raise ValueError("order journal must hold an orders list")
            return [JournalEntry.from_json(item) for item in data["orders"]]
        except (ValueError, TypeError, InvalidOperation, RecursionError) as error:
            raise KisBrokerError(
                f"order journal is malformed: {type(error).__name__}", kind=FailureKind.STORAGE
            ) from None

    def _journal_index(self) -> dict[tuple[str, str], JournalEntry]:
        return {(entry.day, entry.order_id): entry for entry in self._read_journal()}

    def _sent_requests(self) -> Mapping[tuple[str, str], OrderRequest]:
        return {key: entry.request for key, entry in self._journal_index().items()}

    def _write_journal(self, entries: Sequence[JournalEntry], today: date) -> None:
        if self._journal_path is None:
            raise OSError("there is no order journal")
        oldest = (today - timedelta(days=_JOURNAL_DAYS)).strftime("%Y%m%d")
        kept = [entry.to_json() for entry in entries if entry.day >= oldest]
        write_private_file(self._journal_path, json.dumps({"orders": kept}, ensure_ascii=False))


def _either(row: Mapping[str, object], name: str) -> str | None:
    """문서의 표와 예가 대소문자를 달리 적은 필드를 둘 다 받는다."""
    return optional(row, name) or optional(row, name.lower())


def _integer_text(value: Decimal) -> str:
    return str(int(value))
