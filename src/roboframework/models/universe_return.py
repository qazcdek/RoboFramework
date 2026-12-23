"""종목군 평균 수익률을 예측하는 직선과, 과거 평균보다 나은지 재기.

@doc: knowledge/semantic/design/Models.md#1071-종목군-평균의-예측
"""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from roboframework.features import PREDICTION_DAYS

from ._checks import require_real


@dataclass(frozen=True, slots=True, kw_only=True)
class UniverseReturnFit:
    """과거 평균에, 지난 6개월이 보통 때와 다른 만큼을 더하는 예측식.

    @doc: knowledge/semantic/design/Models.md#1071-종목군-평균의-예측
    """

    average_return: float
    average_feature: float
    slope: float

    def __post_init__(self) -> None:
        for name in ("average_return", "average_feature", "slope"):
            object.__setattr__(self, name, require_real(getattr(self, name), name))

    def predict(self, feature: float) -> float:
        """그날의 통계량으로 예측한 종목군 평균 수익률."""
        return self.average_return + self.slope * (feature - self.average_feature)


@dataclass(frozen=True, slots=True, kw_only=True)
class UniverseReturnError:
    """종목군 평균의 예측과 과거 평균의 평균 제곱 오차.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """

    day_count: int
    model_error: float
    average_error: float

    @property
    def ratio(self) -> float | None:
        """1보다 작으면 과거 평균보다 낫다. 과거 평균이 늘 맞았으면 None."""
        return self.model_error / self.average_error if self.average_error > 0 else None


def fit_universe_return(
    features: Sequence[float],
    returns: Sequence[float],
    *,
    uses_trend: bool,
    horizon_days: int = PREDICTION_DAYS,
) -> UniverseReturnFit:
    """과거 평균을 구하고, 시장 흐름을 쓰면 우연으로 볼 수 있는 만큼 당긴 기울기를 더한다.

    @doc: knowledge/semantic/design/Models.md#1071-종목군-평균의-예측
    """
    if not features or len(features) != len(returns):
        raise ValueError(f"need the same days, got {len(features)} and {len(returns)}")
    average_feature, average_return = statistics.fmean(features), statistics.fmean(returns)
    x = [value - average_feature for value in features]
    y = [value - average_return for value in returns]
    xx, yy, xy = math.sumprod(x, x), math.sumprod(y, y), math.sumprod(x, y)
    slope = 0.0
    # 정답이 겹치므로 날 수가 아니라 겹치지 않는 표본 수로 증거의 크기를 잰다.
    freedom = len(features) / horizon_days - 2
    if uses_trend and xx > 0 and yy > 0 and freedom > 0:
        explained = min(xy * xy / (xx * yy), 1.0)
        if explained > 0:
            kept = 1 - (1 - explained) / (explained * freedom)
            if kept > 0:
                slope = xy / xx * kept
    return UniverseReturnFit(
        average_return=average_return, average_feature=average_feature, slope=slope
    )


def measure_error(
    fit: UniverseReturnFit, features: Sequence[float], returns: Sequence[float]
) -> UniverseReturnError:
    """예측식과 과거 평균의 평균 제곱 오차를 잰다.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """
    pairs = list(zip(features, returns, strict=True))
    return UniverseReturnError(
        day_count=len(pairs),
        model_error=statistics.fmean((actual - fit.predict(x)) ** 2 for x, actual in pairs),
        average_error=statistics.fmean((actual - fit.average_return) ** 2 for _, actual in pairs),
    )
