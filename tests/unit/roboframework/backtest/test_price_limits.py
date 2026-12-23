"""상한가·하한가로 잠긴 날: 못 사고 못 파는 주문, 남은 주문, 막힌 횟수.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable, Mapping
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.allocation import RateCostModel, ZeroCostModel
from roboframework.backtest import (
    BacktestResult,
    PastMarketData,
    TrancheSchedule,
    run_backtest,
    run_benchmark,
    run_tranches,
)
from roboframework.backtest.price_limits import find_locked
from roboframework.backtest.references import run_references
from roboframework.features.future import compute_future_open_returns
from roboframework.market import AssetClass, Instrument, Market

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
C = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)
FLAT = (100, 100)


def _run(
    data: object, strategy: Callable, plan: Mapping[int, Mapping], **overrides: object
) -> BacktestResult:
    """plan에 적은 번호의 날 저녁에만 정해 다음 날 매매한다."""
    own = strategy(lambda market: plan[len(market.trading_days()) - 1])
    own.trades_after = lambda market: len(market.trading_days()) - 1 in plan
    arguments = {
        "data": data,
        "strategy": own,
        "start": data.days[1],
        "end": data.days[-1],
        "initial_cash": Decimal(10000),
        "cost_model": ZeroCostModel(),
    }
    return run_backtest(**(arguments | overrides))


@pytest.mark.parametrize(
    ("before", "today", "factor", "up", "down"),
    [
        ((100, 1000), (1290, 1290), 1, True, False),
        ((100, 1000), (1289, 1289), 1, False, False),
        ((100, 1000), (1300, 1299), 1, False, False),
        ((1000, 1000), (710, 710), 1, False, True),
        ((1000, 1000), (711, 711), 1, False, False),
        ((1000, 1000), (700, 701), 1, False, False),
        # 분할만 된 날은 잠긴 것이 아니고, 분할된 날에도 배율로 맞춘 뒤 본다.
        ((1000, 1000), (500, 500), 2, False, False),
        ((1000, 1000), (650, 650), 2, True, False),
        ((1000, 1000), (350, 350), 2, False, True),
        (None, (1300, 1300), 1, False, False),
    ],
)
def test_lock_is_the_same_as_in_the_prediction_target(
    market_data: Callable,
    before: tuple[int, int] | None,
    today: tuple[int, int],
    factor: int,
    up: bool,
    down: bool,
) -> None:
    """상한가로 본 날은 예측 대상이 살 수 없다고 0으로 두는 날과 같다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    data = market_data({A: [before, today, (9000, 9000)]}, factors={(A, 1): Fraction(factor)})

    locked = find_locked(data.quotes(data.days[1]), data.quotes(data.days[0]))

    assert (A in locked.up, A in locked.down) == (up, down)
    if before is None:
        return  # 거래가 없던 날에는 예측하지 않아 예측 대상이 없다.
    series = PastMarketData(data, data.days[-1]).daily_series(full_bars=True)
    answer = compute_future_open_returns(data.days, series, {data.days[0]: [A]}, horizon_days=1)
    assert (answer[data.days[0]][A] == 0) == up


