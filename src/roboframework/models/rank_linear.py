"""종목군 안의 순위를 쓰는 선형 예측 모델.

@doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
"""

import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from roboframework.market import Instrument

from ._checks import require_real
from ._ranks import rank_scores
from .base import PredictionModel
from .manifest import ModelKind, ModelManifest
from .values import Observation, Prediction

# 확률이 아니라 종목별 확신도를 재지 않았다는 표시다.
UNMEASURED_CONFIDENCE = 0.5


class RankLinearModel(PredictionModel):
    """통계량의 종목군 안 순위에 계수를 곱해 더하는 예측 모델.

    @doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
    """

    def __init__(self, *, manifest: ModelManifest, coefficients: Mapping[str, float]) -> None:
        if not isinstance(manifest, ModelManifest):
            raise TypeError(f"manifest must be ModelManifest, got {type(manifest).__name__}")
        if manifest.kind is not ModelKind.PREDICTION:
            raise ValueError(f"manifest kind must be prediction, got {manifest.kind}")
        self._manifest = manifest
        self._coefficients = check_coefficients(coefficients, manifest.features)

    @property
    def manifest(self) -> ModelManifest:
        """이 모델의 설명서."""
        return self._manifest

    @property
    def coefficients(self) -> Mapping[str, float]:
        """통계량별 계수. 순위가 가장 큰 종목과 가장 작은 종목의 예측값 차이다."""
        return self._coefficients

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        return {
            instrument: Prediction(value=value, confidence=UNMEASURED_CONFIDENCE)
            for instrument, value in predict_by_rank(observation, self._coefficients).items()
        }


def check_coefficients(
    coefficients: Mapping[str, float], features: Sequence[str]
) -> Mapping[str, float]:
    """계수가 통계량마다 하나씩 있는지 검사하고 통계량 순서의 읽기 전용 매핑으로 바꾼다.

    @doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
    """
    if not features:
        raise ValueError("manifest must have at least one feature to rank")
    if not isinstance(coefficients, Mapping):
        raise TypeError(f"coefficients must be a mapping, got {type(coefficients).__name__}")
    if set(coefficients) != set(features):
        raise ValueError(f"coefficients must be for {list(features)}, got {list(coefficients)}")
    return MappingProxyType(
        {name: require_real(coefficients[name], f"coefficient of {name}") for name in features}
    )


def predict_by_rank(
    observation: Observation, coefficients: Mapping[str, float]
) -> dict[Instrument, float]:
    """종목군 안의 순위 점수에 계수를 곱해 더한 값.

    @doc: knowledge/semantic/design/Models.md#101-모델의-식
    """
    rows = observation.features
    columns = [rank_scores([row[name] for row in rows.values()]) for name in coefficients]
    weights = tuple(coefficients.values())
    return {
        instrument: math.sumprod(weights, scores)
        for instrument, scores in zip(rows, zip(*columns, strict=True), strict=True)
    }
