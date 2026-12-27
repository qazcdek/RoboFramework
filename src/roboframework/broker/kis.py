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
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.broker.client import (
    AccountMode,
    BrokerClient,
    BrokerError,
    CashBalance,
    Order,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.http import HttpRequest, HttpResponse, require_callable, require_secret
from roboframework.marketdata.kis import KisEnvironment, KisReply, KisSession
from roboframework.marketdata.source import FailureKind, MarketDataError

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_BALANCE_TR_ID = "VTTC8434R"
_BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
_BUYABLE_TR_ID = "VTTC8908R"
_BUYABLE_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-order"
_ORDERS_TR_ID = "VTTC0081R"
_ORDERS_PATH = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
_SELL_TR_ID = "VTTC0011U"
_BUY_TR_ID = "VTTC0012U"
_ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
_CANCEL_TR_ID = "VTTC0013U"
_CANCEL_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
# 모의 계좌 연결이 보낼 수 있는 요청(방법, 거래 ID, 경로) 전부.
# @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
PAPER_CALLS: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("GET", _BALANCE_TR_ID, _BALANCE_PATH),
        ("GET", _BUYABLE_TR_ID, _BUYABLE_PATH),
        ("GET", _ORDERS_TR_ID, _ORDERS_PATH),
        ("POST", _SELL_TR_ID, _ORDER_PATH),
        ("POST", _BUY_TR_ID, _ORDER_PATH),
        ("POST", _CANCEL_TR_ID, _CANCEL_PATH),
    }
)

_MORE_PAGES = frozenset({"F", "M"})
_MAX_PAGES = 100
# 주식일별주문체결조회의 이 거래 ID는 3개월 이내만 준다. 3개월을 줄여 잡는다.
_FILL_HISTORY = timedelta(days=90)
_SIDES = {"01": OrderSide.SELL, "02": OrderSide.BUY}
_JOURNAL_DAYS = 30
_TRADABLE = frozenset({AssetClass.STOCK, AssetClass.ETF})

_APP_KEY_NAME = "KIS_PAPER_APP_KEY"
_APP_SECRET_NAME = "KIS_PAPER_APP_SECRET"
_ACCOUNT_NAME = "KIS_PAPER_ACCOUNT_NO"
_ACCOUNT_NUMBER = re.compile(r"[0-9]{8}")
_PRODUCT_CODE = re.compile(r"[0-9]{2}")
_ACCOUNT_SETTING = re.compile(r"([0-9]{8})-?([0-9]{2})?")
_DAY = re.compile(r"[0-9]{8}")
_CLOCK = re.compile(r"[0-9]{6}")


class KisBrokerError(BrokerError):
    """한국투자증권 계좌 API가 실패했다. kind는 실패의 종류, code는 응답 코드다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """

    def __init__(
        self, message: str, *, kind: FailureKind = FailureKind.UNKNOWN, code: str | None = None
    ) -> None:
        super().__init__(message)
        self._kind = kind
        self._code = code

    @property
    def kind(self) -> FailureKind:
        """실패의 종류."""
        return self._kind

    @property
    def code(self) -> str | None:
        """증권사의 응답 코드. 없으면 None."""
        return self._code


class UnsupportedOrderError(BrokerError):
    """이 구현이 보낼 수 없는 주문이다. 증권사를 부르기 전에 낸다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """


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


