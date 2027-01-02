"""저장된 실시간 호가·체결로 구현 부족분(Implementation Shortfall)과 지정가 집행을 사후 측정하는 순수 함수들.

주문·계좌·증권사 API를 부르지 않는다. 독립 4층(M11-T1, S81) 도입 여부 판단을 위한 오프라인 측정 기반이다.

@doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from roboframework.broker import OrderSide
from roboframework.market import require_decimal
from roboframework.storage.realtime import BookSnapshot, TradeTick

_BP = Decimal(10_000)
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class BookMetrics:
    """호가 스냅숏 한 장의 최우선 호가·스프레드·잔량 불균형.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """

    best_bid: Decimal
    best_ask: Decimal
    mid_price: Decimal
    spread_bps: float
    imbalance_l1: float
    imbalance_total: float


@dataclass(frozen=True, slots=True, kw_only=True)
class FillSimulation:
    """시장가 또는 지정가 주문 한 건의 사후 체결 시뮬레이션 결과.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """

    side: OrderSide
    ordered_quantity: int
    filled_quantity: int
    unfilled_quantity: int
    average_price: Decimal | None
    reference_price: Decimal
    levels_used: int
    realized_shortfall_bps: float | None
    total_shortfall_bps: float | None


def shortfall_bps(side: OrderSide, execution_price: Decimal, reference_price: Decimal) -> float:
    """기준가 대비 체결 손실률(bp). 양수면 불리, 음수면 유리하게 체결했다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    if not isinstance(side, OrderSide):
        raise TypeError(f"side must be OrderSide, got {type(side).__name__}")
    executed = require_decimal(execution_price, "execution_price")
    reference = require_decimal(reference_price, "reference_price")
    if executed <= 0 or reference <= 0:
        raise ValueError("execution_price and reference_price must be positive")
    diff = executed - reference if side is OrderSide.BUY else reference - executed
    return float((diff / reference) * _BP)


def total_shortfall_bps(
    side: OrderSide,
    *,
    ordered_quantity: int,
    filled_quantity: int,
    average_price: Decimal | None,
    reference_price: Decimal,
    fallback_price: Decimal,
) -> float:
    """체결 손실과 미체결 잔량의 기회비용(`fallback_price` 기준)을 수량 가중 합산한 총 손실(bp).

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    if type(ordered_quantity) is not int or ordered_quantity <= 0:
        raise ValueError(f"ordered_quantity must be a positive int, got {ordered_quantity!r}")
    if type(filled_quantity) is not int or not 0 <= filled_quantity <= ordered_quantity:
        raise ValueError(f"filled_quantity must be in 0..{ordered_quantity}, got {filled_quantity!r}")
    unfilled = ordered_quantity - filled_quantity
    filled_cost = 0.0
    if filled_quantity > 0:
        if average_price is None:
            raise ValueError("average_price is required when filled_quantity > 0")
        filled_cost = filled_quantity * shortfall_bps(side, average_price, reference_price)
    unfilled_cost = 0.0
    if unfilled > 0:
        unfilled_cost = unfilled * shortfall_bps(side, fallback_price, reference_price)
    return (filled_cost + unfilled_cost) / ordered_quantity


def summarize_order_book(book: BookSnapshot) -> BookMetrics:
    """10단계 호가 스냅숏에서 스프레드(bp)와 1단계·전체 잔량 불균형을 계산한다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    best_bid, bid_qty_1 = book.bids[0]
    best_ask, ask_qty_1 = book.asks[0]
    if best_bid <= 0 or best_ask <= 0:
        raise ValueError("best bid and best ask must be positive")
    mid = (best_bid + best_ask) / Decimal(2)
    spread = float(((best_ask - best_bid) / mid) * _BP)
    depth_l1 = bid_qty_1 + ask_qty_1
    imbalance_l1 = float((bid_qty_1 - ask_qty_1) / depth_l1) if depth_l1 > 0 else 0.0
    depth_total = book.total_bid_quantity + book.total_ask_quantity
    imbalance_total = (
        float((book.total_bid_quantity - book.total_ask_quantity) / depth_total) if depth_total > 0 else 0.0
    )
    return BookMetrics(
        best_bid=best_bid,
        best_ask=best_ask,
        mid_price=mid,
        spread_bps=spread,
        imbalance_l1=imbalance_l1,
        imbalance_total=imbalance_total,
    )


