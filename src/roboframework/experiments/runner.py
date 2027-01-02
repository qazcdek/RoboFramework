"""실험 하나를 새 프로세스에서 돌리고 결과를 시도 기록에 남긴다.

@doc: knowledge/semantic/design/Experiments.md#5-실행기
"""

import json
import logging
import multiprocessing
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from functools import partial
from multiprocessing.connection import Connection
from pathlib import Path
from typing import cast

from roboframework.backtest import (
    AllocationResult,
    DailyMarketData,
    DecisionClock,
    FillModel,
    PastMarketData,
    PortfolioSpec,
    PredictionTable,
    ResearchSettings,
    WalkForwardResult,
    combine_predictions,
    compare_predictions,
    compare_strategies,
    find_alpha_period,
    make_portfolio_strategies,
    make_recipe,
    open_prediction_period,
    portfolio_id,
    required_external_inputs,
    required_indexes,
    run_allocation,
    run_benchmark,
    run_predictions,
    run_screening,
    run_walk_forward,
    strategy_feature_choices,
)
from roboframework.features import (
    PartChoice,
    PartKind,
    ToolColumn,
    ToolColumnError,
    find_part,
    read_tool_columns,
)
from roboframework.features.tool_columns import is_tool_column
from roboframework.market import Instrument, Market, require_aware
from roboframework.models import (
    Architecture,
    DeviceError,
    Experiment,
    compare_errors,
    correlate_predictions,
    experiment_from_json,
    experiment_to_json,
)
from roboframework.models.architecture import choose_architecture_device
from roboframework.models.calibration import EVIDENCE
from roboframework.models.devices import Library, choose_device

from . import gate1
from .allocation import (
    TABLE_PROPOSER,
    AllocationSetting,
    AllocationTrial,
    add_fill_spread,
    line_document,
    measure_index_excess,
    summarize_allocation,
)
from .column_files import newest_columns
from .combination import load_members
from .environment import (
    ExperimentEnvironment,
    capture_environment,
    record_environment_outputs,
    resume_environment,
)
from .exploration_slot import compare_accounts
from .grpo import TrainingPaused, check_resumable, run_grpo_trial
from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at, refuse_early_data
from .portfolio_choice import PortfolioChoice, PortfolioTrial
from .prediction_file import DailyValues
from .screening import (
    ScreeningAttempt,
    ScreeningJournal,
    ScreeningRequest,
    given_references,
    merge_references,
    reference_inputs,
    screening_features,
    summarize_screening,
)
from .summary import (
    summarize,
    summarize_agreement,
    summarize_predictions,
    summarize_strategies,
)

_LOG = logging.getLogger(__name__)

# 에이전트의 코드가 계산한 열의 기본 폴더. 시도 기록 폴더의 옆이다.
# @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
TOOL_COLUMNS_FOLDER = "tool_columns"

type LoadData = Callable[[], DailyMarketData]

# 맞춘 쪽의 오차가 이보다 뚜렷이 크지 않으면 통과다.
_MAX_T_VALUE = 1.0


@dataclass(frozen=True, slots=True, kw_only=True)
class CalibrationComparison:
    """예측의 크기를 맞추지 않은 시도와 맞춘 시도를 견준 것. 한쪽이 실패하면 t값이 없다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """

    plain: Attempt
    calibrated: Attempt | None
    plain_matches_record: bool
    calibrated_matches_record: bool
    t_value: float | None

    @property
    def passes(self) -> bool | None:
        """맞춘 쪽이 뚜렷이 더 틀리지 않았으면 참."""
        return None if self.t_value is None else self.t_value <= _MAX_T_VALUE


@dataclass(frozen=True, slots=True, kw_only=True)
class _Outcome:
    """실험 프로세스가 돌려주는 것. 오류가 있으면 나머지는 비어 있다."""

    summary: dict[str, object] | None = None
    error: str | None = None
    predictions: PredictionTable | None = None
    returns: DailyValues | None = None
    lines: dict[str, tuple[dict[str, object], ...]] | None = None
    account_lines: tuple[dict[str, object], ...] | None = None
    gate1: dict[str, object] | None = None
    correlations: dict[str, object] | None = None
    paused: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class _Source:
    """전략을 견줄 예측을 낸 시도와, 그 예측을 쓰는 데 필요한 값."""

    attempt: Attempt
    predictions: PredictionTable
    horizon_days: int
    answer_days: int
    is_calibrated: bool
    start: date
    model_days: dict[date, date]
    returns: DailyValues


type _Work = Callable[[], _Outcome]


