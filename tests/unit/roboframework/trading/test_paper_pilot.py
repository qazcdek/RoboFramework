"""Verify paper pilot evidence without broker requests or opening a live account.

@doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
"""

import hashlib
import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance, OrderRequest, OrderSide, OrderType
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.services.market_days import MarketCalendar
from roboframework.services.trading import AFTER_CLOSE_DELAY, ORDER_DELAY, TradingDays, TradingDayState
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import MonthSources, Qualification
from roboframework.trading.journal import OrderJournal
from roboframework.trading.paper_pilot import (
    PilotPlan, Tier, check_strict_entry, evaluate_pilot, read_plan, record_close, register_plan,
)
from roboframework.trading.records import encode_request, encode_snapshot

_START = date(2027, 1, 4)
_REGISTERED = datetime(2027, 1, 1, 18, tzinfo=Market.KR.timezone)
_FINGERPRINT = "2" * 64
_GATE = "4" * 64
_EQUITY = Decimal("1000")


def _setup(tmp_path, tier: Tier, benchmark: Decimal | None, monkeypatch=None):
    paths = AccountPaths(tmp_path / "paper")
    paths.folder.mkdir()
    holidays = tmp_path / "market.json"
    holidays.write_text('{"2027": {"holidays": ["2027-01-05"]}}')
    calendar = MarketCalendar(holidays)
    research = None
    if tier is Tier.SOFT:
        from roboframework.experiments import research_gate

        research = tmp_path / "isolated" / "allocations"
        monkeypatch.setattr(research_gate, "verify_research_policy", lambda journal, number: {
            "prediction_experiment_id": "1" * 64,
            "policy_fingerprint": _FINGERPRINT,
            "gate1_evidence": _GATE, "prediction_attempt": 34, "settings_id": "5" * 64,
        })
    plan = PilotPlan(start=_START, registered_at=_REGISTERED, tier=tier, experiment_id="1" * 64,
                     trial=33, fingerprint=_FINGERPRINT, benchmark=benchmark, research_allocations=research)
    journal = OrderJournal(paths.folder)
    journal.append("adopted", at=_REGISTERED, snapshot=encode_snapshot(_snapshot(_REGISTERED)), baseline_equity=str(_EQUITY))
    stored = read_plan(paths, register_plan(paths, plan, calendar))
    assert stored == replace(plan, registered_days=plan.days(calendar), research_gate=_GATE if research else None)
    plan = stored
    return paths, calendar, plan, journal


def _snapshot(at: datetime) -> AccountSnapshot:
    return AccountSnapshot(
        mode=AccountMode.PAPER, taken_at=at, positions=(), open_orders=(),
        balances=(CashBalance(currency=Currency.KRW, cash=_EQUITY, available=_EQUITY),),
    )


def _day(
    paths, calendar, plan, journal, day: date, *, fingerprint: str = _FINGERPRINT,
    close: bool = True, used_history: str = "full", correct_order_target: bool = True,
    recovery: str | None = None,
):
    opening = datetime.combine(day, time(9), tzinfo=Market.KR.timezone)
    first_try = opening + ORDER_DELAY
    start = first_try if recovery is None else first_try + timedelta(seconds=5)
    finish = start + timedelta(seconds=1)
    closed = opening + AFTER_CLOSE_DELAY + timedelta(minutes=1)
    run = f"{day}-daily"
    target_copy = paths.service_targets_dir / f"{day}.json"
    target_copy.parent.mkdir(parents=True, exist_ok=True)
    target_copy.write_text(json.dumps({
        "format": "roboframework.daily-targets", "format_version": 1,
        "day": day.isoformat(), "account": "paper", "experiment_id": plan.experiment_id,
        "attempt": 34, "settings_id": "5" * 64, "full_history": {"used": used_history},
        "paper_pilot": plan.id if plan.tier is Tier.SOFT else None,
        "research_preview_sha256": "6" * 64 if plan.tier is Tier.SOFT else None,
        "allocation": {"rule": "grpo", "trial": plan.trial, "fingerprint": fingerprint,
                       "paper_research_gate": plan.research_gate},
    }))
    if plan.tier is Tier.SOFT:
        place = paths.folder / "paper-pilots" / plan.id / "targets"
        place.mkdir(parents=True, mode=0o700, exist_ok=True)
        admitted = place / target_copy.name
        admitted.write_bytes(target_copy.read_bytes())
        admitted.chmod(0o600)
        receipt = place / f"receipt-{day}.json"
        receipt.write_text(json.dumps({
            "format": "roboframework.paper-pilot-admission", "pilot": plan.id, "day": day.isoformat(),
            "preview_sha256": "6" * 64, "target_sha256": hashlib.sha256(admitted.read_bytes()).hexdigest(),
        }))
        receipt.chmod(0o600)
    target_sha256 = hashlib.sha256(target_copy.read_bytes()).hexdigest()
    TradingDays(paths.folder).write(TradingDayState(
        day=day,
        targets={"status": "done", "sha256": target_sha256},
        order={"status": "done", "exit_code": 0, "at": finish.isoformat()},
        after_close={"status": "done", "attempts": 1, "at": closed.isoformat(), "fills": 0, "sync": "off"},
    ))
    result_file = paths.results_dir / f"{run}.json"
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(json.dumps({
        "at": finish.isoformat(), "run_id": run, "account": "paper",
        "status": "done", "dry_run": False, "exit_code": 0, "orders": [],
    }))
    if recovery is not None:
        journal.append("run_started", at=first_try, run=run, day=day.isoformat(), target_sha256=target_sha256)
        if recovery == "submitted":
            request = OrderRequest(
                instrument=Instrument(market=Market.KR, asset_class=AssetClass.STOCK, symbol="000001"),
                side=OrderSide.BUY, quantity=Decimal(1), order_type=OrderType.MARKET, client_order_id="prior-order",
            )
            journal.append("submitting", at=first_try, run=run, request=encode_request(request), value="10")
        journal.append("error", at=first_try, run=run,
                       error="snapshot before: KisBrokerError: VTTC8434R failed: EGW00215 rate limited")
        journal.append("error", at=first_try, run=run, error="snapshot failed: KisBrokerError")
        journal.append("run_finished", at=first_try, run=run, status="broker_error", placed=0)
    recovery_tag = {} if recovery is None else {"recovered": True}
    journal.append("run_started", at=start, run=run, day=day.isoformat(),
                   target_sha256=target_sha256 if correct_order_target else "9" * 64, **recovery_tag)
    journal.append("account_state", at=start, run=run, state={"day_start_equity": "990", "equity": str(_EQUITY)})
    journal.append("run_finished", at=finish, run=run, status="done", placed=0)
    if close:
        record_close(paths, day, calendar, _snapshot(closed), journal.records(), data=None)


