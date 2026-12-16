"""예측 모델과 매매 정책 추상 클래스의 약속 테스트. 가짜 구현으로 확인한다.

@doc: knowledge/semantic/design/Models.md#5-추상-클래스
"""

import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    Forecast,
    ModelError,
    ModelKind,
    ModelManifest,
    Observation,
    Prediction,
    PredictionModel,
    TargetWeights,
    TradingPolicy,
)


def _default_predictions(observation: Observation) -> Mapping[Instrument, Prediction]:
    return {instrument: Prediction(value=0.1, confidence=0.5) for instrument in observation.features}


class _FakeModel(PredictionModel):
    def __init__(self, manifest: object, behavior: Callable[[Observation], Any]) -> None:
        self._manifest = manifest
        self._behavior = behavior
        self.calls = 0

    @property
    def manifest(self) -> ModelManifest:
        if isinstance(self._manifest, Exception):
            raise self._manifest
        return self._manifest  # type: ignore[return-value]

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        self.calls += 1
        return self._behavior(observation)


class _FakePolicy(TradingPolicy):
    def __init__(self, manifest: object, behavior: Callable[[Observation, Forecast], Any]) -> None:
        self._manifest = manifest
        self._behavior = behavior
        self.calls = 0

    @property
    def manifest(self) -> ModelManifest:
        return self._manifest  # type: ignore[return-value]

    def _decide(
        self, observation: Observation, forecast: Forecast
    ) -> Mapping[Instrument | Currency, Decimal]:
        self.calls += 1
        return self._behavior(observation, forecast)


def _raise(error: Exception) -> Callable[..., Any]:
    def behavior(*_: object) -> Any:
        raise error

    return behavior


@pytest.fixture
def observation(as_of: datetime, kr_stock: Instrument, kr_etf: Instrument) -> Observation:
    """설명서가 요구하는 통계량과 그 밖의 통계량을 가진 국내 종목 둘의 통계량 묶음.

    @doc: knowledge/semantic/design/Models.md#52-입력-검사
    """
    features = {"return_20d": 0.02, "volume_ratio_5d": 1.1, "extra": 3.0}
    return Observation(as_of=as_of, features={kr_stock: features, kr_etf: features})


@pytest.fixture
def policy_manifest(make_manifest: Callable[..., ModelManifest]) -> ModelManifest:
    """통계량 없이 예측만 보는 매매 정책의 설명서.

    @doc: knowledge/semantic/design/Models.md#54-tradingpolicy
    """
    return make_manifest(name="top-k", kind=ModelKind.POLICY, features=(), data=())


class TestAbstract:
    """두 추상 클래스는 직접 만들 수 없다.

    @doc: knowledge/semantic/design/Models.md#5-추상-클래스
    """

    def test_cannot_instantiate(self) -> None:
        with pytest.raises(TypeError):
            PredictionModel()  # type: ignore[abstract]
        with pytest.raises(TypeError):
            TradingPolicy()  # type: ignore[abstract]