class ExperimentRunner:
    """실험을 하나씩 새 프로세스에서 돌린다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """

    def __init__(
        self,
        *,
        journal: ExperimentJournal,
        settings: ResearchSettings,
        load_data: LoadData,
        clock: Callable[[], datetime] | None = None,
        screenings: ScreeningJournal | None = None,
        require_indexes: Callable[[Sequence[str]], None] | None = None,
        require_external: Callable[[Sequence[str]], None] | None = None,
        allocations: ExperimentJournal | None = None,
        early_data: Mapping[str, object] | None = None,
        tool_columns_dir: str | os.PathLike[str] | None = None,
        trading_days: Callable[[], Sequence[date]] | None = None,
        environment_store: Path | None = None,
        replay_context: Mapping[str, object] | None = None,
    ) -> None:
        if early_data is not None and not isinstance(early_data, Mapping):
            raise TypeError(f"early_data must be a mapping, got {type(early_data).__name__}")
        if not isinstance(journal, ExperimentJournal):
            raise TypeError(f"journal must be ExperimentJournal, got {type(journal).__name__}")
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if not callable(load_data):
            raise TypeError("load_data must be callable")
        if screenings is not None and not isinstance(screenings, ScreeningJournal):
            raise TypeError(
                f"screenings must be ScreeningJournal, got {type(screenings).__name__}"
            )
        if allocations is not None and not isinstance(allocations, ExperimentJournal):
            raise TypeError(
                f"allocations must be ExperimentJournal, got {type(allocations).__name__}"
            )
        self._early_data = None if early_data is None else dict(early_data)
        self._tool_columns_dir = Path(tool_columns_dir or journal.directory.parent / TOOL_COLUMNS_FOLDER)
        self._allocations = allocations
        self._screenings = screenings
        self._require_indexes = require_indexes
        self._require_external = require_external
        self._trading_days = trading_days
        self._journal = journal
        self._settings = settings
        self._load_data = load_data
        self._environment_store = None if environment_store is None else environment_store.resolve()
        self._replay_context = dict(replay_context or {})
        self._clock = clock or (lambda: datetime.now(UTC))

    def run(self, proposal: Proposal) -> Attempt:
        """실험을 돌려 시도를 돌려준다. 같은 조건으로 이미 성공했으면 돌리지 않고 그것을 준다.

        에이전트의 코드가 계산한 열의 파일이 없거나 다르면, 이미 성공한 시도를 돌려줄 때도 ToolColumnError다.

        고른 장치를 쓸 수 없으면 DeviceError, 예측의 크기를 맞추는지가 연구 설정과 다르면
        ValueError를 내고 시도를 적지 않는다.
        """
        _require_experiment(proposal)
        self._settings.require_calibration_choice(proposal.experiment)
        self._check_tool_columns(proposal.experiment.features)
        started_at = require_aware(self._clock(), "clock")
        # 2020년 앞의 날로 도는 시도는 기본 시세의 결과를 다시 쓰지 않는다.
        done = None if self._early_data else self._find_result(proposal, started_at)
        if done is not None:
            return done
        device = _require_device(proposal.experiment)
        self._check_indexes(proposal.experiment.indexes)
        prepared = self._capture_environment(
            started_at, "prediction", devices={"prediction": device}, features=proposal.experiment.features,
        )
        return self._record(proposal, started_at, self._experiment_work(proposal, started_at), prepared)[0]

    def combine(self, numbers: Sequence[int], *, reason: str, proposed_by: str) -> Attempt:
        """이미 성공한 시도들의 예측을 학습 없이 합쳐 시도 하나로 평가한다.

        같은 실험들을 같은 조건으로 이미 합쳤으면 그 시도를 준다. 합칠 수 없는 시도면 시도를
        적지 않고 ValueError를 낸다.
        """
        self._require_standard_data("combine")
        started_at = require_aware(self._clock(), "clock")
        members = load_members(self._journal, numbers, self._settings, quarter_at(started_at))
        proposal = Proposal(
            experiment=members.combination, reason=reason, proposed_by=proposed_by
        )
        done = self._find_result(proposal, started_at)
        if done is not None:
            return done
        prepared = self._capture_environment(started_at, "combination", sources=numbers)
        if prepared is not None:
            members = load_members(prepared.source_journal, numbers, self._settings, quarter_at(started_at))
        agreement = compare_predictions(members.tables, members.returns)
        table = combine_predictions(members.tables)
        returns = {
            day: {item: members.returns[0][day][item] for item in row}
            for day, row in table.days.items()
            if row and all(day in actual for actual in members.returns)
        }
        details = {
            "members": [
                {
                    "number": attempt.number,
                    "experiment_id": attempt.experiment_id,
                    "training_devices": attempt.training_devices,
                    "inference_devices": attempt.inference_devices,
                }
                for attempt in members.attempts
            ],
            "agreement": {
                **summarize_agreement(agreement, [item.number for item in members.attempts]),
                "combined_rank_correlation": correlate_predictions(
                    {day: table.order_on(day) for day in returns}, returns
                ).mean,
            },
        }
        work = partial(
            _run_combination,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            predictions=table,
            returns=returns,
            horizon_days=members.horizon_days,
            start=members.start,
            details=details,
        )
        return self._record(proposal, started_at, work, prepared)[0]

    def screen(
        self,
        request: ScreeningRequest,
        *,
        reason: str,
        proposed_by: str,
        references: Sequence[PartChoice] = (),
    ) -> ScreeningAttempt:
        """알파를 검사 기간에서 새 프로세스로 검사하고 검사 기록에 남긴다.

        같은 요청을 같은 연구 설정과 분기에서 이미 검사했으면 그 검사를 준다. `references`는
        겹침만 잴 알파(다른 검사 요청의 알파, 기본 통계량)다. 후보가 아니고 풀의 판정에 쓰지 않는다.
        """
        self._require_standard_data("screen")
        if self._screenings is None:
            raise ValueError("the runner has no screening journal")
        if not isinstance(request, ScreeningRequest):
            raise TypeError(f"request must be ScreeningRequest, got {type(request).__name__}")
        started_at = require_aware(self._clock(), "clock")
        self._check_tool_columns(request.alphas)
        done = self._screenings.find_result(
            request.id, self._settings.id, quarter_at(started_at)
        )
        if done is not None:
            self._check_tool_columns(screening_features((), done.references))
            return done
        given = given_references(references, request.horizon_days)
        self._check_indexes(required_indexes(request.alphas))
        # 시세 밖의 입력을 읽는 알파면 그 자료가 있는지 번호를 받기 전에 본다.
        external = required_external_inputs(request.alphas)
        if external and self._require_external is not None:
            self._require_external(external)
        # 앞 검사들이 쌓은 약한 알파 풀을 비교용 알파로 넘긴다. 후보가 아니라 M에 들지 않는다.
        # 부르는 쪽이 준 것은 그 뒤에 더한다.
        definitions = merge_references(self._screenings.reference_definitions(), given, request)
        # 풀에 적힌 열은 넣은 때의 파일이다. 같은 계산의 가장 새 파일로 바꾼다.
        definitions = newest_columns(
            self._tool_columns_dir, request.alphas, definitions, partial(self._screening_days, request, started_at)
        )
        self._check_tool_columns(screening_features((), definitions))
        number = self._screenings.begin(
            request,
            self._settings,
            started_at,
            reason=reason,
            proposed_by=proposed_by,
            references=definitions,
        )
        work = partial(
            _run_alpha_screening,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            request=json.dumps(request.to_document()),
            references=json.dumps(list(definitions)),
            tool_columns_dir=str(self._tool_columns_dir),
        )
        began = time.monotonic()
        outcome = self._run_process(work)
        self._screenings.finish(
            number,
            finished_at=self._clock(),
            seconds=round(time.monotonic() - began, 3),
            result=outcome.summary,
            error=outcome.error,
        )
        return self._screenings.read(number)

    def _check_tool_columns(self, features: Sequence[PartChoice]) -> None:
        """통계량이 읽는 열의 파일이 없거나 내용이 다르면 시도로 세기 전에 ToolColumnError를 낸다."""
        read_tool_columns(self._tool_columns_dir, features)

    def _screening_days(self, request: ScreeningRequest, started_at: datetime) -> Sequence[date]:
        """검사 기간의 거래일. 날이 모자라 기간이 없으면 비어 있고, 그 까닭은 검사가 적는다."""
        days = self._load_data().trading_days() if self._trading_days is None else self._trading_days()
        try:
            period = find_alpha_period(
                days, as_of=_korean_day(started_at), alphas=request.alphas, target=request.target, settings=self._settings
            )
        except ValueError:
            return ()
        return [day for day in days if period.first_day <= day <= period.last_day]

    def _check_indexes(self, names: Sequence[str]) -> None:
        """실험이 쓰는 지수의 종가가 없으면 시도로 세기 전에 MissingIndexError를 낸다."""
        if names and self._require_indexes is not None:
            self._require_indexes(names)

    def compare_strategies(
        self, number: int, choices: Sequence[PortfolioChoice], *, reason: str, proposed_by: str
    ) -> tuple[Attempt, ...]:
        """성공한 시도의 예측으로 지금 정책과 전략들을 나란히 돌려, 전략마다 시도 하나를 적는다.

        같은 예측과 전략을 같은 조건으로 이미 견줬으면 그 시도를 준다. 쓸 수 없는 시도나
        전략이면 시도를 적지 않고 ValueError를 낸다.
        """
        self._require_standard_data("compare_strategies")
        started_at = require_aware(self._clock(), "clock")
        source = _load_source(self._journal, number, self._settings, quarter_at(started_at))
        trials = _make_trials(source, choices)
        found = {
            trial.id: self._journal.find_result(trial.id, self._settings.id, quarter_at(started_at))
            for trial in trials
        }
        pending = [trial for trial in trials if found[trial.id] is None]
        if not pending:
            return tuple(found[trial.id] for trial in trials)
        chosen = cast(Mapping[str, str], self._replay_context.get("chosen_on", {}))
        chosen_on = {
            trial.id: date.fromisoformat(chosen[trial.id]) if trial.id in chosen
            else _chosen_on(self._journal, source, trial, started_at)
            for trial in pending
        }
        trial_count = int(self._replay_context.get("trial_count", self._journal.count() + len(pending)))
        features = [
            feature for trial in pending
            for feature in strategy_feature_choices(trial.choice.build(source.horizon_days).manifest.features)
        ]
        prepared = self._capture_environment(
            started_at, "strategy", sources=(number,), features=features,
            context={"trial_count": trial_count, "chosen_on": {key: value.isoformat() for key, value in chosen_on.items()}},
        )
        if prepared is not None:
            source = _load_source(prepared.source_journal, number, self._settings, quarter_at(started_at))
        numbers = {
            trial.id: self._journal.begin(
                Proposal(
                    experiment=trial,
                    reason=reason,
                    proposed_by=proposed_by,
                    parent=source.attempt.experiment_id,
                ),
                self._settings,
                started_at,
                environment=None if prepared is None else prepared.document,
            )
            for trial in pending
        }
        self._run_strategies(source, pending, numbers, started_at, trial_count, chosen_on, prepared)
        return tuple(
            found[trial.id] or self._journal.read(numbers[trial.id]) for trial in trials
        )

    def _run_strategies(
        self,
        source: _Source,
        trials: Sequence[PortfolioTrial],
        numbers: dict[str, int],
        started_at: datetime,
        trial_count: int,
        chosen_on: Mapping[str, date],
        prepared: ExperimentEnvironment | None,
    ) -> None:
        names = {trial.id: str(numbers[trial.id]) for trial in trials if trial.id in numbers}
        work = partial(
            _run_strategy_comparison,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            predictions=source.predictions,
            horizon_days=source.horizon_days,
            start=source.start,
            choices={
                names[trial.id]: json.dumps(trial.choice.to_document())
                for trial in trials
                if trial.id in names
            },
            is_calibrated=source.is_calibrated,
            experiment_id=source.attempt.experiment_id,
            model_days=source.model_days,
            trial_count=trial_count,
            returns=source.returns,
            answer_days=source.answer_days,
            chosen_on={names[trial.id]: chosen_on[trial.id] for trial in trials},
        )
        if prepared is not None:
            work = prepared.bind(work)
        began = time.monotonic()
        outcome = self._run_process(work)
        seconds = round(time.monotonic() - began, 3)
        for trial_id, name in names.items():
            number = numbers[trial_id]
            if outcome.error is None:
                self._journal.save_lines(number, outcome.lines[name])
            result = None if outcome.summary is None else outcome.summary[name]
            if prepared is not None:
                record_environment_outputs(self._journal, number, result)
            self._journal.finish(
                number,
                finished_at=self._clock(),
                seconds=seconds,
                result=result,
                error=outcome.error,
            )

    def allocate(
        self,
        number: int,
        setting: AllocationSetting,
        *,
        reason: str,
        proposed_by: str,
        stop_at: datetime | None = None,
        before_training: Callable[[], None] | None = None,
        research_evidence: str | None = None,
    ) -> Attempt:
        """성공한 시도의 예측으로 포트폴리오들을 운용 규칙으로 함께 굴리고 운용 시도 기록에 적는다.

        stop_at을 준 GRPO 시도는 다음 바퀴나 시험이 그 시각 안에 끝나지 않을 것 같으면 그 앞에서 멈추고, 끝나지
        않은 시도를 준다. 같은 것을 다시 부르면 그 시도를 이어 간다. before_training은 GRPO를 배우기 바로 앞(시도를
        적기 앞)에 부르며, 예외를 내면 아무것도 적지 않고 끝난다.

        같은 예측과 설정을 같은 조건으로 이미 돌렸으면 그 시도를 준다. 쓸 수 없는 시도나
        설정이면 시도를 적지 않고 ValueError를 낸다.
        """
        self._require_standard_data("allocate")
        if self._allocations is None:
            raise ValueError("the runner has no allocation journal")
        if not isinstance(setting, AllocationSetting):
            raise TypeError(f"setting must be AllocationSetting, got {type(setting).__name__}")
        if setting.rule == "grpo" and setting.trial is not None:
            # 새 후보가 들어와도 강화학습을 다시 배우지 않는다(S64).
            raise ValueError("a GRPO trial is not trained with a candidate on trial")
        if stop_at is not None:
            require_aware(stop_at, "stop_at")
        started_at = require_aware(self._clock(), "clock")
        quarter = quarter_at(started_at)
        source = _load_source(self._journal, number, self._settings, quarter)
        _make_trials(source, list(setting.run_portfolios.values()), distinct=False)
        trial = AllocationTrial(
            number=source.attempt.number,
            experiment_id=source.attempt.experiment_id,
            setting=setting,
            # 숨긴 표의 시도는 같은 설정의 다른 시도와 서로 찾아지지 않는다.
            is_table=proposed_by == TABLE_PROPOSER,
            research_evidence=research_evidence,
        )
        done = self._allocations.find_result(trial.id, self._settings.id, quarter)
        if done is not None:
            return done
        if setting.rule == "grpo" and before_training is not None:
            before_training()
        # 멈춘 GRPO 운용 시도는 다시 세지 않고 그 시도의 마지막 바퀴에서 이어 간다.
        stopped = (
            self._allocations.find_unfinished(trial.id, self._settings.id, quarter)
            if setting.rule == "grpo"
            else None
        )
        devices = {"allocation": choose_device(Library.TORCH).device.value} if setting.rule == "grpo" else {}
        trial_count = int(self._replay_context.get("trial_count", self._journal.count()))
        if stopped is not None:
            # 씨앗은 ID에 들지 않는다. 첫 바퀴의 파일이 없어도 원래 제안과 견준다.
            original_seed = stopped.experiment["setting"].get("seed") or 0
            if original_seed != (setting.seed or 0):
                raise ValueError(f"cannot resume allocation with another seed; the proposal used seed {original_seed}")
            if stopped.experiment["predictions"]["number"] != number:
                raise ValueError("cannot resume allocation with another saved prediction attempt")
            check_resumable(self._allocations.work_folder(stopped.number), setting.seed or 0)
            recorded = stopped.number
            prepared = resume_environment(self._allocations, recorded, devices=devices)
            if prepared is not None:
                started_at = stopped.started_at
                trial_count = int(prepared.document["context"]["trial_count"])
        else:
            features = [
                feature for choice in setting.run_portfolios.values()
                for feature in strategy_feature_choices(choice.build(source.horizon_days).manifest.features)
            ]
            prepared = self._capture_environment(
                started_at, "allocation", sources=(number,), devices=devices, features=features,
                context={"trial_count": trial_count}, output_journal=self._allocations,
            )
            recorded = self._allocations.begin(
                Proposal(
                    experiment=trial,
                    reason=reason,
                    proposed_by=proposed_by,
                    parent=source.attempt.experiment_id,
                ),
                self._settings,
                started_at,
                environment=None if prepared is None else prepared.document,
            )
        if prepared is not None:
            source = _load_source(prepared.source_journal, number, self._settings, quarter)
        folder = self._allocations.work_folder(recorded) if setting.rule == "grpo" else None
        work = partial(
            _run_allocation_setting,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            setting=json.dumps(setting.to_document()),
            predictions=source.predictions,
            horizon_days=source.horizon_days,
            answer_days=source.answer_days,
            start=source.start,
            is_calibrated=source.is_calibrated,
            experiment_id=source.attempt.experiment_id,
            model_days=source.model_days,
            trial_count=trial_count,
            folder=None if folder is None else str(folder),
            stop_at=stop_at,
        )
        if prepared is not None:
            work = prepared.bind(work)
        began = time.monotonic()
        outcome = self._run_process(work)
        seconds = round(time.monotonic() - began, 3)
        if outcome.paused:
            # 결과를 적지 않아 끝나지 않은 시도로 남는다.
            return self._allocations.read(recorded)
        if outcome.error is None:
            if folder is not None:
                proposer = self._allocations.read(recorded).proposed_by
                outcome.summary["allocation"]["proposed_by"] = proposer  # type: ignore[index]
            self._allocations.save_lines(recorded, outcome.account_lines)
        if prepared is not None:
            record_environment_outputs(self._allocations, recorded, outcome.summary)
        self._allocations.finish(
            recorded,
            finished_at=self._clock(),
            seconds=seconds,
            result=outcome.summary,
            error=outcome.error,
        )
        return self._allocations.read(recorded)

    def compare_calibration(self, proposal: Proposal) -> CalibrationComparison:
        """예측의 크기를 맞추지 않은 것과 맞춘 것을 차례로 돌려 오차를 견준다.

        이미 성공한 시도는 새로 세지 않고 예측만 다시 얻는다.
        """
        self._require_standard_data("compare_calibration")
        _require_experiment(proposal)
        started_at = require_aware(self._clock(), "clock")
        plain = replace(proposal, experiment=replace(proposal.experiment, calibration=None))
        calibrated = replace(
            proposal,
            experiment=replace(proposal.experiment, calibration=EVIDENCE),
            parent=plain.experiment.id,
        )
        self._check_tool_columns(proposal.experiment.features)
        device = _require_device(proposal.experiment)
        self._check_indexes(proposal.experiment.indexes)
        attempt, ours = self._record_or_repeat(plain, started_at, device=device)
        if attempt.status is not AttemptStatus.SUCCEEDED:
            return CalibrationComparison(
                plain=attempt,
                calibrated=None,
                plain_matches_record=True,
                calibrated_matches_record=True,
                t_value=None,
            )
        other, theirs = self._record_or_repeat(calibrated, started_at, device=device)
        t_value = None
        if other.status is AttemptStatus.SUCCEEDED:
            try:
                # 물려받을 종목을 고른 날과 정답이 없는 날의 예측은 견줄 것이 없다.
                t_value = compare_errors(
                    {day: theirs.predictions.on(day) for day in theirs.returns},
                    {day: ours.predictions.on(day) for day in ours.returns},
                    ours.returns,
                    horizon_days=proposal.experiment.horizon_days,
                )
            except ValueError as error:
                # 두 번 여는 사이에 시세가 바뀌면 종목군이 다를 수 있다. 시도는 이미 적었다.
                raise RuntimeError(f"cannot compare the two experiments: {error}") from error
        return CalibrationComparison(
            plain=attempt,
            calibrated=other,
            plain_matches_record=_matches(attempt, ours),
            calibrated_matches_record=_matches(other, theirs),
            t_value=t_value,
        )

    def _record_or_repeat(
        self, proposal: Proposal, started_at: datetime, *, device: str | None = None,
    ) -> tuple[Attempt, _Outcome]:
        """이미 성공한 시도가 있으면 시도를 적지 않고 다시 돌린다."""
        done = self._find_result(proposal, started_at)
        work = self._experiment_work(proposal, started_at)
        if done is None:
            prepared = self._capture_environment(
                started_at, "calibration", devices={"prediction": device or _require_device(proposal.experiment)},
                features=proposal.experiment.features,
            )
            return self._record(proposal, started_at, work, prepared)
        outcome = self._run_process(work)
        if outcome.error is not None:
            raise RuntimeError(f"cannot repeat attempt {done.number}: {outcome.error}")
        return done, outcome

    def _require_standard_data(self, name: str) -> None:
        """2020년 앞의 날을 준 실행기는 실험 하나 돌리기만 한다."""
        if self._early_data:
            raise ValueError(f"{name} does not take the days before 2020; only run does")

    def _find_result(self, proposal: Proposal, started_at: datetime) -> Attempt | None:
        return self._journal.find_result(
            proposal.experiment.id, self._settings.id, quarter_at(started_at)
        )

    def _experiment_work(self, proposal: Proposal, started_at: datetime) -> "_Work":
        return partial(
            _run_experiment,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            experiment=experiment_to_json(proposal.experiment),
            # 2020년 앞의 날을 쓴 실험은 1단계의 값을 만들지 않는다.
            common_days=None if self._early_data else gate1.GATE1_DAYS,
            first_open=gate1.FIRST_OPEN_DAY,
            # 앞 시도들이 읽은 열은 여기서 다시 읽지 않는다. 그 짝은 gate1-common 명령이 잰다.
            features=[
                {"name": item.name, "params": dict(item.params)}
                for item in gate1.journal_features(self._journal)
                if not is_tool_column(item)
            ],
            correlations=gate1.read_feature_correlations(self._journal.directory),
            tool_columns_dir=str(self._tool_columns_dir),
        )

    def _save_common(self, number: int, outcome: _Outcome) -> None:
        """에이전트가 읽는 1단계의 값을 적는다. 적지 못해도 실험은 성공이고, 명령으로 다시 만든다."""
        writes = (
            (outcome.gate1, lambda found: self._journal.add_file(number, gate1.GATE1_FILE, found)),
            (outcome.correlations, partial(gate1.write_feature_correlations, self._journal.directory)),
        )
        for document, write in writes:
            if document is None:
                continue
            try:
                write(document)
            except Exception as error:  # noqa: BLE001 - 더하는 값 때문에 끝난 실험이 끝나지 않은 것으로 남지 않게 한다.
                _LOG.warning("cannot write the common gate values of attempt %d: %r", number, error)

    def _capture_environment(
        self, started_at: datetime, kind: str, *, devices: Mapping[str, str] | None = None,
        sources: Sequence[int] = (), features: Sequence[PartChoice] = (),
        context: Mapping[str, object] | None = None,
        output_journal: ExperimentJournal | None = None,
    ) -> ExperimentEnvironment | None:
        destination = self._journal if output_journal is None else output_journal
        store = self._environment_store or (destination.directory.parent / "experiment-inputs").resolve()
        return capture_environment(
            load_data=self._load_data, journal=self._journal, settings=self._settings,
            started_at=started_at, store=store, tool_columns=self._tool_columns_dir,
            kind=kind, devices=devices or {}, sources=sources, features=features, context=context,
        )

    def _record(
        self, proposal: Proposal, started_at: datetime, work: partial,
        prepared: ExperimentEnvironment | None,
    ) -> tuple[Attempt, _Outcome]:
        if self._early_data:
            # 시작할 때 표시를 적어, 실패하거나 끊긴 시도에도 남긴다.
            proposal = replace(proposal, early_data=self._early_data)
        number = self._journal.begin(
            proposal, self._settings, started_at, environment=None if prepared is None else prepared.document,
        )
        if prepared is not None:
            work = prepared.bind(work)
        began = time.monotonic()
        outcome = self._run_process(work)
        seconds = round(time.monotonic() - began, 3)
        if outcome.error is None:
            self._journal.save_predictions(number, outcome.predictions, outcome.returns)
            self._save_common(number, outcome)
        result = outcome.summary
        if result is not None and self._early_data:
            result = {**result, "early_data": self._early_data}
        if prepared is not None:
            record_environment_outputs(self._journal, number, result)
        self._journal.finish(
            number,
            finished_at=self._clock(),
            seconds=seconds,
            result=result,
            error=outcome.error,
        )
        return self._journal.read(number), outcome

    def _run_process(self, work: "_Work") -> _Outcome:
        """새 프로세스에서 돌려 요약, 예측, 실제를 받는다."""
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_work, args=(sender, work))
        try:
            process.start()
            # 이쪽의 것을 닫아야, 프로세스가 말없이 죽었을 때 기다리지 않고 끝을 안다.
            sender.close()
            try:
                outcome = receiver.recv()
            except EOFError:
                process.join()
                return _Outcome(
                    error=f"the process ended without a result, exit code {process.exitcode}"
                )
            process.join()
            return outcome
        except KeyboardInterrupt:
            process.terminate()
            raise
        except Exception as problem:
            # 시세를 여는 함수를 새 프로세스로 넘기지 못하는 때다.
            return _Outcome(error=_describe(problem))
        finally:
            receiver.close()


