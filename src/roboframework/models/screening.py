"""알파의 검사: 쌍으로 후보를 만들고 다섯 검사를 잰다. 날마다의 통계량과 앞으로의 수익률만 받는다.

@doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
"""

import math
import random
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations
from statistics import NormalDist
from types import MappingProxyType
from typing import cast

from roboframework.features import PairForm, daily_slope, pair_values, standard_ranks
from roboframework.market import Instrument

from ._checks import require_real as _require_real
from ._time_blocks import split_time_blocks

OVERLAP = 0.7
SAME = 0.99
POOL_Q = 0.2
_MIN_ROWS = 10
_BINS = 5
_LEVEL = 0.05
_MAX_PERSISTENCE = 0.99


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyMean:
    """날마다의 값의 평균과, 겹치는 날의 자기상관만큼 깎은 t값.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """

    mean: float
    t: float
    day_count: int
    effective_count: float


@dataclass(frozen=True, slots=True, kw_only=True)
class PairLine:
    """쌍 후보의 두 기울기. 어느 쪽이든 t값의 크기가 1보다 작으면 선이 흔들린다.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """

    first: str
    second: str
    form: PairForm
    first_slope: DailyMean
    second_slope: DailyMean

    @property
    def is_unstable(self) -> bool:
        """선이 흔들림."""
        return abs(self.first_slope.t) < 1 or abs(self.second_slope.t) < 1


@dataclass(frozen=True, slots=True, kw_only=True)
class CandidateResult:
    """후보 하나의 검사 1과 4, 가짜 알파로 구한 기준의 배율.

    @doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
    """

    name: str
    is_base: bool
    pair: PairLine | None
    power: DailyMean
    null_scale: float
    persistence: float
    adjusted_power: DailyMean | None
    # 기본 지표를 뺀 예측력의 날마다 값을 앞뒤 둘로 나눈 평균. 방향 검사에 쓴다.
    adjusted_halves: tuple[float, float] | None = None

    @property
    def in_parents(self) -> bool:
        """`prediction_gap`이라 기본 지표를 뺀 예측력 대신 "부모에 들어 있음"으로 적는다."""
        return self.pair is not None and self.pair.form is PairForm.PREDICTION_GAP

    @property
    def judged_t(self) -> float | None:
        """판정에 쓰는 t값. 기본 지표는 예측력, 다른 후보는 기본 지표를 뺀 예측력이다."""
        if self.is_base:
            return self.power.t
        return None if self.adjusted_power is None else self.adjusted_power.t

    @property
    def p_value(self) -> float | None:
        """판정의 t값을 null_scale로 나눈 값의 양쪽 p값. 판정의 t값이 없으면 None."""
        t = self.judged_t
        if t is None:
            return None
        return 2 * (1 - NormalDist().cdf(abs(t) / self.null_scale))

    def required_t(self, tested: int) -> float:
        """서로 다른 후보 tested개를 시험했을 때 넘어야 하는 t값의 크기."""
        return self.null_scale * required_z(tested)

    def is_strong(self, tested: int) -> bool:
        """강한 알파: 판정의 t값이 기준을 넘으면 참. 기본 지표는 참고로만 본다.

        넘지 못해도 "우연으로도 설명된다"는 표시일 뿐이다.
        """
        t = self.judged_t
        return t is not None and abs(t) >= self.required_t(tested)

    def passes(self, tested: int) -> bool:
        """is_strong과 같다. 예전 이름이다."""
        return self.is_strong(tested)


