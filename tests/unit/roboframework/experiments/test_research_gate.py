"""두 층의 열린 관문과 연구 운용 시도의 격리.

@doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
"""

import hashlib
import json
from argparse import Namespace
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.backtest import ResearchSettings
from roboframework.experiments import cli, research_gate, targets
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA
from roboframework.experiments.allocation import AllocationSetting, AllocationTrial, is_allocation_document
from roboframework.experiments.grpo import fold_folder
from roboframework.experiments.journal import AttemptStatus, ExperimentJournal, Proposal
from roboframework.experiments.policy_test import run_policy_command
from roboframework.experiments.portfolio_choice import PortfolioChoice
from roboframework.experiments.portfolio_confirmation import portfolio_candidate
from roboframework.experiments.replay import _require_source_recipe
from roboframework.experiments.targets import TargetsRefused, choose_policy
from roboframework.experiments.trade_gate import TrainingNotAllowed, require_trade_gate
from roboframework.models import Experiment
from roboframework.models.allocation_policy import FORMAT_VERSION, POLICY_FILE, WEIGHTS_FILE, _policy_state
from roboframework.trading.targets import TargetsError, validate_target_header

_NOW = datetime(2027, 1, 2, 11, tzinfo=UTC)
_RESULT = {"allocation": {}, "comparison": None, "whole": None, "folds": []}


def _fake_paths(root: Path, settings: ResearchSettings) -> tuple[Namespace, Path]:
    baseline = AllocationSetting(rule="equal_weight", portfolios={"base": PortfolioChoice(strategy="low_volatility")})
    soft = AllocationSetting(
        rule="grpo", portfolios=dict(baseline.portfolios) | {"candidate": PortfolioChoice(strategy="market_wide")},
    )
    settings_path = root / "settings.json"
    settings_path.write_text(settings.to_json())
    choice = root / "allocation.json"
    choice.write_text(json.dumps(soft.to_document()))
    standard = ExperimentJournal(root / "baseline")
    trial = AllocationTrial(number=7, experiment_id="a" * 64, setting=baseline)
    number = standard.begin(Proposal(experiment=trial, reason="test", proposed_by="test"), settings, _NOW)
    standard.finish(number, finished_at=_NOW, seconds=0.0, result=_RESULT)
    saved = root / "snapshot" / "journal"
    finished = saved / "000007"
    finished.mkdir(parents=True)
    for name in ("proposal.json", "result.json"):
        (finished / name).write_text("{}")
    (finished / "predictions.parquet").write_bytes(b"frozen predictions")
    return Namespace(
        number=7, journal_dir=root / "journal", data_dir=root / "data", settings=settings_path, setting=choice,
        baseline_allocation_dir=standard.directory, baseline_allocation=number, candidate="candidate",
        research_dir=root / "new_lab", reason="test", proposed_by="test", stop_at=None,
    ), saved