def _require_experiment(proposal: Proposal) -> None:
    if not isinstance(proposal.experiment, Experiment):
        raise TypeError(
            f"proposal must hold an Experiment, got {type(proposal.experiment).__name__}"
        )


def _load_source(
    journal: ExperimentJournal, number: int, settings: ResearchSettings, quarter: str
) -> _Source:
    """전략을 견줄 예측을 낸 시도를 읽고 검사한다. 쓸 수 없으면 ValueError."""
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError(f"number must be int, got {type(number).__name__}")
    if number not in {attempt.number for attempt in journal.attempts()}:
        raise ValueError(f"no attempt with the number {number}")
    attempt = journal.read(number)
    if attempt.result is None:
        raise ValueError(f"attempt {number} did not succeed")
    if (attempt.settings_id, attempt.quarter) != (settings.id, quarter):
        raise ValueError(
            f"attempt {number} was run with other research settings or in another quarter "
            f"than {quarter}"
        )
    if attempt.is_portfolio_trial:
        raise ValueError(f"attempt {number} is a portfolio trial, not an experiment")
    refuse_early_data(attempt, "for strategy or allocation trials")
    makers = [journal.read(item) for item in attempt.members] or [attempt]
    for maker in makers:
        refuse_early_data(maker, "for strategy or allocation trials")
    experiments = [experiment_from_json(json.dumps(item.experiment)) for item in makers]
    if not experiments[0].is_tradable:
        raise ValueError(f"attempt {number} predicts something that cannot be traded")
    saved = journal.read_predictions(number)
    return _Source(
        attempt=attempt,
        predictions=saved.table,
        horizon_days=experiments[0].horizon_days,
        answer_days=experiments[0].answer_days,
        is_calibrated=all(item.calibration is not None for item in experiments),
        start=date.fromisoformat(attempt.result["whole"]["start"]),
        model_days=_model_days(saved.table.days, makers),
        returns=_plain(saved.returns),
    )


