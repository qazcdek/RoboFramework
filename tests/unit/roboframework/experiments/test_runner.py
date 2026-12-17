"""실험 실행기와 명령: 새 프로세스에서 끝까지 돌기, 실패, 죽은 프로세스, 다시 제안하기.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.backtest import ResearchSettings, StoredDailyMarketData, run_walk_forward
from roboframework.experiments import (
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    Proposal,
    summarize,
)
from roboframework.experiments.cli import main
from roboframework.models import write_experiment

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)


@pytest.fixture
def make(data_dir: Path, settings: ResearchSettings, tmp_path: Path) -> Callable:
    """저장소의 시세로 실험하는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build(load_data: object = None) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=settings,
            load_data=load_data
            or functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: NOW,
        )

    return build


def _propose(experiment: object) -> Proposal:
    return Proposal(experiment=experiment, reason="기준 실험", proposed_by="user")


def test_experiment_runs_in_a_new_process(
    make: Callable,
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
) -> None:
    """저장소의 시세로 끝까지 돌고, 같은 실험을 다시 제안하면 돌리지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    attempt = make().run(_propose(experiment()))

    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    assert attempt.seconds > 0
    # 이 프로세스에서 직접 돌린 것과 같은 값이 파일에 남는다.
    direct = summarize(
        run_walk_forward(
            data=StoredDailyMarketData(data_dir, end=date(2025, 1, 10)),
            as_of=date(2025, 1, 10),
            experiment=experiment(),
            settings=settings,
        )
    )
    assert attempt.result == json.loads(json.dumps(direct))
    comparison = attempt.result["comparison"]
    assert attempt.adjusted_sharpe == comparison["adjusted_sharpe"]
    assert comparison["references"].keys() == {"kospi", "equal_weight", "low_volatility"}
    assert comparison["references"]["low_volatility"].keys() == {
        "total_return",
        "metrics",
        "adjusted_sharpe",
        "excess_correlation",
    }
    assert comparison["metrics"].keys() == comparison["references"]["kospi"]["metrics"].keys()
    fold = attempt.result["folds"][0]
    for name in ("training", "validation"):
        selection = fold[name]["selection"]
        assert selection["gap"] == pytest.approx(
            selection["predicted_return"] - selection["actual_return"]
        )

    again = make(load_data=os.abort).run(_propose(experiment(seed=5)))
    assert again == attempt
    assert ExperimentJournal(tmp_path / "journal").count() == 1


def test_failures_are_recorded_and_can_be_retried(
    make: Callable, experiment: Callable, tmp_path: Path
) -> None:
    """오류, 말없이 죽은 프로세스, 넘길 수 없는 함수가 실패로 남고 다시 돌리면 새 시도다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    journal = ExperimentJournal(tmp_path / "journal")
    proposal = _propose(experiment(training_days=200))
    failed = make().run(proposal)
    assert failed.status is AttemptStatus.FAILED
    assert failed.error.startswith("ValueError: ") and "too short" in failed.error

    killed = make(load_data=functools.partial(os._exit, 9)).run(proposal)
    assert killed.status is AttemptStatus.FAILED
    assert "exit code 9" in killed.error

    unsendable = make(load_data=lambda: None).run(proposal)
    assert unsendable.status is AttemptStatus.FAILED
    assert [item.number for item in journal.attempts()] == [1, 2, 3]