def test_strict_uses_five_consecutive_trading_days_without_a_return_requirement(tmp_path):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    assert len(days) == 5 and date(2027, 1, 5) not in days
    for day in days:
        _day(paths, calendar, plan, journal, day)
    early, _ = evaluate_pilot(paths, plan, calendar, today=days[-2])
    assert early["paper_requirements_met"] is False
    report, targets = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["paper_requirements_met"] is True
    assert report["performance_passed"] is None
    assert report["net_return"] is None
    assert len(targets) == 5


@pytest.mark.parametrize("fault", ["candidate", "no_reconciliation", "incident", "other_order_target"])
def test_bad_session_blocks_even_with_a_zero_exit_code(tmp_path, fault):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    for day in days[:-1]:
        _day(paths, calendar, plan, journal, day)
    day = days[-1]
    _day(
        paths, calendar, plan, journal, day,
        fingerprint="3" * 64 if fault == "candidate" else _FINGERPRINT,
        close=fault != "no_reconciliation", correct_order_target=fault != "other_order_target",
    )
    if fault == "incident":
        journal.append("error", at=datetime.combine(day, time(15), tzinfo=Market.KR.timezone),
                       run=f"{day}-daily", error="order unresolved")
    report, _ = evaluate_pilot(paths, plan, calendar, today=day)
    assert report["operations_passed"] is False
    assert day.isoformat() in report["problems"]


@pytest.mark.parametrize("first_attempt, passes", [("read_limit", True), ("submitted", False)])
def test_a_proven_order_free_snapshot_recovery_counts_as_one_completed_round(tmp_path, first_attempt, passes):
    """첫 조회 재시도는 증명된 무주문 경우만 검증일로 센다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    for day in days[:-1]:
        _day(paths, calendar, plan, journal, day)
    _day(paths, calendar, plan, journal, days[-1], recovery=first_attempt, close=passes)
    report, _ = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["operations_passed"] is passes
    assert report["paper_requirements_met"] is passes
    if not passes:
        assert "before any submission" in report["problems"][days[-1].isoformat()]


def test_strict_requires_the_full_history_model_in_all_five_rounds(tmp_path):
    """장부에는 같은 시도가 적혀도 이틀의 예측 학습 길이가 다르면 정식 검증에서 제외한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day, used_history="tested" if day == days[0] else "full")
    report, _ = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["paper_requirements_met"] is False
    assert "full-history model" in report["problems"][days[0].isoformat()]
    assert report["verified_sessions"] == [day.isoformat() for day in days[1:]]
    assert report["performance_passed"] is None


@pytest.mark.parametrize("benchmark,eligible", [(Decimal("0.01"), True), (Decimal("0.02"), False)])
def test_soft_uses_twenty_sessions_and_exceeds_predeclared_net_return(tmp_path, monkeypatch, benchmark, eligible):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading import paper_pilot

    monkeypatch.setattr(paper_pilot, "_account_close", lambda *_: "1020")
    paths, calendar, plan, journal = _setup(tmp_path, Tier.SOFT, benchmark, monkeypatch)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day)
    report, _ = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["operations_passed"] is True and report["required_sessions"] == 20
    assert report["net_return"] == "0.02"
    assert report["paper_requirements_met"] is eligible


