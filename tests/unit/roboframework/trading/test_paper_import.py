"""모의 검증에만 연구 목표를 받는지 가짜 계좌와 시계로 확인한다.

@doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
"""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal

import pytest

from roboframework.experiments import research_gate
from roboframework.market import Market
from roboframework.services.market_days import MarketCalendar
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.paper_import import admit, admitted_target, scheduled_target
from roboframework.trading.paper_pilot import PilotPlan, Tier, read_plan, register_plan
from roboframework.trading.targets import TargetsError, validate_target_header

_DAY = date(2027, 1, 5)
_NOW = datetime(2027, 1, 4, 18, tzinfo=Market.KR.timezone)


def _case(tmp_path, monkeypatch):
    paths = AccountPaths(tmp_path / "paper")
    paths.folder.mkdir()
    holidays = tmp_path / "holidays.json"
    holidays.write_text('{"2027": []}', encoding="utf-8")
    calendar = MarketCalendar(holidays)
    trial = tmp_path / "lab" / "allocations"
    trial.mkdir(parents=True)
    preview = trial.parent / "paper-targets" / f"{_DAY}.json"
    preview.parent.mkdir(mode=0o700)
    proof = {
        "prediction_experiment_id": "1" * 64,
        "policy_fingerprint": "2" * 64,
        "gate1_evidence": "3" * 64,
        "allocation_id": "4" * 64,
        "settings_id": "5" * 64,
        "prediction_attempt": 34,
    }
    monkeypatch.setattr(research_gate, "verify_research_policy", lambda ledger, n: proof)
    plan = PilotPlan(
        start=_DAY, registered_at=_NOW, tier=Tier.SOFT, experiment_id=proof["prediction_experiment_id"],
        trial=1, fingerprint=proof["policy_fingerprint"], benchmark=Decimal("0.01"), research_allocations=trial,
    )
    pilot_id = register_plan(paths, plan, calendar)
    doc = {
        "format": "roboframework.paper-research-targets", "format_version": 1, "account": "paper",
        "day": _DAY.isoformat(), "close_day": "2027-01-04", "experiment_id": plan.experiment_id,
        "attempt": proof["prediction_attempt"], "settings_id": proof["settings_id"],
        "allocation": {
            "trial": 1, "fingerprint": plan.fingerprint,
            "paper_research_gate": proof["gate1_evidence"], "research_allocation_id": proof["allocation_id"],
        },
        "target": {"weights": [], "cash": "1"},
    }
    preview.write_text(json.dumps(doc), encoding="utf-8")
    preview.chmod(0o600)
    return paths, calendar, pilot_id, preview, doc


def test_a_registered_paper_target_is_sealed_and_only_admitted_once(tmp_path, monkeypatch):
    """
    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    paths, calendar, pilot, preview, doc = _case(tmp_path, monkeypatch)
    assert scheduled_target(paths, _DAY, calendar) == (pilot, None)
    with pytest.raises(TargetsError):
        validate_target_header(doc)
    expected = hashlib.sha256(preview.read_bytes()).hexdigest()
    digest = admit(paths, pilot, preview, expected_sha256=expected, calendar=calendar, now=_NOW)
    found, actual = admitted_target(paths, pilot, _DAY)
    assert (found, actual) == scheduled_target(paths, _DAY, calendar)[1]
    assert digest == actual == hashlib.sha256(found.read_bytes()).hexdigest()
    used = json.loads(found.read_bytes())
    assert used["research_preview_sha256"] == hashlib.sha256(preview.read_bytes()).hexdigest()
    assert used["paper_pilot"] == pilot and used["account"] == "paper"
    assert admit(paths, pilot, preview, expected_sha256=expected, calendar=calendar, now=_NOW) == digest
    found.write_text(json.dumps(used | {"target": {"weights": [], "cash": "0.9"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="receipt"):
        admitted_target(paths, pilot, _DAY)


def test_paper_admission_refuses_another_policy_or_live_account(tmp_path, monkeypatch):
    """
    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    paths, calendar, pilot, preview, doc = _case(tmp_path, monkeypatch)
    before = hashlib.sha256(preview.read_bytes()).hexdigest()
    preview.write_text(json.dumps(doc | {"settings_id": "8" * 64}), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        admit(paths, pilot, preview, expected_sha256=before, calendar=calendar, now=_NOW)
    changed = hashlib.sha256(preview.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="verified research allocation"):
        admit(paths, pilot, preview, expected_sha256=changed, calendar=calendar, now=_NOW)
    with pytest.raises(ValueError, match="before"):
        admit(paths, pilot, preview, expected_sha256=changed, calendar=calendar, now=_NOW.replace(day=5))
    paths.account_file.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="paper account"):
        scheduled_target(paths, _DAY, calendar)


def test_overlapping_soft_and_strict_pilots_cannot_share_one_account(tmp_path, monkeypatch):
    """
    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    paths, calendar, pilot, _, _ = _case(tmp_path, monkeypatch)
    strict = PilotPlan(
        start=read_plan(paths, pilot).registered_days[-1], registered_at=_NOW, tier=Tier.STRICT,
        experiment_id="8" * 64, trial=2, fingerprint="9" * 64, benchmark=None,
    )
    with pytest.raises(ValueError, match="overlap"):
        register_plan(paths, strict, calendar)
    assert scheduled_target(paths, _DAY, calendar) == (pilot, None)
