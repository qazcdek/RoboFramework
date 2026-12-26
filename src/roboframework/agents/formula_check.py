"""수집 카드의 식을 코드로 본다: 문법, 값의 크기에 기댐, 늘 같은 값인 부분식, 떼어 낸 앞 부호.

식을 하나로 맞추면 맨 바깥의 부호와 배율이 떨어진다(Features.md 9.4). 그래서 적힌 식과 맞춘 식의 값을 지어낸
여러 종목의 시세로 계산해 견주어 부호를 알고, 같은 계산으로 어느 날 어느 종목에서도 값이 같은 부분식을 찾는다.
지어낸 시세는 고정한 씨앗으로 만들어 언제나 같고, 종목마다 가격 제한폭(±30%)까지 움직인 날과 거래가 멈춘
날(값이 없음)을 넣는다. 지어낸 시세라 놓치거나 잘못 막는 것은 14.3에 적었다.

@doc: knowledge/semantic/design/EngineAgents.md#143-할-수-있는지
"""

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from roboframework.features.formula_text import Formula, FormulaError, Node, parse_formula

# 지어낸 시세의 종목 수와 날 수, 씨앗.
_STOCKS = 8
_DAYS = 320
_SEED = 20270106
# 가격 제한폭(전날 종가의 ±30%)과, 종목마다 제한폭까지 움직이는 날과 거래가 멈춘 날(값이 없음)의 수.
_LIMIT = 0.3
_LIMIT_DAYS = 4
_HALT_DAYS = 3
# 종목마다 앞날과 시가·고가·저가·종가가 모두 같은 날의 수(값이 그대로인 날, MFI의 UP+DN이 0이 되는 날).
_FLAT_DAYS = 3
# 지수 평균 ema(x, d)를 자르는 길이의 배수(features의 EMA_WINDOW_MULTIPLE과 같음).
_EMA_MULTIPLE = 3
# 맨 바깥 부호를 지키려고 적힌 식을 감싸는 아주 작은 수(값에 닿지 않음).
_FLOOR = "999999999999"
# 늘 같은 값으로 보려면 계산된 값이 이만큼은 있어야 한다.
_ENOUGH_VALUES = 40
_TOLERANCE = 1e-9
# FormulaError의 글로 문제를 나눈다(features.formula_text의 글). 값의 크기에 기댐, 가격·거래량에 숫자를 더함.
_SCALE_MESSAGES = ("the value changes with the price or volume level", "needs a ratio, not a price or a volume")
_MIXED_MESSAGE = "mixes prices, volumes and plain numbers"

# 문제의 이름(카드의 feasibility.reasons에 적고, 다시 물을 때 고정한 글로 바꾼다).
# @doc: knowledge/semantic/design/EngineAgents.md#143-할-수-있는지
PROBLEMS = ("formula_grammar", "formula_scale", "formula_mixed", "constant_part", "no_value", "external_input")

Series = list[list[float | None]]


@dataclass(frozen=True)
class FormulaCheck:
    """식을 본 결과. canonical·window는 읽었을 때만, sign은 맞춘 식이 적힌 식과 같은 쪽이면 1, 반대면 -1,
    알 수 없으면 None. problem은 PROBLEMS의 하나이거나 None.

    @doc: knowledge/semantic/design/EngineAgents.md#143-할-수-있는지
    """

    canonical: str | None
    window: int | None
    sign: int | None
    problem: str | None
    external: tuple[str, ...] = ()


def check_formula(text: str) -> FormulaCheck:
    """식 하나를 본다. 읽지 못하면 formula_scale(값이 가격·거래량의 크기에 기댐), formula_mixed(가격·거래량에
    숫자를 더함, 0으로 나눔을 막는 작은 수 따위), formula_grammar(그 밖), 읽었는데 어느 부분식이 지어낸 시세의 모든 날과
    종목에서 같은 값이면 constant_part, 식의 값이 한 번도 계산되지 않으면 no_value다. 창이 지어낸 시세보다 길면
    부분식은 보지 않는다(over_window가 막는다). 시세 밖의 입력(features의 EXTERNAL_INPUTS)이 든 식은 셈하지 않고
    external_input과 그 입력의 이름(external)으로 돌려준다.

    @doc: knowledge/semantic/design/EngineAgents.md#143-할-수-있는지
    """
    try:
        formula = parse_formula(text)
    except FormulaError as error:
        message = str(error)
        if any(part in message for part in _SCALE_MESSAGES):
            problem = "formula_scale"
        elif _MIXED_MESSAGE in message:
            problem = "formula_mixed"
        else:
            problem = "formula_grammar"
        return FormulaCheck(None, None, None, problem)
    if formula.external_inputs:
        # 시세 밖의 입력(공매도 따위)은 지어낸 시세에 없어 셈하지 않는다. 식은 맞지만 아직 없는 자료다.
        return FormulaCheck(formula.text, formula.window, None, "external_input", tuple(formula.external_inputs))
    if formula.window > _DAYS - _ENOUGH_VALUES:
        return FormulaCheck(formula.text, formula.window, _sign(text, formula, None), None)
    values = _Values(_market())
    problem = None
    root = values.of(formula.root)
    if not _computed(root):
        problem = "no_value"
    elif any(_is_constant(values.of(node)) for node in _parts(formula.root)):
        problem = "constant_part"
    return FormulaCheck(formula.text, formula.window, _sign(text, formula, values), problem)