@dataclass(frozen=True, slots=True, kw_only=True)
class TwistedCorrelation:
    """검사 5: 틀어진 자료만의 상관과 같은 관계를 넣은 가짜 자료의 상관, 그 차이.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """

    actual: float
    fake: float
    difference: DailyMean


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    """후보 둘의 검사 2, 3, 5.

    @doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
    """

    first: str
    second: str
    value_correlation: float
    power_correlation: float | None
    twisted: TwistedCorrelation | None

    @property
    def overlaps(self) -> bool:
        """값의 순위 상관이 0.7 이상."""
        return self.value_correlation >= OVERLAP

    @property
    def is_same(self) -> bool:
        """값의 순위 상관이 0.99 이상이라 사실상 같은 알파."""
        return self.value_correlation >= SAME


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceAlpha:
    """비교용 알파: 이미 약한 알파 풀에 든 알파의 정의. 후보가 아니고 겹침만 잰다.

    columns는 features의 열 이름 하나이거나, 쌍이면 부모 둘이다. 쌍이면 form이 있어야 한다.

    @doc: knowledge/semantic/design/Models.md#1312-두-단계-판정
    """

    name: str
    columns: tuple[str, ...]
    form: PairForm | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise TypeError(f"name must be a non-empty str, got {self.name!r}")
        if not isinstance(self.columns, tuple) or any(
            not isinstance(column, str) or not column for column in self.columns
        ):
            raise TypeError(f"columns must be a tuple of non-empty str, got {self.columns!r}")
        if self.form is not None and not isinstance(self.form, PairForm):
            raise TypeError(f"form must be PairForm or None, got {type(self.form).__name__}")
        if len(self.columns) == 1 and self.form is not None:
            raise ValueError("a single column takes no form")
        if len(self.columns) == 2 and self.form is None:
            raise ValueError("a pair needs a form")
        if len(self.columns) not in (1, 2) or len(set(self.columns)) != len(self.columns):
            raise ValueError(f"columns must be one column or two different ones, got {self.columns!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceResult:
    """비교용 알파 하나와 후보들의 값의 순위 상관. 계산할 수 없었으면 correlations가 None이다.

    @doc: knowledge/semantic/design/Models.md#1312-두-단계-판정
    """

    name: str
    columns: tuple[str, ...]
    form: PairForm | None
    day_count: int
    correlations: Mapping[str, float] | None

    @property
    def is_computed(self) -> bool:
        """이번 검사의 날로 값을 계산해 상관을 쟀으면 참."""
        return self.correlations is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class Screening:
    """검사 하나의 결과 값.

    @doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
    """

    first_day: date
    last_day: date
    day_count: int
    answer_days: int
    candidates: tuple[CandidateResult, ...]
    comparisons: tuple[Comparison, ...]
    references: tuple[ReferenceResult, ...] = ()


def required_z(tested: int) -> float:
    """양쪽 5%를 시험한 후보의 수로 나눈 표준정규분포의 값.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """
    if isinstance(tested, bool) or not isinstance(tested, int):
        raise TypeError(f"tested must be int, got {type(tested).__name__}")
    if tested < 1:
        raise ValueError(f"tested must be at least 1, got {tested}")
    return NormalDist().inv_cdf(1 - 0.025 / tested)


def explore_candidates(
    screening: Screening,
    tested: int,
    *,
    rate: float = 0.05,
    seed: int,
    pool: Collection[str] | None = None,
) -> tuple[str, ...]:
    """강한 알파도 약한 알파 풀도 아닌 후보마다 따로 rate의 확률로 골라 실험해 볼 이름을 낸다.

    판정은 시험한 서로 다른 후보의 수 tested로 본다. 강한 알파, 풀에 든 후보(pool을 주지 않으면
    weak_pool(screening, tested)), 기본 지표, 부모에 들어 있는 쌍 후보는 고르지 않는다.
    같은 입력과 씨앗이면 늘 같은 이름을 같은 순서(검사 결과의 후보 순서)로 낸다.

    @doc: knowledge/semantic/design/Models.md#139-탐색
    """
    if not isinstance(screening, Screening):
        raise TypeError(f"screening must be Screening, got {type(screening).__name__}")
    required_z(tested)
    rate = _require_real(rate, "rate")
    if not 0 <= rate <= 1:
        raise ValueError(f"rate must be in [0, 1], got {rate}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError(f"seed must be int, got {type(seed).__name__}")
    taken = set(weak_pool(screening, tested) if pool is None else pool)
    rng = random.Random(seed)
    chosen = []
    for candidate in screening.candidates:
        if (
            candidate.is_base
            or candidate.in_parents
            or candidate.is_strong(tested)
            or candidate.name in taken
        ):
            continue
        # 고르든 말든 후보마다 한 번씩 뽑아, 확률을 바꿔도 같은 후보에 같은 수가 쓰인다.
        if rng.random() < rate:
            chosen.append(candidate.name)
    return tuple(chosen)


def weak_pool(
    screening: Screening,
    tested: int,
    *,
    q: float = POOL_Q,
    pool: Collection[str] = (),
    overlaps: Mapping[frozenset[str], float] | None = None,
) -> tuple[str, ...]:
    """약한 알파 풀에 넣을 후보의 이름. 판정의 t값의 크기가 큰 순서다.

    셋을 모두 지켜야 한다: (1) 판정의 p값으로 tested(M)개에 대해 Benjamini–Hochberg FDR q를 통과,
    (2) 이미 풀에 있는 알파(pool과 검사 결과의 비교용 알파)와 이 함수가 먼저 받은 후보와
    값의 순위 상관 |ρ| < 0.7,
    (3) 기본 지표를 뺀 예측력의 앞뒤 두 쪽의 부호가 같음. 기본 지표와 판정의 t값이 없는 후보는 넣지 않는다.

    @doc: knowledge/semantic/design/Models.md#1312-두-단계-판정
    """
    if not isinstance(screening, Screening):
        raise TypeError(f"screening must be Screening, got {type(screening).__name__}")
    required_z(tested)
    q = _require_real(q, "q")
    if not 0 < q <= 1:
        raise ValueError(f"q must be in (0, 1], got {q}")
    judged = [
        candidate
        for candidate in screening.candidates
        if not candidate.is_base and candidate.p_value is not None
    ]
    judged.sort(key=lambda item: (cast(float, item.p_value), item.name))
    # 이 검사에 없는 후보의 p값은 모르므로 1로 본다. 그래서 M(이 검사의 후보보다 적지 않음)으로 나눈다.
    total = max(tested, len(judged))
    passing = 0
    for rank, candidate in enumerate(judged, start=1):
        if cast(float, candidate.p_value) <= q * rank / total:
            passing = rank
    known = _overlap_table(screening, overlaps)
    references = {
        item.name: item.correlations
        for item in screening.references
        if item.correlations is not None
    }
    chosen: list[str] = []
    # 비교용 알파는 이미 풀에 든 알파의 정의이므로 pool로 주지 않아도 견준다.
    against = list(dict.fromkeys([*pool, *(item.name for item in screening.references)]))
    for candidate in sorted(
        judged[:passing], key=lambda item: (-abs(cast(float, item.judged_t)), item.name)
    ):
        halves = candidate.adjusted_halves
        if halves is None or halves[0] * halves[1] <= 0:
            continue
        if any(
            abs(known.get(frozenset({candidate.name, other}), 0.0)) >= OVERLAP
            or abs(references.get(other, {}).get(candidate.name, 0.0)) >= OVERLAP
            for other in against
        ):
            continue
        chosen.append(candidate.name)
        against.append(candidate.name)
    return tuple(chosen)


def _overlap_table(
    screening: Screening, overlaps: Mapping[frozenset[str], float] | None
) -> dict[frozenset[str], float]:
    """검사 결과의 값의 순위 상관에, 부르는 쪽이 준 것(검사에 없는 짝)을 더한다."""
    table = {
        frozenset({item.first, item.second}): item.value_correlation
        for item in screening.comparisons
    }
    table.update(overlaps or {})
    return table


def daily_mean(values: Sequence[float], lag: int) -> DailyMean:
    """평균과, 뒤로 lag일까지의 자기공분산을 Bartlett 가중으로 더한 분산(Newey-West)의 t값.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """
    count = len(values)
    if count == 0:
        return DailyMean(mean=0.0, t=0.0, day_count=0, effective_count=0.0)
    mean = math.fsum(values) / count
    centered = [value - mean for value in values]
    base = math.fsum(value * value for value in centered) / count
    total = base
    for k in range(1, min(lag, count - 1) + 1):
        weight = 1 - k / (lag + 1)
        total += 2 * weight * math.sumprod(centered[k:], centered[:-k]) / count
    # 음의 자기상관이 커서 0 이하가 되면 깎지 않는다.
    if total <= 0:
        total = base
    if total == 0:
        return DailyMean(mean=mean, t=0.0, day_count=count, effective_count=float(count))
    return DailyMean(
        mean=mean,
        t=mean / math.sqrt(total / count),
        day_count=count,
        effective_count=count * base / total,
    )


@dataclass(frozen=True, slots=True)
class _Day:
    instruments: tuple[Instrument, ...]
    scores: Mapping[str, list[float]]
    answers: list[float]
    volatility: list[float]


def screen_alphas(
    features: Mapping[date, Mapping[Instrument, Mapping[str, object]]],
    returns: Mapping[date, Mapping[Instrument, float]],
    *,
    alphas: Sequence[str],
    base: Sequence[str],
    volatility: str,
    answer_days: int,
    make_pairs: bool = True,
    fake_alphas: int = 50,
    fake_answers: int = 40,
    seed: int = 0,
    references: Sequence[ReferenceAlpha] = (),
) -> Screening:
    """알파와 기본 지표, 그 쌍을 다섯 검사로 잰다.

    references(비교용 알파)는 후보가 아니다. 같은 날과 종목으로 값을 계산해 후보와의 값의 순위
    상관만 재며, 후보의 결과를 바꾸지 않는다.

    @doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
    """
    for value, name in (
        (answer_days, "answer_days"),
        (fake_alphas, "fake_alphas"),
        (fake_answers, "fake_answers"),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be int, got {type(value).__name__}")
        if value < 1:
            raise ValueError(f"{name} must be at least 1, got {value}")
    names = list(dict.fromkeys([*alphas, *base]))
    if not alphas or any(not isinstance(name, str) for name in names):
        raise ValueError("alphas must name at least one column")
    if not isinstance(volatility, str):
        raise TypeError(f"volatility must be str, got {type(volatility).__name__}")
    references = tuple(references)
    for reference in references:
        if not isinstance(reference, ReferenceAlpha):
            raise TypeError(f"references must hold ReferenceAlpha, got {type(reference).__name__}")
    if len({reference.name for reference in references}) != len(references):
        raise ValueError("references must have different names")
    days, dates = _days(features, returns, list(dict.fromkeys([*names, volatility])), volatility)
    blocks = split_time_blocks(len(days), answer_days)
    lag = 2 * answer_days
    base_set = set(base)
    candidates: dict[str, list[list[float]]] = {name: [day.scores[name] for day in days] for name in names}
    lines: dict[str, PairLine] = {}
    parents: dict[str, tuple[str, str]] = {}
    if make_pairs:
        slopes = {
            name: [daily_slope(day.scores[name], day.answers) for day in days] for name in names
        }
        for first, second in combinations(sorted(names), 2):
            for form in PairForm:
                key = f"pair_{form.value}_{first}_vs_{second}"
                candidates[key] = _pair_scores(days, blocks, slopes, first, second, form)
                parents[key] = (first, second)
                lines[key] = PairLine(
                    first=first,
                    second=second,
                    form=form,
                    first_slope=daily_mean(slopes[first], lag),
                    second_slope=daily_mean(slopes[second], lag),
                )
    powers = {
        key: [daily_slope(scores, day.answers) for scores, day in zip(values, days, strict=True)]
        for key, values in candidates.items()
    }
    persistence = {key: _persistence(days, values) for key, values in candidates.items()}
    scales = _null_scales(days, sorted(set(map(_level, persistence.values()))), fake_alphas, lag, seed)
    results = []
    for key, values in candidates.items():
        pair = lines.get(key)
        adjusted, halves = None, None
        if key not in base_set and not (pair is not None and pair.form is PairForm.PREDICTION_GAP):
            controls = [name for name in base if name != key]
            if key in parents:
                controls += [name for name in parents[key] if name not in controls]
            adjusted, halves = _adjusted_power(days, values, controls, lag)
        results.append(
            CandidateResult(
                name=key,
                is_base=key in base_set,
                pair=pair,
                power=daily_mean(powers[key], lag),
                null_scale=scales[_level(persistence[key])],
                persistence=persistence[key],
                adjusted_power=adjusted,
                adjusted_halves=halves,
            )
        )
    comparisons = [
        Comparison(
            first=one,
            second=other,
            value_correlation=statistics.fmean(
                daily_slope(x, y) for x, y in zip(candidates[one], candidates[other], strict=True)
            ),
            power_correlation=_pearson(powers[one], powers[other]),
            twisted=(
                _twisted(days, one, other, fake_answers, lag, seed)
                if one not in parents and other not in parents
                else None
            ),
        )
        for one, other in _compared(names, parents)
    ]
    return Screening(
        first_day=dates[0],
        last_day=dates[-1],
        day_count=len(days),
        answer_days=answer_days,
        candidates=tuple(results),
        comparisons=tuple(comparisons),
        references=tuple(
            _reference(features, days, dates, blocks, candidates, reference)
            for reference in references
        ),
    )


def _reference(
    features: Mapping[date, Mapping[Instrument, Mapping[str, object]]],
    days: Sequence[_Day],
    dates: Sequence[date],
    blocks: Sequence,
    candidates: Mapping[str, list[list[float]]],
    reference: ReferenceAlpha,
) -> ReferenceResult:
    """비교용 알파의 값을 검사의 날과 종목으로 계산해 후보마다 값의 순위 상관을 잰다.

    후보의 줄 가운데 비교용 알파의 열도 숫자인 종목만 쓰고, 그 종목들로 점수와 정답을 다시
    순위로 바꾼다. 그런 종목이 _MIN_ROWS보다 적은 날은 뺀다.
    """
    rows: list[list[int] | None] = []
    columns: list[dict[str, list[float]] | None] = []
    answers: list[list[float] | None] = []
    for day, when in zip(days, dates, strict=True):
        found = features[when]
        chosen, values = [], []
        for number, instrument in enumerate(day.instruments):
            raw = [found[instrument].get(column) for column in reference.columns]
            if all(map(_is_number, raw)):
                chosen.append(number)
                values.append([float(cast(float, value)) for value in raw])
        if len(chosen) < _MIN_ROWS:
            rows.append(None)
            columns.append(None)
            answers.append(None)
            continue
        rows.append(chosen)
        columns.append(
            {
                column: standard_ranks([row[index] for row in values])
                for index, column in enumerate(reference.columns)
            }
        )
        answers.append(
            day.answers if len(chosen) == len(day.answers) else standard_ranks(
                [day.answers[number] for number in chosen]
            )
        )
    values = _reference_values(blocks, columns, answers, reference)
    usable = [number for number, value in enumerate(values) if value is not None]
    if not usable or 2 * len(usable) < len(days):
        return ReferenceResult(
            name=reference.name,
            columns=reference.columns,
            form=reference.form,
            day_count=len(usable),
            correlations=None,
        )
    correlations = {}
    for key, scores in candidates.items():
        daily = []
        for number in usable:
            chosen = cast(list[int], rows[number])
            full = scores[number]
            if len(full) != len(days[number].instruments):
                continue
            mine = full if len(chosen) == len(full) else standard_ranks([full[n] for n in chosen])
            daily.append(daily_slope(mine, cast(list[float], values[number])))
        correlations[key] = statistics.fmean(daily) if daily else 0.0
    return ReferenceResult(
        name=reference.name,
        columns=reference.columns,
        form=reference.form,
        day_count=len(usable),
        correlations=MappingProxyType(correlations),
    )


def _reference_values(
    blocks: Sequence,
    columns: Sequence[Mapping[str, list[float]] | None],
    answers: Sequence[list[float] | None],
    reference: ReferenceAlpha,
) -> list[list[float] | None]:
    """날마다 비교용 알파의 순위 점수. 쌍이면 후보의 쌍과 같은 네 토막의 선으로 낸다."""
    if reference.form is None:
        (column,) = reference.columns
        return [None if day is None else day[column] for day in columns]
    first, second = reference.columns
    slopes = {
        name: [
            None if day is None else daily_slope(day[name], cast(list[float], answer))
            for day, answer in zip(columns, answers, strict=True)
        ]
        for name in (first, second)
    }
    result: list[list[float] | None] = [None] * len(columns)
    for block in blocks:
        learned = [number for number in block.learning if columns[number] is not None]
        if not learned:
            continue
        first_slope = statistics.fmean(cast(float, slopes[first][n]) for n in learned)
        second_slope = statistics.fmean(cast(float, slopes[second][n]) for n in learned)
        for number in block.stopping:
            day = columns[number]
            if day is None:
                continue
            if first_slope == 0 and second_slope == 0:
                result[number] = [0.0] * len(day[first])
                continue
            result[number] = standard_ranks(
                pair_values(reference.form, first_slope, second_slope, day[first], day[second])
            )
    return result


def _days(
    features: Mapping[date, Mapping[Instrument, Mapping[str, object]]],
    returns: Mapping[date, Mapping[Instrument, float]],
    columns: Sequence[str],
    volatility: str,
) -> tuple[list[_Day], list[date]]:
    """모든 열과 정답이 있는 종목만 남긴 날. 종목이 너무 적은 날은 뺀다."""
    days, dates = [], []
    for day in sorted(set(features) & set(returns)):
        lines = []
        for instrument in sorted(features[day], key=lambda item: item.symbol):
            row = features[day][instrument]
            answer = returns[day].get(instrument)
            values = [row.get(column) for column in columns]
            if _is_number(answer) and all(map(_is_number, values)):
                lines.append((instrument, [float(v) for v in values], float(answer)))
        if len(lines) < _MIN_ROWS:
            continue
        scores = {
            column: standard_ranks([values[index] for _, values, _ in lines])
            for index, column in enumerate(columns)
        }
        days.append(
            _Day(
                instruments=tuple(instrument for instrument, _, _ in lines),
                scores=scores,
                answers=standard_ranks([answer for _, _, answer in lines]),
                volatility=[values[columns.index(volatility)] for _, values, _ in lines],
            )
        )
        dates.append(day)
    return days, dates


def _is_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, int | float)
        and math.isfinite(value)
    )


def _pair_scores(
    days: Sequence[_Day],
    blocks: Sequence,
    slopes: Mapping[str, list[float]],
    first: str,
    second: str,
    form: PairForm,
) -> list[list[float]]:
    """네 토막마다 나머지 셋(앞뒤로 정답까지의 날을 띄움)에서 맞춘 선으로 그 토막의 값을 낸다."""
    result: list[list[float]] = [[] for _ in days]
    for block in blocks:
        first_slope = statistics.fmean(slopes[first][number] for number in block.learning)
        second_slope = statistics.fmean(slopes[second][number] for number in block.learning)
        for number in block.stopping:
            day = days[number]
            if first_slope == 0 and second_slope == 0:
                result[number] = [0.0] * len(day.answers)
                continue
            values = pair_values(
                form, first_slope, second_slope, day.scores[first], day.scores[second]
            )
            result[number] = standard_ranks(values)
    return result


def _persistence(days: Sequence[_Day], values: Sequence[list[float]]) -> float:
    """이웃한 날 사이에 같은 종목들의 점수가 닮은 정도(상관의 평균)."""
    correlations = []
    for number in range(1, len(days)):
        before = dict(zip(days[number - 1].instruments, values[number - 1], strict=True))
        pairs = [
            (before[item], value)
            for item, value in zip(days[number].instruments, values[number], strict=True)
            if item in before
        ]
        correlation = _pearson([a for a, _ in pairs], [b for _, b in pairs])
        if correlation is not None:
            correlations.append(correlation)
    return statistics.fmean(correlations) if correlations else 0.0


def _level(persistence: float) -> float:
    clipped = min(max(persistence, 0.0), _MAX_PERSISTENCE)
    return round(round(clipped / _LEVEL) * _LEVEL, 2)


def _null_scales(
    days: Sequence[_Day], levels: Sequence[float], count: int, lag: int, seed: int
) -> dict[float, float]:
    """이웃한 날의 닮음이 같고 정답과 관계없는 가짜 알파 count개의 t값이 흩어진 크기.

    알파의 닮음이 정답의 겹침과 만나 t값이 부푸는 만큼을 잰다. 진짜 알파의 t값을 이것으로 견준다.
    """
    scales = {}
    for level in levels:
        rng = random.Random(f"{seed}-{level}")
        squares = []
        noise = math.sqrt(1 - level * level)
        for _ in range(count):
            state: dict[Instrument, float] = {}
            powers = []
            for day in days:
                state = {
                    item: level * state[item] + noise * rng.gauss(0, 1)
                    if item in state
                    else rng.gauss(0, 1)
                    for item in day.instruments
                }
                scores = standard_ranks([state[item] for item in day.instruments])
                powers.append(daily_slope(scores, day.answers))
            squares.append(daily_mean(powers, lag).t ** 2)
        scale = math.sqrt(statistics.fmean(squares))
        scales[level] = scale if scale > 0 else 1.0
    return scales


def _adjusted_power(
    days: Sequence[_Day], values: Sequence[list[float]], controls: Sequence[str], lag: int
) -> tuple[DailyMean, tuple[float, float] | None]:
    """날마다 기본 지표(쌍이면 부모도)와 그 제곱으로 설명되는 몫을 빼고 남은 것의 예측력."""
    powers = []
    for day, scores in zip(days, values, strict=True):
        regressors = [[1.0] * len(scores)]
        for name in controls:
            regressors.append(day.scores[name])
            regressors.append([value * value for value in day.scores[name]])
        residual = _residual(scores, regressors)
        if residual is None:
            continue
        correlation = _pearson(residual, day.answers)
        if correlation is not None:
            powers.append(correlation)
    half = len(powers) // 2
    halves = None
    if half:
        halves = (statistics.fmean(powers[:half]), statistics.fmean(powers[half:]))
    return daily_mean(powers, lag), halves


def _residual(target: Sequence[float], regressors: Sequence[Sequence[float]]) -> list[float] | None:
    """최소제곱으로 설명하고 남은 것. 설명하는 값이 서로 겹쳐 풀 수 없으면 None."""
    size = len(regressors)
    matrix = [[math.sumprod(a, b) for b in regressors] for a in regressors]
    rows = [[*row, math.sumprod(a, target)] for row, a in zip(matrix, regressors, strict=True)]
    for i in range(size):
        pivot = max(range(i, size), key=lambda r: abs(rows[r][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        if abs(rows[i][i]) <= 1e-9 * max(1.0, matrix[i][i]):
            return None
        for lower in range(i + 1, size):
            ratio = rows[lower][i] / rows[i][i]
            rows[lower] = [a - ratio * b for a, b in zip(rows[lower], rows[i], strict=True)]
    solution = [0.0] * size
    for i in reversed(range(size)):
        known = math.sumprod(rows[i][i + 1 : size], solution[i + 1 :])
        solution[i] = (rows[i][size] - known) / rows[i][i]
    return [
        value - math.sumprod(solution, [column[n] for column in regressors])
        for n, value in enumerate(target)
    ]


def _pearson(one: Sequence[float], other: Sequence[float]) -> float | None:
    """피어슨 상관. 줄이 셋보다 적거나 한쪽이 모두 같으면 None."""
    if len(one) < 3:
        return None
    first, second = statistics.fmean(one), statistics.fmean(other)
    x = [value - first for value in one]
    y = [value - second for value in other]
    size = math.sumprod(x, x) * math.sumprod(y, y)
    if size <= 0:
        return None
    return math.sumprod(x, y) / math.sqrt(size)


def _compared(names: Sequence[str], parents: Mapping[str, tuple[str, str]]) -> list[tuple[str, str]]:
    """알파와 기본 지표끼리 모두, 쌍 후보는 알파·기본 지표 모두와 같은 부모의 다른 쌍 후보와 견준다."""
    pairs = list(combinations(names, 2))
    seen = set(pairs)
    for key, family in parents.items():
        for name in names:
            pairs.append((key, name))
        for other, other_family in parents.items():
            if other != key and other_family == family and (other, key) not in seen:
                pairs.append((key, other))
                seen.add((key, other))
    return pairs


def _twisted(
    days: Sequence[_Day], one: str, other: str, count: int, lag: int, seed: int
) -> TwistedCorrelation:
    """검사 5. 같은 관계와 변동성에 따른 오차의 크기를 남긴 가짜 정답 count개와 견준다."""
    actual = _twisted_daily(days, one, other, [day.answers for day in days])
    rng = random.Random(f"{seed}-{one}-{other}")
    first_weight, second_weight = _two_slopes(days, one, other)
    fakes: list[list[float | None]] = []
    for _ in range(count):
        answers = []
        for day in days:
            fitted = [
                first_weight * x + second_weight * y
                for x, y in zip(day.scores[one], day.scores[other], strict=True)
            ]
            errors = [answer - value for answer, value in zip(day.answers, fitted, strict=True)]
            shuffled = _shuffle_in_bins(errors, day.volatility, rng)
            answers.append(
                standard_ranks([value + error for value, error in zip(fitted, shuffled, strict=True)])
            )
        fakes.append(_twisted_daily(days, one, other, answers))
    differences, real, fake = [], [], []
    for number, value in enumerate(actual):
        drawn = [series[number] for series in fakes if series[number] is not None]
        if value is None or not drawn:
            continue
        average = statistics.fmean(drawn)
        differences.append(value - average)
        real.append(value)
        fake.append(average)
    return TwistedCorrelation(
        actual=statistics.fmean(real) if real else 0.0,
        fake=statistics.fmean(fake) if fake else 0.0,
        difference=daily_mean(differences, lag),
    )


def _twisted_daily(
    days: Sequence[_Day], one: str, other: str, answers: Sequence[Sequence[float]]
) -> list[float | None]:
    """날마다, 하나라도 틀어진 줄에서 두 알파의 상관."""
    slopes = {name: _pooled_slope(days, name, answers) for name in (one, other)}
    result: list[float | None] = []
    for day, answer in zip(days, answers, strict=True):
        twisted = [False] * len(answer)
        for name in (one, other):
            misses = [abs(y - slopes[name] * x) for x, y in zip(day.scores[name], answer, strict=True)]
            middle = statistics.median(misses)
            twisted = [flag or miss > middle for flag, miss in zip(twisted, misses, strict=True)]
        chosen = [n for n, flag in enumerate(twisted) if flag]
        result.append(
            _pearson([day.scores[one][n] for n in chosen], [day.scores[other][n] for n in chosen])
        )
    return result


def _pooled_slope(days: Sequence[_Day], name: str, answers: Sequence[Sequence[float]]) -> float:
    top = math.fsum(math.sumprod(day.scores[name], answer) for day, answer in zip(days, answers, strict=True))
    bottom = math.fsum(math.sumprod(day.scores[name], day.scores[name]) for day in days)
    return top / bottom if bottom else 0.0


def _two_slopes(days: Sequence[_Day], one: str, other: str) -> tuple[float, float]:
    """두 알파로 정답을 함께 설명하는 계수(모든 날을 묶은 최소제곱)."""
    xx = math.fsum(math.sumprod(d.scores[one], d.scores[one]) for d in days)
    yy = math.fsum(math.sumprod(d.scores[other], d.scores[other]) for d in days)
    xy = math.fsum(math.sumprod(d.scores[one], d.scores[other]) for d in days)
    xa = math.fsum(math.sumprod(d.scores[one], d.answers) for d in days)
    ya = math.fsum(math.sumprod(d.scores[other], d.answers) for d in days)
    determinant = xx * yy - xy * xy
    if determinant <= 1e-12 * max(xx * yy, 1.0):
        return (xa / xx if xx else 0.0), 0.0
    return (xa * yy - ya * xy) / determinant, (ya * xx - xa * xy) / determinant


def _shuffle_in_bins(errors: Sequence[float], volatility: Sequence[float], rng: random.Random) -> list[float]:
    """같은 날 변동성이 비슷한 종목끼리(다섯 묶음) 오차를 섞는다."""
    order = sorted(range(len(errors)), key=lambda n: (volatility[n], n))
    result = list(errors)
    for bin_number in range(_BINS):
        members = order[len(order) * bin_number // _BINS : len(order) * (bin_number + 1) // _BINS]
        values = [errors[n] for n in members]
        rng.shuffle(values)
        for n, value in zip(members, values, strict=True):
            result[n] = value
    return result
