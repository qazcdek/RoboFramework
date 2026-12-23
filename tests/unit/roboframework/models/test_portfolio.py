"""포트폴리오 전략의 값, 추상 클래스, 비용 기준, 하이퍼파라미터, 기본 제공 전략 테스트.

@doc: knowledge/semantic/design/Portfolio.md#2-전략이-받는-것과-내는-것
@doc: knowledge/semantic/design/Portfolio.md#3-비용을-넘는-매매만-하는-규칙
@doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
@doc: knowledge/semantic/design/Portfolio.md#5-전략-후보-넷
"""

import random
from collections.abc import Mapping
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

import pytest

from roboframework.features import VOLATILITY_FEATURE, risk_premium_name
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    PORTFOLIO_RULES_VERSION,
    ChoiceHyperparameter,
    CostAwareTopEqualStrategy,
    DecisionReason,
    Forecast,
    ForecastErrors,
    ForecastSizeWeightStrategy,
    HeldWeights,
    LowVolatilityStrategy,
    MarketWideStrategy,
    ModelError,
    Moving,
    Observation,
    PortfolioDecision,
    PortfolioInputs,
    PortfolioStrategy,
    Prediction,
    RangeHyperparameter,
    TargetWeights,
    TopEqualWeightPolicy,
    TradeCosts,
    TradingPolicyStrategy,
    capped_shares,
    market_relative,
)

H = 5
COSTS = TradeCosts(buy=0.00015, sell=0.00215)
ZERO_COSTS = TradeCosts(buy=0.0, sell=0.0)
REST = "REST"


def _stock(name: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=name, asset_class=AssetClass.STOCK)


def _d(value: str | int | float) -> Decimal:
    return Decimal(str(value))


def _holdings(percent: Mapping[str, float]) -> HeldWeights:
    weights = {_stock(name): _d(value) / 100 for name, value in percent.items()}
    return HeldWeights(weights=weights, cash=1 - sum(weights.values(), Decimal(0)))


def _inputs(
    as_of: datetime,
    predictions: Mapping[str, float] | None,
    held: Mapping[str, float],
    *,
    costs: TradeCosts = COSTS,
    calibrated: bool = True,
    moving: Mapping[str, Moving] | None = None,
    volatility: Mapping[str, float] | None = None,
    universe: tuple[str, ...] = (),
    order_scores: Mapping[str, float] | None = None,
    steps: Mapping[str, str] | None = None,
    rest: bool | None = None,
) -> PortfolioInputs:
    """예측(%)과 보유(%)로 입력을 만든다.

    통계량에는 예측, universe, 변동성의 종목이 든다. universe를 주지 않으면 보유한 종목도 든다.
    rest(크기를 맞춘 예측이면 기본 참)면 표에 없는 나머지 종목군을 대신하는 종목 REST를 더해, 그날
    예측의 평균을 0으로 맞춘다. 그러면 준 예측이 그대로 종목의 몫(3.5)이다.
    """
    if rest is None:
        rest = calibrated
    if rest and predictions:
        predictions = {**predictions, REST: -sum(predictions.values())}
        if volatility:
            volatility = {**volatility, REST: 0.01}
    names = {*(predictions or {}), *universe, *(volatility or {}), *(() if universe else held)}
    features = {
        _stock(name): ({VOLATILITY_FEATURE: volatility[name]} if volatility else {})
        for name in names
    }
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
    return PortfolioInputs(
        observation=Observation(as_of=as_of, features=features),
        forecast=forecast,
        is_calibrated=calibrated,
        holdings=_holdings(held),
        costs=costs,
        horizon_days=H,
        order_scores=(
            {_stock(name): score for name, score in order_scores.items()} if order_scores else None
        ),
        moving={_stock(name): mark for name, mark in (moving or {}).items()},
        smallest_steps={_stock(name): _d(step) for name, step in (steps or {}).items()},
    )


def _percent(decision: PortfolioDecision) -> dict[str, Decimal]:
    result = {item.symbol: weight * 100 for item, weight in decision.target.weights.items()}
    result["cash"] = decision.target.cash[Currency.KRW] * 100
    return result


def _names(items: object) -> set[str]:
    return {item.symbol for item in items}  # type: ignore[attr-defined]


def _top(slots: int = 4) -> CostAwareTopEqualStrategy:
    return CostAwareTopEqualStrategy(slots=slots, horizon_days=H)