def test_every_boundary_price_agrees_with_the_prediction_target(market_data: Callable) -> None:
    """29% 바로 위아래의 여러 가격에서 판단이 한 번도 갈리지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    items, prices, factors = [], {}, {}
    for number in range(600):
        item = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        factor = (1, 3, 7)[number % 3]
        close = 700 * (number + 1)
        today = close * 129 // (100 * factor) - number % 2
        items.append(item)
        prices[item] = [(close, close), (today, today), (today * 2, today * 2)]
        factors[item, 1] = Fraction(factor)
    data = market_data(prices, factors=factors)

    locked = find_locked(data.quotes(data.days[1]), data.quotes(data.days[0]))

    series = PastMarketData(data, data.days[-1]).daily_series(full_bars=True)
    answer = compute_future_open_returns(data.days, series, {data.days[0]: items}, horizon_days=1)
    zeros = {item for item, value in answer[data.days[0]].items() if value == 0}
    assert locked.up == zeros
    assert 0 < len(zeros) < len(items)


class TestLockedUp:
    """상한가로 잠긴 종목.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    def test_money_for_the_locked_stock_stays_in_cash(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [FLAT, (130, 130), (150, 150)], B: [FLAT] * 3})

        result = _run(data, strategy, {0: {A: "0.5", B: "0.5"}})

        # B를 더 사지도 않고, 상한가가 풀린 다음 날 A를 따로 사지도 않는다.
        assert result.trades == {data.days[1]: {B: 50}}
        assert [record.cash for record in result.records] == [5000, 5000]
        assert result.blocked_buys == {data.days[1]: {A: 1}}
        assert (result.blocked_buy_count, result.blocked_sell_count) == (1, 0)

    def test_holding_can_be_sold_but_not_added_to(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [FLAT, FLAT, (130, 130)]})

        sold = _run(data, strategy, {0: {A: "0.5"}, 1: {}})
        kept = _run(data, strategy, {0: {A: "0.5"}, 1: {A: "0.9"}})

        assert sold.trades[data.days[2]] == {A: -50}
        assert sold.blocked_buy_count == 0
        assert kept.holdings == {A: 50}
        assert kept.blocked_buys == {data.days[2]: {A: 1}}


class TestLockedDown:
    """하한가로 잠긴 종목.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    def test_sold_at_the_first_open_that_allows_it(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 이틀 잠기고 하루 거래가 멈춘 뒤 풀린다. 그동안 매매하는 날은 없다.
        prices = [FLAT, FLAT, (70, 70), (49, 49), None, (40, 45), (60, 60)]
        data = market_data({A: prices, B: [FLAT] * 7})
        fees = RateCostModel(
            buy_fee_rate=Decimal(0), sell_fee_rate=Decimal("0.01"), sell_tax_rate=Decimal(0)
        )

        result = _run(data, strategy, {0: {A: "0.5"}, 1: {}}, cost_model=fees)

        assert result.trades == {data.days[1]: {A: 50}, data.days[5]: {A: -50}}
        assert result.costs == {data.days[5]: 20}
        assert result.total_cost == 20
        assert [record.equity for record in result.records] == [10000, 8500, 7450, 7450, 6980, 6980]
        assert result.records[4].sell_amount == 2000
        assert result.blocked_sells == {data.days[2]: {A: 1}, data.days[3]: {A: 1}}
        assert result.blocked_sell_count == 2

    def test_stuck_holding_leaves_less_money_for_the_rest(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [FLAT, FLAT, (70, 70), (70, 70)], B: [FLAT] * 4})

        result = _run(data, strategy, {0: {A: "0.5"}, 1: {B: "1"}})

        # 총자산 8500원 가운데 3500원이 A에 묶여 5000원만 B를 산다. A를 판 돈은 현금으로 둔다.
        assert result.trades == {
            data.days[1]: {A: 50},
            data.days[2]: {B: 50},
            data.days[3]: {A: -50},
        }
        assert result.records[-1].cash == 3500

    def test_partial_sale_keeps_what_the_decision_wanted(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 잠긴 다음 날 2대 1로 분할된다. 20%로 줄이려던 주문은 24주, 분할 뒤 48주를 남긴다.
        data = market_data(
            {A: [FLAT, FLAT, (70, 70), (35, 35)]}, factors={(A, 3): Fraction(2)}
        )

        result = _run(data, strategy, {0: {A: "0.5"}, 1: {A: "0.2"}})

        assert result.trades[data.days[3]] == {A: -52}
        assert result.holdings == {A: 48}

    def test_locked_stock_can_still_be_bought(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [FLAT, (70, 70)]})

        result = _run(data, strategy, {0: {A: "0.7"}})

        assert result.holdings == {A: 100}
        assert result.blocked_sell_count == 0

    @pytest.mark.parametrize(
        ("wanted", "holdings"), [({A: "0.4"}, {A: 48}), ({}, {})]
    )
    def test_new_decision_replaces_the_waiting_order(
        self, market_data: Callable, strategy: Callable, wanted: dict, holdings: dict
    ) -> None:
        data = market_data({A: [FLAT, FLAT, (70, 70), (70, 70), (70, 70)]})

        result = _run(data, strategy, {0: {A: "0.5"}, 1: {}, 2: wanted})

        assert result.holdings == holdings
        assert result.blocked_sell_count == 1

    @pytest.mark.parametrize(("wanted", "holdings"), [({A: "0.4"}, {A: 50}), ({}, {})])
    def test_halted_on_the_next_decision(
        self, market_data: Callable, strategy: Callable, wanted: dict, holdings: dict
    ) -> None:
        """새 결정도 담지 않으면 거래가 다시 시작되는 날 판다."""
        data = market_data({A: [FLAT, FLAT, (70, 70), None, (70, 70)], B: [FLAT] * 5})

        result = _run(data, strategy, {0: {A: "0.5"}, 1: {}, 2: wanted})

        assert result.holdings == holdings

    def test_sale_made_only_by_shrinking_is_not_left_for_later(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        """나머지를 줄이느라 생긴 매도는 막기만 하고, 계속 들려던 종목을 다음 날 팔지 않는다."""
        data = market_data(
            {
                A: [FLAT, FLAT, (70, 70), (70, 70)],
                B: [FLAT, FLAT, (70, 70), (70, 70)],
                C: [FLAT] * 4,
            }
        )

        # 첫날 A와 B를 절반씩 산다. A를 팔아 C를 사려 하지만 A도 B도 팔 수 없다.
        result = _run(data, strategy, {0: {A: "0.5", B: "0.5"}, 1: {B: "0.5", C: "0.5"}})

        assert data.days[2] not in result.trades
        assert result.records[1].cash == 0
        assert result.blocked_sells == {data.days[2]: {A: 1}}
        assert result.trades[data.days[3]] == {A: -50}
        assert result.holdings == {B: 50}


def test_tranches_add_up_their_blocked_orders(market_data: Callable, strategy: Callable) -> None:
    """몫마다 막힌 주문을 저마다 세고, 못 판 것도 저마다 판다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    data = market_data({A: [FLAT, FLAT, (70, 70), (70, 70)], B: [FLAT, FLAT, (130, 130), FLAT]})

    def own() -> object:
        plan = {0: {A: "1"}, 1: {B: "1"}}
        chosen = strategy(lambda market: plan[len(market.trading_days()) - 1])
        chosen.trades_after = lambda market: len(market.trading_days()) - 1 in plan
        return chosen

    result = run_tranches(
        data=data,
        strategies=[own(), own()],
        start=data.days[1],
        end=data.days[-1],
        initial_cash=Decimal(20000),
        cost_model=ZeroCostModel(),
    )

    assert result.blocked_sells == {data.days[2]: {A: 2}}
    assert result.trades == {data.days[1]: {A: 200}, data.days[3]: {A: -200}}
    assert result.records[-1].cash == 14000


