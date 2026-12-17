"""종목군 평균 예측식의 학습과 오차 테스트.

@doc: knowledge/semantic/design/Models.md#1071-종목군-평균의-예측
"""

import math

import pytest

from roboframework.models import UniverseReturnFit
from roboframework.models.universe_return import fit_universe_return, measure_error

# 네 날마다 x는 평균 0.1에서 +1, -1, +1, -1, 잔차는 x와 직교하는 +1, +1, -1, -1이다.
X = [0.1 + sign for sign in (1, -1, 1, -1)]
RESIDUAL = [1, 1, -1, -1]


class TestFitUniverseReturn:
    """fit_universe_return: 최소제곱 기울기를 증거가 약한 만큼 0으로 당긴다.

    @doc: knowledge/semantic/design/Models.md#1071-종목군-평균의-예측
    """

    def test_shrinks_by_evidence(self) -> None:
        # 80일이라 겹치지 않는 표본은 4개다. 기울기 0.01, 잔차 0.01이면 r² = 0.5이고
        # t² = 0.5 × 2 / 0.5 = 2라서 기울기의 절반만 남는다.
        returns = [0.02 + 0.01 * (x - 0.1) + 0.01 * e for x, e in zip(X, RESIDUAL, strict=True)]
        fit = fit_universe_return(X * 20, returns * 20, uses_trend=True)
        assert fit.average_return == pytest.approx(0.02)
        assert fit.average_feature == pytest.approx(0.1)
        assert fit.slope == pytest.approx(0.005)
        assert fit.predict(0.3) == pytest.approx(0.02 + 0.005 * 0.2)

    def test_clear_evidence_keeps_the_slope(self) -> None:
        fit = fit_universe_return(X * 20, [0.02 - 0.03 * (x - 0.1) for x in X] * 20, uses_trend=True)
        assert fit.slope == pytest.approx(-0.03)

    def test_without_trend_uses_only_the_past_average(self) -> None:
        # 위와 같이 증거가 뚜렷해도 기울기를 쓰지 않는다.
        returns = [0.02 - 0.03 * (x - 0.1) for x in X] * 20
        fit = fit_universe_return(X * 20, returns, uses_trend=False)
        assert fit.slope == 0
        assert fit.average_return == pytest.approx(0.02)
        assert fit.average_feature == pytest.approx(0.1)

    def test_weak_evidence_uses_the_past_average(self) -> None:
        # r² = 0.2라서 t² = 0.2 × 2 / 0.8 = 0.5, 우연으로 볼 수 있는 크기다.
        returns = [0.02 + 0.01 * (x - 0.1) + 0.02 * e for x, e in zip(X, RESIDUAL, strict=True)]
        fit = fit_universe_return(X * 20, returns * 20, uses_trend=True)
        assert fit.slope == 0
        assert fit.predict(99.0) == fit.average_return

    @pytest.mark.parametrize(
        ("features", "returns"),
        [
            (X * 10, [0.01 * x for x in X] * 10),  # 40일, 겹치지 않는 표본이 2개
            ([0.1] * 80, [0.01, 0.02] * 40),
            (X * 20, [0.01] * 80),
        ],
    )
    def test_no_evidence_has_no_slope(self, features: list[float], returns: list[float]) -> None:
        assert fit_universe_return(features, returns, uses_trend=True).slope == 0

    def test_rejects_wrong_values(self) -> None:
        with pytest.raises(ValueError, match="same days"):
            fit_universe_return([], [], uses_trend=False)
        with pytest.raises(ValueError, match="same days"):
            fit_universe_return([1.0], [1.0, 2.0], uses_trend=False)
        with pytest.raises(ValueError, match="finite"):
            UniverseReturnFit(average_return=0.0, average_feature=0.0, slope=math.inf)
        with pytest.raises(TypeError):
            UniverseReturnFit(average_return="0", average_feature=0, slope=0)  # type: ignore[arg-type]


def test_measure_error() -> None:
    """예측식의 오차를 과거 평균의 오차와 견준다.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """
    fit = UniverseReturnFit(average_return=0.0, average_feature=0.0, slope=1.0)
    # 예측은 0.1과 0.2, 실제는 0.2와 0.2다. 과거 평균 0의 오차는 0.04다.
    error = measure_error(fit, [0.1, 0.2], [0.2, 0.2])
    assert error.day_count == 2
    assert error.model_error == pytest.approx(0.005)
    assert error.average_error == pytest.approx(0.04)
    assert error.ratio == pytest.approx(0.125)
    assert measure_error(fit, [0.1], [0.0]).ratio is None
