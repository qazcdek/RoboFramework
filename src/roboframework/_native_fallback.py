"""Rust 확장 모듈이 없을 때 같은 결과를 내는 Python 구현.

@doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
"""

import math
import operator
from array import array
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction

Window = tuple[
    int,
    tuple[int, ...],
    tuple[float | None, ...],
    tuple[float | None, ...],
    tuple[float | None, ...] | None,
    tuple[float | None, ...] | None,
    tuple[float | None, ...] | None,
]

Aligned = tuple[
    list[float | None],
    list[float | None],
    list[float],
    list[int],
    list[int],
    list[float | None],
    list[float | None] | None,
    list[float | None] | None,
    list[float | None] | None,
]

_RATIO_PART_LIMIT = 1 << 63
_RATIO_LIMIT = 1 << 126
# allocate_shares의 주식 수 한계. Rust 구현이 i128로 세기 때문이다.
_SHARE_LIMIT = 1 << 127


def quote_window_labels(
    rows: tuple[int, ...],
    days: Sequence[date],
    unit_factor: Fraction,
    factors: Mapping[int, Fraction] | None = None,
) -> tuple[tuple[date, ...], tuple[Fraction, ...]]:
    """원래 행 번호로 날짜와 배율을 고른다.

    @doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
    """
    dates = tuple(days[row] for row in rows)
    ratios = (unit_factor,) * len(rows) if factors is None else tuple(
        factors.get(row, unit_factor) for row in rows
    )
    return dates, ratios


class _Column:
    """한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다."""

    __slots__ = ("closes", "factors", "highs", "lows", "opens", "ratios", "volumes")

    def __init__(self, count: int) -> None:
        self.closes = array("d", [0.0]) * count
        self.volumes = array("d", [0.0]) * count
        # 거의 모든 실험이 쓰지 않으므로 처음 필요할 때 만든다.
        self.opens = self.highs = self.lows = None
        self.factors: set[int] = set()
        # put_factor로 넣은 배율의 값. window_aligned가 쓴다.
        self.ratios: dict[int, Fraction] = {}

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

    def put_factor(self, column: int, position: int, numerator: int, denominator: int) -> None:
        """그날 배율의 값을 넣고 표시한다."""
        ratio = Fraction(_ratio_part(numerator, "numerator"), _ratio_part(denominator, "denominator"))
        item, position = self._locate(column, position)
        item.factors.add(position)
        item.ratios[position] = ratio

    def window_aligned(
        self, first: int, stop: int, *, max_stale_days: int, full_bars: bool = False
    ) -> list[tuple]:
        """열마다 window의 항목 7개 뒤에 [first, stop)을 거래일 0부터로 보고 맞춘 값 9개를 붙인 것."""
        max_stale_days = _stale_days(max_stale_days)
        result = []
        for index, rows, closes, volumes, opens, highs, lows in self.window(
            first, stop, full_bars=full_bars
        ):
            item = self._columns[index]
            events = []
            for row in rows:
                if row not in item.factors:
                    continue
                if row not in item.ratios:
                    raise ValueError(
                        f"share factor on day {row} was marked without its value; use put_factor"
                    )
                events.append((row - first, item.ratios[row]))
            positions = [row - first for row in rows]
            aligned = _align(stop - first, positions, closes, volumes, events, max_stale_days)
            bars = tuple(
                None if values is None else _spread(stop - first, positions, values)
                for values in (opens, highs, lows)
            )
            result.append((index, rows, closes, volumes, opens, highs, lows, *aligned, *bars))
        return result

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


def align_columns(
    size: int,
    positions: Sequence[int],
    closes: Sequence[float | None],
    volumes: Sequence[float | None],
    share_events: Iterable[tuple[int, int, int]],
    *,
    max_stale_days: int,
    opens: Sequence[float | None] | None = None,
    highs: Sequence[float | None] | None = None,
    lows: Sequence[float | None] | None = None,
) -> Aligned:
    """종목 하나의 행을 길이 size인 거래일에 맞추고 일수익률을 구한다.

    @doc: knowledge/semantic/design/Native.md#62-align_columns
    """
    size = operator.index(size)
    if size < 0:
        raise ValueError(f"size must not be negative, got {size}")
    max_stale_days = _stale_days(max_stale_days)
    positions = _increasing_positions(positions, size, "positions")
    closes = _optional_numbers(closes, "close")
    volumes = _optional_numbers(volumes, "volume")
    if not len(closes) == len(volumes) == len(positions):
        raise ValueError("positions, closes and volumes must have the same length")
    events: list[tuple[int, Fraction]] = []
    for position, numerator, denominator in share_events:
        position = operator.index(position)
        if not 0 <= position < size:
            raise ValueError(f"share event day out of range: {position}")
        if events and events[-1][0] >= position:
            raise ValueError("share event days must be strictly increasing")
        ratio = Fraction(_ratio_part(numerator, "numerator"), _ratio_part(denominator, "denominator"))
        events.append((position, ratio))
    bars = []
    for values, name in ((opens, "open"), (highs, "high"), (lows, "low")):
        if values is None:
            bars.append(None)
            continue
        values = _optional_numbers(values, name)
        if len(values) != len(positions):
            raise ValueError(f"{name}s must have the same length as positions")
        bars.append(_spread(size, positions, values))
    return (*_align(size, positions, closes, volumes, events, max_stale_days), *bars)