def _walk_book(
    side: OrderSide, quantity: int, book: BookSnapshot
) -> tuple[int, Decimal, int]:
    """반대 10단계 호가를 소진해 (체결 수량, 체결 금액 합, 사용한 단계 수)를 돌려준다."""
    levels = book.asks if side is OrderSide.BUY else book.bids
    remaining = quantity
    filled = 0
    notional = _ZERO
    levels_used = 0
    for price, available in levels:
        if remaining <= 0:
            break
        if price <= 0 or available <= 0:
            continue
        take = min(remaining, int(available))
        if take <= 0:
            continue
        filled += take
        notional += price * take
        remaining -= take
        levels_used += 1
    return filled, notional, levels_used


def simulate_market_order(
    side: OrderSide,
    quantity: int,
    book: BookSnapshot,
    *,
    reference_price: Decimal | None = None,
    fallback_price: Decimal | None = None,
) -> FillSimulation:
    """10단계 호가를 즉시 소진하는 시장가 주문을 시뮬레이션한다.

    기준가를 생략하면 호가 중간가를 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    if not isinstance(side, OrderSide):
        raise TypeError(f"side must be OrderSide, got {type(side).__name__}")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError(f"quantity must be a positive int, got {quantity!r}")
    ref = summarize_order_book(book).mid_price if reference_price is None else require_decimal(reference_price, "reference_price")
    filled, notional, levels_used = _walk_book(side, quantity, book)
    average = (notional / Decimal(filled)) if filled > 0 else None
    realized = shortfall_bps(side, average, ref) if average is not None else None
    total = (
        total_shortfall_bps(
            side,
            ordered_quantity=quantity,
            filled_quantity=filled,
            average_price=average,
            reference_price=ref,
            fallback_price=fallback_price,
        )
        if fallback_price is not None
        else (realized if filled == quantity else None)
    )
    return FillSimulation(
        side=side,
        ordered_quantity=quantity,
        filled_quantity=filled,
        unfilled_quantity=quantity - filled,
        average_price=average,
        reference_price=ref,
        levels_used=levels_used,
        realized_shortfall_bps=realized,
        total_shortfall_bps=total,
    )


def simulate_limit_order(
    side: OrderSide,
    quantity: int,
    *,
    limit_price: Decimal,
    reference_price: Decimal,
    trades: Sequence[TradeTick],
    fallback_price: Decimal | None = None,
    include_touch: bool = False,
    timeout_fallback_book: BookSnapshot | None = None,
) -> FillSimulation:
    """체결 틱 열을 이용해 수동 지정가 주문을 시뮬레이션한다.

    기본값(`include_touch=False`)은 큐 우선순위 낙관 편향을 피하려고
    매수는 지정가 **미만**, 매도는 지정가 **초과** 체결만 인정한다.
    `timeout_fallback_book`을 주면 남은 수량을 해당 시점의 반대 호가로 즉시 체결한다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    if not isinstance(side, OrderSide):
        raise TypeError(f"side must be OrderSide, got {type(side).__name__}")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError(f"quantity must be a positive int, got {quantity!r}")
    limit = require_decimal(limit_price, "limit_price")
    ref = require_decimal(reference_price, "reference_price")
    if limit <= 0 or ref <= 0:
        raise ValueError("limit_price and reference_price must be positive")

    remaining = quantity
    filled = 0
    notional = _ZERO
    for tick in trades:
        if remaining <= 0:
            break
        if tick.volume <= 0:
            continue
        if side is OrderSide.BUY:
            eligible = tick.price <= limit if include_touch else tick.price < limit
        else:
            eligible = tick.price >= limit if include_touch else tick.price > limit
        if not eligible:
            continue
        take = min(remaining, int(tick.volume))
        if take <= 0:
            continue
        filled += take
        notional += limit * take
        remaining -= take

    levels_used = 0
    if remaining > 0 and timeout_fallback_book is not None:
        cross_filled, cross_notional, levels_used = _walk_book(side, remaining, timeout_fallback_book)
        filled += cross_filled
        notional += cross_notional
        remaining -= cross_filled

    average = (notional / Decimal(filled)) if filled > 0 else None
    realized = shortfall_bps(side, average, ref) if average is not None else None
    total = (
        total_shortfall_bps(
            side,
            ordered_quantity=quantity,
            filled_quantity=filled,
            average_price=average,
            reference_price=ref,
            fallback_price=fallback_price,
        )
        if fallback_price is not None
        else (realized if filled == quantity else None)
    )
    return FillSimulation(
        side=side,
        ordered_quantity=quantity,
        filled_quantity=filled,
        unfilled_quantity=remaining,
        average_price=average,
        reference_price=ref,
        levels_used=levels_used,
        realized_shortfall_bps=realized,
        total_shortfall_bps=total,
    )
