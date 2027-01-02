"""1층의 합격 기준: 문턱을 한곳에 두고, 관문의 값과 판정을 셈한다.

@doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
"""

import dataclasses
import math
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from roboframework.backtest import adjusted_sharpe
from roboframework.backtest.baselines import BASELINE_NAMES
from roboframework.models import daily_mean

# 연 Sharpe를 날 수의 t값으로 바꾸는 한 해의 거래일 수.
_YEAR_DAYS = 252
# 날마다 차이의 t값을 재려면 이만큼의 날이 있어야 한다.
_MIN_DIFFERENCE_DAYS = 3
# 회귀의 나머지가 원래 흩어짐의 이만큼도 안 되면 셈의 끝자리로 본다.
_NO_REST = 1e-20


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptanceCriteria:
    """9.3과 9.4의 문턱. 사용자의 답(9.10)으로 바뀔 수 있는 값은 필드 하나씩이다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    version: int = 4
    min_validation_days: int = 504
    choosing_m: float = 0.5
    confirmation_m: float = 1.645
    min_reference_wins: int = 4
    holdout_m: float = 0.0
    quarter_share: float = 0.5
    year_t_floor: float = -2.0
    stress_ic_t_floor: float = -2.0
    stress_sharpe_floor: float = -1.0
    cost_multiple: float = 1.5
    replace_t: float = 1.0
    confirmations_per_quarter: int = 3
    confirmations_total: int = 10
    quarter_days: int = 63
    # 판 3(R77): 확인으로 인정할 잰 구간. 못 채우면 장부에 적기 전에 거절한다.
    min_confirmation_days: int = 650
    min_value_stocks: int = 100
    value_day_share: float = 0.95

    def __post_init__(self) -> None:
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if field.type is int:
                if not isinstance(value, int) or isinstance(value, bool):
                    raise TypeError(f"{field.name} must be int, got {type(value).__name__}")
                if value < 1:
                    raise ValueError(f"{field.name} must be at least 1, got {value}")
            else:
                if not isinstance(value, int | float) or isinstance(value, bool):
                    raise TypeError(f"{field.name} must be a number, got {type(value).__name__}")
                if not math.isfinite(value):
                    raise ValueError(f"{field.name} must be finite, got {value}")
        if self.min_reference_wins > len(BASELINE_NAMES):
            raise ValueError(f"min_reference_wins must not exceed {len(BASELINE_NAMES)}")
        if self.cost_multiple < 1:
            raise ValueError(f"cost_multiple must be at least 1, got {self.cost_multiple}")
        if not 0 <= self.value_day_share <= 1:
            raise ValueError(f"value_day_share must be in [0, 1], got {self.value_day_share}")
        if not 0 <= self.quarter_share <= 1:
            raise ValueError(f"quarter_share must be in [0, 1], got {self.quarter_share}")
        if self.confirmations_per_quarter > self.confirmations_total:
            raise ValueError("confirmations_per_quarter must not exceed confirmations_total")

    def to_document(self) -> dict[str, int | float]:
        """결과와 장부에 적는 JSON 값."""
        return {field.name: getattr(self, field.name) for field in dataclasses.fields(self)}


# 1층 기준 판 4(9.3, S89)의 문턱. 문턱을 바꾸면 판을 올린다.
# @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
CRITERIA = AcceptanceCriteria()
# 2층의 기준 판 2(Portfolio.md 12.3)의 문턱. 값은 1층과 같은 필드에 있다: confirmation_m은 m₂의 문턱,
# stress_ic_t_floor는 2020년의 t_더함의 문턱이다. 한도와 잰 구간의 문턱도 1층과 같다.
# @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
PORTFOLIO_CRITERIA = AcceptanceCriteria(version=2, min_reference_wins=len(BASELINE_NAMES))


@dataclass(frozen=True, slots=True, kw_only=True)
class SeedSharpes:
    """체결 씨앗마다의 시장 영향을 뺀 연 Sharpe와 그 평균(S).

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    values: tuple[float, ...]
    mean: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Gate:
    """관문 하나의 판정. failures는 지키지 못한 조건의 글이다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    name: str
    passed: bool
    failures: tuple[str, ...]

    def to_document(self) -> dict[str, object]:
        """장부에 적는 JSON 값."""
        return {"name": self.name, "passed": self.passed, "failures": list(self.failures)}


def seed_sharpes(seed_returns: Sequence[Mapping[date, float]], benchmark: Mapping[date, float]) -> SeedSharpes:
    """씨앗마다의 날마다 수익으로 잰 시장 영향을 뺀 연 Sharpe와 평균.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    if not seed_returns:
        raise ValueError("seed_returns must not be empty")
    _require_values(benchmark, "benchmark")
    values = []
    for returns in seed_returns:
        _require_values(returns, "seed_returns")
        values.append(adjusted_sharpe(returns, benchmark))
    return SeedSharpes(values=tuple(values), mean=statistics.fmean(values))


