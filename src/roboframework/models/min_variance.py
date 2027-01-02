"""전략 D의 계산: Ledoit·Wolf의 축소 공분산과, 종목마다 하한과 상한이 있는 최소분산 비중.

numpy는 함수 안에서 가져온다(패키지를 가져올 때 읽지 않는다). 기계마다 마지막 자리가 달라질 수 있는
행렬 곱의 값이 고르기를 바꾸지 않도록, 비교는 정한 폭 안이면 같다고 보고 이름 순서로 가른다.

@doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

# @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
# 두 분산의 차이가 큰 쪽의 이 몫보다 작으면 같은 분산으로 보고 이름 순서로 가른다.
SAME_VARIANCE = 1e-9
# 비중이 이보다 작으면 0으로, 하한에서 이만큼 안쪽까지는 하한에 닿은 것으로 본다.
WEIGHT_TOLERANCE = 1e-9
# 낸 비중을 반올림하는 자리. 기계마다 다른 마지막 자리가 소수 여섯째 자리의 내림을 바꾸지 않게 한다.
WEIGHT_DIGITS = 9
# @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
# 수익률 0이 이만큼 이어진 흐름은 쓰지 않는다. 앞 가격을 20거래일까지 찾으므로(MAX_STALE_DAYS) 21일이면
# 그 사이의 움직임이 흐름에서 사라졌다는 뜻이다.
LONG_GAP_DAYS = 21
# 넣고 빼기를 되풀이하는 한도.
_MAX_ROUNDS = 20
# 바꾸기에서 넣어 볼 종목의 수(지금 비중에 대한 기울기 Σw가 작은 차례).
_SWAP_CANDIDATES = 20
# 활성 집합 풀이에서 걸음이 0인지, 승수가 음수인지 보는 폭(크기에 곱해 쓴다).
_STEP_TOLERANCE = 1e-12
_MULTIPLIER_TOLERANCE = 1e-9
# 이보다 큰 역행렬은 손으로 소거한다(numpy의 LAPACK이 약 100부터 여러 스레드로 크게 느려짐).
_LAPACK_LIMIT = 64
# 테두리 공식으로 이만큼 고치면 역행렬을 새로 셈한다(어긋남이 쌓이지 않게).
_REFRESH_EVERY = 50
# 남은 대각이 원래 대각의 이 몫보다 작으면 특이한 것으로 본다.
_SINGULAR = 1e-12


class SolverError(ValueError):
    """공분산이 특이하거나 풀이가 한도 안에 끝나지 않아 비중을 내지 못함.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """


@dataclass(frozen=True, slots=True)
class ShrunkCovariance:
    """축소 공분산(읽기 전용 numpy 배열)과 축소 강도.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """

    matrix: "np.ndarray"
    intensity: float


def shrunk_covariance(returns: Sequence[Sequence[float]]) -> ShrunkCovariance:
    """종목마다의 같은 길이 수익률(종목 × 날)로 Ledoit·Wolf(2004)의 상수 상관 축소 공분산을 만든다.

    표본 공분산은 평균을 빼고 날 수 T로 나눈다(논문과 같음). 분산이 0인 종목이 있으면 ValueError.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """
    import numpy as np

    count = len(returns)
    if count < 2:
        raise ValueError(f"need at least two stocks, got {count}")
    days = len(returns[0])
    if days < 2 or any(len(row) != days for row in returns):
        raise ValueError("every stock needs the same number of returns, at least two")
    values = np.array(returns, dtype=np.float64)
    if not np.isfinite(values).all():
        raise ValueError("returns must be finite")
    centered = values - values.mean(axis=1, keepdims=True)
    sample = centered @ centered.T / days
    variances = np.diag(sample).copy()
    if (variances <= 0).any():
        raise ValueError("a stock with zero variance cannot be in the covariance")
    roots = np.sqrt(variances)
    off = ~np.eye(count, dtype=bool)
    average = float((sample / np.outer(roots, roots))[off].sum() / (count * (count - 1)))
    target = average * np.outer(roots, roots)
    np.fill_diagonal(target, variances)
    # π̂ij = (1/T)Σ(xi xj)² − sij², ϑ̂ii,ij = (1/T)Σ xi³ xj − sii sij (부록 B를 풀어 쓴 것).
    squares = centered * centered
    pi_matrix = squares @ squares.T / days - sample * sample
    theta = (squares * centered) @ centered.T / days - variances[:, None] * sample
    # Σ(i≠j) r̄/2 (√(sjj/sii) ϑii,ij + √(sii/sjj) ϑjj,ij)는 두 항이 자리만 바뀐 같은 합이다.
    rho = float(np.trace(pi_matrix)) + average * float((np.outer(1 / roots, roots) * theta)[off].sum())
    pi = float(pi_matrix.sum())
    gamma = float(((target - sample) ** 2).sum())
    intensity = 1.0 if gamma == 0 else max(0.0, min((pi - rho) / gamma / days, 1.0))
    matrix = intensity * target + (1 - intensity) * sample
    matrix = (matrix + matrix.T) / 2
    matrix.setflags(write=False)
    return ShrunkCovariance(matrix=matrix, intensity=intensity)


def variance(matrix: Sequence[Sequence[float]], weights: Sequence[float]) -> float:
    """w'Σw.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """
    import numpy as np

    vector = np.asarray(weights, dtype=np.float64)
    return float(vector @ np.asarray(matrix, dtype=np.float64) @ vector)