@pytest.mark.parametrize(("one", "two"), [(False, True), (True, False), (True, True)])
def test_only_the_computed_open_gates_can_start_research(
    tmp_path: Path, research: ResearchSettings, monkeypatch: pytest.MonkeyPatch, one: bool, two: bool,
) -> None:
    """실제 계산을 맡은 두 함수의 결과로만 연다. 정식 표시는 생기지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    options, saved = _fake_paths(tmp_path, research)
    calls = []
    source = SimpleNamespace(
        attempt=SimpleNamespace(quarter="2027Q1", experiment_id="b" * 64), horizon_days=5,
    )
    snapshot = SimpleNamespace(
        source_journal=ExperimentJournal(saved), document={"snapshot": "b" * 64},
        load_data=lambda: SimpleNamespace(trading_days=lambda: ()), tool_columns=saved.parent / "tool_columns",
    )
    first = SimpleNamespace(passed=one, failures=("low score",), to_document=lambda: {"passed": one})
    monkeypatch.setattr(research_gate, "_load_source", lambda *args: source)
    monkeypatch.setattr(research_gate, "capture_environment", lambda **kwargs: snapshot)
    monkeypatch.setattr(research_gate, "split_holdout", lambda *args, **kwargs: SimpleNamespace(open_end=date(2024, 7, 8)))
    monkeypatch.setattr(research_gate, "measure_choosing", lambda *args, **kwargs: first)

    def portfolio(*args):
        assert one and args[2] is source and args[6] == options.candidate
        return {"checks": {"distinct": two}, "name": options.candidate}

    def runner(**context):
        def allocate(number, setting, **kwargs):
            calls.append((number, context, kwargs))
            trial = AllocationTrial(number=number, experiment_id="b" * 64, setting=setting,
                                    research_evidence=kwargs["research_evidence"])
            return SimpleNamespace(status=AttemptStatus.SUCCEEDED, experiment=trial.to_document(), result=None,
                                   number=1, error=None)
        return SimpleNamespace(allocate=allocate)

    monkeypatch.setattr(research_gate, "_measure_portfolio", portfolio)
    monkeypatch.setattr(research_gate, "ExperimentRunner", runner)
    gate = options.research_dir / "gate1.json"
    if one and two:
        assert research_gate.run_research_allocation(options) == 0
        number, context, kwargs = calls[0]
        assert number == 7 and context["allocations"].directory == options.research_dir / "allocations"
        assert kwargs["research_evidence"] == hashlib.sha256(gate.read_bytes()).hexdigest()
        original = gate.read_bytes()
        gate.write_bytes(b'{"passed":true}')
        assert research_gate.run_research_allocation(options) == 2
        assert len(calls) == 1
        gate.write_bytes(original)
    else:
        assert research_gate.run_research_allocation(options) == 2
        assert not calls
    evidence = json.loads(gate.read_bytes())
    assert evidence["layer1"]["passed"] is one
    if one:
        assert evidence["layer2"]["checks"]["distinct"] is two
    else:
        assert evidence["layer2"] is None
    assert not (options.research_dir / "trade_gate.json").exists()
    with pytest.raises(TrainingNotAllowed):
        require_trade_gate(options.research_dir)


def test_research_root_cannot_overlap_inputs_or_use_linked_files(tmp_path: Path, research: ResearchSettings) -> None:
    """모의·실전의 읽는 폴더와 연구의 쓰는 폴더를 겹치지 않게 한다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    options, _ = _fake_paths(tmp_path, research)
    separate = options.research_dir
    options.research_dir = options.baseline_allocation_dir / "new_lab"
    with pytest.raises(ValueError, match="overlaps"):
        research_gate._isolated_root(options)
    options.research_dir = separate
    separate.mkdir()
    (separate / "allocations").symlink_to(options.baseline_allocation_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="isolated"):
        research_gate._isolated_root(options)


