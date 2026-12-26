"""실험 실행기와 명령: 새 프로세스에서 끝까지 돌기, 실패, 죽은 프로세스, 다시 제안하기.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    MissingIndexError,
    ResearchSettings,
    StoredDailyMarketData,
    make_live_targets,
    run_walk_forward,
)
from roboframework.experiments import (
    AllocationSetting,
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
    Proposal,
    summarize,
)
from roboframework.experiments.cli import main
from roboframework.experiments.targets import (
    RefusalReason,
    TargetsRefused,
    choose_attempt,
)
from roboframework.features import PartChoice
from roboframework.market import Market
from roboframework.models import Experiment, compare_errors, write_experiment
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
)
from roboframework.storage.backfill import BackfillStatus, BackfillStatusLog
from tests.unit.roboframework.backtest.test_stored_data import _bar

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
MOMENTUM = PartChoice("momentum", {"days": 4, "skip_days": 1})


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
        "blocked_buy_count",
        "blocked_sell_count",
    }
    assert comparison["blocked_buy_count"] == comparison["blocked_sell_count"] == 0
    assert comparison["metrics"].keys() == comparison["references"]["kospi"]["metrics"].keys()
    fold = attempt.result["folds"][0]
    for name in ("training", "validation"):
        selection = fold[name]["selection"]
        assert selection["gap"] == pytest.approx(
            selection["predicted_return"] - selection["actual_return"]
        )

    assert fold["training_device"] == fold["inference_device"] == {
        "device": "cpu",
        "requested": "auto",
        "note": "this architecture has no GPU version",
    }

    again = make(load_data=os.abort).run(_propose(experiment(seed=5)))
    assert again == attempt
    assert ExperimentJournal(tmp_path / "journal").count() == 1


def test_calibration_is_compared_without_counting_twice(
    make: Callable,
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    in_process: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """두 시도를 적고 직접 계산한 t값과 같으며, 다시 견줘도 시도가 늘지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    plain = experiment(training_days=90)
    calibrated = experiment(training_days=90, calibration="evidence")
    # 한쪽은 이미 돌린 시도다.
    first = make().run(_propose(plain))
    found = make().compare_calibration(_propose(calibrated))

    assert found.plain == first
    assert (found.plain_matches_record, found.calibrated_matches_record) == (True, True)
    assert found.calibrated.status is AttemptStatus.SUCCEEDED, found.calibrated.error
    assert found.calibrated.experiment_id == calibrated.id
    assert found.calibrated.parent == plain.id
    off, on = (
        run_walk_forward(
            data=StoredDailyMarketData(data_dir, end=date(2025, 1, 10)),
            as_of=date(2025, 1, 10),
            experiment=one,
            settings=settings,
        )
        for one in (plain, calibrated)
    )
    expected = compare_errors(
        {day: on.predictions.on(day) for day in on.returns},
        {day: off.predictions.on(day) for day in off.returns},
        off.returns,
        horizon_days=5,
    )
    assert found.t_value == pytest.approx(expected)
    assert found.passes is (expected <= 1)

    fold = found.calibrated.result["folds"][0]
    assert fold["calibration"]["market"]["average"] == on.folds[0].calibration.market.average
    assert fold["calibration"]["slope"] == on.folds[0].calibration_slope
    assert {"kept_share", "error"} <= fold["calibration"]["market"].keys()
    assert {"low_scale", "high_scale", "scale_t", "bend_t"} <= fold["calibration"]["stock"].keys()
    assert first.result["folds"][0]["calibration"] is None
    assert fold["is_universe_changed"] is False
    assert first.result["folds"][0]["kelly"] is None
    assert fold["kelly"][0]["day"] == on.folds[0].kelly[0].day.isoformat()
    assert fold["kelly"][0]["upper"] == on.folds[0].kelly[0].upper
    assert [item["raw_upper"] for item in fold["kelly"]] == [item.raw_upper for item in on.folds[0].kelly]

    journal = ExperimentJournal(tmp_path / "journal")
    assert journal.count() == 2
    assert make().compare_calibration(_propose(plain)) == found
    assert journal.count() == 2

    # 기록된 것과 지금의 예측이 다르면 알린다.
    path = tmp_path / "journal" / "000002" / "result.json"
    content = json.loads(path.read_text())
    content["result"]["prediction_fingerprint"] = "0" * 64
    path.write_text(json.dumps(content))
    changed = make().compare_calibration(_propose(plain))
    assert (changed.plain_matches_record, changed.calibrated_matches_record) == (True, False)
    # 죽는 프로세스는 실제로 띄운다.
    monkeypatch.undo()
    with pytest.raises(RuntimeError, match="cannot repeat attempt 1"):
        make(load_data=functools.partial(os._exit, 9)).compare_calibration(_propose(plain))
    assert journal.count() == 2


