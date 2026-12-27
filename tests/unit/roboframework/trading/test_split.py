"""한도를 넘는 매도 나누기의 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
"""

import random
import statistics
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, TradeSide, ZeroCostModel
from roboframework.broker import OrderRequest, OrderSide, OrderType
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import AccountState, RejectReason, RiskGate, RiskLimits, review_orders
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading.adjust import OrderAdjust
from roboframework.trading.compare import CompareRow, DayComparison, summarize
from roboframework.trading.preview import preview_record
from roboframework.trading.results import result_record
from roboframework.trading.split import PRICE_LIMITS, is_unsplittable, parent_order_id, split_sells
from roboframework.trading.targets import TargetFile

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
PRICE = Decimal(10_000)


def _stock(number: int, kind: AssetClass = AssetClass.STOCK) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=kind)


A, B, C = _stock(1), _stock(2), _stock(3)
CASH_ONLY = TargetWeights(as_of=NOW, weights={}, cash={Currency.KRW: Decimal(1)})


def _order(instrument: Instrument, quantity: int, number: int, side: OrderSide = OrderSide.SELL) -> OrderRequest:
    return OrderRequest(instrument=instrument, side=side, quantity=Decimal(quantity),
                        order_type=OrderType.MARKET, client_order_id=f"20261224-daily-{number:03d}")


def _state(prices: dict[Instrument, int], holdings: dict[Instrument, int], *, spent: int = 0,
           count: int = 0) -> AccountState:
    return AccountState(
        cash=Decimal(10**12), equity=Decimal(10**12), day_start_equity=Decimal(10**12),
        baseline_equity=Decimal(10**12), holdings={i: Decimal(q) for i, q in holdings.items()},
        last_prices={i: Decimal(p) for i, p in prices.items()},
        ordered_value_today=Decimal(spent), order_count_today=count,
    )


def _shape(orders: list[OrderRequest]) -> list[tuple[str, str, int]]:
    return [(o.client_order_id[9:], o.instrument.symbol[-1], int(o.quantity)) for o in orders]


def test_orders_within_the_limit_are_untouched() -> None:
    """한도와 같은 매도, 한도를 넘는 매수, 가격을 모르는 매도는 받은 목록 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    orders = [_order(A, 1000, 1), _order(C, 9999, 2), _order(B, 5000, 3, OrderSide.BUY)]
    assert split_sells(orders, _state({A: 10_000, B: 10_000}, {A: 1000}), RiskLimits()) == orders


@pytest.mark.parametrize(
    ("kind", "price", "quantity", "expected"),
    [
        (AssetClass.STOCK, 10_000, 1001, [769, 232]),
        (AssetClass.ETF, 10_000, 1001, [625, 376]),
        (AssetClass.STOCK, 9_000_000, 3, [1, 1, 1]),
        (AssetClass.STOCK, 10_000_001, 3, [3]),
    ],
)
def test_piece_size_leaves_room_for_the_price_limit(kind, price, quantity, expected) -> None:
    """가격 제한 폭까지 올라도 한 조각이 한도를 넘지 않는다. 여유가 1주보다 작으면 1주씩, 1주가 한도를 넘으면 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    held = _stock(9, kind)
    pieces = split_sells([_order(held, quantity, 1)], _state({held: price}, {held: quantity}), RiskLimits())
    assert [int(p.quantity) for p in pieces] == expected
    if expected[0] > 3:
        assert pieces[0].quantity * price * (1 + PRICE_LIMITS[kind]) <= RiskLimits().max_order_value


