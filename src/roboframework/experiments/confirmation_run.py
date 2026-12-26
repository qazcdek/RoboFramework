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
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from multiprocessing.connection import Connection
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    PastMarketData,
    PredictionTable,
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
from roboframework.backtest.validation import make_schedule, require_fitting_gap
from roboframework.features import Feature, PartKind, find_part
from roboframework.market import Market, require_aware
from roboframework.models import Experiment, ExperimentModel, load_experiment_model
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
from .confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationAttempt,
    ConfirmationLedger,
    candidate_id,
)

# 정답(예측 대상)을 재는 방법의 판. 이름은 같은데 재는 방법이 바뀌면(예: 배당을 넣음) 올린다.
# 올리면 같은 실험도 장부에서 다른 후보로 센다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
ANSWER_VERSION = 1
# 확인 구간과 견딤 구간의 달력 끝(양 끝 포함). 날은 시세의 거래일로 정한다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
CONFIRMATION_PERIOD = (date(2016, 1, 1), date(2019, 12, 31))
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
STRESS_PERIOD = (date(2020, 1, 1), date(2020, 12, 31))
# 2016년의 첫 거래일(1월 1일은 휴장, 2·3일은 주말). 채우기와 시세가 이날부터 있어야 확인 구간을 다 잰다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
CONFIRMATION_FIRST_DAY = date(2016, 1, 4)
# 2019년의 마지막 거래일(12월 31일은 휴장). 시세가 이날까지 있어야 확인 구간을 다 잰다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
CONFIRMATION_LAST_DAY = date(2019, 12, 30)
# 잰 구간에 값이 있어야 하는 해(9.3의 ⑥). 2016년만 비어도 된다.
# @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
CONFIRMATION_REQUIRED_YEARS = (2017, 2018, 2019)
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
    # 재기 시작한 첫날과 잰 거래일 수. 성적이 아니다.
    start: date
    day_count: int
    # 관문 5가 쓸 날마다의 수익 파일을 남겼는지. 거짓이면 관문 5는 "잴 수 없음"이다.
    returns_saved: bool = True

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
            "measured": {"start": self.start.isoformat(), "day_count": self.day_count},
            "returns_saved": self.returns_saved,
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


