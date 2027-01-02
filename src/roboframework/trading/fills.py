"""증권사의 그날 체결을 주문 기록에 fill 줄로 더한다. 읽기만 하고 주문하지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from roboframework.allocation import CostModel, TradeSide
from roboframework.broker import AccountMode, BrokerClient, BrokerError, DayOrder, OrderFillSummary, OrderSide, OrderStatus
from roboframework.market import require_aware
from roboframework.trading.journal import JournalError, OrderJournal, other_account
from roboframework.trading.records import decode_request, encode_instrument

if TYPE_CHECKING:
    from roboframework.trading.live_stop import LiveStop

_ZERO = Decimal(0)


class WrongAccountError(ValueError):
    """증권사 연결이나 주문 기록이 정한 계좌의 종류가 아니다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """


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
    account: AccountMode = AccountMode.PAPER,
    stop: "LiveStop | None" = None,
    paper_pilot: bool = False,
) -> FillReport:
    """그날 체결을 읽어 합친 수량이 늘어난 주문만 fill 줄로 더한다.

    stop(실전)을 주면 그날의 주문도 기록과 견주고, 문제가 있으면 스스로 잠근다. 끝나지 못한 것도 잠긴 채 남는다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    require_aware(at, "at")
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"day must be a date, got {type(day).__name__}")
    if broker.mode is not account:
        raise WrongAccountError(f"refusing to read fills of a {broker.mode.value} account")
    if paper_pilot and account is not AccountMode.PAPER:
        raise WrongAccountError("pilot reconciliation is only for a paper account")
    with journal.lock():
        if stop is None:
            report = _record(journal, broker, day=day, cost_model=cost_model, at=at, account=account)
            if paper_pilot:
                others = [issue for issue in report.issues if issue.kind != "overfilled"]
                orders = _order_issues(journal, broker, day, report, require_terminal=True)
                report = replace(report, issues=(*others, *_overfilled(journal.records(), day), *orders))
            return report
        run_id = f"fills-{day.isoformat()}"
        is_armed = stop.arm(run_id, at)
        try:
            report = _record(journal, broker, day=day, cost_model=cost_model, at=at, account=account)
            # 앞의 시도가 fill 줄만 적고 끊겼을 수 있어, 새로 적은 줄이 아니라 기록의 합 모두로 다시 본다.
            others = [issue for issue in report.issues if issue.kind != "overfilled"]
            report = replace(report, issues=(*others, *_overfilled(journal.records(), day)))
            try:
                report = replace(report, issues=(*report.issues, *_order_issues(journal, broker, day, report)))
            except BrokerError:
                if report.issues:
                    stop.lock(run_id, "fills", _summary(report.issues), at)
                raise
        except (JournalError, WrongAccountError) as error:
            stop.lock(run_id, "fills", str(error), at)
            raise
        if report.issues:
            stop.lock(run_id, "fills", _summary(report.issues), at)
        elif is_armed:
            stop.disarm(run_id)
        return report


def _summary(issues: Iterable[FillIssue]) -> str:
    return "; ".join(f"{issue.kind} {issue.order_id}" for issue in issues)


def _overfilled(records: list[dict[str, Any]], day: date) -> list[FillIssue]:
    """기록에 적힌 그날의 합친 체결 수량이 주문 수량을 넘은 주문."""
    today = day.isoformat()
    try:
        requests = {request["client_order_id"]: request for (at, _), request in _our_orders(records).items() if at == today}
        last = {record["order_id"]: record for record in records if record["type"] == "fill" and record["day"] == today}
        totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
        for record in last.values():
            totals[record["client_order_id"]] += Decimal(record["filled_quantity"])
        return [
            FillIssue("overfilled", record["order_id"], record["instrument"]["symbol"],
                      f"order {name} filled {totals[name]} of {requests[name]['quantity']}")
            for name, record in {record["client_order_id"]: record for record in last.values()}.items()
            if totals[name] > Decimal(requests[name]["quantity"])
        ]  # fmt: skip
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise JournalError(f"fills in the journal are unknown: {type(error).__name__}") from None