def _model_days(days: Sequence[date], makers: Sequence[Attempt]) -> dict[date, date]:
    """예측한 날마다, 그 예측을 낸 모델들 가운데 가장 늦은 학습 마지막 날."""
    found: dict[date, date] = {}
    for attempt in makers:
        folds = [
            (
                date.fromisoformat(fold["validation_start"]),
                date.fromisoformat(fold["validation_end"]),
                date.fromisoformat(fold["training_end"]),
            )
            for fold in attempt.result["folds"]
        ]
        for day in days:
            # 첫 검증일 앞의 날은 첫 구간의 모델이 물려받을 종목을 고른 날이다.
            inside = [end for start, last, end in folds if start <= day <= last]
            end = inside[0] if inside else (folds[0][2] if day < folds[0][0] else None)
            if end is not None:
                found[day] = max(found.get(day, end), end)
    return found


def _chosen_on(
    journal: ExperimentJournal, source: _Source, trial: PortfolioTrial, started_at: datetime
) -> date:
    """포트폴리오를 고른 날: 같은 만드는 법(포트폴리오 ID)의 전략 시도를 처음 성공한 한국 날짜.

    아직 없으면 이번 시도를 시작한 날이다.
    """
    recipe = make_recipe(
        trial.choice.build(source.horizon_days),
        experiment=source.attempt.experiment_id,
        horizon_days=source.horizon_days,
        is_calibrated=source.is_calibrated,
        parameters=dict(trial.choice.parameters),
    )
    wanted = portfolio_id(recipe)
    days = [
        _korean_day(attempt.started_at)
        for attempt in journal.attempts()
        if attempt.is_portfolio_trial
        and attempt.status is AttemptStatus.SUCCEEDED
        and attempt.result is not None
        and attempt.result.get("report", {}).get("portfolio") == wanted
    ]
    return min(days, default=_korean_day(started_at))