def _align(
    size: int,
    positions: Sequence[int],
    closes: Sequence[float | None],
    volumes: Sequence[float | None],
    events: Sequence[tuple[int, Fraction]],
    max_stale_days: int,
) -> tuple[list[float | None], list[float | None], list[float], list[int], list[int], list[float | None]]:
    """AlignedSeries와 StockTrack.returns를 만드는 일과 같은 순서로 계산한다."""
    aligned_closes: list[float | None] = [None] * size
    aligned_volumes: list[float | None] = [None] * size
    trading_values = [0.0] * size
    for position, close, volume in zip(positions, closes, volumes, strict=True):
        if close is not None and volume is not None:
            aligned_closes[position] = close
            aligned_volumes[position] = volume
            trading_values[position] = close * volume
    last_traded = []
    last = -1
    for position, close in enumerate(aligned_closes):
        if close is not None:
            last = position
        last_traded.append(last)
    returns: list[float | None] = []
    for position, after in enumerate(aligned_closes):
        start = _reference(last_traded, position - 1, max_stale_days)
        if after is None or start is None:
            returns.append(None)
            continue
        before = aligned_closes[start]
        if not events:
            returns.append(after / before - 1)
            continue
        factor = Fraction(1)
        for day, ratio in events:
            if start < day <= position:
                factor *= ratio
                if factor.numerator >= _RATIO_LIMIT or factor.denominator >= _RATIO_LIMIT:
                    raise ValueError("the product of share factors is too large (2**126 or more)")
        returns.append(after * float(factor) / before - 1)
    days = [day for day, _ in events]
    return aligned_closes, aligned_volumes, trading_values, last_traded, days, returns


def _reference(last_traded: Sequence[int], position: int, max_stale_days: int) -> int | None:
    if position < 0:
        return None
    last = last_traded[position]
    return None if last < 0 or position - last > max_stale_days else last


def _spread(
    size: int, positions: Sequence[int], values: Sequence[float | None]
) -> list[float | None]:
    spread: list[float | None] = [None] * size
    for position, value in zip(positions, values, strict=True):
        spread[position] = value
    return spread


def _stale_days(days: int) -> int:
    days = operator.index(days)
    if days < 0:
        raise ValueError(f"max_stale_days must not be negative, got {days}")
    return days


def _ratio_part(value: object, name: str) -> int:
    if not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if not 1 <= value < _RATIO_PART_LIMIT:
        raise ValueError(f"{name} must be at least 1 and below 2**63, got {value}")
    return int(value)


def _increasing_positions(values: Iterable[int], size: int, name: str) -> list[int]:
    positions: list[int] = []
    for value in values:
        position = operator.index(value)
        if not 0 <= position < size:
            raise ValueError(f"{name} must be in [0, {size}), got {position}")
        if positions and positions[-1] >= position:
            raise ValueError(f"{name} must be strictly increasing")
        positions.append(position)
    return positions


def _optional_numbers(values: Iterable[float | None], name: str) -> list[float | None]:
    return [None if value is None else _number(value, name) for value in values]


type Rates = tuple[Decimal, Decimal, Decimal]


