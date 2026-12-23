"""알파 쌍의 계산: 날마다의 순위 점수와, 두 알파의 선에서 벗어난 값.

@doc: knowledge/semantic/design/Models.md#133-알파-쌍으로-만드는-후보
@doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
"""

import enum
import math
from collections.abc import Sequence
from itertools import groupby


class PairForm(enum.StrEnum):
    """알파 쌍으로 만드는 후보의 모양.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """

    PREDICTION_GAP = "prediction_gap"
    PREDICTION_DISTANCE = "prediction_distance"
    TARGET_DISTANCE = "target_distance"


def standard_ranks(values: Sequence[float]) -> list[float]:
    """그날의 값을 순위로 바꾸고 평균 0, 표준편차 1로 맞춘다. 같은 값은 순위의 평균을 받는다.

    줄이 둘보다 적거나 모두 같은 값이면 모두 0이다.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """
    count = len(values)
    ranks = [0.0] * count
    if count < 2:
        return ranks
    order = sorted(range(count), key=values.__getitem__)
    first = 0
    for _, group in groupby(order, key=values.__getitem__):
        tied = list(group)
        for index in tied:
            ranks[index] = first + (len(tied) - 1) / 2
        first += len(tied)
    mean = (count - 1) / 2
    centered = [rank - mean for rank in ranks]
    spread = math.sqrt(math.fsum(value * value for value in centered) / count)
    if spread == 0:
        return [0.0] * count
    return [value / spread for value in centered]


def daily_slope(scores: Sequence[float], answers: Sequence[float]) -> float:
    """표준편차 1인 두 점수의 하루 기울기(= 상관). 줄이 없으면 0.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """
    if not scores:
        return 0.0
    return math.sumprod(scores, answers) / len(scores)


def pair_values(
    form: PairForm,
    first_slope: float,
    second_slope: float,
    first: Sequence[float],
    second: Sequence[float],
) -> list[float]:
    """두 알파의 점수와 기울기로 후보의 값을 줄마다 낸다. 두 기울기가 모두 0이면 ValueError.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """
    form = PairForm(form)
    size = math.hypot(first_slope, second_slope)
    if size == 0:
        raise ValueError("both slopes are 0, so the pair has no line")
    if len(first) != len(second):
        raise ValueError("the two alphas must have the same rows")
    if form is PairForm.TARGET_DISTANCE:
        return [
            abs(first_slope * y - second_slope * x) / size
            for x, y in zip(first, second, strict=True)
        ]
    gaps = [
        (first_slope * x - second_slope * y) / size for x, y in zip(first, second, strict=True)
    ]
    return [abs(gap) for gap in gaps] if form is PairForm.PREDICTION_DISTANCE else gaps
