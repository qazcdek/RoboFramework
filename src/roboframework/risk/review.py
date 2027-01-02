"""계좌 상태와 제안 주문을 받아 주문마다 통과·거부를 내는 순수 판정.

@doc: knowledge/semantic/design/EngineRisk.md#4-계좌-상태와-판정
"""

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from roboframework.broker import OrderRequest, OrderSide
from roboframework.market import Currency, Instrument, require_decimal
from roboframework.risk.limits import RiskLimits

_ZERO = Decimal(0)


def _require_type(value: object, expected: type, name: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")


def _quantities(value: object, name: str, *, positive: bool) -> Mapping[Instrument, Decimal]:
    _require_type(value, Mapping, name)
    copied: dict[Instrument, Decimal] = {}
    for instrument, amount in value.items():  # type: ignore[attr-defined]
        _require_type(instrument, Instrument, f"{name} key")
        number = require_decimal(amount, f"{name}[{instrument.symbol}]")
        if (positive and number <= 0) or number == 0:
            raise ValueError(f"{name}[{instrument.symbol}] is out of range: {number}")
        copied[instrument] = number
    return MappingProxyType(copied)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountState:
    """판정할 때의 계좌 상태. 주문 구성 요소가 채운다.

    @doc: knowledge/semantic/design/EngineRisk.md#41-accountstate
    """

    currency: Currency = Currency.KRW
    cash: Decimal
    equity: Decimal
    day_start_equity: Decimal
    baseline_equity: Decimal
    holdings: Mapping[Instrument, Decimal] = field(default_factory=dict)
    last_prices: Mapping[Instrument, Decimal] = field(default_factory=dict)
    ordered_value_today: Decimal = _ZERO
    order_count_today: int = 0

    def __post_init__(self) -> None:
        _require_type(self.currency, Currency, "currency")
        require_decimal(self.cash, "cash")
        if require_decimal(self.equity, "equity") < 0:
            raise ValueError(f"equity must not be negative, got {self.equity}")
        for name in ("day_start_equity", "baseline_equity"):
            if require_decimal(getattr(self, name), name) <= 0:
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")
        if require_decimal(self.ordered_value_today, "ordered_value_today") < 0:
            raise ValueError(f"ordered_value_today must not be negative, got {self.ordered_value_today}")
        count = self.order_count_today
        if not isinstance(count, int) or isinstance(count, bool):
            raise TypeError(f"order_count_today must be int, got {type(count).__name__}")
        if count < 0:
            raise ValueError(f"order_count_today must not be negative, got {count}")
        object.__setattr__(self, "holdings", _quantities(self.holdings, "holdings", positive=False))
        object.__setattr__(
            self, "last_prices", _quantities(self.last_prices, "last_prices", positive=True)
        )


class RejectReason(enum.StrEnum):
    """거부 이유.

    @doc: knowledge/semantic/design/EngineRisk.md#42-판정-결과
    """

    HALTED = "halted"
    BAD_SETTINGS = "bad_settings"
    CURRENCY = "currency"
    NO_PRICE = "no_price"
    PRICE_DEVIATION = "price_deviation"
    ORDER_VALUE = "order_value"
    DAILY_ORDER_VALUE = "daily_order_value"
    DAILY_ORDER_COUNT = "daily_order_count"
    DAILY_LOSS = "daily_loss"
    TOTAL_LOSS = "total_loss"
    POSITION_WEIGHT = "position_weight"
    INSUFFICIENT_CASH = "insufficient_cash"
    OVERSELL = "oversell"
    ACCOUNT_VALUE = "account_value"


@dataclass(frozen=True, slots=True, kw_only=True)
class Rejection:
    """거부 하나. 걸린 값과 한도를 설명에 담는다.

    @doc: knowledge/semantic/design/EngineRisk.md#42-판정-결과
    """

    reason: RejectReason
    detail: str

    def __post_init__(self) -> None:
        _require_type(self.reason, RejectReason, "reason")
        _require_type(self.detail, str, "detail")


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskDecision:
    """주문 하나의 판정. 거부 이유가 없으면 통과다.

    @doc: knowledge/semantic/design/EngineRisk.md#42-판정-결과
    """

    request: OrderRequest
    rejections: tuple[Rejection, ...] = ()

    def __post_init__(self) -> None:
        _require_type(self.request, OrderRequest, "request")
        rejections = tuple(self.rejections)
        for rejection in rejections:
            _require_type(rejection, Rejection, "rejection")
        object.__setattr__(self, "rejections", rejections)

    @property
    def approved(self) -> bool:
        return not self.rejections


def _checked_orders(orders: Iterable[OrderRequest]) -> tuple[OrderRequest, ...]:
    checked = tuple(orders)
    seen: set[str] = set()
    for order in checked:
        _require_type(order, OrderRequest, "order")
        if order.client_order_id in seen:
            raise ValueError(f"duplicate client_order_id {order.client_order_id!r}")
        seen.add(order.client_order_id)
    return checked


def reject_all(
    orders: Iterable[OrderRequest], reason: RejectReason, detail: str
) -> tuple[RiskDecision, ...]:
    """모든 주문을 한 이유로 거부한다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    rejection = Rejection(reason=reason, detail=detail)
    return tuple(RiskDecision(request=order, rejections=(rejection,)) for order in _checked_orders(orders))


class _Running:
    """한 번의 판정에서 앞서 통과한 주문을 반영한 값."""

    def __init__(self, state: AccountState) -> None:
        self.ordered_value = state.ordered_value_today
        self.order_count = state.order_count_today
        self.cash = state.cash
        self.holdings = dict(state.holdings)

    def held(self, instrument: Instrument) -> Decimal:
        return self.holdings.get(instrument, _ZERO)

    def apply(self, order: OrderRequest, value: Decimal) -> None:
        self.ordered_value += value
        self.order_count += 1
        signed = order.quantity if order.side is OrderSide.BUY else -order.quantity
        self.holdings[order.instrument] = self.held(order.instrument) + signed
        self.cash += -value if order.side is OrderSide.BUY else value


def review_orders(
    limits: RiskLimits,
    state: AccountState,
    orders: Iterable[OrderRequest],
    *,
    halted: bool,
) -> tuple[RiskDecision, ...]:
    """주문마다 판정해 받은 순서대로 돌려준다. 통과한 주문만 뒤 판정에 반영한다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    _require_type(limits, RiskLimits, "limits")
    _require_type(state, AccountState, "state")
    _require_type(halted, bool, "halted")
    checked = _checked_orders(orders)
    if halted:
        return reject_all(checked, RejectReason.HALTED, "emergency halt is on")
    running = _Running(state)
    decisions = []
    for order in checked:
        rejections, value = _review_one(limits, state, running, order)
        if not rejections:
            running.apply(order, value)
        decisions.append(RiskDecision(request=order, rejections=tuple(rejections)))
    return tuple(decisions)


def _review_one(
    limits: RiskLimits, state: AccountState, running: _Running, order: OrderRequest
) -> tuple[list[Rejection], Decimal]:
    instrument = order.instrument
    rejections: list[Rejection] = []
    if instrument.currency is not state.currency:
        rejections.append(
            Rejection(
                reason=RejectReason.CURRENCY,
                detail=f"{instrument.currency} instrument in {state.currency} account",
            )
        )
    last = state.last_prices.get(instrument)
    if last is None:
        rejections.append(Rejection(reason=RejectReason.NO_PRICE, detail="no last price"))
    if rejections or last is None:
        return rejections, _ZERO
    # 시장가 주문은 limit_price가 None이다.
    price = last if order.limit_price is None else order.limit_price
    value = order.quantity * price * instrument.multiplier
    rejections.extend(_order_limits(limits, running, order, last, value))
    if order.side is OrderSide.BUY:
        rejections.extend(_buy_limits(limits, state, running, order, last, value))
    elif order.quantity > running.held(instrument):
        rejections.append(
            Rejection(
                reason=RejectReason.OVERSELL,
                detail=f"sell {order.quantity} > held {running.held(instrument)}",
            )
        )
    return rejections, value


def _order_limits(
    limits: RiskLimits, running: _Running, order: OrderRequest, last: Decimal, value: Decimal
) -> list[Rejection]:
    rejections = []
    if order.limit_price is not None:
        deviation = abs(order.limit_price - last) / last
        if deviation > limits.max_price_deviation:
            rejections.append(
                Rejection(
                    reason=RejectReason.PRICE_DEVIATION,
                    detail=f"limit {order.limit_price} vs last {last}: "
                    f"{deviation} > {limits.max_price_deviation}",
                )
            )
    if value > limits.max_order_value:
        rejections.append(
            Rejection(
                reason=RejectReason.ORDER_VALUE,
                detail=f"order value {value} > {limits.max_order_value}",
            )
        )
    daily_value = running.ordered_value + value
    if daily_value > limits.max_daily_order_value:
        rejections.append(
            Rejection(
                reason=RejectReason.DAILY_ORDER_VALUE,
                detail=f"daily order value {daily_value} > {limits.max_daily_order_value}",
            )
        )
    if running.order_count + 1 > limits.max_daily_order_count:
        rejections.append(
            Rejection(
                reason=RejectReason.DAILY_ORDER_COUNT,
                detail=f"daily order count {running.order_count + 1} > "
                f"{limits.max_daily_order_count}",
            )
        )
    return rejections


def _buy_limits(
    limits: RiskLimits,
    state: AccountState,
    running: _Running,
    order: OrderRequest,
    last: Decimal,
    value: Decimal,
) -> list[Rejection]:
    rejections = []
    daily_loss = (state.day_start_equity - state.equity) / state.day_start_equity
    if daily_loss >= limits.max_daily_loss:
        rejections.append(
            Rejection(
                reason=RejectReason.DAILY_LOSS,
                detail=f"daily loss {daily_loss} >= {limits.max_daily_loss}",
            )
        )
    total_loss = (state.baseline_equity - state.equity) / state.baseline_equity
    if total_loss >= limits.max_total_loss:
        rejections.append(
            Rejection(
                reason=RejectReason.TOTAL_LOSS,
                detail=f"total loss {total_loss} >= {limits.max_total_loss}",
            )
        )
    if limits.max_account_value is not None and state.equity > limits.max_account_value:
        rejections.append(
            Rejection(
                reason=RejectReason.ACCOUNT_VALUE,
                detail=f"account value {state.equity} > {limits.max_account_value}",
            )
        )
    after = (running.held(order.instrument) + order.quantity) * last * order.instrument.multiplier
    if state.equity == 0 or after / state.equity > limits.max_position_weight:
        weight = "unbounded" if state.equity == 0 else str(after / state.equity)
        rejections.append(
            Rejection(
                reason=RejectReason.POSITION_WEIGHT,
                detail=f"position weight {weight} > {limits.max_position_weight}",
            )
        )
    if value > running.cash:
        rejections.append(
            Rejection(
                reason=RejectReason.INSUFFICIENT_CASH,
                detail=f"buy value {value} > available cash {running.cash}",
            )
        )
    return rejections
