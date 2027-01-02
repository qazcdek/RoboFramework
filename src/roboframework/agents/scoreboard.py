"""성적표의 셈(평가·진화 순환의 단계 2): 굳힌 줄에서 팔마다의 지표와, 판과 무작위 제안기의 견줌과, 한 번의 판정을 낸다.

순수 함수뿐이다. 파일, 시각, 확인 장부를 읽지 않는다. 식의 주인은 진화 설계(Evolution.md 2.2, 2.4)다.

@doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
"""

import math
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# 관문 1(1층): S가 0보다 크고 m이 이 값 이상.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
GATE1_MIN_M = 0.5
# 앞의 통과한 것 모두와 상관이 이 값 미만이면 새것.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
NEW_BELOW = 0.7
# 견줌의 문턱 표: 실효 바탕 수 B* → (K = 1, K = 2)의 t값. 없는 B*는 바로 아래 있는 것(더 큰 문턱)을 쓴다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
T_VALUES: Mapping[int, tuple[float, float]] = {
    4: (2.353, 3.182), 5: (2.132, 2.776), 6: (2.015, 2.571), 7: (1.943, 2.447), 8: (1.895, 2.365), 9: (1.860, 2.306),
    10: (1.833, 2.262), 11: (1.812, 2.228), 13: (1.782, 2.179), 16: (1.753, 2.131), 21: (1.725, 2.086),
    31: (1.697, 2.042)}
# 판정에 필요한 가장 적은 B*, 두 팔의 값이 없는 비율의 차이의 한도, 가르려는 차이, 검정력 80%의 z.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
MIN_BASES = 4
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
MISSING_GAP = 0.10
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
TARGET_DIFFERENCE = 0.3
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
POWER_Z = 0.8416
# 첫 분기 끝에는 설계 효과가 이보다 작아도 이 값으로 본다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
FIRST_DESIGN_EFFECT = 1.5
# 겨룸을 닫는 분기 끝(다섯째, 65주): 필요한 수가 모자라도 판정하거나 "판정 없이 닫음"으로 끝낸다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
FINAL_CHECK = 5
_Z95 = 1.96
_FILL_AT = 0.1
_EPSILON = 1e-9


@dataclass(frozen=True)
class ScoreRow:
    """굳힌 줄 하나에서 셈에 쓰는 칸. m이 None이면 값이 없는 것(실패, 잴 수 없음)이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """

    week: str
    arm: str
    base: str | None
    m: float | None
    sharpe: float | None = None
    experiment_id: str | None = None
    span: tuple[str | None, str | None] | None = None
    nearest: float | None = None
    nearest_passed: float | None = None
    cpu_seconds: float | None = None

    @property
    def passed(self) -> bool:
        """관문 1을 지났나. 값이 없으면 지나지 못한 것이다."""
        return self.m is not None and self.m >= GATE1_MIN_M and self.sharpe is not None and self.sharpe > 0

    @property
    def is_new(self) -> bool:
        """관문 1을 지나고, 앞의 통과한 것 모두와 상관이 NEW_BELOW 미만인가."""
        return self.passed and (self.nearest_passed is None or self.nearest_passed < NEW_BELOW)


@dataclass(frozen=True)
class ArmMetrics:
    """팔 하나의 지표. 셀 수 없는 것은 None이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """

    n: int
    passed: int
    pass_rate: float | None
    pass_low: float | None
    pass_high: float | None
    measured: int
    mean_m: float | None
    error_m: float | None
    novelty: float | None
    new: int
    new_share: float | None
    new_per_1000_krw: float | None
    new_per_cpu_hour: float | None
    bases: int
    top_base_share: float | None


@dataclass(frozen=True)
class WeekDifference:
    """견준 주 하나: 낸 주, 두 팔의 잰 수, 차이 `d_w`, 무게 `h_w`. 고르기 구간이 바뀐 주는 둘로 나뉜다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """

    week: str
    n: int
    n_control: int
    difference: float
    h: float


@dataclass(frozen=True)
class Comparison:
    """판 하나와 무작위 제안기의 견줌. `weeks`부터 `effective_bases`까지는 잰 줄만의 셈(`z_잰`)이다. 셀 수 없는 것은 None이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """

    weeks: int
    h: float
    difference: float | None
    design_effect: float | None
    effective_bases: int
    z_measured: float | None
    z_filled: float | None
    z_passed: float | None
    fill_value: float | None
    ran: int
    ran_control: int
    missing: float | None
    missing_control: float | None
    weeks_alone: int
    by_week: tuple[WeekDifference, ...] = ()

    @property
    def z(self) -> float | None:
        """`z_m`: 두 셈의 작은 쪽."""
        return None if self.z_measured is None or self.z_filled is None else min(self.z_measured, self.z_filled)