class TestPredict:
    """PredictionModel.predict: 설명서와 통계량을 검사하고 결과를 Forecast로 묶는다.

    @doc: knowledge/semantic/design/Models.md#53-predictionmodel
    @doc: knowledge/semantic/design/Models.md#52-입력-검사
    """

    def test_wraps_result_in_forecast(
        self, make_manifest: Callable[..., ModelManifest], observation: Observation
    ) -> None:
        model = _FakeModel(make_manifest(), _default_predictions)
        forecast = model.predict(observation)
        assert forecast.as_of == observation.as_of
        assert forecast.prediction_name == "forward_return_5d"
        assert set(forecast.predictions) == set(observation.features)

    def test_allows_subset_of_instruments(
        self,
        make_manifest: Callable[..., ModelManifest],
        observation: Observation,
        kr_stock: Instrument,
    ) -> None:
        model = _FakeModel(
            make_manifest(), lambda _: {kr_stock: Prediction(value=1.0, confidence=1.0)}
        )
        assert list(model.predict(observation).predictions) == [kr_stock]

    @pytest.mark.parametrize(
        "manifest",
        ["not a manifest", RuntimeError("broken manifest")],
    )
    def test_rejects_broken_manifest(self, manifest: object, observation: Observation) -> None:
        model = _FakeModel(manifest, _default_predictions)
        with pytest.raises(ModelError):
            model.predict(observation)
        assert model.calls == 0

    def test_rejects_policy_manifest(
        self, policy_manifest: ModelManifest, observation: Observation
    ) -> None:
        with pytest.raises(ModelError, match="kind"):
            _FakeModel(policy_manifest, _default_predictions).predict(observation)

    def test_rejects_non_observation(self, make_manifest: Callable[..., ModelManifest]) -> None:
        model = _FakeModel(make_manifest(), _default_predictions)
        with pytest.raises(TypeError, match="Observation"):
            model.predict({"a": 1})  # type: ignore[arg-type]
        assert model.calls == 0

    def test_rejects_market_not_targeted(
        self,
        make_manifest: Callable[..., ModelManifest],
        as_of: datetime,
        us_stock: Instrument,
    ) -> None:
        observation = Observation(
            as_of=as_of, features={us_stock: {"return_20d": 0.0, "volume_ratio_5d": 0.0}}
        )
        model = _FakeModel(make_manifest(), _default_predictions)
        with pytest.raises(ValueError, match="market"):
            model.predict(observation)
        assert model.calls == 0

    def test_rejects_asset_class_not_targeted(
        self, make_manifest: Callable[..., ModelManifest], observation: Observation
    ) -> None:
        model = _FakeModel(
            make_manifest(asset_classes={AssetClass.STOCK}, markets={Market.KR}),
            _default_predictions,
        )
        with pytest.raises(ValueError, match="asset class"):
            model.predict(observation)

    def test_rejects_missing_feature(
        self, make_manifest: Callable[..., ModelManifest], as_of: datetime, kr_stock: Instrument
    ) -> None:
        observation = Observation(as_of=as_of, features={kr_stock: {"return_20d": 0.0}})
        with pytest.raises(ValueError, match="volume_ratio_5d"):
            _FakeModel(make_manifest(), _default_predictions).predict(observation)

    @pytest.mark.parametrize(
        "result",
        [
            [Prediction(value=0, confidence=0)],
            {"005930": Prediction(value=0, confidence=0)},
        ],
    )
    def test_rejects_malformed_result(
        self,
        make_manifest: Callable[..., ModelManifest],
        observation: Observation,
        result: object,
    ) -> None:
        with pytest.raises(ModelError):
            _FakeModel(make_manifest(), lambda _: result).predict(observation)

    def test_rejects_non_prediction_value(
        self,
        make_manifest: Callable[..., ModelManifest],
        observation: Observation,
        kr_stock: Instrument,
    ) -> None:
        with pytest.raises(ModelError, match="Prediction"):
            _FakeModel(make_manifest(), lambda _: {kr_stock: 0.1}).predict(observation)

    def test_rejects_unknown_instrument(
        self,
        make_manifest: Callable[..., ModelManifest],
        observation: Observation,
        us_stock: Instrument,
    ) -> None:
        result = {us_stock: Prediction(value=0, confidence=0)}
        with pytest.raises(ModelError, match="not in the observation"):
            _FakeModel(make_manifest(), lambda _: result).predict(observation)

    def test_wraps_implementation_error(
        self, make_manifest: Callable[..., ModelManifest], observation: Observation
    ) -> None:
        original = ZeroDivisionError("boom")
        with pytest.raises(ModelError) as caught:
            _FakeModel(make_manifest(), _raise(original)).predict(observation)
        assert caught.value.__cause__ is original

    def test_keeps_model_error(
        self, make_manifest: Callable[..., ModelManifest], observation: Observation
    ) -> None:
        original = ModelError("own failure")
        with pytest.raises(ModelError) as caught:
            _FakeModel(make_manifest(), _raise(original)).predict(observation)
        assert caught.value is original


