"""예측값이 0보다 크고 높은 종목을 같은 비중으로 사는 정책 테스트.

@doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
"""

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from roboframework.features import RISK_PREMIUM_NAME
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    Forecast,
    ModelKind,
    Observation,
    Prediction,
    TargetWeights,
    TopEqualWeightPolicy,
)


def _stock(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _decide(
    policy: TopEqualWeightPolicy,
    as_of: datetime,
    values: Mapping[int, float],
    confidences: Mapping[int, float] | None = None,
    name: str = RISK_PREMIUM_NAME,
) -> TargetWeights:
    """종목 번호별 예측값으로 결정한다. 통계량에는 예측이 없는 종목 999도 있다."""
    predictions = {
        _stock(number): Prediction(value=value, confidence=(confidences or {}).get(number, 0.5))
        for number, value in values.items()
    }
    observation = Observation(
        as_of=as_of, features={stock: {} for stock in (*predictions, _stock(999))}
    )
    forecast = Forecast(as_of=as_of, prediction_name=name, predictions=predictions)
    return policy.decide(observation, forecast)


class TestTopEqualWeightPolicy:
    """TopEqualWeightPolicy: 예측값이 높은 종목에 같은 비중을 준다.

    @doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
    """

    @pytest.mark.parametrize(
        ("count", "weight", "cash"),
        [
            (1, "1", "0"),
            (3, "0.333333", "0.000001"),
            (7, "0.142857", "0.000001"),
            (20, "0.05", "0"),
        ],
    )
    def test_buys_highest_with_exact_weights(
        self, as_of: datetime, count: int, weight: str, cash: str
    ) -> None:
        values = {number: (number + 1) * 0.001 for number in range(30)}
        result = _decide(TopEqualWeightPolicy(count=count), as_of, values)
        expected = {_stock(number): Decimal(weight) for number in range(30 - count, 30)}
        assert result.weights == expected
        assert result.cash == {Currency.KRW: Decimal(cash)}
        assert sum(result.weights.values()) + sum(result.cash.values()) == 1
        assert result.as_of == as_of

    def test_too_few_predictions_leave_cash(self, as_of: datetime) -> None:
        result = _decide(TopEqualWeightPolicy(), as_of, {1: 0.1, 2: 0.2, 3: 0.3})
        assert result.weights == {_stock(number): Decimal("0.05") for number in (1, 2, 3)}
        assert result.cash == {Currency.KRW: Decimal("0.85")}

    def test_no_prediction_is_all_cash(self, as_of: datetime) -> None:
        result = _decide(TopEqualWeightPolicy(), as_of, {})
        assert result.weights == {}
        assert result.cash == {Currency.KRW: Decimal(1)}

    @pytest.mark.parametrize("order", [(1, 2, 3, 4), (4, 3, 2, 1), (3, 1, 4, 2)])
    def test_ties_follow_symbol(self, as_of: datetime, order: tuple[int, ...]) -> None:
        values = {number: 0.5 if number == 4 else 0.1 for number in order}
        result = _decide(TopEqualWeightPolicy(count=3), as_of, values)
        assert list(result.weights) == [_stock(4), _stock(1), _stock(2)]

    def test_ignores_confidence(self, as_of: datetime) -> None:
        policy = TopEqualWeightPolicy(count=2)
        values = {1: 0.3, 2: 0.2, 3: 0.1}
        assert _decide(policy, as_of, values, {1: 0.0, 2: 0.1, 3: 1.0}) == _decide(
            policy, as_of, values
        )

    def test_buys_only_positive_predictions(self, as_of: datetime) -> None:
        values = {1: 0.2, 2: 0.0, 3: -0.1, 4: 1e-12, 5: -0.0}
        result = _decide(TopEqualWeightPolicy(count=4), as_of, values)
        assert result.weights == {_stock(1): Decimal("0.25"), _stock(4): Decimal("0.25")}
        assert result.cash == {Currency.KRW: Decimal("0.5")}

    def test_no_positive_prediction_is_all_cash(self, as_of: datetime) -> None:
        result = _decide(TopEqualWeightPolicy(count=2), as_of, {1: 0.0, 2: -0.2, 3: -0.1})
        assert result.weights == {}
        assert result.cash == {Currency.KRW: Decimal(1)}

    def test_rejects_other_predictions(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="policy expects forward_risk_premium_20d"):
            _decide(TopEqualWeightPolicy(), as_of, {1: 0.1}, name="forward_excess_return_20d")

    def test_manifest(self) -> None:
        policy = TopEqualWeightPolicy()
        manifest = policy.manifest
        assert policy.count == 20
        assert manifest.kind is ModelKind.POLICY
        assert manifest.prediction_name == RISK_PREMIUM_NAME
        assert manifest.name == "top-20-equal-weight-kr"
        assert TopEqualWeightPolicy(count=7).manifest.name == "top-7-equal-weight-kr"
        assert manifest.features == ()
        assert manifest.training_period is None
        assert manifest.holding_period.maximum == timedelta(days=28)

    def test_rejects_wrong_count(self) -> None:
        for count in (0, -1):
            with pytest.raises(ValueError, match="at least 1"):
                TopEqualWeightPolicy(count=count)
        for wrong in (True, 2.0, "3"):
            with pytest.raises(TypeError):
                TopEqualWeightPolicy(count=wrong)  # type: ignore[arg-type]

    def test_horizon_changes_prediction_name_and_holding(self) -> None:
        manifest = TopEqualWeightPolicy(horizon_days=5).manifest
        assert manifest.prediction_name == "forward_risk_premium_5d"
        assert manifest.holding_period.maximum == timedelta(days=7)
        assert manifest.name == "top-20-equal-weight-5d-kr"
        assert TopEqualWeightPolicy(horizon_days=20).manifest == TopEqualWeightPolicy().manifest
        for wrong in (0, True, 5.0):
            with pytest.raises((TypeError, ValueError), match="horizon_days"):
                TopEqualWeightPolicy(horizon_days=wrong)  # type: ignore[arg-type]
