"""종목군 안의 순위 점수와 순위 상관.

@doc: knowledge/semantic/design/Models.md#101-모델의-식
"""

import math
from collections.abc import Sequence
from itertools import groupby


def rank_scores(values: Sequence[float]) -> list[float]:
    """순위를 -0.5부터 0.5까지 편 점수. 같은 값은 순위의 평균을 함께 받는다.

    @doc: knowledge/semantic/design/Models.md#101-모델의-식
    """
    scores = [0.0] * len(values)
    if len(values) < 2:
        return scores
    order = sorted(range(len(values)), key=values.__getitem__)
    first = 0
    for _, group in groupby(order, key=values.__getitem__):
        tied = list(group)
        rank = first + (len(tied) - 1) / 2
        for index in tied:
            scores[index] = rank / (len(values) - 1) - 0.5
        first += len(tied)
    return scores


def rank_correlation(one: Sequence[float], other: Sequence[float]) -> float | None:
    """두 값의 순위 상관. 한쪽이 모두 같은 값이면 None.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """
    # 점수의 평균이 0이라 평균을 다시 빼지 않아도 피어슨 상관이 된다.
    x, y = rank_scores(one), rank_scores(other)
    if not any(x) or not any(y):
        return None
    return math.sumprod(x, y) / math.sqrt(math.sumprod(x, x) * math.sumprod(y, y))
