"""실험 하나를 새 프로세스에서 돌리고 결과를 시도 기록에 남긴다.

@doc: knowledge/semantic/design/Experiments.md#5-실행기
"""

import multiprocessing
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from multiprocessing.connection import Connection
from typing import cast

from roboframework.backtest import DailyMarketData, ResearchSettings, run_walk_forward
from roboframework.features import PartKind, find_part
from roboframework.market import Instrument, Market, require_aware
from roboframework.models import (
    Architecture,
    DeviceError,
    Experiment,
    compare_errors,
    experiment_from_json,
    experiment_to_json,
)
from roboframework.models.architecture import choose_architecture_device
from roboframework.models.calibration import EVIDENCE

from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at
from .summary import summarize

type LoadData = Callable[[], DailyMarketData]
type _DailyValues = Mapping[date, Mapping[Instrument, float]]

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
    predictions: _DailyValues | None = None
    returns: _DailyValues | None = None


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

        고른 장치를 쓸 수 없으면 시도를 적지 않고 DeviceError를 낸다.
        """
        started_at = require_aware(self._clock(), "clock")
        done = self._journal.find_result(
            proposal.experiment.id, self._settings.id, quarter_at(started_at)
        )
        if done is not None:
            return done
        _require_device(proposal.experiment)
        return self._record(proposal, started_at)[0]

    def compare_calibration(self, proposal: Proposal) -> CalibrationComparison:
        """예측의 크기를 맞추지 않은 것과 맞춘 것을 차례로 돌려 오차를 견준다.

        이미 성공한 시도는 새로 세지 않고 예측만 다시 얻는다.
        """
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
                t_value = compare_errors(
                    theirs.predictions,
                    ours.predictions,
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
        done = self._journal.find_result(
            proposal.experiment.id, self._settings.id, quarter_at(started_at)
        )
        if done is None:
            return self._record(proposal, started_at, keeps_values=True)
        outcome = self._run_process(proposal, started_at, keeps_values=True)
        if outcome.error is not None:
            raise RuntimeError(f"cannot repeat attempt {done.number}: {outcome.error}")
        return done, outcome

    def _record(
        self, proposal: Proposal, started_at: datetime, *, keeps_values: bool = False
    ) -> tuple[Attempt, _Outcome]:
        number = self._journal.begin(proposal, self._settings, started_at)
        began = time.monotonic()
        outcome = self._run_process(proposal, started_at, keeps_values=keeps_values)
        self._journal.finish(
            number,
            finished_at=self._clock(),
            seconds=round(time.monotonic() - began, 3),
            result=outcome.summary,
            error=outcome.error,
        )
        return self._journal.read(number), outcome

    def _run_process(
        self, proposal: Proposal, started_at: datetime, *, keeps_values: bool
    ) -> _Outcome:
        """새 프로세스에서 돌린다. keeps_values면 검증 구간의 예측과 실제도 받는다."""
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(
            target=_work,
            args=(
                sender,
                self._load_data,
                started_at.astimezone(Market.KR.timezone).date(),
                experiment_to_json(proposal.experiment),
                self._settings.to_json(),
                keeps_values,
            ),
        )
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


def _work(
    sender: Connection,
    load_data: LoadData,
    as_of: date,
    experiment: str,
    settings: str,
    keeps_values: bool,
) -> None:
    """새 프로세스에서 실험을 돌려 요약이나 오류를 보낸다."""
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        result = run_walk_forward(
            data=load_data(),
            as_of=as_of,
            experiment=experiment_from_json(experiment),
            settings=ResearchSettings.from_json(settings),
        )
        outcome = _Outcome(summary=summarize(result))
        if keeps_values:
            # 읽기 전용 매핑은 프로세스 사이로 넘길 수 없다.
            outcome = replace(
                outcome,
                predictions={day: dict(result.predictions.on(day)) for day in result.returns},
                returns={day: dict(row) for day, row in result.returns.items()},
            )
    except Exception as error:
        outcome = _Outcome(error=_describe(error))
    sender.send(outcome)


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
