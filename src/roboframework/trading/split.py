"""주문 하나의 금액 한도(하루 금액 한도가 더 작으면 그것)를 넘는 매도를 하루 한도 안에서 여러 주문으로 나누기.

@doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
"""

import re
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from roboframework.broker import OrderRequest, OrderSide
from roboframework.market import AssetClass
from roboframework.risk import AccountState, RiskLimits

# 하루에 오를 수 있는 가장 큰 폭. ETF는 2배 상품의 폭이다. 이만큼 올라 체결돼도 한 조각이 한도를 넘지 않는다.
# @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
PRICE_LIMITS = {AssetClass.STOCK: Decimal("0.30"), AssetClass.ETF: Decimal("0.60")}
# 회차 이름에 들 수 없는 글자라 다른 주문의 이름과 겹치지 않는다.
_PIECE_MARK = "."
_PIECE_NAME = re.compile(r"(.*-[0-9]{3,})\.[0-9]{3,}")


def parent_order_id(client_order_id: str) -> str:
    """조각의 이름에서 나누기 앞의 이름을 돌려준다. 조각이 아니면 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    match = _PIECE_NAME.fullmatch(client_order_id)
    return client_order_id if match is None else match[1]


def is_unsplittable(order: OrderRequest, state: AccountState, limits: RiskLimits) -> bool:
    """1주 값이 한도를 넘어 나눌 수 없는 매도인가. 한도를 고치지 않으면 다음 날에도 거부된다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    if order.side is not OrderSide.SELL or order.instrument not in state.last_prices:
        return False
    return _value(order, state, Decimal(1)) > _order_limit(limits)


def split_sells(
    orders: Sequence[OrderRequest], state: AccountState, limits: RiskLimits
) -> list[OrderRequest]:
    """한도를 넘는 시장가 매도를 조각으로 나눈다. 나눌 것이 없으면 받은 차례 그대로다.

    나누지 않는 매도, 종목을 돌아가며 한 조각씩, 하루 한도에 들지 않는 나머지(종목마다 하나), 매수의 차례다.
    통과 여부는 여기서 정하지 않는다. 모두 위험 관리의 판정을 받는다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    large = [order for order in orders if _piece_size(order, state, limits) is not None]
    if not large:
        return list(orders)
    kept = [order for order in orders if order.side is OrderSide.SELL and order not in large]
    buys = [order for order in orders if order.side is not OrderSide.SELL]
    spent, count = state.ordered_value_today, state.order_count_today
    for order in kept:
        if order.instrument not in state.last_prices:
            continue  # 위험 관리가 가격을 몰라 거부하므로 한도를 쓰지 않는다.
        value = _value(order, state, order.quantity)
        if value <= limits.max_order_value and spent + value <= limits.max_daily_order_value:
            spent, count = spent + value, count + 1
    left = {order.client_order_id: order.quantity for order in large}
    numbers = dict.fromkeys(left, 0)
    pieces: list[OrderRequest] = []
    waiting = large
    while waiting:
        fitting = []
        for order in waiting:
            name = order.client_order_id
            quantity = min(_piece_size(order, state, limits) or order.quantity, left[name])
            value = _value(order, state, quantity)
            if spent + value > limits.max_daily_order_value or count + 1 > limits.max_daily_order_count:
                # 쓴 금액과 수는 늘기만 하므로 이 종목의 나머지는 오늘 더 들지 않는다.
                continue
            spent, count = spent + value, count + 1
            left[name] -= quantity
            numbers[name] += 1
            pieces.append(_piece(order, numbers[name], quantity))
            if left[name] > 0:
                fitting.append(order)
        waiting = fitting
    rest = []
    for order in large:
        name = order.client_order_id
        if numbers[name] == 0:
            rest.append(order)
        elif left[name] > 0:
            rest.append(_piece(order, numbers[name] + 1, left[name]))
    return [*kept, *pieces, *rest, *buys]


def _order_limit(limits: RiskLimits) -> Decimal:
    return min(limits.max_order_value, limits.max_daily_order_value)


def _value(order: OrderRequest, state: AccountState, quantity: Decimal) -> Decimal:
    return quantity * state.last_prices[order.instrument] * order.instrument.multiplier


def _piece_size(order: OrderRequest, state: AccountState, limits: RiskLimits) -> Decimal | None:
    """한 조각의 수량. 나누지 않는 주문(매수, 한도 안, 1주가 한도를 넘음)이면 None이다."""
    instrument = order.instrument
    if order.side is not OrderSide.SELL or instrument not in state.last_prices:
        return None
    limit = _order_limit(limits)
    if _value(order, state, order.quantity) <= limit or is_unsplittable(order, state, limits):
        return None
    share = _value(order, state, Decimal(1))
    room = 1 + PRICE_LIMITS.get(instrument.asset_class, max(PRICE_LIMITS.values()))
    return max(Decimal(1), limit // (share * room))


def _piece(order: OrderRequest, number: int, quantity: Decimal) -> OrderRequest:
    return replace(
        order, quantity=quantity, client_order_id=f"{order.client_order_id}{_PIECE_MARK}{number:03d}"
    )
