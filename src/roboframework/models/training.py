"""기본 제공 예측 모델의 학습과, 예측이 얼마나 맞는지 재기.

@doc: knowledge/semantic/design/Models.md#103-학습
"""

import math
import statistics
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import MappingProxyType

from roboframework.features import (
    FEATURE_NAMES,
    FEATURE_WINDOW,
    PREDICTION_CALENDAR_DAYS,
    PREDICTION_DAYS,
    PREDICTION_NAME,
    RISK_FREE_FEATURE,
    RISK_PREMIUM_NAME,
    UNIVERSE_RETURN_FEATURE,
    DailySeries,
    compute_features,
)
from roboframework.features.future import compute_future_returns, to_excess_returns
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
from .risk_premium import RiskPremiumModel
from .universe_return import (
    UniverseReturnError,
    UniverseReturnFit,
    fit_universe_return,
    measure_error,
)
from .values import Observation

type _DailyFeatures = Mapping[date, Mapping[Instrument, Mapping[str, float]]]
type _DailyTargets = Mapping[date, Mapping[Instrument, float]]

_SETTLED_TIME = time(20, 30)
HOLDING_PERIOD = timedelta(days=PREDICTION_CALENDAR_DAYS)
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
    rates: Mapping[date, Decimal] | None = None,
) -> RankLinearModel:
    """학습 기간 안의 자료로 계수를 구하고 설명서를 채운다.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """
    features, returns = _examples(trading_days, series, start, end, rates)
    targets = to_excess_returns(returns)
    market = next(iter(series)).market
    manifest = _manifest(
        name=f"momentum-{market.value.lower()}",
        version=version,
        features=FEATURE_NAMES,
        prediction_name=PREDICTION_NAME,
        market=market,
        start=start,
        end=end,
        description="종목군 안의 순위를 쓰는 중기 모멘텀 선형 회귀",
    )
    coefficients = fit_coefficients(features, targets)
    model = RankLinearModel(manifest=manifest, coefficients=coefficients)
    metrics = _correlation_metrics(_correlate(model, features, targets, market))
    return RankLinearModel(
        manifest=_with_training_metrics(manifest, metrics), coefficients=coefficients
    )


def train_risk_premium_model(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    rates: Mapping[date, Decimal],
    start: date,
    end: date,
    version: str,
    uses_market_trend: bool = False,
) -> RiskPremiumModel:
    """종목의 몫과 종목군 평균의 예측식을 학습하고 설명서를 채운다.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """
    if not isinstance(uses_market_trend, bool):
        raise TypeError(f"uses_market_trend must be bool, got {type(uses_market_trend).__name__}")
    features, returns = _examples(trading_days, series, start, end, rates)
    targets = to_excess_returns(returns)
    market = next(iter(series)).market
    # 시장 흐름을 써도 기울기가 0이 될 수 있어, 어느 설정이었는지는 이름으로 남긴다.
    family = "risk-premium-trend" if uses_market_trend else "risk-premium"
    manifest = _manifest(
        name=f"{family}-{market.value.lower()}",
        version=version,
        features=(*FEATURE_NAMES, UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE),
        prediction_name=RISK_PREMIUM_NAME,
        market=market,
        start=start,
        end=end,
        description="종목군 평균과 종목의 몫을 예측해 무위험 수익률을 뺀 중기 모멘텀",
    )
    coefficients = fit_coefficients(features, targets)
    universe_return = fit_universe_return(
        *_universe_pairs(features, returns), uses_trend=uses_market_trend
    )
    model = RiskPremiumModel(
        manifest=manifest, coefficients=coefficients, universe_return=universe_return
    )
    metrics = _correlation_metrics(_correlate(model, features, targets, market))
    ratio = _universe_error(universe_return, features, returns).ratio
    if ratio is not None:
        metrics["universe_return_error_ratio"] = ratio
    return RiskPremiumModel(
        manifest=_with_training_metrics(manifest, metrics),
        coefficients=coefficients,
        universe_return=universe_return,
    )


