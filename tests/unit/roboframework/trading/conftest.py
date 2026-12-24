"""주문 구성 요소 테스트가 함께 쓰는 가짜 증권사와 고정 값.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
"""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from roboframework.broker import (
    AccountMode,
    BrokerClient,
    BrokerError,
    CashBalance,
    Order,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    Position,
)
from roboframework.market import Currency, Instrument

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
PRICE = Decimal(10_000)


class FakeBroker(BrokerClient):
    """메모리 안의 모의 계좌. 주문은 받기만 하고 fill_all을 불러야 체결된다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self, *, cash: Decimal, positions: dict[Instrument, Decimal] | None = None) -> None:
        super().__init__(allow_live=True)
        self.account_mode = AccountMode.PAPER
        self.cash = cash
        self.positions = dict(positions or {})
        self.open: list[Order] = []
        self.placed: list[OrderRequest] = []
        self.fail_snapshot = False
        self.fail_place_at: int | None = None
        self.on_place: Callable[[OrderRequest], None] | None = None
        self.fill_summaries: list[OrderFillSummary] = []
        self.fail_fills = False

    @property
    def mode(self) -> AccountMode:
        return self.account_mode

    def _get_balances(self) -> Iterable[CashBalance]:
        if self.fail_snapshot:
            raise BrokerError("broker down")
        return [CashBalance(currency=Currency.KRW, cash=self.cash, available=self.cash)]

    def _get_positions(self) -> Iterable[Position]:
        return [
            Position(instrument=i, quantity=q, average_price=PRICE)
            for i, q in self.positions.items()
            if q != 0
        ]

    def _get_open_orders(self) -> Iterable[Order]:
        return list(self.open)

    def _get_fill_summaries(self, day) -> Iterable[OrderFillSummary]:
        if self.fail_fills:
            raise BrokerError("fill query down")
        return list(self.fill_summaries)

    def _place_order(self, request: OrderRequest) -> Order:
        if self.fail_place_at is not None and len(self.placed) + 1 == self.fail_place_at:
            raise BrokerError("order refused")
        self.placed.append(request)
        if self.on_place is not None:
            self.on_place(request)
        order = Order(
            order_id=f"B{len(self.placed)}",
            request=request,
            status=OrderStatus.PENDING,
            filled_quantity=Decimal(0),
            submitted_at=NOW,
        )
        self.open.append(order)
        return order

    def _cancel_order(self, order_id: str) -> Order:
        raise BrokerError("not used")

    def fill_all(self) -> None:
        """미체결 주문을 모두 최근가로 체결한다.

        @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
        """
        for order in self.open:
            request = order.request
            signed = request.quantity if request.side is OrderSide.BUY else -request.quantity
            self.positions[request.instrument] = self.positions.get(request.instrument, Decimal(0)) + signed
            self.cash -= signed * PRICE
        self.open = []


@pytest.fixture
def broker_class() -> type[FakeBroker]:
    """가짜 증권사 클래스.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    return FakeBroker
