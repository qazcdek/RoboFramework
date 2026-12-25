"""1층의 확인 명령(관문 2·3), 잠근 시험의 관문 판정(관문 4), 모은 날의 비용 견딤(관문 5).

@doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
"""

import dataclasses
import hashlib
import math
import multiprocessing
import os
import pickle
import statistics
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from multiprocessing.connection import Connection
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    PastMarketData,
    ResearchSettings,
    split_holdout,
)
from roboframework.backtest.baselines import baseline_tables
from roboframework.backtest.gate_measure import (
    NULL_SCALE_COUNT,
    DelistingCheck,
    GateMeasure,
    check_delistings,
    estimate_null_scale,
    future_returns,
    market_adjusted,
    measure_table,
    period_days,
    predict_table,
)
from roboframework.backtest.holdout import read_returns, write_returns
from roboframework.backtest.validation import require_fitting_gap
from roboframework.market import Market, require_aware
from roboframework.models import ExperimentModel, load_experiment_model
from roboframework.storage.backfill import BackfillStatus

from .acceptance import (
    CRITERIA,
    AcceptanceCriteria,
    annual_alpha,
    combined_t,
    confirmation_gate,
    cost_gate,
    difference_t,
    holdout_gate,
    ic_t,
    join_days,
    money_t,
    positive_quarter_share,
    seed_sharpes,
    stress_gate,
    yearly_ic_t,
)
from .confirmation import ConfirmationAttempt, ConfirmationLedger, candidate_id

# 정답(예측 대상)을 재는 방법의 판. 이름은 같은데 재는 방법이 바뀌면(예: 배당을 넣음) 올린다.
# 올리면 같은 실험도 장부에서 다른 후보로 센다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
ANSWER_VERSION = 1
# 확인 구간과 견딤 구간의 달력 끝(양 끝 포함). 날은 시세의 거래일로 정한다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
CONFIRMATION_PERIOD = (date(2016, 1, 1), date(2019, 12, 31))
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
STRESS_PERIOD = (date(2020, 1, 1), date(2020, 12, 31))
# 학습이 이날보다 일찍 시작하면 2020년을 배운 것이라 견딤을 잴 수 없다(9.2).
_STRESS_TRAINING_FROM = date(2021, 1, 4)
# 9.6의 문턱: 정리매매 안의 매수가 낳은 손익의 몫, 보류로 보는 몫.
_LIQUIDATION_LIMIT = 0.05
_HOLD_LIMIT = 0.01
# 9.4: 관문 1을 지난 우연한 후보가 관문 2를 지날 확률의 모의 범위(정답 5일~20일).
_CHANCE_PER_LOOK = (0.021, 0.029)
_FORMAT = "roboframework.confirmation-gates"


class ConfirmationDataError(Exception):
    """폐지 종목을 합치기 전의 자료라 확인을 할 수 없다. 장부에 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """


class ConfirmationRunError(Exception):
    """확인이 실패했다. 확인 구간의 값이 새지 않게 원래 오류를 담지 않고 장부에만 적는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmationVerdict:
    """확인 명령이 돌려주고 보이는 것. 성적의 크기는 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    candidate_id: str
    outcome: str
    confirmation_passed: bool
    stress_passed: bool
    failed_conditions: tuple[str, ...]
    seen_alphas: tuple[str, ...]
    unknown_alphas: tuple[str, ...]
    attempt_count: int

    @property
    def chance_range(self) -> tuple[float, float]:
        """지금까지의 확인이 모두 우연한 후보였을 때 하나라도 관문 2를 지났을 확률의 범위(9.4)."""
        low, high = _CHANCE_PER_LOOK
        return 1 - (1 - low) ** self.attempt_count, 1 - (1 - high) ** self.attempt_count

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값."""
        low, high = self.chance_range
        return {
            "candidate_id": self.candidate_id,
            "outcome": self.outcome,
            "gates": {"confirmation": self.confirmation_passed, "stress": self.stress_passed},
            "failed_conditions": list(self.failed_conditions),
            "seen_alphas": list(self.seen_alphas),
            "unknown_alphas": list(self.unknown_alphas),
            "confirmation_count": self.attempt_count,
            "chance_any_luck_passed": [round(low, 4), round(high, 4)],
        }


def confirmation_candidate(experiment_ids: Sequence[str]) -> str:
    """장부의 후보 ID. 정답의 판이 1이면 candidate_id 그대로, 아니면 판을 넣은 SHA-256이다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    found = candidate_id(experiment_ids)
    if ANSWER_VERSION == 1:
        return found
    return hashlib.sha256(f"answer-v{ANSWER_VERSION}\n{found}".encode()).hexdigest()