class TestDecide:
    """TradingPolicy.decide: 설명서, 통계량, 예측을 검사하고 결과를 TargetWeights로 묶는다.

    @doc: knowledge/semantic/design/Models.md#54-tradingpolicy
    @doc: knowledge/semantic/design/Models.md#52-입력-검사
    """

    @pytest.fixture
    def forecast(self, observation: Observation, kr_stock: Instrument) -> Forecast:
        return Forecast(
            as_of=observation.as_of,
            prediction_name="forward_return_5d",
            predictions={kr_stock: Prediction(value=0.03, confidence=0.8)},
        )

    def test_wraps_result_in_target_weights(
        self,
        policy_manifest: ModelManifest,
        observation: Observation,
        forecast: Forecast,
        kr_stock: Instrument,
    ) -> None:
        policy = _FakePolicy(
            policy_manifest,
            lambda o, f: {
                kr_stock: Decimal("0.5"),
                Currency.KRW: Decimal("0.3"),
                Currency.USD: Decimal("0.2"),
            },
        )
        target = policy.decide(observation, forecast)
        assert isinstance(target, TargetWeights)
        assert target.as_of == observation.as_of
        assert target.weights == {kr_stock: Decimal("0.5")}
        assert target.cash == {Currency.KRW: Decimal("0.3"), Currency.USD: Decimal("0.2")}

    def test_accepts_all_cash(
        self, policy_manifest: ModelManifest, observation: Observation, forecast: Forecast
    ) -> None:
        policy = _FakePolicy(policy_manifest, lambda o, f: {Currency.KRW: Decimal(1)})
        target = policy.decide(observation, forecast)
        assert len(target.weights) == 0
        assert target.cash == {Currency.KRW: Decimal(1)}

    def test_rejects_prediction_manifest(
        self,
        make_manifest: Callable[..., ModelManifest],
        observation: Observation,
        forecast: Forecast,
    ) -> None:
        policy = _FakePolicy(make_manifest(), lambda o, f: {})
        with pytest.raises(ModelError, match="kind"):
            policy.decide(observation, forecast)
        assert policy.calls == 0

    def test_rejects_non_forecast(
        self, policy_manifest: ModelManifest, observation: Observation
    ) -> None:
        policy = _FakePolicy(policy_manifest, lambda o, f: {})
        with pytest.raises(TypeError, match="Forecast"):
            policy.decide(observation, {})  # type: ignore[arg-type]
        assert policy.calls == 0

    def test_rejects_mismatched_forecast(
        self,
        policy_manifest: ModelManifest,
        observation: Observation,
        forecast: Forecast,
        us_stock: Instrument,
    ) -> None:
        policy = _FakePolicy(policy_manifest, lambda o, f: {})
        later = Forecast(
            as_of=observation.as_of + timedelta(minutes=1),
            prediction_name=forecast.prediction_name,
            predictions={},
        )
        other_target = Forecast(as_of=observation.as_of, prediction_name="volatility_5d", predictions={})
        foreign = Forecast(
            as_of=observation.as_of,
            prediction_name=forecast.prediction_name,
            predictions={us_stock: Prediction(value=0, confidence=0)},
        )
        for bad, message in ((later, "as_of"), (other_target, "expects"), (foreign, "not in")):
            with pytest.raises(ValueError, match=message):
                policy.decide(observation, bad)
        assert policy.calls == 0

    def test_checks_observation(
        self,
        policy_manifest: ModelManifest,
        as_of: datetime,
        us_stock: Instrument,
    ) -> None:
        observation = Observation(as_of=as_of, features={us_stock: {}})
        forecast = Forecast(as_of=as_of, prediction_name="forward_return_5d", predictions={})
        with pytest.raises(ValueError, match="market"):
            _FakePolicy(policy_manifest, lambda o, f: {}).decide(observation, forecast)

    @pytest.mark.parametrize(
        "make_result",
        [
            lambda stock, other: [Decimal("0.1")],
            lambda stock, other: {stock: 0.5, Currency.KRW: Decimal("0.5")},
            lambda stock, other: {stock: Decimal("1.7"), other: Decimal("-0.7")},
            lambda stock, other: {stock: Decimal("0.7"), other: Decimal("0.7")},
            lambda stock, other: {stock: Decimal("0.5")},
            lambda stock, other: {
                stock: Decimal("0.5"),
                Currency.KRW: Decimal("-0.5"),
                Currency.USD: Decimal(1),
            },
            lambda stock, other: {},
            lambda stock, other: {stock: Decimal("0.5"), "KRW": Decimal("0.5")},
        ],
    )
    def test_rejects_invalid_weights(
        self,
        policy_manifest: ModelManifest,
        observation: Observation,
        forecast: Forecast,
        kr_stock: Instrument,
        kr_etf: Instrument,
        make_result: Callable[[Instrument, Instrument], object],
    ) -> None:
        result = make_result(kr_stock, kr_etf)
        with pytest.raises(ModelError):
            _FakePolicy(policy_manifest, lambda o, f: result).decide(observation, forecast)

    def test_rejects_unknown_instrument(
        self,
        policy_manifest: ModelManifest,
        observation: Observation,
        forecast: Forecast,
        us_stock: Instrument,
    ) -> None:
        policy = _FakePolicy(policy_manifest, lambda o, f: {us_stock: Decimal(1)})
        with pytest.raises(ModelError, match="not in the observation"):
            policy.decide(observation, forecast)

    def test_wraps_implementation_error(
        self, policy_manifest: ModelManifest, observation: Observation, forecast: Forecast
    ) -> None:
        original = KeyError("missing")
        with pytest.raises(ModelError) as caught:
            _FakePolicy(policy_manifest, _raise(original)).decide(observation, forecast)
        assert caught.value.__cause__ is original


class TestIsolation:
    """모델 패키지는 증권사와 LLM 패키지를 가져오지 않는다.

    @doc: knowledge/semantic/design/Models.md#1-원칙
    """

    def test_does_not_import_broker_or_llm(self) -> None:
        code = (
            "import sys, roboframework.models\n"
            "assert 'roboframework.models' in sys.modules\n"
            "bad = [m for m in sys.modules if m.split('.')[:2] in "
            "(['roboframework', 'broker'], ['roboframework', 'llm'])]\n"
            "print(bad)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert result.stdout.strip() == "[]"