def _make_trials(
    source: _Source, choices: Sequence[PortfolioChoice], *, distinct: bool = True
) -> list[PortfolioTrial]:
    """전략마다 시도의 이름. 지금 예측으로 쓸 수 없는 전략은 적기 전에 거부한다.

    distinct가 참이면 같은 전략 파일이 겹칠 때도 거부한다(운용 시도는 겹쳐도 이름으로 가른다).
    """
    if isinstance(choices, PortfolioChoice) or not choices:
        raise ValueError("give at least one portfolio choice")
    trials = []
    for choice in choices:
        if not isinstance(choice, PortfolioChoice):
            raise TypeError(f"choices must hold PortfolioChoice, got {type(choice).__name__}")
        strategy = choice.build(source.horizon_days)
        if strategy.requires_calibrated and not source.is_calibrated:
            raise ValueError(f"{choice.strategy} needs calibrated predictions")
        # 백테스트가 계산할 수 없는 통계량을 밝힌 전략은 적기 전에 거부한다.
        strategy_feature_choices(strategy.manifest.features)
        trials.append(
            PortfolioTrial(
                number=source.attempt.number,
                experiment_id=source.attempt.experiment_id,
                choice=choice,
            )
        )
    if distinct and len({trial.id for trial in trials}) != len(trials):
        raise ValueError("portfolio choices must not repeat")
    return trials