def money_t(sharpe: float, day_count: int) -> float:
    """연 Sharpe를 날 수의 t값으로: S × √(날 수 ÷ 252).

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(sharpe, "sharpe")
    if not isinstance(day_count, int) or isinstance(day_count, bool):
        raise TypeError(f"day_count must be int, got {type(day_count).__name__}")
    if day_count < 1:
        raise ValueError(f"day_count must be at least 1, got {day_count}")
    return sharpe * math.sqrt(day_count / _YEAR_DAYS)


def ic_t(daily_ic: Mapping[date, float], *, answer_days: int, null_scale: float) -> float:
    """날마다 IC의 Newey-West 깎은 t값(뒤로 2A일)을 null_scale로 나눈 것.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_values(daily_ic, "daily_ic")
    _require_answer_days(answer_days)
    _require_number(null_scale, "null_scale")
    if null_scale <= 0:
        raise ValueError(f"null_scale must be positive, got {null_scale}")
    return daily_mean(_in_order(daily_ic), 2 * answer_days).t / null_scale


def combined_t(t_ic: float, t_money: float) -> float:
    """관문의 값 m = (t_IC + t_돈) ÷ 2.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(t_ic, "t_ic")
    _require_number(t_money, "t_money")
    return (t_ic + t_money) / 2


def positive_quarter_share(
    daily_ic: Mapping[date, float], *, criteria: AcceptanceCriteria = CRITERIA
) -> float | None:
    """날짜 순으로 quarter_days일씩 끊은 묶음 가운데 IC 평균이 양수인 비율. 묶음이 없으면 None.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_values(daily_ic, "daily_ic")
    values = _in_order(daily_ic)
    size = criteria.quarter_days
    groups = [values[start : start + size] for start in range(0, len(values) - size + 1, size)]
    if not groups:
        return None
    return sum(math.fsum(group) > 0 for group in groups) / len(groups)


def yearly_ic_t(daily_ic: Mapping[date, float], *, answer_days: int, null_scale: float) -> dict[int, float]:
    """해마다의 ic_t.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_values(daily_ic, "daily_ic")
    years: dict[int, dict[date, float]] = {}
    for day, value in daily_ic.items():
        years.setdefault(day.year, {})[day] = value
    return {
        year: ic_t(values, answer_days=answer_days, null_scale=null_scale)
        for year, values in sorted(years.items())
    }


def difference_t(one: Mapping[date, float], other: Mapping[date, float], *, answer_days: int) -> float:
    """둘 다 있는 날의 날마다 차이(one − other)의 깎은 t값.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_values(one, "one")
    _require_values(other, "other")
    _require_answer_days(answer_days)
    days = sorted(one.keys() & other.keys())
    if len(days) < _MIN_DIFFERENCE_DAYS:
        raise ValueError(f"need at least {_MIN_DIFFERENCE_DAYS} common days, got {len(days)}")
    return daily_mean([one[day] - other[day] for day in days], 2 * answer_days).t


