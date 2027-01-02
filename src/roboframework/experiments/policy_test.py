"""두 구간 시험과 운용할 정책: GRPO 운용 정책 하나를 2020년(앞)과 홀드아웃(뒤)에서 따로 시험하고,
두 시험을 통과한 설정 그대로 모든 구간으로 다시 배운다.

@doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
"""

import hashlib
import json
import os
import statistics
from bisect import bisect_left
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    EARLY_TEST_START,
    AccountLine,
    AllocationResult,
    DailyMarketData,
    FillModel,
    ForwardPredictions,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutSplit,
    PastMarketData,
    PolicyPeriods,
    PortfolioSpec,
    PredictionTable,
    ResearchSettings,
    TrainingRound,
    best_round,
    period_performance,
    plan_policy_periods,
    predict_forward,
    require_learned_before,
    require_walk_forward,
    run_allocation,
    run_benchmark,
    should_stop,
    split_holdout,
    train_allocation,
)
from roboframework.backtest.predictions import refuse_tool_columns
from roboframework.market import Market, require_aware
from roboframework.models import (
    AllocationPolicy,
    AllocationRule,
    EqualWeightRule,
    GrpoRule,
    experiment_from_json,
)
from roboframework.storage.files import StorageError, write_atomically

from .allocation import AllocationSetting, _metrics_since, is_research_allocation_document
from .deploy_steps import (
    BROKEN_FILE,
    PROGRESS_FILE,
    RETRAIN_DAYS,
    SEEDS_FOLDER,
    DeployPlan,
    EndingData,
    StepFailed,
    code_mark,
    data_mark,
    deploy_progress,
    finish_progress,
    first_prediction,
    keep_predictions,
    kept_rounds,
    open_progress,
    read_kept_predictions,
    require_same_data,
    run_in_processes,
)
from .grpo import LATEST_FOLDER, TrainingPaused, _read_policy, _resume, _save, _Window, read_rounds
from .journal import ExperimentJournal

# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
TEST_FILE = "policy_test.json"
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
DEPLOY_FILE = "deploy.json"
# 홀드아웃 장부에서 정책 시험의 기록을 알아보는 이름.
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
POLICY_MODEL_NAME = "allocation-policy"
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
LOOKS_FILE = "early_looks.jsonl"
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
EARLY_ONLY_FILE = "early_only.json"
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
CASH_AMOUNTS = (Decimal(10_000_000), Decimal(100_000_000))
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
DEFAULT_SEED_COUNT = 3
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
DIVERGENCE_DAYS = 60
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
UNTOUCHED_NOTE = "not an untouched test: the alphas and the prediction model were chosen on periods that include 2020"
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
PAST_NOTE = "the past results of this policy are scores on problems already seen, not its performance"
_FILL_KIND = "triangular"
_TEST_FORMAT = "roboframework.policy-test"
_DEPLOY_FORMAT = "roboframework.deploy-policy"
_FORMAT_VERSION = 1
_POLICY_FOLDER = "policy"
_ROUNDS_FILE = "rounds.jsonl"
_SURVIVORS_MESSAGE = (
    "the data before 2020 has only the survivors (delisted stocks are missing), so the test "
    "cannot pass; fill the delisted stocks and test again, or run only the early test "
    "(--early-only); the holdout was not used"
)


class PolicyMismatch(ValueError):
    """운용할 정책을 만들 설정이 통과한 두 구간 시험의 설정과 다르거나, 시험이 통과하지 않았다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """


class EarlyTestUnavailable(ValueError):
    """앞 시험을 할 수 없거나 살아남은 종목뿐인 자료라 시험이 통과할 수 없다. 배우거나 장부에 적기 전에 낸다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """


@dataclass(frozen=True, slots=True)
class TrainedPolicy:
    """배운 정책 하나: 바퀴들, 정책 파일, 결정을 내는 규칙.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    rounds: tuple[TrainingRound, ...]
    files: Mapping[str, bytes]
    rule: AllocationRule


type Train = Callable[..., TrainedPolicy]
type MakeSpecs = Callable[[PredictionTable, Mapping[date, date]], list[PortfolioSpec]]


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyTestRequest:
    """두 구간 시험의 요청: GRPO 운용 설정과 씨앗의 수.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    setting: AllocationSetting
    seed_count: int = DEFAULT_SEED_COUNT

    def __post_init__(self) -> None:
        if not isinstance(self.setting, AllocationSetting):
            raise TypeError(
                f"setting must be AllocationSetting, got {type(self.setting).__name__}"
            )
        if self.setting.rule != "grpo":
            raise ValueError(
                f"the two-period test needs a grpo setting, got {self.setting.rule!r}"
            )
        if (
            isinstance(self.seed_count, bool)
            or not isinstance(self.seed_count, int)
            or self.seed_count < 1
        ):
            raise ValueError(
                f"seed_count must be a positive integer, got {self.seed_count!r}"
            )

    @property
    def seeds(self) -> tuple[int, ...]:
        """배울 씨앗들: 설정의 씨앗(null이면 0)부터 seed_count개."""
        first = 0 if self.setting.seed is None else self.setting.seed
        return tuple(range(first, first + self.seed_count))

    def id(self, experiment_id: str, settings_id: str) -> str:
        """설정, 씨앗들, 예측을 낸 실험, 연구 설정으로 정한 시험의 ID."""
        text = json.dumps(
            {
                "format": _TEST_FORMAT, "format_version": _FORMAT_VERSION, "setting": self.setting.id,
                "seeds": list(self.seeds), "experiment_id": experiment_id, "settings_id": settings_id,
            },
            sort_keys=True,
        )  # fmt: skip
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def policy_fills(research: ResearchSettings) -> tuple[FillModel, ...]:
    """시험의 체결: 삼각 분포, 씨앗 0부터 연구 설정의 fill_seeds개.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    return tuple(
        FillModel(kind=_FILL_KIND, seed=seed) for seed in range(research.fill_seeds)
    )


def train_policy(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    start: date,
    end: date,
    validation: tuple[date, date] | None,
    rounds: int,
    seed: int,
    setting: AllocationSetting,
    research: ResearchSettings,
    benchmark: Mapping[date, float],
    folder: Path | None = None,
    stop_at: datetime | None = None,
) -> TrainedPolicy:
    """GRPO 정책 하나를 train_allocation으로 배운다. 검증하면 최선 바퀴의, 아니면 마지막 바퀴의 정책을 낸다.

    folder를 주면 바퀴마다 그 폴더에 상태를 남기고 마친 바퀴의 다음부터 잇는다. 다음 바퀴가 stop_at 안에 끝나지 않을
    것 같으면 그 앞에서 TrainingPaused를 낸다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    counts = setting.training_counts()
    settings = setting.grpo_settings()
    history: tuple[TrainingRound, ...] = ()
    if folder is None:
        policy = AllocationPolicy(settings, seed=seed)
    else:
        folder.mkdir(parents=True, exist_ok=True)
        policy, history = _resume_exactly(folder, settings, seed)
    kept: dict[str, Mapping[str, bytes]] = {}
    saved = list(history)
    window = _Window(stop_at)

    def before_next() -> None:
        if len(saved) < rounds and (validation is None or not should_stop(saved, counts["patience"])):
            window.before_round()

    def keep(found: TrainingRound, trained: AllocationPolicy) -> None:
        if found.is_best:
            kept["files"] = trained.to_files()
        if folder is not None:
            saved.append(found)
            _save(folder, saved, trained, is_best=found.is_best)
            window.trained(saved)
            before_next()

    window.trained(saved, is_new=False)
    before_next()

    found = train_allocation(
        data=data,
        portfolios=portfolios,
        policy=policy,
        start=start,
        end=end,
        validation_start=None if validation is None else validation[0],
        validation_end=None if validation is None else validation[1],
        rounds=rounds,
        seed=seed,
        episode_days=counts["episode_days"],
        validation_starts=counts["validation_starts"],
        patience=counts["patience"],
        history=history,
        on_round=keep,
        fill=policy_fills(research)[0],
        initial_cash=research.initial_cash,
        cost_model=research.cost_model,
        costs=research.trade_costs,
        skip_threshold=research.skip_threshold,
        annualization=research.annualization,
        rebalance_days=setting.rebalance_days,
        settings_days=setting.settings_days,
        risk_aversion=setting.risk_aversion,
        benchmark=benchmark,
        **setting.long_reward(),
    )
    # 이은 바퀴에 최선이 없으면(다 배운 것을 다시 부를 때도) 앞에서 남긴 최선의 정책이다.
    files = kept["files"] if folder is None or "files" in kept else _read_policy(folder / _POLICY_FOLDER, settings).to_files()
    return TrainedPolicy(
        rounds=found, files=files, rule=GrpoRule(AllocationPolicy.from_files(files))
    )


