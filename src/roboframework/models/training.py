"""RankLinearModel의 학습과, 예측이 얼마나 맞는지 재기.

@doc: knowledge/semantic/design/Models.md#103-학습
"""

import math
import statistics
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from types import MappingProxyType

from roboframework.features import (
    FEATURE_NAMES,
    FEATURE_WINDOW,
    PREDICTION_DAYS,
    PREDICTION_NAME,
    DailySeries,
    compute_features,
)
from roboframework.features.future import compute_future_excess_returns
from roboframework.market import AssetClass, BarInterval, Instrument, Market

from ._ranks import rank_correlation, rank_scores
from .base import PredictionModel
from .manifest import (
    DataRequirement,
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Period,
)
from .rank_linear import RankLinearModel
from .values import Observation

type _DailyFeatures = Mapping[date, Mapping[Instrument, Mapping[str, float]]]
type _DailyTargets = Mapping[date, Mapping[Instrument, float]]

_SETTLED_TIME = time(20, 30)
HOLDING_PERIOD = timedelta(days=PREDICTION_DAYS * 7 // 5)
# 앞 통계량들로 설명되지 않고 남은 몫이 이보다 작으면 계수를 하나로 정할 수 없다고 본다.
_MIN_INDEPENDENT_SHARE = 1e-9


@dataclass(frozen=True, slots=True, kw_only=True)
class RankCorrelation:
    """날짜별 예측과 실제의 순위 상관.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """

    daily: Mapping[date, float]
    undefined_days: tuple[date, ...]

    @property
    def mean(self) -> float | None:
        """날짜별 상관의 단순 평균. 잴 수 있는 날이 없으면 None."""
        return statistics.fmean(self.daily.values()) if self.daily else None


def train_rank_linear_model(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
    version: str,
) -> RankLinearModel:
    """학습 기간 안의 자료로 계수를 구하고 설명서를 채운다.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """
    features, targets = _examples(trading_days, series, start, end)
    market = next(iter(series)).market
    period = Period(
        start=datetime.combine(start, time(0), tzinfo=market.timezone),
        end=datetime.combine(end + timedelta(days=1), time(0), tzinfo=market.timezone),
    )
    manifest = ModelManifest(
        name=f"momentum-{market.value.lower()}",
        version=version,
        kind=ModelKind.PREDICTION,
        features=FEATURE_NAMES,
        prediction_name=PREDICTION_NAME,
        markets=frozenset({market}),
        asset_classes=frozenset({AssetClass.STOCK}),
        holding_period=HoldingPeriod(minimum=HOLDING_PERIOD, maximum=HOLDING_PERIOD),
        data=(DataRequirement(market=market, interval=BarInterval.DAY, lookback=FEATURE_WINDOW),),
        training_period=period,
        description="종목군 안의 순위를 쓰는 중기 모멘텀 선형 회귀",
    )
    coefficients = fit_coefficients(features, targets)
    model = RankLinearModel(manifest=manifest, coefficients=coefficients)
    fit = _correlate(model, features, targets, market)
    if fit.mean is None:
        return model
    evaluation = Evaluation(
        split=EvaluationSplit.TRAINING,
        period=period,
        metrics={"mean_rank_correlation": fit.mean, "day_count": len(fit.daily)},
    )
    return RankLinearModel(
        manifest=replace(manifest, evaluations=(evaluation,)), coefficients=coefficients
    )


def measure_rank_correlation(
    model: PredictionModel,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
) -> RankCorrelation:
    """기간 안에서 날마다 예측 순위와 실제 순위가 얼마나 같은지 잰다.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """
    if not isinstance(model, PredictionModel):
        raise TypeError(f"model must be PredictionModel, got {type(model).__name__}")
    if model.manifest.prediction_name != PREDICTION_NAME:
        raise ValueError(
            f"model must predict {PREDICTION_NAME}, got {model.manifest.prediction_name}"
        )
    features, targets = _examples(trading_days, series, start, end)
    return _correlate(model, features, targets, next(iter(series)).market)


def fit_coefficients(features: _DailyFeatures, targets: _DailyTargets) -> dict[str, float]:
    """날마다 통계량을 순위 점수로 바꿔 최소제곱 계수를 구한다.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """
    size = len(FEATURE_NAMES)
    products: list[list[list[float]]] = [[[] for _ in range(size)] for _ in range(size)]
    answers: list[list[float]] = [[] for _ in range(size)]
    for day, rows in features.items():
        target = [targets[day][instrument] for instrument in rows]
        columns = [rank_scores([row[name] for row in rows.values()]) for name in FEATURE_NAMES]
        for i, column in enumerate(columns):
            answers[i].append(math.sumprod(column, target))
            for j in range(size):
                products[i][j].append(math.sumprod(column, columns[j]))
    matrix = [[math.fsum(values) for values in row] for row in products]
    solution = _solve(matrix, [math.fsum(values) for values in answers])
    return dict(zip(FEATURE_NAMES, solution, strict=True))


def _examples(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    start: date,
    end: date,
) -> tuple[_DailyFeatures, _DailyTargets]:
    """정답까지 기간 안에 드는 날의 통계량과 예측 대상. 종목군이 빈 날은 뺀다."""
    first, last = _position(trading_days, start, "start"), _position(trading_days, end, "end")
    if first > last:
        raise ValueError(f"start {start} must not be after end {end}")
    days = trading_days[first : max(last + 1 - PREDICTION_DAYS, first)]
    features = {
        day: rows for day, rows in compute_features(trading_days, series, days).items() if rows
    }
    if not features:
        raise ValueError(f"no day from {start} to {end} has both a universe and an answer")
    return features, compute_future_excess_returns(trading_days, series, features)


def _position(trading_days: Sequence[date], day: object, name: str) -> int:
    # datetime은 date의 하위 클래스라서 따로 막아야 날짜에 시각이 섞이지 않는다.
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"{name} must be date, got {type(day).__name__}")
    position = bisect_left(trading_days, day)
    if position == len(trading_days) or trading_days[position] != day:
        raise ValueError(f"{name} {day} is not a trading day")
    return position