def _stock(symbol: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


class KisPaperBroker(BrokerClient):
    """한국투자증권 모의투자 계좌 하나. 조회, 주문, 취소를 모의 주소로만 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """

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
        super().__init__()
        require_secret(account_number, "account_number")
        if not _ACCOUNT_NUMBER.fullmatch(account_number):
            raise ValueError("account_number must be 8 digits")
        if not isinstance(product_code, str):
            raise TypeError(f"product_code must be str, got {type(product_code).__name__}")
        if not _PRODUCT_CODE.fullmatch(product_code):
            raise ValueError("product_code must be 2 digits")
        if not isinstance(order_journal_path, str | os.PathLike):
            raise TypeError(
                f"order_journal_path must be a path, got {type(order_journal_path).__name__}"
            )
        self._account_number = account_number
        self._product_code = product_code
        self._journal_path = Path(order_journal_path)
        self._instrument_for = require_callable(instrument_for, "instrument_for") or _stock
        self._clock = require_callable(clock, "clock") or _utc_now
        self._session = KisSession(
            app_key=app_key,
            app_secret=app_secret,
            token_path=token_path,
            environment=KisEnvironment.PAPER,
            call_interval=call_interval,
            rate_limit_wait=rate_limit_wait,
            max_rate_limit_retries=max_rate_limit_retries,
            http=http,
            clock=clock,
            monotonic=monotonic,
            sleep=sleep,
            hidden=(account_number,),
            allowed=PAPER_CALLS,
            logger=_LOG,
        )
        if self._session.environment is not KisEnvironment.PAPER:
            raise BrokerError("KisPaperBroker must use the paper trading environment")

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
        account_number, product_code = _split_account(_read_named(lookup, _ACCOUNT_NAME))
        return cls(
            app_key=_read_named(lookup, _APP_KEY_NAME),
            app_secret=_read_named(lookup, _APP_SECRET_NAME),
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

    def _get_balances(self) -> Iterable[CashBalance]:
        balance = self._call(_BALANCE_TR_ID, _BALANCE_PATH, params=self._balance_params()).payload
        summary = self._rows(balance, "output2")
        if not summary:
            raise self._malformed("balance response has no summary")
        buyable = self._call(
            _BUYABLE_TR_ID,
            _BUYABLE_PATH,
            params={
                **self._account(),
                "PDNO": "",
                "ORD_UNPR": "",
                "ORD_DVSN": "00",
                "CMA_EVLU_AMT_ICLD_YN": "N",
                "OVRS_ICLD_YN": "N",
            },
        ).payload
        amounts = self._rows(buyable, "output")
        if not amounts:
            raise self._malformed("buyable amount response has no output")
        return (
            CashBalance(
                currency=Currency.KRW,
                cash=self._number(summary[0], "prvs_rcdl_excc_amt"),
                available=self._number(amounts[0], "nrcvb_buy_amt"),
            ),
        )

    def _get_positions(self) -> Iterable[Position]:
        # 대출일별 등으로 같은 종목이 여러 행이면 수량을 더하고 평균가는 수량으로 가중한다.
        holdings: dict[str, tuple[Decimal, Decimal]] = {}
        for payload in self._pages(_BALANCE_TR_ID, _BALANCE_PATH, self._balance_params()):
            for row in self._rows(payload, "output1"):
                quantity = self._number(row, "hldg_qty")
                if quantity == 0:
                    continue
                symbol = self._field(row, "pdno")
                cost = self._number(row, "pchs_avg_pric") * quantity
                held, paid = holdings.get(symbol, (Decimal(0), Decimal(0)))
                holdings[symbol] = (held + quantity, paid + cost)
        return tuple(
            self._value(
                lambda symbol=symbol, held=held, paid=paid: Position(
                    instrument=self._instrument_for(symbol),
                    quantity=held,
                    average_price=paid / held,
                )
            )
            for symbol, (held, paid) in holdings.items()
        )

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
        now = require_aware(self._clock(), "clock()").astimezone(_KST)
        submitted_at = _kst_time(now.date(), _either(outputs[0], "ORD_TMD")) or now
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
        orgno = (entry.orgno if entry is not None else None) or _optional(row, "ord_gno_brno")
        if orgno is None:
            raise self._malformed(f"order {order_id} has no exchange order organization number")
        body = {
            **self._account(),
            "KRX_FWDG_ORD_ORGNO": orgno,
            "ORGN_ODNO": order_id,
            "ORD_DVSN": _optional(row, "ord_dvsn_cd") or "00",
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

    def _call(self, tr_id: str, path: str, **options: object) -> KisReply:
        try:
            return self._session.call(tr_id, path, **options)  # type: ignore[arg-type]
        except MarketDataError as error:
            raise KisBrokerError(str(error), kind=error.kind, code=error.code) from None

    def _pages(
        self, tr_id: str, path: str, params: Mapping[str, str]
    ) -> list[dict[str, object]]:
        """연속 조회로 끝까지 받은 응답들."""
        current = dict(params)
        tr_cont = ""
        payloads = []
        for _ in range(_MAX_PAGES):
            reply = self._call(tr_id, path, params=current, tr_cont=tr_cont)
            payloads.append(reply.payload)
            if reply.tr_cont not in _MORE_PAGES:
                return payloads
            current["CTX_AREA_FK100"] = _context(reply.payload, "ctx_area_fk100")
            current["CTX_AREA_NK100"] = _context(reply.payload, "ctx_area_nk100")
            tr_cont = "N"
        raise self._malformed(f"{tr_id} did not end within {_MAX_PAGES} pages")

    def _today_orders(self) -> list[tuple[Order, dict[str, object]]]:
        today = require_aware(self._clock(), "clock()").astimezone(_KST).strftime("%Y%m%d")
        params = {
            **self._account(),
            "INQR_STRT_DT": today,
            "INQR_END_DT": today,
            "SLL_BUY_DVSN_CD": "00",
            "PDNO": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CCLD_DVSN": "00",
            "INQR_DVSN": "00",
            "INQR_DVSN_1": "",
            "INQR_DVSN_3": "00",
            "EXCG_ID_DVSN_CD": "KRX",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        journal = self._journal_index()
        orders: dict[str, tuple[Order, dict[str, object]]] = {}
        for payload in self._pages(_ORDERS_TR_ID, _ORDERS_PATH, params):
            for row in self._rows(payload, "output1"):
                # 정정·취소 주문 자체의 행이다. 그 결과는 원주문 행의 수량에 나타난다.
                if _optional(row, "orgn_odno") is not None:
                    continue
                order = self._order_from_row(row, journal)
                if order.order_id in orders:
                    raise self._malformed(f"order {order.order_id} appears twice")
                orders[order.order_id] = (order, row)
        return list(orders.values())

    def _get_fill_summaries(self, day: date) -> Iterable[OrderFillSummary]:
        today = require_aware(self._clock(), "clock()").astimezone(_KST).date()
        if day > today:
            raise ValueError(f"day {day} is after today {today}")
        if day < today - _FILL_HISTORY:
            raise ValueError(f"day {day} is more than {_FILL_HISTORY.days} days ago")
        text = day.strftime("%Y%m%d")
        params = {
            **self._account(),
            "INQR_STRT_DT": text,
            "INQR_END_DT": text,
            "SLL_BUY_DVSN_CD": "00",
            "PDNO": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CCLD_DVSN": "01",
            "INQR_DVSN": "01",
            "INQR_DVSN_1": "",
            "INQR_DVSN_3": "00",
            "EXCG_ID_DVSN_CD": "KRX",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        summaries: dict[str, OrderFillSummary] = {}
        for payload in self._pages(_ORDERS_TR_ID, _ORDERS_PATH, params):
            for row in self._rows(payload, "output1"):
                summary = self._fill_from_row(row, day)
                if summary is None:
                    continue
                if summary.order_id in summaries:
                    raise self._malformed(f"order {summary.order_id} appears twice")
                summaries[summary.order_id] = summary
        _LOG.info("%s fills on %s: %d orders", _ORDERS_TR_ID, day, len(summaries))
        return list(summaries.values())

    def _fill_from_row(self, row: dict[str, object], day: date) -> OrderFillSummary | None:
        """체결이 있는 주문 행 하나. 체결이 0이면 None."""
        order_id = self._field(row, "odno")
        if self._field(row, "ord_dt") != day.strftime("%Y%m%d"):
            raise self._malformed(f"order {order_id} is of another day")
        filled = self._number(row, "tot_ccld_qty", blank_is_zero=True)
        if filled == 0:
            return None
        if filled < 0:
            raise self._malformed(f"order {order_id} has negative fills")
        side = _SIDES.get(_optional(row, "sll_buy_dvsn_cd") or "")
        if side is None:
            raise self._malformed(f"order {order_id} has an unknown side")
        average = self._number(row, "avg_prvs", blank_is_zero=True)
        if average <= 0:
            raise self._malformed(f"order {order_id} has fills but no average price")
        amount = self._number(row, "tot_ccld_amt", blank_is_zero=True)
        ordered_at = _kst_time(day, _optional(row, "ord_tmd"))
        if ordered_at is None:
            raise self._malformed(f"order {order_id} has a bad time")
        symbol = self._field(row, "pdno")
        return self._value(
            lambda: OrderFillSummary(
                order_id=order_id,
                instrument=self._instrument_for(symbol),
                side=side,
                filled_quantity=filled,
                average_price=average,
                filled_amount=amount if amount > 0 else None,
                ordered_at=ordered_at,
                notified_at=_kst_time(day, _optional(row, "infm_tmd")),
                # 응답 행에 주문마다의 수수료·세금이 없다. 0으로 적지 않는다.
                fee=None,
                tax=None,
                original_order_id=_optional(row, "orgn_odno"),
            )
        )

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
        if remaining > 0 and _optional(row, "cncl_yn") != "Y":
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
        submitted_at = _kst_time(order_day, _optional(row, "ord_tmd"))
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

    def _request_from_row(
        self, row: dict[str, object], day: str, order_id: str, symbol: str, quantity: Decimal
    ) -> OrderRequest:
        sides = {"01": OrderSide.SELL, "02": OrderSide.BUY}
        side = sides.get(_optional(row, "sll_buy_dvsn_cd") or "")
        if side is None:
            raise self._malformed(f"order {order_id} has an unknown side")
        price = self._number(row, "ord_unpr", blank_is_zero=True)
        is_market = _optional(row, "ord_dvsn_cd") == "01" or price == 0
        return self._value(
            lambda: OrderRequest(
                instrument=self._instrument_for(symbol),
                side=side,
                quantity=quantity,
                order_type=OrderType.MARKET if is_market else OrderType.LIMIT,
                limit_price=None if is_market else price,
                client_order_id=f"kis:{day}:{order_id}",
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

    def _write_journal(self, entries: Sequence[_JournalEntry], today: date) -> None:
        oldest = (today - timedelta(days=_JOURNAL_DAYS)).strftime("%Y%m%d")
        kept = [entry.to_json() for entry in entries if entry.day >= oldest]
        write_private_file(self._journal_path, json.dumps({"orders": kept}, ensure_ascii=False))

    def _account(self) -> dict[str, str]:
        return {"CANO": self._account_number, "ACNT_PRDT_CD": self._product_code}

    def _balance_params(self) -> dict[str, str]:
        return {
            **self._account(),
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }

    def _rows(self, payload: Mapping[str, object], name: str) -> list[dict[str, object]]:
        value = payload.get(name)
        if value is None or value == "":
            return []
        if isinstance(value, dict):
            return [value]
        if isinstance(value, list) and all(isinstance(item, dict) for item in value):
            return value
        raise self._malformed(f"{name} must be an object or a list of objects")

    def _field(self, row: Mapping[str, object], name: str) -> str:
        value = _optional(row, name)
        if value is None:
            raise self._malformed(f"{name} is missing")
        return value

    def _number(
        self, row: Mapping[str, object], name: str, *, blank_is_zero: bool = False
    ) -> Decimal:
        value = row.get(name)
        if blank_is_zero and (value is None or (isinstance(value, str) and not value.strip())):
            return Decimal(0)
        if not isinstance(value, str):
            raise self._malformed(f"{name} must be a numeric string, got {type(value).__name__}")
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            raise self._malformed(f"{name} is not a number") from None
        if not number.is_finite():
            raise self._malformed(f"{name} is not finite")
        return number

    def _value[T](self, make: Callable[[], T]) -> T:
        """응답에서 만든 값 타입이 규칙을 어기면 MALFORMED로 바꾼다."""
        try:
            return make()
        except (ValueError, TypeError) as error:
            raise self._malformed(f"response does not fit {type(error).__name__}: {error}") from None

    def _malformed(self, message: str) -> KisBrokerError:
        return KisBrokerError(self._session.hide(message), kind=FailureKind.MALFORMED)


def _read_named(lookup: Callable[[str], str | None], name: str) -> str:
    try:
        value = lookup(name)
    except Exception as error:
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣는다.
        raise BrokerError(f"cannot read {name}: {type(error).__name__}") from None
    if not isinstance(value, str) or not value.strip():
        raise BrokerError(f"{name} is not set")
    return value.strip()


def _split_account(value: str) -> tuple[str, str]:
    match = _ACCOUNT_SETTING.fullmatch(value)
    if match is None:
        raise ValueError(f"{_ACCOUNT_NAME} must be 8 digits, optionally followed by a 2-digit code")
    return match.group(1), match.group(2) or "01"


def _optional(row: Mapping[str, object], name: str) -> str | None:
    value = row.get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _either(row: Mapping[str, object], name: str) -> str | None:
    """문서의 표와 예가 대소문자를 달리 적은 필드를 둘 다 받는다."""
    return _optional(row, name) or _optional(row, name.lower())


def _context(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    return value if isinstance(value, str) else ""


def _integer_text(value: Decimal) -> str:
    return str(int(value))


def _kst_time(day: date, clock: str | None) -> datetime | None:
    if clock is None or not _CLOCK.fullmatch(clock):
        return None
    try:
        return datetime(
            day.year, day.month, day.day, int(clock[:2]), int(clock[2:4]), int(clock[4:]),
            tzinfo=_KST,
        )
    except ValueError:
        return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
