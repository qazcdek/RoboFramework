"""그날까지의 자료만으로 종목군과 통계량을 계산한다.

@doc: knowledge/semantic/design/Features.md#4-종목군과-통계량
"""

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal

from roboframework.market import AssetClass, Instrument, require_decimal

from .series import AlignedSeries, Calendar, DailySeries, align_all
from .windows import (
    MAX_STALE_DAYS,
    MIN_DAILY_RETURNS,
    MOMENTUM_DAYS,
    MOMENTUM_FEATURE,
    PREDICTION_CALENDAR_DAYS,
    RECENT_DAYS,
    RECENT_RETURN_FEATURE,
    RISK_FREE_FEATURE,
    TRADING_VALUE_DAYS,
    TRADING_VALUE_FEATURE,
    UNIVERSE_RETURN_FEATURE,
    UNIVERSE_SIZE,
    VOLATILITY_DAYS,
    VOLATILITY_FEATURE,
)


def compute_features(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    *,
    rates: Mapping[date, Decimal] | None = None,
) -> dict[date, dict[Instrument, dict[str, float]]]:
    """날마다 종목군을 고르고 종목군의 통계량을 계산한다. 하루의 키가 그날의 종목군이다.

    @doc: knowledge/semantic/design/Features.md#41-compute_features
    """
    calendar = Calendar(trading_days)
    positions = {day: calendar.position(day) for day in days}
    risk_free = {} if rates is None else {day: _risk_free(rates, day) for day in positions}
    histories = [
        (instrument, _History(aligned))
        for instrument, aligned in align_all(calendar, series).items()
        if instrument.asset_class is AssetClass.STOCK
    ]
    # 종목 코드로 먼저 줄을 세워 두면, 안정 정렬이라 거래대금이 같을 때 코드 순서가 남는다.
    histories.sort(key=lambda item: item[0].symbol)
    return {
        day: _compute_day(histories, position, risk_free.get(day, {}))
        for day, position in positions.items()
    }


class _History:
    """종목 하나의 날짜별 일수익률과, 창마다 다시 세지 않게 쌓아 둔 개수."""

    def __init__(self, aligned: AlignedSeries) -> None:
        self._aligned = aligned
        self._returns: list[float | None] = []
        self._return_counts = [0]
        for position, close in enumerate(aligned.closes):
            previous = self._reference(position - 1)
            value = None
            if close is not None and previous is not None:
                value = aligned.return_between(previous, position)
            self._returns.append(value)
            self._return_counts.append(self._return_counts[-1] + (value is not None))

    def is_eligible(self, position: int) -> bool:
        """그날 거래가 있었고 모든 통계량을 계산할 수 있으면 참."""
        start = max(position + 1 - VOLATILITY_DAYS, 0)
        return (
            self._aligned.closes[position] is not None
            and self._reference(position - MOMENTUM_DAYS) is not None
            and self._reference(position - RECENT_DAYS) is not None
            and self._return_counts[position + 1] - self._return_counts[start]
            >= MIN_DAILY_RETURNS
        )

    def trading_value(self, position: int) -> float:
        """거래가 없던 날을 0원으로 센 평균 거래대금."""
        window = self._aligned.trading_values[position + 1 - TRADING_VALUE_DAYS : position + 1]
        return math.fsum(window) / TRADING_VALUE_DAYS

    def features(self, position: int, trading_value: float) -> dict[str, float]:
        """계산할 수 있는 날의 통계량."""
        oldest = self._reference(position - MOMENTUM_DAYS)
        recent = self._reference(position - RECENT_DAYS)
        if oldest is None or recent is None:
            raise ValueError("features need an eligible day")
        window = self._returns[position + 1 - VOLATILITY_DAYS : position + 1]
        return {
            MOMENTUM_FEATURE: self._aligned.return_between(oldest, recent),
            RECENT_RETURN_FEATURE: self._aligned.return_between(recent, position),
            VOLATILITY_FEATURE: _sample_deviation([item for item in window if item is not None]),
            TRADING_VALUE_FEATURE: trading_value,
        }

    def momentum_to_date(self, position: int) -> float:
        """최근 한 달을 빼지 않은, 6개월 전부터 그날까지의 수익률."""
        oldest = self._reference(position - MOMENTUM_DAYS)
        if oldest is None:
            raise ValueError("features need an eligible day")
        return self._aligned.return_between(oldest, position)

    def _reference(self, position: int) -> int | None:
        """기준일의 번호. 너무 오래됐거나 없으면 None."""
        if position < 0:
            return None
        last = self._aligned.last_traded[position]
        return None if last < 0 or position - last > MAX_STALE_DAYS else last


def _compute_day(
    histories: Sequence[tuple[Instrument, _History]],
    position: int,
    risk_free: Mapping[str, float],
) -> dict[Instrument, dict[str, float]]:
    candidates = [
        (history.trading_value(position), instrument, history)
        for instrument, history in histories
        if history.is_eligible(position)
    ]
    candidates.sort(key=lambda item: item[0], reverse=True)
    universe = candidates[:UNIVERSE_SIZE]
    if not universe:
        return {}
    average = statistics.fmean(history.momentum_to_date(position) for _, _, history in universe)
    shared = {UNIVERSE_RETURN_FEATURE: average, **risk_free}
    return {
        instrument: history.features(position, trading_value) | shared
        for trading_value, instrument, history in universe
    }


def _risk_free(rates: Mapping[date, Decimal], day: date) -> dict[str, float]:
    """그날 알려진 연이율(%)로 예측 기간 동안 얻는 수익률."""
    if not isinstance(rates, Mapping):
        raise TypeError(f"rates must be a mapping, got {type(rates).__name__}")
    if day not in rates:
        raise ValueError(f"no risk-free rate on {day}")
    rate = require_decimal(rates[day], "risk-free rate")
    return {RISK_FREE_FEATURE: float(rate * PREDICTION_CALENDAR_DAYS / (100 * 365))}


def _sample_deviation(values: Sequence[float]) -> float:
    mean = statistics.fmean(values)
    return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))
