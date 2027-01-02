"""증권사 계좌에 대한 추상 클래스와 주문·잔고 타입.

@doc: knowledge/semantic/design/Connectors.md#5-증권사-연결
"""

import enum
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

from roboframework.market import (
    Currency,
    Instrument,
    require_aware,
    require_decimal,
    require_text,
)


def _require_type(value: object, expected: type, name: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")


class AccountMode(enum.StrEnum):
    """계좌 종류.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    PAPER = "paper"
    LIVE = "live"


class OrderSide(enum.StrEnum):
    """매수와 매도.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    BUY = "buy"
    SELL = "sell"


class OrderType(enum.StrEnum):
    """시장가와 지정가.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    MARKET = "market"
    LIMIT = "limit"


class OrderStatus(enum.StrEnum):
    """주문 상태.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    PENDING = "pending"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"

    @property
    def is_open(self) -> bool:
        """아직 체결될 수 있는 상태면 참."""
        return self in (OrderStatus.PENDING, OrderStatus.PARTIALLY_FILLED)


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderRequest:
    """엔진이 내려는 주문.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    instrument: Instrument
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    limit_price: Decimal | None = None
    client_order_id: str

    def __post_init__(self) -> None:
        _require_type(self.instrument, Instrument, "instrument")
        _require_type(self.side, OrderSide, "side")
        if require_decimal(self.quantity, "quantity") <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        _require_type(self.order_type, OrderType, "order_type")
        require_text(self.client_order_id, "client_order_id")
        if self.order_type is OrderType.LIMIT:
            if self.limit_price is None:
                raise ValueError("limit order requires limit_price")
            if require_decimal(self.limit_price, "limit_price") <= 0:
                raise ValueError(f"limit_price must be positive, got {self.limit_price}")
        elif self.limit_price is not None:
            raise ValueError("market order must not have limit_price")


@dataclass(frozen=True, slots=True, kw_only=True)
class Order:
    """증권사가 받은 주문과 그 상태.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    order_id: str
    request: OrderRequest
    status: OrderStatus
    filled_quantity: Decimal
    submitted_at: datetime

    def __post_init__(self) -> None:
        require_text(self.order_id, "order_id")
        _require_type(self.request, OrderRequest, "request")
        _require_type(self.status, OrderStatus, "status")
        filled = require_decimal(self.filled_quantity, "filled_quantity")
        require_aware(self.submitted_at, "submitted_at")
        quantity = self.request.quantity
        allowed = {
            OrderStatus.PENDING: filled == 0,
            OrderStatus.REJECTED: filled == 0,
            OrderStatus.PARTIALLY_FILLED: 0 < filled < quantity,
            OrderStatus.FILLED: filled == quantity,
            OrderStatus.CANCELLED: 0 <= filled < quantity,
        }
        if not allowed[self.status]:
            raise ValueError(
                f"filled_quantity {filled} does not fit status {self.status} of quantity {quantity}"
            )

    @property
    def remaining_quantity(self) -> Decimal:
        """주문 수량에서 체결 수량을 뺀 값."""
        return self.request.quantity - self.filled_quantity


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderFillSummary:
    """주문 하나의 체결을 합친 것. 체결 한 건마다가 아니다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    order_id: str
    instrument: Instrument
    side: OrderSide
    filled_quantity: Decimal
    average_price: Decimal
    filled_amount: Decimal | None
    ordered_at: datetime
    notified_at: datetime | None = None
    fee: Decimal | None = None
    tax: Decimal | None = None
    original_order_id: str | None = None

    def __post_init__(self) -> None:
        require_text(self.order_id, "order_id")
        _require_type(self.instrument, Instrument, "instrument")
        _require_type(self.side, OrderSide, "side")
        for name in ("filled_quantity", "average_price"):
            if require_decimal(getattr(self, name), name) <= 0:
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")
        if self.filled_amount is not None and require_decimal(self.filled_amount, "filled_amount") <= 0:
            raise ValueError(f"filled_amount must be positive, got {self.filled_amount}")
        require_aware(self.ordered_at, "ordered_at")
        if self.notified_at is not None:
            require_aware(self.notified_at, "notified_at")
        for name in ("fee", "tax"):
            value = getattr(self, name)
            if value is not None and require_decimal(value, name) < 0:
                raise ValueError(f"{name} must not be negative, got {value}")
        if self.original_order_id is not None:
            require_text(self.original_order_id, "original_order_id")


@dataclass(frozen=True, slots=True, kw_only=True)
class DayOrder:
    """하루의 주문 하나. 정정·취소 요청이면 original_order_id에 원주문 번호가 있다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    order: Order
    original_order_id: str | None = None

    def __post_init__(self) -> None:
        _require_type(self.order, Order, "order")
        if self.original_order_id is not None:
            require_text(self.original_order_id, "original_order_id")
            if self.original_order_id == self.order.order_id:
                raise ValueError("original_order_id must be another order")


@dataclass(frozen=True, slots=True, kw_only=True)
class Position:
    """보유 종목 하나.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    instrument: Instrument
    quantity: Decimal
    average_price: Decimal

    def __post_init__(self) -> None:
        _require_type(self.instrument, Instrument, "instrument")
        if require_decimal(self.quantity, "quantity") == 0:
            raise ValueError("quantity must not be zero")
        if require_decimal(self.average_price, "average_price") < 0:
            raise ValueError(f"average_price must not be negative, got {self.average_price}")


@dataclass(frozen=True, slots=True, kw_only=True)
class CashBalance:
    """통화 하나의 현금.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    currency: Currency
    cash: Decimal
    available: Decimal

    def __post_init__(self) -> None:
        _require_type(self.currency, Currency, "currency")
        require_decimal(self.cash, "cash")
        require_decimal(self.available, "available")


def _as_tuple(value: Iterable[object], item_type: type, name: str) -> tuple:
    items = tuple(value)
    for item in items:
        _require_type(item, item_type, f"{name} item")
    return items


def _require_unique(keys: Iterable[object], name: str) -> None:
    seen: set[object] = set()
    for key in keys:
        if key in seen:
            raise ValueError(f"{name} has duplicate {key!r}")
        seen.add(key)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountSnapshot:
    """한 시점의 계좌 상태.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """

    mode: AccountMode
    balances: tuple[CashBalance, ...]
    positions: tuple[Position, ...]
    open_orders: tuple[Order, ...]
    taken_at: datetime

    def __post_init__(self) -> None:
        _require_type(self.mode, AccountMode, "mode")
        # frozen이라 일반 대입을 막으므로 튜플로 바꿔 담을 때만 object.__setattr__을 쓴다.
        object.__setattr__(self, "balances", _as_tuple(self.balances, CashBalance, "balances"))
        object.__setattr__(self, "positions", _as_tuple(self.positions, Position, "positions"))
        object.__setattr__(self, "open_orders", _as_tuple(self.open_orders, Order, "open_orders"))
        require_aware(self.taken_at, "taken_at")
        _require_unique((b.currency for b in self.balances), "balances")
        _require_unique((p.instrument for p in self.positions), "positions")
        _require_unique((o.order_id for o in self.open_orders), "open_orders")
        for order in self.open_orders:
            if not order.status.is_open:
                raise ValueError(f"open_orders has {order.status} order {order.order_id}")


class BrokerError(Exception):
    """증권사 연결 실패의 기본 예외.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """


class LiveTradingDisabledError(BrokerError):
    """실전 사용을 켜지 않은 채 실전 계좌를 쓰려 했다.

    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """


def _checked_items[T](items: Iterable[object], item_type: type[T]) -> tuple[T, ...]:
    checked = tuple(items)
    for item in checked:
        if not isinstance(item, item_type):
            raise BrokerError(
                f"implementation returned {type(item).__name__}, not {item_type.__name__}"
            )
    return cast(tuple[T, ...], checked)


def _checked_order(order: object) -> Order:
    if not isinstance(order, Order):
        raise BrokerError(f"implementation returned {type(order).__name__}, not Order")
    return order


class BrokerClient(ABC):
    """증권사 계좌 하나에 대한 추상 클래스. 구현은 mode와 보호 메서드만 채운다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """

    def __init__(self, *, allow_live: bool = False) -> None:
        _require_type(allow_live, bool, "allow_live")
        self._allow_live = allow_live

    @property
    def allow_live(self) -> bool:
        """실전 계좌 사용을 켰으면 참."""
        # 구현이 생성자를 부르지 않았어도 실전이 꺼진 쪽으로 동작하게 한다.
        return getattr(self, "_allow_live", False)

    @property
    @abstractmethod
    def mode(self) -> AccountMode:
        """연결된 계좌가 모의인지 실전인지. 구현이 계좌로 판단한다."""

    def get_balances(self) -> tuple[CashBalance, ...]:
        """통화별 현금 잔고를 조회한다."""
        self._ensure_usable()
        return _checked_items(self._get_balances(), CashBalance)

    def get_positions(self) -> tuple[Position, ...]:
        """보유 종목을 조회한다."""
        self._ensure_usable()
        return _checked_items(self._get_positions(), Position)

    def get_open_orders(self) -> tuple[Order, ...]:
        """미체결 주문을 조회한다."""
        self._ensure_usable()
        orders = _checked_items(self._get_open_orders(), Order)
        for order in orders:
            if not order.status.is_open:
                raise BrokerError(f"open order query returned {order.status} order {order.order_id}")
        return orders

    def place_order(self, request: OrderRequest) -> Order:
        """주문을 낸다."""
        _require_type(request, OrderRequest, "request")
        self._ensure_usable()
        order = _checked_order(self._place_order(request))
        if order.request != request:
            raise BrokerError(f"placed order {order.order_id} does not match the request")
        return order

    def cancel_order(self, order_id: str) -> Order:
        """주문을 취소하고 취소 요청 뒤의 주문 상태를 돌려준다."""
        require_text(order_id, "order_id")
        self._ensure_usable()
        order = _checked_order(self._cancel_order(order_id))
        if order.order_id != order_id:
            raise BrokerError(f"cancel of {order_id} returned order {order.order_id}")
        return order

    def snapshot(self) -> AccountSnapshot:
        """잔고, 보유 종목, 미체결 주문을 한 번에 조회한다."""
        self._ensure_usable()
        taken_at = datetime.now(UTC)
        return AccountSnapshot(
            mode=self.mode,
            balances=self.get_balances(),
            positions=self.get_positions(),
            open_orders=self.get_open_orders(),
            taken_at=taken_at,
        )

    def get_fill_summaries(self, day: date) -> tuple[OrderFillSummary, ...]:
        """그 날 체결이 있던 주문마다 합친 체결을 조회한다. 읽기만 한다."""
        if not isinstance(day, date) or isinstance(day, datetime):
            raise TypeError(f"day must be date, got {type(day).__name__}")
        self._ensure_usable()
        summaries = _checked_items(self._get_fill_summaries(day), OrderFillSummary)
        try:
            _require_unique((summary.order_id for summary in summaries), "fill summary order_id")
        except ValueError as error:
            raise BrokerError(str(error)) from None
        return summaries

    def get_day_orders(self, day: date) -> tuple[DayOrder, ...]:
        """그 날의 주문을 누가 냈든 모두 조회한다. 빈 튜플은 0건이고, 모르면 예외다. 읽기만 한다."""
        if not isinstance(day, date) or isinstance(day, datetime):
            raise TypeError(f"day must be date, got {type(day).__name__}")
        self._ensure_usable()
        orders = _checked_items(self._get_day_orders(day), DayOrder)
        try:
            _require_unique((item.order.order_id for item in orders), "day order order_id")
        except ValueError as error:
            raise BrokerError(str(error)) from None
        return orders

    def _ensure_usable(self) -> None:
        mode = self.mode
        if not isinstance(mode, AccountMode):
            raise BrokerError(f"implementation reported mode {mode!r}, not AccountMode")
        if mode is AccountMode.LIVE and not self.allow_live:
            raise LiveTradingDisabledError("live account is connected but live trading is not enabled")

    @abstractmethod
    def _get_balances(self) -> Iterable[CashBalance]:
        """증권사에서 잔고를 조회한다."""

    @abstractmethod
    def _get_positions(self) -> Iterable[Position]:
        """증권사에서 보유 종목을 조회한다."""

    @abstractmethod
    def _get_open_orders(self) -> Iterable[Order]:
        """증권사에서 미체결 주문을 조회한다."""

    @abstractmethod
    def _place_order(self, request: OrderRequest) -> Order:
        """증권사에 주문을 보낸다."""

    @abstractmethod
    def _cancel_order(self, order_id: str) -> Order:
        """증권사에 취소를 보낸다."""

    def _get_fill_summaries(self, day: date) -> Iterable[OrderFillSummary]:
        """증권사에서 그 날의 합친 체결을 조회한다. 기본은 지원하지 않음이다."""
        raise BrokerError(f"{type(self).__name__} does not support fill summaries")

    def _get_day_orders(self, day: date) -> Iterable[DayOrder]:
        """증권사에서 그 날의 주문을 모두 조회한다. 기본은 지원하지 않음이다."""
        raise BrokerError(f"{type(self).__name__} does not support day orders")
