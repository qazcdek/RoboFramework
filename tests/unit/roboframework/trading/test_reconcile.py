"""맞춰 보기 규칙의 단위 테스트.

@doc: knowledge/semantic/design/EngineTrading.md#42-규칙
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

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
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.trading import IssueKind, KnownAccount, PendingOrder, reconcile

AT = datetime(2026, 12, 24, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)


def _snapshot(positions: dict, open_ids: tuple[str, ...] = ()) -> AccountSnapshot:
    orders = [
        Order(
            order_id=f"B{n}",
            request=OrderRequest(
                instrument=ALPHA,
                side=OrderSide.BUY,
                quantity=Decimal(5),
                order_type=OrderType.MARKET,
                client_order_id=cid,
            ),
            status=OrderStatus.PENDING,
            filled_quantity=Decimal(0),
            submitted_at=AT,
        )
        for n, cid in enumerate(open_ids)
    ]
    return AccountSnapshot(
        mode=AccountMode.PAPER,
        balances=[CashBalance(currency=Currency.KRW, cash=Decimal(1), available=Decimal(1))],
        positions=[Position(instrument=i, quantity=q, average_price=Decimal(1)) for i, q in positions.items()],
        open_orders=orders,
        taken_at=AT,
    )


def _kinds(issues) -> list[IssueKind]:
    return [issue.kind for issue in issues]


def test_matching_account_has_no_issue() -> None:
    """기록과 같으면 문제가 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    known = KnownAccount(positions={ALPHA: Decimal(10)})

    assert reconcile(known, _snapshot({ALPHA: Decimal(10)})) == ()


def test_open_orders() -> None:
    """기록에 없는 미체결과 기록에 있는 미체결은 모두 문제다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    known = KnownAccount(
        positions={},
        pending=(PendingOrder(client_order_id="mine", instrument=ALPHA, side=OrderSide.BUY, quantity=Decimal(5)),),
        client_order_ids=frozenset({"mine"}),
    )

    issues = reconcile(known, _snapshot({}, ("mine", "human")))

    assert sorted(_kinds(issues)) == sorted([IssueKind.OWN_OPEN_ORDER, IssueKind.UNKNOWN_OPEN_ORDER])
    assert any("human" in issue.detail for issue in issues)


def test_positions_only_on_one_side() -> None:
    """증권사에만 있는 보유와 기록에만 있는 보유는 수량 문제다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    known = KnownAccount(positions={ALPHA: Decimal(10)})

    issues = reconcile(known, _snapshot({BETA: Decimal(3)}))

    assert _kinds(issues) == [IssueKind.POSITION_MISMATCH, IssueKind.POSITION_MISMATCH]
    assert {issue.instrument for issue in issues} == {ALPHA, BETA}


def test_pending_orders_allow_a_range() -> None:
    """체결될 수 있는 매수·매도만큼의 범위 안이면 맞고, 밖이면 문제다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    known = KnownAccount(
        positions={ALPHA: Decimal(10)},
        pending=(
            PendingOrder(client_order_id="b", instrument=ALPHA, side=OrderSide.BUY, quantity=Decimal(5)),
            PendingOrder(client_order_id="s", instrument=ALPHA, side=OrderSide.SELL, quantity=Decimal(3)),
        ),
        client_order_ids=frozenset({"b", "s"}),
    )

    for quantity in (7, 10, 12, 15):
        assert reconcile(known, _snapshot({ALPHA: Decimal(quantity)})) == ()
    assert _kinds(reconcile(known, _snapshot({ALPHA: Decimal(16)}))) == [IssueKind.POSITION_MISMATCH]
    assert _kinds(reconcile(known, _snapshot({ALPHA: Decimal(6)}))) == [IssueKind.POSITION_MISMATCH]


def test_bad_positions() -> None:
    """정수가 아니거나 음수인 원화 보유는 문제다. 원화가 아닌 종목은 정수를 보지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    known = KnownAccount(positions={ALPHA: Decimal("1.5"), BETA: Decimal(-1), apple: Decimal("0.5")})

    issues = reconcile(known, _snapshot({ALPHA: Decimal("1.5"), BETA: Decimal(-1), apple: Decimal("0.5")}))

    assert _kinds(issues) == [IssueKind.BAD_POSITION, IssueKind.BAD_POSITION]


def test_rejects_bad_input() -> None:
    """타입이 틀리면 TypeError다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    with pytest.raises(TypeError):
        reconcile({}, _snapshot({}))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        reconcile(KnownAccount(), {})  # type: ignore[arg-type]
