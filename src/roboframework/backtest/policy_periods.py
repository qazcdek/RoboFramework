"""두 구간 시험: 운용 정책 하나를 2020년(앞)과 홀드아웃(뒤)에서 따로 시험할 기간, 예측이 배운 날의 검사, 구간의 성적.

@doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
"""

import math
import statistics
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from .allocation_run import AccountLine
from .splits import HoldoutSplit

# @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
EARLY_TEST_START = date(2020, 1, 2)
# @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
EARLY_TEST_END = date(2020, 12, 30)
# @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
WARMUP_DAYS = 60
_NEW_YEAR = date(EARLY_TEST_START.year, 1, 1)
# 간격의 최소(Portfolio.md 11.4, 운용 시도의 간격과 같다).
_MIN_GAP_DAYS = 20

type Period = tuple[date, date]


class LearnedTooLate(ValueError):
    """예측을 낸 모델이 허락된 날 뒤의 자료로 배웠다.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyPeriods:
    """두 구간 시험의 기간. 앞 시험이 없으면 early_test, early_run, early_cutoff가 None이고 early_reason에 까닭이 있다.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """

    early_test: Period | None
    early_run: Period | None
    early_reason: str | None
    early_cutoff: date | None
    gap_days: int
    training: Period
    validation: Period
    late_test: Period
    late_run: Period

    def to_document(self) -> dict[str, Any]:
        """날짜를 ISO 글로 적은 dict."""

        def period(value: Period | None) -> dict[str, str] | None:
            return (
                None
                if value is None
                else {"start": value[0].isoformat(), "end": value[1].isoformat()}
            )

        return {
            "early_test": period(self.early_test),
            "early_run": period(self.early_run),
            "early_reason": self.early_reason,
            "early_cutoff": None
            if self.early_cutoff is None
            else self.early_cutoff.isoformat(),
            "gap_days": self.gap_days,
            "training": period(self.training),
            "validation": period(self.validation),
            "late_test": period(self.late_test),
            "late_run": period(self.late_run),
        }


def plan_policy_periods(
    trading_days: Sequence[date],
    *,
    split: HoldoutSplit,
    horizon_days: int,
    reward_days: int,
    validation_days: int,
    least_training_days: int,
    early_reason: str | None = None,
) -> PolicyPeriods:
    """앞 시험(2020년), 간격, 학습, 검증, 뒤 시험(홀드아웃)의 기간을 정한다.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """
    for value, name in (
        (horizon_days, "horizon_days"), (validation_days, "validation_days"),
        (least_training_days, "least_training_days"),
    ):  # fmt: skip
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    if (
        isinstance(reward_days, bool)
        or not isinstance(reward_days, int)
        or reward_days < 0
    ):
        raise ValueError(
            f"reward_days must be a non-negative integer, got {reward_days!r}"
        )
    days = list(trading_days)
    early_days = [day for day in days if EARLY_TEST_START <= day <= EARLY_TEST_END]
    if not early_days:
        raise ValueError(f"no trading day from {EARLY_TEST_START} to {EARLY_TEST_END}")
    gap = max(_MIN_GAP_DAYS, horizon_days + reward_days)
    first = days.index(early_days[0])
    last = days.index(early_days[-1])
    training_first = last + gap + 1
    if split.open_end not in days:
        raise ValueError(f"the open period end {split.open_end} is not a trading day")
    validation_last = days.index(split.open_end)
    validation_first = validation_last - validation_days + 1
    training_last = validation_first - gap - 1
    if training_last - training_first + 1 < least_training_days:
        raise ValueError(
            f"the training period from the {gap + 1}th trading day after {early_days[-1]} to {gap} days before "
            f"the {validation_days} validation days ending {split.open_end} has "
            f"{max(training_last - training_first + 1, 0)} days, less than {least_training_days}"
        )
    for day in (split.holdout_start, split.holdout_end):
        if day not in days:
            raise ValueError(f"the holdout day {day} is not a trading day")
    late_first = days.index(split.holdout_start)
    if late_first < WARMUP_DAYS:
        raise ValueError(
            f"the late test needs {WARMUP_DAYS} trading days before {split.holdout_start}"
        )
    if early_reason is None and bisect_left(days, _NEW_YEAR) < WARMUP_DAYS:
        early_reason = f"the early test needs {WARMUP_DAYS} trading days before {EARLY_TEST_START}, found {first}"
    early = early_reason is None
    return PolicyPeriods(
        early_test=(early_days[0], early_days[-1]) if early else None,
        early_run=(days[first - WARMUP_DAYS], early_days[-1]) if early else None,
        early_reason=early_reason,
        # 2019년의 마지막 거래일. 앞 시험의 예측은 이날까지의 자료로만 배운 모델이어야 한다.
        early_cutoff=days[bisect_left(days, _NEW_YEAR) - 1] if early else None,
        gap_days=gap,
        training=(days[training_first], days[training_last]),
        validation=(days[validation_first], days[validation_last]),
        late_test=(split.holdout_start, split.holdout_end),
        late_run=(days[late_first - WARMUP_DAYS], split.holdout_end),
    )


def require_learned_before(
    model_days: Mapping[date, date], days: Sequence[date], cutoff: date
) -> None:
    """days의 모든 날에 예측이 있고, 그 모델의 학습 마지막 날이 cutoff 이하인지 본다. 아니면 LearnedTooLate.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """
    for day in days:
        trained = model_days.get(day)
        if trained is None:
            raise LearnedTooLate(f"no prediction for {day}")
        if trained > cutoff:
            raise LearnedTooLate(
                f"the prediction for {day} comes from a model trained until {trained}, after {cutoff}; "
                f"the early test needs a model trained only on data until {cutoff}"
            )


def require_walk_forward(
    model_days: Mapping[date, date],
    trading_days: Sequence[date],
    answer_days: int,
    days: Sequence[date] | None = None,
) -> None:
    """날마다 그날 앞의 자료로만 배운 예측인지 본다(학습 마지막 날의 번호 + answer_days ≤ 그날의 번호).

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """
    positions = {day: number for number, day in enumerate(trading_days)}
    for day in sorted(model_days) if days is None else days:
        trained = model_days.get(day)
        if trained is None:
            raise LearnedTooLate(f"no prediction for {day}")
        if day not in positions or trained not in positions:
            raise LearnedTooLate(
                f"the prediction for {day} (trained until {trained}) is not on the trading days"
            )
        if positions[trained] + answer_days > positions[day]:
            raise LearnedTooLate(
                f"the prediction for {day} comes from a model trained until {trained}, less than "
                f"{answer_days} trading days before; it must be learned only from data before that day"
            )


def period_performance(
    lines: Mapping[str, Sequence[AccountLine]],
    *,
    index_closes: Mapping[date, float],
    start: date,
    end: date,
    regime_days: int = 20,
) -> dict[str, Any]:
    """이름마다 start부터 end까지의 성적과 KOSPI200, 현금. 평온한 때와 거친 때로 나눈 성적도 낸다.

    @doc: knowledge/semantic/design/Backtest.md#6154-두-구간-시험의-기간과-성적
    """
    if not lines:
        raise ValueError("lines must not be empty")
    chosen = {
        name: [line for line in found if start <= line.day <= end]
        for name, found in lines.items()
    }
    first_name = next(iter(chosen))
    days = [line.day for line in chosen[first_name]]
    if not days:
        raise ValueError(f"no account line from {start} to {end}")
    for name, found in chosen.items():
        if [line.day for line in found] != days:
            raise ValueError(f"the lines of {name} have other days than {first_name}")
    closes = sorted((day, float(value)) for day, value in index_closes.items())
    close_days = [day for day, _ in closes]
    values = [value for _, value in closes]
    index_returns, volatility = {}, {}
    for day in days:
        place = bisect_left(close_days, day)
        if place == len(close_days) or close_days[place] != day or place == 0:
            raise ValueError(f"the index has no close on {day} or the day before")
        index_returns[day] = values[place] / values[place - 1] - 1
        # 그 전날까지의 regime_days일 로그 수익률(그날 이미 알던 값).
        if place - 1 >= regime_days:
            logs = [
                math.log(values[k] / values[k - 1])
                for k in range(place - regime_days, place)
            ]
            volatility[day] = statistics.pstdev(logs)
    threshold = statistics.median(volatility.values()) if volatility else None
    turbulent = {
        day
        for day, value in volatility.items()
        if threshold is not None and value > threshold
    }
    calm = set(volatility) - turbulent
    series = {
        name: [line.daily_return for line in found] for name, found in chosen.items()
    }
    series["kospi200"] = [index_returns[day] for day in days]
    series["cash"] = [line.risk_free for line in chosen[first_name]]
    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "day_count": len(days),
        "regimes": {
            "threshold": threshold,
            "calm_days": len(calm),
            "turbulent_days": len(turbulent),
            "unknown_days": len(days) - len(volatility),
            "regime_days": regime_days,
        },  # fmt: skip
        "results": {
            name: _measure(days, returns, calm, turbulent)
            for name, returns in series.items()
        },
    }


def _measure(
    days: Sequence[date],
    returns: Sequence[float],
    calm: set[date],
    turbulent: set[date],
) -> dict[str, Any]:
    equity, peak, drawdown = 1.0, 1.0, 0.0
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)

    def part(chosen: set[date]) -> dict[str, Any]:
        found = [
            value for day, value in zip(days, returns, strict=True) if day in chosen
        ]
        return {
            "mean_daily_return": statistics.fmean(found) if found else None,
            "days": len(found),
        }

    return {
        "total_return": equity - 1,
        "mean_daily_return": statistics.fmean(returns),
        "max_drawdown": drawdown,
        "calm": part(calm),
        "turbulent": part(turbulent),
    }