def require_not_confirmed(directory: str | os.PathLike[str], candidate: str) -> None:
    """장부에 이 후보의 기록이 있으면 언제 어떻게 끝났는지와 함께 ConfirmationAlreadyUsedError. 자료를 보지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    if not Path(directory).is_dir():
        return
    for item in ConfirmationLedger(directory).attempts():
        if item.candidate_id != candidate:
            continue
        if not item.is_finished:
            result = "not finished (counted once)"
        elif item.error is not None:
            result = "failed with an error"
        else:
            result = "passed" if item.passed else "failed"
        raise ConfirmationAlreadyUsedError(
            f"candidate {candidate} was already confirmed at {item.started_at.isoformat()}: {result}"
        )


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
        incumbent_id: str | None = None,
        create_ledger: bool = False,
        criteria: AcceptanceCriteria = CRITERIA,
        null_scale_count: int = NULL_SCALE_COUNT,
    ) -> None:
        if not isinstance(create_ledger, bool):
            raise TypeError(f"create_ledger must be bool, got {type(create_ledger).__name__}")
        if incumbent_id is not None and not isinstance(incumbent_id, str):
            raise TypeError(f"incumbent_id must be str, got {type(incumbent_id).__name__}")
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
        self._incumbent_id = incumbent_id
        self._create_ledger = create_ledger
        today = require_aware(self._clock(), "clock").astimezone(Market.KR.timezone).date()
        self._open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end

    def returns_path(self, candidate: str) -> Path:
        """후보의 확인 구간의 날마다의 수익 파일."""
        return self._directory / "returns" / f"{candidate}.json"

    def confirm(
        self, folder: str | os.PathLike[str], *, incumbent: str | os.PathLike[str] | None = None
    ) -> ConfirmationVerdict:
        """확인을 한 번 한다. 미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 장부에 적은 뒤 잰다.

        장부에 적은 뒤에는 실패하거나 죽어도 한 번으로 센다.
        """
        model = load_experiment_model(folder)
        experiment = model.experiment
        candidate = confirmation_candidate([experiment.id])
        # 이미 확인한 후보면 다른 검사보다 먼저 그렇다고 답한다.
        require_not_confirmed(self._directory, candidate)
        status = require_merged(self._status, CONFIRMATION_FIRST_DAY)
        self._require_usable(model)
        incumbent_record = None
        if incumbent is not None:
            other = load_experiment_model(incumbent)
            self._require_usable(other)
            if self._incumbent_id is None:
                raise ValueError("the experiment ID of attempt 33 is needed to confirm with an incumbent")
            if other.experiment.id != self._incumbent_id:
                raise ValueError(
                    f"the incumbent is experiment {other.experiment.id}, not attempt 33 ({self._incumbent_id})"
                )
            incumbent_record = {"experiment_id": other.experiment.id, "model_sha256": folder_sha256(incumbent)}
            del other
        period = model.manifest.training_period
        assert period is not None
        training_start = period.start.astimezone(Market.KR.timezone).date()
        features = feature_columns(experiment)
        seen = tuple(name for name in features if name in self._samples and _covers(self._samples[name]))
        unknown = tuple(name for name in features if name not in self._samples)
        model_sha256 = folder_sha256(folder)
        if self._load_data is not None:
            del model
        self._require_folder(candidate)
        probe = self._attempt(candidate, model_sha256, status, incumbent_record)
        self._ledger.require_open(probe)
        arguments = (
            self._settings.to_json(),
            os.fspath(folder),
            None if incumbent is None else os.fspath(incumbent),
            self._open_end,
            training_start,
            self._criteria,
        )
        # 준비(시세, 예측, 첫날)는 정답과 수익을 보지 않는다. 여기서 실패하면 세지 않는다.
        session = (
            _ProcessSession(self._load_data, arguments)
            if self._load_data is not None
            else prepare_confirmation(self._data, *arguments)
        )
        started = self._attempt(candidate, model_sha256, status, incumbent_record)
        try:
            # 준비하는 동안 바뀌었을 수 있어 적기 바로 앞에서 한 번 더 본다.
            self._require_writable_returns()
            # 돌리다 멈춰도 다시 확인하지 못하게 재기 전에 적는다.
            self._ledger.begin(started)
        except BaseException:
            if isinstance(session, _ProcessSession):
                session.stop()
            raise
        outcome: dict[str, object] | None = None
        finished: ConfirmationAttempt | None = None
        interrupted = False
        try:
            found = (
                session.measure(self._null_scale_count)
                if isinstance(session, _ProcessSession)
                else measure_confirmation(session, self._null_scale_count)
            )
            outcome = self._judge(found, experiment.answer_days)
            outcome["seen_alphas"] = list(seen)
            outcome["unknown_alphas"] = list(unknown)
            # 장부에 결과를 적기 전에 날마다의 수익을 남긴다. 그 사이에 죽으면 끝나지 않은 기록으로 남고,
            # 관문 5는 이 파일로만 잰다.
            outcome["returns_saved"] = _returns_saved(self.returns_path(candidate), found["candidate"])
            held = bool(outcome["held"])
            passed = bool(outcome["confirmation"]["passed"]) and bool(outcome["stress"]["passed"]) and not held
            verdict = ConfirmationVerdict(
                candidate_id=candidate,
                outcome="held" if held else "passed" if passed else "failed",
                confirmation_passed=bool(outcome["confirmation"]["passed"]),
                stress_passed=bool(outcome["stress"]["passed"]),
                failed_conditions=tuple(outcome["failed_conditions"]),
                seen_alphas=seen,
                unknown_alphas=unknown,
                attempt_count=self._ledger.count(),
                start=date.fromisoformat(str(outcome["confirmation"]["start"])),
                day_count=int(outcome["confirmation"]["day_count"]),
                returns_saved=bool(outcome["returns_saved"]),
            )
            # JSON으로 적을 수 없는 값(무한대 등)이면 여기서 실패로 적힌다.
            finished = dataclasses.replace(started, passed=passed, gates=outcome)
        except KeyboardInterrupt:
            interrupted = True
        except _ProcessFailure as error:
            failure = error.text
        except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 실패로 적는다
            failure = _describe(error)
        if interrupted:
            raise KeyboardInterrupt
        if finished is None:
            self._ledger.finish(dataclasses.replace(started, error=failure))
            raise ConfirmationRunError(f"confirmation of {candidate} failed; see the ledger")
        self._ledger.finish(finished)
        return verdict

    def _attempt(
        self,
        candidate: str,
        model_sha256: str,
        status: BackfillStatus,
        incumbent: Mapping[str, object] | None,
    ) -> ConfirmationAttempt:
        return ConfirmationAttempt(
            candidate_id=candidate,
            settings_id=self._settings.id,
            criteria_version=self._criteria.version,
            model_sha256=model_sha256,
            early_data={
                "backfill_first_day": status.first_day.isoformat(),
                "delisted_count": status.delisted_count,
                "answer_version": ANSWER_VERSION,
            },
            delisted_sha256=status.delisted_sha256,
            started_at=self._clock(),
            incumbent=None if incumbent is None else dict(incumbent),
        )

    def _require_folder(self, candidate: str) -> None:
        """장부의 폴더가 없거나 기록이 없으면 만들라고 밝혔을 때만 쓴다. 모르는 파일이나 이 후보의 수익 파일이 있으면 거절."""
        if self._directory.exists() and not self._directory.is_dir():
            raise ValueError(f"the confirmation folder {self._directory} is not a folder")
        if not self._create_ledger and (not self._directory.exists() or self._ledger.count() == 0):
            state = "has no confirmation record" if self._directory.exists() else "does not exist"
            raise ValueError(
                f"the confirmation folder {self._directory} {state}; say that a new ledger is wanted to use it"
            )
        self._directory.mkdir(parents=True, exist_ok=True)
        self._ledger.require_known_files()
        if self.returns_path(candidate).exists():
            raise ValueError(f"a returns file for {candidate} already exists without a ledger record")
        self._require_writable_returns()

    def _require_writable_returns(self) -> None:
        """수익 폴더를 만들고 실제로 파일을 써 본다. 쓸 수 없으면 적기 전에 ValueError."""
        folder = self._directory / "returns"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".", suffix=".tmp") as probe:
                probe.write(b"{}")
        except OSError as error:
            raise ValueError(f"the returns folder {folder} cannot be written: {error}") from error

    def _require_usable(self, model: ExperimentModel) -> None:
        if not model.experiment.is_tradable:
            raise ValueError("the experiment predicts something that cannot be traded")
        require_fitting_gap(model.experiment, self._settings)
        self._settings.require_calibration_choice(model.experiment)
        period = model.manifest.training_period
        if period is None:
            raise ValueError("the model does not say when it was trained")
        # 설명서의 기간은 끝을 포함하지 않으므로 마지막 학습일은 하루 앞이다.
        last_day = period.end.astimezone(Market.KR.timezone).date() - timedelta(days=1)
        if last_day > self._open_end:
            raise ValueError(f"the model was trained after the open period ends on {self._open_end}")
        first_day = period.start.astimezone(Market.KR.timezone).date()
        if first_day <= CONFIRMATION_PERIOD[1] and last_day >= CONFIRMATION_PERIOD[0]:
            raise ValueError(
                f"the model learned from {first_day} to {last_day}, inside the confirmation period "
                f"{CONFIRMATION_PERIOD[0]} to {CONFIRMATION_PERIOD[1]}"
            )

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
            required_years=CONFIRMATION_REQUIRED_YEARS,
        ) if values["m"] is not None else None
        conditions = {
            "sharpe": sharpe > 0,
            "m": values["m"] is not None and values["m"] >= criteria.confirmation_m,
            "quarters": values["quarter_share"] is not None and values["quarter_share"] >= criteria.quarter_share,
            "years": _years_pass(values["yearly_t"], criteria),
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
                "reference_stock_counts": dict(found["baseline_counts"]),
                "coverage": dict(found.get("coverage") or {}),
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
            incumbent_days = found["incumbent_answer_days"]
            incumbent_mean = _adjusted_mean(incumbent)
            incumbent_ic = None
            if incumbent.daily_ic:
                incumbent_ic = ic_t(
                    incumbent.daily_ic, answer_days=incumbent_days, null_scale=incumbent.null_scale or 1.0
                )
            # 9.8의 ②(IC t > -2)와 ③(어느 대상에도 차이의 t ≤ -2로 지지 않음). 다시 잴 수 없어 함께 적는다.
            document["incumbent"] = {
                "sharpe": seed_sharpes(incumbent.seed_returns, incumbent.benchmark).mean,
                "difference_t": difference_t(_adjusted_mean(candidate), incumbent_mean, answer_days=answer_days),
                "ic_t": incumbent_ic,
                "null_scale": incumbent.null_scale,
                "reference_difference_t": {
                    name: difference_t(incumbent_mean, _adjusted_mean(item), answer_days=incumbent_days)
                    for name, item in found["baselines"].items()
                },
            }
        return document


@dataclass(slots=True, kw_only=True)
class PreparedConfirmation:
    """준비를 마친 확인: 시세, 모델, 정한 첫날과 끝날, 표. 정답과 수익은 아직 보지 않았다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """

    data: PastMarketData
    settings: ResearchSettings
    model: ExperimentModel
    start: date
    end: date
    table: PredictionTable
    baselines: dict[str, PredictionTable]
    stress_table: PredictionTable | None
    stress_answer_end: date | None
    incumbent: ExperimentModel | None
    incumbent_table: PredictionTable | None
    # 잰 구간의 날 수와 값이 있는 날(9.3의 ⑥). 장부의 confirmation.coverage에 적는다.
    coverage: dict[str, object] = dataclasses.field(default_factory=dict)


def prepare_confirmation(
    data: DailyMarketData,
    settings_json: str,
    folder: str,
    incumbent: str | None,
    open_end: date,
    training_start: date,
    criteria: AcceptanceCriteria = CRITERIA,
) -> PreparedConfirmation:
    """확인 구간을 예측하고, 후보, 견줄 대상 다섯, 시도 33이 모두 값을 가진 첫날을 정한다. 정답과 수익은 보지 않는다.

    시도 33은 자기 예측 기간으로 짠 고르는 날까지 값을 가져야 한다. 잰 구간이 9.3의 ⑥을 못 채우거나,
    자료가 모자라거나 모델이 예측하지 못하면 여기서 실패하고, 부르는 쪽은 장부에 적지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    settings = ResearchSettings.from_json(settings_json)
    model = load_experiment_model(folder)
    experiment = model.experiment
    horizon = experiment.horizon_days
    visible = PastMarketData(data, open_end)
    days = visible.trading_days()
    inside = [day for day in days if CONFIRMATION_PERIOD[0] <= day <= CONFIRMATION_PERIOD[1]]
    if not inside:
        raise ConfirmationDataError("the data has no day from 2016 to 2019")
    if inside[0] != CONFIRMATION_FIRST_DAY:
        raise ConfirmationDataError(
            f"the data from 2016 starts on {inside[0]}, not on the first trading day {CONFIRMATION_FIRST_DAY}"
        )
    end = inside[-1]
    if end < CONFIRMATION_LAST_DAY:
        raise ConfirmationDataError(
            f"the data ends on {end} in 2019, before the last trading day {CONFIRMATION_LAST_DAY}"
        )
    full = predict_table(model, visible, inside)
    full_baselines = baseline_tables(visible, inside, horizon_days=horizon)
    groups: list[tuple[list[PredictionTable], int]] = [([full, *full_baselines.values()], horizon)]
    other = other_full = None
    if incumbent is not None:
        other = load_experiment_model(incumbent)
        other_full = predict_table(other, visible, inside)
        groups.append(([other_full], other.experiment.horizon_days))
    start, day_lists = _first_measured_day(days, inside, groups, settings, criteria.min_value_stocks)
    table_days = day_lists[0]
    table = PredictionTable(prediction_name=full.prediction_name, days={day: full.days[day] for day in table_days})
    # 늘 같은 순위가 첫날의 순위를 쓰도록 견줄 대상의 표는 잴 날로 다시 만든다.
    baselines = baseline_tables(visible, table_days, horizon_days=horizon)
    other_table = None
    if other_full is not None:
        other_table = PredictionTable(
            prediction_name=other_full.prediction_name, days={day: other_full.days[day] for day in day_lists[1]}
        )
    measured = {"candidate": table, **baselines}
    if other_table is not None:
        measured["incumbent"] = other_table
    coverage = measured_coverage(inside, start, measured, criteria)
    stress_table = stress_answer_end = None
    stress_days = [day for day in days if STRESS_PERIOD[0] <= day <= STRESS_PERIOD[1]]
    if stress_days and training_start >= _STRESS_TRAINING_FROM:
        stress_table = predict_table(
            model, visible, period_days(visible, stress_days[0], stress_days[-1], horizon_days=horizon, settings=settings)
        )
        # 정답이 학습 구간에 들어가는 날은 재지 않는다.
        stress_answer_end = [day for day in days if day < training_start][-1]
    return PreparedConfirmation(
        data=visible,
        settings=settings,
        model=model,
        start=start,
        end=end,
        table=table,
        baselines=baselines,
        stress_table=stress_table,
        stress_answer_end=stress_answer_end,
        incumbent=other,
        incumbent_table=other_table,
        coverage=coverage,
    )


