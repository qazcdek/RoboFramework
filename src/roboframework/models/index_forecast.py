"""지수 예측의 검사: 날마다 그날까지의 종가로 앞으로의 누적 로그 수익률을 예측하고 쉬운 예측과 견준다.

표준 라이브러리만 쓴다. 종가 파일을 읽을 때만 pyarrow를 가져온다. 명령은
`python -m roboframework.models.index_forecast`다.

@doc: knowledge/semantic/design/Models.md#16-지수-예측의-검사
"""

import argparse
import datetime
import hashlib
import json
import math
import sys
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .base import ModelError

# @doc: knowledge/semantic/design/Models.md#161-인터페이스
HORIZONS = (1, 5, 20)
# @doc: knowledge/semantic/design/Models.md#163-재는-명령
HOLDOUT_START = datetime.date(2025, 5, 23)
_SPREAD_DAYS = 252
_FALLBACK_DAILY_STD = 0.01
_Z80 = 1.2815515655446004
_PASS_P_VALUE = 0.05
BASELINES = ("zero", "recent_mean_5", "history_mean")


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexForecast:
    """앞으로 h거래일의 누적 로그 수익률 ln(종가_{t+h} ÷ 종가_t)의 평균과 표준편차.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """

    mean: float
    std: float

    def __post_init__(self) -> None:
        for name in ("mean", "std"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise TypeError(f"{name} must be a real number, got {type(value).__name__}")
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite, got {value}")
            object.__setattr__(self, name, float(value))
        if not self.std > 0:
            raise ValueError(f"std must be positive, got {self.std}")


def _daily_returns(closes: Sequence[float]) -> list[float]:
    return [math.log(later / earlier) for earlier, later in zip(closes, closes[1:], strict=False)]


class IndexForecaster(ABC):
    """지수 예측 모델. 날마다 그날까지의 종가를 받아 기간마다 IndexForecast를 낸다.

    구현은 name과 _forecast_many를 채운다. 공개 메서드가 입력과 결과를 검사한다.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """

    name: str = ""

    def forecast_many(
        self, histories: Sequence[Sequence[float]], horizons: Sequence[int] = HORIZONS
    ) -> list[dict[int, IndexForecast]]:
        """날마다의 종가(오래된 것부터, 그날까지)에서 기간마다의 예측. 결과가 약속을 어기면 ModelError."""
        wanted = _require_horizons(horizons)
        checked: list[tuple[float, ...]] = []
        for history in histories:
            values = tuple(history)
            if not values:
                raise ValueError("a history must not be empty")
            for value in values:
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise TypeError(f"closes must be real numbers, got {type(value).__name__}")
                if not (math.isfinite(value) and value > 0):
                    raise ValueError(f"closes must be finite and positive, got {value}")
            checked.append(tuple(float(value) for value in values))
        if not checked:
            return []
        results = self._forecast_many(checked, wanted)
        if len(results) != len(checked):
            raise ModelError(f"{self.name} returned {len(results)} forecasts for {len(checked)} days")
        for result in results:
            if not isinstance(result, Mapping) or set(result) != set(wanted):
                raise ModelError(f"{self.name} must return one forecast for each of {list(wanted)}")
            if not all(isinstance(value, IndexForecast) for value in result.values()):
                raise ModelError(f"{self.name} must return IndexForecast values")
        return [dict(result) for result in results]

    @abstractmethod
    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> Sequence[Mapping[int, IndexForecast]]:
        """구현이 채운다."""


def _require_horizons(horizons: Sequence[int]) -> tuple[int, ...]:
    wanted = tuple(horizons)
    if not wanted:
        raise ValueError("horizons must not be empty")
    for horizon in wanted:
        if isinstance(horizon, bool) or not isinstance(horizon, int):
            raise TypeError(f"horizons must be int, got {type(horizon).__name__}")
        if horizon < 1:
            raise ValueError(f"horizons must be at least 1, got {horizon}")
    if len(set(wanted)) != len(wanted):
        raise ValueError(f"horizons must not repeat, got {list(wanted)}")
    return wanted


def baseline_std(returns: Sequence[float]) -> float:
    """견줄 대상의 하루 표준편차: 최근 252거래일 하루 로그 수익률의 표본 표준편차. 둘보다 적으면 0.01.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """
    recent = list(returns[-_SPREAD_DAYS:])
    if len(recent) < 2:
        return _FALLBACK_DAILY_STD
    mean = math.fsum(recent) / len(recent)
    spread = math.sqrt(math.fsum((value - mean) ** 2 for value in recent) / (len(recent) - 1))
    return spread if spread > 0 else _FALLBACK_DAILY_STD


class _MeanBaseline(IndexForecaster):
    def _daily_mean(self, returns: Sequence[float]) -> float:
        raise NotImplementedError

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        results = []
        for history in histories:
            returns = _daily_returns(history)
            mean, spread = self._daily_mean(returns), baseline_std(returns)
            results.append(
                {h: IndexForecast(mean=mean * h, std=spread * math.sqrt(h)) for h in horizons}
            )
        return results


class ZeroForecaster(_MeanBaseline):
    """늘 0%라고 한다.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """

    name = "zero"

    def _daily_mean(self, returns: Sequence[float]) -> float:
        return 0.0


class RecentMeanForecaster(_MeanBaseline):
    """최근 days거래일 하루 로그 수익률의 평균 × h.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """

    def __init__(self, days: int = 5) -> None:
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError(f"days must be a positive int, got {days!r}")
        self.days = days
        self.name = f"recent_mean_{days}"

    def _daily_mean(self, returns: Sequence[float]) -> float:
        recent = returns[-self.days :]
        return math.fsum(recent) / len(recent) if recent else 0.0


class HistoryMeanForecaster(_MeanBaseline):
    """그날까지 모든 하루 로그 수익률의 평균 × h.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """

    name = "history_mean"

    def _daily_mean(self, returns: Sequence[float]) -> float:
        return math.fsum(returns) / len(returns) if returns else 0.0


def baselines() -> list[IndexForecaster]:
    """견줄 대상 셋: zero, recent_mean_5, history_mean.

    @doc: knowledge/semantic/design/Models.md#161-인터페이스
    """
    return [ZeroForecaster(), RecentMeanForecaster(5), HistoryMeanForecaster()]


def _continued_fraction(a: float, b: float, x: float) -> float:
    """불완전 베타 함수의 연분수(Lentz)."""
    tiny = 1e-300
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    total = d
    for step in range(1, 500):
        double = 2 * step
        for numerator in (
            step * (b - step) * x / ((a - 1 + double) * (a + double)),
            -(a + step) * (a + b + step) * x / ((a + double) * (a + 1 + double)),
        ):
            d = 1 + numerator * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + numerator / c
            c = c if abs(c) > tiny else tiny
            change = d * c
            total *= change
        if abs(change - 1) < 1e-15:
            break
    return total


def _incomplete_beta(a: float, b: float, x: float) -> float:
    """정규화한 불완전 베타 함수 I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1) / (a + b + 2):
        return front * _continued_fraction(a, b, x) / a
    return 1 - front * _continued_fraction(b, a, 1 - x) / b


def student_t_upper(statistic: float, freedom: float) -> float:
    """자유도 freedom의 t분포에서 statistic보다 클 확률.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    if not freedom > 0:
        raise ValueError(f"freedom must be positive, got {freedom}")
    tail = 0.5 * _incomplete_beta(freedom / 2, 0.5, freedom / (freedom + statistic * statistic))
    return tail if statistic >= 0 else 1 - tail


@dataclass(frozen=True, slots=True, kw_only=True)
class DieboldMariano:
    """HLN 보정한 Diebold–Mariano 통계량과 t분포의 한쪽 p값. 값이 클수록 모델이 낫다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """

    statistic: float | None
    p_value: float | None


def overlap(horizon: int, every: int) -> int:
    """every거래일마다 예측할 때 h거래일 정답이 겹치는 정도 q = ⌈h ÷ every⌉. 지연은 q − 1이다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    return -(-horizon // every)


def diebold_mariano(model_errors: Sequence[float], other_errors: Sequence[float], overlap: int) -> DieboldMariano:
    """d_t = e_other² − e_model². 지연 q − 1의 Bartlett 가중 Newey–West, HLN 보정, 자유도 n − 1의 t분포.

    표본이 둘보다 적거나 분산이나 보정 인수가 0 이하이면 둘 다 None.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    if len(model_errors) != len(other_errors):
        raise ValueError("error lists must have the same length")
    differences = [b * b - a * a for a, b in zip(model_errors, other_errors, strict=True)]
    count = len(differences)
    if count < 2:
        return DieboldMariano(statistic=None, p_value=None)
    mean = math.fsum(differences) / count
    centered = [value - mean for value in differences]
    variance = math.fsum(value * value for value in centered) / count
    for lag in range(1, min(overlap - 1, count - 1) + 1):
        weight = 1 - lag / overlap
        cover = math.fsum(centered[i] * centered[i - lag] for i in range(lag, count)) / count
        variance += 2 * weight * cover
    correction = (count + 1 - 2 * overlap + overlap * (overlap - 1) / count) / count
    if not variance > 0 or not correction > 0:
        return DieboldMariano(statistic=None, p_value=None)
    statistic = mean / math.sqrt(variance / count) * math.sqrt(correction)
    return DieboldMariano(statistic=statistic, p_value=student_t_upper(statistic, count - 1))


def holm_adjust(p_values: Sequence[float | None]) -> list[float | None]:
    """Holm 보정. None도 견준 수 m에 세고 None으로 둔다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    count = len(p_values)
    order = sorted((value, place) for place, value in enumerate(p_values) if value is not None)
    adjusted: list[float | None] = [None] * count
    running = 0.0
    for rank, (value, place) in enumerate(order):
        running = max(running, min(1.0, (count - rank) * value))
        adjusted[place] = running
    return adjusted


@dataclass(frozen=True, slots=True, kw_only=True)
class HorizonScore:
    """한 모델, 한 기간의 성적. 단위는 로그 수익률이다. holm_p는 재기 전체에서 보정한 p값이다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """

    model: str
    horizon: int
    count: int
    rmse: float | None
    r2_vs_zero: float | None
    r2_vs_recent_mean_5: float | None
    r2_vs_history_mean: float | None
    hit_rate: float | None
    coverage_80: float | None
    z_rms: float | None
    dm_vs_zero: DieboldMariano
    dm_vs_recent_mean_5: DieboldMariano
    holm_p: float | None = None
    sampling_mse: float | None = None
    sampling_share: float | None = None

    @property
    def pair_p(self) -> float | None:
        """두 검정의 p값 중 큰 것. 하나라도 없으면 None."""
        tests = (self.dm_vs_zero.p_value, self.dm_vs_recent_mean_5.p_value)
        return None if any(value is None for value in tests) else max(tests)  # type: ignore[type-var]

    @property
    def passes(self) -> bool:
        """늘 0%와 5거래일 평균 둘 다보다 잘 맞히고(R² > 0), 보정한 p값이 0.05보다 작다.

        견줄 대상 자신은 이김으로 세지 않는다.
        """
        if self.model in BASELINES:
            return False
        r2 = (self.r2_vs_zero, self.r2_vs_recent_mean_5)
        return all(value is not None and value > 0 for value in r2) and (
            self.holm_p is not None and self.holm_p < _PASS_P_VALUE
        )

    def to_json(self) -> dict[str, Any]:
        """JSON에 쓸 값."""
        return {
            "model": self.model,
            "horizon": self.horizon,
            "count": self.count,
            "rmse": self.rmse,
            "r2_vs_zero": self.r2_vs_zero,
            "r2_vs_recent_mean_5": self.r2_vs_recent_mean_5,
            "r2_vs_history_mean": self.r2_vs_history_mean,
            "hit_rate": self.hit_rate,
            "coverage_80": self.coverage_80,
            "z_rms": self.z_rms,
            "dm_vs_zero": {"statistic": self.dm_vs_zero.statistic, "p_value": self.dm_vs_zero.p_value},
            "dm_vs_recent_mean_5": {
                "statistic": self.dm_vs_recent_mean_5.statistic,
                "p_value": self.dm_vs_recent_mean_5.p_value,
            },
            "holm_p": self.holm_p,
            "sampling_mse": self.sampling_mse,
            "sampling_share": self.sampling_share,
            "passes": self.passes,
        }


def _r2(errors: Sequence[float], other: Sequence[float]) -> float | None:
    total = math.fsum(value * value for value in other)
    if not errors or total <= 0:
        return None
    return 1 - math.fsum(value * value for value in errors) / total


def score_horizon(
    model: str,
    horizon: int,
    forecasts: Sequence[IndexForecast],
    actuals: Sequence[float],
    references: Mapping[str, Sequence[IndexForecast]],
    *,
    every: int = 1,
    samples: int | None = None,
) -> HorizonScore:
    """한 기간의 예측과 정답으로 성적을 낸다. references는 견줄 대상 셋의 같은 날 예측이다.

    every는 예측하는 날의 간격이고 검정의 겹침 q = ⌈h ÷ every⌉를 정한다. holm_p는 비워 둔다.
    samples는 여러 경로의 평균을 내는 모델의 경로 수이고, 그 흔들림이 MSE에 더한 몫 평균(표준편차²) ÷ S를 잰다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    if len(forecasts) != len(actuals) or any(len(values) != len(actuals) for values in references.values()):
        raise ValueError("forecasts, actuals and references must have the same length")
    errors = [actual - forecast.mean for forecast, actual in zip(forecasts, actuals, strict=True)]
    other = {
        name: [actual - forecast.mean for forecast, actual in zip(values, actuals, strict=True)]
        for name, values in references.items()
    }
    count = len(errors)
    signed = [
        (forecast.mean > 0) == (actual > 0)
        for forecast, actual in zip(forecasts, actuals, strict=True)
        if forecast.mean != 0 and actual != 0
    ]
    z = [error / forecast.std for error, forecast in zip(errors, forecasts, strict=True)]
    q = overlap(horizon, every)
    mse = math.fsum(e * e for e in errors) / count if count else None
    sampling = (
        math.fsum(forecast.std**2 for forecast in forecasts) / count / samples if samples and count else None
    )
    return HorizonScore(
        model=model,
        horizon=horizon,
        count=count,
        rmse=math.sqrt(math.fsum(e * e for e in errors) / count) if count else None,
        r2_vs_zero=_r2(errors, other["zero"]),
        r2_vs_recent_mean_5=_r2(errors, other["recent_mean_5"]),
        r2_vs_history_mean=_r2(errors, other["history_mean"]),
        hit_rate=sum(signed) / len(signed) if signed else None,
        coverage_80=sum(abs(value) <= _Z80 for value in z) / count if count else None,
        z_rms=math.sqrt(math.fsum(value * value for value in z) / count) if count else None,
        dm_vs_zero=diebold_mariano(errors, other["zero"], q),
        dm_vs_recent_mean_5=diebold_mariano(errors, other["recent_mean_5"], q),
        sampling_mse=sampling,
        sampling_share=None if sampling is None or not mse else sampling / mse,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """한 기간의 판정(pass, fail, hold, 견줄 대상은 None)과 그 판정에 쓴 날 수.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """

    horizon: int
    verdict: str | None
    judged_days: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelResult:
    """한 모델의 기간마다 성적. after_training은 학습 자료의 마지막 날 뒤의 날만으로 잰 것이다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """

    model: str
    spec: Mapping[str, Any] | None
    scores: tuple[HorizonScore, ...]
    after_training: tuple[HorizonScore, ...] | None = None

    @property
    def verdicts(self) -> tuple[Verdict, ...]:
        """마지막 날을 알면 after_training으로 pass/fail, 모르면 지면 fail, 이기면 hold."""
        if self.model in BASELINES:
            return tuple(Verdict(horizon=s.horizon, verdict=None, judged_days=s.count) for s in self.scores)
        if self.after_training is not None:
            return tuple(
                Verdict(horizon=s.horizon, verdict="pass" if s.passes else "fail", judged_days=s.count)
                for s in self.after_training
            )
        return tuple(
            Verdict(horizon=s.horizon, verdict="hold" if s.passes else "fail", judged_days=s.count)
            for s in self.scores
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Evaluation:
    """재기의 결과 전체. comparisons는 Holm 보정에서 센 (모델, 기간) 쌍의 수다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """

    start: datetime.date
    end: datetime.date
    skip: int
    every: int
    days: tuple[datetime.date, ...]
    results: tuple[ModelResult, ...] = field(default=())
    comparisons: int = 0
    after_training_comparisons: int = 0
    peeking_checked: Mapping[str, tuple[datetime.date, ...]] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        """JSON에 쓸 값."""
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "skip": self.skip,
            "every": self.every,
            "days": len(self.days),
            "first_day": self.days[0].isoformat() if self.days else None,
            "last_day": self.days[-1].isoformat() if self.days else None,
            "comparisons": self.comparisons,
            "after_training_comparisons": self.after_training_comparisons,
            "peeking_checked": {
                name: [day.isoformat() for day in checked] for name, checked in self.peeking_checked.items()
            },
            "models": [
                {
                    "model": result.model,
                    "spec": None if result.spec is None else dict(result.spec),
                    "horizons": [score.to_json() for score in result.scores],
                    "after_training": None
                    if result.after_training is None
                    else [score.to_json() for score in result.after_training],
                    "verdicts": [
                        {"horizon": item.horizon, "verdict": item.verdict, "judged_days": item.judged_days}
                        for item in result.verdicts
                    ],
                }
                for result in self.results
            ],
        }


class PeekingError(ModelError):
    """한 번에 함께 넣은 다른 날의 자료가 예측을 바꿨다. 결과를 내지 않는다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """


_PEEK_FACTOR = 1.3
_PEEK_OTHERS = 7
_PEEK_TOLERANCE = 1e-6


def check_no_peeking(
    forecaster: IndexForecaster,
    values: Sequence[float],
    chosen: Sequence[int],
    horizons: Sequence[int] = HORIZONS,
    *,
    tolerance: float = _PEEK_TOLERANCE,
) -> tuple[int, ...]:
    """고른 날 셋마다 하나만 넣은 예측과, 미래를 바꾼 뒤 날 일곱과 함께 넣은 예측(앞과 뒤)을 견준다.

    모델에 future_changed(자리, 배수)가 있으면 그날 뒤의 따로 든 자료를 바꾼 사본의 예측도 견준다.
    without_memory()가 있으면 기억을 끈 사본으로 본다.

    다르면 PeekingError. 검사한 날의 자리를 돌려준다.

    @doc: knowledge/semantic/design/Models.md#162-공개-모델
    """
    if not chosen:
        return ()
    wanted = _require_horizons(horizons)
    # 기억한 값을 쓰는 모델(예: Kronos의 경로)은 기억을 끈 사본으로 본다. 앞 호출의 상태가 섞이면 드러난다.
    forgetful = getattr(forecaster, "without_memory", None)
    if callable(forgetful):
        forecaster = forgetful()
    last = len(chosen) - 1
    targets = sorted({chosen[0], chosen[last // 2], chosen[max(0, last - _PEEK_OTHERS)]})
    checked = []
    for index in targets:
        later = list(range(index + 1, min(len(values), index + 1 + _PEEK_OTHERS)))
        if not later:
            continue
        own = list(values[: index + 1])
        others = [own + [value * _PEEK_FACTOR for value in values[index + 1 : j + 1]] for j in later]
        (alone,) = forecaster.forecast_many([own], wanted)
        first = forecaster.forecast_many([own, *others], wanted)[0]
        final = forecaster.forecast_many([*others, own], wanted)[-1]
        compared = [first, final]
        # 모델이 따로 든 자료(예: Kronos의 봉)가 있으면 그날 뒤의 것을 바꾼 사본으로도 본다.
        changer = getattr(forecaster, "future_changed", None)
        if callable(changer):
            copy = changer(index, _PEEK_FACTOR)
            if copy is not None:
                compared.append(copy.forecast_many([own], wanted)[0])
        for together in compared:
            for horizon in wanted:
                one, two = alone[horizon], together[horizon]
                if abs(one.mean - two.mean) > tolerance or abs(one.std - two.std) > tolerance:
                    raise PeekingError(
                        f"{forecaster.name} changes its forecast for day {index} (h={horizon}) when other days "
                        f"are passed together: {one} vs {two}; pass one day at a time"
                    )
        checked.append(index)
    return tuple(checked)


def require_before_holdout(end: datetime.date) -> datetime.date:
    """끝 날짜가 홀드아웃(2025-05-23부터)에 닿으면 ValueError(E310).

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    if not isinstance(end, datetime.date) or isinstance(end, datetime.datetime):
        raise TypeError(f"end must be a date, got {type(end).__name__}")
    if end >= HOLDOUT_START:
        raise ValueError(f"end {end} reaches the holdout starting {HOLDOUT_START}; use an earlier end")
    return end


def evaluate_forecasters(
    days: Sequence[datetime.date],
    closes: Sequence[float],
    forecasters: Sequence[IndexForecaster],
    *,
    end: datetime.date,
    start: datetime.date | None = None,
    skip: int = _SPREAD_DAYS,
    every: int = 1,
    horizons: Sequence[int] = HORIZONS,
    training_ends: Mapping[str, datetime.date] | None = None,
    specs: Mapping[str, Mapping[str, Any]] | None = None,
    check_peeking: bool = True,
) -> Evaluation:
    """날마다 그날까지의 종가만 넘겨 예측하고 견줄 대상 셋과 함께 성적을 낸다.

    끝 날짜 뒤의 종가는 버린다. 예측하는 날은 앞의 skip거래일을 뺀 날부터(start가 있으면 그날부터) 끝까지,
    every일마다다. 견줄 대상 셋은 forecasters에 없어도 늘 함께 잰다. 견줄 대상이 아닌 모델은 먼저
    엿보기 검사를 받고(check_peeking), 걸리면 PeekingError로 멈춘다. 모델 × 기간 전체에 Holm 보정을 한다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    require_before_holdout(end)
    wanted = _require_horizons(horizons)
    if len(days) != len(closes):
        raise ValueError("days and closes must have the same length")
    if any(later <= earlier for earlier, later in zip(days, days[1:], strict=False)):
        raise ValueError("days must be strictly increasing")
    for name, value in (("skip", skip), ("every", every)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be int")
    if skip < 0 or every < 1:
        raise ValueError("skip must be at least 0 and every at least 1")
    kept = [(day, float(close)) for day, close in zip(days, closes, strict=True) if day <= end]
    all_days = [day for day, _ in kept]
    values = [close for _, close in kept]
    chosen = [
        index
        for index in range(skip, len(values))
        if (start is None or all_days[index] >= start)
    ][::every]
    histories = [values[: index + 1] for index in chosen]
    present = {forecaster.name for forecaster in forecasters}
    everyone = [*[item for item in baselines() if item.name not in present], *forecasters]
    checked: dict[str, tuple[datetime.date, ...]] = {}
    if check_peeking:
        for item in everyone:
            if item.name not in BASELINES:
                places = check_no_peeking(item, values, chosen, wanted)
                checked[item.name] = tuple(all_days[index] for index in places)
    predicted = {item.name: item.forecast_many(histories, wanted) for item in everyone}
    results = []
    training_ends = dict(training_ends or {})
    for forecaster in everyone:
        name = forecaster.name
        cut = training_ends.get(name)
        samples = getattr(forecaster, "samples", None)
        samples = samples if isinstance(samples, int) and not isinstance(samples, bool) else None
        results.append(
            ModelResult(
                model=name,
                spec=None if specs is None else specs.get(name),
                scores=_scores(name, chosen, all_days, values, predicted, wanted, None, every, samples),
                after_training=None
                if cut is None
                else _scores(name, chosen, all_days, values, predicted, wanted, cut, every, samples),
            )
        )
    results, comparisons = _with_holm(results, after=False)
    results, after_comparisons = _with_holm(results, after=True)
    first = start if start is not None else (all_days[skip] if skip < len(all_days) else end)
    return Evaluation(
        start=first,
        end=end,
        skip=skip,
        every=every,
        days=tuple(all_days[index] for index in chosen),
        results=tuple(results),
        comparisons=comparisons,
        after_training_comparisons=after_comparisons,
        peeking_checked=checked,
    )


def _with_holm(results: list[ModelResult], *, after: bool) -> tuple[list[ModelResult], int]:
    """견줄 대상이 아닌 모든 (모델, 기간)의 pair_p에 Holm 보정을 해 holm_p를 채운다."""
    places = []
    for number, result in enumerate(results):
        scores = result.after_training if after else result.scores
        if result.model in BASELINES or scores is None:
            continue
        places.extend((number, position) for position in range(len(scores)))

    def pick(number: int) -> tuple[HorizonScore, ...]:
        scores = results[number].after_training if after else results[number].scores
        assert scores is not None
        return scores

    adjusted = holm_adjust([pick(number)[position].pair_p for number, position in places])
    changed = {number: list(pick(number)) for number, _ in places}
    for (number, position), value in zip(places, adjusted, strict=True):
        changed[number][position] = replace(changed[number][position], holm_p=value)
    output = list(results)
    for number, scores in changed.items():
        field_name = "after_training" if after else "scores"
        output[number] = replace(output[number], **{field_name: tuple(scores)})
    return output, len(places)


def _scores(
    name: str,
    chosen: Sequence[int],
    days: Sequence[datetime.date],
    values: Sequence[float],
    predicted: Mapping[str, Sequence[Mapping[int, IndexForecast]]],
    horizons: tuple[int, ...],
    after: datetime.date | None,
    every: int,
    samples: int | None = None,
) -> tuple[HorizonScore, ...]:
    scores = []
    for horizon in horizons:
        rows = [
            (position, index)
            for position, index in enumerate(chosen)
            if index + horizon < len(values) and (after is None or days[index] > after)
        ]
        actuals = [math.log(values[index + horizon] / values[index]) for _, index in rows]
        scores.append(
            score_horizon(
                name,
                horizon,
                [predicted[name][position][horizon] for position, _ in rows],
                actuals,
                {
                    reference: [predicted[reference][position][horizon] for position, _ in rows]
                    for reference in BASELINES
                },
                every=every,
                samples=samples,
            )
        )
    return tuple(scores)


def read_closes(path: Path) -> tuple[list[datetime.date], list[float]]:
    """열이 day, close인 Parquet을 날짜 순으로 읽는다. 같은 날이 두 번이거나 종가가 양수가 아니면 ValueError.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    import pyarrow.parquet as pq

    table = pq.read_table(path, columns=["day", "close"])
    rows = sorted(zip(table.column("day").to_pylist(), table.column("close").to_pylist(), strict=True))
    days: list[datetime.date] = []
    closes: list[float] = []
    for day, close in rows:
        if isinstance(day, datetime.datetime):
            day = day.date()
        if not isinstance(day, datetime.date):
            raise ValueError(f"day must be a date, got {day!r}")
        if days and days[-1] == day:
            raise ValueError(f"{day} appears twice")
        if close is None or not math.isfinite(float(close)) or float(close) <= 0:
            raise ValueError(f"close on {day} must be a positive number, got {close!r}")
        days.append(day)
        closes.append(float(close))
    return days, closes


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.3f}%"


def _plain(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def format_table(evaluation: Evaluation) -> str:
    """모델과 기간마다 한 줄의 표.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    header = (
        "model", "h", "n", "rmse", "r2_zero", "r2_recent5", "r2_hist", "hit", "cov80", "z_rms",
        "p_zero", "p_recent5", "holm_p", "sampling", "pass", "verdict", "judged",
    )
    lines = ["\t".join(header)]
    for result in evaluation.results:
        verdicts = {item.horizon: item for item in result.verdicts}
        groups = [(result.model, result.scores)]
        if result.after_training is not None:
            groups.append((f"{result.model}@after_training", result.after_training))
        for label, scores in groups:
            for score in scores:
                verdict = verdicts[score.horizon]
                lines.append(
                    "\t".join(
                        (
                            label,
                            str(score.horizon),
                            str(score.count),
                            _percent(score.rmse),
                            _percent(score.r2_vs_zero),
                            _percent(score.r2_vs_recent_mean_5),
                            _percent(score.r2_vs_history_mean),
                            _percent(score.hit_rate),
                            _percent(score.coverage_80),
                            _plain(score.z_rms),
                            _plain(score.dm_vs_zero.p_value, 4),
                            _plain(score.dm_vs_recent_mean_5.p_value, 4),
                            _plain(score.holm_p, 4),
                            _percent(score.sampling_share),
                            "yes" if score.passes else "no",
                            verdict.verdict or "-",
                            str(verdict.judged_days),
                        )
                    )
                )
    lines.append(
        f"comparisons={evaluation.comparisons} after_training_comparisons={evaluation.after_training_comparisons}"
    )
    return "\n".join(lines)


def _date(text: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not a date: {text}") from error


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.models.index_forecast")
    parser.add_argument("--closes", type=Path, required=True, help="Parquet with day and close")
    parser.add_argument("--end", type=_date, required=True, help="last day; must be before 2025-05-23")
    parser.add_argument("--start", type=_date, default=None)
    parser.add_argument("--skip", type=int, default=_SPREAD_DAYS)
    parser.add_argument("--every", type=int, default=1)
    parser.add_argument("--models", default=",".join(BASELINES))
    parser.add_argument("--batch-size", type=int, default=1, help="days per call; checked for peeking")
    parser.add_argument("--models-dir", type=Path, default=None)
    parser.add_argument("--kronos-source", type=Path, default=None)
    parser.add_argument("--bars", type=Path, default=None, help="raw daily bars of ETF 069500 for Kronos")
    parser.add_argument("--holidays", type=Path, default=None, help="announced market holidays, one date per line")
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """명령. 홀드아웃에 닿거나 패키지가 없거나 입력이 틀리면 2, 엿보기 검사에 걸리면 3으로 끝낸다.

    @doc: knowledge/semantic/design/Models.md#163-재는-명령
    """
    options = _parse(arguments)
    from . import index_foundation

    try:
        require_before_holdout(options.end)
        names = [name.strip() for name in options.models.split(",") if name.strip()]
        forecasters: list[IndexForecaster] = []
        specs: dict[str, Mapping[str, Any]] = {}
        training_ends: dict[str, datetime.date] = {}
        known = {item.name: item for item in baselines()}
        days, closes = read_closes(options.closes)
        bars = index_foundation.read_bars(options.bars) if options.bars is not None else None
        holidays = index_foundation.read_holidays(options.holidays) if options.holidays is not None else frozenset()
        for name in names:
            if name in known:
                forecasters.append(known[name])
                continue
            spec = index_foundation.FOUNDATION_MODELS.get(name)
            if spec is None:
                raise ValueError(f"unknown model {name}; choose from {[*known, *index_foundation.FOUNDATION_MODELS]}")
            forecasters.append(
                index_foundation.build(
                    name,
                    models_dir=options.models_dir,
                    kronos_source=options.kronos_source,
                    device=options.device,
                    batch_size=options.batch_size,
                    bars=bars,
                    index_days=days,
                    holidays=holidays,
                    samples=options.samples,
                )
            )
            specs[name] = spec.to_json()
            if spec.training_end is not None:
                training_ends[name] = spec.training_end
        evaluation = evaluate_forecasters(
            days,
            closes,
            forecasters,
            end=options.end,
            start=options.start,
            skip=options.skip,
            every=options.every,
            training_ends=training_ends,
            specs=specs,
        )
    except PeekingError as error:
        print(f"error: {error}", file=sys.stderr)
        return 3
    except (ValueError, TypeError, ImportError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(format_table(evaluation))
    if options.output is not None:
        document = evaluation.to_json()
        document["inputs"] = _inputs(options, holidays)
        options.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return 0


def _file_record(path: Path | None) -> dict[str, str] | None:
    """파일의 이름과 SHA-256. 없으면 None."""
    if path is None:
        return None
    return {"name": Path(path).name, "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def _inputs(options: argparse.Namespace, holidays: frozenset[datetime.date]) -> dict[str, Any]:
    """JSON에 남기는 입력: 종가·봉·휴장일 파일의 이름과 해시, 휴장일 목록, 뽑는 수."""
    return {
        "closes": _file_record(options.closes),
        "bars": _file_record(options.bars),
        "holidays_file": _file_record(options.holidays),
        "holidays": sorted(day.isoformat() for day in holidays),
        "samples": options.samples,
    }


if __name__ == "__main__":
    raise SystemExit(main())
