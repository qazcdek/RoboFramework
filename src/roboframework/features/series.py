"""통계량과 예측 대상의 입력과, 시장 거래일에 맞춘 가격.

@doc: knowledge/semantic/design/Features.md#3-입력과-가격
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from types import MappingProxyType

from roboframework.market import Instrument, require_decimal

from .formula_text import EXTERNAL_INPUTS
from .fundamental_inputs import FUNDAMENTAL_INPUTS
from .windows import MAX_STALE_DAYS

_UNIT_SHARE_FACTOR = Fraction(1)
type _Labels = tuple[tuple[date, ...], tuple[Fraction, ...]]


@dataclass(frozen=True, slots=True)
class _Prealigned:
    """QuoteColumns.window_aligned 항목의 뒤 9개(맞춘 값)와, 그것을 맞춘 거래일 목록과 max_stale_days."""

    days: tuple[date, ...]
    max_stale_days: int
    values: tuple


@dataclass(frozen=True, slots=True, init=False)
class DailySeries:
    """종목 하나의 날짜별 원주가, 거래량, 주식 수 배율. 시가·고가·저가는 없을 수 있다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    days: tuple[date, ...]
    closes: tuple[float | None, ...]
    volumes: tuple[float | None, ...]
    share_factors: tuple[Fraction, ...]
    opens: tuple[float | None, ...] | None
    highs: tuple[float | None, ...] | None
    lows: tuple[float | None, ...] | None
    # 시세 밖의 입력(11.1)의 (이름, 날마다의 값). 이름순이고, 없으면 빈 튜플이다.
    external: tuple[tuple[str, tuple[float | None, ...]], ...] = field(default=(), repr=False)
    # 맞춘 결과. 비공개 생성 경로만 채우고, 비교와 표시에는 들지 않는다.
    _prealigned: _Prealigned | None = field(default=None, compare=False, repr=False)

    def __init__(
        self,
        *,
        days: Sequence[date],
        closes: Sequence[Decimal | None],
        volumes: Sequence[Decimal | None],
        share_factors: Sequence[Fraction],
        opens: Sequence[Decimal | None] | None = None,
        highs: Sequence[Decimal | None] | None = None,
        lows: Sequence[Decimal | None] | None = None,
        external: Mapping[str, Sequence[Decimal | None]] | None = None,
    ) -> None:
        object.__setattr__(self, "_prealigned", None)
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
        given = {"opens": opens, "highs": highs, "lows": lows}
        for name, values in given.items():
            prices = None if values is None else _to_floats(values, name.removesuffix("s"))
            object.__setattr__(self, name, prices)
        if any(values is not None for values in given.values()):
            self._check_full_bars()
        object.__setattr__(self, "external", _external(external, len(self.days)))

    def with_external(self, external: Mapping[str, Sequence[Decimal | None]]) -> "DailySeries":
        """시세 밖의 입력을 더한 같은 자료. 맞춘 결과는 그대로 들고 간다.

        @doc: knowledge/semantic/design/Features.md#118-dailyseries의-새-열
        """
        series = object.__new__(type(self))
        for name in DailySeries.__slots__:
            object.__setattr__(series, name, getattr(self, name))
        object.__setattr__(series, "external", _external(external, len(self.days)))
        return series

    @classmethod
    def _from_window(
        cls,
        window: tuple[
            int,
            tuple[int, ...],
            tuple[float | None, ...],
            tuple[float | None, ...],
            tuple[float | None, ...] | None,
            tuple[float | None, ...] | None,
            tuple[float | None, ...] | None,
        ],
        *,
        trading_days: Sequence[date],
        share_factors: Mapping[int, Fraction] | None = None,
        labels: _Labels | None = None,
    ) -> "DailySeries":
        """QuoteColumns.window가 검사를 마친 한 열로 만든다. 값을 다시 바꾸거나 검사하지 않는다.

        @doc: knowledge/semantic/design/Features.md#31-dailyseries
        """
        _, rows, closes, volumes, opens, highs, lows = window
        factors = {} if share_factors is None else share_factors
        for factor in factors.values():
            if not isinstance(factor, Fraction):
                raise TypeError(f"share factor must be Fraction, got {type(factor).__name__}")
            if factor.numerator <= 0:
                raise ValueError(f"share factor must be positive, got {factor}")
        if labels is None:
            labels = (
                tuple(trading_days[row] for row in rows),
                tuple(factors.get(row, _UNIT_SHARE_FACTOR) for row in rows),
            )
        window_days, window_factors = labels
        series = object.__new__(cls)
        for name, value in (
            ("days", window_days),
            ("closes", closes),
            ("volumes", volumes),
            ("share_factors", window_factors),
            ("opens", opens),
            ("highs", highs),
            ("lows", lows),
            ("external", ()),
            ("_prealigned", None),
        ):
            object.__setattr__(series, name, value)
        return series

    @classmethod
    def _from_window_aligned(
        cls,
        item: tuple,
        *,
        trading_days: Sequence[date],
        first: int,
        stop: int,
        max_stale_days: int,
        share_factors: Mapping[int, Fraction] | None = None,
        labels: _Labels | None = None,
    ) -> "DailySeries":
        """QuoteColumns.window_aligned의 한 열(16개 값)로 만든다. 행의 값을 다시 고르지 않는다.

        @doc: knowledge/semantic/design/Features.md#31-dailyseries
        """
        series = cls._from_window(item[:7], trading_days=trading_days, share_factors=share_factors, labels=labels)
        prealigned = _Prealigned(
            days=tuple(trading_days[first:stop]),
            max_stale_days=max_stale_days,
            values=tuple(item[7:]),
        )
        object.__setattr__(series, "_prealigned", prealigned)
        return series

    def _check_full_bars(self) -> None:
        if self.opens is None or self.highs is None or self.lows is None:
            raise ValueError("opens, highs and lows must be all given or all None")
        if not len(self.days) == len(self.opens) == len(self.highs) == len(self.lows):
            raise ValueError("opens, highs and lows must have the same length as days")
        for day, close, *prices in zip(
            self.days, self.closes, self.opens, self.highs, self.lows, strict=True
        ):
            if close is None and prices == [None, None, None]:
                continue
            if close is None or None in prices:
                raise ValueError(f"open, high, low and close must be all given or all None on {day}")
            open_, high, low = prices
            if not low <= min(open_, close) <= max(open_, close) <= high:
                raise ValueError(f"open and close must be between low and high on {day}")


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

    # 미리 구한 일수익률. 맞춘 결과를 쓸 때만 있고, StockTrack이 다시 계산하지 않고 쓴다.
    known_returns: list[float | None] | None = None
    # 시세 밖의 입력(11.1)을 거래일에 맞춘 것. 이름 → 날마다의 값.
    external: Mapping[str, list[float | None]] = MappingProxyType({})

    def __init__(self, calendar: Calendar, series: DailySeries) -> None:
        size = len(calendar.days)
        self.closes: list[float | None] = [None] * size
        self.volumes: list[float | None] = [None] * size
        self.trading_values = [0.0] * size
        self.opens = _align(calendar, series.days, series.opens)
        self.highs = _align(calendar, series.days, series.highs)
        self.lows = _align(calendar, series.days, series.lows)
        self.external = _align_external(calendar, series)
        self._share_events: list[tuple[int, Fraction]] = []
        for day, close, volume, factor in zip(
            series.days, series.closes, series.volumes, series.share_factors, strict=True
        ):
            position = calendar.position(day)
            if close is not None and volume is not None:
                self.closes[position] = close
                self.volumes[position] = volume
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
        return self.change_of_price(before, after, start, end)

    def change_of_price(self, before: float, after: float, start: int, end: int) -> float:
        """start일의 가격 before에서 end일의 가격 after까지의, 분할에 끊기지 않는 수익률."""
        if not self._share_events:
            return after / before - 1
        # 배율을 처음부터 누적하지 않아야 앞쪽 자료를 얼마나 넣었는지에 따라 값이 달라지지 않는다.
        factor = math.prod(
            (factor for position, factor in self._share_events if start < position <= end),
            start=Fraction(1),
        )
        return after * float(factor) / before - 1


    @classmethod
    def _from_prealigned(cls, values: tuple, share_events: list[tuple[int, Fraction]]) -> "AlignedSeries":
        """맞춘 9개 값으로 만든다. 다시 계산하지 않는다."""
        closes, volumes, trading_values, last_traded, _, returns, opens, highs, lows = values
        aligned = object.__new__(cls)
        aligned.closes = closes
        aligned.volumes = volumes
        aligned.trading_values = trading_values
        aligned.last_traded = last_traded
        aligned.opens, aligned.highs, aligned.lows = opens, highs, lows
        aligned._share_events = share_events
        aligned.known_returns = returns
        return aligned

    @property
    def share_event_days(self) -> list[int]:
        """배율이 1이 아닌 날의 번호. 이른 날부터다."""
        return [position for position, _ in self._share_events]

    def share_scales(self) -> list[float]:
        """첫날 앞의 1주가 그날 몇 주가 되었는지."""
        events = dict(self._share_events)
        scale = Fraction(1)
        scales = []
        for position in range(len(self.closes)):
            scale *= events.get(position, 1)
            scales.append(float(scale))
        return scales