def _correlate(
    model: PredictionModel, features: _DailyFeatures, targets: _DailyTargets, market: Market
) -> RankCorrelation:
    daily: dict[date, float] = {}
    undefined: list[date] = []
    for day, rows in features.items():
        as_of = datetime.combine(day, _SETTLED_TIME, tzinfo=market.timezone)
        predictions = model.predict(Observation(as_of=as_of, features=rows)).predictions
        if len(predictions) != len(rows):
            raise ValueError(f"model must predict the whole universe on {day}")
        correlation = rank_correlation(
            [predictions[instrument].value for instrument in rows],
            [targets[day][instrument] for instrument in rows],
        )
        if correlation is None:
            undefined.append(day)
        else:
            daily[day] = correlation
    return RankCorrelation(daily=MappingProxyType(daily), undefined_days=tuple(undefined))


def _solve(matrix: list[list[float]], answers: list[float]) -> list[float]:
    """대칭이고 음이 아닌 정규방정식을 소거법으로 푼다."""
    size = len(answers)
    rows = [[*row, answer] for row, answer in zip(matrix, answers, strict=True)]
    for i in range(size):
        if rows[i][i] <= _MIN_INDEPENDENT_SHARE * matrix[i][i]:
            raise ValueError(f"{FEATURE_NAMES[i]} has no variation of its own to learn from")
        for lower in range(i + 1, size):
            ratio = rows[lower][i] / rows[i][i]
            rows[lower] = [a - ratio * b for a, b in zip(rows[lower], rows[i], strict=True)]
    solution = [0.0] * size
    for i in reversed(range(size)):
        known = math.sumprod(rows[i][i + 1 : size], solution[i + 1 :])
        solution[i] = (rows[i][size] - known) / rows[i][i]
    return solution
