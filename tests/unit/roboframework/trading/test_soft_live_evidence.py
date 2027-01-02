"""완화 후보의 자료를 봉인하고 나중에 변경을 검출한다.

@doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
"""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.allocation import KisCostModel
from roboframework.backtest import ResearchSettings
from roboframework.experiments.allocation import AllocationSetting
from roboframework.experiments import targets
from roboframework.experiments.journal import ExperimentJournal, Proposal
from roboframework.experiments.live_allocation import DEFAULT_RETRAIN_DAYS, policy_fingerprint
from roboframework.experiments.live_pointer import (
    SOFT_PILOTS_FOLDER, LivePilot, LivePointer, LivePrediction, PointerKind, require_pilot_target,
)
from roboframework.experiments.portfolio_choice import PortfolioChoice
from roboframework.experiments.replay_inputs import capture_inputs, verify_inputs
from roboframework.experiments.targets import ChosenPolicy, _rule_setting
from roboframework.experiments.trading_days import read_market_holidays
from roboframework.features import PartChoice
from roboframework.market import Market
from roboframework.models import Experiment
from roboframework.services.market_days import MarketCalendar
from roboframework.trading import soft_live_evidence as soft
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.live_ledger import LiveChange, LiveLedger, pointer_digest
from roboframework.trading.paper_pilot import PilotPlan, Tier

_FIRST = date(2027, 1, 4)