def _resume_exactly(
    folder: Path, settings: Any, seed: int
) -> tuple[AllocationPolicy, tuple[TrainingRound, ...]]:
    """마친 바퀴의 다음부터 이을 정책(Adam의 상태까지)과 바퀴들. 끊지 않은 것과 같게 이을 수 없으면 ValueError."""
    try:
        # 첫 상태를 쓰다가 죽으면 임시 파일(점으로 시작)만 남는다. 그때는 아직 배운 것이 없다.
        started = bool(read_rounds(folder)) or any(
            not path.name.startswith(".") for name in (LATEST_FOLDER, _POLICY_FOLDER) for path in (folder / name).glob("*")
        )
        policy, history, restarted_at = _resume(folder, settings, seed)
        # 상태가 없거나 바퀴와 맞지 않으면 _resume은 Adam이나 배우기를 새로 시작한다.
        problem = None
        if restarted_at is not None or bool(history) != started:
            problem = "its training state is missing or of another round"
        if problem is None and history and history[-1].is_best:
            files = policy.to_files()
            is_same = all((folder / _POLICY_FOLDER / name).read_bytes() == content for name, content in files.items())
            problem = None if is_same else "its policy is not the one of the last round"
    except BROKEN_FILE as error:
        raise ValueError(f"the learning in {folder} cannot be continued: {error}") from error
    if problem is not None:
        raise ValueError(f"the learning in {folder} cannot be continued: {problem}; clear it to learn again")
    return policy, history


