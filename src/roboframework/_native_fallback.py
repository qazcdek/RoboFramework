"""Rust 확장 모듈이 없을 때 같은 결과를 내는 Python 구현.

@doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
"""

import math
import operator
from array import array

Window = tuple[
    int,
    tuple[int, ...],
    tuple[float | None, ...],
    tuple[float | None, ...],
    tuple[float | None, ...] | None,
    tuple[float | None, ...] | None,
    tuple[float | None, ...] | None,
]


class _Column:
    """한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다."""

    __slots__ = ("closes", "factors", "highs", "lows", "opens", "volumes")

    def __init__(self, count: int) -> None:
        self.closes = array("d", [0.0]) * count
        self.volumes = array("d", [0.0]) * count
        # 거의 모든 실험이 쓰지 않으므로 처음 필요할 때 만든다.
        self.opens = self.highs = self.lows = None
        self.factors: set[int] = set()

    def bars(self) -> tuple[array[float], array[float], array[float]]:
        if self.opens is None:
            empty = array("d", [0.0]) * len(self.closes)
            return empty, empty, empty
        return self.opens, self.highs, self.lows


class QuoteColumns:
    """모든 종목의 일별 값을 float 배열로 한 번 들고, 구간마다 잘라 검사해 준다.

    @doc: knowledge/semantic/design/Native.md#5-quotecolumns
    """

    def __init__(self, day_count: int) -> None:
        day_count = operator.index(day_count)
        if day_count < 0:
            raise ValueError(f"day_count must not be negative, got {day_count}")
        self._day_count = day_count
        self._columns: list[_Column] = []

    def add_column(self) -> int:
        """종목 열을 하나 더하고 그 번호를 돌려준다."""
        self._columns.append(_Column(self._day_count))
        return len(self._columns) - 1

    def put(self, column: int, position: int, close: float, volume: float) -> None:
        """그날의 종가와 거래량."""
        close, volume = _number(close, "close"), _number(volume, "volume")
        item, position = self._locate(column, position)
        item.closes[position] = close
        item.volumes[position] = volume

    def put_bars(self, column: int, position: int, open: float, high: float, low: float) -> None:
        """그날의 시가, 고가, 저가."""
        values = _number(open, "open"), _number(high, "high"), _number(low, "low")
        item, position = self._locate(column, position)
        if item.opens is None:
            empty = array("d", [0.0]) * self._day_count
            item.opens, item.highs, item.lows = empty, empty[:], empty[:]
        item.opens[position], item.highs[position], item.lows[position] = values

    def mark_factor(self, column: int, position: int) -> None:
        """그날 주식 수 배율이 1이 아님을 표시한다."""
        item, position = self._locate(column, position)
        item.factors.add(position)

    def window(self, first: int, stop: int, *, full_bars: bool = False) -> list[Window]:
        """first 이상 stop 미만인 날의, 행이 있는 열마다 잘라 검사한 값."""
        first, stop = operator.index(first), operator.index(stop)
        if not isinstance(full_bars, bool):
            raise TypeError(f"full_bars must be bool, got {type(full_bars).__name__}")
        if not 0 <= first <= stop <= self._day_count:
            raise ValueError(
                f"window must satisfy 0 <= first <= stop <= {self._day_count}, "
                f"got first={first}, stop={stop}"
            )
        result = []
        for index, item in enumerate(self._columns):
            closes = item.closes
            rows = tuple(i for i in range(first, stop) if closes[i] or i in item.factors)
            if not rows:
                continue
            prices = (
                _checked(rows, closes, closes, "close"),
                _checked(rows, closes, item.volumes, "volume"),
            )
            bars: tuple[tuple[float | None, ...] | None, ...] = (None, None, None)
            if full_bars:
                opens, highs, lows = item.bars()
                bars = (
                    _checked(rows, closes, opens, "open"),
                    _checked(rows, closes, highs, "high"),
                    _checked(rows, closes, lows, "low"),
                )
                _check_bar_order(rows, closes, opens, highs, lows)
            result.append((index, rows, *prices, *bars))
        return result

    def _locate(self, column: int, position: int) -> tuple[_Column, int]:
        column, position = operator.index(column), operator.index(position)
        if not 0 <= column < len(self._columns):
            raise IndexError(f"column out of range: {column} (there are {len(self._columns)})")
        if not 0 <= position < self._day_count:
            raise IndexError(
                f"position out of range: {position} (there are {self._day_count} days)"
            )
        return self._columns[column], position


def _number(value: object, name: str) -> float:
    # Decimal처럼 float로 바뀌는 다른 타입이 섞이지 않게 int와 float만 받는다.
    if not isinstance(value, int | float):
        raise TypeError(f"{name} must be int or float, got {type(value).__name__}")
    return float(value)


def _checked(
    rows: tuple[int, ...], closes: array[float], values: array[float], name: str
) -> tuple[float | None, ...]:
    picked: list[float | None] = []
    for i in rows:
        if not closes[i]:
            picked.append(None)
            continue
        value = values[i]
        if not (math.isfinite(value) and value > 0):
            raise ValueError(
                f"{name} must be positive and finite, got {value} on day {i}; "
                "use None without trading"
            )
        picked.append(value)
    return tuple(picked)


def _check_bar_order(
    rows: tuple[int, ...],
    closes: array[float],
    opens: array[float],
    highs: array[float],
    lows: array[float],
) -> None:
    for i in rows:
        close = closes[i]
        if not close:
            continue
        open_ = opens[i]
        if not lows[i] <= min(open_, close) <= max(open_, close) <= highs[i]:
            raise ValueError(f"open and close must be between low and high on day {i}")