def _record(
    journal: OrderJournal, broker: BrokerClient, *, day: date, cost_model: CostModel, at: datetime, account: AccountMode
) -> FillReport:
    records = journal.records()
    wrong = other_account(records, account)
    if wrong is not None:
        raise WrongAccountError(wrong)
    summaries = broker.get_fill_summaries(day)
    # 증권사 주문 번호는 날마다 새로 매겨질 수 있으므로 (날짜, 주문 번호)로 찾는다.
    ours = _our_orders(records)
    last: dict[tuple[str, str], Decimal] = {}
    originals: dict[tuple[str, str], str | None] = {}
    for record in records:
        if record["type"] == "fill":
            key = (record["day"], record["order_id"])
            last[key] = Decimal(record["filled_quantity"])
            originals[key] = record.get("original_order_id")
    totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    for key, quantity in last.items():
        request = _lookup(ours, key[0], key[1], originals[key])
        if request is not None:
            totals[request["client_order_id"]] += quantity
    today = day.isoformat()
    written: list[dict[str, Any]] = []
    issues: list[FillIssue] = []
    unchanged = 0
    costs = cost_model.on(day)
    for summary in summaries:
        symbol = summary.instrument.symbol
        request = _lookup(ours, today, summary.order_id, summary.original_order_id)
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
        before = last.get((today, summary.order_id), _ZERO)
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
        last[(today, summary.order_id)] = summary.filled_quantity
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


def _order_issues(
    journal: OrderJournal, broker: BrokerClient, day: date, report: FillReport, *, require_terminal: bool = False,
) -> list[FillIssue]:
    """증권사의 그날 주문과 기록의 placed 줄이 서로 빠짐없이 같은지. 다 읽지 못하면 BrokerError다."""
    try:
        orders = broker.get_day_orders(day)
    except Exception as error:
        raise BrokerError(f"orders of the day are unknown: {type(error).__name__}") from None
    try:
        records = journal.records()
        unknown = unknown_day_orders(records, orders, day)
        ours = {order_id: request for (at, order_id), request in _our_orders(records).items() if at == day.isoformat()}
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise JournalError(f"orders in the journal are unknown: {type(error).__name__}") from None
    told = {issue.order_id for issue in report.issues}
    seen = {order.order.order_id for order in orders}
    issues = [
        FillIssue("unknown_order", item.order.order_id, item.order.request.instrument.symbol, "not an order in the journal")
        for item in unknown
        if item.order.order_id not in told
    ]
    for order_id, request in ours.items():
        if order_id not in seen:
            issues.append(FillIssue("missing_order", order_id, request["instrument"]["symbol"], "the broker does not know this order"))
    if require_terminal:
        issues.extend(_terminal_issues(orders, records, day))
    return issues


def _terminal_issues(
    orders: Iterable[DayOrder], records: list[dict[str, Any]], day: date,
) -> list[FillIssue]:
    """모의 검증에는 주문 목록의 최종 체결 수량도 장부와 같아야 한다."""
    fills = {
        record["order_id"]: Decimal(record["filled_quantity"])
        for record in records if record["type"] == "fill" and record["day"] == day.isoformat()
    }
    issues = []
    for item in orders:
        order = item.order
        if order.status.is_open or order.status is OrderStatus.REJECTED:
            issues.append(FillIssue("not_settled", order.order_id, order.request.instrument.symbol, order.status.value))
        elif order.filled_quantity != fills.get(order.order_id, _ZERO):
            issues.append(FillIssue("fill_quantity_mismatch", order.order_id, order.request.instrument.symbol,
                                    "the broker's terminal quantity differs from the journal"))
    return issues


def unknown_day_orders(records: list[dict[str, Any]], orders: Iterable[DayOrder], day: date) -> tuple[DayOrder, ...]:
    """증권사의 그날 주문 가운데 그날의 placed 줄과 번호, 종목, 방향, 수량이 모두 같은 것이 없는 주문.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    ours = {order_id: decode_request(request) for (at, order_id), request in _our_orders(records).items() if at == day.isoformat()}

    def is_ours(order: DayOrder) -> bool:
        known, found = ours.get(order.order.order_id), order.order.request
        return known is not None and (known.instrument.symbol, known.side, known.quantity) == (
            found.instrument.symbol, found.side, found.quantity
        )  # fmt: skip

    return tuple(order for order in orders if not is_ours(order))


def _our_orders(records: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """placed 줄의 (회차의 날짜, 증권사 주문 번호) → 주문 요청."""
    days = {r["run"]: r["day"] for r in records if r["type"] == "run_started"}
    ours: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        if record["type"] == "placed":
            order = record["order"]
            ours[(days[record["run"]], order["order_id"])] = order["request"]
    return ours


def _lookup(
    ours: dict[tuple[str, str], dict[str, Any]], day: str, order_id: str, original: str | None
) -> dict[str, Any] | None:
    request = ours.get((day, order_id))
    if request is None and original is not None:
        request = ours.get((day, original))
    return request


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