def measure_confirmation(prepared: PreparedConfirmation, null_scale_count: int) -> dict[str, object]:
    """준비한 첫날부터 2019년 마지막 거래일까지 후보, 견줄 대상, 시도 33을 재고 견딤을 잰다. 판정은 하지 않는다.

    IC의 정답은 2019년 마지막 거래일 안에서 나오는 날만 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    visible, settings, experiment = prepared.data, prepared.settings, prepared.model.experiment
    horizon, answer_days = experiment.horizon_days, experiment.answer_days
    start, end, table = prepared.start, prepared.end, prepared.table
    lag = 2 * answer_days
    returns = future_returns(visible, experiment, table, start=start, end=end, answer_end=end)
    candidate = measure_table(
        visible, table, horizon_days=horizon, settings=settings, start=start, end=end, returns=returns,
        null_scale=estimate_null_scale(table, returns, lag=lag, count=null_scale_count),
    )  # fmt: skip
    baselines = {
        name: measure_table(visible, item, horizon_days=horizon, settings=settings, start=start, end=end)
        for name, item in prepared.baselines.items()
    }
    counts = {name: stock_counts(item, start=start, end=end) for name, item in prepared.baselines.items()}
    delisting = check_delistings(
        visible, candidate.backtest, table=table, returns=returns, answer_days=answer_days, start=start, end=end
    )
    stress = None
    if prepared.stress_table is not None and prepared.stress_answer_end is not None:
        stress_table = prepared.stress_table
        stress_days = sorted(day for day in stress_table.days if STRESS_PERIOD[0] <= day <= STRESS_PERIOD[1])
        stress_returns = future_returns(
            visible, experiment, stress_table, start=stress_days[0], end=stress_days[-1],
            answer_end=prepared.stress_answer_end,
        )  # fmt: skip
        stress = measure_table(
            visible, stress_table, horizon_days=horizon, settings=settings, start=stress_days[0],
            end=stress_days[-1], returns=stress_returns,
            null_scale=estimate_null_scale(stress_table, stress_returns, lag=lag, count=null_scale_count),
        )  # fmt: skip
    measured_incumbent = None
    incumbent_answer_days = None
    if prepared.incumbent is not None and prepared.incumbent_table is not None:
        other, other_table = prepared.incumbent.experiment, prepared.incumbent_table
        incumbent_answer_days = other.answer_days
        other_returns = future_returns(visible, other, other_table, start=start, end=end, answer_end=end)
        measured_incumbent = measure_table(
            visible, other_table, horizon_days=other.horizon_days, settings=settings, start=start,
            end=end, returns=other_returns,
            null_scale=estimate_null_scale(other_table, other_returns, lag=2 * other.answer_days, count=null_scale_count),
        )  # fmt: skip
    return {
        "candidate": candidate,
        "baselines": baselines,
        "baseline_counts": counts,
        "delisting": delisting,
        "stress": stress,
        "incumbent": measured_incumbent,
        "incumbent_answer_days": incumbent_answer_days,
        "coverage": prepared.coverage,
    }


def feature_columns(experiment: Experiment) -> list[str]:
    """실험의 통계량의 열 이름(이름순). 식은 식마다 formula_<해시>라 확인 구간을 본 알파를 식마다 가린다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    columns = set()
    for choice in experiment.features:
        part = find_part(PartKind.FEATURE, choice.name)
        if not isinstance(part, Feature):
            raise TypeError(f"{choice.name} is not a feature")
        columns.add(part.column(choice.params))
    return sorted(columns)


