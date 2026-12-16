"""예측 모델과 매매 정책의 추상 클래스.

@doc: knowledge/semantic/design/Models.md#5-추상-클래스
"""

import abc
import math
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from roboframework.market import Currency, Instrument

from ._checks import require_real
from .manifest import ModelKind, ModelManifest
from .values import Forecast, Observation, Prediction, TargetWeights

# 정책이 낸 float 비중을 Decimal로 바꾸는 규칙(설계 1.1). 모든 정책에 같게 적용한다.
_WEIGHT_TOLERANCE = 1e-6
_WEIGHT_PLACES = 6  # 소수 여섯째 자리(0.000001)에서 내린다.
_WEIGHT_UNITS = 10**_WEIGHT_PLACES


class ModelError(Exception):
    """모델 구현의 실패나 약속 위반.

    @doc: knowledge/semantic/design/Models.md#51-modelerror
    """


def _call_implementation(function: Callable[..., Any], *args: object) -> Any:
    # 모델 코드는 사용자나 에이전트가 만든 것일 수 있어, 부르는 쪽이 예외 하나로 실패를 다루게 한다.
    try:
        return function(*args)
    except ModelError:
        raise
    except Exception as error:
        raise ModelError(f"model implementation failed: {error!r}") from error


def _checked_manifest(model: object, kind: ModelKind) -> ModelManifest:
    manifest = _call_implementation(lambda: model.manifest)
    if not isinstance(manifest, ModelManifest):
        raise ModelError(f"manifest must be ModelManifest, got {type(manifest).__name__}")
    if manifest.kind is not kind:
        raise ModelError(f"manifest kind must be {kind}, got {manifest.kind}")
    return manifest


def _check_observation(manifest: ModelManifest, observation: object) -> Observation:
    if not isinstance(observation, Observation):
        raise TypeError(f"observation must be Observation, got {type(observation).__name__}")
    for instrument, values in observation.features.items():
        if instrument.market not in manifest.markets:
            raise ValueError(f"{instrument.symbol}: market {instrument.market} is not a target")
        if instrument.asset_class not in manifest.asset_classes:
            raise ValueError(
                f"{instrument.symbol}: asset class {instrument.asset_class} is not a target"
            )
        missing = [feature for feature in manifest.features if feature not in values]
        if missing:
            raise ValueError(f"{instrument.symbol}: missing features {missing}")
    return observation


def _checked_result(
    result: object, observation: Observation, *, allow_cash: bool = False
) -> Mapping[Any, Any]:
    if not isinstance(result, Mapping):
        raise ModelError(f"result must be a mapping, got {type(result).__name__}")
    for key in result:
        if allow_cash and isinstance(key, Currency):
            continue
        if not isinstance(key, Instrument) or key not in observation.features:
            raise ModelError(f"result has an instrument not in the observation: {key!r}")
    return result


class PredictionModel(abc.ABC):
    """통계량을 받아 종목별 예측값과 확신도를 내는 예측 모델.

    @doc: knowledge/semantic/design/Models.md#53-predictionmodel
    """

    @property
    @abc.abstractmethod
    def manifest(self) -> ModelManifest:
        """이 모델의 설명서."""

    def predict(self, observation: Observation) -> Forecast:
        """통계량으로 예측한다. 입력과 결과를 검사한다."""
        manifest = _checked_manifest(self, ModelKind.PREDICTION)
        _check_observation(manifest, observation)
        result = _checked_result(_call_implementation(self._predict, observation), observation)
        if not all(isinstance(prediction, Prediction) for prediction in result.values()):
            raise ModelError("result values must be Prediction")
        return Forecast(
            as_of=observation.as_of,
            prediction_name=manifest.prediction_name,
            predictions=result,
        )

    @abc.abstractmethod
    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        """구현이 채운다. 종목별 예측을 돌려준다."""


