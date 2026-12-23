"""고르는 날마다 실제 주식 비중과 나란히 볼 켈리 참고 범위.

@doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
"""

import statistics
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from roboframework.features import MAX_STALE_DAYS
from roboframework.features.series import AlignedSeries, Calendar, align_all
from roboframework.market import Instrument
from roboframework.models import Calibration

from .market_data import PastMarketData

_VARIANCE_DAYS = 60


@dataclass(frozen=True, slots=True, kw_only=True)
class KellyReference:
    """고르는 날 하루의 실제 주식 비중과 참고 범위. 매매에는 쓰지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """

    day: date
    chosen_stock_share: float
    portfolio_stock_share: float | None
    lower: float | None
    upper: float | None
    premium: float | None
    error: float | None
    variance: float | None


def measure_kelly(
    data: PastMarketData,
    picks: Mapping[date, Mapping[Instrument, Decimal]],
    predictions: Mapping[date, Mapping[Instrument, float]],
    calibration: Calibration,
    *,
    horizon_days: int,
    stock_shares: Mapping[date, float],
) -> tuple[KellyReference, ...]:
    """고르는 날마다의 범위. picks는 고른 종목의 비중, stock_shares는 날마다의 전체 주식 비중이다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    if not picks:
        return ()
    days = sorted(picks)
    past = PastMarketData(data, days[-1])
    trading_days = past.trading_days()
    length = len(trading_days) - bisect_left(trading_days, days[0])
    length += _VARIANCE_DAYS + MAX_STALE_DAYS
    calendar = Calendar(trading_days[-length:])
    chosen = {instrument for weights in picks.values() for instrument in weights}
    series = {
        item: one for item, one in past.daily_series(length).items() if item in chosen
    }
    aligned = align_all(calendar, series)
    following = dict(zip(data.trading_days(), data.trading_days()[1:], strict=False))
    references = []
    for day in days:
        weights = picks[day]
        premium = error = variance = None
        lower = upper = 0.0
        if weights:
            row = predictions[day]
            errors = dict(
                zip(row, calibration.standard_errors(list(row.values())), strict=True)
            )
            premium = statistics.fmean(row[item] for item in weights)
            error = statistics.fmean(errors[item] for item in weights)
            daily = _basket_returns([aligned[item] for item in weights], calendar.position(day))
            if len(daily) > 1:
                variance = statistics.variance(daily) * horizon_days
            lower, upper = _range(premium, error, variance)
        references.append(
            KellyReference(
                day=day,
                chosen_stock_share=float(sum(weights.values(), Decimal(0))),
                portfolio_stock_share=stock_shares.get(following.get(day)),
                lower=lower,
                upper=upper,
                premium=premium,
                error=error,
                variance=variance,
            )
        )
    return tuple(references)


def _range(
    premium: float, error: float, variance: float | None
) -> tuple[float, float] | tuple[None, None]:
    if premium <= 0:
        return 0.0, 0.0
    if variance is None:
        return None, None
    risk = variance + error**2
    upper = min(1.0, premium / risk) if risk > 0 else 1.0
    return upper / 2, upper


def _basket_returns(stocks: Sequence[AlignedSeries], position: int) -> list[float]:
    """그날까지 60거래일의, 같은 비중으로 담은 묶음의 일수익률."""
    returns = []
    for now in range(max(position + 1 - _VARIANCE_DAYS, 1), position + 1):
        values = []
        for stock in stocks:
            previous = stock.last_traded[now - 1]
            if previous < 0:
                continue
            # 거래가 멈춘 날에는 보유한 값이 그대로다.
            is_traded = stock.closes[now] is not None
            values.append(stock.return_between(previous, now) if is_traded else 0.0)
        if values:
            returns.append(statistics.fmean(values))
    return returns
