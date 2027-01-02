"""2층의 첫 후보 전략 셋(C 느린 옮김, A 역변동성 비중, G 낮은 베타) 테스트.

@doc: knowledge/semantic/design/Portfolio.md#13-첫-후보-전략-셋
"""

import random
from collections.abc import Mapping
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

import pytest

from roboframework.features import VOLATILITY_FEATURE, risk_premium_name
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    BETA_FEATURE,
    PORTFOLIO_RULES_VERSION,
    CostAwareTopEqualStrategy,
    DecisionReason,
    Forecast,
    ForecastSizeWeightStrategy,
    HeldWeights,
    InverseVolatilityTopStrategy,
    LowBetaStrategy,
    Moving,
    Observation,
    PortfolioInputs,
    PortfolioStrategy,
    Prediction,
    SlowTradeStrategy,
    TradeCosts,
)

H = 5
COSTS = TradeCosts(buy=0.00015, sell=0.00215)
REST = "REST"


def _stock(name: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=name, asset_class=AssetClass.STOCK)


def _d(value: str | int | float) -> Decimal:
    return Decimal(str(value))


def _inputs(
    as_of: datetime,
    predictions: Mapping[str, float] | None,
    held: Mapping[str, float],
    features: Mapping[str, Mapping[str, float]],
    *,
    calibrated: bool = True,
    moving: Mapping[str, Moving] | None = None,
    steps: Mapping[str, str] | None = None,
) -> PortfolioInputs:
    """예측(%), 보유(%), 종목마다의 통계량으로 입력을 만든다.

    크기를 맞춘 예측이면 나머지 종목군을 대신하는 REST를 더해 그날 예측의 평균을 0으로 맞춘다.
    그러면 준 예측이 그대로 종목의 몫이다.
    """
    features = {name: dict(values) for name, values in features.items()}
    if calibrated and predictions:
        predictions = {**predictions, REST: -sum(predictions.values())}
        names = next(iter(features.values())).keys() if features else ()
        features[REST] = dict.fromkeys(names, 0.01)
    forecast = None
    if predictions is not None:
        forecast = Forecast(
            as_of=as_of,
            prediction_name=risk_premium_name(H),
            predictions={
                _stock(name): Prediction(value=value / 100, confidence=0.5)
                for name, value in predictions.items()
            },
        )
    weights = {_stock(name): _d(value) / 100 for name, value in held.items()}
    return PortfolioInputs(
        observation=Observation(
            as_of=as_of, features={_stock(name): values for name, values in features.items()}
        ),
        forecast=forecast,
        is_calibrated=calibrated,
        holdings=HeldWeights(weights=weights, cash=1 - sum(weights.values(), Decimal(0))),
        costs=COSTS,
        horizon_days=H,
        moving={_stock(name): mark for name, mark in (moving or {}).items()},
        smallest_steps={_stock(name): _d(step) for name, step in (steps or {}).items()},
    )


def _volatility(values: Mapping[str, float]) -> dict[str, dict[str, float]]:
    return {name: {VOLATILITY_FEATURE: value} for name, value in values.items()}


def _betas(values: Mapping[str, float]) -> dict[str, dict[str, float]]:
    return {name: {BETA_FEATURE: value} for name, value in values.items()}


def _percent(decision: object) -> dict[str, Decimal]:
    target = decision.target  # type: ignore[attr-defined]
    result = {item.symbol: weight * 100 for item, weight in target.weights.items()}
    result["cash"] = target.cash[Currency.KRW] * 100
    return result


def _down(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)