def _korean_day(moment: datetime) -> date:
    return moment.astimezone(Market.KR.timezone).date()


def _plain(values: DailyValues) -> DailyValues:
    """읽기 전용 매핑은 프로세스 사이로 넘길 수 없어 dict로 옮긴다."""
    return {day: dict(row) for day, row in values.items()}


def _require_device(experiment: Experiment) -> str:
    """설정 실수가 실패한 시도로 세어져 우연의 기준을 올리지 않게, 적기 전에 장치를 확인한다."""
    architecture = find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    try:
        return choose_architecture_device(cast(Architecture, architecture)).device.value
    except (ImportError, ValueError) as error:
        raise DeviceError(f"cannot choose a device: {error}") from error


def _matches(attempt: Attempt, outcome: _Outcome) -> bool:
    """다시 얻은 예측이 기록된 시도의 것과 같으면 참. 실패한 시도는 견줄 것이 없어 참이다."""
    if attempt.result is None or outcome.summary is None:
        return True
    name = "prediction_fingerprint"
    return attempt.result[name] == outcome.summary[name]


def _work(sender: Connection, work: _Work) -> None:
    """새 프로세스에서 일을 하고 결과나 오류를 보낸다."""
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        outcome = work()
    except Exception as error:
        outcome = _Outcome(error=_describe(error))
    sender.send(outcome)