def folder_sha256(folder: str | os.PathLike[str]) -> str:
    """저장 모델 폴더의 해시: 상대 경로와 내용을 경로 순으로 이은 것의 SHA-256.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    root = Path(folder)
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def require_merged(status: BackfillStatus | None, first_day: date) -> BackfillStatus:
    """폐지 종목까지 합친 앞쪽 자료인지 본다. 아니면 ConfirmationDataError.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    if status is None:
        raise ConfirmationDataError("no backfill status is stored; the data before 2020 is unknown")
    if status.survivors_only or status.delisted_partial or status.delisted_sha256 is None:
        raise ConfirmationDataError(
            "the data before 2020 does not have every delisted stock yet; confirm only after merging them (9.6)"
        )
    if status.first_day > first_day:
        raise ConfirmationDataError(f"the backfill starts on {status.first_day}, after {first_day}")
    return status


class ConfirmationRunner:
    """저장 모델 하나를 2016~2020에서 거꾸로 시험해 관문 2와 3을 재고 장부에 적는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        backfill_status: BackfillStatus | None,
        load_data: Callable[[], DailyMarketData] | None = None,
        clock: Callable[[], datetime] | None = None,
        alpha_samples: Mapping[str, tuple[date, date]] | None = None,
        criteria: AcceptanceCriteria = CRITERIA,
        null_scale_count: int = NULL_SCALE_COUNT,
    ) -> None:
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if load_data is not None:
            if not callable(load_data):
                raise TypeError("load_data must be callable")
            try:
                pickle.dumps(load_data)
            except Exception as error:
                raise TypeError(f"load_data must be picklable: {error}") from error
        self._status = backfill_status
        self._data = data
        self._settings = settings
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ledger = ConfirmationLedger(directory, criteria=criteria)
        self._directory = Path(directory)
        self._criteria = criteria
        self._samples = dict(alpha_samples or {})
        self._null_scale_count = null_scale_count
        today = require_aware(self._clock(), "clock").astimezone(Market.KR.timezone).date()
        self._open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end

    def returns_path(self, candidate: str) -> Path:
        """후보의 확인 구간의 날마다의 수익 파일."""
        return self._directory / "returns" / f"{candidate}.json"

    def confirm(
        self, folder: str | os.PathLike[str], *, incumbent: str | os.PathLike[str] | None = None
    ) -> ConfirmationVerdict:
        """확인을 한 번 한다. 검사를 지나면 돌리기 전에 장부에 적고, 실패하거나 죽어도 한 번으로 센다."""
        status = require_merged(self._status, CONFIRMATION_PERIOD[0])
        model = load_experiment_model(folder)
        self._require_usable(model)
        if incumbent is not None:
            self._require_usable(load_experiment_model(incumbent))
        experiment = model.experiment
        candidate = confirmation_candidate([experiment.id])
        period = model.manifest.training_period
        assert period is not None
        training_start = period.start.astimezone(Market.KR.timezone).date()
        started = ConfirmationAttempt(
            candidate_id=candidate,
            settings_id=self._settings.id,
            criteria_version=self._criteria.version,
            model_sha256=folder_sha256(folder),
            early_data={
                "backfill_first_day": status.first_day.isoformat(),
                "delisted_count": status.delisted_count,
                "answer_version": ANSWER_VERSION,
            },
            delisted_sha256=status.delisted_sha256,
            started_at=self._clock(),
        )
        features = sorted({choice.name for choice in experiment.features})
        seen = tuple(name for name in features if name in self._samples and _covers(self._samples[name]))
        unknown = tuple(name for name in features if name not in self._samples)
        if self._load_data is not None:
            del model
        self._ledger.require_open(started)
        # 돌리다 멈춰도 다시 확인하지 못하게 먼저 적는다.
        self._ledger.begin(started)
        arguments = (
            self._settings.to_json(),
            os.fspath(folder),
            None if incumbent is None else os.fspath(incumbent),
            self._open_end,
            training_start,
            self._null_scale_count,
        )
        outcome: dict[str, object] | None = None
        interrupted = False
        try:
            found = (
                self._measure_in_process(arguments)
                if self._load_data is not None
                else measure_confirmation(self._data, *arguments)
            )
            outcome = self._judge(found, experiment.answer_days)
            outcome["seen_alphas"] = list(seen)
            outcome["unknown_alphas"] = list(unknown)
            # 장부에 결과를 적기 전에 날마다의 수익을 남긴다. 그 사이에 죽으면 끝나지 않은 기록으로 남고,
            # 관문 5는 이 파일로만 잰다.
            if not self.returns_path(candidate).exists():
                write_returns(self.returns_path(candidate), found["candidate"])
        except KeyboardInterrupt:
            interrupted = True
        except _ProcessFailure as error:
            failure = error.text
        except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 실패로 적는다
            failure = _describe(error)
        if interrupted:
            raise KeyboardInterrupt
        if outcome is None:
            self._ledger.finish(dataclasses.replace(started, error=failure))
            raise ConfirmationRunError(f"confirmation of {candidate} failed; see the ledger")
        held = bool(outcome["held"])
        passed = bool(outcome["confirmation"]["passed"]) and bool(outcome["stress"]["passed"]) and not held
        self._ledger.finish(dataclasses.replace(started, passed=passed, gates=outcome))
        return ConfirmationVerdict(
            candidate_id=candidate,
            outcome="held" if held else "passed" if passed else "failed",
            confirmation_passed=bool(outcome["confirmation"]["passed"]),
            stress_passed=bool(outcome["stress"]["passed"]),
            failed_conditions=tuple(outcome["failed_conditions"]),
            seen_alphas=seen,
            unknown_alphas=unknown,
            attempt_count=self._ledger.count(),
        )

    def _require_usable(self, model: ExperimentModel) -> None:
        if not model.experiment.is_tradable:
            raise ValueError("the experiment predicts something that cannot be traded")
        require_fitting_gap(model.experiment, self._settings)
        self._settings.require_calibration_choice(model.experiment)
        period = model.manifest.training_period
        if period is None:
            raise ValueError("the model does not say when it was trained")
        last_day = period.end.astimezone(Market.KR.timezone).date()
        if last_day > self._open_end:
            raise ValueError(f"the model was trained after the open period ends on {self._open_end}")

    def _judge(self, found: Mapping[str, object], answer_days: int) -> dict[str, object]:
        criteria = self._criteria
        candidate: GateMeasure = found["candidate"]
        check: DelistingCheck = found["delisting"]
        sharpe = seed_sharpes(candidate.seed_returns, candidate.benchmark).mean
        scale = candidate.null_scale or 1.0
        values = _ic_values(candidate.daily_ic, candidate, answer_days, scale, criteria)
        references = {
            name: seed_sharpes(item.seed_returns, item.benchmark).mean for name, item in found["baselines"].items()
        }
        beats = all(sharpe > value for value in references.values())
        rewritten_ok = True
        if check.rewritten_daily_ic:
            again = _ic_values(check.rewritten_daily_ic, candidate, answer_days, scale, criteria)
            rewritten_ok = _ic_passes(again, criteria) or not _ic_passes(values, criteria)
        delisting_ok = check.liquidation_share <= _LIQUIDATION_LIMIT and rewritten_ok
        held = check.missing_adjusted_share > _HOLD_LIMIT or check.unpriced_share > _HOLD_LIMIT
        gate = confirmation_gate(
            sharpe=sharpe,
            m=values["m"],
            quarter_share=values["quarter_share"],
            yearly_t=values["yearly_t"],
            beats_references=beats,
            delisting_ok=delisting_ok,
            criteria=criteria,
        ) if values["m"] is not None else None
        conditions = {
            "sharpe": sharpe > 0,
            "m": values["m"] is not None and values["m"] >= criteria.confirmation_m,
            "quarters": values["quarter_share"] is not None and values["quarter_share"] >= criteria.quarter_share,
            "years": all(value > criteria.year_t_floor for value in values["yearly_t"].values()),
            "references": beats,
            "delisting": delisting_ok,
        }
        stress: GateMeasure | None = found["stress"]
        stress_sharpe = stress_ic = None
        if stress is not None:
            stress_sharpe = seed_sharpes(stress.seed_returns, stress.benchmark).mean
            if stress.daily_ic:
                stress_ic = ic_t(stress.daily_ic, answer_days=answer_days, null_scale=stress.null_scale or 1.0)
        stress_result = stress_gate(ic_t=stress_ic, sharpe=stress_sharpe, criteria=criteria)
        failed = [name for name, ok in conditions.items() if not ok]
        if not stress_result.passed:
            failed.append("stress")
        document: dict[str, object] = {
            "format": _FORMAT,
            "confirmation": {
                "passed": gate is not None and gate.passed,
                "failures": [] if gate is None else list(gate.failures) or [],
                "sharpe": sharpe,
                "seed_sharpes": list(seed_sharpes(candidate.seed_returns, candidate.benchmark).values),
                "day_count": len(candidate.benchmark),
                "start": candidate.start.isoformat(),
                "end": candidate.end.isoformat(),
                "null_scale": scale,
                "ic_t": values["ic_t"],
                "m": values["m"],
                "quarter_share": values["quarter_share"],
                "yearly_t": {str(year): value for year, value in values["yearly_t"].items()},
                "references": references,
                "delisting": check.to_document(),
            },
            "stress": {
                "passed": stress_result.passed,
                "failures": list(stress_result.failures),
                "sharpe": stress_sharpe,
                "ic_t": stress_ic,
            },
            "held": held,
            "failed_conditions": failed,
        }
        if gate is None:
            document["confirmation"]["failures"] = ["IC cannot be measured"]
        incumbent: GateMeasure | None = found["incumbent"]
        if incumbent is not None:
            document["incumbent"] = {
                "sharpe": seed_sharpes(incumbent.seed_returns, incumbent.benchmark).mean,
                "difference_t": difference_t(
                    _adjusted_mean(candidate), _adjusted_mean(incumbent), answer_days=answer_days
                ),
            }
        return document

    def _measure_in_process(self, arguments: tuple) -> dict[str, object]:
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_confirm_in_process, args=(sender, self._load_data, *arguments))
        try:
            process.start()
            sender.close()
            try:
                kind, value = receiver.recv()
            except EOFError:
                process.join()
                raise _ProcessFailure(
                    f"the confirmation process ended without a result, exit code {process.exitcode}"
                ) from None
            process.join()
        except KeyboardInterrupt:
            process.terminate()
            raise
        finally:
            receiver.close()
        if kind != "result":
            raise _ProcessFailure(value)
        return value


def measure_confirmation(
    data: DailyMarketData,
    settings_json: str,
    folder: str,
    incumbent: str | None,
    open_end: date,
    training_start: date,
    null_scale_count: int,
) -> dict[str, object]:
    """확인 구간과 견딤 구간에서 후보, 견줄 대상, 시도 33을 잰다. 판정은 하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    settings = ResearchSettings.from_json(settings_json)
    model = load_experiment_model(folder)
    experiment = model.experiment
    horizon, answer_days = experiment.horizon_days, experiment.answer_days
    visible = PastMarketData(data, open_end)
    days = visible.trading_days()
    inside = [day for day in days if CONFIRMATION_PERIOD[0] <= day <= CONFIRMATION_PERIOD[1]]
    if not inside:
        raise ValueError("the data has no day from 2016 to 2019")
    table_days = period_days(visible, inside[0], inside[-1], horizon_days=horizon, settings=settings)
    table = predict_table(model, visible, table_days)
    first = next((day for day in inside if table.days.get(day)), None)
    if first is None:
        raise ValueError("the model predicts nothing from 2016 to 2019")
    start, end = first, inside[-1]
    lag = 2 * answer_days
    returns = future_returns(visible, experiment, table, start=start, end=end, answer_end=open_end)
    candidate = measure_table(
        visible, table, horizon_days=horizon, settings=settings, start=start, end=end, returns=returns,
        null_scale=estimate_null_scale(table, returns, lag=lag, count=null_scale_count),
    )  # fmt: skip
    baselines = {
        name: measure_table(visible, item, horizon_days=horizon, settings=settings, start=start, end=end)
        for name, item in baseline_tables(visible, table_days, horizon_days=horizon).items()
    }
    delisting = check_delistings(
        visible, candidate.backtest, table=table, returns=returns, answer_days=answer_days, start=start, end=end
    )
    stress = None
    stress_days = [day for day in days if STRESS_PERIOD[0] <= day <= STRESS_PERIOD[1]]
    if stress_days and training_start >= _STRESS_TRAINING_FROM:
        stress_table = predict_table(
            model, visible, period_days(visible, stress_days[0], stress_days[-1], horizon_days=horizon, settings=settings)
        )
        # 정답이 학습 구간에 들어가는 날은 재지 않는다.
        before = [day for day in days if day < training_start]
        stress_returns = future_returns(
            visible, experiment, stress_table, start=stress_days[0], end=stress_days[-1], answer_end=before[-1]
        )
        stress = measure_table(
            visible, stress_table, horizon_days=horizon, settings=settings, start=stress_days[0],
            end=stress_days[-1], returns=stress_returns,
            null_scale=estimate_null_scale(stress_table, stress_returns, lag=lag, count=null_scale_count),
        )  # fmt: skip
    measured_incumbent = None
    if incumbent is not None:
        other = load_experiment_model(incumbent)
        other_table = predict_table(other, visible, table_days)
        other_returns = future_returns(visible, other.experiment, other_table, start=start, end=end, answer_end=open_end)
        measured_incumbent = measure_table(
            visible, other_table, horizon_days=other.experiment.horizon_days, settings=settings, start=start,
            end=end, returns=other_returns,
        )  # fmt: skip
    return {
        "candidate": candidate,
        "baselines": baselines,
        "delisting": delisting,
        "stress": stress,
        "incumbent": measured_incumbent,
    }