class TestManifests:
    """이름, 판, 통계량, 하이퍼파라미터, 만들 때의 값.

    @doc: knowledge/semantic/design/Portfolio.md#13-첫-후보-전략-셋
    """

    def test_names_and_features(self) -> None:
        assert SlowTradeStrategy().manifest.name == "slow-trade-20-cap-10-kr"
        assert InverseVolatilityTopStrategy().manifest.name == "top-20-inverse-volatility-cap-10-kr"
        assert LowBetaStrategy().manifest.name == "low-beta-20-kr"
        assert SlowTradeStrategy(horizon_days=H).manifest.name == "slow-trade-20-cap-10-5d-kr"
        assert LowBetaStrategy(slots=10, horizon_days=H).manifest.name == "low-beta-10-5d-kr"
        assert BETA_FEATURE == "beta_kospi200_252d"
        assert LowBetaStrategy().manifest.features == (BETA_FEATURE,)
        assert SlowTradeStrategy().manifest.features == (VOLATILITY_FEATURE,)
        assert InverseVolatilityTopStrategy().manifest.features == (VOLATILITY_FEATURE,)
        for strategy in (SlowTradeStrategy(), InverseVolatilityTopStrategy(), LowBetaStrategy()):
            assert strategy.manifest.version == f"{PORTFOLIO_RULES_VERSION}.0.0"

    def test_hyperparameters(self) -> None:
        assert SlowTradeStrategy().hyperparameters == ()
        top = CostAwareTopEqualStrategy().hyperparameters
        assert InverseVolatilityTopStrategy().hyperparameters == top
        assert [item.name for item in LowBetaStrategy().hyperparameters] == [
            "rebalance", "band_upper", "band_lower", "speed", "exit_rank_multiple",
        ]

    def test_forecast_use(self) -> None:
        assert SlowTradeStrategy().uses_forecast and SlowTradeStrategy().requires_calibrated
        assert InverseVolatilityTopStrategy().uses_forecast
        assert not InverseVolatilityTopStrategy().requires_calibrated
        assert not LowBetaStrategy().uses_forecast

    def test_bad_values(self) -> None:
        with pytest.raises(ValueError):
            SlowTradeStrategy(slots=0)
        with pytest.raises(TypeError):
            InverseVolatilityTopStrategy(cap=0.1)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            InverseVolatilityTopStrategy(cap=Decimal("1.5"))
        with pytest.raises(TypeError):
            LowBetaStrategy(slots=True)
        with pytest.raises(ValueError):
            LowBetaStrategy(horizon_days=0)


class TestSlowTrade:
    """C. 겨냥은 5.4와 같고 하루에 남은 차이의 1 ÷ H만 늘 옮긴다.

    @doc: knowledge/semantic/design/Portfolio.md#131-c-느린-옮김
    """

    # 5일 변동성 5%와 3%가 되는 하루 변동성(5.4의 예)
    VOLATILITY = _volatility({"X": (0.0025 / H) ** 0.5, "Y": (0.0009 / H) ** 0.5})

    def test_first_day_moves_a_fifth(self, as_of: datetime) -> None:
        strategy = SlowTradeStrategy(slots=20, cap=Decimal(1), horizon_days=H)
        decision = strategy.decide(_inputs(as_of, {"X": 0.6, "Y": 0.3}, {}, self.VOLATILITY))
        # 겨냥 X 41.8604%, Y 58.1395%의 1/5를 소수 여섯째 자리에서 내린다.
        x = _down(Decimal("0.418604") * Decimal("0.2"))
        y = _down(Decimal("0.581395") * Decimal("0.2"))
        weights = _percent(decision)
        assert weights["X"] == x * 100
        assert weights["Y"] == y * 100
        assert decision.moving == {_stock("X"): Moving.BUYING, _stock("Y"): Moving.BUYING}

    def test_same_aim_as_forecast_size(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, {"X": 0.6, "Y": 0.3}, {}, self.VOLATILITY)
        fast = ForecastSizeWeightStrategy(slots=20, cap=Decimal(1), horizon_days=H).with_settings(
            {"rebalance": "always", "speed": 0.2}
        )
        slow = SlowTradeStrategy(slots=20, cap=Decimal(1), horizon_days=H)
        assert slow.decide(inputs).target.weights == fast.decide(inputs).target.weights

    def test_speed_follows_horizon(self, as_of: datetime) -> None:
        one_day = SlowTradeStrategy(slots=20, cap=Decimal("0.1"), horizon_days=1)
        inputs = PortfolioInputs(
            observation=Observation(
                as_of=as_of,
                features={
                    _stock("X"): {VOLATILITY_FEATURE: 0.02},
                    _stock(REST): {VOLATILITY_FEATURE: 0.02},
                },
            ),
            forecast=Forecast(
                as_of=as_of,
                prediction_name=risk_premium_name(1),
                predictions={
                    _stock("X"): Prediction(value=0.01, confidence=0.5),
                    _stock(REST): Prediction(value=-0.01, confidence=0.5),
                },
            ),
            is_calibrated=True,
            holdings=HeldWeights(weights={}, cash=Decimal(1)),
            costs=COSTS,
            horizon_days=1,
        )
        assert _percent(one_day.decide(inputs))["X"] == 10

    def test_always_rebalances_slowly(self, as_of: datetime) -> None:
        strategy = SlowTradeStrategy(slots=20, cap=Decimal("0.1"), horizon_days=H)
        # 겨냥은 상한 10%. 20%를 들었으면 남은 차이 10%p의 1/5인 2%p를 줄인다.
        decision = strategy.decide(_inputs(as_of, {"X": 0.6}, {"X": 20}, self.VOLATILITY))
        assert _percent(decision)["X"] == 18
        assert decision.reasons[_stock("X")] is DecisionReason.REDUCE

    def test_rejects_uncalibrated(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="calibrated"):
            SlowTradeStrategy(horizon_days=H).decide(
                _inputs(as_of, {"X": 0.6}, {}, self.VOLATILITY, calibrated=False)
            )