def test_attempt_is_written_before_the_experiment(
    make: Callable, experiment: Callable, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """사용자가 멈추면 시도가 끝나지 않은 것으로 남는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    journal = ExperimentJournal(tmp_path / "journal")

    def stop(*_: object) -> None:
        assert journal.count() == 1
        raise KeyboardInterrupt

    runner = make()
    monkeypatch.setattr(runner, "_run_process", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.run(_propose(experiment()))
    (attempt,) = journal.attempts()
    assert attempt.status is AttemptStatus.UNFINISHED


_PARENT = """
import os, sys, time
from decimal import Decimal
from pathlib import Path
from roboframework.backtest import ResearchSettings
from roboframework.experiments import ExperimentJournal, ExperimentRunner, Proposal
from roboframework.models import read_experiment

def load():
    Path("child.tmp").write_text(str(os.getpid()))
    os.replace("child.tmp", "child")
    time.sleep(600)

if __name__ == "__main__":
    ExperimentRunner(
        journal=ExperimentJournal("journal"),
        settings=ResearchSettings.from_json(Path("settings.json").read_text()),
        load_data=load,
    ).run(Proposal(experiment=read_experiment("experiment.json"), reason="x", proposed_by="user"))
"""


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGKILL])
def test_child_ends_with_its_parent(
    experiment: Callable, settings: ResearchSettings, tmp_path: Path, sent: signal.Signals
) -> None:
    """부른 쪽이 죽으면 실험의 프로세스도 끝나고, 시도는 끝나지 않은 것으로 남는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    (tmp_path / "parent.py").write_text(_PARENT, encoding="utf-8")
    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    write_experiment(experiment(), tmp_path / "experiment.json")
    parent = subprocess.Popen([sys.executable, "parent.py"], cwd=tmp_path)
    child = None
    try:
        _wait_until((tmp_path / "child").exists)
        child = int((tmp_path / "child").read_text())
        assert not _is_gone(child)
        parent.send_signal(sent)
        assert parent.wait(20) == -sent
        _wait_until(lambda: _is_gone(child))
    finally:
        parent.kill()
        parent.wait()
        if child is not None and not _is_gone(child):
            os.kill(child, signal.SIGKILL)
    (attempt,) = ExperimentJournal(tmp_path / "journal").attempts()
    assert attempt.status is AttemptStatus.UNFINISHED


class TestCommand:
    """실험 파일 하나를 돌리고 순위를 보는 명령.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """

    @pytest.fixture
    def arguments(self, settings: ResearchSettings, tmp_path: Path) -> list[str]:
        """두 명령에 함께 쓰는 인자."""
        (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
        return [
            "--journal-dir",
            str(tmp_path / "journal"),
            "--settings",
            str(tmp_path / "settings.json"),
        ]

    def test_file_is_run_and_ranked(
        self,
        arguments: list[str],
        experiment: Callable,
        data_dir: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
    ) -> None:
        path = tmp_path / "experiment.json"
        write_experiment(experiment(), path)
        run = ["run", str(path), *arguments, "--data-dir", str(data_dir), "--reason", "기준"]

        assert main(run) == 0
        attempt = json.loads(capsys.readouterr().out)
        assert (attempt["status"], attempt["proposed_by"]) == ("succeeded", "user")

        assert main(["ranking", *arguments]) == 0
        ranking = json.loads(capsys.readouterr().out)
        assert ranking["trial_count"] == 1
        assert ranking["chance_threshold"] == pytest.approx(1.645, abs=1e-3)
        (row,) = ranking["attempts"]
        assert row["experiment_id"] == experiment().id
        assert row["beats_chance"] is (row["adjusted_sharpe"] > ranking["chance_threshold"])

    def test_failed_experiment_returns_one(
        self, arguments: list[str], experiment: Callable, tmp_path: Path
    ) -> None:
        path = tmp_path / "experiment.json"
        write_experiment(experiment(), path)
        empty = str(tmp_path / "empty")
        assert main(["run", str(path), *arguments, "--data-dir", empty, "--reason", "x"]) == 1
        assert ExperimentJournal(tmp_path / "journal").count() == 1

    def test_wrong_files_are_not_attempts(
        self, arguments: list[str], data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        (tmp_path / "wrong.json").write_text("{}")
        for name in ("wrong.json", "missing.json"):
            run = ["run", str(tmp_path / name), *arguments, "--data-dir", str(data_dir)]
            assert main([*run, "--reason", "x"]) == 2
            assert capsys.readouterr().err.startswith("error: ")
        assert ExperimentJournal(tmp_path / "journal").count() == 0

    def test_broken_record_is_named_in_a_short_error(
        self,
        arguments: list[str],
        experiment: Callable,
        data_dir: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
    ) -> None:
        path = tmp_path / "experiment.json"
        write_experiment(experiment(), path)
        broken = tmp_path / "journal" / "000001" / "proposal.json"
        broken.parent.mkdir(parents=True)
        broken.write_text('{"format_version": 1}')
        run = ["run", str(path), *arguments, "--data-dir", str(data_dir), "--reason", "x"]
        for command in (run, ["ranking", *arguments]):
            assert main(command) == 2
            captured = capsys.readouterr()
            assert captured.out == ""
            assert captured.err.startswith(f"error: cannot read {broken}: ")
            assert captured.err.count("\n") == 1
        assert ExperimentJournal(tmp_path / "journal").count() == 1
