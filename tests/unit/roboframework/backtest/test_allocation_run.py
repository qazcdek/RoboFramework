"""여러 포트폴리오를 한 계좌에서 함께 굴리기: 합친 목표, 반대 매매 지우기, 바꾸는 주기, 명세 역사, 다시 돌리기.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import KisCostModel, RateCostModel, ZeroCostModel
from roboframework.backtest import (
    OPEN_FILL,
    FillModel,
    PastMarketData,
    PortfolioSpec,
    PredictionTable,
    decide_allocation_day,
    make_portfolio_strategies,
    make_report,
    report_history,
    run_allocation,
)
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    ChoiceHyperparameter,
    CostAwareTopEqualStrategy,
    EqualWeightRule,
    InverseVolatilityRule,
    LowVolatilityStrategy,
    MarketWideStrategy,
    ModelError,
)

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


class _Rule(AllocationRule):
    """결정 함수 하나로 결정을 내는 규칙."""

    def __init__(self, decide: Callable[[AllocationInputs], AllocationDecision]) -> None:
        self._decide_with = decide

    @property
    def name(self) -> str:
        return "test"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        return self._decide_with(inputs)


def _fixed_rule(shares: dict, settings: dict | None = None) -> _Rule:
    return _Rule(lambda inputs: AllocationDecision.from_shares(shares, settings))


def _run(data: object, specs: list, rule: AllocationRule, **overrides: object) -> object:
    arguments = {
        "data": PastMarketData(data, data.days[-1]),
        "portfolios": specs,
        "rule": rule,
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
            EqualWeightRule(),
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

    def test_kis_costs_reach_the_account_and_every_portfolio(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 체결일이 없는 모델이라 어느 계좌든 그날의 모델(on(day))을 쓰지 않으면 ValueError가 난다.
        data = market_data({X: [(100, 100)] * 8, Y: [(100, 100)] * 8})
        first = _fixed(strategy, lambda day: {X: "1"} if day < 3 else {Y: "1"})
        second = _fixed(strategy, lambda day: {Y: "0.5"})
        result = _run(
            data,
            [PortfolioSpec(name="a", make=first), PortfolioSpec(name="b", make=second)],
            EqualWeightRule(),
            cost_model=KisCostModel.bankis(),
        )
        assert result.account.total_cost > 0
        assert all(run.total_cost > 0 for run in result.portfolios.values())

    def test_one_portfolio_with_everything_is_its_own_backtest(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(20, 120))
        table = _table(source)
        spec = _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H))
        result = _run(
            source, [spec], EqualWeightRule(),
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

        def decide(inputs: AllocationInputs) -> AllocationDecision:
            calls.append(inputs)
            return AllocationDecision.from_shares({"a": 0.4, "b": 0.4})

        result = _run(
            data,
            [
                PortfolioSpec(name="a", make=_fixed(strategy, lambda day: {X: "1"})),
                PortfolioSpec(name="b", make=_fixed(strategy, lambda day: {Y: "1"})),
            ],
            _Rule(decide),
            cost_model=ZeroCostModel(),
        )
        assert [record.day for record in result.decisions] == [data.days[0], data.days[5], data.days[10]]
        assert len(calls) == 3 and calls[0].cash == 1 and calls[1].cash < Decimal("0.3")
        assert calls[1].portfolios["a"].weight > Decimal("0.4") and calls[1].costs.buy == 0
        line = result.lines[2]
        assert not line.decided and line.weights["a"] > Decimal("0.4") > line.weights["b"]
        assert line.weights["a"] + line.weights["b"] + line.cash_weight == pytest.approx(Decimal(1))
        assert result.lines[5].decided
        with pytest.raises(TypeError, match="PastMarketData"):
            run_allocation(
                data=data, portfolios=[], rule=EqualWeightRule(), start=data.days[1], end=data.days[-1],
                initial_cash=Decimal(1), cost_model=COSTS,
            )
        only = [PortfolioSpec(name="a", make=_fixed(strategy, lambda day: {}))]
        with pytest.raises(TypeError, match="AllocationRule"):
            _run(data, only, decide)
        with pytest.raises(ModelError, match="every portfolio"):
            _run(data, only, _fixed_rule({"b": 0.5}))
        with pytest.raises(ValueError, match="undeclared"):
            _run(data, [PortfolioSpec(name="a", make=_fixed(strategy, lambda day: {}), settings={"speed": 1.0})],
                 EqualWeightRule())

    def test_settings_change_at_most_every_twenty_days(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({X: [(100, 100)] * 50})
        seen = []

        def make(settings: dict) -> list:
            seen.append(dict(settings))
            return [strategy(lambda market: {X: "1"})]

        flips = iter(range(100))
        locked = []

        def decide(inputs: AllocationInputs) -> AllocationDecision:
            flip = next(flips)
            days = inputs.portfolios["a"].settings_locked_days
            locked.append(days)
            # 잠긴 동안에는 바꾸지 않는다(규칙이 지켜야 하는 검사).
            wanted = {} if days else {"a": {"rebalance": "always" if flip % 2 == 0 else "never"}}
            return AllocationDecision.from_shares({"a": 1.0}, wanted)

        rebalance = ChoiceHyperparameter(name="rebalance", options=("band", "always", "never"), default="band")
        result = _run(
            data,
            [PortfolioSpec(name="a", make=make, settings={"rebalance": "band"}, hyperparameters=(rebalance,))],
            _Rule(decide),
        )
        # 결정은 5일마다 always와 never를 번갈아 내려 하지만, 바꾼 뒤 20일 안에는 잠긴다.
        # 처음 만들 때(band), 0일(always), 25일(never)에만 바뀐다.
        assert locked[:7] == [0, 15, 10, 5, 0, 0, 15]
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
            source, specs, EqualWeightRule(), start=source.days[40], initial_cash=Decimal(10**9),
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
        same = snapshot.replay(EqualWeightRule().decide(snapshot.inputs))
        assert same == pytest.approx(math.fsum(original))
        others = [
            snapshot.replay(AllocationDecision.from_shares({"top": share, "five": 1 - share}))
            for share in (0.0, 0.3, 1.0)
        ]
        assert len(set(others)) == 3
        # 다시 돌려도 원래 결과는 그대로다.
        assert snapshot.replay(EqualWeightRule().decide(snapshot.inputs)) == same
        with pytest.raises(TypeError, match="AllocationDecision"):
            snapshot.replay({"top": 1})
        assert [line.reward for line in result.lines[position : position + 5]] == original
        assert snapshot.inputs.portfolios["top"].report is not None or snapshot.day < source.days[55]

    def test_a_fill_model_reaches_every_account_and_replay(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(20, 120))
        table = _table(source)
        specs = [
            _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H)),
            _spec("five", table, CostAwareTopEqualStrategy(slots=5, horizon_days=H)),
        ]

        def run(fill: FillModel) -> object:
            return _run(
                source, specs, EqualWeightRule(), start=source.days[40], initial_cash=Decimal(10**9),
                keep_snapshots=True, fill=fill,
            )  # fmt: skip

        drawn = run(FillModel(kind="triangular", seed=2))
        again = run(FillModel(kind="triangular", seed=2))
        assert drawn.lines == again.lines
        assert drawn.lines != run(OPEN_FILL).lines
        assert drawn.portfolios["top"].records != run(OPEN_FILL).portfolios["top"].records
        assert all(record.cash >= 0 for record in drawn.account.records)
        # 다시 돌리기도 같은 체결 모델과 씨앗이라 원래 결정의 보상이 그대로 나온다.
        snapshot = drawn.snapshots[2]
        position = source.days.index(snapshot.day) - 39
        original = math.fsum(line.reward for line in drawn.lines[position : position + 5])
        assert snapshot.replay(EqualWeightRule().decide(snapshot.inputs)) == pytest.approx(original)


class TestDecisionDay:
    """decide_allocation_day: run_allocation과 같이 굴리고, 결정하는 날 장 마감에 다음 거래일의 목표를 낸다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    @staticmethod
    def _source(market_data: Callable, random_walk: Callable, days: int = 130) -> object:
        walk = random_walk(20, 130, seed=11)
        index = [100 + day + (day % 7) for day in range(130)]
        return market_data(
            {item: series[:days] for item, series in walk.items()}, named={"KOSPI200": index[:days]}
        )

    @staticmethod
    def _specs(source: object) -> list[PortfolioSpec]:
        table = _table(source)
        report = {"recipe": {"horizon_days": H}, "trial_count": 3}
        return [
            _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H), predictions=table.days,
                  report=report),
            _spec("low", table, LowVolatilityStrategy(slots=3, horizon_days=H), report=report),
            _spec("market", table, MarketWideStrategy(horizon_days=H), report=report),
        ]  # fmt: skip

    @staticmethod
    def _arguments(source: object, end: int) -> dict:
        return {
            "portfolios": TestDecisionDay._specs(source),
            "rule": InverseVolatilityRule(),
            "start": source.days[100],
            "initial_cash": Decimal(10**9),
            "cost_model": COSTS,
            "end": source.days[end],
        }

    # 처음 결정은 99번째 날이므로 119번째 날은 결정 시점이고 118번째 날은 아니다.
    @pytest.mark.parametrize("end", [118, 119], ids=["between", "rebalance"])
    def test_same_as_run_allocation_without_later_quotes(
        self, market_data: Callable, random_walk: Callable, end: int
    ) -> None:
        source = self._source(market_data, random_walk)
        day = decide_allocation_day(data=PastMarketData(source, source.days[-1]), **self._arguments(source, end))
        assert max(source.requested) <= source.days[end]
        # 다음 거래일까지 굴린 run_allocation과 결정하는 날까지의 줄과 결정이 같다.
        later = run_allocation(
            data=PastMarketData(source, source.days[end + 1]), keep_history=False,
            **(self._arguments(source, end) | {"end": source.days[end + 1]}),
        )  # fmt: skip
        assert day.lines == later.lines[:-1]
        assert [(item.day, item.decision) for item in day.decisions] == [
            (item.day, item.decision) for item in later.decisions
        ]
        assert day.decided is (end == 119)
        assert later.lines[-1].decided is day.decided
        assert day.last_decision.day == source.days[119 if day.decided else 114]
        assert day.first_decision_day == source.days[99]
        if day.decided:
            assert dict(day.weights) == dict(day.last_decision.decision.weights)
        else:
            assert dict(day.weights) == dict(day.lines[-1].weights)
        assert day.trades is (day.decided or any(chooses for item in day.tranches.values() for _, chooses in item))
        # 계좌의 목표 = Σ 맡긴 비중 × 포트폴리오의 목표 + 현금이고, 합이 정확히 1이다.
        target = day.target
        assert sum(target.weights.values()) + target.cash[Currency.KRW] == 1
        assert day.cash_weight + sum(day.weights.values()) == 1
        for item, weight in target.weights.items():
            mixed = sum(
                (day.weights[name] * found.weights.get(item, Decimal(0)) for name, found in day.portfolio_targets.items()),
                Decimal(0),
            )
            assert abs(weight - mixed) < Decimal("1e-15")
        assert all(len(item) == 1 for item in day.tranches.values())
        assert target.as_of.date() == source.days[end]
        # 결정하는 날 뒤의 시세가 아예 없어도 같은 목표다.
        short = self._source(market_data, random_walk, days=end + 1)
        again = decide_allocation_day(data=PastMarketData(short, short.days[-1]), **self._arguments(short, end))
        assert again.target == day.target and dict(again.weights) == dict(day.weights)
        assert again.lines == day.lines

    def test_end_must_be_a_trading_day(self, market_data: Callable, random_walk: Callable) -> None:
        source = self._source(market_data, random_walk, days=120)
        arguments = self._arguments(source, 119) | {"end": source.days[119] + timedelta(days=1)}
        with pytest.raises(ValueError):
            decide_allocation_day(data=PastMarketData(source, source.days[119]), **arguments)