def box_minimum_variance(matrix: Sequence[Sequence[float]], low: float, high: float) -> list[float]:
    """합이 1이고 저마다 low~high인 비중 가운데 w'Σw가 가장 작은 것(활성 집합 풀이).

    Σ가 양의 정부호면 답은 하나다. `len(matrix) × low ≤ 1 ≤ len(matrix) × high`가 아니면 ValueError,
    풀이에 쓰는 행렬이 특이하면 SolverError.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """
    import numpy as np

    return _solve(np.asarray(matrix, dtype=np.float64), low, high).tolist()


def _solve(matrix: "np.ndarray", low: float, high: float) -> "np.ndarray":
    """Nocedal·Wright 16.3의 활성 집합. 같은 비율과 승수는 앞 차례(이름 순서)를 고른다.

    시작점은 모두 low에 두고 남은 몫을 분산이 작은 차례로 high까지 채운 꼭짓점이다(답은 시작점과
    관계없이 하나다). 풀린 종목의 2Σ의 역행렬을 하나씩 넣고 뺄 때마다 고쳐 쓰고, 끝났다고 볼 때는 새로 셈한
    역행렬로 한 번 더 확인한다.
    """
    import numpy as np

    count = len(matrix)
    if count == 0 or not 0 <= low <= high or count * low > 1 + 1e-12 or count * high < 1 - 1e-12:
        raise ValueError(f"no weights of {count} stocks between {low} and {high} sum to 1")
    # 정수로 받아도 비중의 배열이 정수가 되지 않게 한다.
    low, high = float(low), float(high)
    if count * low >= 1 - 1e-12 or count * high <= 1 + 1e-12:
        # 맞는 비중이 같은 비중 하나뿐이다.
        return np.full(count, 1 / count)
    double = 2 * np.asarray(matrix, dtype=np.float64)
    weights = np.full(count, low)
    state = np.full(count, -1, dtype=np.int8)  # 0은 풀림, -1은 하한, 1은 상한에 묶임
    left = 1 - count * low
    diagonal = np.diag(double)
    for index in sorted(range(count), key=lambda k: (diagonal[k], k)):
        room = min(high - low, left)
        weights[index] += room
        left -= room
        if left <= 0 or room < high - low:
            state[index] = 0
            break
        state[index] = 1
    free = _FreeSet(double, [int(index) for index in np.flatnonzero(state == 0)])
    scale = float(np.abs(double).max()) or 1.0
    checked = False
    for _ in range(20 * count + 100):
        gradient = double @ weights
        positions = np.asarray(free.members)
        # 2Σ_FF p + g_F = ν1, 1'p = 0: a = H⁻¹1, b = −H⁻¹g_F이면 p = b + νa, ν = −1'b ÷ 1'a.
        towards = free.inverse.sum(axis=1)
        away = -(free.inverse @ gradient[positions])
        level = -away.sum() / towards.sum()
        step = away + level * towards
        if np.abs(step).max() <= _STEP_TOLERANCE:
            bound = np.flatnonzero(state != 0)
            multipliers = np.where(state[bound] < 0, gradient[bound] - level, level - gradient[bound])
            if len(bound) == 0 or multipliers.min() >= -_MULTIPLIER_TOLERANCE * scale:
                if checked:
                    return weights
                # 고쳐 쓴 역행렬의 어긋남이 답을 바꾸지 않게 새로 셈해 한 번 더 본다.
                free.refresh()
                checked = True
                continue
            worst = int(np.argmin(multipliers))
            state[bound[worst]] = 0
            free.add(int(bound[worst]))
            checked = False
            continue
        ratios = np.full(len(positions), np.inf)
        falling = step < -_STEP_TOLERANCE
        rising = step > _STEP_TOLERANCE
        ratios[falling] = (low - weights[positions[falling]]) / step[falling]
        ratios[rising] = (high - weights[positions[rising]]) / step[rising]
        ratios = np.maximum(ratios, 0.0)
        # 같은 비율이면 앞 차례의 종목이 묶인다.
        nearest = float(ratios.min())
        blocking = min(
            (k for k in range(len(positions)) if ratios[k] <= nearest), key=lambda k: positions[k]
        )
        if nearest >= 1:
            weights[positions] += step
            continue
        weights[positions] += nearest * step
        index = int(positions[blocking])
        weights[index], state[index] = (low, -1) if step[blocking] < 0 else (high, 1)
        free.remove(blocking)
        checked = False
    raise SolverError("the minimum variance solver did not finish")