def annual_alpha(returns: Mapping[date, float], benchmark: Mapping[date, float]) -> float:
    """바구니로 회귀한 날마다 절편 × 252.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_values(returns, "returns")
    _require_values(benchmark, "benchmark")
    if returns.keys() != benchmark.keys():
        raise ValueError("returns and benchmark must have the same days")
    if len(returns) < _MIN_DIFFERENCE_DAYS:
        raise ValueError(f"need at least {_MIN_DIFFERENCE_DAYS} days, got {len(returns)}")
    own = list(returns.values())
    market = [benchmark[day] for day in returns]
    own_mean, market_mean = statistics.fmean(own), statistics.fmean(market)
    x = [value - market_mean for value in market]
    xx = math.sumprod(x, x)
    beta = math.sumprod(x, [value - own_mean for value in own]) / xx if xx > 0 else 0.0
    return (own_mean - beta * market_mean) * _YEAR_DAYS


def added_t(candidate: Mapping[date, float], existing: Mapping[date, float]) -> float:
    """후보의 날마다 수익을 이미 쓰는 묶음의 수익에 최소제곱으로 회귀한 절편의 t값(보통의 표준오차).

    나머지가 없으면(후보가 묶음의 배수) 더하는 것이 없어 0이다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    _require_values(candidate, "candidate")
    _require_values(existing, "existing")
    if candidate.keys() != existing.keys():
        raise ValueError("candidate and existing must have the same days")
    count = len(candidate)
    if count < _MIN_DIFFERENCE_DAYS:
        raise ValueError(f"need at least {_MIN_DIFFERENCE_DAYS} days, got {count}")
    days = sorted(candidate)
    own = [candidate[day] for day in days]
    base = [existing[day] for day in days]
    own_mean, base_mean = statistics.fmean(own), statistics.fmean(base)
    x = [value - base_mean for value in base]
    y = [value - own_mean for value in own]
    xx, yy = math.sumprod(x, x), math.sumprod(y, y)
    slope = math.sumprod(x, y) / xx if xx > 0 else 0.0
    rest = [b - slope * a for a, b in zip(x, y, strict=True)]
    square = math.sumprod(rest, rest)
    if square <= _NO_REST * yy or square == 0:
        return 0.0
    variance = square / (count - 2)
    error = math.sqrt(variance * (1 / count + (base_mean * base_mean / xx if xx > 0 else 0.0)))
    return (own_mean - slope * base_mean) / error


def yearly_mean_t(returns: Mapping[date, float]) -> dict[int, float]:
    """해마다의 날마다 수익 평균의 t값(보통의 표준오차). 흩어짐이 없는 해는 뺀다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    _require_values(returns, "returns")
    years: dict[int, list[float]] = {}
    for day in sorted(returns):
        years.setdefault(day.year, []).append(returns[day])
    found = {}
    for year, values in years.items():
        if len(values) < _MIN_DIFFERENCE_DAYS:
            continue
        spread = statistics.stdev(values)
        if spread > 0:
            found[year] = statistics.fmean(values) / (spread / math.sqrt(len(values)))
    return found


def join_days(*parts: Mapping[date, float]) -> dict[date, float]:
    """관문 5가 확인과 잠근 시험의 날을 모은다. 같은 날을 두 번 세지 않게 겹치면 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    joined: dict[date, float] = {}
    for part in parts:
        _require_values(part, "parts")
        if joined.keys() & part.keys():
            raise ValueError("the parts must not share days")
        joined.update(part)
    return dict(sorted(joined.items()))


def choosing_gate(
    *, sharpe: float, m: float, validation_days: int, criteria: AcceptanceCriteria = CRITERIA
) -> Gate:
    """관문 1(고르기): 검증 구간 전체가 min_validation_days일 이상, S > 0, m ≥ choosing_m.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(sharpe, "sharpe")
    _require_number(m, "m")
    return _gate(
        "choosing",
        (validation_days >= criteria.min_validation_days, f"validation days {validation_days} < {criteria.min_validation_days}"),
        (sharpe > 0, f"S {sharpe:.4f} <= 0"),
        (m >= criteria.choosing_m, f"m {m:.4f} < {criteria.choosing_m}"),
    )


def confirmation_gate(
    *,
    sharpe: float,
    m: float,
    quarter_share: float | None,
    yearly_t: Mapping[int, float],
    beats_references: bool,
    delisting_ok: bool,
    criteria: AcceptanceCriteria = CRITERIA,
    required_years: Collection[int] = (),
) -> Gate:
    """관문 2(확인). quarter_share가 None이거나 required_years 가운데 해마다의 t가 없는 해가 있으면 지나지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(sharpe, "sharpe")
    _require_number(m, "m")
    for value in yearly_t.values():
        _require_number(value, "yearly_t")
    bad_years = sorted(year for year, value in yearly_t.items() if value <= criteria.year_t_floor)
    missing_years = sorted(set(required_years) - set(yearly_t))
    return _gate(
        "confirmation",
        (sharpe > 0, f"S {sharpe:.4f} <= 0"),
        (m >= criteria.confirmation_m, f"m {m:.4f} < {criteria.confirmation_m}"),
        (
            quarter_share is not None and quarter_share >= criteria.quarter_share,
            f"positive quarter share {quarter_share} < {criteria.quarter_share}",
        ),
        (not bad_years, f"years with IC t <= {criteria.year_t_floor}: {bad_years}"),
        (not missing_years, f"years without IC: {missing_years}"),
        (beats_references is True, f"does not beat at least {criteria.min_reference_wins} references"),
        (delisting_ok is True, "fails the delisting checks"),
    )