def _first_measured_day(
    days: Sequence[date],
    inside: Sequence[date],
    groups: Sequence[tuple[Sequence[PredictionTable], int]],
    settings: ResearchSettings,
    min_stocks: int,
) -> tuple[date, list[list[date]]]:
    """모든 표가 값을 가진 첫날과, 묶음(표들, 예측 기간)마다 그날부터 매매할 몫의 고르는 날을 앞에 더한 잴 날.

    값을 가진다는 것은 그날 min_stocks종목 이상을 가진 것이다. 고르는 날은 묶음마다 자기 예측 기간으로 짜고,
    확인 구간 안이고 그 묶음의 모든 표가 값을 가져야 한다. 자료와 창만으로 정해진다.
    """
    schedules = [make_schedule(horizon_days, settings) for _, horizon_days in groups]
    first_inside = days.index(inside[0])

    def valued(tables: Sequence[PredictionTable], day: date) -> bool:
        return all(len(item.days.get(day) or ()) >= min_stocks for item in tables)

    for offset, day in enumerate(inside):
        if not all(valued(tables, day) for tables, _ in groups):
            continue
        position = first_inside + offset
        found: list[list[date]] = []
        for (tables, _), schedule in zip(groups, schedules, strict=True):
            try:
                choices = schedule.choice_days(days[:position])
            except ValueError:
                break
            if not all(choice >= inside[0] and valued(tables, choice) for choice in choices):
                break
            found.append([*choices, *inside[offset:]])
        if len(found) == len(groups):
            return day, found
    raise ConfirmationDataError(
        f"the candidate, the five references and the incumbent never all have {min_stocks} stocks from 2016 to 2019"
    )


