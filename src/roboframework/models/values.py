"""투자 모델이 받고 내는 값: 통계량, 예측, 목표 비중.

@doc: knowledge/semantic/design/Models.md#4-입출력-값
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType

from roboframework.features import FeatureValue, FloatSequence
from roboframework.market import Currency, Instrument, require_aware, require_decimal

from ._checks import require_name, require_real


def _require_mapping(value: object, name: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(value).__name__}")
    return value


def _require_instrument(value: object, name: str) -> Instrument:
    if not isinstance(value, Instrument):
        raise TypeError(f"{name} keys must be Instrument, got {type(value).__name__}")
    return value


def _to_feature(value: object, name: str) -> FeatureValue:
    """숫자 하나는 float로, 숫자의 묶음은 읽기 전용 묶음으로 바꾼다."""
    if isinstance(value, FloatSequence):
        return value
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return FloatSequence([require_real(item, name) for item in value])
    return require_real(value, name)


@dataclass(frozen=True, slots=True, kw_only=True)
class Observation:
    """한 시각의 종목별 통계량 묶음. 값은 숫자 하나이거나 여러 날의 흐름이다.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    as_of: datetime
    features: Mapping[Instrument, Mapping[str, FeatureValue]]

    def __post_init__(self) -> None:
        require_aware(self.as_of, "as_of")
        copied: dict[Instrument, Mapping[str, FeatureValue]] = {}
        for instrument, values in _require_mapping(self.features, "features").items():
            _require_instrument(instrument, "features")
            row = {
                require_name(feature, "feature name"): _to_feature(value, f"feature {feature}")
                for feature, value in _require_mapping(values, "feature values").items()
            }
            copied[instrument] = MappingProxyType(row)
        if not copied:
            raise ValueError("features must have at least one instrument")
        object.__setattr__(self, "features", MappingProxyType(copied))


@dataclass(frozen=True, slots=True, kw_only=True)
class Prediction:
    """종목 하나에 대한 예측값과 확신도.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    value: float
    confidence: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", require_real(self.value, "value"))
        confidence = require_real(self.confidence, "confidence")
        if not 0 <= confidence <= 1:
            raise ValueError(f"confidence must be between 0 and 1, got {confidence}")
        object.__setattr__(self, "confidence", confidence)


@dataclass(frozen=True, slots=True, kw_only=True)
class Forecast:
    """예측 모델이 한 시각에 낸 종목별 예측 묶음.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    """

    as_of: datetime
    prediction_name: str
    predictions: Mapping[Instrument, Prediction]

    def __post_init__(self) -> None:
        require_aware(self.as_of, "as_of")
        require_name(self.prediction_name, "prediction_name")
        copied: dict[Instrument, Prediction] = {}
        for instrument, prediction in _require_mapping(self.predictions, "predictions").items():
            _require_instrument(instrument, "predictions")
            if not isinstance(prediction, Prediction):
                raise TypeError(
                    f"predictions values must be Prediction, got {type(prediction).__name__}"
                )
            copied[instrument] = prediction
        object.__setattr__(self, "predictions", MappingProxyType(copied))


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetWeights:
    """매매 정책이 낸 종목별·통화별 현금 목표 비중(매수만, 합이 정확히 1).

    자금 배분으로 넘어가는 Decimal 경계다.

    @doc: knowledge/semantic/design/Models.md#4-입출력-값
    @doc: knowledge/semantic/design/Models.md#11-부동소수점과-decimal의-경계
    """

    as_of: datetime
    weights: Mapping[Instrument, Decimal]
    cash: Mapping[Currency, Decimal]

    def __post_init__(self) -> None:
        require_aware(self.as_of, "as_of")
        weights: dict[Instrument, Decimal] = {}
        for instrument, weight in _require_mapping(self.weights, "weights").items():
            _require_instrument(instrument, "weights")
            weights[instrument] = _require_unit_share(weight, f"weight of {instrument.symbol}")
        cash: dict[Currency, Decimal] = {}
        for currency, weight in _require_mapping(self.cash, "cash").items():
            if not isinstance(currency, Currency):
                raise TypeError(f"cash keys must be Currency, got {type(currency).__name__}")
            cash[currency] = _require_unit_share(weight, f"cash weight of {currency}")
        total = sum((*weights.values(), *cash.values()), Decimal(0))
        if total != 1:
            raise ValueError(f"sum of weights and cash must be exactly 1, got {total}")
        object.__setattr__(self, "weights", MappingProxyType(weights))
        object.__setattr__(self, "cash", MappingProxyType(cash))


def _require_unit_share(value: object, name: str) -> Decimal:
    share = require_decimal(value, name)
    if not 0 <= share <= 1:
        raise ValueError(f"{name} must be in [0, 1], got {share}")
    return share