@pytest.mark.parametrize("rule", [EqualWeightRule(), InverseVolatilityRule()], ids=["equal", "inverse"])
def test_three_portfolios_with_the_simple_rules(
    market_data: Callable, random_walk: Callable, rule: AllocationRule
) -> None:
    """예측 상위, 저변동성, 시장 전체를 단순한 규칙 둘로 함께 굴린다. 입력에 시장 상태와 놀람이 든다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    walk = random_walk(20, 170)
    index = [100 + day + (day % 7) for day in range(170)]
    source = market_data(walk, named={"KOSPI200": index})
    table = _table(source)
    report = {"recipe": {"horizon_days": H}, "trial_count": 3}
    specs = [
        _spec("top", table, CostAwareTopEqualStrategy(slots=3, horizon_days=H), predictions=table.days, report=report),
        _spec("low", table, LowVolatilityStrategy(slots=3, horizon_days=H), report=report),
        _spec("market", table, MarketWideStrategy(horizon_days=H), report=report),
    ]
    result = _run(source, specs, rule, start=source.days[100], initial_cash=Decimal(10**9), keep_history=False)
    first, last = result.decisions[0], result.decisions[-1]
    assert first.inputs.cash == 1 and first.inputs.portfolios["top"].report is None
    assert all(sum(record.decision.weights.values()) + record.decision.cash == 1 for record in result.decisions)
    market = last.inputs.market
    assert market.index_volatility > 0 and market.trend is not None and market.average_correlation is not None
    assert last.inputs.portfolios["top"].surprise is not None
    assert last.inputs.portfolios["low"].surprise is None and last.inputs.portfolios["market"].surprise is None
    assert last.inputs.portfolios["top"].report["outlook"] is not None
    assert last.inputs.portfolios["low"].report["outlook"] is None
    # 밝힌 하이퍼파라미터를 전략에서 읽고, 규칙이 고르지 않으면 지금 값 그대로다.
    assert last.inputs.portfolios["top"].hyperparameters
    assert dict(last.decision.settings["top"]) == dict(last.inputs.portfolios["top"].settings)
    weights = set(last.decision.weights.values())
    if isinstance(rule, EqualWeightRule):
        assert weights == {Decimal("0.333333")}
    else:
        assert len(weights) == 3
    assert result.lines[-1].equity > 0


def test_group_timing_runs(market_data: Callable, random_walk: Callable) -> None:
    """그룹 하나를 다시 돌리는 시간 재기가 끝까지 돈다(작은 가짜 시세).

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    from roboframework.backtest.group_timing import time_group

    found = time_group(market_data(random_walk(30, 160)), days=30, group=3, universe=20)
    assert found["group_seconds"] > 0 and found["milliseconds_per_portfolio_day"] > 0