def _case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    timezone = Market.KR.timezone
    calendar_file = tmp_path / "holidays.json"
    calendar_file.write_text('{"2027": []}')
    calendar = MarketCalendar(calendar_file)
    registered_at = datetime(2027, 1, 3, 19, tzinfo=timezone)
    journal = ExperimentJournal(tmp_path / "journal")
    research = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal("100000000"),
                                calibrated_architectures=())
    experiment = Experiment(
        training_days=30, validation_days=30,
        universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
        features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
        target=PartChoice("forward_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
    )
    number = journal.begin(Proposal(experiment=experiment, reason="test", proposed_by="test"), research, registered_at)
    journal.finish(number, finished_at=registered_at, seconds=1.0, result={
        "comparison": None, "folds": [], "split": {"holdout_end": "2026-12-28"},
    })
    original = journal.finished_folder(number)
    (original / "predictions.parquet").write_bytes(b"exact 1L forecast")
    assets = {f"journal/{number:06d}/{name}": original / name
              for name in ("proposal.json", "result.json", "predictions.parquet")}
    store = tmp_path / "snapshots"
    snapshot = capture_inputs(store, tmp_path / "market", assets)
    frozen = ExperimentJournal(verify_inputs(store, snapshot) / "journal")
    files = {"policy.json": b"config", "weights.safetensors": b"weights"}
    setting = AllocationSetting(rule="grpo", portfolios={"value": PortfolioChoice(strategy="market_wide")})
    pilot = PilotPlan(start=_FIRST, registered_at=registered_at, tier=Tier.SOFT, experiment_id=experiment.id,
                      trial=4, fingerprint=policy_fingerprint(files), benchmark=Decimal(".01"),
                      research_allocations=tmp_path / "research" / "allocations", research_gate="a" * 64)
    days = pilot.days(calendar)
    pilot = replace(pilot, registered_days=days)
    now = datetime.combine(days[-1], datetime.min.time(), tzinfo=timezone) + timedelta(hours=20)
    proof = {
        "trial": pilot.trial, "allocation_id": "b" * 64, "prediction_attempt": number,
        "prediction_experiment_id": experiment.id, "settings_id": research.id, "allocation_setting_id": setting.id,
        "gate1_evidence": pilot.research_gate, "policy_fingerprint": pilot.fingerprint,
    }
    verified = SimpleNamespace(proof=proof, journal=frozen, setting=setting, files=files, fold=2)
    target = {
        "experiment_id": experiment.id, "attempt": number, "settings_id": research.id,
        "allocation": {"trial": pilot.trial, "fingerprint": pilot.fingerprint, "paper_research_gate": pilot.research_gate,
                       "research_allocation_id": proof["allocation_id"], "fold": 2, "roll_start": _FIRST.isoformat(),
                       "rule": "grpo", "choices": setting.choices(), "trial_count": frozen.count(),
                       "retrain_days": DEFAULT_RETRAIN_DAYS,
                       "rule_setting": _rule_setting(ChosenPolicy(trial=4, setting=setting,
                                                                   learned_on={"experiment_id": experiment.id}))},
    }
    sessions = [
        {"target": target, "evidence": {
            "day": day.isoformat(), "target_sha256": "c" * 64, "journal_sha256": "d" * 64, "close_sha256": "e" * 64,
            "settled_at": (datetime.combine(day, datetime.min.time(), tzinfo=timezone) + timedelta(hours=16)).isoformat(),
        }} for day in days
    ]
    report = {"paper_requirements_met": True, "net_return": "0.02"}
    monkeypatch.setattr(soft, "read_plan", lambda *_: pilot)
    monkeypatch.setattr(soft, "_evaluate_pilot", lambda *args, **kwargs: (report, tuple(sessions)))
    monkeypatch.setattr(soft, "_verify_research", lambda *_: verified)
    return AccountPaths(tmp_path / "paper"), pilot, calendar, now, sessions, report


def test_exports_exact_verified_sources_then_rejects_modified_weights(tmp_path, monkeypatch):
    """모의 후보와 같은 파일을 모으고 바뀐 정책은 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    paths, pilot, calendar, now, _, _ = _case(tmp_path, monkeypatch)
    output = tmp_path / "evidence"
    evidence = soft.export_soft_live_evidence(paths, pilot.id, calendar, output, now=now)
    assert evidence.manifest["pilot"] == pilot.id and len(evidence.manifest["sessions"]) == 20
    assert soft.read_soft_live_evidence(output, evidence.id) == evidence
    assert len(list(output.iterdir())) == 1
    (evidence.folder / "policy" / "weights.safetensors").write_bytes(b"changed")
    with pytest.raises(ValueError, match="has changed"):
        soft.read_soft_live_evidence(output, evidence.id)


def test_refuses_incomplete_paper_proof_and_mixed_policy(tmp_path, monkeypatch):
    """미완료나 후보가 섞인 자료는 별도 증거를 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    paths, pilot, calendar, now, sessions, report = _case(tmp_path, monkeypatch)
    output = tmp_path / "evidence"
    report["paper_requirements_met"] = False
    with pytest.raises(ValueError, match="twenty"):
        soft.export_soft_live_evidence(paths, pilot.id, calendar, output, now=now)
    report["paper_requirements_met"] = True
    sessions[-1]["target"] = sessions[-1]["target"] | {
        "allocation": sessions[-1]["target"]["allocation"] | {"roll_start": "2027-01-01"},
    }
    with pytest.raises(ValueError, match="differ"):
        soft.export_soft_live_evidence(paths, pilot.id, calendar, output, now=now)
    assert not output.exists()


def test_live_targets_use_only_the_frozen_pilot_and_entered_ledger(tmp_path, monkeypatch):
    """실전용 별도 포인터는 모의에 검증한 정책만 사용하고 다른 경로와 장부를 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    paths, pilot, calendar, now, _, _ = _case(tmp_path, monkeypatch)
    live = tmp_path / "live"
    live.mkdir()
    evidence = soft.export_soft_live_evidence(paths, pilot.id, calendar, live / SOFT_PILOTS_FOLDER, now=now)
    candidate = evidence.manifest["candidate"]
    first = LivePrediction(
        attempt=candidate["prediction_attempt"], experiment_id=pilot.experiment_id,
        settings_id=candidate["settings_id"], roll_start=_FIRST, full_history=False,
    )
    pointer = LivePointer(changed_at=now, planned="1" * 64, prediction=first, pilot=LivePilot(evidence_id=evidence.id))
    path = live / "current.json"
    path.write_text(json.dumps(pointer.to_document()))
    assert LivePointer.from_document(pointer.to_document()).kind is PointerKind.PILOT
    cash = LivePointer(changed_at=now, planned="1" * 64)
    assert LivePointer.from_document(cash.to_document()) == cash
    assert cash.to_document()["format_version"] == 2
    assert pointer.to_document()["format_version"] == 3
    with pytest.raises(ValueError, match="tested forecasting length"):
        replace(pointer, prediction=replace(first, full_history=True))

    day = now.date() + timedelta(days=3)
    change = LiveChange(
        number=1, sha256=pointer.planned, at=now, first_day=day,
        bundle=Bundle(experiment_id=pilot.experiment_id, rule="grpo", trial=pilot.trial),
        pointer=pointer_digest(pointer.to_document()), month=None, reason=None, by="pilot", pilot=pilot.id,
    )
    research = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal("100000000"),
                                calibrated_architectures=())
    empty = ExperimentJournal(tmp_path / "empty")
    options = {"journal": empty, "allocations": empty, "settings": research}
    with pytest.raises(targets.TargetsRefused, match="last paper session"):
        targets.choose_live(live, pointer, now.date(), **options)
    chosen, policy = targets.choose_live(live, pointer, day, **options)
    assert chosen.attempt.experiment_id == pilot.experiment_id
    assert policy.files == evidence.policy and policy.fingerprint == pilot.fingerprint and policy.deployed is None
    with pytest.raises(targets.TargetsRefused, match="no allocation attempt"):
        targets.choose_policy(empty, pilot.trial)

    state = LiveLedger()
    monkeypatch.setattr("roboframework.trading.live_ledger.read_ledger", lambda _: state)

    def run(work):
        assert work.args[6] == evidence.policy
        assert work.keywords["trial_count"] == candidate["prediction_trial_count"]
        assert work.keywords["retrain_days"] == candidate["retrain_days"]
        assert work.keywords["models_dir"] is None
        return {
            "close_day": now.date().isoformat(), "target": {"weights": [], "cash": "1"}, "tranches": [],
            "predictions": {"prediction_name": None, "days": {}},
            "allocation": {"roll_start": first.roll_start.isoformat(), "trial_count": candidate["prediction_trial_count"],
                           "retrain_days": candidate["retrain_days"]},
        }

    monkeypatch.setattr(targets, "_run_process", run)
    book = targets.TargetsBook(tmp_path / "targets")
    call = dict(
        **options, book=book, day=day, index_days=lambda _: [now.date()], load_data=lambda _: None,
        live_pointer=live, live_ledger=tmp_path / "ledger", models_dir=tmp_path / "models", retrain_days=99,
        calendar=read_market_holidays(tmp_path / "holidays.json"),
    )
    with pytest.raises(targets.TargetsRefused, match="no matching entered ledger"):
        targets.make_daily_targets(**call)
    state = LiveLedger(entered=(change,))
    target = targets.make_daily_targets(**call)
    assert target["allocation"]["source"] == "soft_pilot"
    assert targets.make_daily_targets(**call) == target
    wrong = target | {"allocation": target["allocation"] | {"trial_count": True}}
    with pytest.raises(ValueError, match="were not made with the evidence"):
        require_pilot_target(pointer, evidence, wrong)

    weights = evidence.folder / "policy" / "weights.safetensors"
    weights.write_bytes(b"different policy")
    with pytest.raises(targets.TargetsRefused, match="has changed"):
        targets.make_daily_targets(**call)