def measure_rank_correlation(
    model: PredictionModel,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
    rates: Mapping[date, Decimal] | None = None,
) -> RankCorrelation:
    """기간 안에서 날마다 예측 순위와 실제 순위가 얼마나 같은지 잰다.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """
    if not isinstance(model, PredictionModel):
        raise TypeError(f"model must be PredictionModel, got {type(model).__name__}")
    # 무위험 수익률은 하루 안에서 모든 종목에 같아, 두 예측 대상의 순위가 같다.
    if model.manifest.prediction_name not in (PREDICTION_NAME, RISK_PREMIUM_NAME):
        raise ValueError(
            f"model must predict {PREDICTION_NAME} or {RISK_PREMIUM_NAME}, "
            f"got {model.manifest.prediction_name}"
        )
    features, returns = _examples(trading_days, series, start, end, rates)
    return _correlate(model, features, to_excess_returns(returns), next(iter(series)).market)


def measure_universe_return_error(
    model: RiskPremiumModel,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
) -> UniverseReturnError:
    """종목군 평균의 예측이 학습 기간의 평균만 쓰는 것보다 나은지 잰다.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """
    if not isinstance(model, RiskPremiumModel):
        raise TypeError(f"model must be RiskPremiumModel, got {type(model).__name__}")
    features, returns = _examples(trading_days, series, start, end, None)
    return _universe_error(model.universe_return, features, returns)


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
    rates: Mapping[date, Decimal] | None,
) -> tuple[_DailyFeatures, _DailyTargets]:
    """정답까지 기간 안에 드는 날의 통계량과 앞으로의 수익률. 종목군이 빈 날은 뺀다."""
    first, last = _position(trading_days, start, "start"), _position(trading_days, end, "end")
    if first > last:
        raise ValueError(f"start {start} must not be after end {end}")
    days = trading_days[first : max(last + 1 - PREDICTION_DAYS, first)]
    computed = compute_features(trading_days, series, days, rates=rates)
    features = {day: rows for day, rows in computed.items() if rows}
    if not features:
        raise ValueError(f"no day from {start} to {end} has both a universe and an answer")
    return features, compute_future_returns(trading_days, series, features)


def _universe_pairs(
    features: _DailyFeatures, returns: _DailyTargets
) -> tuple[list[float], list[float]]:
    """날마다의 종목군 전체 통계량과 종목군 평균 수익률."""
    # 이 통계량은 종목마다 같으므로 첫 종목의 값을 쓴다.
    values = [next(iter(rows.values()))[UNIVERSE_RETURN_FEATURE] for rows in features.values()]
    return values, [statistics.fmean(returns[day].values()) for day in features]


def _universe_error(
    fit: UniverseReturnFit, features: _DailyFeatures, returns: _DailyTargets
) -> UniverseReturnError:
    return measure_error(fit, *_universe_pairs(features, returns))


def _manifest(
    *,
    name: str,
    version: str,
    features: tuple[str, ...],
    prediction_name: str,
    market: Market,
    start: date,
    end: date,
    description: str,
) -> ModelManifest:
    return ModelManifest(
        name=name,
        version=version,
        kind=ModelKind.PREDICTION,
        features=features,
        prediction_name=prediction_name,
        markets=frozenset({market}),
        asset_classes=frozenset({AssetClass.STOCK}),
        holding_period=HoldingPeriod(minimum=HOLDING_PERIOD, maximum=HOLDING_PERIOD),
        data=(DataRequirement(market=market, interval=BarInterval.DAY, lookback=FEATURE_WINDOW),),
        training_period=Period(
            start=datetime.combine(start, time(0), tzinfo=market.timezone),
            end=datetime.combine(end + timedelta(days=1), time(0), tzinfo=market.timezone),
        ),
        description=description,
    )


def _correlation_metrics(correlation: RankCorrelation) -> dict[str, float]:
    if correlation.mean is None:
        return {}
    return {
        "mean_rank_correlation": correlation.mean,
        "day_count": float(len(correlation.daily)),
    }


def _with_training_metrics(manifest: ModelManifest, metrics: dict[str, float]) -> ModelManifest:
    if not metrics or manifest.training_period is None:
        return manifest
    evaluation = Evaluation(
        split=EvaluationSplit.TRAINING, period=manifest.training_period, metrics=metrics
    )
    return replace(manifest, evaluations=(evaluation,))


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