def test_research_provenance_survives_a_copied_allocation_record(tmp_path: Path, research: ResearchSettings) -> None:
    """연구 시도를 일반 폴더에 옮겨도 정식 정책 시험·목표·재현의 입력이 되지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    options, _ = _fake_paths(tmp_path, research)
    standard = ExperimentJournal(options.baseline_allocation_dir)
    setting = AllocationSetting.from_document(json.loads(options.setting.read_bytes()))
    ordinary = AllocationTrial(number=7, experiment_id="a" * 64, setting=setting)
    trial = AllocationTrial(number=7, experiment_id="a" * 64, setting=setting, research_evidence="b" * 64)
    assert trial.id != ordinary.id
    assert not is_allocation_document(trial.to_document())
    number = standard.begin(Proposal(experiment=trial, reason="test", proposed_by="test"), research, _NOW)
    standard.finish(number, finished_at=_NOW, seconds=1.0, result=_RESULT)
    with pytest.raises(TargetsRefused, match="not an allocation attempt"):
        choose_policy(standard, number)
    with pytest.raises(ValueError, match="research-only"):
        _require_source_recipe("allocation", trial.to_document(), (7,))
    with pytest.raises(ValueError, match="research-only"):
        run_policy_command(
            allocations=standard, journal=ExperimentJournal(options.journal_dir), settings=research,
            load_data=lambda: pytest.fail("policy test must refuse before reading prices"), trial=number, seed_count=1,
            holdout_dir=tmp_path / "holdouts", folder=tmp_path / "policy", early_reason=None,
        )


def test_research_policy_proof_is_bound_to_tested_weights_and_gate_input(
    tmp_path: Path, research: ResearchSettings, plain_experiment: Experiment, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """마친 시세·예측·후보·정책이 연결되어야 지문을 읽는다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    root = tmp_path / "lab"
    allocations = ExperimentJournal(root / "allocations")
    frozen = ExperimentJournal(tmp_path / "frozen" / "journal")
    maker = Proposal(experiment=plain_experiment, reason="test", proposed_by="test")
    prediction = frozen.begin(maker, research, _NOW)
    frozen.finish(prediction, finished_at=_NOW, seconds=0.0, result=_RESULT)
    prediction_content = b"test prediction contents"
    (frozen.finished_folder(prediction) / "predictions.parquet").write_bytes(prediction_content)
    forecast = frozen.read(prediction)
    candidate = PortfolioChoice(strategy="market_wide")
    setting = AllocationSetting(rule="grpo", portfolios={"candidate": candidate})
    evidence = {
        "format": "roboframework.research-gate1", "format_version": 1,
        "criteria": {"layer1": CRITERIA.version, "layer2": PORTFOLIO_CRITERIA.version},
        "settings_id": research.id, "quarter": "2027Q1", "allocation": setting.to_document(), "snapshot": "a" * 64,
        "prediction_sha256": hashlib.sha256(prediction_content).hexdigest(),
        "layer1": {"passed": True, "number": prediction, "experiment_id": forecast.experiment_id,
                   "horizon_days": plain_experiment.horizon_days},
        "layer2": {"name": "candidate", "checks": {"positive_sharpe": True, "combined_m": True, "distinct": True},
                   "candidate_id": portfolio_candidate(candidate, horizon_days=plain_experiment.horizon_days,
                                                       experiment_id=forecast.experiment_id)},
    }
    raw = json.dumps(evidence).encode()
    trial = AllocationTrial(
        number=prediction, experiment_id=forecast.experiment_id, setting=setting,
        research_evidence=hashlib.sha256(raw).hexdigest(),
    )
    number = allocations.begin(Proposal(experiment=trial, reason="test", proposed_by="test"), research, _NOW)
    allocations.finish(number, finished_at=_NOW, seconds=0.0, result=_RESULT | {"allocation": {"folds": [{"number": 1}]}})
    (root / "gate1.json").write_bytes(raw)
    folder = fold_folder(allocations.finished_folder(number), 1)
    policy = folder / "policy"
    policy.mkdir(parents=True)
    grpo = setting.grpo_settings()
    metadata = {"format_version": FORMAT_VERSION, "settings": asdict(grpo), **_policy_state(grpo)}
    files = {POLICY_FILE: json.dumps(metadata).encode(), WEIGHTS_FILE: b"tested weights"}
    for name, content in files.items():
        (policy / name).write_bytes(content)
    (folder / "tests").mkdir()
    (folder / "tests" / "0-grpo.json").write_text(json.dumps({"key": {"policy": hashlib.sha256(files[WEIGHTS_FILE]).hexdigest()}}))
    monkeypatch.setattr(research_gate, "verify_inputs", lambda *_: frozen.directory.parent)
    proof = research_gate.verify_research_policy(allocations, number)
    assert proof["prediction_experiment_id"] == forecast.experiment_id
    assert proof["allocation_setting_id"] == setting.id
    assert proof["policy_fingerprint"] == research_gate.policy_fingerprint(files)
    metadata["settings"]["hidden"] *= 2
    (policy / POLICY_FILE).write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match="settings differ"):
        research_gate.verify_research_policy(allocations, number)
    (policy / POLICY_FILE).write_bytes(files[POLICY_FILE])
    (policy / WEIGHTS_FILE).write_bytes(b"changed")
    with pytest.raises(ValueError, match="weights differ"):
        research_gate.verify_research_policy(allocations, number)
    (root / "gate1.json").write_text('{"passed":true}')
    with pytest.raises(ValueError, match="different Gate1 evidence"):
        research_gate.verify_research_policy(allocations, number)


