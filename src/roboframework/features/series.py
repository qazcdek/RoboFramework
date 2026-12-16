"""통계량과 예측 대상의 입력과, 시장 거래일에 맞춘 가격.

@doc: knowledge/semantic/design/Features.md#3-입력과-가격
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise

from roboframework.market import Instrument, require_decimal


@dataclass(frozen=True, slots=True, init=False)
class DailySeries:
    """종목 하나의 날짜별 원주가 종가, 거래량, 주식 수 배율.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    days: tuple[date, ...]
    closes: tuple[float | None, ...]
    volumes: tuple[float | None, ...]
    share_factors: tuple[Fraction, ...]

    def __init__(
        self,
        *,
        days: Sequence[date],
        closes: Sequence[Decimal | None],
        volumes: Sequence[Decimal | None],
        share_factors: Sequence[Fraction],
    ) -> None:
        object.__setattr__(self, "days", tuple(days))
        object.__setattr__(self, "closes", _to_floats(closes, "close"))
        object.__setattr__(self, "volumes", _to_floats(volumes, "volume"))
        object.__setattr__(self, "share_factors", tuple(share_factors))
        _require_increasing_days(self.days, "days")
        if not (
            len(self.days) == len(self.closes) == len(self.volumes) == len(self.share_factors)
        ):
            raise ValueError("days, closes, volumes and share_factors must have the same length")
        for day, close, volume in zip(self.days, self.closes, self.volumes, strict=True):
            if (close is None) != (volume is None):
                raise ValueError(f"close and volume must be both given or both None on {day}")
        for factor in self.share_factors:
            if not isinstance(factor, Fraction):
                raise TypeError(f"share factor must be Fraction, got {type(factor).__name__}")
            if factor.numerator <= 0:
                raise ValueError(f"share factor must be positive, got {factor}")


class Calendar:
    """거래일과 그 번호.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    def __init__(self, trading_days: Sequence[date]) -> None:
        self.days = tuple(trading_days)
        _require_increasing_days(self.days, "trading_days")
        self._positions = {day: position for position, day in enumerate(self.days)}

    def position(self, day: date) -> int:
        """거래일의 번호. 거래일이 아니면 ValueError."""
        _require_day(day, "day")
        try:
            return self._positions[day]
        except KeyError:
            raise ValueError(f"{day} is not a trading day") from None


class AlignedSeries:
    """일별 자료를 시장 거래일의 번호에 맞춘 것.

    @doc: knowledge/semantic/design/Features.md#32-기준-가격과-수익률
    """

    def __init__(self, calendar: Calendar, series: DailySeries) -> None:
        size = len(calendar.days)
        self.closes: list[float | None] = [None] * size
        self.trading_values = [0.0] * size
        self._share_events: list[tuple[int, Fraction]] = []
        for day, close, volume, factor in zip(
            series.days, series.closes, series.volumes, series.share_factors, strict=True
        ):
            position = calendar.position(day)
            if close is not None and volume is not None:
                self.closes[position] = close
                self.trading_values[position] = close * volume
            if factor != 1:
                self._share_events.append((position, factor))
        # 그날이나 그 앞에서 거래가 있던 마지막 날의 번호. 없으면 -1이다.
        self.last_traded: list[int] = []
        last = -1
        for position, close in enumerate(self.closes):
            if close is not None:
                last = position
            self.last_traded.append(last)

    def return_between(self, start: int, end: int) -> float:
        """거래가 있던 두 날 사이의, 분할에 끊기지 않는 수익률."""
        before, after = self.closes[start], self.closes[end]
        if before is None or after is None:
            raise ValueError("returns need days with trading")
        if not self._share_events:
            return after / before - 1
        # 배율을 처음부터 누적하지 않아야 앞쪽 자료를 얼마나 넣었는지에 따라 값이 달라지지 않는다.
        factor = math.prod(
            (factor for position, factor in self._share_events if start < position <= end),
            start=Fraction(1),
        )
        return after * float(factor) / before - 1


def align_all(
    calendar: Calendar, series: Mapping[Instrument, DailySeries]
) -> dict[Instrument, AlignedSeries]:
    """종목별 자료를 검사하고 거래일에 맞춘다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """
    if not isinstance(series, Mapping):
        raise TypeError(f"series must be a mapping, got {type(series).__name__}")
    for instrument, item in series.items():
        if not isinstance(instrument, Instrument):
            raise TypeError(f"series keys must be Instrument, got {type(instrument).__name__}")
        if not isinstance(item, DailySeries):
            raise TypeError(f"series values must be DailySeries, got {type(item).__name__}")
    if len({instrument.market for instrument in series}) > 1:
        raise ValueError("series must be of one market")
    return {instrument: AlignedSeries(calendar, item) for instrument, item in series.items()}


def _to_floats(values: Sequence[Decimal | None], name: str) -> tuple[float | None, ...]:
    return tuple(None if value is None else _to_positive_float(value, name) for value in values)


def _to_positive_float(value: object, name: str) -> float:
    number = require_decimal(value, name)
    if number <= 0:
        raise ValueError(f"{name} must be positive, got {number}; use None without trading")
    return float(number)


def _require_day(value: object, name: str) -> None:
    # datetime은 date의 하위 클래스라서 따로 막아야 날짜에 시각이 섞이지 않는다.
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{name} must be date, got {type(value).__name__}")


def _require_increasing_days(days: Sequence[date], name: str) -> None:
    for day in days:
        _require_day(day, name)
    if any(later <= earlier for earlier, later in pairwise(days)):
        raise ValueError(f"{name} must be strictly increasing")
