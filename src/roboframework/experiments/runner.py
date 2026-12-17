"""실험 하나를 새 프로세스에서 돌리고 결과를 시도 기록에 남긴다.

@doc: knowledge/semantic/design/Experiments.md#5-실행기
"""

import multiprocessing
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from datetime import UTC, date, datetime
from multiprocessing.connection import Connection
from typing import cast

from roboframework.backtest import (
    DailyMarketData,
    PredictionTable,
    ResearchSettings,
    combine_predictions,
    compare_predictions,
    run_predictions,
    run_walk_forward,
)
from roboframework.features import PartKind, find_part
from roboframework.market import Market, require_aware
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

from .combination import load_members
from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at
from .prediction_file import DailyValues
from .summary import summarize, summarize_agreement, summarize_predictions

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
    prediction_name: str | None = None
    predictions: DailyValues | None = None
    returns: DailyValues | None = None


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
    ) -> None:
        if not isinstance(journal, ExperimentJournal):
            raise TypeError(f"journal must be ExperimentJournal, got {type(journal).__name__}")
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if not callable(load_data):
            raise TypeError("load_data must be callable")
        self._journal = journal
        self._settings = settings
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))

    def run(self, proposal: Proposal) -> Attempt:
        """실험을 돌려 시도를 돌려준다. 같은 조건으로 이미 성공했으면 돌리지 않고 그것을 준다.

        고른 장치를 쓸 수 없으면 DeviceError, 예측의 크기를 맞추는지가 연구 설정과 다르면
        ValueError를 내고 시도를 적지 않는다.
        """
        _require_experiment(proposal)
        self._settings.require_calibration_choice(proposal.experiment)
        started_at = require_aware(self._clock(), "clock")
        done = self._find_result(proposal, started_at)
        if done is not None:
            return done
        _require_device(proposal.experiment)
        return self._record(proposal, started_at, self._experiment_work(proposal, started_at))[0]

    def combine(self, numbers: Sequence[int], *, reason: str, proposed_by: str) -> Attempt:
        """이미 성공한 시도들의 예측을 학습 없이 합쳐 시도 하나로 평가한다.

        같은 실험들을 같은 조건으로 이미 합쳤으면 그 시도를 준다. 합칠 수 없는 시도면 시도를
        적지 않고 ValueError를 낸다.
        """
        started_at = require_aware(self._clock(), "clock")
        members = load_members(self._journal, numbers, self._settings, quarter_at(started_at))
        proposal = Proposal(
            experiment=members.combination, reason=reason, proposed_by=proposed_by
        )
        done = self._find_result(proposal, started_at)
        if done is not None:
            return done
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
                    {day: table.on(day) for day in returns}, returns
                ).mean,
            },
        }
        work = partial(
            _run_combination,
            self._load_data,
            _korean_day(started_at),
            self._settings.to_json(),
            prediction_name=table.prediction_name,
            predictions=_plain(table.days),
            returns=returns,
            horizon_days=members.horizon_days,
            start=members.start,
            details=details,
        )
        return self._record(proposal, started_at, work)[0]

    def compare_calibration(self, proposal: Proposal) -> CalibrationComparison:
        """예측의 크기를 맞추지 않은 것과 맞춘 것을 차례로 돌려 오차를 견준다.

        이미 성공한 시도는 새로 세지 않고 예측만 다시 얻는다.
        """
        _require_experiment(proposal)
        started_at = require_aware(self._clock(), "clock")
        plain = replace(proposal, experiment=replace(proposal.experiment, calibration=None))
        calibrated = replace(
            proposal,
            experiment=replace(proposal.experiment, calibration=EVIDENCE),
            parent=plain.experiment.id,
        )
        _require_device(proposal.experiment)
        attempt, ours = self._record_or_repeat(plain, started_at)
        if attempt.status is not AttemptStatus.SUCCEEDED:
            return CalibrationComparison(
                plain=attempt,
                calibrated=None,
                plain_matches_record=True,
                calibrated_matches_record=True,
                t_value=None,
            )
        other, theirs = self._record_or_repeat(calibrated, started_at)
        t_value = None
        if other.status is AttemptStatus.SUCCEEDED:
            try:
                # 물려받을 종목을 고른 날과 정답이 없는 날의 예측은 견줄 것이 없다.
                t_value = compare_errors(
                    {day: theirs.predictions[day] for day in theirs.returns},
                    {day: ours.predictions[day] for day in ours.returns},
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
        self, proposal: Proposal, started_at: datetime
    ) -> tuple[Attempt, _Outcome]:
        """이미 성공한 시도가 있으면 시도를 적지 않고 다시 돌린다."""
        done = self._find_result(proposal, started_at)
        work = self._experiment_work(proposal, started_at)
        if done is None:
            return self._record(proposal, started_at, work)
        outcome = self._run_process(work)
        if outcome.error is not None:
            raise RuntimeError(f"cannot repeat attempt {done.number}: {outcome.error}")
        return done, outcome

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
        )

    def _record(
        self, proposal: Proposal, started_at: datetime, work: "_Work"
    ) -> tuple[Attempt, _Outcome]:
        number = self._journal.begin(proposal, self._settings, started_at)
        began = time.monotonic()
        outcome = self._run_process(work)
        seconds = round(time.monotonic() - began, 3)
        if outcome.error is None:
            self._journal.save_predictions(
                number,
                PredictionTable(
                    prediction_name=outcome.prediction_name, days=outcome.predictions
                ),
                outcome.returns,
            )
        self._journal.finish(
            number,
            finished_at=self._clock(),
            seconds=seconds,
            result=outcome.summary,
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


def _korean_day(moment: datetime) -> date:
    return moment.astimezone(Market.KR.timezone).date()


def _plain(values: DailyValues) -> DailyValues:
    """읽기 전용 매핑은 프로세스 사이로 넘길 수 없어 dict로 옮긴다."""
    return {day: dict(row) for day, row in values.items()}


def _require_device(experiment: Experiment) -> None:
    """설정 실수가 실패한 시도로 세어져 우연의 기준을 올리지 않게, 적기 전에 장치를 확인한다."""
    architecture = find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    try:
        choose_architecture_device(cast(Architecture, architecture))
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
    load_data: LoadData, as_of: date, settings: str, *, experiment: str
) -> _Outcome:
    result = run_walk_forward(
        data=load_data(),
        as_of=as_of,
        experiment=experiment_from_json(experiment),
        settings=ResearchSettings.from_json(settings),
    )
    return _Outcome(
        summary=summarize(result),
        prediction_name=result.predictions.prediction_name,
        predictions=_plain(result.predictions.days),
        returns=_plain(result.returns),
    )


def _run_combination(
    load_data: LoadData,
    as_of: date,
    settings: str,
    *,
    prediction_name: str,
    predictions: DailyValues,
    returns: DailyValues,
    horizon_days: int,
    start: date,
    details: dict[str, object],
) -> _Outcome:
    table = PredictionTable(prediction_name=prediction_name, days=predictions)
    run = run_predictions(
        data=load_data(),
        as_of=as_of,
        predictions=table,
        horizon_days=horizon_days,
        start=start,
        settings=ResearchSettings.from_json(settings),
    )
    return _Outcome(
        summary=summarize_predictions(run, table) | details,
        prediction_name=prediction_name,
        predictions=predictions,
        returns=returns,
    )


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