def test_soft_rejects_a_cash_transfer_instead_of_counting_it_as_profit(tmp_path, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading import paper_pilot

    monkeypatch.setattr(paper_pilot, "_account_close", lambda *_: "1020")
    paths, calendar, plan, journal = _setup(tmp_path, Tier.SOFT, Decimal("0.01"), monkeypatch)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day)
    journal.append("transfer", at=datetime.combine(days[-1], time(19), tzinfo=Market.KR.timezone),
                   amount="50", note="deposit")
    report, _ = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["operations_passed"] is True
    assert report["net_return"] is None and not report["paper_requirements_met"]


def test_registration_requires_prospective_dates_and_strict_rejects_a_benchmark(tmp_path):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    _, _, plan, _ = _setup(tmp_path, Tier.STRICT, None)
    with pytest.raises(ValueError, match="before"):
        replace(plan, start=_REGISTERED.date())
    with pytest.raises(ValueError, match="no performance threshold"):
        replace(plan, benchmark=Decimal(".1"))


def test_strict_entry_rechecks_original_formal_qualification_for_exact_latest_candidate(tmp_path):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day)
    sources = MonthSources(
        paths=paths, calendar=calendar, choices=lambda file: {"top": {"strategy": "top"}},
        setting=lambda file: {"rule": "grpo"},
    )
    with pytest.raises(ValueError, match="formal qualification"):
        check_strict_entry(sources, calendar, plan.id, None, today=days[-1], last_day=days[-1])
    sources = replace(sources, qualify=lambda files: {day: Qualification(is_qualified=True) for day in files})
    target, bundle = check_strict_entry(sources, calendar, plan.id, None, today=days[-1], last_day=days[-1])
    assert bundle.experiment_id == plan.experiment_id
    assert target["allocation"]["fingerprint"] == _FINGERPRINT


def test_registration_preserves_the_days_it_pinned(tmp_path):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, _ = _setup(tmp_path, Tier.STRICT, None)
    calendar.path.write_text('{"2027": {"holidays": []}}')
    with pytest.raises(ValueError, match="calendar changed"):
        evaluate_pilot(paths, plan, calendar, today=plan.registered_days[-1])


def test_soft_pilot_requires_the_open_gate_report_of_its_exact_policy(tmp_path, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.experiments import research_gate

    paths, calendar, plan, _ = _setup(tmp_path, Tier.SOFT, Decimal("0.01"), monkeypatch)
    monkeypatch.setattr(research_gate, "verify_research_policy", lambda *_: {
        "prediction_experiment_id": plan.experiment_id,
        "policy_fingerprint": "3" * 64,
        "gate1_evidence": _GATE,
    })
    with pytest.raises(ValueError, match="not the planned"):
        evaluate_pilot(paths, plan, calendar, today=plan.registered_days[-1])
    sources = MonthSources(paths=paths, calendar=calendar)
    with pytest.raises(ValueError, match="strict paper pilot"):
        check_strict_entry(sources, calendar, plan.id, None, today=plan.registered_days[-1], last_day=plan.registered_days[-1])


def test_later_cash_movements_do_not_rewrite_closed_pilot_returns(tmp_path, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading import paper_pilot

    monkeypatch.setattr(paper_pilot, "_account_close", lambda *_: "1020")
    paths, calendar, plan, journal = _setup(tmp_path, Tier.SOFT, Decimal("0.01"), monkeypatch)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day)
    after = days[-1] + timedelta(days=1)
    journal.append("transfer", at=datetime.combine(after, time(19), tzinfo=Market.KR.timezone),
                   amount="50", note="deposit")
    report, _ = evaluate_pilot(paths, plan, calendar, today=after)
    assert report["net_return"] == "0.02"
    assert report["paper_requirements_met"] is True


def test_a_recorded_external_order_incident_invalidates_prior_reconciliation(tmp_path):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading.paper_pilot import record_order_incident

    paths, calendar, plan, journal = _setup(tmp_path, Tier.STRICT, None)
    days = plan.days(calendar)
    for day in days:
        _day(paths, calendar, plan, journal, day)
    at = datetime.combine(days[-1], time(19), tzinfo=Market.KR.timezone)
    record_order_incident(paths, days[-1], {"unknown_order"}, at=at)
    report, _ = evaluate_pilot(paths, plan, calendar, today=days[-1])
    assert report["paper_requirements_met"] is False
    assert "incident" in report["problems"][days[-1].isoformat()]


def test_soft_pilot_rechecks_exact_bytes_of_the_admitted_target(tmp_path, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    paths, calendar, plan, journal = _setup(tmp_path, Tier.SOFT, Decimal("0.01"), monkeypatch)
    first = plan.registered_days[0]
    _day(paths, calendar, plan, journal, first)
    report, _ = evaluate_pilot(paths, plan, calendar, today=first)
    assert report["verified_sessions"] == [first.isoformat()]
    admitted = paths.folder / "paper-pilots" / plan.id / "targets" / f"{first}.json"
    admitted.write_bytes(admitted.read_bytes() + b"\n")
    report, _ = evaluate_pilot(paths, plan, calendar, today=first)
    assert not report["verified_sessions"]
    assert "admission receipt" in report["problems"][first.isoformat()]
