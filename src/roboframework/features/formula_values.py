"""식의 값을 종목 하나의 지난 자료로 계산한다.

@doc: knowledge/semantic/design/Features.md#95-시세와-빈값
"""

import math
from array import array
from collections.abc import Callable, Sequence
from functools import lru_cache

from .formula_text import EMA_WINDOW_MULTIPLE, EXTERNAL_INPUTS, Formula, Node
from .series import AlignedSeries
from .windows import MAX_STALE_DAYS

# 이보다 작은 차이는 소수의 끝자리로 보아 같은 값으로 친다.
TOLERANCE = 1e-12
_NOT_COMPUTED = math.inf


class FormulaValues:
    """종목 하나의 식의 값. 여러 날에 다시 쓰이는 마디는 한 번만 계산한다.

    @doc: knowledge/semantic/design/Features.md#95-시세와-빈값
    """

    def __init__(self, aligned: AlignedSeries) -> None:
        self._aligned = aligned
        self._inputs: dict[str, list[float | None]] = {}
        self._scales: list[float] | None = None
        self._known: dict[Node, array[float]] = {}

    def value(self, formula: Formula, position: int) -> float | None:
        """그날의 값. 계산할 수 없으면 None."""
        return self._at(formula.root, position)

    def _at(self, node: Node, position: int) -> float | None:
        if position < 0:
            return None
        if node.operator == "number":
            return node.number
        if not node.children:
            return self._input(node.operator)[position]
        if not node.is_revisited:
            return self._compute(node, position)
        known = self._known.get(node)
        if known is None:
            known = array("d", [_NOT_COMPUTED]) * len(self._aligned.closes)
            self._known[node] = known
        value = known[position]
        if value == _NOT_COMPUTED:
            computed = self._compute(node, position)
            known[position] = math.nan if computed is None else computed
            return computed
        return None if math.isnan(value) else value

    def _compute(self, node: Node, position: int) -> float | None:
        if node.operator == "delay":
            return self._delayed(node, position)
        if node.days:
            return _finite(self._over_period(node, position))
        values = []
        for child in node.children:
            value = self._at(child, position)
            if value is None:
                return None
            values.append(value)
        return _finite(_SINGLE_DAY[node.operator](values))

    def _delayed(self, node: Node, position: int) -> float | None:
        target = position - node.days
        if target < 0:
            return None
        traded = self._aligned.last_traded[target]
        if traded < 0 or target - traded > MAX_STALE_DAYS:
            return None
        return self._at(node.children[0], traded)

    def _over_period(self, node: Node, position: int) -> float | None:
        if node.operator == "ema":
            return self._ema(node, position)
        days = range(max(position - node.days + 1, 0), position + 1)
        if node.operator in _PAIRED:
            one, other = node.children
            pairs = [
                (a, b)
                for day in days
                if (a := self._at(one, day)) is not None and (b := self._at(other, day)) is not None
            ]
            return _PAIRED[node.operator](pairs) if _is_enough(len(pairs), node.days) else None
        child = node.children[0]
        if node.operator == "decay_linear":
            weighted = [
                (node.days - (position - day), value)
                for day in days
                if (value := self._at(child, day)) is not None
            ]
            return _weighted_mean(weighted) if _is_enough(len(weighted), node.days) else None
        values = [value for day in days if (value := self._at(child, day)) is not None]
        if not _is_enough(len(values), node.days):
            return None
        if node.operator == "ts_rank":
            today = self._at(child, position)
            return None if today is None else _rank(values, today)
        return _PERIOD[node.operator](values)

    def _ema(self, node: Node, position: int) -> float | None:
        """지수 평균: 오늘에 1, k일 전에 (1 - 2/(d+1))^k의 무게를 주는 평균을 3d일에서 자른 것."""
        length = EMA_WINDOW_MULTIPLE * node.days
        weights = _ema_weights(node.days)
        child = node.children[0]
        weighted = [
            (weights[position - day], value)
            for day in range(max(position - length + 1, 0), position + 1)
            if (value := self._at(child, day)) is not None
        ]
        return _weighted_mean(weighted) if _is_enough(len(weighted), length) else None

    def _input(self, name: str) -> list[float | None]:
        if name not in self._inputs:
            self._inputs[name] = self._adjust(name)
        return self._inputs[name]

    def share_scales(self) -> list[float]:
        """첫날 앞의 1주가 그날 몇 주가 되었는지."""
        if self._scales is None:
            self._scales = self._aligned.share_scales()
        return self._scales

    def _adjust(self, name: str) -> list[float | None]:
        """분할에 끊기지 않게 이은 값. 첫날의 주식 수에 맞추며 뒤의 분할은 앞의 값에 들지 않는다."""
        if name in EXTERNAL_INPUTS:
            return self._adjust_external(name)
        raw = {
            "close": self._aligned.closes,
            "volume": self._aligned.volumes,
            "open": self._aligned.opens,
            "high": self._aligned.highs,
            "low": self._aligned.lows,
        }[name]
        if raw is None:
            raise ValueError(f"the formula needs {name} prices, but the daily series has none")
        scales = self.share_scales()
        if name == "volume":
            return [
                None if value is None else value / scale
                for value, scale in zip(raw, scales, strict=True)
            ]
        return [
            None if value is None else value * scale
            for value, scale in zip(raw, scales, strict=True)
        ]


    def _adjust_external(self, name: str) -> list[float | None]:
        """시세 밖의 입력(11.1). 수량은 쓰는 날의 주식 수로 오므로 volume과 똑같이 한 번 나눈다."""
        raw = self._aligned.external.get(name)
        if raw is None:
            raise ValueError(f"the formula needs {name}, but the daily series has no such column")
        if not EXTERNAL_INPUTS[name]:
            return list(raw)
        return [
            None if value is None else value / scale
            for value, scale in zip(raw, self.share_scales(), strict=True)
        ]


