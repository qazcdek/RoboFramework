"""증권사 연결 roboframework.broker를 가짜 구현으로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from roboframework.broker import (
    AccountMode,
    AccountSnapshot,
    BrokerClient,
    BrokerError,
    CashBalance,
    LiveTradingDisabledError,
    Order,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market

NOW = datetime(2026, 1, 2, 0, 30, tzinfo=UTC)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
BUY_LIMIT = OrderRequest(
    instrument=APPLE,
    side=OrderSide.BUY,
    quantity=Decimal("10"),
    order_type=OrderType.LIMIT,
    limit_price=Decimal("150.25"),
    client_order_id="c-1",
)
PENDING = Order(
    order_id="o-1",
    request=BUY_LIMIT,
    status=OrderStatus.PENDING,
    filled_quantity=Decimal("0"),
    submitted_at=NOW,
)
CASH = CashBalance(currency=Currency.USD, cash=Decimal("5000"), available=Decimal("3497.50"))
FILL = OrderFillSummary(
    order_id="o-1",
    instrument=APPLE,
    side=OrderSide.BUY,
    filled_quantity=Decimal("3"),
    average_price=Decimal("149.5"),
    filled_amount=Decimal("448.5"),
    ordered_at=NOW,
)
HOLDING = Position(instrument=APPLE, quantity=Decimal("3"), average_price=Decimal("140"))


class FakeBroker(BrokerClient):
    """메모리의 계좌로 동작하고 증권사 호출 횟수를 세는 가짜 증권사.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, mode: object = AccountMode.PAPER, **kwargs: bool) -> None:
        super().__init__(**kwargs)
        self._mode = mode
        self.calls = 0
        self.orders: list[object] = [PENDING]
        self.placed: object | None = None
        self.cancelled: object | None = None
        self.fills: list[object] = [FILL]

    @property
    def mode(self) -> AccountMode:
        return self._mode  # type: ignore[return-value]

    def _get_balances(self) -> list[CashBalance]:
        self.calls += 1
        return [CASH]

    def _get_positions(self) -> list[Position]:
        self.calls += 1
        return [HOLDING]

    def _get_open_orders(self) -> list[Order]:
        self.calls += 1
        return self.orders  # type: ignore[return-value]

    def _place_order(self, request: OrderRequest) -> Order:
        self.calls += 1
        if self.placed is not None:
            return self.placed  # type: ignore[return-value]
        return replace(PENDING, request=request)

    def _cancel_order(self, order_id: str) -> Order:
        self.calls += 1
        if self.cancelled is not None:
            return self.cancelled  # type: ignore[return-value]
        return replace(PENDING, order_id=order_id, status=OrderStatus.CANCELLED)

    def _get_fill_summaries(self, day: date) -> list[OrderFillSummary]:
        self.calls += 1
        return self.fills  # type: ignore[return-value]


def test_order_request_market_and_limit() -> None:
    """지정가는 가격을, 시장가는 가격 없이 받는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    market = replace(BUY_LIMIT, order_type=OrderType.MARKET, limit_price=None)
    assert market.limit_price is None
    assert BUY_LIMIT.limit_price == Decimal("150.25")


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"quantity": Decimal("0")}, ValueError),
        ({"quantity": 10.0}, TypeError),
        ({"limit_price": None}, ValueError),
        ({"limit_price": Decimal("-1")}, ValueError),
        ({"order_type": OrderType.MARKET}, ValueError),
        ({"client_order_id": ""}, ValueError),
        ({"side": "buy"}, TypeError),
    ],
)
def test_order_request_rejects_bad_fields(changes: dict[str, object], error: type) -> None:
    """0 이하·float 수량, 가격 없는 지정가, 가격 있는 시장가, 빈 식별자, 틀린 타입을 막는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    with pytest.raises(error):
        replace(BUY_LIMIT, **changes)


@pytest.mark.parametrize(
    ("status", "filled", "is_open"),
    [
        (OrderStatus.PENDING, "0", True),
        (OrderStatus.PARTIALLY_FILLED, "4", True),
        (OrderStatus.FILLED, "10", False),
        (OrderStatus.CANCELLED, "4", False),
        (OrderStatus.REJECTED, "0", False),
    ],
)
def test_order_status_and_remaining(status: OrderStatus, filled: str, is_open: bool) -> None:
    """상태에 맞는 체결 수량을 받고 남은 수량과 미체결 여부를 알려 준다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    order = replace(PENDING, status=status, filled_quantity=Decimal(filled))
    assert order.remaining_quantity == Decimal("10") - Decimal(filled)
    assert order.status.is_open is is_open


@pytest.mark.parametrize(
    ("status", "filled"),
    [
        (OrderStatus.PENDING, "1"),
        (OrderStatus.PARTIALLY_FILLED, "0"),
        (OrderStatus.PARTIALLY_FILLED, "10"),
        (OrderStatus.FILLED, "9"),
        (OrderStatus.CANCELLED, "10"),
        (OrderStatus.REJECTED, "1"),
    ],
)
def test_order_rejects_filled_quantity_against_status(status: OrderStatus, filled: str) -> None:
    """상태와 맞지 않는 체결 수량은 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    with pytest.raises(ValueError):
        replace(PENDING, status=status, filled_quantity=Decimal(filled))


