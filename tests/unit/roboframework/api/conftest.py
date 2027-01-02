"""엔진 API 테스트의 계좌 폴더: 가짜 증권사로 받아들이기와 하루 회차를 돌린 기록.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.allocation import ZeroCostModel
from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
from roboframework.broker import (
    AccountMode,
    BrokerClient,
    BrokerError,
    CashBalance,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner

TOKEN = "test-token-0123456789abcdef"
NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
PRICES = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}


class FakeBroker(BrokerClient):
    """메모리 안의 모의 계좌. 주문은 받기만 하고 fill_all을 불러야 체결된다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """

    def __init__(self, *, cash: Decimal, positions: dict[Instrument, Decimal]) -> None:
        super().__init__(allow_live=True)
        self.cash = cash
        self.positions = dict(positions)
        self.open: list[Order] = []

    @property
    def mode(self) -> AccountMode:
        return AccountMode.PAPER

    def _get_balances(self) -> Iterable[CashBalance]:
        return [CashBalance(currency=Currency.KRW, cash=self.cash, available=self.cash)]

    def _get_positions(self) -> Iterable[Position]:
        return [
            Position(instrument=i, quantity=q, average_price=Decimal(9_000))
            for i, q in self.positions.items()
            if q != 0
        ]

    def _get_open_orders(self) -> Iterable[Order]:
        return list(self.open)

    def _place_order(self, request: OrderRequest) -> Order:
        order = Order(
            order_id=f"B{len(self.open) + 1}",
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
        """미체결 주문을 모두 10,000원에 체결한다.

        @doc: knowledge/semantic/design/EngineApi.md#6-테스트
        """
        for order in self.open:
            request = order.request
            signed = request.quantity if request.side is OrderSide.BUY else -request.quantity
            self.positions[request.instrument] = self.positions.get(request.instrument, Decimal(0)) + signed
            self.cash -= signed * Decimal(10_000)
        self.open = []


@pytest.fixture
def engine(tmp_path: Path):
    """계좌 폴더, 위험 관리 설정, 목표 폴더와 앱을 만드는 함수. adopt·run으로 기록을 쌓는다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    folder = tmp_path / "account"
    risk = tmp_path / "risk"
    risk.mkdir()
    (risk / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    targets = tmp_path / "targets"
    broker = FakeBroker(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    state = {"now": NOW}

    def runner() -> OrderRunner:
        return OrderRunner(
            broker=broker,
            gate=RiskGate(risk / "risk.toml"),
            journal=OrderJournal(folder),
            cost_model=ZeroCostModel(),
            clock=lambda: state["now"],
        )

    def adopt() -> None:
        runner().adopt(prices=PRICES)

    def run(at: datetime = NOW, weight: str = "0.3"):
        state["now"] = at
        target = TargetWeights(as_of=at, weights={ALPHA: Decimal(weight)}, cash={Currency.KRW: 1 - Decimal(weight)})
        return runner().run_once(target=target, prices=PRICES)

    def client(**changes) -> TestClient:
        settings = ApiSettings(
            trading_dir=folder,
            risk_settings=changes.get("risk", risk / "risk.toml"),
            targets_dir=changes.get("targets", targets),
            data_dir=changes.get("data"),
        )
        clock = changes.get("clock") or (lambda: changes.get("now", state["now"]))
        app = create_app(settings, token=TOKEN, clock=clock)
        return TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": f"Bearer {TOKEN}"})

    return {"folder": folder, "risk": risk, "targets": targets, "broker": broker, "adopt": adopt, "run": run,
            "client": client, "runner": runner}