class TestInverseVolatility:
    """A. 5.1처럼 고르고 비중만 1 ÷ σ에 비례한다.

    @doc: knowledge/semantic/design/Portfolio.md#132-a-예측-상위의-역변동성-비중
    """

    def test_hand_example_two_seated(self, as_of: datetime) -> None:
        strategy = InverseVolatilityTopStrategy(slots=4, cap=Decimal("0.5"), horizon_days=H)
        decision = strategy.decide(
            _inputs(as_of, {"A": 0.6, "B": 0.5}, {}, _volatility({"A": 0.01, "B": 0.02}))
        )
        assert _percent(decision) == {
            "A": Decimal("33.3333"), "B": Decimal("16.6666"), "cash": Decimal("50.0001"),
        }

    def test_hand_example_cap(self, as_of: datetime) -> None:
        strategy = InverseVolatilityTopStrategy(slots=4, cap=Decimal("0.5"), horizon_days=H)
        decision = strategy.decide(
            _inputs(
                as_of,
                {"A": 0.6, "B": 0.5, "C": 0.4, "D": 0.3},
                {},
                _volatility({"A": 0.01, "B": 0.04, "C": 0.04, "D": 0.04}),
            )
        )
        assert _percent(decision) == {
            "A": 50, "B": Decimal("16.6666"), "C": Decimal("16.6666"), "D": Decimal("16.6666"),
            "cash": Decimal("0.0002"),
        }

    def test_equal_volatility_matches_top_equal(self, as_of: datetime) -> None:
        rng = random.Random(3)
        predictions = {f"S{n:02d}": rng.uniform(-0.3, 0.6) for n in range(12)}
        features = _volatility(dict.fromkeys(predictions, 0.02))
        inputs = _inputs(as_of, predictions, {}, features)
        a = InverseVolatilityTopStrategy(slots=5, cap=Decimal(1), horizon_days=H).decide(inputs)
        top = CostAwareTopEqualStrategy(slots=5, horizon_days=H).decide(inputs)
        assert a.target.weights == top.target.weights

    def test_zero_volatility_not_bought_and_sold(self, as_of: datetime) -> None:
        strategy = InverseVolatilityTopStrategy(slots=4, cap=Decimal("0.5"), horizon_days=H)
        decision = strategy.decide(
            _inputs(as_of, {"A": 0.6, "B": 0.5}, {"B": 20}, _volatility({"A": 0.01, "B": 0.0}))
        )
        assert _stock("B") not in decision.target.weights
        assert decision.reasons[_stock("B")] is DecisionReason.SELL

    def test_uncalibrated_skip_and_rank_only(self, as_of: datetime) -> None:
        features = _volatility({"A": 0.01, "B": 0.02, "C": 0.03})
        skip = InverseVolatilityTopStrategy(slots=2, horizon_days=H).with_settings(
            {"uncalibrated": "skip"}
        )
        decision = skip.decide(
            _inputs(as_of, {"A": 0.6, "B": 0.5, "C": 0.1}, {"C": 30}, features, calibrated=False)
        )
        assert _percent(decision) == {"C": 30, "cash": 70}
        rank = InverseVolatilityTopStrategy(slots=2, cap=Decimal(1), horizon_days=H)
        decision = rank.decide(
            _inputs(as_of, {"A": 0.6, "B": 0.5, "C": 0.1}, {}, features, calibrated=False)
        )
        assert set(decision.target.weights) == {_stock("A"), _stock("B")}

    def test_all_equal_forecasts_buy_nothing(self, as_of: datetime) -> None:
        strategy = InverseVolatilityTopStrategy(slots=2, horizon_days=H)
        features = _volatility({"A": 0.01, "B": 0.02})
        equal = {"A": 0.3, "B": 0.3}
        for calibrated in (True, False):
            # REST를 더하지 않아 그날 예측이 모두 같다: 종목의 몫이 모두 0이다.
            inputs = _inputs(as_of, equal, {"A": 50}, features, calibrated=False)
            inputs = PortfolioInputs(
                observation=inputs.observation,
                forecast=inputs.forecast,
                is_calibrated=calibrated,
                holdings=inputs.holdings,
                costs=inputs.costs,
                horizon_days=H,
            )
            decision = strategy.decide(inputs)
            assert decision.target.weights == {}
            assert decision.reasons[_stock("A")] is DecisionReason.SELL