def test_order_rejects_naive_submitted_at() -> None:
    """접수 시각에 시간대가 없으면 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    with pytest.raises(ValueError):
        replace(PENDING, submitted_at=datetime(2026, 1, 2, 9, 30))


def test_position_and_cash_balance() -> None:
    """매도 포지션은 음수 수량으로, 현금은 Decimal로 담는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    short = replace(HOLDING, quantity=Decimal("-2"))
    assert short.quantity < 0
    assert CASH.available == Decimal("3497.50")


def test_position_and_cash_balance_reject_bad_values() -> None:
    """0 수량, 음수 평균가, float 현금, 통화가 아닌 값을 막는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    with pytest.raises(ValueError):
        replace(HOLDING, quantity=Decimal("0"))
    with pytest.raises(ValueError):
        replace(HOLDING, average_price=Decimal("-1"))
    with pytest.raises(TypeError):
        replace(CASH, cash=5000.0)
    with pytest.raises(TypeError):
        replace(CASH, currency="USD")


def test_account_snapshot_stores_tuples() -> None:
    """계좌 상태는 받은 순서열을 튜플로 담는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    snapshot = AccountSnapshot(
        mode=AccountMode.PAPER, balances=[CASH], positions=[HOLDING], open_orders=[PENDING],
        taken_at=NOW,
    )
    assert snapshot.balances == (CASH,)
    assert snapshot.open_orders == (PENDING,)


@pytest.mark.parametrize(
    "changes",
    [
        {"balances": [CASH, CASH]},
        {"positions": [HOLDING, HOLDING]},
        {"open_orders": [PENDING, PENDING]},
        {"open_orders": [replace(PENDING, status=OrderStatus.CANCELLED)]},
    ],
)
def test_account_snapshot_rejects_duplicates_and_closed_orders(changes: dict[str, object]) -> None:
    """같은 통화·종목·주문 번호가 두 번 나오거나 끝난 주문이 섞이면 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    fields: dict[str, object] = {
        "mode": AccountMode.PAPER, "balances": (), "positions": (), "open_orders": (),
        "taken_at": NOW,
    }
    fields.update(changes)
    with pytest.raises(ValueError):
        AccountSnapshot(**fields)  # type: ignore[arg-type]


def test_account_snapshot_rejects_wrong_item_type() -> None:
    """튜플 안의 값 타입이 틀리면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    with pytest.raises(TypeError):
        AccountSnapshot(
            mode=AccountMode.PAPER, balances=[HOLDING], positions=(), open_orders=(), taken_at=NOW
        )


def test_paper_broker_queries_and_orders() -> None:
    """모의 계좌는 켜지 않아도 조회, 주문, 취소를 한다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    broker = FakeBroker()

    assert broker.allow_live is False
    assert broker.get_balances() == (CASH,)
    assert broker.get_positions() == (HOLDING,)
    assert broker.get_open_orders() == (PENDING,)
    assert broker.place_order(BUY_LIMIT).request == BUY_LIMIT
    assert broker.cancel_order("o-1").status is OrderStatus.CANCELLED


def test_snapshot_bundles_account_state() -> None:
    """snapshot은 계좌 종류, 잔고, 보유, 미체결 주문과 UTC 조회 시각을 묶는다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    before = datetime.now(UTC)
    snapshot = FakeBroker().snapshot()

    assert snapshot.mode is AccountMode.PAPER
    assert (snapshot.balances, snapshot.positions, snapshot.open_orders) == (
        (CASH,), (HOLDING,), (PENDING,),
    )
    assert snapshot.taken_at.tzinfo is UTC
    assert before <= snapshot.taken_at <= datetime.now(UTC)


def test_place_order_rejects_non_request_and_mismatched_result() -> None:
    """요청이 아니면 TypeError, 다른 주문이나 Order가 아닌 값이 돌아오면 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    broker = FakeBroker()
    with pytest.raises(TypeError):
        broker.place_order("buy AAPL")  # type: ignore[arg-type]
    assert broker.calls == 0

    broker.placed = replace(PENDING, request=replace(BUY_LIMIT, client_order_id="other"))
    with pytest.raises(BrokerError):
        broker.place_order(BUY_LIMIT)
    broker.placed = "accepted"
    with pytest.raises(BrokerError):
        broker.place_order(BUY_LIMIT)


def test_cancel_order_rejects_bad_id_and_other_order() -> None:
    """빈 주문 번호는 ValueError, 다른 주문이 돌아오면 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    broker = FakeBroker()
    with pytest.raises(ValueError):
        broker.cancel_order("")
    assert broker.calls == 0

    broker.cancelled = replace(PENDING, order_id="o-2", status=OrderStatus.CANCELLED)
    with pytest.raises(BrokerError):
        broker.cancel_order("o-1")