class _FreeSet:
    """풀린 종목과 그 2Σ 부분 행렬의 역행렬. 넣고 뺄 때 테두리 공식으로 고친다(LAPACK의 큰 풀이를 피함)."""

    def __init__(self, double: "np.ndarray", members: list[int]) -> None:
        import numpy as np

        self._double = double
        self.members = members
        self._changes = 0
        self.inverse = _inverse_positive(double[np.ix_(members, members)])

    def refresh(self) -> None:
        import numpy as np

        self.inverse = _inverse_positive(self._double[np.ix_(self.members, self.members)])
        self._changes = 0

    def add(self, index: int) -> None:
        import numpy as np

        column = self._double[self.members, index]
        solved = self.inverse @ column
        rest = self._double[index, index] - column @ solved
        if not rest > _SINGULAR * self._double[index, index]:
            raise SolverError("the covariance is singular on the chosen stocks")
        size = len(self.members)
        grown = np.empty((size + 1, size + 1))
        grown[:size, :size] = self.inverse + np.multiply.outer(solved, solved) / rest
        grown[:size, size] = grown[size, :size] = -solved / rest
        grown[size, size] = 1 / rest
        self.inverse = grown
        self.members.append(index)
        self._after_change()

    def remove(self, position: int) -> None:
        import numpy as np

        column = self.inverse[:, position]
        shrunk = self.inverse - np.multiply.outer(column, column) / self.inverse[position, position]
        keep = [k for k in range(len(self.members)) if k != position]
        self.inverse = shrunk[np.ix_(keep, keep)]
        self.members.pop(position)
        self._after_change()

    def _after_change(self) -> None:
        self._changes += 1
        if self._changes >= _REFRESH_EVERY:
            self.refresh()


def _inverse_positive(matrix: "np.ndarray") -> "np.ndarray":
    """양의 정부호 행렬의 역행렬. 큰 것은 numpy의 LAPACK이 여러 스레드로 느려지므로 손으로 소거한다."""
    import numpy as np

    size = len(matrix)
    if size < _LAPACK_LIMIT:
        try:
            return np.linalg.inv(matrix)
        except np.linalg.LinAlgError as error:
            raise SolverError("the covariance is singular on the chosen stocks") from error
    work = np.concatenate([matrix, np.eye(size)], axis=1)
    for k in range(size):
        pivot = work[k, k]
        if not pivot > _SINGULAR * matrix[k, k]:
            raise SolverError("the covariance is singular on the chosen stocks")
        work[k] /= pivot
        factors = work[:, k].copy()
        factors[k] = 0.0
        work -= np.multiply.outer(factors, work[k])
    return work[:, size:]


def has_long_gap(path: Sequence[float]) -> bool:
    """수익률 0이 LONG_GAP_DAYS일 이상 이어지면 참: 20거래일 넘게 정지한 뒤의 움직임이 0으로 사라졌거나,
    상장한 지 기간보다 LONG_GAP_DAYS일 넘게 짧다(Features.md 8.7). 전략 D는 이런 종목을 넣지 않는다.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """
    run = 0
    for value in path:
        run = run + 1 if value == 0 else 0
        if run >= LONG_GAP_DAYS:
            return True
    return False


def _same_or_less(value: float, best: float) -> bool:
    return value <= best + SAME_VARIANCE * max(abs(value), abs(best))