class TestValues:
    """입력 값의 검사.

    @doc: knowledge/semantic/design/Portfolio.md#21-받는-것-portfolioinputs
    """

    def test_held_weights_sum_exactly_one(self) -> None:
        with pytest.raises(ValueError, match="exactly 1"):
            HeldWeights(weights={_stock("A"): Decimal("0.5")}, cash=Decimal("0.4"))
        with pytest.raises(TypeError):
            HeldWeights(weights={_stock("A"): 0.5}, cash=Decimal("0.5"))

    def test_trade_costs(self) -> None:
        assert COSTS.round_trip == pytest.approx(0.0023)
        with pytest.raises(ValueError):
            TradeCosts(buy=-0.1, sell=0.0)
        with pytest.raises(TypeError):
            TradeCosts(buy=Decimal("0.1"), sell=0.0)

    def test_forecast_errors_not_negative(self) -> None:
        errors = ForecastErrors(market=0.01, stocks={_stock("A"): 0.002})
        assert errors.stocks[_stock("A")] == 0.002
        with pytest.raises(ValueError):
            ForecastErrors(market=-0.01, stocks={})

    def test_order_scores_must_match_forecast(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="cover exactly"):
            _inputs(as_of, {"A": 0.4, "B": 0.3}, {}, order_scores={"A": 1.0})
        with pytest.raises(ValueError, match="needs a forecast"):
            _inputs(as_of, None, {}, universe=("A",), order_scores={"A": 1.0})

    def test_bad_inputs(self, as_of: datetime) -> None:
        good = _inputs(as_of, {"A": 0.4}, {})
        with pytest.raises(ValueError, match="horizon_days"):
            PortfolioInputs(
                observation=good.observation, forecast=good.forecast, is_calibrated=True,
                holdings=good.holdings, costs=COSTS, horizon_days=0,
            )
        with pytest.raises(TypeError, match="moving values"):
            PortfolioInputs(
                observation=good.observation, forecast=good.forecast, is_calibrated=True,
                holdings=good.holdings, costs=COSTS, horizon_days=H, moving={_stock("A"): "x"},
            )

    def test_decision_kept_must_be_in_target(self, as_of: datetime) -> None:
        target = TargetWeights(as_of=as_of, weights={}, cash={Currency.KRW: Decimal(1)})
        with pytest.raises(ValueError, match="kept"):
            PortfolioDecision(target=target, kept=frozenset({_stock("A")}), moving={}, reasons={})


