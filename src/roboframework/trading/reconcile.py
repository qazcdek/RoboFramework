"""다시 켜질 때 증권사 계좌를 기록과 맞춰 보기. 문제가 있으면 새 주문을 내지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#4-맞춰-보기
"""

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from roboframework.broker import AccountSnapshot, OrderSide
from roboframework.market import Currency, Instrument

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingOrder:
    """마지막 조회 뒤에 체결될 수 있는 주문.

    @doc: knowledge/semantic/design/EngineTrading.md#41-아는-계좌
    """

    client_order_id: str
    instrument: Instrument
    side: OrderSide
    quantity: Decimal


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownAccount:
    """기록이 아는 계좌: 마지막 조회의 보유, 그 뒤 체결될 수 있는 주문, 기록의 모든 주문 식별자.

    @doc: knowledge/semantic/design/EngineTrading.md#41-아는-계좌
    """

    positions: Mapping[Instrument, Decimal] = field(default_factory=dict)
    pending: tuple[PendingOrder, ...] = ()
    client_order_ids: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))
        object.__setattr__(self, "pending", tuple(self.pending))
        object.__setattr__(self, "client_order_ids", frozenset(self.client_order_ids))


class IssueKind(enum.StrEnum):
    """맞춰 보기 문제의 종류.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """

    UNKNOWN_OPEN_ORDER = "unknown_open_order"
    OWN_OPEN_ORDER = "own_open_order"
    POSITION_MISMATCH = "position_mismatch"
    BAD_POSITION = "bad_position"
    CASH_MISMATCH = "cash_mismatch"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReconcileIssue:
    """맞춰 보기 문제 하나.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """

    kind: IssueKind
    instrument: Instrument | None
    detail: str


def extra_positions(known: KnownAccount, snapshot: AccountSnapshot) -> tuple[tuple[Instrument, Decimal, Decimal], ...]:
    """기록에 없던 종목과 기록보다 많은 수량: (종목, 지금 수량, 기록이 아는 가장 많은 수량). 우리가 낸 매수는 아는 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    most = dict(known.positions)
    for pending in known.pending:
        if pending.side is OrderSide.BUY:
            most[pending.instrument] = most.get(pending.instrument, _ZERO) + pending.quantity
    found = [
        (position.instrument, position.quantity, most.get(position.instrument, _ZERO))
        for position in snapshot.positions
        if position.quantity > most.get(position.instrument, _ZERO)
    ]
    return tuple(sorted(found, key=lambda item: item[0].symbol))


def reconcile(known: KnownAccount, snapshot: AccountSnapshot) -> tuple[ReconcileIssue, ...]:
    """증권사 계좌를 기록과 견줘 문제를 모두 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    if not isinstance(known, KnownAccount):
        raise TypeError(f"known must be KnownAccount, got {type(known).__name__}")
    if not isinstance(snapshot, AccountSnapshot):
        raise TypeError(f"snapshot must be AccountSnapshot, got {type(snapshot).__name__}")
    issues: list[ReconcileIssue] = []
    for order in snapshot.open_orders:
        client_id = order.request.client_order_id
        if client_id in known.client_order_ids:
            kind, detail = IssueKind.OWN_OPEN_ORDER, f"own order {client_id} is still open"
        else:
            kind, detail = IssueKind.UNKNOWN_OPEN_ORDER, f"open order {client_id} is not in the journal"
        issues.append(ReconcileIssue(kind=kind, instrument=order.request.instrument, detail=detail))
    current = {position.instrument: position.quantity for position in snapshot.positions}
    for instrument, quantity in current.items():
        if instrument.currency is Currency.KRW and (quantity < 0 or quantity != quantity.to_integral_value()):
            issues.append(
                ReconcileIssue(
                    kind=IssueKind.BAD_POSITION,
                    instrument=instrument,
                    detail=f"position {quantity} is not a whole non-negative number",
                )
            )
    buys: dict[Instrument, Decimal] = {}
    sells: dict[Instrument, Decimal] = {}
    for pending in known.pending:
        bucket = buys if pending.side is OrderSide.BUY else sells
        bucket[pending.instrument] = bucket.get(pending.instrument, _ZERO) + pending.quantity
    for instrument in {*current, *known.positions}:
        recorded = known.positions.get(instrument, _ZERO)
        low = recorded - sells.get(instrument, _ZERO)
        high = recorded + buys.get(instrument, _ZERO)
        now = current.get(instrument, _ZERO)
        if not low <= now <= high:
            issues.append(
                ReconcileIssue(
                    kind=IssueKind.POSITION_MISMATCH,
                    instrument=instrument,
                    detail=f"broker holds {now}, journal allows {low} to {high}",
                )
            )
    issues.sort(key=lambda issue: ("" if issue.instrument is None else issue.instrument.symbol, issue.kind))
    return tuple(issues)
