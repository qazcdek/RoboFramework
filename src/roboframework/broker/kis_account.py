"""한국투자증권 국내 주식 계좌의 조회와 응답 읽기. 모의와 실전 구현이 함께 쓴다.

이 모듈에는 주문을 보내는 코드가 없고, 거래 코드는 구현이 정한다.

@doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
"""

import logging
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import ClassVar

from roboframework.broker.client import (
    BrokerClient,
    BrokerError,
    CashBalance,
    DayOrder,
    Order,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, require_aware
from roboframework.marketdata.http import HttpRequest, HttpResponse, require_callable, require_secret
from roboframework.marketdata.kis import KisEnvironment, KisReply, KisSession
from roboframework.marketdata.source import FailureKind, MarketDataError

KST = Market.KR.timezone

BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
BUYABLE_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-order"
ORDERS_PATH = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"

_MORE_PAGES = frozenset({"F", "M"})
_LAST_PAGES = frozenset({"D", "E"})
_MAX_PAGES = 100
# 주식일별주문체결조회의 이 거래 ID는 3개월 이내만 준다. 3개월을 줄여 잡는다.
_FILL_HISTORY = timedelta(days=90)
_SIDES = {"01": OrderSide.SELL, "02": OrderSide.BUY}
_ACCOUNT_NUMBER = re.compile(r"[0-9]{8}")
_PRODUCT_CODE = re.compile(r"[0-9]{2}")
_ACCOUNT_SETTING = re.compile(r"([0-9]{8})-?([0-9]{2})?")
_CLOCK = re.compile(r"[0-9]{6}")
_SHARES = re.compile(r"[0-9]{1,15}")
# 이보다 자릿수가 많은 수는 셈에 쓰지 않는다.
_MAX_DIGITS = 30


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


@dataclass(frozen=True, slots=True, kw_only=True)
class KisQueryCodes:
    """계좌 조회 셋의 거래 ID. 모의와 실전이 다르다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """

    balance: str
    buyable: str
    orders: str

    @property
    def calls(self) -> frozenset[tuple[str, str, str]]:
        """허용 표의 줄(방법, 거래 ID, 경로)."""
        return frozenset(
            {("GET", self.balance, BALANCE_PATH), ("GET", self.buyable, BUYABLE_PATH), ("GET", self.orders, ORDERS_PATH)}
        )


class KisAccount(BrokerClient):
    """한국투자증권 계좌 하나의 조회. 구현이 거래 코드와 연결을 정하고 주문을 채운다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """

    _codes: ClassVar[KisQueryCodes]
    _environment: ClassVar[KisEnvironment]
    _allowed: ClassVar[frozenset[tuple[str, str, str]]]
    _session_type: ClassVar[type[KisSession]] = KisSession
    _log: ClassVar[logging.Logger]
    # 주문체결조회의 거래소. 모의는 KRX만 된다.
    _exchange: ClassVar[str] = "KRX"
    # 한 번에 오는 줄 수(공식 문서).
    _balance_page: ClassVar[int]
    _orders_page: ClassVar[int]
    # 참이면 모든 조회에서 끝까지 읽었는지 확신하지 못하는 답을 실패로 본다.
    _strict: ClassVar[bool] = False

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        account_number: str,
        product_code: str = "01",
        token_path: str | os.PathLike[str],
        instrument_for: Callable[[str], Instrument] | None = None,
        call_interval: timedelta | None = None,
        rate_limit_wait: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 3,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        allow_live: bool = False,
    ) -> None:
        super().__init__(allow_live=allow_live)
        require_secret(account_number, "account_number")
        if not _ACCOUNT_NUMBER.fullmatch(account_number):
            raise ValueError("account_number must be 8 digits")
        if not isinstance(product_code, str):
            raise TypeError(f"product_code must be str, got {type(product_code).__name__}")
        if not _PRODUCT_CODE.fullmatch(product_code):
            raise ValueError("product_code must be 2 digits")
        self._account_number = account_number
        self._product_code = product_code
        self._instrument_for = require_callable(instrument_for, "instrument_for") or _stock
        self._clock = require_callable(clock, "clock") or utc_now
        self._session = self._session_type(
            app_key=app_key,
            app_secret=app_secret,
            token_path=token_path,
            environment=self._environment,
            call_interval=call_interval,
            rate_limit_wait=rate_limit_wait,
            max_rate_limit_retries=max_rate_limit_retries,
            http=http,
            clock=clock,
            monotonic=monotonic,
            sleep=sleep,
            hidden=(account_number,),
            allowed=self._allowed,
            logger=self._log,
        )
        if self._session.environment is not self._environment:
            raise BrokerError(f"{type(self).__name__} must use the {self._environment} environment")

    def _get_balances(self) -> Iterable[CashBalance]:
        balance = self._call(self._codes.balance, BALANCE_PATH, params=self._balance_params()).payload
        summary = self._rows(balance, "output2")
        if not summary:
            raise self._malformed("balance response has no summary")
        buyable = self._call(
            self._codes.buyable,
            BUYABLE_PATH,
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

    def _get_positions(self, *, strict: bool | None = None) -> tuple[Position, ...]:
        # 대출일별 등으로 같은 종목이 여러 행이면 수량을 더하고 평균가는 수량으로 가중한다.
        holdings: dict[str, tuple[Decimal, Decimal]] = {}
        for payload in self._pages(
            self._codes.balance, BALANCE_PATH, self._balance_params(), full_page=self._balance_page, strict=strict
        ):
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

    def _check_day(self, day: date) -> None:
        today = require_aware(self._clock(), "clock()").astimezone(KST).date()
        if day > today:
            raise ValueError(f"day {day} is after today {today}")
        if day < today - _FILL_HISTORY:
            raise ValueError(f"day {day} is more than {_FILL_HISTORY.days} days ago")

    def _orders_params(self, day: date, *, filled: str, order: str) -> dict[str, str]:
        """하루의 주문체결조회 인자. filled는 00 전체·01 체결, order는 00 역순·01 정순이다."""
        text = day.strftime("%Y%m%d")
        return {
            **self._account(),
            "INQR_STRT_DT": text,
            "INQR_END_DT": text,
            "SLL_BUY_DVSN_CD": "00",
            "PDNO": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CCLD_DVSN": filled,
            "INQR_DVSN": order,
            "INQR_DVSN_1": "",
            "INQR_DVSN_3": "00",
            "EXCG_ID_DVSN_CD": self._exchange,
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }

    def _sent_requests(self) -> Mapping[tuple[str, str], OrderRequest]:
        """(날짜, 주문 번호)마다 이 구현이 보낸 주문. 기록이 없는 구현은 비었다."""
        return {}

    def _get_day_orders(self, day: date) -> Iterable[DayOrder]:
        return [order for order, _ in self._day_orders_and_rows(day)]

    def _day_orders_and_rows(self, day: date) -> list[tuple[DayOrder, dict[str, object]]]:
        """하루의 주문과 그 응답 줄."""
        self._check_day(day)
        sent = self._sent_requests()
        # 읽는 동안 새 주문이 생겨도 앞쪽이 밀리지 않게 정순으로 읽는다.
        params = self._orders_params(day, filled="00", order="01")
        rows: dict[str, dict[str, object]] = {}
        reported = Decimal(0)
        for payload in self._pages(
            self._codes.orders, ORDERS_PATH, params, full_page=self._orders_page, strict=True
        ):
            for row in self._rows(payload, "output1"):
                order_id = self._field(row, "odno")
                if order_id in rows:
                    raise self._malformed(f"order {order_id} appears twice")
                rows[order_id] = row
            reported = max(reported, self._reported_quantity(payload))
        originals = {found for row in rows.values() if (found := optional(row, "orgn_odno")) is not None}
        if missing := originals - rows.keys():
            raise self._malformed(f"original order {min(missing)} is not in the list")
        orders = [self._day_order(row, day, sent, order_id in originals) for order_id, row in rows.items()]
        self._check_total(orders, reported)
        self._log.info("%s orders on %s: %d", self._codes.orders, day, len(orders))
        return list(zip(orders, rows.values(), strict=True))

    def _reported_quantity(self, payload: Mapping[str, object]) -> Decimal:
        """답이 말하는 총주문수량. 없거나 수가 아니면 다 읽었는지 알 수 없으므로 MALFORMED다."""
        summary = payload.get("output2")
        if isinstance(summary, list) and len(summary) == 1:
            summary = summary[0]
        if not isinstance(summary, dict):
            raise self._malformed("the order list has no totals")
        return self._shares(summary, "tot_ord_qty")

    def _check_total(self, orders: Iterable[DayOrder], reported: Decimal) -> None:
        """읽은 줄로 총주문수량을 설명하지 못하면 빠진 주문이 있을 수 있으므로 MALFORMED다."""
        everything = placed = Decimal(0)
        for item in orders:
            quantity = item.order.request.quantity
            everything += quantity
            if item.original_order_id is None:
                placed += quantity
        # 정정·취소 요청을 총수량에 넣는지 모른다. 그 사이의 값이면 요청의 수량이 빠진 주문을 가렸을 수 있다.
        if reported > placed and reported != everything:
            raise self._malformed(f"the answer reports {reported} ordered shares but the orders add up to {everything}")

    def _day_order(
        self,
        row: dict[str, object],
        day: date,
        sent: Mapping[tuple[str, str], OrderRequest],
        followed: bool,
    ) -> DayOrder:
        """주문 행 하나. 수량이 서로 맞지 않거나 줄어든 까닭을 모르면 MALFORMED다."""
        order_id = self._field(row, "odno")
        original = optional(row, "orgn_odno")
        text = day.strftime("%Y%m%d")
        if self._field(row, "ord_dt") != text:
            raise self._malformed(f"order {order_id} is of another day")
        quantity, filled, remaining, rejected, cancelled = (
            self._shares(row, name) for name in ("ord_qty", "tot_ccld_qty", "rmn_qty", "rjct_qty", "cncl_cfrm_qty")
        )
        gone = quantity - filled - remaining - rejected
        if quantity == 0 or gone < 0 or cancelled > gone:
            raise self._malformed(f"order {order_id} has quantities that do not add up")
        flag = row.get("cncl_yn")
        flag = flag.strip() if isinstance(flag, str) else None
        if flag not in ("", "N", "Y"):
            raise self._malformed(f"order {order_id} has an unknown cancel flag")
        # 취소확인수량은 줄어든 수량과 같아야 한다. 0인데 취소 여부가 Y인 것은 문서의 예에 있어 받는다.
        # 정정으로 옮겨 간 몫과 정정·취소 요청의 줄은 취소확인수량만으로 설명되지 않는다.
        explained = cancelled == gone or (cancelled == 0 and flag == "Y") or followed or original is not None
        if not explained:
            raise self._malformed(f"order {order_id} lost {gone} shares for an unknown reason")
        if remaining > 0:
            if flag == "Y" or rejected > 0:
                raise self._malformed(f"order {order_id} is both open and closed")
            status = OrderStatus.PENDING if filled == 0 else OrderStatus.PARTIALLY_FILLED
        elif filled == quantity:
            status = OrderStatus.FILLED
        elif rejected == quantity:
            status = OrderStatus.REJECTED
        elif rejected > 0:
            raise self._malformed(f"order {order_id} is partly rejected")
        else:
            status = OrderStatus.CANCELLED
        symbol = self._field(row, "pdno")
        side = _SIDES.get(optional(row, "sll_buy_dvsn_cd") or "")
        request = sent.get((text, order_id))
        if request is None or (request.instrument.symbol, request.quantity, request.side) != (symbol, quantity, side):
            request = self._request_from_row(row, text, order_id, symbol, quantity)
        submitted_at = kst_time(day, optional(row, "ord_tmd"))
        if submitted_at is None:
            raise self._malformed(f"order {order_id} has a bad time")
        return self._value(
            lambda: DayOrder(
                order=Order(
                    order_id=order_id,
                    request=request,
                    status=status,
                    filled_quantity=filled,
                    submitted_at=submitted_at,
                ),
                original_order_id=original,
            )
        )

    def _get_fill_summaries(self, day: date) -> Iterable[OrderFillSummary]:
        self._check_day(day)
        params = self._orders_params(day, filled="01", order="01")
        summaries: dict[str, OrderFillSummary] = {}
        for payload in self._pages(
            self._codes.orders, ORDERS_PATH, params, full_page=self._orders_page
        ):
            for row in self._rows(payload, "output1"):
                summary = self._fill_from_row(row, day)
                if summary is None:
                    continue
                if summary.order_id in summaries:
                    raise self._malformed(f"order {summary.order_id} appears twice")
                summaries[summary.order_id] = summary
        self._log.info("%s fills on %s: %d orders", self._codes.orders, day, len(summaries))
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
        side = _SIDES.get(optional(row, "sll_buy_dvsn_cd") or "")
        if side is None:
            raise self._malformed(f"order {order_id} has an unknown side")
        average = self._number(row, "avg_prvs", blank_is_zero=True)
        if average <= 0:
            raise self._malformed(f"order {order_id} has fills but no average price")
        amount = self._number(row, "tot_ccld_amt", blank_is_zero=True)
        ordered_at = kst_time(day, optional(row, "ord_tmd"))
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
                notified_at=kst_time(day, optional(row, "infm_tmd")),
                # 응답 행에 주문마다의 수수료·세금이 없다. 0으로 적지 않는다.
                fee=None,
                tax=None,
                original_order_id=optional(row, "orgn_odno"),
            )
        )

    def _request_from_row(
        self, row: dict[str, object], day: str, order_id: str, symbol: str, quantity: Decimal
    ) -> OrderRequest:
        side = _SIDES.get(optional(row, "sll_buy_dvsn_cd") or "")
        if side is None:
            raise self._malformed(f"order {order_id} has an unknown side")
        price = self._number(row, "ord_unpr", blank_is_zero=True)
        is_market = optional(row, "ord_dvsn_cd") == "01" or price == 0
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

    def _call(self, tr_id: str, path: str, **options: object) -> KisReply:
        try:
            return self._session.call(tr_id, path, **options)  # type: ignore[arg-type]
        except MarketDataError as error:
            raise KisBrokerError(str(error), kind=error.kind, code=error.code) from None

    def _pages(
        self,
        tr_id: str,
        path: str,
        params: Mapping[str, str],
        *,
        full_page: int,
        strict: bool | None = None,
    ) -> list[dict[str, object]]:
        """연속 조회로 끝까지 받은 응답들. strict면 끝까지 읽었다고 확신할 수 없는 답은 MALFORMED다."""
        strict = self._strict if strict is None else strict
        current = dict(params)
        tr_cont = ""
        payloads = []
        seen = set()
        for _ in range(_MAX_PAGES):
            reply = self._call(tr_id, path, params=current, tr_cont=tr_cont)
            payloads.append(reply.payload)
            more = reply.tr_cont in _MORE_PAGES
            if strict:
                self._check_page(tr_id, reply, full_page)
            if not more:
                return payloads
            current["CTX_AREA_FK100"] = _context(reply.payload, "ctx_area_fk100")
            current["CTX_AREA_NK100"] = _context(reply.payload, "ctx_area_nk100")
            key = (current["CTX_AREA_FK100"], current["CTX_AREA_NK100"])
            if strict and (not key[1].strip() or key in seen):
                raise self._malformed(f"{tr_id} has another page but no new key for it")
            seen.add(key)
            tr_cont = "N"
        raise self._malformed(f"{tr_id} did not end within {_MAX_PAGES} pages")

    def _check_status(self, tr_id: str, reply: KisReply) -> None:
        if reply.status != 200:
            raise self._malformed(f"{tr_id} says it succeeded but came with HTTP {reply.status}")

    def _check_page(self, tr_id: str, reply: KisReply, full_page: int) -> None:
        self._check_status(tr_id, reply)
        rows = reply.payload.get("output1")
        if not isinstance(rows, list):
            # 0건은 빈 목록으로 온다고 본다. 칸이 없으면 0건인지 모른다.
            raise self._malformed(f"{tr_id} has no output1 list")
        if reply.tr_cont in _MORE_PAGES or reply.tr_cont in _LAST_PAGES:
            return
        if reply.tr_cont:
            raise self._malformed(f"{tr_id} returned an unknown tr_cont {reply.tr_cont!r}")
        if len(rows) >= full_page:
            raise self._malformed(f"{tr_id} returned a full page without saying whether it is the last")
        if _context(reply.payload, "ctx_area_nk100").strip():
            # 더 있다는 말도 끝이라는 말도 없이 다음 쪽의 열쇠만 왔다.
            raise self._malformed(f"{tr_id} returned a key for another page without saying whether there is one")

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
        value = optional(row, name)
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
        exponent = number.as_tuple().exponent
        if number.adjusted() > _MAX_DIGITS or (isinstance(exponent, int) and exponent < -_MAX_DIGITS):
            raise self._malformed(f"{name} is too large or too fine")
        return number

    def _shares(self, row: Mapping[str, object], name: str) -> Decimal:
        """주식 수: 숫자만으로 적은 0 이상의 정수."""
        value = row.get(name)
        text = value.strip() if isinstance(value, str) else ""
        if not _SHARES.fullmatch(text):
            raise self._malformed(f"{name} is not a whole number of shares")
        return Decimal(text)

    def _value[T](self, make: Callable[[], T]) -> T:
        """응답에서 만든 값 타입이 규칙을 어기면 MALFORMED로 바꾼다."""
        try:
            return make()
        except (ValueError, TypeError, ArithmeticError) as error:
            raise self._malformed(f"response does not fit {type(error).__name__}: {error}") from None

    def _malformed(self, message: str) -> KisBrokerError:
        return KisBrokerError(self._session.hide(message), kind=FailureKind.MALFORMED)