class TestHyperparameters:
    """하이퍼파라미터를 밝히고 받는 방법.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    def test_declared_shape(self) -> None:
        names = [item.name for item in _top().hyperparameters]
        assert names == [
            "rebalance", "band_upper", "band_lower", "speed", "uncalibrated", "exit_rank_multiple"
        ]
        rebalance = _top().hyperparameters[0]
        assert isinstance(rebalance, ChoiceHyperparameter)
        assert rebalance.options == ("never", "band", "always")
        assert [item.name for item in LowVolatilityStrategy().hyperparameters] == [
            "rebalance", "band_upper", "band_lower", "speed", "exit_rank_multiple"
        ]
        assert [item.name for item in MarketWideStrategy().hyperparameters] == [
            "rebalance", "band_upper", "band_lower", "speed"
        ]

    def test_defaults_and_with_settings(self) -> None:
        strategy = _top()
        assert dict(strategy.settings) == {
            "rebalance": "band", "band_upper": 2.0, "band_lower": 0.5, "speed": 1.0,
            "uncalibrated": "rank_only", "exit_rank_multiple": 2.0,
        }
        changed = strategy.with_settings({"rebalance": "always", "band_upper": 3})
        assert changed.settings["rebalance"] == "always"
        assert changed.settings["band_upper"] == 3.0
        assert strategy.settings["rebalance"] == "band"

    def test_rejects_bad_settings(self) -> None:
        with pytest.raises(ValueError, match="unknown"):
            _top().with_settings({"pace": 0.2})
        with pytest.raises(ValueError, match="one of"):
            _top().with_settings({"rebalance": "sometimes"})
        with pytest.raises(ValueError, match=r"\[1.25, 4.0\]"):
            _top().with_settings({"band_upper": 5.0})
        with pytest.raises(TypeError):
            _top().with_settings({"band_upper": "2"})

    def test_hyperparameter_types(self) -> None:
        with pytest.raises(ValueError):
            ChoiceHyperparameter(name="x", options=("a",), default="a")
        with pytest.raises(ValueError):
            RangeHyperparameter(name="x", low=1.0, high=1.0, default=1.0)
        with pytest.raises(ValueError):
            RangeHyperparameter(name="x", low=0.0, high=1.0, default=2.0)


class TestHandExamples:
    """3.3의 손으로 따라가는 예를 그대로 확인한다.

    @doc: knowledge/semantic/design/Portfolio.md#33-손으로-따라가는-예
    """

    PREDICTIONS = {"A": 0.40, "B": 0.05, "C": -0.02, "D": 0.35, "E": 0.20, "F": 0.10}

    def test_first_example(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, self.PREDICTIONS, {"A": 25, "B": 25, "C": 25})
        decision = _top().decide(inputs)
        assert _percent(decision) == {"A": 25, "B": 25, "D": 25, "cash": 25}
        assert _names(decision.kept) == {"A", "B"}
        assert {item.symbol: reason for item, reason in decision.reasons.items()} == {
            "A": DecisionReason.KEEP, "B": DecisionReason.KEEP,
            "C": DecisionReason.SELL, "D": DecisionReason.NEW,
        }
        assert {item.symbol: mark for item, mark in decision.moving.items()} == {"C": Moving.SELLING}
        assert _cost(inputs, decision) == pytest.approx(0.000575)

    def test_current_policy_costs_more(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, self.PREDICTIONS, {"A": 25, "B": 25, "C": 25})
        old = TradingPolicyStrategy(TopEqualWeightPolicy(count=4, horizon_days=H)).decide(inputs)
        assert set(old.target.weights) == {_stock(name) for name in "ADEF"}
        assert _cost(inputs, old) == pytest.approx(0.0011875)

    def test_not_enough_money(self, as_of: datetime) -> None:
        predictions = {"A": 0.40, "B": 0.05, "C": -0.02, "D": 0.35, "G": 0.10}
        decision = _top().decide(_inputs(as_of, predictions, {"A": 35, "B": 35, "C": 15, "G": 15}))
        assert _percent(decision) == {"A": 35, "B": 35, "D": 15, "G": 15, "cash": 0}
        assert decision.moving[_stock("D")] is Moving.BUYING

    def test_reduce_and_top_up(self, as_of: datetime) -> None:
        predictions = {"A": 0.40, "B": 0.05, "C": -0.02, "D": 0.35, "G": 0.30}
        decision = _top().decide(_inputs(as_of, predictions, {"A": 55, "B": 35, "C": 5, "G": 5}))
        assert _percent(decision) == {"A": 25, "B": 35, "D": 25, "G": 15, "cash": 0}
        assert decision.reasons[_stock("A")] is DecisionReason.REDUCE
        assert decision.reasons[_stock("G")] is DecisionReason.ADD
        assert decision.moving == {_stock("C"): Moving.SELLING, _stock("G"): Moving.BUYING}

    @pytest.mark.parametrize(("new", "switches"), [(0.30, True), (0.27, False)])
    def test_switch(self, as_of: datetime, new: float, switches: bool) -> None:
        predictions = {"A": 0.40, "B": 0.05, "D": 0.35, "G": 0.10, "X": new}
        decision = _top().decide(_inputs(as_of, predictions, {"A": 25, "B": 25, "D": 25, "G": 25}))
        if switches:
            assert _percent(decision) == {"A": 25, "D": 25, "G": 25, "X": 25, "cash": 0}
            assert decision.reasons[_stock("X")] is DecisionReason.SWITCH
            assert decision.reasons[_stock("B")] is DecisionReason.SELL
        else:
            assert _percent(decision) == {"A": 25, "B": 25, "D": 25, "G": 25, "cash": 0}
            assert decision.reasons == dict.fromkeys(decision.kept, DecisionReason.KEEP)

    @pytest.mark.parametrize(
        ("held", "expected"),
        [
            ({"A": 25, "B": 35, "D": 20, "G": 20}, {"A": 25, "D": 20, "G": 20, "X": 25, "cash": 10}),
            ({"A": 30, "B": 15, "D": 30, "G": 25}, {"A": 30, "D": 30, "G": 25, "X": 15, "cash": 0}),
        ],
    )
    def test_switch_gets_seat_weight(
        self, as_of: datetime, held: dict[str, float], expected: dict[str, float]
    ) -> None:
        predictions = {"A": 0.40, "B": 0.05, "D": 0.35, "G": 0.10, "X": 0.30}
        assert _percent(_top().decide(_inputs(as_of, predictions, held))) == expected


def _cost(inputs: PortfolioInputs, decision: PortfolioDecision) -> float:
    held = inputs.holdings.weights
    cost = 0.0
    for item in set(held) | set(decision.target.weights):
        change = float(decision.target.weights.get(item, Decimal(0)) - held.get(item, Decimal(0)))
        cost += change * inputs.costs.buy if change > 0 else -change * inputs.costs.sell
    return cost


class TestCostRules:
    """3절의 네 가지 기준과 옮기는 중인 종목.

    @doc: knowledge/semantic/design/Portfolio.md#31-네-가지-기준
    """

    def test_zero_costs_first_day_matches_current_policy(self, as_of: datetime) -> None:
        predictions = {f"S{number:02d}": (number - 5) * 0.01 for number in range(30)}
        for slots in (1, 3, 7, 20):
            inputs = _inputs(as_of, predictions, {}, costs=ZERO_COSTS)
            new = _top(slots).decide(inputs).target
            old = TopEqualWeightPolicy(count=slots, horizon_days=H).decide(
                inputs.observation, inputs.forecast  # type: ignore[arg-type]
            )
            assert new == old

    def test_hold_zone(self, as_of: datetime) -> None:
        decision = _top().decide(_inputs(as_of, {"A": 0.10, "B": 0.10}, {"A": 25}))
        assert _percent(decision) == {"A": 25, "cash": 75}
        assert _names(decision.kept) == {"A"}

    def test_held_without_forecast_is_sold(self, as_of: datetime) -> None:
        decision = _top().decide(_inputs(as_of, {"A": 0.40}, {"Z": 25}))
        assert decision.reasons[_stock("Z")] is DecisionReason.SELL
        assert _percent(decision) == {"A": 25, "cash": 75}

    def test_selling_continues_between_zero_and_cost(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, {"B": 0.10}, {"B": 20}, moving={"B": Moving.SELLING})
        decision = _top().decide(inputs)
        assert _percent(decision) == {"cash": 100}
        assert decision.moving == {_stock("B"): Moving.SELLING}

    def test_selling_picked_again_above_target_keeps(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, {"B": 0.30}, {"B": 35}, moving={"B": Moving.SELLING})
        decision = _top().decide(inputs)
        assert _percent(decision) == {"B": 35, "cash": 65}
        assert decision.moving == {}

    def test_buying_pauses_and_resumes(self, as_of: datetime) -> None:
        paused = _top().decide(
            _inputs(as_of, {"D": 0.10}, {"D": 9}, moving={"D": Moving.BUYING})
        )
        assert _percent(paused) == {"D": 9, "cash": 91}
        assert paused.moving == {_stock("D"): Moving.BUYING}
        assert _names(paused.kept) == {"D"}
        resumed = _top().decide(
            _inputs(as_of, {"D": 0.30}, {"D": 9}, moving={"D": Moving.BUYING})
        )
        assert _percent(resumed) == {"D": 25, "cash": 75}
        assert resumed.moving == {}

    def test_smallest_step(self, as_of: datetime) -> None:
        tiny_money = _inputs(as_of, {"A": 0.40, "D": 0.35}, {"A": 99.8}, steps={"D": "0.005"})
        decision = _top().with_settings({"rebalance": "never"}).decide(tiny_money)
        assert _percent(decision) == {"A": Decimal("99.8"), "cash": Decimal("0.2")}
        assert decision.moving == {}
        near = _inputs(
            as_of, {"D": 0.35}, {"D": 24.8}, moving={"D": Moving.BUYING}, steps={"D": "0.005"}
        )
        assert _top().decide(near).moving == {}

    def test_strategy_holds_no_memory(self, as_of: datetime) -> None:
        strategy = _top()
        inputs = _inputs(as_of, TestHandExamples.PREDICTIONS, {"A": 25, "B": 25, "C": 25})
        assert strategy.decide(inputs) == strategy.decide(inputs)


class TestStockShare:
    """3.5: 시장의 몫을 뺀 종목의 몫으로 판단한다(E777).

    @doc: knowledge/semantic/design/Portfolio.md#35-시장의-몫을-뺀-종목의-몫
    """

    # 평균 −0.6%: 종목의 몫은 A +0.5, B 0, C −0.2, D −0.3이다.
    NEGATIVE = {"A": -0.10, "B": -0.60, "C": -0.80, "D": -0.90}

    def test_market_relative(self) -> None:
        a, b = _stock("A"), _stock("B")
        assert market_relative({a: -0.004, b: -0.002}) == pytest.approx({a: -0.001, b: 0.001})
        assert market_relative({}) == {}

    def test_all_negative_still_buys_above_cost(self, as_of: datetime) -> None:
        decision = _top().decide(_inputs(as_of, self.NEGATIVE, {}, rest=False))
        assert _percent(decision) == {"A": 25, "cash": 75}
        assert decision.reasons == {_stock("A"): DecisionReason.NEW}

    def test_hold_and_sell_use_the_stock_share(self, as_of: datetime) -> None:
        # 예측이 모두 음수라 예측의 부호로 보면 모두 팔 것이다. 종목의 몫으로 보면 A와 B를 든다.
        held = {"A": 25, "B": 25}
        predictions = {"A": -0.10, "B": -0.45, "C": -0.50, "D": -0.95}
        decision = _top().decide(_inputs(as_of, predictions, held, rest=False))
        # 평균 −0.5: A +0.4(든다), B +0.05(0과 c 사이라 든다), C 0(사지 않음), D −0.45.
        assert _percent(decision) == {"A": 25, "B": 25, "cash": 50}
        assert _names(decision.kept) == {"A", "B"}
        # NEGATIVE에서 B는 몫이 0이라 판다.
        sold = _top().decide(_inputs(as_of, self.NEGATIVE, {"B": 25}, rest=False))
        assert sold.reasons[_stock("B")] is DecisionReason.SELL

    def test_same_shares_same_decision_whatever_the_market(self, as_of: datetime) -> None:
        """모든 예측에 같은 값을 더해도(시장의 몫만 바뀜) 결정이 같다."""
        base = {"A": 0.40, "B": 0.05, "C": -0.02, "D": 0.35, "E": 0.20, "F": 0.10}
        held = {"A": 25, "B": 25, "C": 25}
        first = _top().decide(_inputs(as_of, base, held))
        for market in (-0.8, 0.5):
            shifted = _inputs(as_of, base, held)
            moved = {
                item: Prediction(value=prediction.value + market / 100, confidence=0.5)
                for item, prediction in shifted.forecast.predictions.items()  # type: ignore[union-attr]
            }
            forecast = Forecast(
                as_of=as_of, prediction_name=risk_premium_name(H), predictions=moved
            )
            inputs = PortfolioInputs(
                observation=shifted.observation, forecast=forecast, is_calibrated=True,
                holdings=shifted.holdings, costs=COSTS, horizon_days=H,
            )
            assert _top().decide(inputs) == first

    def test_size_weights_use_the_stock_share(self, as_of: datetime) -> None:
        strategy = ForecastSizeWeightStrategy(slots=20, cap=Decimal(1), horizon_days=H)
        volatility = {name: 0.01 for name in self.NEGATIVE}
        decision = strategy.decide(_inputs(as_of, self.NEGATIVE, {}, volatility=volatility, rest=False))
        assert _percent(decision) == {"A": 100, "cash": 0}
        # 몫 X +0.6, Y +0.3, Z −0.9(평균 0이 되게)에 1% 하락을 더해도 비율은 몫으로 정한다.
        vol = {"X": (0.0025 / H) ** 0.5, "Y": (0.0009 / H) ** 0.5, "Z": 0.01}
        shifted = {"X": -0.4, "Y": -0.7, "Z": -1.9}
        weights = _percent(strategy.decide(_inputs(as_of, shifted, {}, volatility=vol, rest=False)))
        assert float(weights["X"]) == pytest.approx(41.86, abs=0.01)
        assert float(weights["Y"]) == pytest.approx(58.14, abs=0.01)


class TestRebalance:
    """하이퍼파라미터 rebalance의 선택지마다의 동작.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    PREDICTIONS = {"A": 0.40, "B": 0.30, "G": 0.30, "H": 0.30}

    def _decide(self, as_of: datetime, settings: dict, held: dict[str, float]) -> dict:
        return _percent(_top().with_settings(settings).decide(_inputs(as_of, self.PREDICTIONS, held)))

    def test_never_does_not_reduce(self, as_of: datetime) -> None:
        result = self._decide(as_of, {"rebalance": "never"}, {"A": 55, "B": 25, "G": 15, "H": 5})
        assert result == {"A": 55, "B": 25, "G": 15, "H": 5, "cash": 0}

    def test_never_still_tops_up(self, as_of: datetime) -> None:
        # G는 절반(12.5%)보다 작아 더 산다. 같은 예측이면 종목 코드 순서라 H보다 먼저 산다.
        result = self._decide(as_of, {"rebalance": "never"}, {"A": 55, "B": 25, "G": 10})
        assert result == {"A": 55, "B": 25, "G": 20, "cash": 0}

    def test_band_reduces_above_upper(self, as_of: datetime) -> None:
        result = self._decide(as_of, {"rebalance": "band"}, {"A": 55, "B": 25, "G": 15, "H": 5})
        assert result == {"A": 25, "B": 25, "G": 15, "H": 25, "cash": 10}

    def test_band_multiples_are_settings(self, as_of: datetime) -> None:
        held = {"A": 45, "B": 25, "G": 15, "H": 15}
        assert self._decide(as_of, {}, held) == {**held, "cash": 0}
        tight = self._decide(as_of, {"band_upper": 1.5, "band_lower": 0.7}, held)
        assert tight == {"A": 25, "B": 25, "G": 25, "H": 25, "cash": 0}

    def test_always_matches(self, as_of: datetime) -> None:
        result = self._decide(as_of, {"rebalance": "always"}, {"A": 30, "B": 25, "G": 25, "H": 20})
        assert result == {"A": 25, "B": 25, "G": 25, "H": 25, "cash": 0}

    def test_always_does_not_top_up_below_cost(self, as_of: datetime) -> None:
        strategy = _top().with_settings({"rebalance": "always"})
        inputs = _inputs(as_of, {"A": 0.40, "B": 0.10}, {"A": 30, "B": 20})
        assert _percent(strategy.decide(inputs)) == {"A": 25, "B": 20, "cash": 55}