class TradingPolicy(abc.ABC):
    """통계량과 예측을 받아 종목별 목표 비중을 내는 매매 정책.

    @doc: knowledge/semantic/design/Models.md#54-tradingpolicy
    """

    @property
    @abc.abstractmethod
    def manifest(self) -> ModelManifest:
        """이 정책의 설명서."""

    def decide(self, observation: Observation, forecast: Forecast) -> TargetWeights:
        """통계량과 예측으로 목표 비중을 정한다. 입력과 결과를 검사한다."""
        manifest = _checked_manifest(self, ModelKind.POLICY)
        _check_observation(manifest, observation)
        self._check_forecast(manifest, observation, forecast)
        result = _checked_result(
            _call_implementation(self._decide, observation, forecast),
            observation,
            allow_cash=True,
        )
        return _to_target_weights(result, observation.as_of)

    @staticmethod
    def _check_forecast(
        manifest: ModelManifest, observation: Observation, forecast: object
    ) -> None:
        if not isinstance(forecast, Forecast):
            raise TypeError(f"forecast must be Forecast, got {type(forecast).__name__}")
        if forecast.as_of != observation.as_of:
            raise ValueError("forecast.as_of must equal observation.as_of")
        if forecast.prediction_name != manifest.prediction_name:
            raise ValueError(
                f"forecast predicts {forecast.prediction_name}, "
                f"policy expects {manifest.prediction_name}"
            )
        for instrument in forecast.predictions:
            if instrument not in observation.features:
                raise ValueError(f"forecast has an instrument not in the observation: {instrument!r}")

    @abc.abstractmethod
    def _decide(
        self, observation: Observation, forecast: Forecast
    ) -> Mapping[Instrument | Currency, float]:
        """구현이 채운다. 종목별 비중과 통화별 현금 비중을 한 매핑으로 돌려준다(합이 1인 float)."""


def _label(key: Instrument | Currency) -> str:
    return key.symbol if isinstance(key, Instrument) else str(key)


def _currency_of(key: Instrument | Currency) -> Currency:
    return key.currency if isinstance(key, Instrument) else key


def _to_units(value: float) -> Fraction:
    # float를 그 float를 나타내는 가장 짧은 십진수(repr)로 옮긴다. 0.6이 0.59999…로 옮겨져
    # 한 단위 잘리는 일을 막는다. 단위로 센 정확한 유리수를 돌려준다.
    return Fraction(repr(value)) * _WEIGHT_UNITS


def _from_units(units: int) -> Decimal:
    return Decimal(units).scaleb(-_WEIGHT_PLACES)


def _to_target_weights(result: Mapping[Any, Any], as_of: datetime) -> TargetWeights:
    # 정책은 격리된 믿을 수 없는 코드라, float을 Decimal로 바꾸는 반올림은 여기서 한 규칙으로 한다.
    values: dict[Instrument | Currency, float] = {}
    for key, value in result.items():
        try:
            values[key] = require_real(value, f"weight of {_label(key)}")
        except (TypeError, ValueError) as error:
            raise ModelError(f"invalid target weights: {error}") from error
    negative = [_label(key) for key, value in values.items() if value < -_WEIGHT_TOLERANCE]
    if negative:
        raise ModelError(f"weights must not be negative, got negative weights for {negative}")
    total = math.fsum(values.values())
    if abs(total - 1) > _WEIGHT_TOLERANCE:
        raise ModelError(f"weights must sum to 1 within {_WEIGHT_TOLERANCE}, got {total}")
    exact = {key: _to_units(max(value, 0.0)) for key, value in values.items()}
    # 통화별 묶음(그 통화의 종목과 현금)마다 몫을 정해, 잘린 몫이 다른 통화로 옮겨 가지 않게 한다.
    group_totals: dict[Currency, Fraction] = {}
    for key, units in exact.items():
        currency = _currency_of(key)
        group_totals[currency] = group_totals.get(currency, Fraction(0)) + units
    group_units = {currency: math.floor(units) for currency, units in group_totals.items()}
    deficit = _WEIGHT_UNITS - sum(group_units.values())
    if deficit < 0:
        raise ModelError(f"weights round to more than 1, got {total}")
    # 최대 나머지 방식: 가장 많이 잘린 묶음부터 한 단위씩 더한다. 같으면 통화 이름 순이다.
    order = sorted(
        group_totals, key=lambda c: (group_units[c] - group_totals[c], c.value)
    )
    for index, currency in enumerate(order):
        group_units[currency] += deficit // len(order) + (index < deficit % len(order))
    weights: dict[Instrument, Decimal] = {}
    instrument_units = dict.fromkeys(group_units, 0)
    for key, units in exact.items():
        if isinstance(key, Instrument):
            floored = math.floor(units)
            weights[key] = _from_units(floored)
            instrument_units[key.currency] += floored
    cash = {
        currency: _from_units(units - instrument_units[currency])
        for currency, units in group_units.items()
    }
    try:
        return TargetWeights(as_of=as_of, weights=weights, cash=cash)
    except (TypeError, ValueError) as error:
        raise ModelError(f"invalid target weights: {error}") from error