def holdout_gate_judge(
    answer_days: int, criteria: AcceptanceCriteria = CRITERIA
) -> Callable[[GateMeasure], tuple[bool, dict[str, object]]]:
    """HoldoutEvaluator의 judge_measure: 관문 4(S > 0, m > 0)와 그 값.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    def judge(measure: GateMeasure) -> tuple[bool, dict[str, object]]:
        sharpes = seed_sharpes(measure.seed_returns, measure.benchmark)
        t_ic = None
        if measure.daily_ic:
            t_ic = ic_t(measure.daily_ic, answer_days=answer_days, null_scale=measure.null_scale or 1.0)
        m = None if t_ic is None else combined_t(t_ic, money_t(sharpes.mean, len(measure.benchmark)))
        gate = holdout_gate(sharpe=sharpes.mean, m=-math.inf if m is None else m, criteria=criteria)
        return gate.passed, {
            "criteria_version": criteria.version,
            "sharpe": sharpes.mean,
            "seed_sharpes": list(sharpes.values),
            "ic_t": t_ic,
            "null_scale": measure.null_scale,
            "m": m,
            "passed": gate.passed,
            "failures": list(gate.failures) if m is not None else ["IC cannot be measured"],
        }

    return judge


def pooled_cost_gate(
    confirmation: str | os.PathLike[str], holdout: str | os.PathLike[str], *, criteria: AcceptanceCriteria = CRITERIA
) -> dict[str, object]:
    """관문 5: 확인과 잠근 시험의 날마다의 수익 파일을 모아 비용 견딤을 잰다. 파일이 없으면 잴 수 없어 지나지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    first, second = read_returns(Path(confirmation)), read_returns(Path(holdout))
    if first is None or second is None:
        return {"passed": False, "failures": ["cannot be measured: a returns file is missing"]}
    parts = []
    costs = []
    for found in (first, second):
        seeds = found["seed_returns"]
        mean = {day: statistics.fmean(seed[day] for seed in seeds) for day in found["benchmark"]}
        parts.append((mean, found["benchmark"]))
        costs.append((statistics.fmean(found["annual_costs"]), len(found["benchmark"])))
    returns = join_days(parts[0][0], parts[1][0])
    benchmark = join_days(parts[0][1], parts[1][1])
    alpha = annual_alpha(returns, benchmark)
    annual_cost = sum(cost * count for cost, count in costs) / sum(count for _, count in costs)
    gate = cost_gate(alpha=alpha, annual_cost=annual_cost, criteria=criteria)
    return {
        "passed": gate.passed,
        "failures": list(gate.failures),
        "alpha": alpha,
        "annual_cost": annual_cost,
        "day_count": len(returns),
        "cost_multiple": criteria.cost_multiple,
    }


