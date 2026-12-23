"""주문 기록 줄과 타입 사이의 바꾸기.

@doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
"""

from dataclasses import fields
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from roboframework.broker import (
    AccountMode,
    AccountSnapshot,
    CashBalance,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, OptionRight
from roboframework.risk import AccountState, RiskDecision

Record = dict[str, Any]


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _number(value: object) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"expected a decimal string, got {type(value).__name__}")
    return Decimal(value)


def encode_instrument(instrument: Instrument) -> Record:
    """종목을 줄의 객체로 바꾼다. 파생상품 필드는 값이 있을 때만 적는다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    record: Record = {
        "market": instrument.market.value,
        "symbol": instrument.symbol,
        "asset_class": instrument.asset_class.value,
    }
    if instrument.underlying is not None:
        record["underlying"] = instrument.underlying
    if instrument.expiry is not None:
        record["expiry"] = instrument.expiry.isoformat()
    if instrument.strike is not None:
        record["strike"] = str(instrument.strike)
    if instrument.right is not None:
        record["right"] = instrument.right.value
    if instrument.multiplier != 1:
        record["multiplier"] = str(instrument.multiplier)
    return record


def decode_instrument(record: Record) -> Instrument:
    """줄의 객체를 종목으로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    expiry = record.get("expiry")
    right = record.get("right")
    return Instrument(
        market=Market(record["market"]),
        symbol=record["symbol"],
        asset_class=AssetClass(record["asset_class"]),
        underlying=record.get("underlying"),
        expiry=None if expiry is None else date.fromisoformat(expiry),
        strike=_number(record.get("strike")),
        right=None if right is None else OptionRight(right),
        multiplier=_number(record.get("multiplier", "1")) or Decimal(1),
    )


def encode_request(request: OrderRequest) -> Record:
    """주문 요청을 줄의 객체로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return {
        "client_order_id": request.client_order_id,
        "instrument": encode_instrument(request.instrument),
        "side": request.side.value,
        "quantity": str(request.quantity),
        "order_type": request.order_type.value,
        "limit_price": _text(request.limit_price),
    }


def decode_request(record: Record) -> OrderRequest:
    """줄의 객체를 주문 요청으로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return OrderRequest(
        instrument=decode_instrument(record["instrument"]),
        side=OrderSide(record["side"]),
        quantity=_number(record["quantity"]),  # type: ignore[arg-type]
        order_type=OrderType(record["order_type"]),
        limit_price=_number(record.get("limit_price")),
        client_order_id=record["client_order_id"],
    )


def encode_order(order: Order) -> Record:
    """증권사 주문을 줄의 객체로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return {
        "order_id": order.order_id,
        "request": encode_request(order.request),
        "status": order.status.value,
        "filled_quantity": str(order.filled_quantity),
        "submitted_at": order.submitted_at.isoformat(),
    }


def decode_order(record: Record) -> Order:
    """줄의 객체를 증권사 주문으로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return Order(
        order_id=record["order_id"],
        request=decode_request(record["request"]),
        status=OrderStatus(record["status"]),
        filled_quantity=_number(record["filled_quantity"]),  # type: ignore[arg-type]
        submitted_at=datetime.fromisoformat(record["submitted_at"]),
    )


def encode_snapshot(snapshot: AccountSnapshot) -> Record:
    """계좌 조회를 줄의 객체로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return {
        "mode": snapshot.mode.value,
        "taken_at": snapshot.taken_at.isoformat(),
        "balances": [
            {"currency": b.currency.value, "cash": str(b.cash), "available": str(b.available)}
            for b in snapshot.balances
        ],
        "positions": [
            {
                "instrument": encode_instrument(p.instrument),
                "quantity": str(p.quantity),
                "average_price": str(p.average_price),
            }
            for p in snapshot.positions
        ],
        "open_orders": [encode_order(order) for order in snapshot.open_orders],
    }


def decode_snapshot(record: Record) -> AccountSnapshot:
    """줄의 객체를 계좌 조회로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    return AccountSnapshot(
        mode=AccountMode(record["mode"]),
        taken_at=datetime.fromisoformat(record["taken_at"]),
        balances=tuple(
            CashBalance(
                currency=Currency(b["currency"]),
                cash=_number(b["cash"]),  # type: ignore[arg-type]
                available=_number(b["available"]),  # type: ignore[arg-type]
            )
            for b in record["balances"]
        ),
        positions=tuple(
            Position(
                instrument=decode_instrument(p["instrument"]),
                quantity=_number(p["quantity"]),  # type: ignore[arg-type]
                average_price=_number(p["average_price"]),  # type: ignore[arg-type]
            )
            for p in record["positions"]
        ),
        open_orders=tuple(decode_order(order) for order in record["open_orders"]),
    )


def encode_state(state: AccountState) -> Record:
    """위험 관리에 넘긴 계좌 상태를 줄의 객체로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#33-기록-종류
    """
    record: Record = {}
    for item in fields(state):
        value = getattr(state, item.name)
        if item.name in ("holdings", "last_prices"):
            record[item.name] = [
                {"instrument": encode_instrument(key), "value": str(amount)}
                for key, amount in value.items()
            ]
        elif isinstance(value, Decimal):
            record[item.name] = str(value)
        elif isinstance(value, Currency):
            record[item.name] = value.value
        else:
            record[item.name] = value
    return record


def encode_decision(decision: RiskDecision) -> Record:
    """위험 관리 판정을 줄의 객체로 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#33-기록-종류
    """
    return {
        "request": encode_request(decision.request),
        "approved": decision.approved,
        "rejections": [
            {"reason": rejection.reason.value, "detail": rejection.detail}
            for rejection in decision.rejections
        ],
    }