def _run_experiment(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    experiment: str,
    common_days: int | None = None,
    first_open: date = gate1.FIRST_OPEN_DAY,
    features: Sequence[Mapping[str, object]] = (),
    correlations: Mapping[str, object] | None = None,
    tool_columns_dir: str = "",
) -> _Outcome:
    chosen = experiment_from_json(experiment)
    # 열을 쓰지 않으면 폴더를 보지 않는다.
    columns = read_tool_columns(tool_columns_dir, chosen.features)
    data = load_data()
    result = run_walk_forward(
        data=data,
        as_of=as_of,
        experiment=chosen,
        settings=ResearchSettings.from_json(settings),
        tool_columns=columns,
    )
    common, measured = None, None
    if common_days is not None and result.whole is not None:
        try:
            common, measured = _common_values(data, result, common_days, first_open, features, correlations, columns)
        except Exception as problem:  # noqa: BLE001 - 더하는 값이 틀려도 끝난 실험을 버리지 않는다.
            _LOG.warning("cannot measure the common gate values: %r", problem)
    return _Outcome(
        summary=summarize(result),
        predictions=result.predictions,
        returns=_plain(result.returns),
        gate1=common,
        correlations=measured,
    )


def _common_values(
    data: DailyMarketData,
    result: WalkForwardResult,
    days: int,
    first_open: date,
    features: Sequence[Mapping[str, object]],
    known: Mapping[str, object] | None,
    tool_columns: Mapping[str, ToolColumn],
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """마지막 days거래일의 관문 1 값과 통계량 상관. 열린 구간의 끝까지만 보인다."""
    visible = PastMarketData(data, result.split.open_end)
    experiment = result.experiment
    common = gate1.gate1_common(
        data=visible,
        table=result.predictions,
        returns=result.returns,
        horizon_days=experiment.horizon_days,
        answer_days=experiment.answer_days,
        start=result.folds[0].fold.validation_start,
        settings=result.settings,
        days=days,
        first_open=first_open,
    )
    choices = [*experiment.features, *(PartChoice(item["name"], item["params"]) for item in features)]
    try:
        measured = gate1.feature_correlations(
            data=visible, features=choices, known=known, days=days, first_open=first_open, tool_columns=tool_columns
        )
    except ToolColumnError as error:
        # 끝난 실험과 관문 1의 값은 남긴다.
        _LOG.warning("cannot measure the feature correlations: %s", error)
        measured = None
    return common, measured


def _run_combination(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    predictions: PredictionTable,
    returns: DailyValues,
    horizon_days: int,
    start: date,
    details: dict[str, object],
) -> _Outcome:
    run = run_predictions(
        data=load_data(),
        as_of=as_of,
        predictions=predictions,
        horizon_days=horizon_days,
        start=start,
        settings=ResearchSettings.from_json(settings),
    )
    return _Outcome(
        summary=summarize_predictions(run, predictions, returns) | details,
        predictions=predictions,
        returns=returns,
    )


def _run_strategy_comparison(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    predictions: PredictionTable,
    horizon_days: int,
    start: date,
    choices: dict[str, str],
    is_calibrated: bool,
    experiment_id: str,
    model_days: dict[date, date],
    trial_count: int,
    returns: DailyValues | None = None,
    answer_days: int | None = None,
    chosen_on: dict[str, date] | None = None,
) -> _Outcome:
    chosen = {name: PortfolioChoice.from_document(json.loads(text)) for name, text in choices.items()}
    comparison = compare_strategies(
        data=load_data(),
        as_of=as_of,
        predictions=predictions,
        horizon_days=horizon_days,
        start=start,
        settings=ResearchSettings.from_json(settings),
        strategies={name: choice.build(horizon_days) for name, choice in chosen.items()},
        is_calibrated=is_calibrated,
        experiment=experiment_id,
        parameters={name: dict(choice.parameters) for name, choice in chosen.items()},
        model_days=model_days,
        trial_count=trial_count,
        returns=returns,
        answer_days=answer_days,
        chosen_on=chosen_on,
    )
    return _Outcome(
        summary={name: summarize_strategies(comparison, name) for name in chosen},
        lines={name: tuple(dict(line) for line in comparison.lines[name]) for name in chosen},
    )


def _run_allocation_setting(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    setting: str,
    predictions: PredictionTable,
    horizon_days: int,
    answer_days: int,
    start: date,
    is_calibrated: bool,
    experiment_id: str,
    model_days: dict[date, date],
    trial_count: int,
    folder: str | None = None,
    stop_at: datetime | None = None,
) -> _Outcome:
    chosen = AllocationSetting.from_document(json.loads(setting))
    research = ResearchSettings.from_json(settings)
    split, open_data = open_prediction_period(load_data(), as_of, predictions, start, research)
    end = open_data.last_day
    specs = make_allocation_specs(
        chosen,
        predictions=predictions,
        horizon_days=horizon_days,
        research=research,
        is_calibrated=is_calibrated,
        experiment_id=experiment_id,
        trial_count=trial_count,
        model_days=model_days,
        answer_days=answer_days,
    )
    benchmark = run_benchmark(open_data, start, end)
    if chosen.rule == "grpo":
        if folder is None:
            raise ValueError("a GRPO trial needs its folder")
        try:
            summary, account_lines = run_grpo_trial(
                data=open_data,
                portfolios=specs,
                setting=chosen,
                research=research,
                split=split,
                start=start,
                end=end,
                horizon_days=horizon_days,
                benchmark=benchmark,
                folder=Path(folder),
                stop_at=stop_at,
            )
        except TrainingPaused:
            return _Outcome(paused=True)
        return _Outcome(summary=summary, account_lines=account_lines)
    fills = research.fills()
    trading_days = open_data.trading_days()

    def roll(used: AllocationSetting, fill: FillModel) -> AllocationResult:
        clock = DecisionClock()
        return run_allocation(
            data=open_data,
            portfolios=[spec for spec in specs if spec.name in used.run_portfolios],
            rule=used.build_rule(trading_days, clock.today),
            start=start,
            end=end,
            initial_cash=research.initial_cash,
            cost_model=research.cost_model,
            costs=research.trade_costs,
            skip_threshold=research.skip_threshold,
            annualization=research.annualization,
            rebalance_days=chosen.rebalance_days,
            settings_days=chosen.settings_days,
            risk_aversion=chosen.risk_aversion,
            benchmark=benchmark,
            keep_history=False,
            fill=fill,
            clock=clock,
            watch=used.trial,
        )

    results = [roll(chosen, fill) for fill in fills]
    summary = summarize_allocation(results[0], split=split, rule=chosen.rule, block_days=chosen.rebalance_days)
    add_fill_spread(
        summary["allocation"],  # type: ignore[arg-type]
        fills,
        [result.lines for result in results],
        block_days=chosen.rebalance_days,
    )
    summary["allocation"]["index_excess"] = measure_index_excess(  # type: ignore[index]
        [result.lines for result in results], open_data, block_days=chosen.rebalance_days
    )
    if chosen.trial is not None and chosen.exploration is not None:
        # 뺀 쪽은 들어오기 바로 앞의 설정 그대로 같은 첫 체결 씨앗으로 굴린다.
        accounts = compare_accounts(
            results[0].lines,
            roll(chosen.without_trial(), fills[0]).lines,
            trial=chosen.trial,
            entered_on=chosen.exploration.entered_on,  # type: ignore[arg-type]
            trading_days=trading_days,
            left=chosen.exploration.left,
        )
        summary["allocation"]["exploration_days"] = accounts.to_document()  # type: ignore[index]
    return _Outcome(
        summary=summary,
        account_lines=tuple(line_document(line) for line in results[0].lines),
    )


def make_allocation_specs(
    setting: AllocationSetting,
    *,
    predictions: PredictionTable,
    horizon_days: int,
    research: ResearchSettings,
    is_calibrated: bool,
    experiment_id: str,
    trial_count: int,
    model_days: dict[date, date] | None,
    answer_days: int,
    expanded_close: tuple[date, Mapping[Instrument, float]] | None = None,
) -> list[PortfolioSpec]:
    """운용 설정의 포트폴리오마다 함께 굴릴 명세를 만든다. 운용 시도와 그날의 목표가 함께 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    expanded = None
    if expanded_close is not None:
        day, values = expanded_close
        expanded = PredictionTable(
            prediction_name=predictions.prediction_name,
            days={**predictions.days, day: values},
            order=None if predictions.order is None else {**predictions.order, day: values},
        )
    specs = []
    for name, choice in setting.run_portfolios.items():
        strategy = choice.build(horizon_days)
        if expanded is not None and expanded_close is not None and strategy.uses_forecast:
            used, expanded_day = expanded, expanded_close[0]
        else:
            used, expanded_day = predictions, None
        specs.append(
            PortfolioSpec(
                name=name,
                make=partial(_make_portfolio, used, horizon_days, research, strategy, is_calibrated, expanded_day),
                settings=dict(strategy.settings),
                report={
                    "recipe": make_recipe(
                        strategy,
                        experiment=experiment_id,
                        horizon_days=horizon_days,
                        is_calibrated=is_calibrated,
                        parameters=dict(choice.parameters),
                    ),
                    "trial_count": trial_count,
                },
                model_days=model_days,
                answer_days=answer_days,
                predictions=used.days if strategy.uses_forecast else None,
            )
        )
    return specs


def _make_portfolio(
    predictions: PredictionTable,
    horizon_days: int,
    settings: ResearchSettings,
    strategy: object,
    is_calibrated: bool,
    expanded_day: date | None,
    chosen: dict[str, object],
) -> list[object]:
    """하이퍼파라미터의 값으로 포트폴리오 하나의 몫들을 만든다."""
    return make_portfolio_strategies(
        predictions, horizon_days, settings, strategy.with_settings(chosen),
        is_calibrated=is_calibrated, expanded_day=expanded_day,
    )


def _run_alpha_screening(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    request: str,
    references: str = "[]",
    tool_columns_dir: str = "",
) -> _Outcome:
    chosen = ScreeningRequest.from_document(json.loads(request))
    alphas, features = reference_inputs(json.loads(references))
    columns = read_tool_columns(tool_columns_dir, [*chosen.alphas, *features])
    run = run_screening(
        data=load_data(),
        as_of=as_of,
        alphas=chosen.alphas,
        target=chosen.target,
        settings=ResearchSettings.from_json(settings),
        make_pairs=chosen.make_pairs,
        references=alphas,
        reference_features=features,
        tool_columns=columns,
    )
    return _Outcome(summary=summarize_screening(run))


def _exit_with_parent() -> None:
    """부른 쪽이 끝나면 이 프로세스도 끝낸다. 결과를 받을 곳이 없는데 오래 도는 것을 막는다."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        # 신호를 받아 정리하는 대신 부모의 끝을 기다리면, SIGKILL처럼 처리할 수 없는 때도 안다.
        parent.join()
        os._exit(1)


def _describe(error: Exception) -> str:
    text = f"{type(error).__name__}: {error}"
    # UTF-8로 쓸 수 없는 글자가 있으면 기록을 쓰다가 실패한다.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")
