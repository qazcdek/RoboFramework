"""완화 모의 증거와 실전의 당일 목표가 같은지 가짜 자료로 검사한다.

@doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
"""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from roboframework.experiments import live_pointer
from roboframework.experiments.allocation import AllocationSetting
from roboframework.experiments.portfolio_choice import PortfolioChoice
from roboframework.experiments.targets import ChosenPolicy, _rule_setting
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.live_ledger import LiveChange, pointer_digest
from roboframework.trading.soft_live_evidence import SoftLiveEvidence
from roboframework.trading.soft_live_guard import require_soft_live


def test_only_the_exact_ledger_bound_soft_pilot_can_trade(tmp_path, monkeypatch):
    """같은 계좌와 전략이라도 다른 정책이나 증거의 목표를 거절한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    day = date(2027, 2, 5)
    at = datetime(2027, 2, 4, 11, tzinfo=UTC)
    evidence_id, paper_id, experiment, settings, weights = ("a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64)
    allocation = AllocationSetting(rule="grpo", portfolios={"top": PortfolioChoice(strategy="cost_aware_top_equal")})
    pointer = live_pointer.LivePointer(
        changed_at=at, planned="1" * 64, pilot=live_pointer.LivePilot(evidence_id=evidence_id),
        prediction=live_pointer.LivePrediction(
            attempt=34, experiment_id=experiment, settings_id=settings, roll_start=day, full_history=False,
        ),
    )
    active = LiveChange(
        number=1, sha256=pointer.planned, at=at, first_day=day,
        bundle=Bundle(experiment_id=experiment, rule="grpo", trial=2),
        pointer=pointer_digest(pointer.to_document()), month=None, reason=None, by="pilot", pilot=paper_id,
    )
    certificate = SoftLiveEvidence(
        evidence_id, tmp_path, {
            "pilot": paper_id,
            "candidate": {
                "prediction_attempt": 34, "prediction_experiment_id": experiment, "settings_id": settings,
                "policy_fingerprint": weights, "fold": 1, "roll_start": day.isoformat(), "trial": 2,
                "setting": allocation.to_document(), "prediction_trial_count": 1, "retrain_days": 365,
            },
        }, {},
    )
    monkeypatch.setattr(live_pointer, "read_live_pilot", lambda folder, found: certificate)
    learned = {"attempt": 34, "experiment_id": experiment, "settings_id": settings}
    policy = ChosenPolicy(trial=2, setting=allocation, learned_on=learned)
    recipe = {
        "trial": 2, "fingerprint": weights, "fold": 1, "roll_start": day.isoformat(), "rule": "grpo",
        "choices": allocation.choices(), "source": "soft_pilot", "soft_live_evidence": evidence_id,
        "learned_on": learned, "rule_setting": _rule_setting(policy), "trial_count": 1, "retrain_days": 365,
    }
    target = {
        "account": "live", "day": day.isoformat(), "attempt": 34, "experiment_id": experiment,
        "settings_id": settings, "allocation": recipe, "pointer": pointer.to_document(),
    }

    require_soft_live(tmp_path, active, pointer)
    require_soft_live(tmp_path, active, pointer, target=target, day=day)
    with pytest.raises(ValueError):
        require_soft_live(tmp_path, replace(active, pilot="f" * 64), pointer)
    with pytest.raises(ValueError):
        require_soft_live(tmp_path, active, replace(pointer, planned="9" * 64))
    for changed in (
        target | {"account": "paper"},
        target | {"day": "2027-02-03"},
        target | {"allocation": recipe | {"fingerprint": "9" * 64}},
        target | {"allocation": recipe | {"soft_live_evidence": "9" * 64}},
        target | {"allocation": recipe | {"source": "deployed"}},
    ):
        with pytest.raises(ValueError):
            require_soft_live(tmp_path, active, pointer, target=changed, day=day)