def test_calibration_is_not_run_when_the_plain_one_fails(
    make: Callable, experiment: Callable, tmp_path: Path
) -> None:
    """앞의 것이 실패하면 뒤의 것은 돌리지 않고, 만들 수 없는 실험은 시도로 적지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    journal = ExperimentJournal(tmp_path / "journal")
    with pytest.raises(ValueError, match="training_days"):
        make().compare_calibration(_propose(experiment()))
    assert journal.count() == 0
    failing = make(load_data=functools.partial(os._exit, 9))
    found = failing.compare_calibration(_propose(experiment(training_days=90)))
    assert found.plain.status is AttemptStatus.FAILED
    assert (found.calibrated, found.t_value, found.passes) == (None, None, None)
    assert journal.count() == 1


@pytest.mark.usefixtures("in_process")
def test_calibration_choice_is_checked_before_counting(
    make: Callable, experiment: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """구조마다 정한 것과 다르게 크기를 맞추는 실험은 시도로 세지 않는다. 견주기는 예외다.

    @doc: knowledge/semantic/design/Experiments.md#51-실험-하나-돌리기
    """
    journal = ExperimentJournal(tmp_path / "journal")
    calibrated = experiment(training_days=90, calibration="evidence")
    with pytest.raises(ValueError, match="turn calibration off"):
        make().run(_propose(calibrated))
    assert journal.count() == 0
    found = make().compare_calibration(_propose(calibrated))
    assert (found.plain.is_calibrated, found.calibrated.is_calibrated) == (False, True)
    assert journal.count() == 2
    # 견주느라 이미 성공한 시도가 있어도 정한 것과 다르면 주지 않는다.
    with pytest.raises(ValueError, match="turn calibration off"):
        make().run(_propose(calibrated))


@pytest.mark.parametrize("horizon", [1, 5])
def test_short_horizons_run_to_the_end(
    make: Callable, experiment: Callable, tmp_path: Path, horizon: int
) -> None:
    """다음 날 시가에서 재는 1일과 5일 예측이 새 프로세스에서 끝까지 돌고 예측이 남는다.

    @doc: knowledge/semantic/design/Experiments.md#51-실험-하나-돌리기
    """
    target = PartChoice("forward_open_return", {"horizon_days": horizon})
    attempt = make().run(_propose(experiment(target=target, features=(MOMENTUM,))))
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    comparison = attempt.result["comparison"]
    assert comparison["choice_count"] == 40 + horizon - 1
    # 이 시세에는 비용이 없어 두 수익이 같다.
    assert comparison["gross_return"] == pytest.approx(comparison["total_return"])
    assert comparison["annual_cost"] == 0
    saved = ExperimentJournal(tmp_path / "journal").read_predictions(1)
    assert saved.table.fingerprint == attempt.result["prediction_fingerprint"]
    assert len([day for day in saved.table.days if day > max(saved.returns)]) == horizon + 1


def _boosted_trees(experiment: Callable) -> Experiment:
    trees = {
        "depth": 2,
        "feature_share": 1.0,
        "l2": 1.0,
        "learning_rate": 0.1,
        "max_trees": 10,
        "min_rows_per_leaf": 20,
        "row_share": 1.0,
    }
    return experiment(training_days=60, architecture=PartChoice("boosted_trees", trees))


def test_chosen_device_is_recorded(
    make: Callable, experiment: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """환경 변수로 고른 장치가 새 프로세스의 트리에 전해지고 구간마다 남는다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", "cpu")
    attempt = make().run(_propose(_boosted_trees(experiment)))
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    used = {"device": "cpu", "requested": "cpu", "note": "chosen by the user"}
    assert attempt.result["folds"]
    for fold in attempt.result["folds"]:
        assert fold["training_device"] == fold["inference_device"] == used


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

    def stop(*_: object, **__: object) -> None:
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

