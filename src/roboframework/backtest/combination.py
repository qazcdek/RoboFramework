"""이미 적은 여러 예측 표를 견주고, 순위로 같은 무게로 합친다.

@doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from roboframework.market import Instrument
from roboframework.models import RankCorrelation, correlate_predictions
from roboframework.models._ranks import rank_scores

from .metrics import excess_correlation
from .predictions import PredictionTable

# 같은 시세에서 나온 실제 수익률로 보는 차이.
_SAME_RETURN = 1e-9
# 순위 평균의 실제 차이는 종목이 수천 개여도 이 자리보다 훨씬 크다.
_SCORE_DIGITS = 12

type _DailyValues = Mapping[date, Mapping[Instrument, float]]


@dataclass(frozen=True, slots=True, kw_only=True)
class PairAgreement:
    """두 예측 표가 서로 얼마나 닮았는지. 잴 수 없으면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """

    first: int
    second: int
    prediction_correlation: float | None
    co_movement: float | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictionAgreement:
    """여러 예측 표를 같은 날과 종목에서 견준 값.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """

    day_count: int
    shared_universe: float | None
    rank_correlations: tuple[float | None, ...]
    pairs: tuple[PairAgreement, ...]


def combine_predictions(tables: Sequence[PredictionTable]) -> PredictionTable:
    """순서 점수는 순위의 평균이고, 값은 그 종목의 예측의 평균인 예측 표.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    aligned = _align(tables)
    return PredictionTable(
        prediction_name=tables[0].prediction_name,
        days={day: _mean_value([rows[day] for rows in aligned]) for day in aligned[0]},
        order={day: _mean_rank([rows[day] for rows in aligned]) for day in aligned[0]},
    )


def compare_predictions(
    tables: Sequence[PredictionTable], returns: Sequence[_DailyValues]
) -> PredictionAgreement:
    """합치기 전에, 모델마다의 순위 상관과 모델끼리 닮은 정도를 잰다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    aligned = _align(tables)
    if len(returns) != len(tables):
        raise ValueError("give the returns of every table")
    # 종목군이 없던 날에는 잴 것이 없다.
    days = [day for day, row in aligned[0].items() if row and all(day in one for one in returns)]
    rows = [{day: one[day] for day in days} for one in aligned]
    actual = {day: _shared_returns(day, rows[0][day], returns) for day in days}
    scores = [correlate_predictions(one, actual) for one in rows]
    return PredictionAgreement(
        day_count=len(days),
        shared_universe=statistics.fmean(
            len(rows[0][day]) / max(len(table.on(day)) for table in tables) for day in days
        )
        if days
        else None,
        rank_correlations=tuple(score.mean for score in scores),
        pairs=tuple(
            _compare_pair(first, second, rows, scores)
            for first, second in combinations(range(len(tables)), 2)
        ),
    )


def _compare_pair(
    first: int, second: int, rows: Sequence[_DailyValues], scores: Sequence[RankCorrelation]
) -> PairAgreement:
    return PairAgreement(
        first=first,
        second=second,
        prediction_correlation=correlate_predictions(rows[first], rows[second]).mean,
        # 날짜별 값 둘의 상관이라 초과수익의 상관과 계산이 같다.
        co_movement=excess_correlation(scores[first].daily, scores[second].daily),
    )


def _align(tables: Sequence[PredictionTable]) -> list[dict[date, dict[Instrument, float]]]:
    """모든 표에 있는 날과, 그날 모든 표에 있는 종목만 남긴다. 종목의 순서도 같다."""
    for table in tables:
        if not isinstance(table, PredictionTable):
            raise TypeError(f"tables must hold PredictionTable, got {type(table).__name__}")
        if table.order is not None:
            raise ValueError("a combined table cannot be combined again")
    if len(tables) < 2:
        raise ValueError(f"need at least two tables, got {len(tables)}")
    names = {table.prediction_name for table in tables}
    if len(names) > 1:
        raise ValueError(f"tables must predict the same thing, got {sorted(names)}")
    aligned: list[dict[date, dict[Instrument, float]]] = [{} for _ in tables]
    for day in tables[0].days:
        if not all(day in table.days for table in tables):
            continue
        shared = [
            item for item in tables[0].on(day) if all(item in table.on(day) for table in tables)
        ]
        for rows, table in zip(aligned, tables, strict=True):
            rows[day] = {item: table.on(day)[item] for item in shared}
    if not aligned[0]:
        raise ValueError("tables have no day in common")
    return aligned


def _mean_rank(rows: Sequence[Mapping[Instrument, float]]) -> dict[Instrument, float]:
    scores = [rank_scores(list(row.values())) for row in rows]
    # 순위의 평균이 같은 종목이 실수 계산의 오차로 갈리면, 예측이 큰 것을 고르는 규칙이 빠진다.
    means = (round(statistics.fmean(own), _SCORE_DIGITS) for own in zip(*scores, strict=True))
    return dict(zip(rows[0], means, strict=True))


def _mean_value(rows: Sequence[Mapping[Instrument, float]]) -> dict[Instrument, float]:
    return {item: statistics.fmean(row[item] for row in rows) for item in rows[0]}


def _shared_returns(
    day: date, instruments: Mapping[Instrument, float], returns: Sequence[_DailyValues]
) -> dict[Instrument, float]:
    actual = {item: returns[0][day][item] for item in instruments}
    for other in returns[1:]:
        if not all(
            math.isclose(other[day][item], value, rel_tol=_SAME_RETURN, abs_tol=_SAME_RETURN)
            for item, value in actual.items()
        ):
            raise ValueError(f"the returns on {day} differ: the market data has changed")
    return actual