def test_queries_reject_wrong_results() -> None:
    """미체결 조회에 끝난 주문이나 Order가 아닌 값이 섞이면 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    broker = FakeBroker()
    broker.orders = [replace(PENDING, status=OrderStatus.FILLED, filled_quantity=Decimal("10"))]
    with pytest.raises(BrokerError):
        broker.get_open_orders()
    broker.orders = [HOLDING]
    with pytest.raises(BrokerError):
        broker.get_open_orders()


def test_allow_live_must_be_bool() -> None:
    """allow_live에 bool이 아닌 값을 주면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    with pytest.raises(TypeError):
        FakeBroker(allow_live=1)  # type: ignore[arg-type]


def test_live_account_works_when_enabled() -> None:
    """실전 사용을 켜면 실전 계좌로 주문하고 조회한다.

    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """
    broker = FakeBroker(AccountMode.LIVE, allow_live=True)

    assert broker.place_order(BUY_LIMIT).status is OrderStatus.PENDING
    assert broker.snapshot().mode is AccountMode.LIVE


@pytest.mark.parametrize(
    "call",
    [
        lambda b: b.get_balances(),
        lambda b: b.get_positions(),
        lambda b: b.get_open_orders(),
        lambda b: b.place_order(BUY_LIMIT),
        lambda b: b.cancel_order("o-1"),
        lambda b: b.snapshot(),
        lambda b: b.get_fill_summaries(date(2026, 1, 2)),
    ],
)
def test_live_account_blocked_by_default(call: object) -> None:
    """실전 사용을 켜지 않은 실전 계좌는 어떤 공개 메서드도 증권사를 부르지 못한다.

    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """
    broker = FakeBroker(AccountMode.LIVE)

    with pytest.raises(LiveTradingDisabledError):
        call(broker)  # type: ignore[operator]
    assert broker.calls == 0


def test_live_blocked_when_implementation_skips_constructor() -> None:
    """구현이 생성자를 부르지 않아도 실전은 꺼진 쪽으로 동작한다.

    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """
    broker = FakeBroker.__new__(FakeBroker)
    broker._mode = AccountMode.LIVE
    broker.calls = 0

    assert broker.allow_live is False
    with pytest.raises(LiveTradingDisabledError):
        broker.get_balances()


def test_unknown_mode_is_broker_error() -> None:
    """구현이 AccountMode가 아닌 계좌 종류를 알리면 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#53-실전-계좌-보호
    """
    with pytest.raises(BrokerError):
        FakeBroker("live", allow_live=True).get_balances()


def test_fill_summary_checks_values() -> None:
    """합친 체결은 수량·평균가가 양수이고, 수수료·세금은 모르면 None이며 음수를 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    assert (FILL.fee, FILL.tax, FILL.notified_at, FILL.original_order_id) == (None,) * 4
    assert replace(FILL, original_order_id="o-0").original_order_id == "o-0"
    assert replace(FILL, fee=Decimal("0"), tax=Decimal("1.5")).tax == Decimal("1.5")
    for changes, error in [
        ({"filled_quantity": Decimal("0")}, ValueError),
        ({"average_price": Decimal("-1")}, ValueError),
        ({"filled_amount": Decimal("0")}, ValueError),
        ({"fee": Decimal("-0.01")}, ValueError),
        ({"ordered_at": datetime(2026, 1, 2, 9, 0)}, ValueError),
        ({"notified_at": datetime(2026, 1, 2, 9, 0)}, ValueError),
        ({"filled_quantity": 3}, TypeError),
        ({"side": "buy"}, TypeError),
        ({"order_id": ""}, ValueError),
        ({"original_order_id": ""}, ValueError),
        ({"original_order_id": 5}, TypeError),
    ]:
        with pytest.raises(error):
            replace(FILL, **changes)


def test_fill_summaries_are_checked_and_default_is_unsupported() -> None:
    """체결 조회는 날짜 타입과 결과를 검사하고, 구현하지 않은 증권사는 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#52-brokerclient
    """
    broker = FakeBroker()
    assert broker.get_fill_summaries(date(2026, 1, 2)) == (FILL,)
    broker.fills = []
    assert broker.get_fill_summaries(date(2026, 1, 2)) == ()
    with pytest.raises(TypeError):
        broker.get_fill_summaries(NOW)  # type: ignore[arg-type]
    for bad in ([FILL, FILL], [PENDING]):
        broker.fills = bad  # type: ignore[assignment]
        with pytest.raises(BrokerError):
            broker.get_fill_summaries(date(2026, 1, 2))

    class NoFills(FakeBroker):
        _get_fill_summaries = BrokerClient._get_fill_summaries

    with pytest.raises(BrokerError, match="does not support"):
        NoFills().get_fill_summaries(date(2026, 1, 2))