def test_paper_preview_is_immutable_account_bound_and_unreadable_by_ordinary_orders(
    tmp_path: Path, research: ResearchSettings, plain_experiment: Experiment, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """모의 목표 전용 파일과 실제 정책 증거를 잇고 일반 주문 경로에서는 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    root = tmp_path / "lab"
    root.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(research.to_json())
    roll, day, close = date(2027, 1, 4), date(2027, 1, 5), date(2027, 1, 4)
    setting = AllocationSetting(rule="grpo", portfolios={"c": PortfolioChoice(strategy="market_wide")})
    proof = {"trial": 1, "allocation_id": "a" * 64, "prediction_attempt": 2, "gate1_evidence": "b" * 64,
             "prediction_experiment_id": plain_experiment.id, "settings_id": research.id,
             "policy_fingerprint": "c" * 64}
    files = {"policy.json": b"test policy"}
    found = research_gate._VerifiedResearch(proof, files, ExperimentJournal(root / "frozen"), setting, 1)
    attempt = SimpleNamespace(number=2, experiment_id=plain_experiment.id,
                             result={"split": {"holdout_end": "2026-12-30"}})
    chosen = SimpleNamespace(experiment=plain_experiment, attempt=attempt, chosen_by="number", ranking_quarter=None)
    monkeypatch.setattr(research_gate, "_verify_research", lambda *args: found)
    monkeypatch.setattr(research_gate, "read_market_holidays", lambda *args: None)
    monkeypatch.setattr(cli, "_kospi_days", lambda *args: [close])
    monkeypatch.setattr(targets, "_calendar_close", lambda *args: close)
    monkeypatch.setattr(targets, "choose_attempt", lambda *args: chosen)

    def result(task):
        assert task.args[1:3] == (day, close)
        assert task.args[6] == files and task.keywords["roll_start"] == roll
        return {"allocation": {}, "close_day": close.isoformat(), "target": {"weights": [], "cash": "1"}}

    monkeypatch.setattr(targets, "_run_process", result)
    options = Namespace(research_dir=root, trial=1, settings=settings, data_dir=tmp_path / "data", date=day,
                        roll_start=roll, market_holidays=tmp_path / "holidays.json")
    monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "live")
    assert research_gate.run_research_paper_targets(options) == 2
    assert not (root / "paper-targets").exists()
    monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "paper")
    assert research_gate.run_research_paper_targets(options) == 0
    path = root / "paper-targets" / f"{day}.json"
    content = path.read_bytes()
    announced = json.loads(capsys.readouterr().out)
    assert announced["sha256"] == hashlib.sha256(content).hexdigest()
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    document = json.loads(content)
    assert (document["format"], document["format_version"], document["account"]) == (
        "roboframework.paper-research-targets", 1, "paper",
    )
    allocation = document["allocation"]
    assert (allocation["trial"], allocation["fingerprint"], allocation["paper_research_gate"]) == (
        proof["trial"], proof["policy_fingerprint"], proof["gate1_evidence"],
    )
    with pytest.raises(TargetsError, match="format"):
        validate_target_header(document)
    assert research_gate.run_research_paper_targets(options) == 2
    assert path.read_bytes() == content