def test_small_sells_first_then_round_robin_then_rest_then_buys() -> None:
    """나누지 않는 매도, 돌아가며 한 조각씩, 하루 한도에 걸린 나머지 하나, 매수의 차례. 매수는 나누지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    limits = RiskLimits(max_daily_order_value=Decimal(35_000_000))
    state = _state({A: 10_000, B: 10_000, C: 10_000}, {A: 9000, B: 1500, C: 100})
    orders = [_order(A, 9000, 1), _order(B, 1500, 2), _order(C, 100, 3), _order(_stock(4), 1, 4, OrderSide.BUY)]
    result = split_sells(orders, state, limits)
    assert _shape(result) == [
        ("daily-003", "3", 100),
        ("daily-001.001", "1", 769), ("daily-002.001", "2", 769),
        ("daily-001.002", "1", 769), ("daily-002.002", "2", 731),
        ("daily-001.003", "1", 7462),
        ("daily-004", "4", 1),
    ]
    rejected = review_orders(limits, state, result[:-1], halted=False)[-1]
    assert [r.reason for r in rejected.rejections] == [RejectReason.ORDER_VALUE, RejectReason.DAILY_ORDER_VALUE]
    # 오늘 이미 쓴 금액과 주문 수도 든다. 한 조각도 들지 않으면 나누기 앞의 주문 그대로다.
    full = _state({A: 10_000}, {A: 9000}, spent=30_000_000)
    assert split_sells(orders[:1], full, limits) == orders[:1]
    counted = _state({A: 10_000}, {A: 9000}, count=98)
    assert _shape(split_sells(orders[:1], counted, RiskLimits())) == [
        ("daily-001.001", "1", 769), ("daily-001.002", "1", 769), ("daily-001.003", "1", 7462)]

    # 하루 한도가 주문 하나의 한도보다 작아도 조각은 작은 쪽으로 정해 날마다 팔린다.
    tight = RiskLimits(max_daily_order_value=Decimal(5_000_000))
    assert _shape(split_sells(orders[:1], _state({A: 10_000}, {A: 9000}), tight))[0] == ("daily-001.001", "1", 384)


def test_a_daily_limit_below_the_order_limit_still_sells() -> None:
    """하루 한도가 주문 하나의 한도보다 작으면, 두 한도 사이의 매도도 나눠 날마다 하루 한도 안에서 판다. 하루 한도와 같으면 나누지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    limits = RiskLimits(max_daily_order_value=Decimal(5_000_000))
    held, days = 600, []
    while held:
        state = _state({A: 10_000}, {A: held})
        orders = split_sells([_order(A, held, 1)], state, limits)
        sold = [int(d.request.quantity) for d in review_orders(limits, state, orders, halted=False) if d.approved]
        days.append(sold)
        assert sold and sum(sold) * 10_000 <= limits.max_daily_order_value
        held -= sum(sold)
    assert days == [[384], [216]]
    same = [_order(A, 500, 1)]
    assert split_sells(same, _state({A: 10_000}, {A: 500}), limits) == same


