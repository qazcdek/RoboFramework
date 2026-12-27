"""주문 구성 요소 테스트가 함께 쓰는 가짜 증권사와 고정 값.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
"""

import json
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.broker import (
    AccountMode,
    BrokerClient,
    BrokerError,
    CashBalance,
    DayOrder,
    Order,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    Position,
)
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading.accounts import ACCOUNT_ENV, AccountPaths
from roboframework.trading.cli import main
from roboframework.trading.live_guard import LiveInputs, LivePermit, PermitLevel

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
PRICE = Decimal(10_000)
BAR_DAY = date(2026, 12, 23)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)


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
        self.day_orders: list[DayOrder] = []
        self.fail_day_orders: bool | Exception = False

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

    def _get_day_orders(self, day) -> Iterable[DayOrder]:
        if isinstance(self.fail_day_orders, Exception):
            raise self.fail_day_orders
        if self.fail_day_orders:
            raise BrokerError("day orders down")
        return list(self.day_orders)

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
        self.day_orders.append(DayOrder(order=order))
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


LIVE_LIMITS = """account = "live"
max_daily_loss = "0.03"
max_total_loss = "0.15"
max_order_value = 10000000
max_daily_order_value = 100000000
max_position_weight = "0.5"
max_daily_order_count = 100
max_price_deviation = "0.05"
max_account_value = 12000000
"""


def _live_files(tmp_path: Path, env: dict[str, str], paths: AccountPaths) -> None:
    files = tmp_path / "live-files"
    (files / "telegram").mkdir(parents=True, exist_ok=True)
    (files / "risk.toml").write_text(LIVE_LIMITS, encoding="utf-8")
    (files / "holidays.json").write_text(json.dumps({"2026": ["2026-12-25"]}), encoding="utf-8")
    env["ROBOFRAMEWORK_RISK_SETTINGS"] = str(files / "risk.toml")
    env["ROBOFRAMEWORK_LIVE_HALT_DIR"] = str(files)
    env["ROBOFRAMEWORK_MARKET_HOLIDAYS"] = str(files / "holidays.json")
    env["ROBOFRAMEWORK_TELEGRAM_DIR"] = str(files / "telegram")
    paths.folder.mkdir(mode=0o700, exist_ok=True)
    _switch_on(paths)


def _switch_on(paths: AccountPaths) -> None:
    switch = {"enabled": True, "changed_at": "2026-12-23T00:00:00+00:00", "changed_by": "command", "reason": None}
    paths.auto_trading_file.write_text(json.dumps(switch), encoding="utf-8")


@pytest.fixture
def make_world(tmp_path: Path, broker_class):
    """이름마다 따로 된 계좌 폴더와 가짜 증권사. 조회와 주문을 부른 수를 센다.

    `live`면 실전에서만 보는 것(8.2)을 모두 갖춘 폴더와 허가(run)를 준다. 시험이 하나씩 틀리게 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    data = tmp_path / "data"
    data.mkdir()
    price = Decimal(10_000)
    bars = [
        Bar(instrument=item, interval=BarInterval.DAY, start=datetime(2026, 12, 23, tzinfo=Market.KR.timezone),
            open=price, high=price, low=price, close=price, volume=Decimal(100))
        for item in (ALPHA, BETA)
    ]  # fmt: skip
    RawDailyBarStore(data).replace_day(Market.KR, BAR_DAY, bars, listed_shares={bar.instrument: 1_000 for bar in bars})
    (tmp_path / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")

    class CountingBroker(broker_class):
        reads = 0

        def _get_balances(self):
            self.reads += 1
            return super()._get_balances()

        def _get_fill_summaries(self, day):
            self.reads += 1
            return super()._get_fill_summaries(day)

    def make(folder: str, name: str | None = None, mode: AccountMode = AccountMode.PAPER) -> SimpleNamespace:
        broker = CountingBroker(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
        broker.account_mode = mode
        env = {
            "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / folder),
            "ROBOFRAMEWORK_RISK_SETTINGS": str(tmp_path / "risk.toml"),
            "ROBOFRAMEWORK_DATA_DIR": str(data),
        }
        if name is not None:
            env[ACCOUNT_ENV] = name
        paths = AccountPaths(tmp_path / folder)
        live = SimpleNamespace(
            permit=LivePermit(level=PermitLevel.RUN, max_account_value=Decimal(12_000_000),
                              first=date(2026, 12, 1), until=date(2027, 1, 31)),
            since=date(2026, 12, 1),
            calls=0,
            wrong_account=None,
            wrong_targets=None,
            leaving=None,
            recorded=0,
            is_switched_on=True,  # 첫 받아들이기가 스위치를 끈 뒤 사람이 바로 다시 켠 것으로 한다
        )  # fmt: skip
        if name == "live":
            _live_files(tmp_path, env, paths)

        def permit() -> LivePermit | None:
            live.calls += 1
            return live.permit

        def record() -> None:
            live.recorded += 1

        def answers() -> LiveInputs:
            return LiveInputs(
                permit=permit, bundle_since=lambda: live.since, wrong_account=lambda: live.wrong_account,
                wrong_targets=lambda path, sha256, day: live.wrong_targets, record_account=record,
                leaving=lambda: live.leaving,
            )  # fmt: skip

        clock = SimpleNamespace(now=NOW)

        def run(*argv: str, now: datetime | None = None, own_broker: bool = True, inputs: bool = True) -> int:
            clock.now = now or NOW
            factory = (lambda paths, market: broker) if own_broker else None
            given = answers() if inputs else None
            code = main(list(argv), environ=env, clock=lambda: clock.now, broker_factory=factory, live_inputs=given)
            if name == "live" and argv[0] == "adopt" and code == 0 and live.is_switched_on:
                _switch_on(paths)
            return code

        def begin() -> None:
            """주식이 든 계좌를 받아들인다. 실전이면 빈 계좌를 처음 받아들인 뒤, 사람이 확인한 것으로 하고 다시 받아들인다."""
            if mode is AccountMode.PAPER:
                assert run("adopt") == 0
                return
            held, broker.positions = broker.positions, {}
            assert run("adopt") == 0
            broker.positions = held
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr("roboframework.trading.terminal.ask", lambda question: "팔아도 됨")
                assert run("adopt") == 0

        return SimpleNamespace(
            begin=begin, answers=answers,
            broker=broker, env=env, paths=paths, run=run, live=live, clock=clock,
            journal=lambda: paths.journal_file.read_bytes() if paths.journal_file.exists() else b"",
            last=lambda: json.loads(paths.last_result_file.read_text(encoding="utf-8")),
        )  # fmt: skip

    return make


@pytest.fixture
def targets(tmp_path: Path):
    """계좌의 칸만 다른 그날의 목표 파일을 쓴다. 칸의 이름과 자리는 실험 설계 5.6의 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """

    def write(**named: object) -> str:
        path = tmp_path / f"targets-{len(list(tmp_path.glob('targets-*')))}.json"
        weights = [{"market": "KR", "asset_class": "stock", "symbol": "000001", "weight": "0.3"}]
        document = {
            "format": "roboframework.daily-targets", "format_version": 1, "day": "2026-12-24",
            "close_day": "2026-12-23", "attempt": 7, "target": {"weights": weights, "cash": "0.7"},
        }  # fmt: skip
        path.write_text(json.dumps(document | named), encoding="utf-8")
        return str(path)

    return write