class TestUncalibrated:
    """하이퍼파라미터 uncalibrated의 선택지마다의 동작(5.5).

    @doc: knowledge/semantic/design/Portfolio.md#55-크기를-맞추지-않은-예측
    """

    PREDICTIONS = {"A": 0.9, "B": 0.8, "C": 0.7, "D": 0.6, "E": 0.5, "F": 0.01, "G": -0.1}

    def test_rank_only_uses_rank_band(self, as_of: datetime) -> None:
        strategy = _top(2)
        held = {"D": 50}
        decision = strategy.decide(_inputs(as_of, self.PREDICTIONS, held, calibrated=False))
        # D는 4위로 2위 안이 아니지만 4위(2 × 2) 안이라 든다. A만 빈자리에 산다.
        assert _percent(decision) == {"A": 50, "D": 50, "cash": 0}
        decision = strategy.decide(
            _inputs(as_of, self.PREDICTIONS, {"E": 50}, calibrated=False)
        )
        assert decision.reasons[_stock("E")] is DecisionReason.SELL

    def test_rank_only_ignores_cost(self, as_of: datetime) -> None:
        decision = _top(2).decide(_inputs(as_of, {"F": 0.01, "G": -0.1}, {}, calibrated=False))
        assert _percent(decision) == {"F": 50, "cash": 50}

    def test_rank_only_uses_the_stock_share(self, as_of: datetime) -> None:
        """맞추지 않은 예측도 부호가 아니라 그날 평균보다 큰지로 본다(3.5)."""
        predictions = {"A": -0.1, "B": -0.2, "C": -0.9}
        decision = _top(2).decide(_inputs(as_of, predictions, {"C": 30}, calibrated=False))
        # 평균 −0.4: A, B는 평균보다 커서 사고, C는 평균보다 작아 판다.
        assert _percent(decision) == {"A": 50, "B": 50, "cash": 0}
        assert decision.reasons[_stock("C")] is DecisionReason.SELL

    def test_rank_only_uses_order_scores(self, as_of: datetime) -> None:
        # C는 값이 A보다 작지만 그날 평균(0.567)보다 커서 고를 수 있고, 합친 순서로는 첫째다.
        scores = {"A": 1.0, "B": 2.0, "C": 3.0}
        inputs = _inputs(
            as_of, {"A": 0.9, "B": 0.1, "C": 0.7}, {}, calibrated=False, order_scores=scores
        )
        assert _names(_top(1).decide(inputs).target.weights) == {"C"}

    def test_exit_rank_multiple(self, as_of: datetime) -> None:
        strategy = _top(2).with_settings({"exit_rank_multiple": 1.0})
        decision = strategy.decide(_inputs(as_of, self.PREDICTIONS, {"C": 50}, calibrated=False))
        assert decision.reasons[_stock("C")] is DecisionReason.SELL

    def test_skip_keeps_holdings(self, as_of: datetime) -> None:
        strategy = _top().with_settings({"uncalibrated": "skip"})
        # G는 예측이 0 이하이고 Z는 종목군에 없지만 팔지 않는다. 비어 있는 자리도 채우지 않는다.
        decision = strategy.decide(
            _inputs(as_of, self.PREDICTIONS, {"A": 25, "G": 30, "Z": 10}, calibrated=False)
        )
        assert _percent(decision) == {"A": 25, "G": 30, "Z": 10, "cash": 35}
        assert _names(decision.kept) == {"A", "G", "Z"}
        assert set(decision.reasons.values()) == {DecisionReason.KEEP}
        assert decision.moving == {}

    def test_skip_without_holdings_stays_cash(self, as_of: datetime) -> None:
        strategy = _top().with_settings({"uncalibrated": "skip"})
        decision = strategy.decide(_inputs(as_of, self.PREDICTIONS, {}, calibrated=False))
        assert _percent(decision) == {"cash": 100}
        assert decision.kept == frozenset()
        assert decision.reasons == {}

    def test_skip_keeps_moving_marks(self, as_of: datetime) -> None:
        strategy = _top().with_settings({"uncalibrated": "skip"})
        inputs = _inputs(
            as_of,
            self.PREDICTIONS,
            {"A": 10, "B": 30},
            calibrated=False,
            moving={"A": Moving.BUYING, "B": Moving.SELLING, "C": Moving.BUYING},
        )
        decision = strategy.decide(inputs)
        assert _percent(decision) == {"A": 10, "B": 30, "cash": 60}
        assert {item.symbol: mark for item, mark in decision.moving.items()} == {
            "A": Moving.BUYING, "B": Moving.SELLING
        }

    def test_calibrated_ignores_setting(self, as_of: datetime) -> None:
        strategy = _top().with_settings({"uncalibrated": "skip"})
        decision = strategy.decide(_inputs(as_of, {"A": 0.4}, {}))
        assert _percent(decision) == {"A": 25, "cash": 75}