@dataclass(frozen=True)
class WeeklyStatistic:
    """주마다 견준 셈 하나(Evolution.md 2.2의 2~5). 셀 수 없는 것은 None이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """

    weeks: int
    h: float
    difference: float | None
    independent: float | None
    by_base: float | None
    by_week: float | None
    bases: float
    z: float | None

    @property
    def variance(self) -> float | None:
        """셋 가운데 가장 큰 흔들림."""
        found = (self.independent, self.by_base, self.by_week)
        return None if any(item is None for item in found) else max(found)  # type: ignore[type-var]


def first_runs(rows: Iterable[ScoreRow]) -> list[ScoreRow]:
    """팔마다 같은 실험 ID는 맨 앞의 줄 하나만. ID가 없는 줄은 그대로 둔다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    seen: set[tuple[str, str]] = set()
    found = []
    for row in rows:
        key = (row.arm, row.experiment_id or "")
        if row.experiment_id is not None and key in seen:
            continue
        seen.add(key)
        found.append(row)
    return found


def wilson(passed: int, n: int) -> tuple[float, float]:
    """지난 비율의 Wilson 95% 구간.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    rate, square = passed / n, _Z95 ** 2
    middle = rate + square / (2 * n)
    half = _Z95 * math.sqrt(rate * (1 - rate) / n + square / (4 * n * n))
    return (middle - half) / (1 + square / n), (middle + half) / (1 + square / n)


def arm_metrics(rows: Sequence[ScoreRow], *, spent_krw: float | None = None) -> ArmMetrics:
    """팔 하나의 줄(first_runs로 거른 것)에서 통과율, 평균 m, 새로움, 쓸모. spent_krw는 그 팔이 쓴 LLM 원이고,
    없거나 0이면 원마다의 쓸모는 None이다. CPU 시간을 모르는 줄이 있으면 시간마다의 쓸모는 None이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    n, passed = len(rows), sum(row.passed for row in rows)
    values = [row.m for row in rows if row.m is not None]
    mean = sum(values) / len(values) if values else None
    error = None
    if mean is not None and len(values) > 1:
        error = math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1) / len(values))
    distances = [1 - row.nearest for row in rows if row.nearest is not None]
    new = sum(row.is_new for row in rows)
    known_cpu = [row.cpu_seconds for row in rows if row.cpu_seconds is not None]
    hours = sum(known_cpu) / 3600 if rows and len(known_cpu) == n else 0.0
    low, high = wilson(passed, n) if n else (None, None)
    bases = Counter(row.base for row in rows)
    return ArmMetrics(
        n=n, passed=passed, pass_rate=passed / n if n else None, pass_low=low, pass_high=high, measured=len(values),
        mean_m=mean, error_m=error, novelty=sum(distances) / len(distances) if distances else None, new=new,
        new_share=new / n if n else None, new_per_1000_krw=new / (spent_krw / 1000) if spent_krw else None,
        new_per_cpu_hour=new / hours if hours > 0 else None,
        bases=len(bases), top_base_share=max(bases.values()) / n if n else None)


def week_cells(rows: Sequence[ScoreRow]) -> list[tuple[Hashable, ...]]:
    """줄마다 견줄 칸: 낸 주와 고르기 구간. 값이 없는 줄은 구간이 없으므로 같은 주에서 바로 앞에 잰 줄의 구간을, 없으면
    바로 뒤의 것을 쓴다. 그 주에 잰 줄이 하나도 없으면 구간 없이 한 칸이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    spans: dict[str, list[tuple[int, Hashable]]] = defaultdict(list)
    for place, row in enumerate(rows):
        if row.m is not None:
            spans[row.week].append((place, row.span))
    found = []
    for place, row in enumerate(rows):
        span: Hashable = row.span
        if row.m is None:
            before = [item for at, item in spans[row.week] if at < place]
            after = [item for at, item in spans[row.week] if at > place]
            span = before[-1] if before else after[0] if after else None
        found.append((row.week, span))
    return found