def test_references_and_the_benchmark_cannot_trade_locked_stocks_either(
    market_data: Callable, strategy: Callable, settings: Callable
) -> None:
    """첫날 상한가로 잠긴 종목의 몫은 바구니와 견줄 기준에서도 현금이다.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """
    calm = [(1000, 1000 + day % 2) for day in range(70)]
    data = market_data(
        {
            A: [*calm, (1300, 1300), (2600, 2600), (2600, 2600)],
            B: [*calm, (1001, 1001), (1001, 1001), (1001, 1001)],
        }
    )
    past = PastMarketData(data, data.days[-1])
    start, end = data.days[70], data.days[-1]
    chosen = settings(holding_count=2)
    idle = run_backtest(
        data=data,
        strategy=strategy(lambda market: {}),
        start=start,
        end=end,
        initial_cash=chosen.initial_cash,
        cost_model=chosen.cost_model,
    )
    benchmark = run_benchmark(past, start, end)

    # 다음 날 두 배가 된 A를 담았다면 크게 올랐을 것이다.
    assert list(benchmark.values()) == [0, 0, 0]
    found = run_references(
        past,
        chosen,
        idle,
        schedule=TrancheSchedule(horizon_days=69, count=1),
        benchmark=benchmark,
    )
    for reference in (found.equal_weight, found.low_volatility):
        assert (reference.total_return, reference.blocked_buy_count) == (0, 1)
        assert reference.blocked_sell_count == 0
    assert (found.kospi.blocked_buy_count, found.kospi.blocked_sell_count) == (0, 0)