def _ic_values(
    daily: Mapping[date, float] | None, measure: GateMeasure, answer_days: int, scale: float, criteria: AcceptanceCriteria
) -> dict[str, object]:
    if not daily:
        return {"ic_t": None, "m": None, "quarter_share": None, "yearly_t": {}}
    t_ic = ic_t(daily, answer_days=answer_days, null_scale=scale)
    sharpe = seed_sharpes(measure.seed_returns, measure.benchmark).mean
    return {
        "ic_t": t_ic,
        "m": combined_t(t_ic, money_t(sharpe, len(measure.benchmark))),
        "quarter_share": positive_quarter_share(daily, criteria=criteria),
        "yearly_t": yearly_ic_t(daily, answer_days=answer_days, null_scale=scale),
    }


def _ic_passes(values: Mapping[str, object], criteria: AcceptanceCriteria) -> bool:
    """관문 2의 ②와 ③."""
    m, share = values["m"], values["quarter_share"]
    return (
        m is not None
        and m >= criteria.confirmation_m
        and share is not None
        and share >= criteria.quarter_share
        and all(value > criteria.year_t_floor for value in values["yearly_t"].values())
    )


def _adjusted_mean(measure: GateMeasure) -> dict[date, float]:
    mean = {day: statistics.fmean(seed[day] for seed in measure.seed_returns) for day in measure.benchmark}
    return market_adjusted(mean, measure.benchmark)


def _covers(sample: tuple[date, date]) -> bool:
    start, end = sample
    return start <= CONFIRMATION_PERIOD[1] and end >= CONFIRMATION_PERIOD[0]


class _ProcessFailure(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def _confirm_in_process(sender: Connection, load_data: Callable[[], DailyMarketData], *arguments: object) -> None:
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        message: tuple[str, object] = ("result", measure_confirmation(load_data(), *arguments))
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        message = ("error", _describe(error))
    sender.send(message)


def _exit_with_parent() -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _describe(error: BaseException) -> str:
    try:
        text = f"{type(error).__name__}: {error}"
    except BaseException:  # noqa: BLE001 - 글로 바꾸다 또 실패할 수 있다
        text = type(error).__name__
    return text.encode("utf-8", "backslashreplace").decode("utf-8")