def _align(
    calendar: Calendar, days: Sequence[date], values: Sequence[float | None] | None
) -> list[float | None] | None:
    if values is None:
        return None
    aligned: list[float | None] = [None] * len(calendar.days)
    for day, value in zip(days, values, strict=True):
        aligned[calendar.position(day)] = value
    return aligned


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
    return {instrument: _aligned(calendar, item) for instrument, item in series.items()}


def _aligned(calendar: Calendar, series: DailySeries) -> AlignedSeries:
    """든 결과가 이 거래일 목록과 max_stale_days에 맞춘 것이면 쓰고, 아니면 계산한다."""
    prealigned = series._prealigned
    if prealigned is not None and prealigned.max_stale_days == MAX_STALE_DAYS and (
        prealigned.days is calendar.days or prealigned.days == calendar.days
    ):
        # 맞춘 거래일이 같으므로 거래일 번호도 같다. 배율이 1이 아닌 날은 드물다.
        events = [
            (calendar.position(day), factor)
            for day, factor in zip(series.days, series.share_factors, strict=True)
            if factor != 1
        ]
        if [position for position, _ in events] == list(prealigned.values[4]):
            aligned = AlignedSeries._from_prealigned(prealigned.values, events)
            aligned.external = _align_external(calendar, series)
            return aligned
    return AlignedSeries(calendar, series)


def _align_external(calendar: Calendar, series: DailySeries) -> Mapping[str, list[float | None]]:
    if not series.external:
        return MappingProxyType({})
    return MappingProxyType(
        {name: _align(calendar, series.days, values) for name, values in series.external}
    )


def _external(
    value: Mapping[str, Sequence[Decimal | None]] | None, size: int
) -> tuple[tuple[str, tuple[float | None, ...]], ...]:
    """시세 밖의 입력을 검사해 이름순의 튜플로. 값은 0이거나 음수일 수 있고, 빈값은 None이다."""
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise TypeError(f"external must be a mapping, got {type(value).__name__}")
    columns = []
    for name in sorted(value):
        if name not in EXTERNAL_INPUTS and name not in FUNDAMENTAL_INPUTS:
            allowed = ", ".join([*EXTERNAL_INPUTS, *sorted(FUNDAMENTAL_INPUTS)])
            raise ValueError(f"unknown external input {name!r}; allowed: {allowed}")
        values = tuple(
            None if item is None else float(require_decimal(item, name)) for item in value[name]
        )
        if len(values) != size:
            raise ValueError(f"external input {name} must have the same length as days")
        columns.append((name, values))
    return tuple(columns)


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