@lru_cache(maxsize=256)
def _ema_weights(days: int) -> tuple[float, ...]:
    """k일 전의 무게. 오늘이 1이다."""
    keep = 1 - 2 / (days + 1)
    return tuple(keep**age for age in range(EMA_WINDOW_MULTIPLE * days))


def _is_enough(count: int, days: int) -> bool:
    return 3 * count >= 2 * days


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _add(values: Sequence[float]) -> float:
    total = math.fsum(values)
    return 0.0 if abs(total) <= TOLERANCE * max(map(abs, values)) else total


def _divide(values: Sequence[float]) -> float | None:
    top, bottom = values
    return top / bottom if bottom else None


def _log(values: Sequence[float]) -> float | None:
    return math.log(values[0]) if values[0] > 0 else None


def _sign(values: Sequence[float]) -> float:
    return float((values[0] > 0) - (values[0] < 0))


def _mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def _deviations(values: Sequence[float]) -> list[float] | None:
    """평균과의 차이. 값이 모두 같으면 None."""
    mean = _mean(values)
    deviations = [value - mean for value in values]
    largest = max(map(abs, deviations))
    return None if largest <= TOLERANCE * max(map(abs, values)) else deviations


def _stddev(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    deviations = _deviations(values)
    if deviations is None:
        return 0.0
    return math.sqrt(math.sumprod(deviations, deviations) / (len(values) - 1))


def _rank(values: Sequence[float], today: float) -> float | None:
    if len(values) < 2:
        return None
    margin = TOLERANCE * abs(today)
    lower = sum(value < today - margin for value in values)
    # 오늘 값 자신도 값들에 들어 있어 하나를 뺀다.
    same = sum(abs(value - today) <= margin for value in values) - 1
    return (lower + same / 2) / (len(values) - 1)


def _weighted_mean(weighted: Sequence[tuple[float, float]]) -> float:
    return math.fsum(weight * value for weight, value in weighted) / sum(
        weight for weight, _ in weighted
    )


def _paired_deviations(
    pairs: Sequence[tuple[float, float]],
) -> tuple[list[float] | None, list[float] | None]:
    return _deviations([one for one, _ in pairs]), _deviations([other for _, other in pairs])


def _correlation(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    one, other = _paired_deviations(pairs)
    if one is None or other is None:
        return None
    # 제곱근을 따로 구해야 아주 작거나 큰 값의 곱이 0이나 무한대가 되지 않는다.
    size = math.sqrt(math.sumprod(one, one)) * math.sqrt(math.sumprod(other, other))
    return math.sumprod(one, other) / size if size else None


def _covariance(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    one, other = _paired_deviations(pairs)
    if one is None or other is None:
        return 0.0
    return math.sumprod(one, other) / (len(pairs) - 1)


_SINGLE_DAY: dict[str, Callable[[Sequence[float]], float | None]] = {
    "+": _add,
    "*": math.prod,
    "/": _divide,
    "abs": lambda values: abs(values[0]),
    "log": _log,
    "max": max,
    "min": min,
    "sign": _sign,
}
_PERIOD: dict[str, Callable[[Sequence[float]], float | None]] = {
    "mean": _mean,
    "stddev": _stddev,
    "sum": math.fsum,
    "ts_max": max,
    "ts_min": min,
}
_PAIRED: dict[str, Callable[[Sequence[tuple[float, float]]], float | None]] = {
    "correlation": _correlation,
    "covariance": _covariance,
}