def measured_coverage(
    inside: Sequence[date], start: date, tables: Mapping[str, PredictionTable], criteria: AcceptanceCriteria
) -> dict[str, object]:
    """첫날부터 2019년 마지막 거래일까지의 잰 구간이 9.3의 ⑥을 채우는지 보고 장부에 적을 값을 낸다.

    못 채우면 ConfirmationDataError(장부에 적기 전)다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    measured = [day for day in inside if day >= start]
    minimum = criteria.min_value_stocks

    def valued(table: PredictionTable, day: date) -> bool:
        return len(table.days.get(day) or ()) >= minimum

    shares = {name: sum(valued(table, day) for day in measured) / len(measured) for name, table in tables.items()}
    years = {year: 0 for year in range(CONFIRMATION_PERIOD[0].year, CONFIRMATION_PERIOD[1].year + 1)}
    # 문턱은 모든 표가 함께 값을 가진 날로 본다(9.3의 ⑥). 표마다의 몫은 어느 표가 비었는지 보이는 값이다.
    joint = [day for day in measured if all(valued(table, day) for table in tables.values())]
    for day in joint:
        years[day.year] += 1
    joint_share = len(joint) / len(measured)
    problems = []
    if len(joint) < criteria.min_confirmation_days:
        problems.append(
            f"{len(joint)} trading days from {start} with values in every table are fewer than "
            f"{criteria.min_confirmation_days}"
        )
    if joint_share < criteria.value_day_share:
        lowest = ", ".join(f"{name} {share:.1%}" for name, share in sorted(shares.items(), key=lambda item: item[1])[:3])
        problems.append(
            f"every table has {minimum} stocks together on {joint_share:.1%} of the days, fewer than "
            f"{criteria.value_day_share:.0%} (lowest alone: {lowest})"
        )
    empty = [year for year in CONFIRMATION_REQUIRED_YEARS if not years[year]]
    if empty:
        problems.append(f"no measured day in {empty}")
    if problems:
        raise ConfirmationDataError("the measured period is too short: " + "; ".join(problems))
    return {
        "start": start.isoformat(),
        "end": measured[-1].isoformat(),
        "day_count": len(measured),
        "joint_value_day_count": len(joint),
        "joint_value_day_share": joint_share,
        "value_day_share": shares,
        "years": {str(year): count for year, count in years.items()},
        "missing_years": [year for year, count in years.items() if not count],
    }


def stock_counts(table: PredictionTable, *, start: date, end: date) -> list[list[object]]:
    """표의 start~end에서 날마다 값을 매긴 종목 수를, 수가 바뀐 날만 [날, 수]로 적은 것(첫날 포함).

    늘 같은 순위의 종목 수가 폐지로만 줄었는지 장부에서 볼 수 있게 한다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    found: list[list[object]] = []
    for day in sorted(table.days):
        if start <= day <= end:
            count = len(table.days[day])
            if not found or found[-1][1] != count:
                found.append([day.isoformat(), count])
    return found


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
        and _years_pass(values["yearly_t"], criteria)
    )