class TestRandomDays:
    """무작위 여러 날에서 목표의 합이 늘 1이고 현금이 음수가 아니다.

    @doc: knowledge/semantic/design/Portfolio.md#32-하루의-순서
    """

    @pytest.mark.parametrize("seed", range(6))
    def test_many_days(self, as_of: datetime, seed: int) -> None:
        rng = random.Random(seed)
        names = [f"S{number:02d}" for number in range(25)]
        strategies: list[PortfolioStrategy] = [
            _top(5).with_settings({"rebalance": rng.choice(["never", "band", "always"])}),
            LowVolatilityStrategy(slots=5, horizon_days=H),
            MarketWideStrategy(horizon_days=H).with_settings({"rebalance": "always"}),
            ForecastSizeWeightStrategy(slots=5, cap=Decimal("0.3"), horizon_days=H),
        ]
        for strategy in strategies:
            held: dict[str, float] = {}
            moving: dict[str, Moving] = {}
            for _ in range(30):
                universe = rng.sample(names, 15)
                predictions = {name: rng.uniform(-0.3, 0.6) for name in universe}
                volatility = {name: rng.uniform(0.005, 0.04) for name in universe}
                inputs = _inputs(
                    as_of,
                    predictions if strategy.uses_forecast else None,
                    held,
                    calibrated=True,
                    moving=moving,
                    volatility=volatility,
                    universe=tuple(universe),
                    steps={name: "0.005" for name in names},
                )
                decision = strategy.decide(inputs)
                target = decision.target
                cash = target.cash[Currency.KRW]
                assert cash >= 0
                assert sum(target.weights.values(), cash) == 1
                held = _drift(rng, target)
                moving = {
                    item.symbol: mark
                    for item, mark in decision.moving.items()
                    if item.symbol in held
                }


