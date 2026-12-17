"""순위 점수의 최소제곱 계수.

@doc: knowledge/semantic/design/Models.md#103-학습
"""

import math
from collections.abc import Iterable, Sequence

# 앞 통계량들로 설명되지 않고 남은 몫이 이보다 작으면 계수를 하나로 정할 수 없다고 본다.
_MIN_INDEPENDENT_SHARE = 1e-9


def fit_rank_coefficients(
    names: Sequence[str],
    days: Iterable[tuple[Sequence[Sequence[float]], Sequence[float]]],
) -> dict[str, float]:
    """날마다의 (통계량별 순위 점수, 정답)으로 통계량별 계수를 구한다.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """
    size = len(names)
    products: list[list[list[float]]] = [[[] for _ in range(size)] for _ in range(size)]
    answers: list[list[float]] = [[] for _ in range(size)]
    for columns, target in days:
        for i, column in enumerate(columns):
            answers[i].append(math.sumprod(column, target))
            for j in range(size):
                products[i][j].append(math.sumprod(column, columns[j]))
    matrix = [[math.fsum(values) for values in row] for row in products]
    solution = _solve(names, matrix, [math.fsum(values) for values in answers])
    return dict(zip(names, solution, strict=True))


def _solve(
    names: Sequence[str], matrix: list[list[float]], answers: list[float]
) -> list[float]:
    """대칭이고 음이 아닌 정규방정식을 소거법으로 푼다."""
    size = len(answers)
    rows = [[*row, answer] for row, answer in zip(matrix, answers, strict=True)]
    for i in range(size):
        if rows[i][i] <= _MIN_INDEPENDENT_SHARE * matrix[i][i]:
            raise ValueError(f"{names[i]} has no variation of its own to learn from")
        for lower in range(i + 1, size):
            ratio = rows[lower][i] / rows[i][i]
            rows[lower] = [a - ratio * b for a, b in zip(rows[lower], rows[i], strict=True)]
    solution = [0.0] * size
    for i in reversed(range(size)):
        known = math.sumprod(rows[i][i + 1 : size], solution[i + 1 :])
        solution[i] = (rows[i][size] - known) / rows[i][i]
    return solution