def _years_pass(yearly_t: Mapping[int, float], criteria: AcceptanceCriteria) -> bool:
    """해마다의 t가 모두 문턱 위이고, 2017~2019년이 모두 있다. 없는 해를 지난 것으로 치지 않는다."""
    return set(CONFIRMATION_REQUIRED_YEARS) <= set(yearly_t) and all(
        value > criteria.year_t_floor for value in yearly_t.values()
    )


def _adjusted_mean(measure: GateMeasure) -> dict[date, float]:
    mean = {day: statistics.fmean(seed[day] for seed in measure.seed_returns) for day in measure.benchmark}
    return market_adjusted(mean, measure.benchmark)


def _returns_saved(path: Path, measure: GateMeasure) -> bool:
    """수익 파일을 쓴다. 쓰지 못하면(쓸 수 없음, 적을 수 없는 값) 거짓이다. 이미 잰 것은 되돌릴 수 없어 멈추지 않는다."""
    try:
        write_returns(path, measure)
    except (OSError, ValueError):
        return False
    return True


def _covers(sample: tuple[date, date]) -> bool:
    start, end = sample
    return start <= CONFIRMATION_PERIOD[1] and end >= CONFIRMATION_PERIOD[0]


class _ProcessFailure(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


class _ProcessSession:
    """새 프로세스에서 준비하고, 부른 쪽이 장부에 적은 뒤에 재라고 하면 잰다.

    준비가 실패하거나 준비를 마치기 전에 죽으면 ValueError라 세지 않는다.
    """

    def __init__(self, load_data: Callable[[], DailyMarketData], arguments: tuple) -> None:
        context = multiprocessing.get_context("spawn")
        self._connection, child = context.Pipe(duplex=True)
        self._process = context.Process(target=_confirm_in_process, args=(child, load_data, *arguments))
        try:
            self._process.start()
            child.close()
            try:
                kind, value = self._connection.recv()
            except EOFError:
                self._process.join()
                raise ValueError(
                    f"the confirmation process ended while preparing, exit code {self._process.exitcode}; "
                    "nothing was recorded"
                ) from None
        except BaseException:
            self.stop()
            raise
        if kind != "ready":
            self.stop()
            raise ValueError(f"the confirmation cannot run, nothing was recorded: {value}")

    def measure(self, null_scale_count: int) -> dict[str, object]:
        try:
            self._connection.send(("go", null_scale_count))
            try:
                kind, value = self._connection.recv()
            except EOFError:
                self._process.join()
                raise _ProcessFailure(
                    f"the confirmation process ended without a result, exit code {self._process.exitcode}"
                ) from None
            self._process.join()
        except KeyboardInterrupt:
            self._process.terminate()
            raise
        finally:
            self._connection.close()
        if kind != "result":
            raise _ProcessFailure(value)
        return value

    def stop(self) -> None:
        """재지 않고 끝낸다."""
        if self._process.is_alive():
            self._process.terminate()
        self._process.join()
        self._connection.close()


def _confirm_in_process(
    connection: Connection, load_data: Callable[[], DailyMarketData], *arguments: object
) -> None:
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        prepared = prepare_confirmation(load_data(), *arguments)
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        connection.send(("refused", _describe(error)))
        return
    connection.send(("ready", None))
    try:
        command, null_scale_count = connection.recv()
    except EOFError:
        return
    if command != "go":
        return
    try:
        message: tuple[str, object] = ("result", measure_confirmation(prepared, null_scale_count))
    except BaseException as error:  # noqa: BLE001 - 모델이 만든 예외도 글로만 보낸다
        message = ("error", _describe(error))
    connection.send(message)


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