def _drift(rng: random.Random, target: TargetWeights) -> dict[str, float]:
    """체결 뒤 값이 오르내린 보유(%)를 소수 넷째 자리로 내려 만든다."""
    values = {item.symbol: float(weight) * rng.uniform(0.9, 1.1) for item, weight in target.weights.items()}
    total = sum(values.values()) + float(target.cash[Currency.KRW])
    place = Decimal("0.0001")
    return {
        name: float((_d(value / total * 100)).quantize(place, rounding=ROUND_DOWN))
        for name, value in values.items()
        if value > 0
    }


class TestLowVolatility:
    """저변동성 전략.

    @doc: knowledge/semantic/design/Portfolio.md#52-저변동성
    """

    VOLATILITY = {"A": 0.010, "B": 0.011, "C": 0.012, "D": 0.013, "E": 0.014, "F": 0.020}

    def test_buys_lowest(self, as_of: datetime) -> None:
        strategy = LowVolatilityStrategy(slots=2, horizon_days=H)
        decision = strategy.decide(_inputs(as_of, None, {}, volatility=self.VOLATILITY))
        assert _percent(decision) == {"A": 50, "B": 50, "cash": 0}

    def test_rank_band(self, as_of: datetime) -> None:
        strategy = LowVolatilityStrategy(slots=2, horizon_days=H)
        decision = strategy.decide(
            _inputs(as_of, None, {"D": 50, "E": 50}, volatility=self.VOLATILITY)
        )
        assert _names(decision.kept) == {"D"}
        assert decision.reasons[_stock("E")] is DecisionReason.SELL
        assert _percent(decision) == {"A": 50, "D": 50, "cash": 0}

    def test_rejects_forecast_and_missing_feature(self, as_of: datetime) -> None:
        strategy = LowVolatilityStrategy(slots=2, horizon_days=H)
        with pytest.raises(ValueError, match="does not use"):
            strategy.decide(_inputs(as_of, {"A": 0.1}, {}, volatility={"A": 0.01}))
        with pytest.raises(ValueError, match="missing features"):
            strategy.decide(_inputs(as_of, None, {}, universe=("A",)))


