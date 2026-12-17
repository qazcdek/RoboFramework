"""이미 적은 여러 예측 표를 견주고, 순위로 같은 무게로 합친다.

@doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations, groupby

from roboframework.market import Instrument
from roboframework.models import RankCorrelation, correlate_predictions
from roboframework.models._ranks import rank_scores

from .metrics import excess_correlation
from .predictions import PredictionTable

# 같은 시세에서 나온 실제 수익률로 보는 차이.
_SAME_RETURN = 1e-9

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
    """순서는 순위의 평균으로, 크기는 순위마다의 예측의 평균으로 정한 예측 표.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    aligned = _align(tables)
    return PredictionTable(
        prediction_name=tables[0].prediction_name,
        days={day: _combine_day([rows[day] for rows in aligned]) for day in aligned[0]},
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


def _combine_day(rows: Sequence[Mapping[Instrument, float]]) -> dict[Instrument, float]:
    if not rows[0]:
        return {}
    scores = [rank_scores(list(row.values())) for row in rows]
    averages = dict(
        zip(rows[0], (statistics.fmean(own) for own in zip(*scores, strict=True)), strict=True)
    )
    sizes = [
        statistics.fmean(place)
        for place in zip(*(sorted(row.values()) for row in rows), strict=True)
    ]
    combined: dict[Instrument, float] = {}
    for _, group in groupby(sorted(averages, key=averages.__getitem__), key=averages.__getitem__):
        tied = list(group)
        size = statistics.fmean(sizes[len(combined) : len(combined) + len(tied)])
        combined |= dict.fromkeys(tied, size)
    # 표의 종목 순서를 지켜, 모델 하나의 표와 같은 모양이 되게 한다.
    return {item: combined[item] for item in averages}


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
