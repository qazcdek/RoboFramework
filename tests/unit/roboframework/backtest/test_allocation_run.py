"""여러 포트폴리오를 한 계좌에서 함께 굴리기: 합친 목표, 반대 매매 지우기, 바꾸는 주기, 명세 역사, 다시 돌리기.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel, ZeroCostModel
from roboframework.backtest import (
    PastMarketData,
    PortfolioSpec,
    PredictionTable,
    make_choice,
    make_portfolio_strategies,
    make_report,
    report_history,
    run_allocation,
)
from roboframework.backtest.allocation_run import equal_choice
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import CostAwareTopEqualStrategy

H = 5
X = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
Y = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
COSTS = RateCostModel(
    buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
)


def _fixed(strategy: Callable, plan: Callable[[int], dict]) -> Callable:
    """날의 번호에 따라 정한 비중을 내는 전략 하나짜리 포트폴리오를 만드는 함수."""

    def make(settings: dict) -> list:
        return [strategy(lambda market: plan(len(market.trading_days()) - 1))]

    return make


def _run(data: object, specs: list, decide: Callable, **overrides: object) -> object:
    arguments = {
        "data": PastMarketData(data, data.days[-1]),
        "portfolios": specs,
        "decide": decide,
        "start": data.days[1],
        "end": data.days[-1],
        "initial_cash": Decimal(1_000_000),
        "cost_model": COSTS,
    } | overrides
    return run_allocation(**arguments)


class TestAccount:
    """계좌의 목표와 반대 매매 지우기, 비용과 아낀 비용.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    def test_opposite_trades_are_netted(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({X: [(100, 100)] * 8, Y: [(100, 100)] * 8})
        # 셋째 날 저녁에 A는 X에서 Y로, B는 Y에서 X로 갈아탄다.
        first = _fixed(strategy, lambda day: {X: "1"} if day < 3 else {Y: "1"})
        second = _fixed(strategy, lambda day: {Y: "1"} if day < 3 else {X: "1"})
        result = _run(
            data,
            [PortfolioSpec(name="a", make=first), PortfolioSpec(name="b", make=second)],
            lambda state: make_choice({"a": Decimal("0.5"), "b": Decimal("0.5")}),
        )
        lines = {line.day: line for line in result.lines}
        switch = data.days[4]
        assert result.portfolios["a"].trades[switch] and result.portfolios["b"].trades[switch]
        assert switch not in result.account.trades
        assert lines[switch].cost == 0 and lines[switch].saved_cost > 0
        assert lines[switch].cost_before_netting == lines[switch].saved_cost
        weights = result.account.records[-1].weights
        assert weights[X] == pytest.approx(Decimal("0.5"), abs=Decimal("0.001"))
        assert weights[Y] == pytest.approx(Decimal("0.5"), abs=Decimal("0.001"))

    def test_one_portfolio_with_everything_is_its_own_backtest(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(20, 120))
        table = _table(source)
        spec = _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H))
        result = _run(
            source, [spec], lambda state: make_choice({"top": Decimal(1)}),
            start=source.days[40], initial_cash=Decimal(10**9),
        )
        assert result.account.records == result.portfolios["top"].records
        assert result.account.total_cost == result.portfolios["top"].total_cost
        assert all(line.saved_cost == 0 for line in result.lines)

    def test_weights_drift_between_decisions_and_decide_every_five_days(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # X는 날마다 10%씩 오르고 Y는 그대로다.
        prices = [(100 * 1.1**day, 100 * 1.1**day) for day in range(12)]
        data = market_data(
            {X: [(round(o), round(c)) for o, c in prices], Y: [(100, 100)] * 12}
        )
        calls = []

        def decide(state: object) -> object:
            calls.append(state.day)
            return make_choice({"a": Decimal("0.4"), "b": Decimal("0.4")})

        result = _run(
            data,
            [
                PortfolioSpec(name="a", make=_fixed(strategy, lambda day: {X: "1"})),
                PortfolioSpec(name="b", make=_fixed(strategy, lambda day: {Y: "1"})),
            ],
            decide,
            cost_model=ZeroCostModel(),
        )
        assert calls == [data.days[0], data.days[5], data.days[10]]
        line = result.lines[2]
        assert not line.decided and line.weights["a"] > Decimal("0.4") > line.weights["b"]
        assert line.weights["a"] + line.weights["b"] + line.cash_weight == pytest.approx(Decimal(1))
        assert result.lines[5].decided
        with pytest.raises(TypeError, match="PastMarketData"):
            run_allocation(
                data=data, portfolios=[], decide=decide, start=data.days[1], end=data.days[-1],
                initial_cash=Decimal(1), cost_model=COSTS,
            )
        bad = SimpleNamespace(weights={"a": Decimal("0.5")}, cash=Decimal("0.4"), settings={})
        with pytest.raises(ValueError, match="add up"):
            _run(data, [PortfolioSpec(name="a", make=_fixed(strategy, lambda day: {}))], lambda state: bad)

    def test_settings_change_at_most_every_twenty_days(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({X: [(100, 100)] * 50})
        seen = []

        def make(settings: dict) -> list:
            seen.append(dict(settings))
            return [strategy(lambda market: {X: "1"})]

        flips = iter(range(100))
        result = _run(
            data,
            [PortfolioSpec(name="a", make=make, settings={"rebalance": "band"})],
            lambda state: make_choice(
                {"a": Decimal(1)},
                settings={"a": {"rebalance": "always" if next(flips) % 2 == 0 else "never"}},
            ),
        )
        # 결정은 5일마다 always와 never를 번갈아 내지만, 바꾼 뒤 20일 안의 것은 받지 않는다.
        # 처음 만들 때(band), 0일(always), 25일(never)에만 바뀐다.
        assert [item["rebalance"] for item in seen] == ["band", "always", "never"]
        assert result.portfolio_lines["a"][-1]["settings"] == {"rebalance": "never"}


def _table(source: object) -> PredictionTable:
    generator = random.Random(3)
    return PredictionTable(
        prediction_name=risk_premium_name(H),
        days={day: {item: generator.gauss(0.002, 0.01) for item in source.prices} for day in source.days},
    )


def _spec(name: str, table: PredictionTable, strategy: object, **values: object) -> PortfolioSpec:
    from roboframework.backtest import ResearchSettings

    settings = ResearchSettings(
        cost_model=COSTS, initial_cash=Decimal(10**9), gap_days=35, comparison_days=40,
        holding_count=3, tranche_count=1, calibrated_architectures=(),
    )
    return PortfolioSpec(
        name=name,
        make=lambda chosen: make_portfolio_strategies(
            table, H, settings, strategy.with_settings(chosen), is_calibrated=True
        ),
        **values,
    )


class TestHistoryAndReplay:
    """명세 역사와 결정 시점에서 다시 돌리기.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    @pytest.fixture
    def ran(self, market_data: Callable, random_walk: Callable) -> tuple:
        source = market_data(random_walk(20, 120))
        table = _table(source)
        trained = {day: source.days[50] for day in source.days}
        specs = [
            _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H),
                  model_days=trained, answer_days=H, report={"recipe": {"horizon_days": H}, "trial_count": 2}),
            _spec("five", table, CostAwareTopEqualStrategy(slots=5, horizon_days=H)),
        ]
        result = _run(
            source, specs, equal_choice, start=source.days[40], initial_cash=Decimal(10**9),
            keep_snapshots=True,
        )
        return source, result

    def test_history_has_one_report_per_unlearned_day(self, ran: tuple) -> None:
        source, result = ran
        lines = result.portfolio_lines["top"]
        history = result.histories["top"]
        # 50번째 날까지 배운 모델의 예측이므로 정답까지의 5일이 지난 55번째 날부터의 줄만 쓴다.
        usable = [line for line in lines if source.days.index(date.fromisoformat(line["day"])) >= 55]
        assert len(history) == len(usable)
        assert history[0]["as_of"] == usable[0]["day"]
        assert history[5] == make_report(
            usable[:6], recipe={"horizon_days": H}, trial_count=2, benchmark={}, annualization=252
        )
        assert len(result.histories["five"]) == len(result.portfolio_lines["five"])
        # 마지막 날 뒤의 줄은 없다(홀드아웃의 줄을 만들지 않는다).
        assert lines[-1]["day"] == source.days[-1].isoformat()
        assert report_history(
            lines, trading_days=source.days, answer_days=H, report={"recipe": {"horizon_days": H}, "trial_count": 2},
            benchmark={}, annualization=252,
        ) == history

    def test_replay_reproduces_and_compares_choices(self, ran: tuple) -> None:
        source, result = ran
        snapshot = result.snapshots[2]
        position = source.days.index(snapshot.day) - 39
        original = [line.reward for line in result.lines[position : position + 5]]
        same = snapshot.replay(equal_choice(snapshot.state))
        assert same == pytest.approx(math.fsum(original))
        others = [
            snapshot.replay(make_choice({"top": Decimal(share), "five": 1 - Decimal(share)}))
            for share in ("0", "0.3", "1")
        ]
        assert len(set(others)) == 3
        # 다시 돌려도 원래 결과는 그대로다.
        assert snapshot.replay(equal_choice(snapshot.state)) == same
        assert [line.reward for line in result.lines[position : position + 5]] == original
        assert snapshot.state.portfolios["top"].report is not None or snapshot.day < source.days[55]


def test_group_timing_runs(market_data: Callable, random_walk: Callable) -> None:
    """그룹 하나를 다시 돌리는 시간 재기가 끝까지 돈다(작은 가짜 시세).

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    from roboframework.backtest.group_timing import time_group

    found = time_group(market_data(random_walk(30, 160)), days=30, group=3, universe=20)
    assert found["group_seconds"] > 0 and found["milliseconds_per_portfolio_day"] > 0