class TestMarketWide:
    """시장 전체 전략. 늘 주식을 담는다(S35).

    @doc: knowledge/semantic/design/Portfolio.md#53-시장-전체
    """

    def test_holds_universe_equally(self, as_of: datetime) -> None:
        decision = MarketWideStrategy(horizon_days=H).decide(
            _inputs(as_of, None, {}, universe=("A", "B", "C"))
        )
        assert _percent(decision) == {
            "A": Decimal("33.3333"), "B": Decimal("33.3333"), "C": Decimal("33.3333"),
            "cash": Decimal("0.0001"),
        }

    def test_sells_leavers_and_buys_entrants(self, as_of: datetime) -> None:
        decision = MarketWideStrategy(horizon_days=H).decide(
            _inputs(as_of, None, {"A": 50, "Z": 50}, universe=("A", "B"))
        )
        assert _percent(decision) == {"A": 50, "B": 50, "cash": 0}
        assert decision.reasons[_stock("Z")] is DecisionReason.SELL


class TestForecastSizeWeight:
    """예측 크기에 따른 비중.

    @doc: knowledge/semantic/design/Portfolio.md#54-예측-크기에-따른-비중
    """

    # 5일 변동성 5%와 3%가 되는 하루 변동성
    VOLATILITY = {"X": (0.0025 / H) ** 0.5, "Y": (0.0009 / H) ** 0.5}

    def test_ratio_before_cap(self, as_of: datetime) -> None:
        strategy = ForecastSizeWeightStrategy(slots=20, cap=Decimal(1), horizon_days=H)
        decision = strategy.decide(
            _inputs(as_of, {"X": 0.6, "Y": 0.3}, {}, volatility=self.VOLATILITY)
        )
        weights = _percent(decision)
        assert float(weights["X"]) == pytest.approx(41.86, abs=0.01)
        assert float(weights["Y"]) == pytest.approx(58.14, abs=0.01)

    def test_cap_leaves_cash(self, as_of: datetime) -> None:
        strategy = ForecastSizeWeightStrategy(horizon_days=H)
        decision = strategy.decide(
            _inputs(as_of, {"X": 0.6, "Y": 0.3}, {}, volatility=self.VOLATILITY)
        )
        assert _percent(decision) == {"X": 10, "Y": 10, "cash": 80}

    def test_rejects_uncalibrated(self, as_of: datetime) -> None:
        strategy = ForecastSizeWeightStrategy(horizon_days=H)
        with pytest.raises(ValueError, match="calibrated"):
            strategy.decide(
                _inputs(as_of, {"X": 0.6}, {}, calibrated=False, volatility={"X": 0.01})
            )

    def test_capped_shares(self) -> None:
        a, b, c = _stock("A"), _stock("B"), _stock("C")
        shares = capped_shares({a: 8.0, b: 1.0, c: 1.0}, 0.5)
        assert shares == pytest.approx({a: 0.5, b: 0.25, c: 0.25})
        assert sum(capped_shares({a: 1.0, b: 1.0}, 0.1).values()) == pytest.approx(0.2)

    def test_bad_cap(self) -> None:
        with pytest.raises(ValueError):
            ForecastSizeWeightStrategy(cap=Decimal(0))
        with pytest.raises(TypeError):
            ForecastSizeWeightStrategy(cap=0.1)  # type: ignore[arg-type]


class TestPublicChecks:
    """공개 메서드의 입력 검사와 결과 검사, 옛 정책을 감싼 전략.

    @doc: knowledge/semantic/design/Portfolio.md#24-공개-메서드와-검사
    """

    def test_needs_forecast(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="needs a forecast"):
            _top().decide(_inputs(as_of, None, {}, universe=("A",)))
        with pytest.raises(TypeError):
            _top().decide("inputs")  # type: ignore[arg-type]

    def test_wrong_prediction_name(self, as_of: datetime) -> None:
        strategy = CostAwareTopEqualStrategy(slots=4, horizon_days=1)
        with pytest.raises(ValueError, match="expects"):
            strategy.decide(_inputs(as_of, {"A": 0.4}, {}))

    def test_bad_result_is_model_error(self, as_of: datetime) -> None:
        class Broken(CostAwareTopEqualStrategy):
            def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
                target = TargetWeights(
                    as_of=inputs.observation.as_of,
                    weights={_stock("A"): Decimal("0.3")},
                    cash={Currency.KRW: Decimal("0.7")},
                )
                return PortfolioDecision(
                    target=target, kept=frozenset({_stock("A")}), moving={}, reasons={}
                )

        with pytest.raises(ModelError, match="kept"):
            Broken(slots=4, horizon_days=H).decide(_inputs(as_of, {"A": 0.4}, {"A": 25}))

    def test_implementation_error_is_model_error(self, as_of: datetime) -> None:
        class Failing(CostAwareTopEqualStrategy):
            def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
                raise RuntimeError("boom")

        with pytest.raises(ModelError, match="boom"):
            Failing(slots=4, horizon_days=H).decide(_inputs(as_of, {"A": 0.4}, {}))

    def test_wrapped_policy(self, as_of: datetime) -> None:
        policy = TopEqualWeightPolicy(count=4, horizon_days=H)
        strategy = TradingPolicyStrategy(policy)
        inputs = _inputs(as_of, TestHandExamples.PREDICTIONS, {"A": 25, "B": 25, "C": 25})
        decision = strategy.decide(inputs)
        assert decision.target == policy.decide(inputs.observation, inputs.forecast)  # type: ignore[arg-type]
        assert decision.kept == frozenset()
        assert decision.moving == {}
        assert {item.symbol: reason for item, reason in decision.reasons.items()} == {
            "A": DecisionReason.KEEP, "B": DecisionReason.SELL, "C": DecisionReason.SELL,
            "D": DecisionReason.NEW, "E": DecisionReason.NEW, "F": DecisionReason.NEW,
        }
        assert strategy.hyperparameters == ()
        assert strategy.manifest is policy.manifest
        with pytest.raises(TypeError):
            TradingPolicyStrategy("policy")  # type: ignore[arg-type]