def _stock(symbol: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


def optional(row: Mapping[str, object], name: str) -> str | None:
    """줄에서 빈칸이 아닌 글을 꺼낸다. 없거나 빈칸이면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    value = row.get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _context(payload: Mapping[str, object], name: str) -> str:
    value = payload.get(name)
    return value if isinstance(value, str) else ""


def kst_time(day: date, clock: str | None) -> datetime | None:
    """그 날의 HHMMSS를 한국 시각으로 읽는다. 틀리면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    if clock is None or not _CLOCK.fullmatch(clock):
        return None
    try:
        return datetime(
            day.year, day.month, day.day, int(clock[:2]), int(clock[2:4]), int(clock[4:]),
            tzinfo=KST,
        )
    except ValueError:
        return None


def utc_now() -> datetime:
    """UTC 지금.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    return datetime.now(UTC)


def read_named(lookup: Callable[[str], str | None], name: str) -> str:
    """이름으로 키를 읽는다. 실패하면 이름만 담은 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    try:
        value = lookup(name)
    except Exception as error:
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣는다.
        raise BrokerError(f"cannot read {name}: {type(error).__name__}") from None
    if not isinstance(value, str) or not value.strip():
        raise BrokerError(f"{name} is not set")
    return value.strip()


def split_account(value: str, name: str) -> tuple[str, str]:
    """계좌 번호 설정을 앞 8자리와 상품코드로 나눈다. 오류에는 이름만 담는다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    match = _ACCOUNT_SETTING.fullmatch(value)
    if match is None:
        raise ValueError(f"{name} must be 8 digits, optionally followed by a 2-digit code")
    return match.group(1), match.group(2) or "01"