def floor_cap_minimum_variance(
    matrix: Sequence[Sequence[float]], names: Sequence[str], *, floor: float, cap: float
) -> dict[str, float]:
    """든 종목마다 floor~cap이고 합이 1인 비중 가운데 분산이 작은 것(고정된 차례의 넣고 빼기).

    종목은 이름 순서로 늘어놓고 셈한다. 같은 분산(SAME_VARIANCE 안)과 같은 비중(WEIGHT_TOLERANCE 안)은
    이름 순서가 앞선 쪽을 고른다.

    1. 모두를 0~cap으로 한 번 풀고, 비중이 큰 차례로 ⌊1/floor⌋개를 남긴다(0인 것은 남기지 않되,
       ⌈1/cap⌉개보다 적어지면 큰 차례로 그만큼).
    2. 넣기와 빼기: 하나를 넣거나 빼서 floor~cap으로 다시 푼 분산이 가장 작은 것으로 옮긴다. 나아지지 않으면
       바꾸기(하나를 빼고 하나를 넣기)를 보되, 넣을 종목은 지금 비중에 대한 기울기 Σw가 작은 20개만 본다.
       나아지지 않을 때까지(많아야 20번) 되풀이한다.

    낸 비중은 WEIGHT_DIGITS 자리로 반올림한다. 종목이 ⌈1/cap⌉보다 적으면 ValueError(부르는 쪽이 정한다).

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """
    import numpy as np

    count = len(matrix)
    if len(names) != count or len(set(names)) != count:
        raise ValueError("names must be one different name per stock")
    if not 0 < floor <= cap <= 1:
        raise ValueError(f"need 0 < floor <= cap <= 1, got {floor} and {cap}")
    least = math.ceil(1 / cap - 1e-12)
    most = math.floor(1 / floor + 1e-12)
    if least > most:
        raise ValueError(f"no number of stocks fits a floor of {floor} and a cap of {cap}")
    if count < least:
        raise ValueError(f"need at least {least} stocks for a cap of {cap}, got {count}")
    order = sorted(range(count), key=lambda index: names[index])
    full = np.asarray(matrix, dtype=np.float64)[np.ix_(order, order)]
    labels = [names[index] for index in order]

    def solve(chosen: Sequence[int], low: float) -> "np.ndarray":
        return _solve(full[np.ix_(chosen, chosen)], low, cap)

    def cost(chosen: Sequence[int]) -> float:
        weights = solve(chosen, floor)
        return float(weights @ full[np.ix_(chosen, chosen)] @ weights)

    # 1. 0~cap으로 한 번 풀고 비중이 큰 most개를 남긴다(0은 빼고, 남는 것이 least보다 적으면 큰 least개).
    weights = solve(list(range(count)), 0.0)
    ranked = sorted(range(count), key=lambda k: (-_rounded(weights[k]), k))
    nonzero = sum(1 for weight in weights if weight > WEIGHT_TOLERANCE)
    chosen = sorted(ranked[: min(most, max(least, nonzero))])
    # 2. 넣기와 빼기, 나아지지 않으면 바꾸기. 후보 가운데 분명히 더 작은 것, 같으면(SAME_VARIANCE 안) 이름의
    #    차례가 앞선 것을 고른다. 바꾸기에서 넣을 종목을 기울기가 작은 _SWAP_CANDIDATES개로 줄이는 것은
    #    200종목에서 모두 보면 한 번에 약 1,700번을 더 풀어야 하기 때문이다(13.7).
    def pick(trials: list[list[int]]) -> tuple[float, list[int]] | None:
        found: tuple[float, list[int]] | None = None
        for candidate in trials:
            value = cost(candidate)
            if found is None or not _same_or_less(found[0], value) or (
                _same_or_less(value, found[0]) and _labels(candidate, labels) < _labels(found[1], labels)
            ):
                found = (value, candidate)
        return found

    best = cost(chosen)
    for _ in range(_MAX_ROUNDS):
        present = set(chosen)
        outside = [index for index in range(count) if index not in present]
        trials: list[list[int]] = []
        if len(chosen) < most:
            trials += [sorted([*chosen, index]) for index in outside]
        if len(chosen) > least:
            trials += [[k for k in chosen if k != index] for index in chosen]
        found = pick(trials)
        if (found is None or _same_or_less(best, found[0])) and _SWAP_CANDIDATES:
            weights = solve(chosen, floor)
            slope = full[:, chosen] @ weights
            entering = sorted(outside, key=lambda index: (_rounded(slope[index]), index))[:_SWAP_CANDIDATES]
            found = pick([sorted([*(k for k in chosen if k != out), into]) for out in chosen for into in entering])
        if found is None or _same_or_less(best, found[0]):
            break
        best, chosen = found
    weights = solve(chosen, floor)
    return {labels[index]: _rounded(weight) for index, weight in zip(chosen, weights, strict=True)}


def _labels(chosen: Sequence[int], labels: Sequence[str]) -> list[str]:
    return [labels[index] for index in chosen]


def _rounded(value: float) -> float:
    return round(float(value), WEIGHT_DIGITS)