def _sign(text: str, formula: Formula, values: "_Values | None") -> int | None:
    # max(적힌 식, 아주 작은 수)는 맨 바깥이 max라 부호와 배율이 떨어지지 않고 값은 적힌 식과 같다.
    try:
        wrapped = parse_formula(f"max(({text}), -{_FLOOR})")
    except FormulaError:
        return None
    written = [child for child in wrapped.root.children if child.operator != "number"]
    if wrapped.root.operator != "max" or len(written) != 1:
        return None
    values = values or _Values(_market())
    pairs = [(a, b) for one, other in zip(values.of(written[0]), values.of(formula.root), strict=True)
             for a, b in zip(one, other, strict=True) if a is not None and b is not None]
    if len(pairs) < 3:
        return None
    correlation = _correlation(pairs)
    if correlation is None:
        return None
    if correlation > 0.999:
        return 1
    if correlation < -0.999:
        return -1
    return None


def _parts(node: Node) -> list[Node]:
    found: dict[int, Node] = {}

    def walk(current: Node) -> None:
        if current.operator == "number" or id(current) in found:
            return
        if current.children:
            found[id(current)] = current
        for child in current.children:
            walk(child)

    walk(node)
    return list(found.values())


def _computed(series: Series) -> bool:
    return any(value is not None for stock in series for value in stock)


def _is_constant(series: Series) -> bool:
    seen = [value for stock in series for value in stock if value is not None]
    if len(seen) < _ENOUGH_VALUES:
        return False
    low, high = min(seen), max(seen)
    return high - low <= _TOLERANCE * max(1.0, abs(low), abs(high))


def _market() -> dict[str, Series]:
    chooser = random.Random(_SEED)
    names = ("open", "high", "low", "close", "volume")
    market: dict[str, Series] = {name: [] for name in names}
    for stock in range(_STOCKS):
        close = 1000 * math.exp(chooser.uniform(0, 4))
        volume = 1e5 * math.exp(chooser.uniform(0, 3))
        rows: dict[str, list[float | None]] = {name: [] for name in names}
        limits = {day: chooser.choice((1, -1)) for day in chooser.sample(range(30, _DAYS), _LIMIT_DAYS)}
        halts = set(chooser.sample([day for day in range(30, _DAYS) if day not in limits], _HALT_DAYS))
        # 값이 그대로인 날은 따로 된 난수로 고른다(앞의 난수의 차례를 바꾸지 않게).
        flats = set(random.Random(_SEED + 1 + stock).sample(
            [day for day in range(30, _DAYS) if day not in limits and day not in halts and day - 1 not in halts],
            _FLAT_DAYS))
        for day in range(_DAYS):
            if day in halts:
                # 거래가 멈춘 날은 시세가 없다(features와 같이 값이 빔).
                for name in names:
                    rows[name].append(None)
                continue
            previous = close
            if day in flats:
                # 값이 그대로인 날: 앞날의 시가·고가·저가·종가를 그대로 둔다(거래량은 있음).
                for name in ("open", "high", "low", "close"):
                    rows[name].append(rows[name][-1])
                rows["volume"].append(volume * math.exp(chooser.gauss(0, 0.5)))
                continue
            if day in limits:
                # 제한폭까지 움직인 날: 시가부터 그 값에 붙어 고가·저가·종가가 같다.
                close = previous * (1 + _LIMIT * limits[day])
                for name in ("open", "high", "low", "close"):
                    rows[name].append(close)
                rows["volume"].append(volume * math.exp(chooser.gauss(1, 0.5)))
                continue
            opened = previous * math.exp(chooser.gauss(0, 0.01))
            close = opened * math.exp(chooser.gauss(0, 0.02))
            close = min(max(close, previous * (1 - _LIMIT)), previous * (1 + _LIMIT))
            rows["open"].append(opened)
            rows["close"].append(close)
            rows["high"].append(max(opened, close) * math.exp(abs(chooser.gauss(0, 0.01))))
            rows["low"].append(min(opened, close) * math.exp(-abs(chooser.gauss(0, 0.01))))
            rows["volume"].append(volume * math.exp(chooser.gauss(0, 0.5)))
        for name in names:
            market[name].append(rows[name])
    return market


