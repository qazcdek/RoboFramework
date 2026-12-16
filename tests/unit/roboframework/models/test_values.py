"""통계량 묶음, 예측, 예측 묶음, 목표 비중 테스트.

@doc: knowledge/semantic/design/Models.md#4-입출력-값
"""

from datetime import datetime
from decimal import Decimal

import pytest

from roboframework.market import Instrument
from roboframework.models import Forecast, Observation, Prediction, TargetWeights


class TestObservation:
    """Observation: 종목별 통계량을 검사해 읽기 전용으로 담는다.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    def test_stores_read_only_copy_as_float(self, as_of: datetime, kr_stock: Instrument) -> None:
        row = {"return_20d": 1, "volume_ratio_5d": 0.5}
        source = {kr_stock: row}
        observation = Observation(as_of=as_of, features=source)
        row["return_20d"] = 99
        source.clear()
        assert observation.features[kr_stock] == {"return_20d": 1.0, "volume_ratio_5d": 0.5}
        assert isinstance(observation.features[kr_stock]["return_20d"], float)
        with pytest.raises(TypeError):
            observation.features[kr_stock]["return_20d"] = 2.0  # type: ignore[index]

    def test_instruments_may_have_different_features(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        observation = Observation(as_of=as_of, features={kr_stock: {"a": 1.0}, us_stock: {}})
        assert set(observation.features) == {kr_stock, us_stock}

    def test_rejects_naive_as_of(self, kr_stock: Instrument) -> None:
        with pytest.raises(ValueError, match="time zone"):
            Observation(as_of=datetime(2025, 1, 1), features={kr_stock: {"a": 1.0}})

    def test_rejects_empty(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="at least one"):
            Observation(as_of=as_of, features={})

    @pytest.mark.parametrize(
        "features",
        [
            [("x", {"a": 1.0})],
            {"005930": {"a": 1.0}},
        ],
    )
    def test_rejects_bad_structure(self, as_of: datetime, features: object) -> None:
        with pytest.raises(TypeError):
            Observation(as_of=as_of, features=features)  # type: ignore[arg-type]

    def test_rejects_non_mapping_row(self, as_of: datetime, kr_stock: Instrument) -> None:
        with pytest.raises(TypeError, match="mapping"):
            Observation(as_of=as_of, features={kr_stock: [1.0]})  # type: ignore[dict-item]

    @pytest.mark.parametrize(
        ("row", "error"),
        [
            ({"Bad": 1.0}, ValueError),
            ({"a": float("nan")}, ValueError),
            ({"a": Decimal("1")}, TypeError),
            ({"a": True}, TypeError),
        ],
    )
    def test_rejects_bad_feature(
        self, as_of: datetime, kr_stock: Instrument, row: dict, error: type[Exception]
    ) -> None:
        with pytest.raises(error):
            Observation(as_of=as_of, features={kr_stock: row})


class TestPrediction:
    """Prediction: 예측값과 0~1의 확신도.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    @pytest.mark.parametrize("confidence", [0, 0.3, 1])
    def test_accepts_confidence_in_range(self, confidence: float) -> None:
        prediction = Prediction(value=-2, confidence=confidence)
        assert prediction.value == -2.0
        assert isinstance(prediction.value, float)
        assert prediction.confidence == float(confidence)

    @pytest.mark.parametrize("confidence", [-0.01, 1.01])
    def test_rejects_confidence_out_of_range(self, confidence: float) -> None:
        with pytest.raises(ValueError, match="confidence"):
            Prediction(value=0.1, confidence=confidence)

    @pytest.mark.parametrize(
        ("value", "error"), [(float("inf"), ValueError), ("0.1", TypeError), (False, TypeError)]
    )
    def test_rejects_bad_value(self, value: object, error: type[Exception]) -> None:
        with pytest.raises(error):
            Prediction(value=value, confidence=0.5)  # type: ignore[arg-type]


class TestForecast:
    """Forecast: 시각, 예측 대상 이름, 종목별 예측.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    def test_stores_read_only_copy(self, as_of: datetime, kr_stock: Instrument) -> None:
        source = {kr_stock: Prediction(value=0.1, confidence=0.5)}
        forecast = Forecast(as_of=as_of, prediction_name="forward_return_5d", predictions=source)
        source.clear()
        assert forecast.predictions[kr_stock].value == 0.1
        with pytest.raises(TypeError):
            forecast.predictions[kr_stock] = Prediction(value=0, confidence=0)  # type: ignore[index]

    def test_may_be_empty(self, as_of: datetime) -> None:
        forecast = Forecast(as_of=as_of, prediction_name="p", predictions={})
        assert len(forecast.predictions) == 0

    def test_rejects_non_prediction(self, as_of: datetime, kr_stock: Instrument) -> None:
        with pytest.raises(TypeError, match="Prediction"):
            Forecast(as_of=as_of, prediction_name="p", predictions={kr_stock: 0.1})  # type: ignore[dict-item]

    def test_rejects_non_instrument_key(self, as_of: datetime) -> None:
        with pytest.raises(TypeError, match="Instrument"):
            Forecast(
                as_of=as_of,
                prediction_name="p",
                predictions={"AAPL": Prediction(value=0, confidence=0)},  # type: ignore[dict-item]
            )

    def test_rejects_bad_name_and_naive_time(self, as_of: datetime) -> None:
        with pytest.raises(ValueError):
            Forecast(as_of=as_of, prediction_name="Return", predictions={})
        with pytest.raises(ValueError):
            Forecast(as_of=datetime(2025, 1, 1), prediction_name="p", predictions={})


class TestTargetWeights:
    """TargetWeights: Decimal 비중, 범위와 절댓값 합 검사.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    def test_accepts_long_short_and_full_exposure(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        source = {kr_stock: Decimal("0.6"), us_stock: Decimal("-0.4")}
        target = TargetWeights(as_of=as_of, weights=source)
        source.clear()
        assert target.weights == {kr_stock: Decimal("0.6"), us_stock: Decimal("-0.4")}
        with pytest.raises(TypeError):
            target.weights[kr_stock] = Decimal(0)  # type: ignore[index]

    def test_may_be_empty(self, as_of: datetime) -> None:
        assert len(TargetWeights(as_of=as_of, weights={}).weights) == 0

    def test_rejects_float(self, as_of: datetime, kr_stock: Instrument) -> None:
        with pytest.raises(TypeError, match="Decimal"):
            TargetWeights(as_of=as_of, weights={kr_stock: 0.5})  # type: ignore[dict-item]

    @pytest.mark.parametrize("weight", [Decimal("1.01"), Decimal("-1.5"), Decimal("NaN")])
    def test_rejects_weight_out_of_range(
        self, as_of: datetime, kr_stock: Instrument, weight: Decimal
    ) -> None:
        with pytest.raises(ValueError):
            TargetWeights(as_of=as_of, weights={kr_stock: weight})

    def test_rejects_gross_over_one(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        with pytest.raises(ValueError, match="absolute"):
            TargetWeights(
                as_of=as_of, weights={kr_stock: Decimal("0.6"), us_stock: Decimal("-0.5")}
            )

    def test_rejects_non_instrument_key(self, as_of: datetime) -> None:
        with pytest.raises(TypeError, match="Instrument"):
            TargetWeights(as_of=as_of, weights={"AAPL": Decimal("0.1")})  # type: ignore[dict-item]