def announce():
    Path("child.tmp").write_text(str(os.getpid()))
    os.replace("child.tmp", "child")

def wait():
    announce()
    time.sleep(600)

def train_trees():
    import numpy, xgboost

    class Announce(xgboost.callback.TrainingCallback):
        def after_iteration(self, model, epoch, evals_log):
            if epoch == 0:
                announce()
            return False

    rows = numpy.random.default_rng(0).random((100_000, 20), dtype=numpy.float32)
    xgboost.train(
        {"max_depth": 10, "nthread": 1},
        xgboost.DMatrix(rows, rows[:, 0], nthread=1),
        1_000_000,
        callbacks=[Announce()],
    )

if __name__ == "__main__":
    ExperimentRunner(
        journal=ExperimentJournal("journal"),
        settings=ResearchSettings.from_json(Path("settings.json").read_text()),
        load_data={"wait": wait, "train_trees": train_trees}[sys.argv[1]],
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


@pytest.mark.parametrize("work", ["wait", "train_trees"])
@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGKILL])
def test_child_ends_with_its_parent(
    experiment: Callable,
    settings: ResearchSettings,
    tmp_path: Path,
    sent: signal.Signals,
    work: str,
) -> None:
    """부른 쪽이 죽으면 XGBoost가 계산하는 중이어도 실험의 프로세스가 끝나고, 시도는 남는다.

    @doc: knowledge/semantic/design/Experiments.md#5-실행기
    """
    (tmp_path / "parent.py").write_text(_PARENT, encoding="utf-8")
    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    write_experiment(experiment(), tmp_path / "experiment.json")
    parent = subprocess.Popen([sys.executable, "parent.py", work], cwd=tmp_path)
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
        assert row["training_devices"] == row["inference_devices"] == ["cpu"]
        assert ranking["devices_differ"] is False
        assert row["beats_chance"] is (row["adjusted_sharpe"] > ranking["chance_threshold"])

    @pytest.mark.usefixtures("in_process")
    def test_calibration_is_compared_from_one_file(
        self,
        arguments: list[str],
        experiment: Callable,
        data_dir: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
    ) -> None:
        for name, training_days in (("good.json", 90), ("short.json", 30)):
            write_experiment(experiment(training_days=training_days), tmp_path / name)
        options = [*arguments, "--reason", "크기", "--data-dir"]

        assert main(["compare-calibration", str(tmp_path / "short.json"), *options, "x"]) == 2
        assert "training_days" in capsys.readouterr().err
        good = ["compare-calibration", str(tmp_path / "good.json"), *options]
        assert main([*good, str(data_dir)]) == 0
        found = json.loads(capsys.readouterr().out)
        assert found["passes"] is (found["t_value"] <= 1)
        assert [found[name]["number"] for name in ("plain", "calibrated")] == [1, 2]
        # 이미 있는 시도를 다시 얻지 못하면 한 줄 오류다.
        assert main([*good, str(tmp_path / "empty")]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.startswith("error: cannot repeat attempt 1")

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

    @pytest.mark.parametrize("device", ["mps", "abacus"])
    def test_unusable_device_is_not_an_attempt(
        self,
        arguments: list[str],
        experiment: Callable,
        data_dir: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        device: str,
    ) -> None:
        # XGBoost는 어느 기계에서도 Mac의 GPU를 쓰지 못한다.
        monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", device)
        path = tmp_path / "experiment.json"
        write_experiment(_boosted_trees(experiment), path)
        run = ["run", str(path), *arguments, "--data-dir", str(data_dir), "--reason", "x"]
        assert main(run) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("error: ") and device in captured.err
        assert ExperimentJournal(tmp_path / "journal").count() == 0


class TestEarlyData:
    """2020년 앞의 날을 쓴 시도: 결과에 표시, 이전 결과를 다시 쓰지 않음, 순위에 들지 않음, 표시 없이는 세지 않음.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    @pytest.mark.usefixtures("in_process")
    def test_marked_and_kept_out_of_the_ranking(
        self, experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
    ) -> None:
        journal = ExperimentJournal(tmp_path / "journal")
        load = functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10))
        plain = ExperimentRunner(journal=journal, settings=settings, load_data=load, clock=lambda: NOW)
        normal = plain.run(_propose(experiment()))
        mark = {"start": "2019-12-02", "survivors_only": True, "accepted_survivors_only": True}
        early = ExperimentRunner(
            journal=journal, settings=settings, load_data=load, clock=lambda: NOW, early_data=mark
        )
        marked = early.run(_propose(experiment()))
        assert marked.number != normal.number and marked.result["early_data"] == mark
        assert "early_data" not in normal.result
        ranking = journal.ranking(settings.id, normal.quarter)
        assert [item.number for item in ranking.attempts] == [normal.number]
        assert ranking.trial_count == 2
        assert journal.find_result(normal.experiment_id, settings.id, normal.quarter) == normal
        with pytest.raises(ValueError, match="only run"):
            early.combine([normal.number], reason="x", proposed_by="user")
        # 표시된 시도를 다른 길로 넘기면 표시가 사라지므로, 길마다 까닭을 말하며 거부하고 세지 않는다.
        count = journal.count()
        with pytest.raises(ValueError, match="early_data"):
            plain.combine([normal.number, marked.number], reason="합치기", proposed_by="user")
        choice = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3})
        with pytest.raises(ValueError, match="early_data"):
            plain.compare_strategies(marked.number, [choice], reason="전략", proposed_by="user")
        allocations = ExperimentRunner(
            journal=journal, settings=settings, load_data=load, clock=lambda: NOW,
            allocations=ExperimentJournal(tmp_path / "allocations"),
        )  # fmt: skip
        setting = AllocationSetting(rule="equal_weight", portfolios={"top": choice})
        with pytest.raises(ValueError, match="early_data"):
            allocations.allocate(marked.number, setting, reason="운용", proposed_by="user")
        assert journal.count() == count
        assert ExperimentJournal(tmp_path / "allocations").count() == 0
        with pytest.raises(TargetsRefused, match="early_data") as refused:
            choose_attempt(journal, settings, date(2025, 1, 13), marked.number)
        assert refused.value.reason is RefusalReason.NO_ATTEMPT
        assert choose_attempt(journal, settings, date(2025, 1, 13), normal.number).attempt == normal
        assert marked.early_data == mark and normal.early_data is None

    def test_run_refuses_the_early_start_before_the_index_check(
        self, settings: ResearchSettings, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture,
    ) -> None:  # fmt: skip
        """run --early-start는 지수 검사와 시도 앞에서 거부하고, 기본 길은 지수를 2020-01-02부터 본다(M10-T3)."""
        from roboframework.experiments import cli

        seen: list[dict] = []

        def require(data_dir: Path, names: object, **options: object) -> None:
            seen.append(options)
            raise MissingIndexError("KOSPI200", "stop here")

        monkeypatch.setattr(cli, "require_stored_indexes", require)
        folder = tmp_path / "data"
        shutil.copytree(data_dir, folder)
        BackfillStatusLog(folder).write(
            Market.KR, BackfillStatus(first_day=date(2019, 12, 2), survivors_only=False, delisted_count=3)
        )
        (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
        path = tmp_path / "experiment.json"
        trend = PartChoice("market_trend", {"days": 5, "volatility_days": 10, "index": "KOSPI200"})
        write_experiment(
            Experiment(
                training_days=30, validation_days=30,
                universe=PartChoice("top_trading_value", {"days": 5, "size": 4}),
                features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), trend),
                target=PartChoice("forward_return", {"horizon_days": 5}),
                architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": True}),
            ),
            path,
        )  # fmt: skip
        common = [
            "run", str(path), "--journal-dir", str(tmp_path / "journal"), "--settings",
            str(tmp_path / "settings.json"), "--data-dir", str(folder), "--reason", "지수",
        ]  # fmt: skip
        assert main([*common, "--early-start", "2019-12-02"]) == 2
        assert seen == [] and "confirmation period" in capsys.readouterr().err
        assert main(common) == 2
        assert len(seen) == 1 and "start" not in seen[0]
        assert "stop here" in capsys.readouterr().err
        assert ExperimentJournal(tmp_path / "journal").count() == 0

    def test_homework_does_not_count_marked_attempts_as_tried(
        self, experiment: Callable, settings: ResearchSettings, tmp_path: Path
    ) -> None:
        from roboframework.experiments.homework import _tried

        journal = ExperimentJournal(tmp_path / "journal")
        mark = {"start": "2016-01-04", "survivors_only": False, "accepted_survivors_only": False}
        numbers = []
        plain = {"comparison": None, "whole": None, "folds": []}
        for days, result in ((30, plain), (31, plain | {"early_data": mark})):
            number = journal.begin(_propose(experiment(training_days=days)), settings, NOW)
            journal.finish(number, finished_at=NOW, seconds=1.0, result=result)
            numbers.append(number)
        assert _tried(journal) == {journal.read(numbers[0]).experiment_id}

    def test_the_mark_is_written_when_the_attempt_starts(
        self, experiment: Callable, settings: ResearchSettings, tmp_path: Path
    ) -> None:
        """끊긴 시도와 실패한 시도에도 표시가 남고, 숙제의 이미 해 본 실험에서 빠진다."""
        from roboframework.experiments.homework import _tried

        journal = ExperimentJournal(tmp_path / "journal")
        mark = {"start": "2016-01-04", "survivors_only": True, "accepted_survivors_only": True}
        stopped = journal.begin(_propose(experiment(training_days=30)), settings, NOW)
        marked = journal.begin(
            Proposal(experiment=experiment(training_days=31), reason="앞쪽", proposed_by="user", early_data=mark),
            settings, NOW,
        )  # fmt: skip
        assert journal.read(marked).early_data == mark and journal.read(stopped).early_data is None
        assert "early_data" not in json.loads((tmp_path / "journal" / f"{stopped:06d}" / "proposal.json").read_text())

        def broken() -> None:
            raise OSError("no data")

        failed = ExperimentRunner(
            journal=journal, settings=settings, load_data=broken, clock=lambda: NOW, early_data=mark
        ).run(_propose(experiment(training_days=32)))
        assert failed.status is AttemptStatus.FAILED and failed.early_data == mark
        assert _tried(journal) == {journal.read(stopped).experiment_id}

    def test_run_and_screen_refuse_the_early_start(
        self, settings: ResearchSettings, experiment: Callable, data_dir: Path, tmp_path: Path,
        capsys: pytest.CaptureFixture,
    ) -> None:  # fmt: skip
        (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
        path = tmp_path / "experiment.json"
        write_experiment(experiment(), path)
        run = [
            "run", str(path), "--journal-dir", str(tmp_path / "journal"), "--settings",
            str(tmp_path / "settings.json"), "--data-dir", str(data_dir), "--reason", "앞쪽",
            "--early-start", "2019-12-02", "--accept-survivors-only",
        ]  # fmt: skip
        assert main(run) == 2
        assert "confirmation period of the first layer" in capsys.readouterr().err
        assert ExperimentJournal(tmp_path / "journal").count() == 0
        request = tmp_path / "request.json"
        request.write_text("{}", encoding="utf-8")
        screen = [
            "screen", str(request), "--journal-dir", str(tmp_path / "journal"), "--settings",
            str(tmp_path / "settings.json"), "--data-dir", str(data_dir), "--reason", "앞쪽",
            "--early-start", "2019-12-02",
        ]  # fmt: skip
        assert main(screen) == 2
        assert "run and screen may not use --early-start" in capsys.readouterr().err
        assert not (tmp_path / "screenings").exists() or not any((tmp_path / "screenings").iterdir())

    def test_index_backfill_keeps_the_training_result(
        self, experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
    ) -> None:
        """지수와 금리만 2016년부터 채워도 기본 시세로 학습한 결과(예측과 성과)가 같다."""
        filled = tmp_path / "filled"
        shutil.copytree(data_dir, filled)
        calendar = (date(2016, 1, 4) + timedelta(days=n) for n in range(1458))
        old = [day for day in calendar if day.weekday() < 5 and day < date(2020, 1, 1)]
        store = IndexCloseStore(filled)
        for name, base in (("KOSPI", 1900), ("KOSPI200", 250), ("CD91", 1)):
            store.update(Market.KR, name, {day: Decimal(base) + Decimal(n % 7) for n, day in enumerate(old)})

        def result(folder: Path) -> dict:
            return summarize(
                run_walk_forward(
                    data=StoredDailyMarketData(folder, end=date(2025, 1, 10)),
                    as_of=date(2025, 1, 10),
                    experiment=experiment(),
                    settings=settings,
                )
            )

        assert result(data_dir) == result(filled)

    def test_stock_backfill_keeps_the_default_path(
        self, experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
    ) -> None:
        """종목의 원주가·수정주가까지 2019년에 채우고 표시를 남겨도, 기본 길의 시세, 학습 결과, 목표가 같다."""
        filled = tmp_path / "filled"
        shutil.copytree(data_dir, filled)
        end = date(2025, 1, 10)
        plain = StoredDailyMarketData(data_dir, end=end)
        first = plain.trading_days()[0]
        old = [date(2019, 12, 2) + timedelta(days=n) for n in range(30)]
        old = [day for day in old if day.weekday() < 5 and day < first]
        stocks = sorted(plain.quotes(first), key=lambda item: item.symbol)
        RawDailyBarStore(filled).update_backfill(
            Market.KR, {item: {day: _bar(item, day, 1000 + n) for n, day in enumerate(old)} for item in stocks}
        )
        AdjustedDailyBarStore(filled).update(
            Market.KR,
            {item: [AdjustedDay(day=day, bar=_bar(item, day, 900 + n)) for n, day in enumerate(old)] for item in stocks},
        )
        IndexCloseStore(filled).update(Market.KR, "KOSPI", {day: Decimal(2100) for day in old})
        IndexCloseStore(filled).update(Market.KR, "CD91", {day: Decimal("1.2") for day in old})
        BackfillStatusLog(filled).write(
            Market.KR, BackfillStatus(first_day=old[0], survivors_only=True, delisted_count=0)
        )
        early = StoredDailyMarketData(filled, start=old[0], end=end, early_days=True, accept_survivors_only=True)
        assert early.trading_days()[0] == old[0] and early.quotes(old[0]).keys() == set(stocks)
        refilled = StoredDailyMarketData(filled, end=end)
        assert refilled.trading_days() == plain.trading_days() and refilled.early_data is None
        for day in plain.trading_days()[:3] + plain.trading_days()[-3:]:
            assert refilled.quotes(day) == plain.quotes(day)
            assert refilled.risk_free_rate(day) == plain.risk_free_rate(day)

        def result(folder: Path) -> tuple:
            data = StoredDailyMarketData(folder, end=end)
            summary = summarize(run_walk_forward(data=data, as_of=end, experiment=experiment(), settings=settings))
            live = make_live_targets(data=data, close_day=data.trading_days()[-1], experiment=experiment(), settings=settings)
            return summary, dict(live.target.weights), live.predictions.fingerprint

        assert result(data_dir) == result(filled)