class _Values:
    """마디마다 종목×날의 값(features의 계산과 같은 뜻, 빈 날은 None)."""

    def __init__(self, market: dict[str, Series]) -> None:
        self._market = market
        self._known: dict[int, Series] = {}

    def of(self, node: Node) -> Series:
        known = self._known.get(id(node))
        if known is None:
            known = self._compute(node)
            self._known[id(node)] = known
        return known

    def _compute(self, node: Node) -> Series:
        if node.operator == "number":
            return [[node.number] * _DAYS for _ in range(_STOCKS)]
        if not node.children:
            return self._market[node.operator]
        children = [self.of(child) for child in node.children]
        if node.operator == "rank":
            return _cross_rank(children[0])
        if node.operator == "delay":
            return [[None] * node.days + stock[:_DAYS - node.days] for stock in children[0]]
        if node.operator == "ema":
            return [_ema(child_row, node.days) for child_row in children[0]]
        if node.days:
            return [self._period(node.operator, node.days, [child[stock] for child in children])
                    for stock in range(_STOCKS)]
        single = _SINGLE[node.operator]
        result: Series = []
        for stock in range(_STOCKS):
            row: list[float | None] = []
            for day in range(_DAYS):
                inputs = [child[stock][day] for child in children]
                row.append(None if any(value is None for value in inputs) else _finite(single(inputs)))
            result.append(row)
        return result

    @staticmethod
    def _period(operator: str, days: int, rows: Sequence[list[float | None]]) -> list[float | None]:
        result: list[float | None] = []
        for day in range(_DAYS):
            if day + 1 < days:
                result.append(None)
                continue
            window = [row[day + 1 - days:day + 1] for row in rows]
            if any(value is None for row in window for value in row):
                result.append(None)
                continue
            if operator in ("correlation", "covariance"):
                pairs = list(zip(window[0], window[1], strict=True))
                value = _correlation(pairs) if operator == "correlation" else _covariance(pairs)
            else:
                value = _PERIOD[operator](window[0])  # type: ignore[arg-type]
            result.append(_finite(value))
        return result


def _ema(row: list[float | None], days: int) -> list[float | None]:
    # 지수 평균(Features.md 9.8): 오늘에 1, k일 전에 (1 - 2/(d+1))^k의 무게, 3d일에서 자름. 빈 날이 있으면 빈 값.
    length = _EMA_MULTIPLE * days
    keep = 1 - 2 / (days + 1)
    weights = [keep**age for age in range(length)]
    result: list[float | None] = []
    for day in range(_DAYS):
        window = row[max(day - length + 1, 0):day + 1]
        if day + 1 < length or any(value is None for value in window):
            result.append(None)
            continue
        pairs = [(weights[len(window) - 1 - index], value) for index, value in enumerate(window)]
        result.append(_finite(math.fsum(weight * value for weight, value in pairs) / math.fsum(w for w, _ in pairs)))
    return result


def _cross_rank(series: Series) -> Series:
    result: Series = [[None] * _DAYS for _ in range(_STOCKS)]
    for day in range(_DAYS):
        today = [(stock, series[stock][day]) for stock in range(_STOCKS) if series[stock][day] is not None]
        values = [value for _, value in today]
        for stock, value in today:
            result[stock][day] = _rank(values, value)  # type: ignore[arg-type]
    return result


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _rank(values: Sequence[float], today: float) -> float | None:
    if len(values) < 2:
        return None
    margin = _TOLERANCE * abs(today)
    lower = sum(value < today - margin for value in values)
    same = sum(abs(value - today) <= margin for value in values) - 1
    return (lower + same / 2) / (len(values) - 1)


def _deviations(values: Sequence[float]) -> list[float] | None:
    mean = math.fsum(values) / len(values)
    deviations = [value - mean for value in values]
    return None if max(map(abs, deviations)) <= 1e-12 * max(map(abs, values)) else deviations


def _correlation(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    one, other = _deviations([a for a, _ in pairs]), _deviations([b for _, b in pairs])
    if one is None or other is None:
        return None
    size = math.sqrt(math.sumprod(one, one)) * math.sqrt(math.sumprod(other, other))
    return math.sumprod(one, other) / size if size else None


def _covariance(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    one, other = _deviations([a for a, _ in pairs]), _deviations([b for _, b in pairs])
    if one is None or other is None:
        return 0.0
    return math.sumprod(one, other) / (len(pairs) - 1)


def _stddev(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    deviations = _deviations(values)
    if deviations is None:
        return 0.0
    return math.sqrt(math.sumprod(deviations, deviations) / (len(values) - 1))


def _divide(values: Sequence[float]) -> float | None:
    top, bottom = values
    return top / bottom if bottom else None


def _decay(values: Sequence[float]) -> float:
    weights = range(1, len(values) + 1)
    return math.fsum(weight * value for weight, value in zip(weights, values, strict=True)) / sum(weights)


_SINGLE: dict[str, Callable[[Sequence[float]], float | None]] = {
    "+": math.fsum,
    "*": math.prod,
    "/": _divide,
    "abs": lambda values: abs(values[0]),
    "log": lambda values: math.log(values[0]) if values[0] > 0 else None,
    "max": max,
    "min": min,
    "sign": lambda values: float((values[0] > 0) - (values[0] < 0)),
}
_PERIOD: dict[str, Callable[[Sequence[float]], float | None]] = {
    "mean": lambda values: math.fsum(values) / len(values),
    "stddev": _stddev,
    "sum": math.fsum,
    "ts_max": max,
    "ts_min": min,
    "ts_rank": lambda values: _rank(values, values[-1]),
    "decay_linear": _decay,
}
