"""그날 뒤의 자료로 예측 대상을 계산한다. 학습과 평가의 정답으로만 쓴다.

@doc: knowledge/semantic/design/Features.md#5-예측-대상
"""

import statistics
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date
from typing import cast

from roboframework.market import Instrument

from .series import AlignedSeries, Calendar, DailySeries, align_all
from .windows import PREDICTION_DAYS

# 하루의 가격 제한은 30%이고, 호가 단위로 내리면 이보다 조금 낮은 곳에서 멈춘다.
_LOCKED_RISE = 0.29

type _Answer = Callable[[AlignedSeries, int, int], float]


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
    return _compute(trading_days, series, universes, horizon_days, horizon_days, _close_return)


def compute_future_open_returns(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    universes: Mapping[date, Collection[Instrument]],
    *,
    horizon_days: int,
) -> dict[date, dict[Instrument, float]]:
    """다음 거래일 시가에 사서 horizon_days 뒤의 시가에 판 수익률. 살 수 없던 종목은 0이다.

    @doc: knowledge/semantic/design/Features.md#51-다음-날-시가에서-재는-예측-대상
    """
    return _compute(trading_days, series, universes, horizon_days, horizon_days + 1, _open_return)


def _compute(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    universes: Mapping[date, Collection[Instrument]],
    horizon_days: int,
    answer_days: int,
    answer: _Answer,
) -> dict[date, dict[Instrument, float]]:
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
        end = start + answer_days
        if end >= len(calendar.days):
            raise ValueError(f"{day} has fewer than {answer_days} trading days after it")
        returns: dict[Instrument, float] = {}
        for instrument in universe:
            if instrument not in aligned:
                raise ValueError(f"{instrument} of the universe on {day} has no series")
            if aligned[instrument].closes[start] is None:
                raise ValueError(f"an instrument of the universe did not trade on {day}")
            returns[instrument] = answer(aligned[instrument], start, end)
        results[day] = returns
    return results


def _close_return(aligned: AlignedSeries, start: int, end: int) -> float:
    return aligned.return_between(start, aligned.last_traded[end])


def _open_return(aligned: AlignedSeries, start: int, end: int) -> float:
    """start의 다음 날 시가부터 end의 시가까지."""
    opens, highs, lows = aligned.opens, aligned.highs, aligned.lows
    if opens is None or highs is None or lows is None:
        raise ValueError("returns from the next open need opens, highs and lows")
    buy = start + 1
    bought = opens[buy]
    if bought is None or _is_locked_up(aligned, buy, bought):
        return 0.0
    sold = opens[end]
    if sold is not None:
        return aligned.change_of_price(bought, sold, buy, end)
    # 파는 날에 거래가 없으면 마지막으로 거래된 가격에 묶여 있다.
    last = aligned.last_traded[end]
    return aligned.change_of_price(bought, cast(float, aligned.closes[last]), buy, last)


def _is_locked_up(aligned: AlignedSeries, position: int, price: float) -> bool:
    """전날보다 상한가만큼 오른 한 가격으로만 거래되어, 사려 해도 살 수 없던 날이면 참."""
    if aligned.highs[position] != price or aligned.lows[position] != price:
        return False
    before = aligned.closes[position - 1]
    return (
        before is not None
        and aligned.change_of_price(before, price, position - 1, position) >= _LOCKED_RISE
    )
