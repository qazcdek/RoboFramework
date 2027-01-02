"""포트폴리오 전략으로 실행하기: 지금 보유와 옮기는 중인 종목, 그대로 둘 종목, 전략 견주기, 줄과 명세.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel, ZeroCostModel
from roboframework.backtest import (
    POLICY,
    Account,
    HoldingStrategy,
    PastMarketData,
    PortfolioModelStrategy,
    PredictionTable,
    compare_strategies,
    make_portfolio_strategies,
    make_report,
    run_backtest,
    run_predictions,
    run_tranches,
    run_walk_forward,
    split_holdout,
    strategy_feature_choices,
)
from roboframework.backtest.model_strategy import find_choice_day
from roboframework.backtest.validation import make_strategies
from roboframework.features import FloatSequence, PartChoice, risk_premium_name
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    CostAwareTopEqualStrategy,
    ForecastSizeWeightStrategy,
    LowBetaStrategy,
    LowVolatilityStrategy,
    MarketWideStrategy,
    MinimumVarianceStrategy,
    Moving,
    PortfolioDecision,
    SlowTradeStrategy,
    TargetWeights,
    TopEqualWeightPolicy,
    TradeCosts,
    TradingPolicyStrategy,
)

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
COSTS = RateCostModel(
    buy_fee_rate=Decimal("0.00015"),
    sell_fee_rate=Decimal("0.00015"),
    sell_tax_rate=Decimal("0.002"),
)
H = 5
NAME = risk_premium_name(H)


class _Recording(HoldingStrategy):
    """날마다 함수가 준 결정을 내고 받은 계좌를 기록하는 전략."""

    def __init__(self, decide: Callable[[PastMarketData, Account], PortfolioDecision]) -> None:
        self.accounts: list[Account] = []
        self._decide = decide

    def decide(self, market: PastMarketData, account: Account) -> PortfolioDecision:
        self.accounts.append(account)
        return self._decide(market, account)


def _decision(market: PastMarketData, weights: dict, **others: object) -> PortfolioDecision:
    rest = 1 - sum(weights.values(), Decimal(0))
    return PortfolioDecision(
        target=TargetWeights(as_of=market.as_of, weights=weights, cash={Currency.KRW: rest}),
        kept=others.get("kept", frozenset()),
        moving=others.get("moving", {}),
        reasons=others.get("reasons", {}),
    )


def _arguments(data: object, **overrides: object) -> dict[str, object]:
    return {
        "data": data,
        "start": data.days[1],
        "end": data.days[-1],
        "initial_cash": Decimal(10000),
        "cost_model": ZeroCostModel(),
    } | overrides


class TestAccount:
    """실행기가 넘기는 지금 보유와, 그대로 둘 종목, 옮기는 중인 종목.

    @doc: knowledge/semantic/design/Backtest.md#51-strategy
    """

    def test_account_holds_close_weights_and_kept_shares_stay(self, market_data: Callable) -> None:
        # 둘째 날 종가 100에 반을 사고, 셋째 날 시가가 120으로 뛴다.
        data = market_data({A: [(100, 100), (100, 100), (120, 120), (120, 120)]})

        def decide(market: PastMarketData, account: Account) -> PortfolioDecision:
            if not account.shares:
                return _decision(market, {A: Decimal("0.5")})
            return _decision(market, dict(account.holdings.weights), kept=frozenset({A}))

        strategy = _Recording(decide)
        result = run_backtest(strategy=strategy, **_arguments(data))
        first, second, third = strategy.accounts
        assert first.holdings.cash == 1 and first.equity == 10000 and first.moving == {}
        assert second.shares == {A: 50}
        assert second.holdings.weights == {A: Decimal("0.5")}
        assert second.holdings.cash == Decimal("0.5")
        assert second.prices == {A: Decimal(100)}
        # 시가가 뛰어 비중이 커졌어도 그대로 두기로 했으므로 팔지 않는다.
        assert set(result.trades) == {data.days[1]}
        assert third.shares == {A: 50}
        assert abs(third.holdings.weights[A] - Decimal(6000) / Decimal(11000)) < Decimal("1e-19")
        assert sum(third.holdings.weights.values(), third.holdings.cash) == 1
        assert second.smallest_step(Decimal(100)) == Decimal("0.01")
        assert second.smallest_step(Decimal(10)) == Decimal("0.005")

    def test_moving_is_kept_until_the_next_decision(self, market_data: Callable) -> None:
        data = market_data({A: [(100, 100)] * 5, B: [(100, 100)] * 5})
        marks = iter([{A: Moving.BUYING}, {A: Moving.SELLING}, {}])

        def decide(market: PastMarketData, account: Account) -> PortfolioDecision:
            return _decision(market, {A: Decimal("0.3")}, moving=next(marks))

        strategy = _Recording(decide)
        strategy.trades_after = lambda market: len(market.trading_days()) != 3
        result = run_backtest(strategy=strategy, **_arguments(data))
        assert [dict(account.moving) for account in strategy.accounts] == [
            {}, {A: Moving.BUYING}, {A: Moving.SELLING}
        ]
        # 매매하지 않는 날에도 표시는 그대로 남고, 다음 결정이 지운다.
        (moving,) = result.moving
        assert moving == {
            data.days[1]: {A: Moving.BUYING},
            data.days[2]: {A: Moving.SELLING},
            data.days[3]: {A: Moving.SELLING},
        }
        assert len(strategy.accounts) == 3

    def test_blocked_last_step_is_marked_again(self, market_data: Callable) -> None:
        # 셋째 날 상한가로 잠겨 더 사지 못한다.
        data = market_data({A: [(100, 100), (100, 100), (130, 130), (130, 130)]})

        def decide(market: PastMarketData, account: Account) -> PortfolioDecision:
            weight = Decimal("0.2") if not account.shares else Decimal("0.6")
            return _decision(market, {A: weight})

        strategy = _Recording(decide)
        result = run_backtest(strategy=strategy, **_arguments(data))
        assert result.blocked_buy_count == 1
        assert strategy.accounts[2].moving == {A: Moving.BUYING}

    def test_wrong_decisions_are_rejected(self, market_data: Callable) -> None:
        data = market_data({A: [(100, 100)] * 3})
        with pytest.raises(TypeError, match="PortfolioDecision"):
            run_backtest(strategy=_Recording(lambda market, account: None), **_arguments(data))
        far = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
        with pytest.raises(ValueError, match="KRW"):
            run_backtest(
                strategy=_Recording(lambda market, account: _decision(market, {far: Decimal(1)})),
                **_arguments(data),
            )


def _table(source: object, seed: int = 3, order: bool = False) -> PredictionTable:
    generator = random.Random(seed)
    items = list(source.prices)
    days = {day: {item: generator.gauss(0.002, 0.01) for item in items} for day in source.days}
    return PredictionTable(
        prediction_name=NAME,
        days=days,
        order={day: {item: -value for item, value in row.items()} for day, row in days.items()}
        if order
        else None,
    )


class TestPortfolioModelStrategy:
    """예측 표와 포트폴리오 전략을 묶은 전략.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def test_wrapped_policy_is_the_same_as_model_strategy(
        self, market_data: Callable, random_walk: Callable, settings: Callable
    ) -> None:
        """옛 정책을 감싼 전략으로 돌려도 지금 정책의 결과와 한 자리까지 같다."""
        source = market_data(random_walk(12, 120))
        table = _table(source)
        used = settings(tranche_count=5, cost_model=COSTS)
        arguments = _arguments(source, start=source.days[20], cost_model=COSTS)
        arguments["initial_cash"] = Decimal(100_000_000)
        old = run_tranches(strategies=make_strategies(table, H, used), **arguments)
        wrapped = TradingPolicyStrategy(TopEqualWeightPolicy(count=3, horizon_days=H))
        new = run_tranches(
            strategies=make_portfolio_strategies(table, H, used, wrapped, is_calibrated=False),
            **arguments,
        )
        assert new.records == old.records
        assert new.trades == old.trades
        assert new.costs == old.costs
        assert all(not marks for marks in new.moving)

    def test_cost_rule_trades_less_and_tranches_keep_their_own_marks(
        self, market_data: Callable, random_walk: Callable, settings: Callable
    ) -> None:
        source = market_data(random_walk(12, 120))
        table = _table(source)
        used = settings(tranche_count=5, cost_model=COSTS)
        arguments = _arguments(source, start=source.days[20], cost_model=COSTS)
        arguments["initial_cash"] = Decimal(100_000_000)
        old = run_tranches(strategies=make_strategies(table, H, used), **arguments)
        new = run_tranches(
            strategies=make_portfolio_strategies(
                table, H, used, CostAwareTopEqualStrategy(slots=3, horizon_days=H), is_calibrated=True
            ),
            **arguments,
        )
        assert new.total_cost < old.total_cost
        assert len(new.moving) == 5
        assert any(new.moving)

    def test_order_scores_and_market_wide(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(6, 30))
        table = _table(source, order=True)
        seen = []

        class Watch(CostAwareTopEqualStrategy):
            def _decide(self, inputs):  # type: ignore[no-untyped-def]
                seen.append(inputs)
                return super()._decide(inputs)

        strategy = PortfolioModelStrategy(
            predictions=table,
            strategy=Watch(slots=2, horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=False,
            horizon_days=H,
            rebalance_days=H,
        )
        run_backtest(strategy=strategy, **_arguments(source, start=source.days[10]))
        assert seen[0].order_scores == table.order[source.days[5]]
        assert seen[0].horizon_days == H
        assert set(seen[0].smallest_steps) == set(source.prices)
        wide = PortfolioModelStrategy(
            predictions=table,
            strategy=MarketWideStrategy(horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=False,
            horizon_days=H,
            rebalance_days=H,
        )
        result = run_backtest(
            strategy=wide,
            **_arguments(source, start=source.days[10], initial_cash=Decimal(10**10)),
            skip_threshold=Decimal(0),
        )
        assert len(result.records[-1].weights) == 6

    def test_empty_day_sells_everything(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 100)] * 4, B: [(100, 100)] * 4})
        # 매수 기준은 종목의 몫(그날 예측의 평균을 뺀 값, Portfolio.md 3.5)이라, 예측이 더 낮은 B를
        # 함께 두어 A의 몫을 비용보다 크게 한다.
        table = PredictionTable(
            prediction_name=NAME,
            days={
                day: ({A: 0.01, B: -0.01} if offset < 2 else {})
                for offset, day in enumerate(source.days)
            },
        )
        strategy = PortfolioModelStrategy(
            predictions=table,
            strategy=CostAwareTopEqualStrategy(slots=1, horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=True,
            horizon_days=H,
            rebalance_days=1,
        )
        result = run_backtest(strategy=strategy, **_arguments(source))
        assert set(result.records[1].weights) == {A}
        assert result.records[-1].weights == {}

    def test_invalid_arguments_are_rejected(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 100)] * 4})
        table = PredictionTable(prediction_name=NAME, days={day: {A: 0.01} for day in source.days})
        arguments = {
            "predictions": table,
            "strategy": CostAwareTopEqualStrategy(slots=1, horizon_days=H),
            "costs": TradeCosts(buy=0.0, sell=0.0),
            "is_calibrated": True,
            "horizon_days": H,
            "rebalance_days": H,
        }
        for change, error in (
            ({"predictions": None}, TypeError),
            ({"strategy": TopEqualWeightPolicy(count=1)}, TypeError),
            ({"costs": None}, TypeError),
            ({"is_calibrated": 1}, TypeError),
            ({"offset": H}, ValueError),
            ({"strategy": CostAwareTopEqualStrategy(slots=1, horizon_days=1)}, ValueError),
            ({"strategy": _MadeUp(horizon_days=H)}, ValueError),
            ({"strategy": ForecastSizeWeightStrategy(horizon_days=H), "is_calibrated": False}, ValueError),
        ):
            with pytest.raises(error):
                PortfolioModelStrategy(**(arguments | change))


