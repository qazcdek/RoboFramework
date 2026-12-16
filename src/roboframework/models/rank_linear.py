"""종목군 안의 순위를 쓰는 선형 예측 모델.

@doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
"""

import math
from collections.abc import Mapping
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
        if not manifest.features:
            raise ValueError("manifest must have at least one feature")
        if not isinstance(coefficients, Mapping):
            raise TypeError(f"coefficients must be a mapping, got {type(coefficients).__name__}")
        if set(coefficients) != set(manifest.features):
            raise ValueError(
                f"coefficients must be for {list(manifest.features)}, got {list(coefficients)}"
            )
        self._manifest = manifest
        self._coefficients = MappingProxyType(
            {
                feature: require_real(coefficients[feature], f"coefficient of {feature}")
                for feature in manifest.features
            }
        )

    @property
    def manifest(self) -> ModelManifest:
        """이 모델의 설명서."""
        return self._manifest

    @property
    def coefficients(self) -> Mapping[str, float]:
        """통계량별 계수. 순위가 가장 큰 종목과 가장 작은 종목의 예측값 차이다."""
        return self._coefficients

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        rows = observation.features
        columns = [
            rank_scores([row[feature] for row in rows.values()]) for feature in self._coefficients
        ]
        weights = tuple(self._coefficients.values())
        return {
            instrument: Prediction(
                value=math.sumprod(weights, scores), confidence=UNMEASURED_CONFIDENCE
            )
            for instrument, scores in zip(rows, zip(*columns, strict=True), strict=True)
        }
