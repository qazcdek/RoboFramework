"""실험 하나를 새 프로세스에서 돌리고 결과를 시도 기록에 남긴다.

@doc: knowledge/semantic/design/Experiments.md#5-실행기
"""

import multiprocessing
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from multiprocessing.connection import Connection
from typing import cast

from roboframework.backtest import DailyMarketData, ResearchSettings, run_walk_forward
from roboframework.features import PartKind, find_part
from roboframework.market import Market, require_aware
from roboframework.models import (
    Architecture,
    DeviceError,
    Experiment,
    experiment_from_json,
    experiment_to_json,
)
from roboframework.models.architecture import choose_architecture_device

from .journal import Attempt, ExperimentJournal, Proposal, quarter_at
from .summary import summarize

type LoadData = Callable[[], DailyMarketData]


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
        number = self._journal.begin(proposal, self._settings, started_at)
        began = time.monotonic()
        result, error = self._run_process(proposal, started_at)
        self._journal.finish(
            number,
            finished_at=self._clock(),
            seconds=round(time.monotonic() - began, 3),
            result=result,
            error=error,
        )
        return self._journal.read(number)

    def _run_process(
        self, proposal: Proposal, started_at: datetime
    ) -> tuple[dict[str, object] | None, str | None]:
        """결과와 오류 가운데 하나."""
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
            ),
        )
        try:
            process.start()
            # 이쪽의 것을 닫아야, 프로세스가 말없이 죽었을 때 기다리지 않고 끝을 안다.
            sender.close()
            try:
                result, error = receiver.recv()
            except EOFError:
                process.join()
                return None, f"the process ended without a result, exit code {process.exitcode}"
            process.join()
            return result, error
        except KeyboardInterrupt:
            process.terminate()
            raise
        except Exception as problem:
            # 시세를 여는 함수를 새 프로세스로 넘기지 못하는 때다.
            return None, _describe(problem)
        finally:
            receiver.close()


def _require_device(experiment: Experiment) -> None:
    """설정 실수가 실패한 시도로 세어져 우연의 기준을 올리지 않게, 적기 전에 장치를 확인한다."""
    architecture = find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    try:
        choose_architecture_device(cast(Architecture, architecture))
    except (ImportError, ValueError) as error:
        raise DeviceError(f"cannot choose a device: {error}") from error


def _work(
    sender: Connection, load_data: LoadData, as_of: date, experiment: str, settings: str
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
        outcome = (summarize(result), None)
    except Exception as error:
        outcome = (None, _describe(error))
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