def allocate_shares(
    precision: int,
    cash: Decimal,
    holdings: Sequence[int],
    prices: Sequence[Decimal],
    weights: Sequence[Decimal],
    kept: Sequence[bool],
    skip_threshold: Decimal,
    costs: Rates | None,
) -> tuple[list[tuple[int, int]], Decimal, Decimal]:
    """목표 비중을 정수 주식 수와 매매 수량으로 바꾼다(allocator._rebalance를 번호로).

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    precision = operator.index(precision)
    if precision < 1:
        raise ValueError(f"precision must be positive, got {precision}")
    cash = _not_negative(cash, "cash")
    skip_threshold = _not_negative(skip_threshold, "skip_threshold")
    rates = None if costs is None else _rates(costs)
    held = [_share_count(value) for value in holdings]
    quotes = [_positive_price(value) for value in prices]
    wanted_weights = [_not_negative(value, "weight") for value in weights]
    flags = [_flag(value) for value in kept]
    if not len(held) == len(quotes) == len(wanted_weights) == len(flags):
        raise ValueError("holdings, prices, weights and kept must have the same length")
    with localcontext(prec=precision, rounding=ROUND_HALF_EVEN):
        value = cash + sum((h * p for h, p in zip(held, quotes, strict=True)), Decimal(0))
        sells: list[tuple[int, int]] = []
        buys: list[tuple[int, int]] = []
        for index, holding in enumerate(held):
            # 그대로 둘 종목은 시가에서 비중이 달라졌어도 되돌리지 않는다.
            if flags[index] and holding > 0:
                continue
            delta = _desired_shares(
                wanted_weights[index], holding, quotes[index], value, skip_threshold
            ) - holding
            if delta < 0:
                sells.append((index, -delta))
            elif delta > 0:
                buys.append((index, delta))
        budget, sell_cost = _sell(sells, quotes, rates, cash)
        bought, spent, buy_cost = _buy(buys, quotes, rates, budget)
        trades = [(index, -quantity) for index, quantity in sells] + bought
        return trades, sell_cost + buy_cost, budget - spent


def _desired_shares(
    weight: Decimal, holding: int, price: Decimal, value: Decimal, skip_threshold: Decimal
) -> int:
    if weight == 0:
        return 0
    target_amount = weight * value
    if abs(target_amount - holding * price) < skip_threshold * value:
        return holding
    shares = int(target_amount // price)
    if shares >= _SHARE_LIMIT:
        raise ValueError("the share count is 2**127 or more")
    return shares


def _sell_cost(quantity: int, price: Decimal, rates: Rates | None) -> Decimal:
    if rates is None:
        return Decimal(0)
    rate = rates[1] + rates[2]
    return quantity * price * rate


def _buy_cost(quantity: int, price: Decimal, rates: Rates | None) -> Decimal:
    if quantity == 0 or rates is None:
        return Decimal(0)
    return quantity * price * rates[0]


def _outlay(quantity: int, price: Decimal, rates: Rates | None) -> Decimal:
    return quantity * price + _buy_cost(quantity, price, rates)


def _sell(
    sells: Sequence[tuple[int, int]], prices: Sequence[Decimal], rates: Rates | None, cash: Decimal
) -> tuple[Decimal, Decimal]:
    budget = cash
    total_cost = Decimal(0)
    for index, quantity in sells:
        price = prices[index]
        cost = _sell_cost(quantity, price, rates)
        budget += quantity * price - cost
        total_cost += cost
    if budget < 0:
        raise ValueError(f"sell costs exceed sell proceeds and KRW cash by {-budget}")
    return budget, total_cost


def _buy(
    wanted: Sequence[tuple[int, int]],
    prices: Sequence[Decimal],
    rates: Rates | None,
    budget: Decimal,
) -> tuple[list[tuple[int, int]], Decimal, Decimal]:
    needs = [_outlay(quantity, prices[index], rates) for index, quantity in wanted]
    total_need = sum(needs, Decimal(0))
    if total_need <= budget:
        bought = list(wanted)
    else:
        bought = []
        for (index, quantity), need in zip(wanted, needs, strict=True):
            # 내림으로 나눠 매수마다의 예산을 더해도 매수 예산을 넘지 않게 한다.
            with localcontext(rounding=ROUND_FLOOR):
                share = budget * need / total_need
            bought.append(
                (index, _largest_affordable(prices[index], quantity, share, rates))
            )
    bought = [(index, quantity) for index, quantity in bought if quantity > 0]
    spent = Decimal(0)
    total_cost = Decimal(0)
    for index, quantity in bought:
        cost = _buy_cost(quantity, prices[index], rates)
        spent += quantity * prices[index] + cost
        total_cost += cost
    return bought, spent, total_cost


def _largest_affordable(price: Decimal, limit: int, budget: Decimal, rates: Rates | None) -> int:
    low, high = 0, limit
    while low < high:
        middle = (low + high + 1) // 2
        if _outlay(middle, price, rates) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


def _decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite, got {value}")
    return value


def _not_negative(value: object, name: str) -> Decimal:
    number = _decimal(value, name)
    if number < 0:
        raise ValueError(f"{name} must not be negative, got {value}")
    return number


def _positive_price(value: object) -> Decimal:
    price = _decimal(value, "price")
    if price <= 0:
        raise ValueError("price must be positive")
    return price


def _rates(costs: object) -> Rates:
    if not isinstance(costs, tuple):
        raise TypeError("costs must be a tuple of three Decimal or None")
    if len(costs) != 3:
        raise ValueError("costs must hold three rates")
    names = ("buy_fee_rate", "sell_fee_rate", "sell_tax_rate")
    buy, fee, tax = (_not_negative(rate, name) for rate, name in zip(costs, names, strict=True))
    return buy, fee, tax


def _share_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"holdings must hold int, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"holdings must not be negative, got {value}")
    if value >= _SHARE_LIMIT:
        raise ValueError(f"holding {value} is too large")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"kept must hold bool, got {type(value).__name__}")
    return value
