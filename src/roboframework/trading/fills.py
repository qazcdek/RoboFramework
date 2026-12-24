"""증권사의 그날 체결을 주문 기록에 fill 줄로 더한다. 읽기만 하고 주문하지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from roboframework.allocation import CostModel, TradeSide
from roboframework.broker import AccountMode, BrokerClient, OrderFillSummary, OrderSide
from roboframework.market import require_aware
from roboframework.trading.journal import OrderJournal
from roboframework.trading.records import decode_request, encode_instrument

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class FillIssue:
    """체결과 우리 주문이 맞지 않는 것 하나.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """

    kind: str
    order_id: str
    symbol: str
    detail: str


@dataclass(frozen=True, slots=True)
class FillReport:
    """새로 적은 fill 줄, 바뀌지 않은 주문 수, 문제.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """

    written: tuple[dict[str, Any], ...]
    unchanged: int
    issues: tuple[FillIssue, ...]


def record_fills(
    journal: OrderJournal,
    broker: BrokerClient,
    *,
    day: date,
    cost_model: CostModel,
    at: datetime,
) -> FillReport:
    """그날 체결을 읽어 합친 수량이 늘어난 주문만 fill 줄로 더한다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    require_aware(at, "at")
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"day must be a date, got {type(day).__name__}")
    if broker.mode is not AccountMode.PAPER:
        raise ValueError("refusing to read fills of a live account")
    with journal.lock():
        records = journal.records()
        summaries = broker.get_fill_summaries(day)
        ours: dict[str, dict[str, Any]] = {}
        last: dict[str, Decimal] = {}
        for record in records:
            if record["type"] == "placed":
                order = record["order"]
                ours[order["order_id"]] = order["request"]
            elif record["type"] == "fill":
                last[record["order_id"]] = Decimal(record["filled_quantity"])
        totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
        for order_id, quantity in last.items():
            request = _request_of(ours, order_id, records)
            if request is not None:
                totals[request["client_order_id"]] += quantity
        written: list[dict[str, Any]] = []
        issues: list[FillIssue] = []
        unchanged = 0
        costs = cost_model.on(day)
        for summary in summaries:
            symbol = summary.instrument.symbol
            request = ours.get(summary.order_id)
            if request is None and summary.original_order_id is not None:
                request = ours.get(summary.original_order_id)
            if request is None:
                issues.append(
                    FillIssue(
                        "unknown_order",
                        summary.order_id,
                        symbol,
                        "not an order placed by this account's runs (a manual order, or a place_failed order that went out)",
                    )
                )
                continue
            ordered = decode_request(request)
            if ordered.instrument.symbol != symbol or ordered.side is not summary.side:
                issues.append(
                    FillIssue(
                        "mismatch",
                        summary.order_id,
                        symbol,
                        f"order {ordered.client_order_id} is {ordered.side.value} {ordered.instrument.symbol}",
                    )
                )
                continue
            before = last.get(summary.order_id, _ZERO)
            if summary.filled_quantity == before:
                unchanged += 1
                continue
            if summary.filled_quantity < before:
                issues.append(
                    FillIssue(
                        "decreased",
                        summary.order_id,
                        symbol,
                        f"filled quantity went down from {before} to {summary.filled_quantity}",
                    )
                )
                continue
            values = _fill_values(summary, ordered.client_order_id, request, before, costs, day)
            journal.append("fill", at=at, **values)
            written.append({"type": "fill", **values})
            last[summary.order_id] = summary.filled_quantity
            totals[ordered.client_order_id] += summary.filled_quantity - before
            if totals[ordered.client_order_id] > ordered.quantity:
                issues.append(
                    FillIssue(
                        "overfilled",
                        summary.order_id,
                        symbol,
                        f"order {ordered.client_order_id} filled {totals[ordered.client_order_id]} of {ordered.quantity}",
                    )
                )
    return FillReport(written=tuple(written), unchanged=unchanged, issues=tuple(issues))


def _request_of(
    ours: dict[str, dict[str, Any]], order_id: str, records: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if order_id in ours:
        return ours[order_id]
    for record in records:
        if record["type"] == "fill" and record["order_id"] == order_id:
            original = record.get("original_order_id")
            if original in ours:
                return ours[original]
    return None


def _fill_values(
    summary: OrderFillSummary,
    client_order_id: str,
    request: dict[str, Any],
    before: Decimal,
    costs: CostModel,
    day: date,
) -> dict[str, Any]:
    estimated = costs.estimate(
        side=TradeSide.SELL if summary.side is OrderSide.SELL else TradeSide.BUY,
        instrument=decode_request(request).instrument,
        quantity=int(summary.filled_quantity),
        price=summary.average_price,
    )
    return {
        "day": day.isoformat(),
        "client_order_id": client_order_id,
        "order_id": summary.order_id,
        "original_order_id": summary.original_order_id,
        "instrument": encode_instrument(decode_request(request).instrument),
        "side": summary.side.value,
        "filled_quantity": str(summary.filled_quantity),
        "added_quantity": str(summary.filled_quantity - before),
        "average_price": str(summary.average_price),
        "filled_amount": None if summary.filled_amount is None else str(summary.filled_amount),
        "ordered_at": summary.ordered_at.isoformat(),
        "notified_at": None if summary.notified_at is None else summary.notified_at.isoformat(),
        "fee": None if summary.fee is None else str(summary.fee),
        "tax": None if summary.tax is None else str(summary.tax),
        "estimated_cost": str(estimated),
    }