class TestLowBeta:
    """G. 베타가 낮은 순, 5.2의 순위 여유.

    @doc: knowledge/semantic/design/Portfolio.md#133-g-낮은-베타
    """

    BETAS = {"A": -0.2, "B": 0.5, "C": 0.8, "D": 1.0, "E": 1.2, "F": 1.5}

    def test_buys_lowest(self, as_of: datetime) -> None:
        decision = LowBetaStrategy(slots=2, horizon_days=H).decide(
            _inputs(as_of, None, {}, _betas(self.BETAS))
        )
        assert _percent(decision) == {"A": 50, "B": 50, "cash": 0}

    def test_rank_band(self, as_of: datetime) -> None:
        decision = LowBetaStrategy(slots=2, horizon_days=H).decide(
            _inputs(as_of, None, {"D": 50, "E": 50}, _betas(self.BETAS))
        )
        assert {item.symbol for item in decision.kept} == {"D"}
        assert decision.reasons[_stock("E")] is DecisionReason.SELL
        assert _percent(decision) == {"A": 50, "D": 50, "cash": 0}

    def test_ties_by_symbol(self, as_of: datetime) -> None:
        decision = LowBetaStrategy(slots=1, horizon_days=H).decide(
            _inputs(as_of, None, {}, _betas({"B": 0.7, "A": 0.7}))
        )
        assert set(decision.target.weights) == {_stock("A")}

    def test_held_without_beta_is_sold(self, as_of: datetime) -> None:
        decision = LowBetaStrategy(slots=2, horizon_days=H).decide(
            _inputs(as_of, None, {"Z": 40}, _betas(self.BETAS))
        )
        assert decision.reasons[_stock("Z")] is DecisionReason.SELL

    def test_rejects_forecast_and_missing_feature(self, as_of: datetime) -> None:
        strategy = LowBetaStrategy(slots=2, horizon_days=H)
        with pytest.raises(ValueError, match="does not use"):
            strategy.decide(_inputs(as_of, {"A": 0.1}, {}, _betas({"A": 0.5}), calibrated=False))
        with pytest.raises(ValueError, match="missing features"):
            strategy.decide(_inputs(as_of, None, {}, _volatility({"A": 0.01})))


def _drift(rng: random.Random, weights: Mapping[Instrument, Decimal], cash: Decimal) -> dict[str, float]:
    values = {item.symbol: float(weight) * rng.uniform(0.9, 1.1) for item, weight in weights.items()}
    total = sum(values.values()) + float(cash)
    place = Decimal("0.0001")
    return {
        name: float(_d(value / total * 100).quantize(place, rounding=ROUND_DOWN))
        for name, value in values.items()
        if value > 0
    }


