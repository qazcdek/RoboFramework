"""종목의 예상 수익률이 무위험 수익률을 넘는 몫을 예측하는 모델.

@doc: knowledge/semantic/design/Models.md#107-riskpremiummodel
"""

from collections.abc import Mapping

from roboframework.features import RISK_FREE_FEATURE, RISK_PREMIUM_NAME, UNIVERSE_RETURN_FEATURE
from roboframework.market import Instrument

from .base import PredictionModel
from .manifest import ModelKind, ModelManifest
from .rank_linear import UNMEASURED_CONFIDENCE, check_coefficients, predict_by_rank
from .universe_return import UniverseReturnFit
from .values import Observation, Prediction

_SHARED_FEATURES = (UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE)


class RiskPremiumModel(PredictionModel):
    """종목군 평균의 예측에 종목의 몫을 더하고 무위험 수익률을 빼는 예측 모델.

    @doc: knowledge/semantic/design/Models.md#107-riskpremiummodel
    """

    def __init__(
        self,
        *,
        manifest: ModelManifest,
        coefficients: Mapping[str, float],
        universe_return: UniverseReturnFit,
    ) -> None:
        if not isinstance(manifest, ModelManifest):
            raise TypeError(f"manifest must be ModelManifest, got {type(manifest).__name__}")
        if not isinstance(universe_return, UniverseReturnFit):
            raise TypeError(
                f"universe_return must be UniverseReturnFit, got {type(universe_return).__name__}"
            )
        if manifest.kind is not ModelKind.PREDICTION:
            raise ValueError(f"manifest kind must be prediction, got {manifest.kind}")
        if manifest.prediction_name != RISK_PREMIUM_NAME:
            raise ValueError(
                f"manifest must predict {RISK_PREMIUM_NAME}, got {manifest.prediction_name}"
            )
        missing = [name for name in _SHARED_FEATURES if name not in manifest.features]
        if missing:
            raise ValueError(f"manifest must have features {missing}")
        ranked = [name for name in manifest.features if name not in _SHARED_FEATURES]
        self._manifest = manifest
        self._coefficients = check_coefficients(coefficients, ranked)
        self._universe_return = universe_return

    @property
    def manifest(self) -> ModelManifest:
        """이 모델의 설명서."""
        return self._manifest

    @property
    def coefficients(self) -> Mapping[str, float]:
        """종목이 평균보다 더 오르는 몫을 예측하는 통계량별 계수."""
        return self._coefficients

    @property
    def universe_return(self) -> UniverseReturnFit:
        """종목군 평균의 예측식."""
        return self._universe_return

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        average = self._universe_return.predict(_shared(observation, UNIVERSE_RETURN_FEATURE))
        # 모든 종목에 같은 값을 먼저 합쳐, 종목 사이의 순서가 반올림으로 달라지지 않게 한다.
        common = average - _shared(observation, RISK_FREE_FEATURE)
        return {
            instrument: Prediction(value=common + value, confidence=UNMEASURED_CONFIDENCE)
            for instrument, value in predict_by_rank(observation, self._coefficients).items()
        }


def _shared(observation: Observation, name: str) -> float:
    """모든 종목에 같아야 하는 통계량의 값."""
    values = {row[name] for row in observation.features.values()}
    if len(values) != 1:
        raise ValueError(f"{name} must be the same for every instrument")
    return values.pop()