class TestSpeed:
    """4절의 속도: 목표 비중으로 조금씩 옮기기.

    @doc: knowledge/semantic/design/Portfolio.md#4-목표로-조금씩-옮기기
    """

    STEPS = {name: "0.005" for name in "ABCDGX"}

    def _strategy(self) -> CostAwareTopEqualStrategy:
        return _top().with_settings({"speed": 0.2})

    def test_four_days_example(self, as_of: datetime) -> None:
        # 4.1의 나흘의 예: 자리 4개, 속도 1/5, 가장 작은 걸음 0.5%p.
        held: dict[str, float] = {"A": 25, "B": 25, "C": 25, "G": 25}
        moving: dict[str, Moving] = {}
        days = [(0.05, 0.30), (0.10, 0.30), (0.05, 0.10), (0.05, 0.30)]
        expected = [(20, 5, 0), (16, 9, 0), (Decimal("12.8"), 9, Decimal("3.2")),
                    (Decimal("10.24"), Decimal("12.2"), Decimal("2.56"))]
        for (b, d), (b_weight, d_weight, cash) in zip(days, expected, strict=True):
            predictions = {"A": 0.40, "C": 0.35, "G": 0.30, "B": b, "D": d}
            decision = self._strategy().decide(
                _inputs(as_of, predictions, held, moving=moving, steps=self.STEPS)
            )
            result = _percent(decision)
            assert result.get("B") == b_weight
            assert result.get("D", 0) == d_weight
            assert result["cash"] == cash
            assert result["A"] == result["C"] == result["G"] == 25
            assert decision.moving[_stock("B")] is Moving.SELLING
            assert decision.reasons[_stock("B")] is DecisionReason.SELL
            held = {name: float(value) for name, value in result.items() if name != "cash" and value}
            moving = {item.symbol: mark for item, mark in decision.moving.items()}
        assert moving == {"B": Moving.SELLING, "D": Moving.BUYING}

    def test_smallest_step(self, as_of: datetime) -> None:
        # 20일이면 목표 5%의 한 걸음이 0.25%p라 0.5%p로 올린다.
        strategy = CostAwareTopEqualStrategy(slots=20, horizon_days=H).with_settings({"speed": 0.05})
        decision = strategy.decide(_inputs(as_of, {"A": 0.4}, {}, steps={"A": "0.005"}))
        assert _percent(decision)["A"] == Decimal("0.5")
        near = strategy.decide(
            _inputs(as_of, {"A": 0.4}, {"A": 4.2}, moving={"A": Moving.BUYING},
                    steps={"A": "0.005"})
        )
        # 0.5%p를 옮기면 남을 차이(0.3%p)가 가장 작은 걸음보다 작아 0.8%p를 한 번에 간다.
        assert _percent(near)["A"] == 5
        assert near.moving == {}

    def test_full_speed_is_the_default(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, TestHandExamples.PREDICTIONS, {"A": 25, "B": 25, "C": 25})
        assert _top().decide(inputs) == _top().with_settings({"speed": 1.0}).decide(inputs)

    @pytest.mark.parametrize("seed", range(4))
    def test_moves_finish(self, as_of: datetime, seed: int) -> None:
        """예측이 그대로면 옮기는 일이 끝나 옮기는 중인 종목이 없어진다."""
        rng = random.Random(seed)
        names = [f"S{number:02d}" for number in range(12)]
        predictions = {name: rng.uniform(-0.2, 0.6) for name in names}
        held = {name: 10.0 for name in rng.sample(names, 6)}
        strategy = _top(5).with_settings({"speed": rng.choice([0.05, 0.2, 0.5])})
        moving: dict[str, Moving] = {}
        for _ in range(400):
            decision = strategy.decide(
                _inputs(as_of, predictions, held, moving=moving,
                        steps={name: "0.005" for name in names})
            )
            cash = decision.target.cash[Currency.KRW]
            assert cash >= 0
            assert sum(decision.target.weights.values(), cash) == 1
            result = _percent(decision)
            held = {name: float(value) for name, value in result.items() if name != "cash" and value}
            moving = {
                item.symbol: mark for item, mark in decision.moving.items() if item.symbol in held
            }
            if not moving:
                break
        assert moving == {}



def test_rules_version_is_exported_and_in_the_manifests() -> None:
    """2층 규칙의 판은 2이고, 기본 제공 전략의 설명서 판과 같다.

    @doc: knowledge/semantic/design/Portfolio.md#36-2층-규칙의-판
    """
    import roboframework.models as models

    assert PORTFOLIO_RULES_VERSION == 2
    assert "PORTFOLIO_RULES_VERSION" in models.__all__
    for strategy in (
        _top(), LowVolatilityStrategy(), MarketWideStrategy(), ForecastSizeWeightStrategy()
    ):
        assert strategy.manifest.version == "2.0.0"
