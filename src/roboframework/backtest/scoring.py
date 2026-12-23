"""다 적은 예측을 뒤에 계산한 정답과 견준다.

@doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
"""

import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from roboframework.market import Instrument
from roboframework.models import RankCorrelation, correlate_predictions


@dataclass(frozen=True, slots=True, kw_only=True)
class UniverseScore:
    """종목군 평균 수익률의 예측이 과거 평균보다 나은지와 치우친 정도.

    @doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
    """

    day_count: int
    model_error: float
    average_error: float
    bias: float

    @property
    def ratio(self) -> float | None:
        """1보다 작으면 과거 평균만 쓰는 것보다 낫다. 과거 평균이 늘 맞았으면 None."""
        return self.model_error / self.average_error if self.average_error > 0 else None


@dataclass(frozen=True, slots=True, kw_only=True)
class SelectionScore:
    """정책이 고른 종목들의 예상 수익률과 실제 수익률의 평균.

    @doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
    """

    pair_count: int
    predicted_return: float
    actual_return: float

    @property
    def gap(self) -> float:
        """예상에서 실제를 뺀 값. 0보다 크면 고른 종목의 예측이 부풀려졌다."""
        return self.predicted_return - self.actual_return


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictionScore:
    """한 기간의 예측을 정답과 견준 값.

    @doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
    """

    correlation: RankCorrelation
    universe: UniverseScore | None
    selection: SelectionScore | None


def score_predictions(
    predictions: Mapping[date, Mapping[Instrument, float]],
    returns: Mapping[date, Mapping[Instrument, float]],
    *,
    risk_free: Mapping[date, float] | None,
    average_return: float,
    picks: Mapping[date, Collection[Instrument]],
) -> PredictionScore:
    """날짜와 종목이 같은 예측과 정답을 견준다. risk_free가 없으면 순위 상관만 잰다.

    @doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
    """
    days = [day for day, row in predictions.items() if row]
    correlation = correlate_predictions(
        {day: predictions[day] for day in days}, {day: returns[day] for day in days}
    )
    if risk_free is None or not days:
        return PredictionScore(correlation=correlation, universe=None, selection=None)
    predicted = [
        statistics.fmean(predictions[day].values()) + risk_free[day] for day in days
    ]
    actual = [statistics.fmean(returns[day].values()) for day in days]
    errors = [own - real for own, real in zip(predicted, actual, strict=True)]
    return PredictionScore(
        correlation=correlation,
        universe=UniverseScore(
            day_count=len(days),
            model_error=statistics.fmean(error**2 for error in errors),
            average_error=statistics.fmean((average_return - real) ** 2 for real in actual),
            bias=statistics.fmean(errors),
        ),
        selection=_score_selection(
            [
                (predictions[day][item] + risk_free[day], returns[day][item])
                for day, chosen in picks.items()
                for item in chosen
            ]
        ),
    )


def _score_selection(pairs: Sequence[tuple[float, float]]) -> SelectionScore | None:
    if not pairs:
        return None
    return SelectionScore(
        pair_count=len(pairs),
        predicted_return=statistics.fmean(predicted for predicted, _ in pairs),
        actual_return=statistics.fmean(actual for _, actual in pairs),
    )
