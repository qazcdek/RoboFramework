"""관문 1(고르기)의 값을 시도 여럿에서 다시 셈하고, 서로와 견줄 시도의 초과수익 상관을 보인다.

저장한 시도 기록과 예측 파일, 열린 구간의 시세만 쓴다. 시도로 세지 않고 아무것도 적지 않는다.

@doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from roboframework.backtest import DailyMarketData, PastMarketData, ResearchSettings
from roboframework.backtest.gate_measure import (
    NULL_SCALE_COUNT,
    estimate_null_scale,
    excess_mean,
    measure_table,
)
from roboframework.backtest.metrics import excess_correlation
from roboframework.models import experiment_from_json
from roboframework.storage import StorageError

from .acceptance import (
    CRITERIA,
    AcceptanceCriteria,
    choosing_gate,
    combined_t,
    ic_t,
    money_t,
    seed_sharpes,
)
from .journal import Attempt, ExperimentJournal, refuse_early_data

# 시도 33: 지금 매일 모의 매매에 쓰는 시도. 모두가 이것과 견준다(Models.md 17.3).
# @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
DEFAULT_REFERENCE = 33


def read_incumbent_id(directory: Path) -> str:
    """시도 기록에 있는 시도 33의 실험 ID. 없으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#95-견줄-대상
    """
    journal = ExperimentJournal(directory)
    if DEFAULT_REFERENCE not in {item.number for item in journal.attempts()}:
        raise ValueError(f"the journal has no attempt {DEFAULT_REFERENCE}")
    return journal.read(DEFAULT_REFERENCE).experiment_id


@dataclass(frozen=True, slots=True, kw_only=True)
class ChoosingValues:
    """시도 하나의 관문 1 값. excess는 상관을 재는 날마다의 초과수익이다.

    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    """

    number: int
    experiment_id: str
    horizon_days: int
    answer_days: int
    start: date
    end: date
    validation_days: int
    sharpe: float
    recorded_sharpe: float | None
    ic_t: float | None
    null_scale: float
    m: float | None
    passed: bool
    failures: tuple[str, ...]
    excess: Mapping[date, float] = field(repr=False)

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값(날마다의 값은 뺀다)."""
        return {
            "number": self.number,
            "experiment_id": self.experiment_id,
            "horizon_days": self.horizon_days,
            "answer_days": self.answer_days,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "validation_days": self.validation_days,
            "sharpe": self.sharpe,
            "recorded_sharpe": self.recorded_sharpe,
            "ic_t": self.ic_t,
            "null_scale": self.null_scale,
            "m": self.m,
            "passed": self.passed,
            "failures": list(self.failures),
        }


def measure_choosing(
    journal: ExperimentJournal,
    number: int,
    data: DailyMarketData,
    settings: ResearchSettings,
    *,
    open_end: date,
    criteria: AcceptanceCriteria = CRITERIA,
    null_scale_count: int = NULL_SCALE_COUNT,
) -> ChoosingValues:
    """시도 하나의 검증 구간 전체를 저장한 예측으로 다시 돌려 관문 1의 값을 잰다. 못 쓰는 시도면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    """
    if number not in {item.number for item in journal.attempts()}:
        raise ValueError(f"no attempt with the number {number}")
    attempt = journal.read(number)
    refuse_early_data(attempt, "for the first gate")
    if attempt.result is None:
        raise ValueError(f"attempt {number} did not succeed")
    if attempt.settings_id != settings.id:
        raise ValueError(f"attempt {number} was run with other research settings")
    whole = attempt.result.get("whole")
    if attempt.is_portfolio_trial or attempt.is_allocation_trial or not whole:
        raise ValueError(f"attempt {number} is not a prediction attempt")
    horizon, answer_days = attempt_periods(journal, attempt)
    start, end = date.fromisoformat(whole["start"]), date.fromisoformat(whole["end"])
    if end > open_end:
        raise ValueError(f"attempt {number} ends on {end}, after the open period ends on {open_end}")
    saved = journal.read_predictions(number)
    returns = {day: values for day, values in saved.returns.items() if start <= day <= end}
    visible = PastMarketData(data, open_end)
    null_scale = estimate_null_scale(saved.table, returns, lag=2 * answer_days, count=null_scale_count)
    measure = measure_table(
        visible,
        saved.table,
        horizon_days=horizon,
        settings=settings,
        start=start,
        end=end,
        returns=returns,
        null_scale=null_scale,
    )
    sharpe = seed_sharpes(measure.seed_returns, measure.benchmark).mean
    days = len(measure.benchmark)
    t_ic = ic_t(measure.daily_ic, answer_days=answer_days, null_scale=null_scale) if measure.daily_ic else None
    m = None if t_ic is None else combined_t(t_ic, money_t(sharpe, days))
    if m is None:
        passed, failures = False, ("IC cannot be measured",)
    else:
        gate = choosing_gate(sharpe=sharpe, m=m, validation_days=days, criteria=criteria)
        passed, failures = gate.passed, gate.failures
    return ChoosingValues(
        number=number,
        experiment_id=attempt.experiment_id,
        horizon_days=horizon,
        answer_days=answer_days,
        start=start,
        end=end,
        validation_days=days,
        sharpe=sharpe,
        recorded_sharpe=whole.get("adjusted_sharpe"),
        ic_t=t_ic,
        null_scale=null_scale,
        m=m,
        passed=passed,
        failures=tuple(failures),
        excess=excess_mean(measure),
    )


def choosing_report(
    journal: ExperimentJournal,
    numbers: Sequence[int],
    data: DailyMarketData,
    settings: ResearchSettings,
    *,
    open_end: date,
    reference: int | None = DEFAULT_REFERENCE,
    criteria: AcceptanceCriteria = CRITERIA,
    null_scale_count: int = NULL_SCALE_COUNT,
) -> dict[str, object]:
    """시도마다의 관문 1 값과, 모든 짝(견줄 시도 포함)의 초과수익 상관. 못 쓰는 시도는 그 까닭만 적는다.

    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    """
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"attempts must not repeat, got {list(numbers)}")
    wanted = list(numbers)
    if reference is not None and reference not in wanted:
        wanted.append(reference)
    found: dict[int, ChoosingValues] = {}
    errors: dict[int, str] = {}
    for number in wanted:
        try:
            found[number] = measure_choosing(
                journal,
                number,
                data,
                settings,
                open_end=open_end,
                criteria=criteria,
                null_scale_count=null_scale_count,
            )
        except (ValueError, KeyError, TypeError, StorageError) as error:
            errors[number] = f"{type(error).__name__}: {error}"
    ordered = sorted(found)
    correlations = [
        {
            "numbers": [first, second],
            "excess_correlation": excess_correlation(found[first].excess, found[second].excess),
            "day_count": len(found[first].excess.keys() & found[second].excess.keys()),
        }
        for index, first in enumerate(ordered)
        for second in ordered[index + 1 :]
    ]
    return {
        "criteria_version": criteria.version,
        "settings_id": settings.id,
        "reference": reference,
        "attempts": [found[number].to_document() for number in ordered],
        "errors": [{"number": number, "error": text} for number, text in sorted(errors.items())],
        "correlations": correlations,
    }


def attempt_periods(journal: ExperimentJournal, attempt: Attempt) -> tuple[int, int]:
    """예측 기간과 정답의 날 수. 합친 시도는 첫 구성 시도의 것이다(합칠 때 같은 대상만 받는다).

    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    """
    source = journal.read(attempt.members[0]) if attempt.members else attempt
    experiment = experiment_from_json(json.dumps(source.experiment))
    return experiment.horizon_days, experiment.answer_days
