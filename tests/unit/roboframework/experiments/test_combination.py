"""예측 합치기: 새 프로세스에서 평가하기, 다시 세지 않기, 합칠 수 없는 시도, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.backtest import (
    ResearchSettings,
    StoredDailyMarketData,
    combine_predictions,
    run_predictions,
)
from roboframework.experiments import (
    Attempt,
    AttemptStatus,
    Combination,
    ExperimentJournal,
    ExperimentRunner,
    Proposal,
    load_members,
)
from roboframework.experiments.cli import main
from roboframework.features import PartChoice
from roboframework.models import write_experiment
from roboframework.storage import StorageError

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
OTHER_FEATURES = (
    PartChoice("momentum", {"days": 4, "skip_days": 1}),
    PartChoice("trading_value", {"days": 5}),
)


@pytest.fixture
def make(data_dir: Path, settings: ResearchSettings, tmp_path: Path) -> Callable:
    """임시 기록 폴더에 시도를 남기는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build(load_data: object = None, used: ResearchSettings = settings) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=used,
            load_data=load_data
            or functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: NOW,
        )

    return build


def _run(runner: ExperimentRunner, experiment: object) -> Attempt:
    attempt = runner.run(Proposal(experiment=experiment, reason="기준", proposed_by="user"))
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    return attempt


def test_combination_is_one_more_attempt(
    make: Callable,
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
) -> None:
    """새 프로세스에서 저장한 예측만으로 평가한 값이 남고, 시도로 세며, 다시 합치면 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """
    first = _run(make(), experiment())
    # 검증 구간이 다른 실험도 겹치는 날로 합친다.
    second = _run(make(), experiment(features=OTHER_FEATURES, training_days=50))
    journal = ExperimentJournal(tmp_path / "journal")
    attempt = make().combine([2, 1], reason="둘을 합침", proposed_by="user")

    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    assert (attempt.number, attempt.members, attempt.is_calibrated) == (3, (1, 2), None)
    assert (first.members, first.is_calibrated) == ((), False)
    saved = [journal.read_predictions(number) for number in (1, 2, 3)]
    expected = combine_predictions([saved[0].table, saved[1].table])
    assert saved[2].table == expected
    assert attempt.result["prediction_fingerprint"] == expected.fingerprint
    start = max(
        date.fromisoformat(item.result["folds"][0]["validation_start"])
        for item in (first, second)
    )
    direct = run_predictions(
        data=StoredDailyMarketData(data_dir, end=date(2025, 1, 10)),
        as_of=date(2025, 1, 10),
        predictions=expected,
        horizon_days=5,
        start=start,
        settings=settings,
    )
    assert attempt.adjusted_sharpe == direct.comparison.adjusted_sharpe
    assert attempt.result["whole"]["start"] == start.isoformat()
    # 잠긴 구간과 그 앞의 간격의 예측은 어느 시도에도 없다.
    open_end = attempt.result["split"]["open_end"]
    assert {max(item.table.days).isoformat() for item in saved} == {open_end}

    agreement = attempt.result["agreement"]
    assert [item["number"] for item in agreement["members"]] == [1, 2]
    (pair,) = agreement["pairs"]
    assert pair["numbers"] == [1, 2]
    assert -1 <= pair["prediction_correlation"] < 1
    assert -1 <= pair["co_movement"] <= 1
    assert -1 <= agreement["combined_rank_correlation"] <= 1
    assert attempt.training_devices == attempt.inference_devices == ("cpu",)

    assert make(load_data=os.abort).combine([1, 2], reason="또", proposed_by="x") == attempt
    assert journal.count() == 3
    ranking = journal.ranking(settings.id, "2025Q1")
    assert {item.number for item in ranking.attempts} == {1, 2, 3}

    failed = make(load_data=functools.partial(os._exit, 9), used=settings)
    with pytest.raises(ValueError, match="already a combination"):
        failed.combine([1, 3], reason="x", proposed_by="x")
    assert journal.count() == 3