def run_policy_test(
    *,
    data: DailyMarketData,
    periods: PolicyPeriods,
    split: HoldoutSplit,
    early_predictions: ForwardPredictions | None,
    predictions: ForwardPredictions,
    answer_days: int,
    request: PolicyTestRequest,
    research: ResearchSettings,
    make_specs: MakeSpecs,
    benchmark: Mapping[date, float],
    folder: str | Path,
    ledger: HoldoutLedger,
    test_id: str,
    selection_trials: int,
    early_data: Mapping[str, Any] | None,
    horizon_days: int,
    early_only: bool = False,
    train: Train = train_policy,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """씨앗마다 정책을 배우고 앞 시험과 뒤 시험을 따로 굴려 결과를 쓰고 낸다. 이미 끝난 시험이면 그 결과를 낸다.

    early_only이면 장부를 쓰지 않고 앞 시험만 굴린다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    now = clock or (lambda: datetime.now(UTC))
    place = Path(folder)
    result_file = place / (EARLY_ONLY_FILE if early_only else TEST_FILE)
    if result_file.exists():
        return json.loads(result_file.read_text(encoding="utf-8"))
    require_early_test(periods, early_data, early_only)
    trading = list(data.trading_days())
    # 학습과 뒤 시험에 넣는 예측은 날마다 그날 앞의 자료로만 배운 것이어야 한다. 첫 결정이 앞의 고르는 날의
    # 예측을 쓰므로 굴리기의 첫날보다 horizon_days거래일 앞(앞당긴 예측일)부터 본다.
    last_used = periods.validation[1] if early_only else periods.late_test[1]
    early_span, later_span = prediction_spans(trading, periods, horizon_days, last_used)
    later_days = [day for day in trading if later_span[0] <= day <= later_span[1]]
    require_walk_forward(predictions.model_days, trading, answer_days, later_days)
    if periods.early_test is not None:
        if early_predictions is None:
            raise ValueError("the early test needs predictions for 2020")
        assert early_span is not None and periods.early_cutoff is not None
        early_days = [day for day in trading if early_span[0] <= day <= early_span[1]]
        require_learned_before(
            early_predictions.model_days, early_days, periods.early_cutoff
        )
        require_walk_forward(
            early_predictions.model_days, trading, answer_days, early_days
        )
    setting = request.setting
    attempt = _holdout_attempt(test_id, setting, split, now())
    # 오래 배우기 전에 장부가 받을지 본다(이미 쓴 시험이거나 분기의 상한이면 여기서 멈춘다).
    if not early_only:
        ledger.require_open(attempt)
    rounds_limit = setting.training_counts()["rounds"]
    seen = PastMarketData(data, periods.validation[1])
    training_specs = make_specs(
        _until(predictions.predictions, periods.validation[1]), predictions.model_days
    )
    trained: dict[int, TrainedPolicy] = {}
    for seed in request.seeds:
        found = train(
            data=seen, portfolios=training_specs, start=periods.training[0], end=periods.training[1],
            validation=periods.validation, rounds=rounds_limit, seed=seed, setting=setting, research=research,
            benchmark=benchmark,
        )  # fmt: skip
        _save_policy(place / SEEDS_FOLDER / str(seed), found)
        trained[seed] = found
    best = {seed: _best_number(found.rounds) for seed, found in trained.items()}
    rules = {seed: found.rule for seed, found in trained.items()}
    common = {
        "research": research,
        "setting": setting,
        "benchmark": benchmark,
        "rules": rules,
    }
    def early_test() -> dict[str, Any]:
        assert early_predictions is not None and periods.early_run is not None
        assert periods.early_test is not None
        looks = _add_look(place.parent / LOOKS_FILE, test_id, now())
        found = _test_period(
            data=PastMarketData(data, periods.early_run[1]), run=periods.early_run, test=periods.early_test,
            specs=make_specs(early_predictions.predictions, early_predictions.model_days), **common,
        )  # fmt: skip
        return found | {"untouched": False, "note": UNTOUCHED_NOTE, "looks": looks, "selection_trials": selection_trials}

    head = {
        "format": _TEST_FORMAT,
        "format_version": _FORMAT_VERSION,
        "id": test_id,
        "setting": setting.to_document(),
        "setting_id": setting.id,
        "seeds": list(request.seeds),
        "seed_count": request.seed_count,
        "settings_id": research.id,
        "periods": periods.to_document(),
        "rounds": {
            "limit": rounds_limit,
            "best": {str(seed): number for seed, number in best.items()},
            "chosen": statistics.median_low(best.values()),
        },  # fmt: skip
        "fills": {
            "kind": _FILL_KIND,
            "seeds": [fill.seed for fill in policy_fills(research)],
        },
        "cash_amounts": [str(cash) for cash in CASH_AMOUNTS],
        "early_data": None if early_data is None else dict(early_data),
    }
    if early_only:
        document = head | {
            "early_only": True,
            "early": early_test(),
            "passed": None,
            "why": "only the early test was run; the holdout was not used",
            "finished_at": require_aware(now(), "clock").isoformat(),
        }
        _write(result_file, document)
        return document
    # 2020년이나 홀드아웃을 굴리기 전에 장부에 먼저 적는다. 그 뒤로 실패해도 한 번으로 센다.
    ledger.begin(attempt)
    try:
        early = early_test()
        late, metrics = _test_period(
            data=PastMarketData(data, periods.late_run[1]), run=periods.late_run, test=periods.late_test,
            specs=make_specs(predictions.predictions, predictions.model_days), with_metrics=True, **common,
        )  # fmt: skip
    except BaseException as error:
        ledger.finish(_with_error(attempt, error))
        raise
    ledger.finish(_finished(attempt, passed=bool(late["passed"]), metrics=metrics))
    late["holdout_attempt_count"] = ledger.count()
    passed = early.get("passed") is True and late["passed"] is True
    document = head | {
        "early": early,
        "late": late,
        "passed": passed,
        "why": None if passed else _why_not(early, late),
        "finished_at": require_aware(now(), "clock").isoformat(),
    }
    _write(place / TEST_FILE, document)
    return document


def require_early_test(
    periods: PolicyPeriods, early_data: Mapping[str, Any] | None, early_only: bool
) -> None:
    """앞 시험을 할 수 없거나, 살아남은 종목뿐인 자료로 홀드아웃까지 시험하려 하면 EarlyTestUnavailable.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    if periods.early_test is None:
        raise EarlyTestUnavailable(
            f"the early test cannot be run ({periods.early_reason}); a test without it cannot pass, "
            "so nothing was trained and the holdout was not used"
        )
    if early_data is None:
        raise ValueError("the early test needs the mark of the data before 2020 (EarlyData)")
    if early_data.get("survivors_only") and not early_only:
        raise EarlyTestUnavailable(_SURVIVORS_MESSAGE)


def build_deploy_policy(
    *,
    data: DailyMarketData,
    test_folder: str | Path,
    request: PolicyTestRequest,
    rounds: int,
    predictions: ForwardPredictions,
    answer_days: int,
    horizon_days: int,
    research: ResearchSettings,
    make_specs: MakeSpecs,
    benchmark: Mapping[date, float],
    folder: str | Path,
    train: Train = train_policy,
    clock: Callable[[], datetime] | None = None,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """통과한 두 구간 시험의 설정 그대로, 2020년부터 마지막 날까지의 모든 구간으로 씨앗마다 다시 배운다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    return _build_deploy_policy(
        trading=list(data.trading_days()), learner=_Learner(data=data), test_folder=test_folder, request=request,
        rounds=rounds, predictions=predictions, answer_days=answer_days, horizon_days=horizon_days, research=research,
        make_specs=make_specs, benchmark=benchmark, folder=folder, train=train, clock=clock, source=source,
    )  # fmt: skip


def _build_deploy_policy(
    *,
    trading: list[date],
    learner: "_Learner | _ApartLearner",
    test_folder: str | Path,
    request: PolicyTestRequest,
    rounds: int,
    predictions: ForwardPredictions,
    answer_days: int,
    horizon_days: int,
    research: ResearchSettings,
    make_specs: MakeSpecs,
    benchmark: Mapping[date, float],
    folder: str | Path,
    train: Train,
    clock: Callable[[], datetime] | None,
    source: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """build_deploy_policy의 몸통. 씨앗마다 배우고 갈리는 정도를 재는 곳(이 프로세스나 새 프로세스)은 learner가 정한다."""
    now = clock or (lambda: datetime.now(UTC))
    test = _passed_test(test_folder, request, rounds, research)
    # 첫 결정이 앞의 고르는 날의 예측을 쓰므로, 예측의 첫날에서 horizon_days거래일 뒤부터 굴린다.
    predicted = bisect_left(trading, min(predictions.model_days))
    if predicted + horizon_days >= len(trading):
        raise ValueError(f"no trading day to learn from {horizon_days} days after the first prediction")
    first = max(EARLY_TEST_START, trading[predicted + horizon_days])
    days = [day for day in trading if day >= first]
    if len(days) < 2:
        raise ValueError(f"no trading days to learn from {first}")
    # 모든 구간이라도 날마다 그날 앞의 자료로만 배운 예측이어야 한다. 앞당긴 예측일(첫날 앞 horizon_days거래일)도 본다.
    lead = max(0, bisect_left(trading, first) - horizon_days)
    require_walk_forward(predictions.model_days, trading, answer_days, trading[lead:])
    place = Path(folder)
    divergence = learner.learn(
        _Learning(
            place=place, seeds=request.seeds, days=days, rounds=rounds, predictions=predictions, make_specs=make_specs,
            setting=request.setting, research=research, benchmark=dict(benchmark), train=train,
        )
    )  # fmt: skip
    chosen = request.seeds[0]
    document = {
        "format": _DEPLOY_FORMAT,
        "format_version": _FORMAT_VERSION,
        "based_on": {
            "test_id": test["id"],
            "test_folder": str(Path(test_folder)),
            "early_passed": test["early"]["passed"],
            "late_passed": test["late"]["passed"],
            "holdout_attempt_count": test["late"].get("holdout_attempt_count"),
            "early_data": test["early_data"],
        },  # fmt: skip
        "setting": request.setting.to_document(),
        "setting_id": request.setting.id,
        "seeds": list(request.seeds),
        "rounds": rounds,
        "training": {"start": days[0].isoformat(), "end": days[-1].isoformat()},
        "policy": f"{SEEDS_FOLDER}/{chosen}/{_POLICY_FOLDER}",
        "performance": None,
        "note": PAST_NOTE,
        "divergence": divergence,
        "finished_at": require_aware(now(), "clock").isoformat(),
    }
    if source is not None:
        document["source"] = dict(source)
    _write(place / DEPLOY_FILE, document)
    return document


def _passed_test(
    test_folder: str | Path, request: PolicyTestRequest, rounds: int, research: ResearchSettings
) -> dict[str, Any]:
    """통과한 두 구간 시험의 기록. 없거나 통과하지 않았거나 설정이 다르면 PolicyMismatch."""
    path = Path(test_folder) / TEST_FILE
    if not path.exists():
        raise PolicyMismatch(f"no two-period test in {test_folder}")
    test = json.loads(path.read_text(encoding="utf-8"))
    problems = _mismatches(test, request, rounds, research)
    if problems:
        raise PolicyMismatch("the deployed policy is not built: " + "; ".join(problems))
    return test


@dataclass(frozen=True, slots=True, kw_only=True)
class _Learning:
    """운용할 정책의 학습 하나: 씨앗들, 기간, 예측과 설정. 새 프로세스로 넘길 수 있다."""

    place: Path
    seeds: tuple[int, ...]
    days: list[date]
    rounds: int
    predictions: ForwardPredictions
    make_specs: MakeSpecs
    setting: AllocationSetting
    research: ResearchSettings
    benchmark: Mapping[date, float]
    train: Train

    def folder(self, seed: int) -> Path:
        return self.place / SEEDS_FOLDER / str(seed)

    def specs(self) -> list[PortfolioSpec]:
        return self.make_specs(self.predictions.predictions, self.predictions.model_days)

    def run(
        self, data: DailyMarketData, specs: list[PortfolioSpec], seed: int, keep: bool, stop_at: datetime | None
    ) -> TrainedPolicy:
        """씨앗 하나를 배워 저장한다. keep이면 바퀴마다 남기고 앞서 멈춘 바퀴의 다음부터 잇는다."""
        kept = {"folder": self.folder(seed), "stop_at": stop_at} if keep else {}
        found = self.train(
            data=PastMarketData(data, self.days[-1]), portfolios=specs, start=self.days[0], end=self.days[-1],
            validation=None, rounds=self.rounds, seed=seed, setting=self.setting, research=self.research,
            benchmark=self.benchmark, **kept,
        )  # fmt: skip
        _save_policy(self.folder(seed), found)
        return found

    def measure(
        self, data: DailyMarketData, specs: list[PortfolioSpec], rules: Mapping[int, AllocationRule]
    ) -> dict[str, Any]:
        return _divergence(
            PastMarketData(data, self.days[-1]), self.days, specs, rules, self.research, self.setting, self.benchmark
        )

    def done_rounds(self) -> dict[int, tuple[TrainingRound, ...]]:
        return {seed: kept_rounds(self.folder(seed)) for seed in self.seeds}

    def require_time_to_measure(self, before: Mapping[int, tuple[TrainingRound, ...]], stop_at: datetime | None) -> None:
        """갈리는 정도를 잴 시간이 없으면 TrainingPaused. 이번에 배운 바퀴가 없으면 첫 걸음이라 시각만 본다."""
        after = self.done_rounds()
        window = _Window(stop_at)
        window.trained(after[self.seeds[-1]], is_new=after != before)
        window.before_test()


@dataclass(frozen=True, slots=True, kw_only=True)
class _Learner:
    """씨앗을 이 프로세스에서 차례로 배운다."""

    data: DailyMarketData
    keep: bool = False
    stop_at: datetime | None = None

    def learn(self, learning: _Learning) -> dict[str, Any]:
        specs = learning.specs()
        before = learning.done_rounds() if self.keep else {}
        rules = {
            seed: learning.run(self.data, specs, seed, self.keep, self.stop_at).rule for seed in learning.seeds
        }
        if self.keep:
            learning.require_time_to_measure(before, self.stop_at)
        return learning.measure(self.data, specs, rules)


@dataclass(frozen=True, slots=True, kw_only=True)
class _ApartLearner:
    """씨앗마다 새 프로세스에서, 많아야 limit개를 함께 배운다. 부르는 쪽은 시세를 들지 않는다."""

    load_data: Callable[[], DailyMarketData]
    limit: int
    keep: bool = False
    stop_at: datetime | None = None

    def learn(self, learning: _Learning) -> dict[str, Any]:
        before = learning.done_rounds() if self.keep else {}
        # 이미 다 배운 씨앗은 시세를 다시 읽지 않는다.
        left = [seed for seed in learning.seeds if len(before.get(seed, ())) < learning.rounds]
        paused = run_in_processes(
            [partial(_learn_apart, self.load_data, learning, seed, self.keep, self.stop_at) for seed in left],
            self.limit, name="training",
        )  # fmt: skip
        messages = [item for item in paused if item is not None]
        if messages:
            raise TrainingPaused(messages[0])
        if self.keep:
            learning.require_time_to_measure(before, self.stop_at)
        return _in_process(partial(_measure_apart, self.load_data, learning, self.keep), "measuring")


def _learn_apart(
    load_data: Callable[[], DailyMarketData], learning: _Learning, seed: int, keep: bool, stop_at: datetime | None
) -> str | None:
    """새 프로세스에서 씨앗 하나를 배운다. 멈췄으면 그 까닭을, 다 배웠으면 None을 낸다(정책은 폴더에 있다)."""
    try:
        learning.run(load_data(), learning.specs(), seed, keep, stop_at)
    except TrainingPaused as paused:
        return str(paused)
    return None


def _measure_apart(load_data: Callable[[], DailyMarketData], learning: _Learning, keep: bool) -> dict[str, Any]:
    settings = learning.setting.grpo_settings()
    if keep:
        # 이번에 배우지 않은 씨앗도 기록과 정책이 맞는지 본다.
        for seed in learning.seeds:
            _resume_exactly(learning.folder(seed), settings, seed)
    rules: dict[int, AllocationRule] = {
        seed: GrpoRule(_read_policy(learning.folder(seed) / _POLICY_FOLDER, settings)) for seed in learning.seeds
    }
    return learning.measure(load_data(), learning.specs(), rules)


def make_policy_predictions(
    *,
    data: DailyMarketData,
    experiment: Any,
    periods: PolicyPeriods,
    last: date | None = None,
    models_dir: str | Path | None = None,
) -> tuple[ForwardPredictions | None, ForwardPredictions]:
    """앞 시험은 2019년까지 배운 모델 하나로, 학습과 뒤 시험(또는 last까지)은 20거래일마다 다시 배운 모델로 예측한다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    trading = list(data.trading_days())
    early_span, later_span = prediction_spans(trading, periods, experiment.horizon_days, last)
    early = None
    if early_span is not None:
        count = sum(1 for day in trading if early_span[0] <= day <= early_span[1])
        early = predict_forward(
            data=data, experiment=experiment, first=early_span[0], last=early_span[1], retrain_days=count,
            models_dir=models_dir,
        )  # fmt: skip
    later = predict_forward(
        data=data, experiment=experiment, first=later_span[0], last=later_span[1], retrain_days=RETRAIN_DAYS,
        models_dir=models_dir,
    )  # fmt: skip
    return early, later


def prediction_spans(
    trading: Sequence[date], periods: PolicyPeriods, horizon_days: int, last: date | None = None
) -> tuple[tuple[date, date] | None, tuple[date, date]]:
    """앞 시험과, 학습과 뒤 시험(또는 last까지)의 예측을 낼 기간. 굴리기의 첫날보다 horizon_days거래일 앞에서 시작한다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    days = list(trading)

    def lead(day: date) -> date:
        return days[max(0, days.index(day) - horizon_days)]

    early = None if periods.early_run is None else (lead(periods.early_run[0]), periods.early_run[1])
    return early, (lead(periods.training[0]), periods.late_test[1] if last is None else last)


def predict_all_periods(
    *, data: DailyMarketData, experiment: Any, models_dir: str | Path | None = None
) -> ForwardPredictions:
    """2020-01-02의 horizon_days거래일 앞(배울 날이 모자라면 처음 가능한 날)부터 마지막 날까지 20거래일마다 다시 배운 모델로 예측한다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    trading = list(data.trading_days())
    return predict_forward(
        data=data, experiment=experiment, first=trading[first_prediction(trading, experiment)], last=trading[-1],
        retrain_days=RETRAIN_DAYS, models_dir=models_dir,
    )  # fmt: skip


def run_policy_command(
    *,
    allocations: ExperimentJournal,
    journal: ExperimentJournal,
    settings: ResearchSettings,
    load_data: Callable[[], DailyMarketData],
    trial: int,
    seed_count: int,
    holdout_dir: str | Path,
    folder: str | Path,
    early_reason: str | None,
    early_data: Mapping[str, Any] | None = None,
    early_only: bool = False,
    models_dir: str | Path | None = None,
    deploy: bool = False,
    rounds: int | None = None,
    plan: DeployPlan = DeployPlan(),
    clock: Callable[[], datetime] | None = None,
    train: Train = train_policy,
    run_in_process: Callable[[Callable[[], Any]], Any] | None = None,
    before_training: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """명령의 몸통: 운용 시도 하나의 예측과 설정으로 두 구간 시험을 하거나(deploy가 거짓) 운용할 정책을 만든다.

    before_training은 배울 일이 있을 때 시세를 읽기 앞에서 부르며, 예외를 내면 아무것도 하지 않고 끝난다. 이미 끝난
    시험을 보여 줄 때는 부르지 않는다. plan은 운용할 정책을 밤에 나눠 배우는 선택이다. 예측은 새 프로세스에서 낸다(예측 모델과 PyTorch를 한 프로세스에 함께 들지 않게).

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    from .runner import (  # runner가 무거워 여기서 가져온다.
        _load_source,
        make_allocation_specs,
    )

    now = clock or (lambda: datetime.now(UTC))
    attempt = allocations.read(trial)
    if is_research_allocation_document(attempt.experiment):
        raise ValueError("a research-only allocation cannot be used for a policy test or deployment")
    if not attempt.is_allocation_trial or attempt.result is None:
        raise ValueError(f"allocation attempt {trial} did not succeed")
    if attempt.settings_id != settings.id:
        raise ValueError(
            f"allocation attempt {trial} was run with other research settings ({attempt.settings_id})"
        )
    request = PolicyTestRequest(
        setting=AllocationSetting.from_document(attempt.experiment["setting"]),
        seed_count=seed_count,
    )
    source = _load_source(
        journal,
        int(attempt.experiment["predictions"]["number"]),
        settings,
        attempt.quarter,
    )
    if source.attempt.members:
        raise ValueError(
            f"attempt {source.attempt.number} combines predictions and cannot be predicted again"
        )
    experiment_text = json.dumps(source.attempt.experiment)
    refuse_tool_columns(experiment_from_json(experiment_text), "for the policy to trade with")
    if not deploy:
        # 시세를 다 읽기 전에 알 수 있는 멈춤을 먼저 본다.
        _require_early_inputs(early_reason, early_data, early_only)
    test_id = request.id(source.attempt.experiment_id, settings.id)
    root = Path(folder)
    done = root / test_id[:12] / (EARLY_ONLY_FILE if early_only else TEST_FILE)
    if before_training is not None and (deploy or not done.exists()):
        before_training()
    in_process = run_in_process or _in_process
    if deploy:
        if rounds is None:
            raise ValueError("deploying needs the number of rounds chosen by the two-period test")
        folder = root / test_id[:12] / "deploy" if plan.output_dir is None else Path(plan.output_dir)
        try:
            return _deploy(
                load_data=load_data, source=source, request=request, rounds=rounds, settings=settings, trial=trial,
                trial_count=journal.count() if plan.trial_count is None else plan.trial_count, folder=folder,
                place=root / test_id[:12], test_id=test_id, plan=plan, models_dir=models_dir, clock=clock, train=train,
                in_process=in_process,
            )  # fmt: skip
        except TrainingPaused as paused:
            return {"paused": str(paused), "progress": deploy_progress(folder)}
    data = load_data()
    trading = list(data.trading_days())
    today = require_aware(now(), "clock").astimezone(Market.KR.timezone).date()
    split = split_holdout(trading, as_of=today, gap_days=settings.gap_days)
    counts = request.setting.training_counts()
    periods = plan_policy_periods(
        trading, split=split, horizon_days=source.horizon_days,
        reward_days=int(request.setting.long_reward()["reward_days"] or 0),
        validation_days=counts["validation_days"], least_training_days=2 * request.setting.rebalance_days,
        early_reason=early_reason,
    )  # fmt: skip
    make_specs = partial(
        _specs, make_allocation_specs, request.setting, source.horizon_days, settings, source.is_calibrated,
        source.attempt.experiment_id, journal.count(), source.answer_days,
    )  # fmt: skip
    # 앞 시험을 할 수 없으면 예측을 내기 전에 멈춘다(장부와 학습 앞).
    require_early_test(periods, early_data, early_only)
    place = root / test_id[:12]
    if done.exists():
        return json.loads(done.read_text(encoding="utf-8"))
    ledger = HoldoutLedger(holdout_dir, limit=settings.holdout_limit)
    if not early_only:
        ledger.require_open(_holdout_attempt(test_id, request.setting, split, now()))
    benchmark = run_benchmark(
        data, _first_run_day(trading, periods), periods.validation[1] if early_only else trading[-1]
    )
    early, later = in_process(
        partial(
            _predict_periods, load_data, experiment_text, periods, models_dir,
            periods.validation[1] if early_only else None,
        )
    )  # fmt: skip
    return run_policy_test(
        data=data, periods=periods, split=split, early_predictions=early, predictions=later,
        answer_days=source.answer_days, request=request, research=settings, make_specs=make_specs,
        benchmark=benchmark, folder=place, ledger=ledger, test_id=test_id, selection_trials=journal.count(),
        early_data=early_data, horizon_days=source.horizon_days, early_only=early_only, train=train, clock=clock,
    )  # fmt: skip


def _deploy(
    *,
    load_data: Callable[[], DailyMarketData],
    source: Any,
    request: PolicyTestRequest,
    rounds: int,
    settings: ResearchSettings,
    trial: int,
    trial_count: int,
    place: Path,
    folder: Path,
    test_id: str,
    plan: DeployPlan,
    models_dir: str | Path | None,
    clock: Callable[[], datetime] | None,
    train: Train,
    in_process: Callable[[Callable[[], Any]], Any],
) -> dict[str, Any]:
    """운용할 정책을 만든다. plan의 멈출 시각이 있거나 멈춘 폴더면 걸음마다 남기고 잇는다."""
    from .runner import make_allocation_specs  # runner가 무거워 여기서 가져온다.

    # 예측이 오래 걸리므로 통과한 시험과 같은 설정인지 시세를 읽기 앞에서 본다.
    _passed_test(place, request, rounds, settings)
    made_from = {
        "allocation_trial": trial,
        "prediction": {"attempt": source.attempt.number, "experiment_id": source.attempt.experiment_id},
        "settings_id": settings.id,
        "trial_count": trial_count,
    }
    keep = plan.stop_at is not None or (folder / PROGRESS_FILE).exists()
    key = made_from | {
        "test_id": test_id, "rounds": rounds, "seeds": list(request.seeds), "code": code_mark(),
        "data_end": None if plan.data_end is None else plan.data_end.isoformat(),
        "device": os.environ.get("ROBOFRAMEWORK_DEVICE"),
    }  # fmt: skip
    finished = open_progress(folder, key, finished_file=DEPLOY_FILE, is_nightly=plan.stop_at is not None)
    if finished is not None:
        return finished
    if keep:
        plan.require_time()
    if plan.data_end is not None:
        load_data = EndingData(load_data, plan.data_end)
    data = None
    experiment_text = json.dumps(source.attempt.experiment)
    experiment = experiment_from_json(experiment_text)
    indexes = experiment.indexes if keep else None
    if plan.parallel_seeds > 1:
        trading, benchmark, mark = _in_process(partial(_look, load_data, indexes), "reading")
    else:
        try:
            data = load_data()
        except StorageError as error:
            # 새 프로세스에서 읽을 때와 같은 실패로 낸다.
            raise StepFailed(f"cannot read the market data: {error}") from error
        trading, benchmark, mark = _measure_market(data, indexes)
    if mark is not None:
        require_same_data(folder, key, mark)
    if keep:
        predictions = read_kept_predictions(folder, trading, experiment)
        if predictions is None:
            paused = in_process(partial(_keep_all, load_data, experiment_text, models_dir, folder, plan.stop_at))
            if paused is not None:
                raise TrainingPaused(paused)
            predictions = read_kept_predictions(folder, trading, experiment)
            assert predictions is not None
    else:
        predictions = in_process(partial(_predict_all, load_data, experiment_text, models_dir))
    learner: _Learner | _ApartLearner
    if data is None:
        learner = _ApartLearner(load_data=load_data, limit=plan.parallel_seeds, keep=keep, stop_at=plan.stop_at)
    else:
        learner = _Learner(data=data, keep=keep, stop_at=plan.stop_at)
    document = _build_deploy_policy(
        trading=trading, learner=learner, test_folder=place, request=request, rounds=rounds, predictions=predictions,
        answer_days=source.answer_days, horizon_days=source.horizon_days, research=settings,
        make_specs=partial(
            _specs, make_allocation_specs, request.setting, source.horizon_days, settings, source.is_calibrated,
            source.attempt.experiment_id, trial_count, source.answer_days,
        ),
        benchmark=benchmark, folder=folder, train=train, clock=clock, source=made_from,
    )  # fmt: skip
    if keep:
        finish_progress(folder, finished_file=DEPLOY_FILE)
    return document


def _measure_market(
    data: DailyMarketData, indexes: Collection[str] | None
) -> tuple[list[date], dict[date, float], str | None]:
    """거래일과, 운용할 정책이 배우는 첫날부터의 바구니 수익률. indexes(실험이 쓰는 지수)를 주면 자료의 지문도 낸다."""
    trading = list(data.trading_days())
    # 운용할 정책은 2020-01-02 뒤의 첫 거래일(둘째 거래일보다 이르면 둘째 거래일)부터 배운다.
    start = max(trading[1], trading[min(bisect_left(trading, EARLY_TEST_START), len(trading) - 1)])
    benchmark = dict(run_benchmark(data, start, trading[-1]))
    return trading, benchmark, None if indexes is None else data_mark(data, benchmark, indexes)


def _look(
    load_data: Callable[[], DailyMarketData], indexes: Collection[str] | None
) -> tuple[list[date], dict[date, float], str | None]:
    return _measure_market(load_data(), indexes)


def _keep_all(
    load_data: Callable[[], DailyMarketData], experiment: str, models_dir: Any, folder: Path, stop_at: datetime | None
) -> str | None:
    """새 프로세스에서 남은 예측을 묶음마다 남긴다. 멈췄으면 그 까닭을, 다 했으면 None을 낸다."""
    try:
        keep_predictions(
            data=load_data(), experiment=experiment_from_json(experiment), folder=folder, models_dir=models_dir,
            stop_at=stop_at,
        )  # fmt: skip
    except TrainingPaused as paused:
        return str(paused)
    return None


def _require_early_inputs(
    early_reason: str | None, early_data: Mapping[str, Any] | None, early_only: bool
) -> None:
    """시세를 읽기 전에 알 수 있는, 앞 시험을 할 수 없거나 통과할 수 없는 까닭이면 멈춘다."""
    if early_reason is not None:
        raise EarlyTestUnavailable(
            f"the early test cannot be run ({early_reason}); a test without it cannot pass, "
            "so nothing was trained and the holdout was not used"
        )
    if early_data is not None and early_data.get("survivors_only") and not early_only:
        raise EarlyTestUnavailable(_SURVIVORS_MESSAGE)


def _first_run_day(trading: Sequence[date], periods: PolicyPeriods) -> date:
    """시험이 굴리는 가장 앞 날. 첫 결정에 앞 거래일이 있어야 하므로 둘째 거래일보다 이르면 멈춘다."""
    first = periods.training[0] if periods.early_run is None else min(periods.training[0], periods.early_run[0])
    if first < trading[1]:
        raise ValueError(
            f"the test runs from {first}, the first stored trading day, but its first decision needs "
            "the trading day before it; store one more trading day before it"
        )
    return first


def _holdout_attempt(
    test_id: str, setting: AllocationSetting, split: HoldoutSplit, started_at: datetime
) -> HoldoutAttempt:
    return HoldoutAttempt(
        experiment_id=test_id, model_name=POLICY_MODEL_NAME, model_version=setting.id[:12], split=split,
        started_at=require_aware(started_at, "clock"),
    )  # fmt: skip


def _specs(make: Callable[..., list[PortfolioSpec]], setting: AllocationSetting, horizon_days: int,
           research: ResearchSettings, is_calibrated: bool, experiment_id: str, trial_count: int, answer_days: int,
           table: PredictionTable, model_days: Mapping[date, date]) -> list[PortfolioSpec]:  # fmt: skip
    return make(
        setting, predictions=table, horizon_days=horizon_days, research=research, is_calibrated=is_calibrated,
        experiment_id=experiment_id, trial_count=trial_count, model_days=dict(model_days), answer_days=answer_days,
    )  # fmt: skip


def _predict_periods(
    load_data: Callable[[], DailyMarketData],
    experiment: str,
    periods: PolicyPeriods,
    models_dir: Any,
    last: date | None = None,
) -> tuple[ForwardPredictions | None, ForwardPredictions]:
    return make_policy_predictions(
        data=load_data(),
        experiment=experiment_from_json(experiment),
        periods=periods,
        last=last,
        models_dir=models_dir,
    )


def _predict_all(
    load_data: Callable[[], DailyMarketData], experiment: str, models_dir: Any
) -> ForwardPredictions:
    return predict_all_periods(
        data=load_data(),
        experiment=experiment_from_json(experiment),
        models_dir=models_dir,
    )


def _in_process(work: Callable[[], Any], name: str = "prediction") -> Any:
    """새 프로세스(spawn)에서 일을 하고 결과를 받는다. 실패는 run_in_processes와 같게 낸다."""
    return run_in_processes([work], 1, name=name)[0]


def _test_period(
    *,
    data: PastMarketData,
    run: tuple[date, date],
    test: tuple[date, date],
    specs: list[PortfolioSpec],
    research: ResearchSettings,
    setting: AllocationSetting,
    benchmark: Mapping[date, float],
    rules: Mapping[int, AllocationRule],
    with_metrics: bool = False,
) -> Any:
    """시작 금액과 체결 씨앗마다 GRPO(씨앗마다)와 똑같이 나누기를 굴리고 시험 구간의 성적을 따로 낸다."""
    closes = {
        day: float(value)
        for day, value in data.named_index_closes("KOSPI200", run[0], test[1]).items()
    }
    fills = policy_fills(research)
    by_cash, metrics = {}, None
    for cash in CASH_AMOUNTS:

        def roll(
            rule: AllocationRule, fill: FillModel, cash: Decimal = cash
        ) -> AllocationResult:
            return run_allocation(
                data=data, portfolios=specs, rule=rule, start=run[0], end=run[1], initial_cash=cash,
                cost_model=research.cost_model, costs=research.trade_costs, skip_threshold=research.skip_threshold,
                annualization=research.annualization, rebalance_days=setting.rebalance_days,
                settings_days=setting.settings_days, risk_aversion=setting.risk_aversion, benchmark=benchmark,
                keep_history=False, fill=fill,
            )  # fmt: skip

        equal = [roll(EqualWeightRule(), fill) for fill in fills]
        grpo = {
            seed: [roll(rule, fill) for fill in fills] for seed, rule in rules.items()
        }
        first_seed = next(iter(grpo))
        if with_metrics and metrics is None:
            metrics = _metrics_since(
                grpo[first_seed][0].account, test[0], research.annualization
            )

        def measured(results: Sequence[AllocationResult]) -> list[dict[str, Any]]:
            return [
                period_performance(
                    {"x": result.lines}, index_closes=closes, start=test[0], end=test[1]
                )["results"]["x"]
                for result in results
            ]

        def mean(items: Sequence[dict[str, Any]]) -> dict[str, float]:
            return {name: statistics.fmean(item[name] for item in items)
                    for name in ("total_return", "mean_daily_return", "max_drawdown")}  # fmt: skip

        seeds = {seed: mean(measured(results)) for seed, results in grpo.items()}
        everything = [item for results in grpo.values() for item in measured(results)]
        detail = period_performance(
            {"grpo": _lines(grpo[first_seed][0]), "equal_weight": _lines(equal[0])}, index_closes=closes,
            start=test[0], end=test[1],
        )  # fmt: skip
        summary = {"grpo": mean(everything), "equal_weight": mean(measured(equal))}
        by_cash[str(cash)] = {
            **summary,
            "by_seed": {str(seed): value for seed, value in seeds.items()},
            "detail": detail,
            "passed": summary["grpo"]["mean_daily_return"]
            > summary["equal_weight"]["mean_daily_return"],
        }
    found = {
        "start": test[0].isoformat(), "end": test[1].isoformat(), "run_start": run[0].isoformat(),
        "by_cash": by_cash, "passed": all(item["passed"] for item in by_cash.values()),
    }  # fmt: skip
    return (found, metrics) if with_metrics else found


def _lines(result: AllocationResult) -> tuple[AccountLine, ...]:
    return result.lines


def _divergence(
    data: PastMarketData,
    days: Sequence[date],
    specs: list[PortfolioSpec],
    rules: Mapping[int, AllocationRule],
    research: ResearchSettings,
    setting: AllocationSetting,
    benchmark: Mapping[date, float],
) -> dict[str, Any]:
    """마지막 DIVERGENCE_DAYS거래일을 씨앗마다의 정책으로 굴려, 같은 결정 시점의 비중이 얼마나 갈리는지 잰다."""
    start = days[max(0, len(days) - DIVERGENCE_DAYS)]
    decided: dict[int, dict[date, Mapping[str, Decimal]]] = {}
    for seed, rule in rules.items():
        result = run_allocation(
            data=data, portfolios=specs, rule=rule, start=start, end=days[-1], initial_cash=CASH_AMOUNTS[0],
            cost_model=research.cost_model, costs=research.trade_costs, skip_threshold=research.skip_threshold,
            annualization=research.annualization, rebalance_days=setting.rebalance_days,
            settings_days=setting.settings_days, risk_aversion=setting.risk_aversion, benchmark=benchmark,
            keep_history=False, fill=policy_fills(research)[0],
        )  # fmt: skip
        decided[seed] = {
            item.day: {**item.decision.weights, "cash": item.decision.cash}
            for item in result.decisions
        }
    common = sorted(set.intersection(*(set(found) for found in decided.values())))
    gaps = []
    for day in common:
        names = set().union(*(decided[seed][day] for seed in decided))
        gaps.append(max(
            float(max(decided[seed][day].get(name, Decimal(0)) for seed in decided)
                  - min(decided[seed][day].get(name, Decimal(0)) for seed in decided))
            for name in names
        ))  # fmt: skip
    return {
        "start": start.isoformat(), "end": days[-1].isoformat(), "seeds": sorted(decided),
        "decision_count": len(common), "max_weight_gap": max(gaps) if gaps else None,
        "mean_weight_gap": statistics.fmean(gaps) if gaps else None,
    }  # fmt: skip


def _mismatches(
    test: Mapping[str, Any],
    request: PolicyTestRequest,
    rounds: int,
    research: ResearchSettings,
) -> list[str]:
    found = []
    if test.get("format") != _TEST_FORMAT:
        found.append("the test file is not a two-period test")
        return found
    if not test.get("passed"):
        found.append(f"the two-period test did not pass ({test.get('why')})")
    early_data = test.get("early_data")
    if early_data is None:
        found.append("the test does not record the data before 2020 (EarlyData); test again")
    elif early_data.get("survivors_only"):
        found.append(
            "the test used data before 2020 with only the survivors (delisted stocks are missing); "
            "fill the delisted stocks and test again"
        )
    if test["setting_id"] != request.setting.id:
        found.append(
            f"the setting {request.setting.id[:12]} differs from the tested {test['setting_id'][:12]}"
        )
    if test["seeds"] != list(request.seeds):
        found.append(
            f"the seeds {list(request.seeds)} differ from the tested {test['seeds']}"
        )
    if test["rounds"]["chosen"] != rounds:
        found.append(
            f"the rounds {rounds} differ from the {test['rounds']['chosen']} chosen by the test"
        )
    if test["settings_id"] != research.id:
        found.append("the research settings differ from the tested ones")
    return found


def _why_not(early: Mapping[str, Any], late: Mapping[str, Any]) -> str:
    reasons = []
    if not early.get("passed"):
        reasons.append("the early test did not beat equal weight")
    if not late.get("passed"):
        reasons.append("the late test did not beat equal weight")
    return "; ".join(reasons)


def _best_number(rounds: Sequence[TrainingRound]) -> int:
    best = best_round(rounds)
    if best is None:
        raise ValueError("the training has no best round")
    return best.number


def _add_look(path: Path, test_id: str, moment: datetime) -> int:
    """2020년을 본 기록에 한 줄을 더하고, 이 폴더에서 2020년을 본 횟수를 낸다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {"test_id": test_id, "at": require_aware(moment, "clock").isoformat()},
        sort_keys=True,
    )
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    return sum(
        1 for text in path.read_text(encoding="utf-8").splitlines() if text.strip()
    )


def _save_policy(place: Path, found: TrainedPolicy) -> None:
    folder = place / _POLICY_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in found.files.items():
        write_atomically(
            folder / name,
            lambda temporary, content=content: temporary.write_bytes(content),
        )
    text = "".join(
        json.dumps(
            item.to_document(), ensure_ascii=False, sort_keys=True, allow_nan=False
        )
        + "\n"
        for item in found.rounds
    )
    write_atomically(
        place / _ROUNDS_FILE,
        lambda temporary: temporary.write_text(text, encoding="utf-8"),
    )


def _until(table: PredictionTable, last: date) -> PredictionTable:
    return PredictionTable(
        prediction_name=table.prediction_name,
        days={day: values for day, values in table.days.items() if day <= last},
    )


def _finished(attempt: HoldoutAttempt, *, passed: bool, metrics: Any) -> HoldoutAttempt:
    from dataclasses import replace

    return replace(attempt, passed=passed, metrics=metrics)


def _with_error(attempt: HoldoutAttempt, error: BaseException) -> HoldoutAttempt:
    from dataclasses import replace

    return replace(attempt, error=f"{type(error).__name__}: {error}")


def _write(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(
            document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    )
    write_atomically(
        path, lambda temporary: temporary.write_text(text, encoding="utf-8")
    )
