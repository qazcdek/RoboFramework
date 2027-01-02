"""보존한 조건의 재현과 새 장부, 거절 조건을 확인한다.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import argparse
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import partial
import json
from pathlib import Path
import shutil

import pytest

from roboframework.backtest import ResearchSettings, StoredDailyMarketData
from roboframework.experiments import (
    AllocationSetting,
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
)
from roboframework.experiments.allocation import AllocationTrial
from roboframework.experiments.environment import ENVIRONMENT_FILE, ENVIRONMENT_FORMAT, ENVIRONMENT_VERSION
from roboframework.experiments.journal import Proposal
from roboframework.experiments.replay import run_replay

_NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
_DATA_END = date(2025, 1, 10)


def _worker(specification: Path, output_dir: Path, *, gate: Path | None = None) -> argparse.Namespace:
    return argparse.Namespace(
        specification=specification, output_dir=output_dir, inputs_dir=None, trade_gate_dir=gate,
        _worker=True,
    )


def _runner(directory: Path, data_dir: Path, settings: ResearchSettings) -> ExperimentRunner:
    return ExperimentRunner(
        journal=ExperimentJournal(directory / "journal"),
        allocations=ExperimentJournal(directory / "allocations"),
        settings=settings,
        load_data=partial(StoredDailyMarketData, data_dir, end=_DATA_END),
        clock=lambda: _NOW,
    )


def _allocation(rule: str) -> AllocationSetting:
    return AllocationSetting(
        rule=rule,
        portfolios={
            "market": PortfolioChoice(strategy="market_wide"),
            "steady": PortfolioChoice(strategy="low_volatility"),
        },
        seed=13 if rule == "grpo" else None,
    )


def test_prediction_replays_after_live_input_changes(
    tmp_path: Path,
    data_dir: Path,
    settings: ResearchSettings,
    experiment: Callable,
    in_process: None,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """원본 시세가 바뀌어도 고정된 사본으로 같은 예측을 재현한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", "cpu")
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    original = tmp_path / "source"
    shutil.copytree(data_dir, original)
    run = tmp_path / "original"
    attempt = _runner(run, original, settings).run(
        Proposal(experiment=experiment(seed=8), reason="원래 예측", proposed_by="user")
    )
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    specification = run / "journal" / "000001" / ENVIRONMENT_FILE
    recorded = json.loads(specification.read_text(encoding="utf-8"))
    assert recorded["proposal"]["experiment"]["seed"] == 8
    assert recorded["devices"] == {"prediction": "cpu"}
    assert recorded["started_at"] == _NOW.isoformat()
    (original / "marketdata" / "security_group" / "KR" / "groups.json").write_text("{}", encoding="utf-8")

    output = tmp_path / "replayed"
    monkeypatch.setenv("OMP_NUM_THREADS", "2")
    request = _worker(specification, output)
    request._worker = False
    assert run_replay(request) == 0
    report = json.loads(capfd.readouterr().out)
    assert report["matches_recorded_outputs"] is True
    assert set(report["outputs"]) == {"prediction_fingerprint", "return_fingerprint"}
    repeated = ExperimentJournal(output / "journal").read(1)
    assert repeated.started_at == attempt.started_at
    assert ExperimentJournal(run / "journal").read(1) == attempt

    invalid_runtime = tmp_path / "different-python.json"
    recorded["runtime"]["python"]["version"] = "different Python"
    invalid_runtime.write_text(json.dumps(recorded), encoding="utf-8")
    refused = tmp_path / "refused"
    assert run_replay(_worker(invalid_runtime, refused)) == 2
    assert "replay runtime differs in python" in capfd.readouterr().err
    assert not refused.exists()


def test_replays_strategies_and_allocation_with_saved_combination(
    tmp_path: Path,
    data_dir: Path,
    settings: ResearchSettings,
    experiment: Callable,
    in_process: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """묶음 예측을 입력으로 전략과 운용의 일별 결과를 다시 만든다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    run = tmp_path / "original"
    runner = _runner(run, data_dir, settings)
    for training_days in (30, 35):
        found = runner.run(Proposal(
            experiment=experiment(training_days=training_days),
            reason="구성 예측", proposed_by="user",
        ))
        assert found.status is AttemptStatus.SUCCEEDED, found.error
    combined = runner.combine([1, 2], reason="예측 합치기", proposed_by="user")
    assert combined.status is AttemptStatus.SUCCEEDED, combined.error
    choices = [PortfolioChoice(strategy="market_wide"), PortfolioChoice(strategy="low_volatility")]
    attempts = runner.compare_strategies(combined.number, choices, reason="전략 견주기", proposed_by="user")
    for strategy in attempts:
        assert strategy.status is AttemptStatus.SUCCEEDED, strategy.error
        folder = run / "journal" / f"{strategy.number:06d}"
        output = tmp_path / f"replayed-strategy-{strategy.number}"
        assert run_replay(_worker(folder / ENVIRONMENT_FILE, output)) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["outputs"]["lines_sha256"]["matches"] is True
        assert ExperimentJournal(output / "journal").count() == 4

    found = runner.allocate(
        combined.number, _allocation("equal_weight"), reason="운용 비교", proposed_by="user",
    )
    assert found.status is AttemptStatus.SUCCEEDED, found.error

    specification = run / "allocations" / "000001" / ENVIRONMENT_FILE
    output = tmp_path / "replayed"
    assert run_replay(_worker(specification, output)) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["matches_recorded_outputs"] is True
    assert set(report["outputs"]) == {"lines_sha256"}
    assert ExperimentJournal(output / "journal").count() == 3
    assert ExperimentJournal(output / "allocations").count() == 1


def test_grpo_requires_the_current_gate_before_accessing_snapshot(
    tmp_path: Path, settings: ResearchSettings, capsys: pytest.CaptureFixture[str],
) -> None:
    """현재 관문이 닫혀 있으면 입력을 열기 앞에 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    proposal = AllocationTrial(number=1, experiment_id="1" * 64, setting=_allocation("grpo"))
    devices = {"allocation": "cpu"}
    missing = tmp_path / "missing"
    specification = tmp_path / "environment.json"
    specification.write_text(json.dumps({
        "format": ENVIRONMENT_FORMAT, "format_version": ENVIRONMENT_VERSION,
        "kind": "allocation", "started_at": _NOW.isoformat(), "settings": json.loads(settings.to_json()),
        "proposal": {
            "experiment": proposal.to_document(), "reason": "과거 운용",
            "proposed_by": "user", "parent": None,
        },
        "runtime": {"devices": devices}, "devices": devices, "snapshot": "2" * 64,
        "inputs_store": str(missing), "market_options": {"end": str(_DATA_END)},
        "sources": [1], "context": {},
    }), encoding="utf-8")
    output = tmp_path / "replayed"
    assert run_replay(_worker(specification, output, gate=missing)) == 2
    assert "trade_gate.json does not exist" in capsys.readouterr().err
    assert not output.exists()
