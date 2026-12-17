"""그날 뒤의 자료로 예측 대상을 계산한다. 학습과 평가의 정답으로만 쓴다.

@doc: knowledge/semantic/design/Features.md#5-예측-대상
"""

import statistics
from collections.abc import Collection, Mapping, Sequence
from datetime import date

from roboframework.market import Instrument

from .series import AlignedSeries, Calendar, DailySeries, align_all
from .windows import PREDICTION_DAYS


def compute_future_excess_returns(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    universes: Mapping[date, Collection[Instrument]],
) -> dict[date, dict[Instrument, float]]:
    """앞으로의 수익률에서 그날 종목군의 평균을 뺀다. 거래가 끊긴 종목도 빼지 않는다.

    @doc: knowledge/semantic/design/Features.md#5-예측-대상
    """
    return to_excess_returns(compute_future_returns(trading_days, series, universes))


def to_excess_returns(
    returns: Mapping[date, Mapping[Instrument, float]],
) -> dict[date, dict[Instrument, float]]:
    """날마다 종목군의 평균을 뺀다.

    @doc: knowledge/semantic/design/Features.md#5-예측-대상
    """
    results: dict[date, dict[Instrument, float]] = {}
    for day, row in returns.items():
        mean = statistics.fmean(row.values()) if row else 0.0
        results[day] = {instrument: value - mean for instrument, value in row.items()}
    return results


def compute_future_returns(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    universes: Mapping[date, Collection[Instrument]],
    *,
    horizon_days: int = PREDICTION_DAYS,
) -> dict[date, dict[Instrument, float]]:
    """종목군의 앞으로의 수익률. 거래가 끊긴 종목도 빼지 않는다.

    @doc: knowledge/semantic/design/Features.md#5-예측-대상
    """
    if isinstance(horizon_days, bool) or not isinstance(horizon_days, int):
        raise TypeError(f"horizon_days must be int, got {type(horizon_days).__name__}")
    if horizon_days < 1:
        raise ValueError(f"horizon_days must be at least 1, got {horizon_days}")
    calendar = Calendar(trading_days)
    if not isinstance(universes, Mapping):
        raise TypeError(f"universes must be a mapping, got {type(universes).__name__}")
    aligned = align_all(calendar, series)
    results: dict[date, dict[Instrument, float]] = {}
    for day, universe in universes.items():
        start = calendar.position(day)
        end = start + horizon_days
        if end >= len(calendar.days):
            raise ValueError(f"{day} has fewer than {horizon_days} trading days after it")
        returns: dict[Instrument, float] = {}
        for instrument in universe:
            if instrument not in aligned:
                raise ValueError(f"{instrument} of the universe on {day} has no series")
            returns[instrument] = _future_return(aligned[instrument], start, end, day)
        results[day] = returns
    return results


def _future_return(aligned: AlignedSeries, start: int, end: int, day: date) -> float:
    if aligned.closes[start] is None:
        raise ValueError(f"an instrument of the universe did not trade on {day}")
    return aligned.return_between(start, aligned.last_traded[end])
