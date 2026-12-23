"""통계량 묶음, 예측, 예측 묶음, 목표 비중 테스트.

@doc: knowledge/semantic/design/Models.md#4-입출력-값
"""

from datetime import datetime
from decimal import Decimal

import pytest

from roboframework.features import FloatSequence
from roboframework.market import Currency, Instrument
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

    def test_value_may_be_many_days(self, as_of: datetime, kr_stock: Instrument) -> None:
        kept = FloatSequence([0.5, 1.0])
        row = {"path_3d": [1, 0.25, 0], "kept_2d": kept, "return_20d": 1}
        values = Observation(as_of=as_of, features={kr_stock: row}).features[kr_stock]
        assert values["path_3d"] == FloatSequence([1.0, 0.25, 0.0])
        assert values["kept_2d"] is kept
        assert values["return_20d"] == 1.0
        for wrong in ("0.1", [], [1.0, float("nan")], [True], [Decimal("1")], [[1.0]]):
            with pytest.raises((TypeError, ValueError)):
                Observation(as_of=as_of, features={kr_stock: {"path": wrong}})  # type: ignore[dict-item]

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
    """TargetWeights: 종목·통화별 현금 Decimal 비중, 매수만(0 이상 1 이하)과 합이 정확히 1.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    def test_stores_read_only_copy(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        weights = {kr_stock: Decimal("0.5"), us_stock: Decimal(0)}
        cash = {Currency.KRW: Decimal("0.3"), Currency.USD: Decimal("0.2")}
        target = TargetWeights(as_of=as_of, weights=weights, cash=cash)
        weights.clear()
        cash.clear()
        assert target.weights == {kr_stock: Decimal("0.5"), us_stock: Decimal(0)}
        assert target.cash == {Currency.KRW: Decimal("0.3"), Currency.USD: Decimal("0.2")}
        with pytest.raises(TypeError):
            target.weights[kr_stock] = Decimal(0)  # type: ignore[index]
        with pytest.raises(TypeError):
            target.cash[Currency.KRW] = Decimal(0)  # type: ignore[index]

    def test_accepts_full_exposure_without_cash(
        self, as_of: datetime, kr_stock: Instrument
    ) -> None:
        target = TargetWeights(as_of=as_of, weights={kr_stock: Decimal(1)}, cash={})
        assert target.weights == {kr_stock: Decimal(1)}
        assert len(target.cash) == 0

    def test_accepts_all_cash(self, as_of: datetime) -> None:
        target = TargetWeights(as_of=as_of, weights={}, cash={Currency.USD: Decimal("1.00")})
        assert len(target.weights) == 0
        assert target.cash == {Currency.USD: Decimal(1)}

    def test_rejects_float(self, as_of: datetime, kr_stock: Instrument) -> None:
        half = Decimal("0.5")
        with pytest.raises(TypeError, match="Decimal"):
            TargetWeights(
                as_of=as_of,
                weights={kr_stock: 0.5},  # type: ignore[dict-item]
                cash={Currency.KRW: half},
            )
        with pytest.raises(TypeError, match="Decimal"):
            TargetWeights(
                as_of=as_of,
                weights={kr_stock: half},
                cash={Currency.KRW: 0.5},  # type: ignore[dict-item]
            )

    @pytest.mark.parametrize(
        "weight", [Decimal("-0.0001"), Decimal("-0.4"), Decimal("1.01"), Decimal("NaN")]
    )
    def test_rejects_weight_out_of_range(
        self, as_of: datetime, kr_stock: Instrument, weight: Decimal
    ) -> None:
        with pytest.raises(ValueError):
            TargetWeights(as_of=as_of, weights={kr_stock: weight}, cash={})

    def test_rejects_negative_even_when_sum_is_one(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        with pytest.raises(ValueError, match=r"\[0, 1\]"):
            TargetWeights(
                as_of=as_of,
                weights={kr_stock: Decimal("1.4"), us_stock: Decimal("-0.4")},
                cash={},
            )
        with pytest.raises(ValueError, match=r"cash weight of KRW must be in \[0, 1\]"):
            TargetWeights(
                as_of=as_of,
                weights={kr_stock: Decimal(1)},
                cash={Currency.KRW: Decimal("-0.5"), Currency.USD: Decimal("0.5")},
            )

    @pytest.mark.parametrize(
        ("weight", "cash"),
        [
            (Decimal("0.6"), Decimal("0.4001")),
            (Decimal("0.6"), Decimal("0.3999")),
            (Decimal("0.6"), None),
        ],
    )
    def test_rejects_sum_other_than_one(
        self, as_of: datetime, kr_stock: Instrument, weight: Decimal, cash: Decimal | None
    ) -> None:
        cash_weights = {} if cash is None else {Currency.KRW: cash}
        with pytest.raises(ValueError, match="exactly 1"):
            TargetWeights(as_of=as_of, weights={kr_stock: weight}, cash=cash_weights)

    def test_rejects_empty(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="exactly 1"):
            TargetWeights(as_of=as_of, weights={}, cash={})

    def test_rejects_non_instrument_key(self, as_of: datetime) -> None:
        with pytest.raises(TypeError, match="Instrument"):
            TargetWeights(as_of=as_of, weights={"AAPL": Decimal(1)}, cash={})  # type: ignore[dict-item]

    def test_rejects_non_currency_cash_key(self, as_of: datetime) -> None:
        with pytest.raises(TypeError, match="Currency"):
            TargetWeights(as_of=as_of, weights={}, cash={"KRW": Decimal(1)})  # type: ignore[dict-item]

    def test_accepts_six_place_weights_only_when_sum_is_exactly_one(
        self, as_of: datetime, kr_stock: Instrument, us_stock: Instrument
    ) -> None:
        # decide가 설계 1.1대로 바꾼 것 같은 여섯째 자리 값들. 변환 자체는 test_base가 본다.
        weights = {kr_stock: Decimal("0.333333"), us_stock: Decimal("0.333333")}
        cash = {Currency.KRW: Decimal("0.333334"), Currency.USD: Decimal("0.000000")}
        target = TargetWeights(as_of=as_of, weights=weights, cash=cash)
        assert target.weights == weights
        assert target.cash == cash
        short = {**cash, Currency.KRW: Decimal("0.333333")}
        with pytest.raises(ValueError, match="exactly 1"):
            TargetWeights(as_of=as_of, weights=weights, cash=short)
        over = {**cash, Currency.USD: Decimal("0.000001")}
        with pytest.raises(ValueError, match="exactly 1"):
            TargetWeights(as_of=as_of, weights=weights, cash=over)