def test_a_sell_without_a_price_does_not_stop_the_others() -> None:
    """가격을 모르는 매도가 섞여도 나머지를 나눈다. 그 매도는 그대로 두고 하루 한도의 셈에 넣지 않으며, 위험 관리가 거부한다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    state = _state({A: 10_000}, {A: 1500, B: 9000})
    orders = [_order(A, 1500, 1), _order(B, 9000, 2)]
    result = split_sells(orders, state, RiskLimits())
    assert _shape(result) == [("daily-002", "2", 9000), ("daily-001.001", "1", 769), ("daily-001.002", "1", 731)]
    assert [d.approved for d in review_orders(RiskLimits(), state, result, halted=False)] == [False, True, True]


def test_random_accounts_keep_quantity_and_daily_limits() -> None:
    """임의의 계좌에서 매도 수량이 보존되고 이름이 다르며 통과한 합이 하루 한도 안이고 나머지는 모두 거부된다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    source = random.Random(89)
    split_days = blocked_days = 0
    for _ in range(300):
        stocks = [_stock(n, source.choice([AssetClass.STOCK, AssetClass.ETF])) for n in range(1, 6)]
        prices = {i: source.choice([500, 12_345, 70_000, 900_000, 9_000_000, 12_000_000]) for i in stocks}
        held = {i: source.randint(1, max(2, 60_000_000 // prices[i])) for i in stocks}
        limits = RiskLimits(
            max_order_value=Decimal(source.choice([1_000_000, 10_000_000])),
            max_daily_order_value=Decimal(source.choice([800_000, 30_000_000, 100_000_000])),
            max_daily_order_count=source.choice([3, 20, 100]),
        )
        state = _state(prices, held, spent=source.choice([0, 500_000]), count=source.choice([0, 2]))
        orders = [_order(i, q, n) for n, (i, q) in enumerate(held.items(), start=1)]
        result = split_sells(orders, state, limits)
        assert result == split_sells(orders, state, limits)
        assert len({o.client_order_id for o in result}) == len(result)
        totals: dict[str, Decimal] = defaultdict(Decimal)
        for order in result:
            totals[parent_order_id(order.client_order_id)] += order.quantity
        assert totals == {o.client_order_id: o.quantity for o in orders}
        decisions = review_orders(limits, state, result, halted=False)
        passed = [d.request for d in decisions if d.approved]
        value = sum((o.quantity * prices[o.instrument] for o in passed), Decimal(0))
        assert state.ordered_value_today + value <= limits.max_daily_order_value or not passed
        assert state.order_count_today + len(passed) <= limits.max_daily_order_count
        # 한 종목에 막힌 주문은 많아야 하나다.
        blocked = [d.request.instrument for d in decisions if not d.approved]
        assert len(blocked) == len(set(blocked))
        split_days += any(parent_order_id(o.client_order_id) != o.client_order_id for o in passed)
        blocked_days += bool(blocked)
    assert split_days > 100 and blocked_days > 100


def test_parent_id_only_for_pieces() -> None:
    """조각의 이름만 나누기 앞의 이름으로 바꾼다. 다른 모양의 이름은 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    assert parent_order_id("20261224-daily-003.012") == "20261224-daily-003"
    for name in ("20261224-daily-003", "kis:20261224:0001.001", "2026-1.5"):
        assert parent_order_id(name) == name


@pytest.fixture
def account(tmp_path: Path, broker_class):
    """A 2,500주와 B 100주(1주 1만 원), 현금 100만 원의 계좌. 설정을 바꿔 회차를 만들 수 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    class _Account:
        def __init__(self) -> None:
            self.now = NOW
            self.broker = broker_class(cash=Decimal(1_000_000), positions={A: Decimal(2500), B: Decimal(100)})
            self.journal = OrderJournal(tmp_path / "journal")
            self.risk = tmp_path / "risk.toml"
            self.halt = tmp_path / "HALT"
            self.settings('max_position_weight = "1"\n')
            self.runner = OrderRunner(broker=self.broker, gate=RiskGate(self.risk), journal=self.journal,
                                      cost_model=ZeroCostModel(), clock=lambda: self.now)
            self.runner.adopt(prices=self.prices)

        prices = {A: PRICE, B: PRICE}

        def settings(self, text: str) -> None:
            self.risk.write_text(text, encoding="utf-8")

        def run(self, **options):
            return self.runner.run_once(target=options.pop("target", CASH_ONLY), prices=self.prices, **options)

    return _Account()


def test_large_holding_is_sold_over_days(account) -> None:
    """하루 한도만큼 나눠 팔고, 남은 것은 다음 날의 회차가 실제 보유로 다시 셈해 끝내 모두 판다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    account.settings("max_daily_order_value = 10000000\n")
    held = []
    for _ in range(4):
        result = account.run()
        assert result.status is RunStatus.DONE
        account.broker.fill_all()
        held.append((int(account.broker.positions[A]), int(account.broker.positions[B])))
        account.now += timedelta(days=1)
    assert held == [(1731, 0), (962, 0), (0, 0), (0, 0)]
    assert _shape(account.broker.placed) == [
        ("daily-002", "2", 100), ("daily-001.001", "1", 769), ("daily-001.001", "1", 769), ("daily-001", "1", 962)]


def test_same_day_never_resumes_the_pieces(account) -> None:
    """조각을 내다 죽거나 실패하면 같은 날 이어 내지 않고, 확인한 뒤의 회차도 보유보다 더 팔지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """

    class _Killed(BaseException):
        pass

    def die(request: OrderRequest) -> None:
        if request.client_order_id.endswith(".002"):
            raise _Killed

    account.broker.on_place = die
    with pytest.raises(_Killed):
        account.run()
    account.broker.on_place = None
    assert _shape(account.broker.placed)[-1] == ("daily-001.002", "1", 769)
    assert account.run().status is RunStatus.ALREADY_RAN
    assert len(account.broker.placed) == 3
    # 답을 모르는 둘째 조각까지 체결된 채 다음 날이 된다. 조각의 합이 맞춰 보기의 범위다.
    account.broker.positions[A] -= 769
    account.broker.fill_all()
    account.now += timedelta(days=1)
    assert account.run().status is RunStatus.DONE
    assert _shape(account.broker.placed)[3:] == [("daily-001", "1", 962)]


def test_failed_piece_and_halt_stop_the_rest(account) -> None:
    """조각 하나가 실패하면 남은 조각을 내지 않고, 도중에 긴급 정지가 켜져도 남은 조각이 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    account.broker.fail_place_at = 3
    assert account.run().status is RunStatus.PLACE_FAILED
    assert _shape(account.broker.placed) == [("daily-002", "2", 100), ("daily-001.001", "1", 769)]
    # 첫 조각이 일부만 체결되고 취소되었다. 다음 날은 실제 보유로 다시 셈한다.
    account.broker.open = []
    account.broker.positions = {A: Decimal(2400), B: Decimal(100)}
    account.broker.fail_place_at = None
    account.now += timedelta(days=1)
    account.broker.on_place = lambda request: account.halt.touch()
    result = account.run()
    assert result.status is RunStatus.HALTED and len(account.broker.placed) == 3
    assert sum(d.request.quantity for d in result.decisions) == 2500
    value, count = account.journal.view().ordered_today(account.now.date())
    assert (value, count) == (Decimal(1_000_000), 1)


def test_broken_settings_reject_everything_unsplit(account) -> None:
    """설정이 망가지면 나누지 않고 모두 거부한다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    account.settings("max_order_value = [")
    result = account.run()
    assert RiskGate(account.risk).limits() is None
    assert [(d.request.quantity, d.rejections[0].reason) for d in result.decisions] == [
        (Decimal(2500), RejectReason.BAD_SETTINGS), (Decimal(100), RejectReason.BAD_SETTINGS)]
    assert account.broker.placed == []


@pytest.mark.parametrize("adjusted", [False, True])
def test_preview_shows_one_line_per_stock(account, adjusted: bool) -> None:
    """미리 보기는 통과한 조각을 한 항목으로, 막힌 나머지를 한 항목으로 합치고 비용은 조각마다 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    account.settings("max_daily_order_value = 20000000\n")
    day = date(2026, 12, 24)
    adjust = OrderAdjust(day=day, targets_sha256="0" * 64, buys={}, file_sha256="1" * 64) if adjusted else None
    result = account.run(dry_run=True, adjust=adjust)
    model = KisCostModel.bankis()
    target = TargetFile(attempt=None, target=CASH_ONLY, cash=Decimal(1))
    record = preview_record(result, target=target, day=day, price_day=day, prices=account.prices, cost_model=model)
    small, passed, blocked = record["orders"]
    assert "pieces" not in small and small["quantity"] == "100"
    assert (passed["quantity"], passed["amount"], passed["approved"], passed["pieces"]) == ("1538", "15380000", True, 2)
    assert (blocked["quantity"], blocked["approved"], blocked["pieces"]) == ("962", False, 1)
    assert blocked["reasons"] == ["daily_order_value"]
    assert passed["held_before"] == blocked["held_before"] == "2500"
    if adjusted:
        assert [o["original_quantity"] for o in record["orders"]] == ["100", "1538", "962"]
    costs = sum(
        model.on(day).estimate(side=TradeSide.SELL, instrument=i, quantity=q, price=PRICE)
        for i, q in ((B, 100), (A, 769), (A, 769))
    )
    assert Decimal(record["cash_after"]) == Decimal(1_000_000) + Decimal(16_380_000) - costs


def test_unsplittable_only_when_one_share_is_over_the_limit() -> None:
    """1주 값이 두 한도 가운데 작은 쪽을 넘는 매도만 나눌 수 없다. 매수와 가격을 모르는 매도는 아니다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    state = _state({A: 10_000_000, B: 10_000_001}, {A: 3, B: 1, C: 1})
    limits = RiskLimits()
    assert not is_unsplittable(_order(A, 3, 1), state, limits)
    assert is_unsplittable(_order(B, 1, 2), state, limits)
    assert not is_unsplittable(_order(B, 1, 2, OrderSide.BUY), state, limits)
    assert not is_unsplittable(_order(C, 1, 3), state, limits)
    assert is_unsplittable(_order(A, 1, 1), state, RiskLimits(max_daily_order_value=Decimal(9_000_000)))


def test_unsplittable_mark_is_the_only_difference(account) -> None:
    """나눌 수 없는 매도의 항목에만 칸 하나가 붙는다. 없는 날은 칸이 없고, 주문 기록에는 어느 날에도 적지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#64-한도를-넘는-매도-나누기
    """
    day = date(2026, 12, 24)
    target = TargetFile(attempt=None, target=CASH_ONLY, cash=Decimal(1))

    def shown(result) -> tuple[list[dict], list[dict]]:
        preview = preview_record(result, target=target, day=day, price_day=day, prices=account.prices,
                                 cost_model=ZeroCostModel())
        return preview["orders"], result_record(result, at=NOW, exit_code=3)["decisions"]

    plain = account.run(dry_run=True)
    assert plain.unsplittable == frozenset()
    assert not any("unsplittable" in item for items in shown(plain) for item in items)

    # B 1주가 1,000만 1원이 되었다. A는 앞처럼 나뉜다.
    account.prices = {A: PRICE, B: Decimal(10_000_001)}
    result = account.run()
    assert result.unsplittable == {"20261224-daily-002"}
    orders, decisions = shown(result)
    for items in (orders, decisions):
        marked = [item for item in items if "unsplittable" in item]
        assert [(item["symbol"], item["approved"], item["unsplittable"]) for item in marked] == [("000002", False, True)]
        # 칸을 떼면 표시가 없던 때와 같다.
        for item in items:
            item.pop("unsplittable", None)
    assert (orders, decisions) == shown(replace(result, unsplittable=frozenset()))
    assert "unsplittable" not in account.journal.path.read_text(encoding="utf-8")


def test_compare_counts_the_pieces_as_one_order() -> None:
    """한 매도의 조각은 수량으로 가중 평균해 주문 하나로 세고, 다른 날의 같은 순번과 섞이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """

    def row(day: date, name: str, ordered: int, filled: int, slippage: float) -> CompareRow:
        return CompareRow(day=day, client_order_id=f"{day:%Y%m%d}-daily-{name}", symbol="000001", side="sell",
                          ordered_quantity=ordered, status="filled" if filled == ordered else "partial",
                          filled_quantity=filled, slippage=slippage, model_slippage=0.0, quantile=slippage,
                          backtest_fills=True)

    first, second = date(2026, 12, 28), date(2026, 12, 29)
    summary = summarize([
        DayComparison(first, (row(first, "001", 10, 10, 0.1), row(first, "002.001", 300, 300, 0.2),
                              row(first, "002.002", 300, 100, 0.6))),
        DayComparison(second, (row(second, "002.001", 5, 5, 0.4),)),
    ])
    assert summary.slippage.orders == 3 and summary.reasons[0].startswith("filled orders 3 <")
    assert summary.slippage.mean == pytest.approx(((0.1 + 0.3) / 2 + 0.4) / 2)
    assert summary.shortfall.mean == pytest.approx((0 + 200 / 600) / 2 / 2)
    assert summary.quantile_spread == pytest.approx(statistics.pstdev([0.1, 0.3, 0.4]))
    assert summary.statuses == {"filled": 3, "partial": 1}