def percentile(values: Sequence[float], share: float) -> float:
    """작은 차례로 놓고 `share × (수 − 1)`째 자리(첫 자리가 0)를 앞뒤 값의 직선으로 읽는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    ordered = sorted(values)
    place = share * (len(ordered) - 1)
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (place - low) * (ordered[high] - ordered[low])


def weekly_statistic(items: Iterable[tuple[Hashable, bool, str | None, float]]) -> WeeklyStatistic:
    """(칸, 판인가, 바탕, 값)들에서 두 팔이 모두 있는 칸만 남겨 주마다 견준다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    cells: dict[Hashable, tuple[list, list]] = {}
    for cell, is_arm, base, value in items:
        cells.setdefault(cell, ([], []))[0 if is_arm else 1].append((base, value))
    both = [pair for pair in cells.values() if pair[0] and pair[1]]
    weights: list[float] = []
    differences: list[float] = []
    squares, count = 0.0, 0
    moved: dict[str | None, float] = defaultdict(float)
    shares: dict[str | None, float] = defaultdict(float)
    for pair in both:
        sizes = [len(part) for part in pair]
        means = [sum(value for _, value in part) / len(part) for part in pair]
        h = sizes[0] * sizes[1] / (sizes[0] + sizes[1])
        weights.append(h)
        differences.append(means[0] - means[1])
        count += sum(sizes)
        for part, n, mean, sign in zip(pair, sizes, means, (1, -1), strict=True):
            for base, value in part:
                error = value - mean
                squares += error ** 2
                shares[base] += h / n
                moved[base] += sign * (h / n) * math.sqrt(n / (n - 1)) * error if n > 1 else 0.0
    weeks, h_total = len(both), sum(weights)
    if not both:
        return WeeklyStatistic(0, 0.0, None, None, None, None, 0.0, None)
    difference = sum(h * d for h, d in zip(weights, differences, strict=True)) / h_total
    bases = sum(shares.values()) ** 2 / sum(value ** 2 for value in shares.values())
    freedom = count - 2 * weeks
    independent = squares / freedom * h_total if freedom > 0 and squares > _EPSILON ** 2 else None
    b = len(shares)
    by_base = b / (b - 1) * sum(value ** 2 for value in moved.values()) if b > 1 else None
    by_week = weeks / (weeks - 1) * sum((h * (d - difference)) ** 2 for h, d in zip(
        weights, differences, strict=True)) if weeks > 1 else None
    found = WeeklyStatistic(weeks, h_total, difference, independent, by_base, by_week, bases, None)
    if found.variance is None:
        return found
    return WeeklyStatistic(weeks, h_total, difference, independent, by_base, by_week, bases,
                           h_total * difference / math.sqrt(found.variance))


def compare(rows: Sequence[ScoreRow], arm: str, control: str) -> Comparison:
    """판(arm)과 무작위 제안기(control)의 줄을 주마다 견준다. rows는 기록의 차례이고 first_runs로 거른 것이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    used = [row for row in rows if row.arm in (arm, control)]
    placed = list(zip(week_cells(used), used, strict=True))
    arms: dict[Hashable, set[str]] = defaultdict(set)
    for cell, row in placed:
        arms[cell].add(row.arm)
    together = [(cell, row) for cell, row in placed if len(arms[cell]) == 2]
    values = [row.m for _, row in together if row.m is not None]
    fill = percentile(values, _FILL_AT) if values else None
    measured = weekly_statistic((cell, row.arm == arm, row.base, row.m) for cell, row in together if row.m is not None)
    filled = None if fill is None else weekly_statistic(
        (cell, row.arm == arm, row.base, fill if row.m is None else row.m) for cell, row in together)
    gate = weekly_statistic((cell, row.arm == arm, row.base, float(row.passed)) for cell, row in together)
    sides = [[row for _, row in together if (row.arm == arm) is wanted] for wanted in (True, False)]
    missing = [sum(row.m is None for row in side) / len(side) if side else None for side in sides]
    independent, variance = measured.independent, measured.variance
    return Comparison(
        weeks=measured.weeks, h=measured.h, difference=measured.difference,
        design_effect=None if variance is None or independent is None else variance / independent,
        effective_bases=math.floor(measured.bases + 0.5 + _EPSILON), z_measured=measured.z,
        z_filled=None if filled is None else filled.z, z_passed=gate.z, fill_value=fill, ran=len(sides[0]),
        ran_control=len(sides[1]), missing=missing[0], missing_control=missing[1],
        weeks_alone=sum(len(found) == 1 for found in arms.values()), by_week=_by_week(together, arm))


def _by_week(together: Sequence[tuple[tuple[Hashable, ...], ScoreRow]], arm: str) -> tuple[WeekDifference, ...]:
    # 주의 차례로 적은 d_w(잰 줄만). 앞뒤 주가 이어 닮았는지 사람이 본다.
    cells: dict[tuple[Hashable, ...], tuple[list[float], list[float]]] = {}
    for cell, row in together:
        if row.m is not None:
            cells.setdefault(cell, ([], []))[0 if row.arm == arm else 1].append(row.m)
    found = [WeekDifference(str(cell[0]), len(one), len(two), sum(one) / len(one) - sum(two) / len(two),
                            len(one) * len(two) / (len(one) + len(two)))
             for cell, (one, two) in cells.items() if one and two]
    return tuple(sorted(found, key=lambda item: item.week))


def threshold(effective_bases: int, k: int) -> float | None:
    """`t*`. B*가 MIN_BASES보다 작으면 None. k는 1이나 2다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    if k not in (1, 2):
        raise ValueError("a contest holds one or two versions")
    known = [bases for bases in T_VALUES if bases <= effective_bases]
    return T_VALUES[max(known)][k - 1] if known else None