class TestRandomDays:
    """무작위 여러 날: 합이 정확히 1, 음수 없음, 종목 한도, 같은 입력에 같은 결과.

    @doc: knowledge/semantic/design/Portfolio.md#13-첫-후보-전략-셋
    """

    @pytest.mark.parametrize("seed", range(6))
    def test_many_days(self, as_of: datetime, seed: int) -> None:
        rng = random.Random(seed)
        names = [f"S{number:02d}" for number in range(25)]
        strategies: list[tuple[PortfolioStrategy, Decimal]] = [
            (SlowTradeStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H), Decimal("0.3")),
            (InverseVolatilityTopStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H).with_settings(
                {"rebalance": rng.choice(["never", "band", "always"])}
            ), Decimal("0.3")),
            (LowBetaStrategy(slots=5, horizon_days=H), Decimal("0.2")),
        ]
        for strategy, cap in strategies:
            held: dict[str, float] = {}
            moving: dict[str, Moving] = {}
            for _ in range(30):
                universe = rng.sample(names, 15)
                features = {
                    name: {VOLATILITY_FEATURE: rng.uniform(0.005, 0.04), BETA_FEATURE: rng.uniform(-0.5, 2)}
                    for name in universe
                }
                predictions = (
                    {name: rng.uniform(-0.3, 0.6) for name in universe}
                    if strategy.uses_forecast
                    else None
                )
                inputs = _inputs(
                    as_of, predictions, held, features, moving=moving,
                    steps={name: "0.005" for name in [*names, REST]},
                )
                decision = strategy.decide(inputs)
                assert strategy.decide(inputs) == decision
                target = decision.target
                cash = target.cash[Currency.KRW]
                assert cash >= 0
                assert all(weight >= 0 for weight in target.weights.values())
                assert sum(target.weights.values(), cash) == 1
                held_now = {_stock(name): _d(value) / 100 for name, value in held.items()}
                for item, weight in target.weights.items():
                    # 새로 주는 비중은 한도 안이다. 한도를 넘은 것은 들고 있던 것뿐이다.
                    assert weight <= cap or weight <= held_now.get(item, Decimal(0))
                held = _drift(rng, target.weights, cash)
                moving = {
                    item.symbol: mark
                    for item, mark in decision.moving.items()
                    if item.symbol in held
                }


class TestLongSmallestSteps:
    """가장 작은 걸음이 긴 소수(한 주 값 ÷ 몫의 자산)여도 speed < 1에서 합이 정확히 1이다.

    @doc: knowledge/semantic/design/Portfolio.md#4-목표로-조금씩-옮기기
    """

    @pytest.mark.parametrize("seed", range(20))
    def test_sum_stays_one(self, as_of: datetime, seed: int) -> None:
        rng = random.Random(seed)
        names = [f"S{number:02d}" for number in range(25)]
        strategies: list[PortfolioStrategy] = [
            SlowTradeStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H),
            CostAwareTopEqualStrategy(slots=5, horizon_days=H).with_settings({"speed": 0.2}),
            ForecastSizeWeightStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H).with_settings(
                {"speed": 0.2}
            ),
            InverseVolatilityTopStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H).with_settings(
                {"speed": 0.2}
            ),
        ]
        for strategy in strategies:
            held: dict[str, float] = {}
            moving: dict[str, Moving] = {}
            for _ in range(20):
                universe = rng.sample(names, 15)
                features = _volatility({name: rng.uniform(0.005, 0.04) for name in universe})
                predictions = {name: rng.uniform(-0.3, 0.6) for name in universe}
                # 한 주 값 ÷ 자산처럼 28자리까지 가는 걸음(0.5%보다 큰 것도 섞음)
                steps = {
                    name: str(Decimal(rng.randint(1, 9)) / Decimal(rng.choice([7, 13, 17])) / 100)
                    for name in [*names, REST]
                }
                decision = strategy.decide(
                    _inputs(as_of, predictions, held, features, moving=moving, steps=steps)
                )
                target = decision.target
                cash = target.cash[Currency.KRW]
                assert cash >= 0
                assert sum(target.weights.values(), cash) == 1
                held = _drift(rng, target.weights, cash)
                moving = {
                    item.symbol: mark
                    for item, mark in decision.moving.items()
                    if item.symbol in held
                }