def test_attempts_that_cannot_be_combined_are_not_counted(
    make: Callable, experiment: Callable, settings: ResearchSettings, tmp_path: Path, in_process: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """예측 대상, 크기 맞추기, 조건이 다르거나 실패했거나 예측이 없으면 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """
    journal = ExperimentJournal(tmp_path / "journal")
    plain = experiment(training_days=90)
    make().compare_calibration(Proposal(experiment=plain, reason="x", proposed_by="user"))
    open_target = PartChoice("forward_open_return", {"horizon_days": 3})
    _run(make(), experiment(target=open_target, features=OTHER_FEATURES))
    # 죽는 프로세스는 실제로 띄운다.
    monkeypatch.undo()
    make(load_data=functools.partial(os._exit, 9)).run(
        Proposal(experiment=experiment(), reason="x", proposed_by="user")
    )
    untradable = experiment(
        target=PartChoice("forward_excess_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear", {}),
    )
    _run(make(), untradable)
    _run(make(), experiment(features=OTHER_FEATURES))
    assert journal.count() == 6
    for numbers, message in (
        ([1], "at least two"),
        ([1, 1], "must not repeat"),
        ([1, 9], r"no attempts with the numbers \[9\]"),
        ([1, 2], "turn calibration off"),
        ([1, 3], "same target"),
        ([1, 4], "attempt 4 did not succeed"),
        ([1, 5], "attempt 5 predicts something that cannot be traded"),
    ):
        with pytest.raises(ValueError, match=message):
            make().combine(numbers, reason="x", proposed_by="user")
    with pytest.raises(ValueError, match="other research settings"):
        make(used=replace(settings, holding_count=4)).combine(
            [1, 6], reason="x", proposed_by="user"
        )
    with pytest.raises(ValueError, match="another quarter"):
        load_members(journal, [1, 6], settings, "2025Q2")

    path = tmp_path / "journal" / "000006" / "predictions.parquet"
    content = path.read_bytes()
    path.write_bytes((tmp_path / "journal" / "000001" / "predictions.parquet").read_bytes())
    with pytest.raises(StorageError, match="not those of the result"):
        load_members(journal, [1, 6], settings, "2025Q1")
    path.write_bytes(content)
    assert load_members(journal, [6, 1], settings, "2025Q1").horizon_days == 5
    path.unlink()
    with pytest.raises(ValueError, match="attempt 6 has no saved predictions"):
        load_members(journal, [1, 6], settings, "2025Q1")
    # 예측을 남기기 전의 시도도 기록으로는 읽는다.
    assert journal.read(6).status is AttemptStatus.SUCCEEDED
    assert journal.count() == 6


def test_combination_is_the_same_in_any_order() -> None:
    """ID가 번호와 순서에 달려 있지 않고, 같은 실험은 겹칠 수 없다.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """
    one, other = "a" * 64, "b" * 64
    assert Combination(members={1: one, 2: other}).id == Combination(members={7: other, 9: one}).id
    assert Combination(members={1: one, 2: other}).id != Combination(members={1: one, 2: "c"}).id
    with pytest.raises(ValueError, match="different experiments"):
        Combination(members={1: one, 2: one})


def test_commands_do_not_load_the_training_libraries(
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
    in_process: None,
) -> None:
    """XGBoost와 PyTorch를 열면 실패하게 해 두어도, 견주고 합치는 명령이 끝까지 돈다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    common = ["--journal-dir", str(tmp_path / "journal"), "--settings"]
    common.append(str(tmp_path / "settings.json"))
    paid = [*common, "--data-dir", str(data_dir), "--reason", "합치기"]
    for number, one in enumerate((experiment(), experiment(features=OTHER_FEATURES)), start=1):
        path = tmp_path / f"{number}.json"
        write_experiment(one, path)
        assert main(["run", str(path), *paid]) == 0
    capsys.readouterr()

    blocked = tmp_path / "blocked"
    blocked.mkdir()
    for name in ("torch", "xgboost", "safetensors"):
        (blocked / f"{name}.py").write_text("raise RuntimeError('loaded')")

    def call(*arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "roboframework.experiments", *arguments],
            env=os.environ | {"PYTHONPATH": str(blocked)},
            capture_output=True,
            text=True,
            check=False,
        )

    compared = call("compare-predictions", "1", "2", *common)
    assert compared.returncode == 0, compared.stderr
    agreement = json.loads(compared.stdout)
    assert ExperimentJournal(tmp_path / "journal").count() == 2
    combined = call("combine", "1", "2", *paid)
    assert combined.returncode == 0, combined.stderr
    attempt = json.loads(combined.stdout)
    del attempt["result"]["agreement"]["combined_rank_correlation"]
    assert attempt["result"]["agreement"] == agreement

    assert main(["ranking", *common]) == 0
    ranking = json.loads(capsys.readouterr().out)
    assert ranking["trial_count"] == 3
    rows = {row["number"]: row for row in ranking["attempts"]}
    assert [rows[number]["is_calibrated"] for number in (1, 2, 3)] == [False, False, None]
    assert [rows[number]["members"] for number in (1, 3)] == [[], [1, 2]]
    assert main(["combine", "1", "3", *paid]) == 2
    assert capsys.readouterr().err.startswith("error: attempt 3 is already a combination")