class _MadeUp(LowVolatilityStrategy):
    """백테스트가 계산할 수 없는 통계량을 밝힌 전략."""

    @property
    def manifest(self):  # type: ignore[no-untyped-def]
        return replace(super().manifest, features=("made_up_feature",))


class TestStrategyFeatures:
    """전략이 밝힌 통계량을 고르는 날까지의 시세로 계산해 넘긴다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def test_features_come_from_the_choice_day_only(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        prices = random_walk(30, 200)
        source = market_data(prices)
        seen = []

        class Watch(LowVolatilityStrategy):
            def _decide(self, inputs):  # type: ignore[no-untyped-def]
                seen.append(inputs)
                return super()._decide(inputs)

        def run(data: object) -> object:
            seen.clear()
            strategy = PortfolioModelStrategy(
                predictions=_table(data),
                strategy=Watch(slots=5, horizon_days=H),
                costs=TradeCosts(buy=0.0, sell=0.0),
                is_calibrated=False,
                horizon_days=H,
                rebalance_days=H,
            )
            return run_backtest(strategy=strategy, **_arguments(data, start=data.days[150], end=data.days[170], initial_cash=Decimal(10**10)))

        result = run(source)
        first = seen[0]
        values = {item: row["volatility_60d"] for item, row in first.observation.features.items()}
        assert len(values) == 30 and all(value > 0 for value in values.values())
        assert first.forecast is None
        held = result.records[0].weights
        assert len(held) == 5
        assert set(held) == set(sorted(values, key=lambda item: (values[item], item.symbol))[:5])
        # 첫 결정(149번째 날)이 쓰는 고르는 날은 145번째 날이다. 그 뒤의 시세를 바꿔도 같다.
        choice = 145
        changed = {item: series[: choice + 1] + [(1000, 1000)] * (199 - choice) for item, series in prices.items()}
        run(market_data(changed))
        assert {item: row["volatility_60d"] for item, row in seen[0].observation.features.items()} == values

    def test_forecast_size_runs_with_calibrated_predictions(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(30, 200))
        strategy = PortfolioModelStrategy(
            predictions=_table(source),
            strategy=ForecastSizeWeightStrategy(slots=5, horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=True,
            horizon_days=H,
            rebalance_days=H,
        )
        result = run_backtest(
            strategy=strategy,
            **_arguments(
                source, start=source.days[150], end=source.days[170], initial_cash=Decimal(10**10)
            ),
        )
        assert result.trades

    def test_unknown_feature_names_are_rejected(self) -> None:
        assert strategy_feature_choices(("volatility_60d",)) == (
            PartChoice("volatility", {"days": 60}),
        )
        assert strategy_feature_choices(("beta_kospi200_252d",)) == (
            PartChoice("beta", {"days": 252, "index": "KOSPI200"}),
        )
        with pytest.raises(ValueError, match="made_up"):
            strategy_feature_choices(("made_up",))


class TestLowBeta:
    """전략 G: 지수의 종가를 넘겨 252일 베타를 계산하고, 창이 차지 않으면 견주기를 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def _source(self, market_data: Callable, random_walk: Callable, days: int) -> object:
        generator = random.Random(5)
        index, close = [], 1000.0
        for _ in range(days):
            close *= 1 + generator.gauss(0, 0.01)
            index.append(round(close))
        return market_data(random_walk(12, days), named={"KOSPI200": index})

    def test_beta_comes_from_the_index_closes(self, market_data: Callable, random_walk: Callable) -> None:
        source = self._source(market_data, random_walk, 300)
        seen = []

        class Watch(LowBetaStrategy):
            def _decide(self, inputs):  # type: ignore[no-untyped-def]
                seen.append(inputs)
                return super()._decide(inputs)

        strategy = PortfolioModelStrategy(
            predictions=_table(source),
            strategy=Watch(slots=3, horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=False,
            horizon_days=H,
            rebalance_days=H,
        )
        assert strategy.history_days == 253
        assert strategy.index_names == ("KOSPI200",)
        result = run_backtest(
            strategy=strategy,
            **_arguments(source, start=source.days[270], end=source.days[290], initial_cash=Decimal(10**10)),
        )
        betas = {item: row["beta_kospi200_252d"] for item, row in seen[0].observation.features.items()}
        assert len(betas) == 12
        assert set(result.records[0].weights) == set(sorted(betas, key=lambda item: (betas[item], item.symbol))[:3])
        # 기본 지표만 쓰는 전략은 지수를 읽지 않는다.
        assert all(name == "KOSPI200" for name, _, _ in source.index_requests)

    def test_comparison_refuses_a_short_history(
        self, market_data: Callable, random_walk: Callable, settings: Callable
    ) -> None:
        source = self._source(market_data, random_walk, 300)
        as_of = source.days[-1] + timedelta(days=100)
        open_end = split_holdout(source.days, as_of=as_of, gap_days=settings().gap_days).open_end
        table = _table(source)
        arguments = {
            "data": source,
            "as_of": as_of,
            "predictions": PredictionTable(
                prediction_name=NAME, days={day: row for day, row in table.days.items() if day <= open_end}
            ),
            "horizon_days": H,
            "settings": settings(),
            "is_calibrated": False,
            "experiment": "c" * 64,
        }
        with pytest.raises(ValueError, match="253 trading days"):
            compare_strategies(
                start=source.days[100], strategies={"g": LowBetaStrategy(slots=3, horizon_days=H)}, **arguments
            )


class TestMinimumVariance:
    """전략 D: 252일의 일수익률 흐름을 바꾸지 않고 넘기고, 창(273일)이 차지 않으면 견주기를 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def test_the_return_path_reaches_the_strategy_as_a_path(
        self, market_data: Callable, random_walk: Callable
    ) -> None:
        source = market_data(random_walk(12, 320))
        seen = []

        class Watch(MinimumVarianceStrategy):
            def _decide(self, inputs):  # type: ignore[no-untyped-def]
                seen.append(inputs)
                return super()._decide(inputs)

        strategy = PortfolioModelStrategy(
            predictions=_table(source),
            strategy=Watch(horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=False,
            horizon_days=H,
            rebalance_days=H,
        )
        assert strategy_feature_choices(("return_path_252d",)) == (PartChoice("return_path", {"days": 252}),)
        assert strategy.history_days == 273
        assert strategy.index_names == () and strategy.needs_long_history
        result = run_backtest(
            strategy=strategy,
            **_arguments(source, start=source.days[290], end=source.days[310], initial_cash=Decimal(10**10)),
        )
        paths = {item: row["return_path_252d"] for item, row in seen[0].observation.features.items()}
        assert len(paths) == 12
        assert all(isinstance(path, FloatSequence) and len(path) == 252 for path in paths.values())
        # 흐름의 마지막 값은 고르는 날의 일수익률이다.
        last = seen[0].observation.as_of.astimezone(Market.KR.timezone).date()
        day = find_choice_day([item for item in source.days if item <= last], H)
        position = source.days.index(day)
        for item, path in paths.items():
            closes = source.prices[item]
            assert path[-1] == pytest.approx(closes[position][1] / closes[position - 1][1] - 1, abs=1e-6)
        # 든 종목마다 하한과 상한 사이이고 합은 1 이하다.
        weights = result.records[0].weights
        assert weights and sum(weights.values()) <= 1
        # 기본 지표만 쓰는 전략은 긴 앞 시세를 요구하지 않는다.
        plain = PortfolioModelStrategy(
            predictions=_table(source),
            strategy=LowVolatilityStrategy(slots=3, horizon_days=H),
            costs=TradeCosts(buy=0.0, sell=0.0),
            is_calibrated=False,
            horizon_days=H,
            rebalance_days=H,
        )
        assert not plain.needs_long_history

    def test_comparison_refuses_a_short_history(
        self, market_data: Callable, random_walk: Callable, settings: Callable
    ) -> None:
        source = market_data(random_walk(12, 300))
        as_of = source.days[-1] + timedelta(days=100)
        open_end = split_holdout(source.days, as_of=as_of, gap_days=settings().gap_days).open_end
        table = _table(source)
        with pytest.raises(ValueError, match="273 trading days"):
            compare_strategies(
                data=source,
                as_of=as_of,
                predictions=PredictionTable(
                    prediction_name=NAME, days={day: row for day, row in table.days.items() if day <= open_end}
                ),
                horizon_days=H,
                settings=settings(),
                is_calibrated=False,
                experiment="c" * 64,
                start=source.days[100],
                strategies={"d": MinimumVarianceStrategy(horizon_days=H)},
            )


def test_slow_trade_runs_as_one_daily_tranche(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """C는 연구 설정의 몫의 수와 관계없이 몫 하나로 날마다 고른다. 다른 전략은 지금처럼 몫마다다.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """
    source = market_data(random_walk(12, 200))
    used = settings(tranche_count=5)
    slow = make_portfolio_strategies(
        _table(source), H, used, SlowTradeStrategy(slots=3, horizon_days=H), is_calibrated=True
    )
    assert len(slow) == 1
    assert all(slow[0].trades_after(PastMarketData(source, day)) for day in source.days[150:160])
    top = make_portfolio_strategies(
        _table(source), H, used, CostAwareTopEqualStrategy(slots=3, horizon_days=H), is_calibrated=False
    )
    assert len(top) == 5
    result = run_tranches(
        data=source, strategies=slow, start=source.days[150], end=source.days[170],
        initial_cash=Decimal(10**10), cost_model=ZeroCostModel(),
    )  # fmt: skip
    assert len(result.trades) > 10


class TestComparison:
    """같은 예측으로 지금 정책과 전략을 견주기, 줄과 명세.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """

    @pytest.fixture
    def walked(
        self, market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
    ) -> tuple[object, object, object]:
        source = market_data(random_walk(12, 280))
        used = settings(tranche_count=5, cost_model=COSTS)
        result = run_walk_forward(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(),
            settings=used,
        )
        return source, used, result

    def test_policy_run_is_the_walk_forward_run(self, walked: tuple) -> None:
        source, used, result = walked
        start = result.folds[0].fold.validation_start
        compared = compare_strategies(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            predictions=result.predictions,
            horizon_days=H,
            start=start,
            settings=used,
            strategies={
                "top": CostAwareTopEqualStrategy(slots=3, horizon_days=H),
                "always": CostAwareTopEqualStrategy(slots=3, horizon_days=H).with_settings(
                    {"rebalance": "always"}
                ),
            },
            is_calibrated=False,
            experiment=result.experiment.id,
            parameters={"top": {"slots": 3}, "always": {"slots": 3}},
            model_days={day: result.folds[0].fold.training_end for day in result.predictions.days},
            trial_count=4,
            returns=result.returns,
            answer_days=5,
            chosen_on={"top": result.split.open_end},
        )
        assert list(compared.whole.runs) == [POLICY, "top", "always"]
        assert compared.whole.runs[POLICY].backtest == result.whole.backtest
        assert compared.comparison.runs[POLICY].backtest == result.comparison.backtest
        assert compared.whole.runs[POLICY].costs == result.whole.costs
        assert compared.whole.runs[POLICY].adjusted_sharpe == result.whole.adjusted_sharpe
        top = compared.whole.runs["top"]
        assert top.costs.annual_cost < compared.whole.runs[POLICY].costs.annual_cost
        assert top.fills is None
        # 체결 씨앗이 여럿이면 이름마다 씨앗마다 돌려 평균을 낸다.
        drawn = compare_strategies(
            data=source, as_of=source.days[-1] + timedelta(days=100), predictions=result.predictions,
            horizon_days=H, start=start, settings=replace(used, fill_model="triangular", fill_seeds=2),
            strategies={"top": CostAwareTopEqualStrategy(slots=3, horizon_days=H)}, is_calibrated=False,
            experiment=result.experiment.id,
        )  # fmt: skip
        for item in drawn.whole.runs.values():
            assert item.fills.seeds == (0, 1)
            assert item.adjusted_sharpe == item.fills.values["adjusted_sharpe"].mean
            assert item.fills.values["total_return"].values[0] == item.costs.total_return

        lines = compared.lines["top"]
        assert len(lines) == len(top.backtest.records)
        assert lines[0]["day"] == start.isoformat()
        assert lines[0]["settings"] == dict(CostAwareTopEqualStrategy(slots=3).settings)
        assert compared.lines["always"][0]["settings"]["rebalance"] == "always"
        assert compared.lines[POLICY][0]["settings"] == {}
        assert lines[0]["training_end"] == result.folds[0].fold.training_end.isoformat()
        assert len(lines[0]["moving"]) == 5
        assert lines[-1]["equity"] == f"{top.backtest.records[-1].equity:f}"
        total = 1.0
        for line in lines:
            total *= 1 + line["return"]
        assert total - 1 == pytest.approx(top.costs.total_return)

        report = compared.reports["top"]
        assert report["recipe"]["parameters"] == {"slots": 3}
        assert report["recipe"]["experiment"] == result.experiment.id
        assert [item["name"] for item in report["recipe"]["hyperparameters"]] == [
            item.name for item in CostAwareTopEqualStrategy(slots=3).hyperparameters
        ]
        assert report["portfolio"] == compared.reports["always"]["portfolio"]
        assert report["portfolio"] != compared.reports[POLICY]["portfolio"]
        assert report["trial_count"] == 4 and report["is_new"]
        assert report["after_choice"] is None
        whole = report["before_choice"]["all"]
        assert whole["day_count"] == len(lines)
        assert whole["annual_cost"] == pytest.approx(top.costs.annual_cost)
        assert whole["max_drawdown"] == pytest.approx(top.backtest.metrics.max_drawdown)
        assert whole["annual_turnover"] == pytest.approx(top.backtest.metrics.turnover * 252)
        assert report["before_choice"]["recent_60"]["day_count"] == 60
        assert report["outlook"]["error_per_day"] > 0
        assert report["outlook"]["kept_periods"] >= 1
        assert report["chosen_on"] == result.split.open_end.isoformat()
        assert report["before_choice"]["all"]["rank_correlation"]["day_count"] > 0
        assert compared.reports["always"]["chosen_on"] is None
        assert len(report["correlations"]) == 2

    def test_bad_strategies_are_rejected_before_reading(self, walked: tuple) -> None:
        source, used, result = walked
        arguments = {
            "data": source,
            "as_of": source.days[-1] + timedelta(days=100),
            "predictions": result.predictions,
            "horizon_days": H,
            "start": result.folds[0].fold.validation_start,
            "settings": used,
            "is_calibrated": False,
            "experiment": result.experiment.id,
        }
        for strategies, error in (
            ({}, ValueError),
            ({POLICY: CostAwareTopEqualStrategy(horizon_days=H)}, ValueError),
            ({1: CostAwareTopEqualStrategy(horizon_days=H)}, TypeError),
            ([CostAwareTopEqualStrategy(horizon_days=H)], TypeError),
        ):
            with pytest.raises(error):
                compare_strategies(strategies=strategies, **arguments)


def test_old_twenty_day_experiment_is_unchanged(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """지금 정책으로 돌린 옛 실험의 값이 전략을 견주는 길에서도 그대로다.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """
    source = market_data(random_walk(12, 490), index=[1000 + day for day in range(490)])
    used = settings(
        gap_days=50,
        comparison_days=100,
        tranche_count=4,
        cost_model=RateCostModel(
            buy_fee_rate=Decimal("0.00015"),
            sell_fee_rate=Decimal("0.00015"),
            sell_tax_rate=Decimal("0.002"),
        ),
    )
    as_of = source.days[-1] + timedelta(days=100)
    result = run_walk_forward(
        data=source,
        as_of=as_of,
        experiment=experiment(
            training_days=60,
            validation_days=40,
            target=PartChoice("forward_return", {"horizon_days": 20}),
        ),
        settings=used,
    )
    compared = compare_strategies(
        data=source,
        as_of=as_of,
        predictions=result.predictions,
        horizon_days=20,
        start=result.folds[0].fold.validation_start,
        settings=used,
        strategies={"top": CostAwareTopEqualStrategy(slots=3, horizon_days=20)},
        is_calibrated=False,
        experiment=result.experiment.id,
    )
    # 아래 값은 test_tranches의 같은 실험에서 커밋 0cc364f의 코드로 잰 것이다.
    for period, equity, cost in (
        (compared.comparison, "104782925.17370", "581770.82630"),
        (compared.whole, "102667625.86800", "1244070.13200"),
    ):
        policy = period.runs[POLICY].backtest
        assert policy.records[-1].equity == Decimal(equity)
        assert policy.total_cost == Decimal(cost)
    again = run_predictions(
        data=source,
        as_of=as_of,
        predictions=result.predictions,
        horizon_days=20,
        start=result.folds[0].fold.validation_start,
        settings=used,
    )
    assert again.whole.backtest == compared.whole.runs[POLICY].backtest


class TestReport:
    """줄에서 계산한 명세의 값.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    @staticmethod
    def _lines(returns: list[float], start: date = date(2026, 1, 1)) -> list[dict]:
        equity = 100.0
        lines = []
        for offset, value in enumerate(returns):
            equity *= 1 + value
            lines.append(
                {
                    "day": (start + timedelta(days=offset)).isoformat(),
                    "equity": f"{equity:.10f}",
                    "cash_share": 0.25,
                    "return": value,
                    "net_return": value - 0.0001,
                    "cost_share": 0.001,
                    "turnover": 0.01,
                    "holdings": {"000001": 0.5, "000002": 0.25},
                    "settings": {"rebalance": "band"},
                }
            )
        return lines

    def test_hand_computed_values(self) -> None:
        returns = [0.01, -0.02, 0.03, 0.0, 0.01, 0.02, -0.01, 0.0, 0.01, 0.02]
        lines = self._lines(returns)
        benchmark = {date(2026, 1, 1) + timedelta(days=n): r / 2 for n, r in enumerate(returns)}
        report = make_report(
            lines,
            recipe={"strategy": "s", "horizon_days": 5},
            benchmark=benchmark,
            annualization=252,
            trial_count=2,
            chosen_on=date(2026, 1, 4),
            premium={"000001": 0.01, "000002": 0.04},
        )
        assert report["as_of"] == "2026-01-10"
        assert report["is_new"]
        assert report["holdings"] == {"stock_share": 0.75, "count": 2, "largest_weight": 0.5}
        assert report["outlook"]["premium_per_day"] == pytest.approx((0.5 * 0.01 + 0.25 * 0.04) / 0.75 / 5)
        before, after = report["before_choice"]["all"], report["after_choice"]["all"]
        assert (before["day_count"], after["day_count"]) == (4, 6)
        # 6일을 5일 묶음으로 나누면 하나뿐이라 하루 변동성 ÷ √날 수다.
        net = [value - 0.0001 for value in returns[4:]]
        mean = sum(net) / 6
        spread = (sum((value - mean) ** 2 for value in net) / 5) ** 0.5
        assert after["net_return"]["mean"] == pytest.approx(mean)
        assert after["net_return"]["error"] == pytest.approx(spread / 6**0.5)
        t = mean / (spread / 6**0.5)
        assert after["net_return"]["kept_mean"] == pytest.approx(mean * max(0, 1 - 1 / t**2))
        # 바구니의 정확히 두 배로 움직이면 α는 0이고 나머지도 없다.
        assert after["market_adjusted"]["mean"] == pytest.approx(0, abs=1e-12)
        assert after["market_adjusted"]["error"] == pytest.approx(0, abs=1e-12)
        assert after["annual_cost"] == pytest.approx(0.252)
        assert after["annual_turnover"] == pytest.approx(2.52)
        assert before["max_drawdown"] == pytest.approx(0.02)
        assert report["portfolio"] == make_report(
            lines[:3], recipe={"horizon_days": 5, "strategy": "s"}, benchmark={},
            annualization=252, trial_count=0,
        )["portfolio"]  # fmt: skip

    def test_block_error_uses_whole_blocks(self) -> None:
        returns = [0.01 * ((n * 7) % 5 - 2) for n in range(23)]
        lines = self._lines(returns)
        stats = make_report(
            lines, recipe={"horizon_days": 5}, benchmark={}, annualization=252, trial_count=0
        )["before_choice"]["all"]
        net = [value - 0.0001 for value in returns][3:]
        means = [sum(net[i * 5 : (i + 1) * 5]) / 5 for i in range(4)]
        center = sum(means) / 4
        expected = (sum((m - center) ** 2 for m in means) / 3) ** 0.5 / 2
        assert stats["net_return"]["error"] == pytest.approx(expected)
        assert stats["market_adjusted"] == {"mean": None, "error": None, "kept_mean": None}
        with pytest.raises(ValueError, match="empty"):
            make_report([], recipe={"horizon_days": 5}, benchmark={}, annualization=252, trial_count=0)


def test_skip_strategy_keeps_everything(
    market_data: Callable, random_walk: Callable
) -> None:
    """크기를 맞추지 않은 예측을 쓰지 않기로 하면 처음 산 뒤로 매매가 없다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """
    source = market_data(random_walk(6, 30))
    table = _table(source)
    skipping = CostAwareTopEqualStrategy(slots=2, horizon_days=H).with_settings(
        {"uncalibrated": "skip"}
    )
    strategy = PortfolioModelStrategy(
        predictions=table,
        strategy=skipping,
        costs=TradeCosts(buy=0.0, sell=0.0),
        is_calibrated=False,
        horizon_days=H,
        rebalance_days=1,
    )
    result = run_backtest(strategy=strategy, **_arguments(source, start=source.days[10]))
    assert result.trades == {}
    assert all(record.weights == {} for record in result.records)


class TestForecastQuality:
    """명세의 예측 쪽 값: 정답이 나온 날의 순위 상관, L, 전망의 오차.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    DAYS = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(12)]
    ITEMS = [
        Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        for number in range(5)
    ]

    def _table(self, scale: Callable[[int], float]) -> tuple[dict, dict]:
        predictions = {
            day: {item: float(number) for number, item in enumerate(self.ITEMS)} for day in self.DAYS
        }
        returns = {
            day: {item: scale(position) * number for number, item in enumerate(self.ITEMS)}
            for position, day in enumerate(self.DAYS)
        }
        return predictions, returns

    def test_rank_correlation_is_dated_when_the_answer_is_known(self) -> None:
        from roboframework.backtest import known_rank_correlations

        predictions, returns = self._table(lambda position: 1.0 if position % 2 else -1.0)
        found = known_rank_correlations(
            predictions, returns, trading_days=self.DAYS, answer_days=2, last_day=self.DAYS[6]
        )
        # 0~4번째 날의 예측이 2~6번째 날에 채점된다.
        assert found == {self.DAYS[n + 2]: (-1.0 if n % 2 == 0 else 1.0) for n in range(5)}
        # 뒤의 정답을 바꿔도 그날까지의 값은 같다.
        returns[self.DAYS[8]] = {item: 0.0 for item in self.ITEMS}
        assert known_rank_correlations(
            predictions, returns, trading_days=self.DAYS, answer_days=2, last_day=self.DAYS[6]
        ) == found

    def test_kept_periods_add_later_slopes_until_one_is_not_positive(self) -> None:
        from roboframework.backtest import measure_kept_periods

        # 기울기가 1, 0.5, 0.25, −0.1인 기간이 이어진다(H=2라 기간 k의 수익은 2(k−1)일 뒤 예측의 것).
        slopes = {0: 1.0, 1: 1.0, 2: 0.5, 3: 0.5, 4: 0.25, 5: 0.25, 6: -0.1, 7: -0.1}
        predictions, returns = self._table(lambda position: slopes.get(position, 1.0))
        first_days = {self.DAYS[0]: predictions[self.DAYS[0]], self.DAYS[1]: predictions[self.DAYS[1]]}
        measured = measure_kept_periods(
            first_days, returns, trading_days=self.DAYS, horizon_days=2, answer_days=2,
            last_day=self.DAYS[-1], limit_days=8,
        )
        assert measured == pytest.approx(1 + 0.5 + 0.25)
        # 정답이 아직 없는 뒤 기간은 쓰지 않는다.
        early = measure_kept_periods(
            first_days, returns, trading_days=self.DAYS, horizon_days=2, answer_days=2,
            last_day=self.DAYS[5], limit_days=8,
        )
        assert early == pytest.approx(1.5)
        negative, _ = self._table(lambda position: 1.0)
        flipped = {day: {item: -value for item, value in row.items()} for day, row in negative.items()}
        assert measure_kept_periods(
            flipped, returns, trading_days=self.DAYS, horizon_days=2, answer_days=2,
            last_day=self.DAYS[-1],
        ) == 1.0

    def test_outlook_error(self) -> None:
        from roboframework.backtest import measure_outlook_error

        first, second = self.ITEMS[:2]
        predictions = {day: {first: 0.02, second: 0.04} for day in self.DAYS}
        returns = {day: {first: 0.03, second: 0.03} for day in self.DAYS}
        weights = {day: {first: Decimal("0.3"), second: Decimal("0.1")} for day in self.DAYS[:3]}
        rates = {day: Decimal(0) for day in self.DAYS}
        error = measure_outlook_error(
            predictions, returns, weights, rates, trading_days=self.DAYS, horizon_days=2,
            answer_days=2, last_day=self.DAYS[3],
        )
        # 둘째 날까지만 정답이 나왔다. 예상 (0.3×0.02+0.1×0.04)/0.4 = 0.025, 실제 0.03.
        assert error == pytest.approx(0.005 / 2)
        assert measure_outlook_error(
            predictions, returns, weights, rates, trading_days=self.DAYS, horizon_days=2,
            answer_days=2, last_day=self.DAYS[1],
        ) is None

    def test_report_fills_the_values_and_splits_at_the_choice(self) -> None:
        lines = TestReport._lines([0.01, -0.02, 0.03, 0.0, 0.01, 0.02])
        known = {date(2026, 1, 3): 0.2, date(2026, 1, 5): 0.4, date(2026, 1, 9): 0.9}
        report = make_report(
            lines, recipe={"horizon_days": 5}, benchmark={}, annualization=252, trial_count=1,
            chosen_on=date(2026, 1, 4), premium={"000001": 0.01}, rank_correlations=known,
            error_per_day=0.002, kept_periods=1.5,
        )
        assert report["chosen_on"] == "2026-01-04"
        assert report["outlook"]["error_per_day"] == 0.002 and report["outlook"]["kept_periods"] == 1.5
        before = report["before_choice"]["all"]["rank_correlation"]
        after = report["after_choice"]["all"]["rank_correlation"]
        assert (before["mean"], before["day_count"]) == (0.2, 1)
        assert (after["mean"], after["day_count"]) == (0.4, 1)
        assert make_report(
            lines, recipe={"horizon_days": 5}, benchmark={}, annualization=252, trial_count=1
        )["before_choice"]["all"]["rank_correlation"] is None