def blocked(found: Comparison, *, k: int, check: int) -> str | None:
    """check번째 분기 끝에 판정하지 않는 까닭: `few`(모자람), `failures_differ`(실패가 다름). 없으면 None. 차이는 보지
    않는다. FINAL_CHECK에서는 필요한 수를 묻지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    limit = threshold(found.effective_bases, k)
    if found.weeks < 2 or limit is None or found.z is None or found.design_effect is None:
        return "few"
    effect = max(found.design_effect, FIRST_DESIGN_EFFECT) if check == 1 else found.design_effect
    if check < FINAL_CHECK and effect / found.h > (TARGET_DIFFERENCE / (limit + POWER_Z)) ** 2:
        return "few"
    if found.missing is None or found.missing_control is None or \
            abs(found.missing - found.missing_control) > MISSING_GAP + _EPSILON:
        return "failures_differ"
    return None


def judge(found: Mapping[str, Comparison], *, k: int) -> dict[str, str]:
    """겨룸의 판마다의 답: `passed`, `not_passed`, `worse`(두 셈이 모두 K = 1의 `−t*` 이하). k는 겨룸을 시작할 때의 판의 수다(하나만 판정해도 그대로). 둘이면 Holm이다: 하나가 K = 2의 문턱을 지난
    뒤에만 다른 하나를 K = 1의 문턱과 견준다. blocked가 없는 것만 준다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    limits = {arm: (threshold(item.effective_bases, 1), threshold(item.effective_bases, k))
              for arm, item in found.items()}
    if any(one is None or item.z is None for (one, _), item in zip(limits.values(), found.values(), strict=True)):
        raise ValueError("the comparisons cannot be judged yet")
    first = {arm for arm, item in found.items() if item.z >= limits[arm][1]}  # type: ignore[operator]
    answers = {}
    for arm, item in found.items():
        one: Any = limits[arm][0]
        if arm in first or (first and item.z >= one):  # type: ignore[operator]
            answers[arm] = "passed"
        elif max(item.z_measured, item.z_filled) <= -one:  # type: ignore[type-var,operator]
            answers[arm] = "worse"
        else:
            answers[arm] = "not_passed"
    return answers


def decide(found: Mapping[str, Comparison], check: int) -> tuple[str, dict[str, str | None], dict[str, str]]:
    """check번째 분기 끝의 결정: (`wait`·`judged`·`closed`, 판마다의 막힌 까닭, 판마다의 답). 판이 모두 판정할 수 있을
    때 판정한다. 마감(FINAL_CHECK)에는 판정할 수 있는 판만 판정하고 나머지의 답은 `undecided`(판정 없이 닫음)다. 하나도
    판정할 수 없으면 `closed`다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    reasons = {arm: blocked(item, k=len(found), check=check) for arm, item in found.items()}
    ready = {arm: item for arm, item in found.items() if reasons[arm] is None}
    if len(ready) < len(found) and check < FINAL_CHECK:
        return "wait", reasons, {}
    answers = judge(ready, k=len(found)) if ready else {}
    return "judged" if ready else "closed", reasons, {arm: answers.get(arm, "undecided") for arm in found}