def stress_gate(*, ic_t: float | None, sharpe: float | None, criteria: AcceptanceCriteria = CRITERIA) -> Gate:
    """관문 3(2020년 견딤). 잴 수 없는 값(None)이 있으면 지나지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    if ic_t is None or sharpe is None:
        return Gate(name="stress", passed=False, failures=("cannot be measured",))
    _require_number(ic_t, "ic_t")
    _require_number(sharpe, "sharpe")
    return _gate(
        "stress",
        (ic_t > criteria.stress_ic_t_floor, f"IC t {ic_t:.4f} <= {criteria.stress_ic_t_floor}"),
        (sharpe > criteria.stress_sharpe_floor, f"S {sharpe:.4f} <= {criteria.stress_sharpe_floor}"),
    )


def holdout_gate(*, sharpe: float, m: float, criteria: AcceptanceCriteria = CRITERIA) -> Gate:
    """관문 4(잠근 시험): S > 0, m > holdout_m.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(sharpe, "sharpe")
    _require_number(m, "m")
    return _gate(
        "holdout",
        (sharpe > 0, f"S {sharpe:.4f} <= 0"),
        (m > criteria.holdout_m, f"m {m:.4f} <= {criteria.holdout_m}"),
    )


def cost_gate(*, alpha: float, annual_cost: float, criteria: AcceptanceCriteria = CRITERIA) -> Gate:
    """관문 5(비용 견딤): 비용을 뺀 연 α − (cost_multiple − 1) × 한 해 비용 ≥ 0.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    _require_number(alpha, "alpha")
    _require_number(annual_cost, "annual_cost")
    if annual_cost < 0:
        raise ValueError(f"annual_cost must not be negative, got {annual_cost}")
    left = alpha - (criteria.cost_multiple - 1) * annual_cost
    return _gate("cost", (left >= 0, f"alpha after {criteria.cost_multiple}x cost {left:.6f} < 0"))


def replacement_failures(
    *, confirmation_t: float | None, holdout_mean: float | None, criteria: AcceptanceCriteria = CRITERIA
) -> tuple[str, ...]:
    """9.5의 시도 33을 바꾸는 조건 가운데 지키지 못한 것의 이름. 재지 않은 값(None)은 지키지 못한 것이다.

    확인의 날마다 차이의 t ≥ replace_t, 잠근 시험의 차이의 평균 ≥ 0이다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    for name, value in (("confirmation_t", confirmation_t), ("holdout_mean", holdout_mean)):
        if value is not None:
            _require_number(value, name)
    checks = (
        ("confirmation_difference", confirmation_t is not None and confirmation_t >= criteria.replace_t),
        ("holdout_difference", holdout_mean is not None and holdout_mean >= 0),
    )
    return tuple(name for name, ok in checks if not ok)


def may_enter(*, is_accepted: bool, failed_replacement: Collection[str]) -> bool:
    """1층 후보가 모의 계좌에 들어갈 자격(S68): 1층 합격이고, 시도 33을 바꾸는 조건도 모두 지켰다.

    사용자가 합격만으로 충분하다고 정하면 여기에서 failed_replacement만 뺀다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    return is_accepted and not failed_replacement


def _gate(name: str, *checks: tuple[bool, str]) -> Gate:
    failures = tuple(text for ok, text in checks if not ok)
    return Gate(name=name, passed=not failures, failures=failures)


def _in_order(values: Mapping[date, float]) -> list[float]:
    return [values[day] for day in sorted(values)]


def _require_values(values: Mapping[date, float], name: str) -> None:
    if not isinstance(values, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(values).__name__}")
    if not values:
        raise ValueError(f"{name} must not be empty")
    for day, value in values.items():
        if not isinstance(day, date):
            raise TypeError(f"{name} keys must be dates, got {type(day).__name__}")
        _require_number(value, name)


def _require_number(value: object, name: str) -> None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise TypeError(f"{name} must be a number, got {type(value).__name__}")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")


def _require_answer_days(answer_days: object) -> None:
    if not isinstance(answer_days, int) or isinstance(answer_days, bool):
        raise TypeError(f"answer_days must be int, got {type(answer_days).__name__}")
    if answer_days < 1:
        raise ValueError(f"answer_days must be at least 1, got {answer_days}")
