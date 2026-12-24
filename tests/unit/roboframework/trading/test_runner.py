"""하루 주문 한 회의 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
"""

import json
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, ZeroCostModel
from roboframework.broker import AccountMode, OrderSide
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RejectReason, RiskGate
from roboframework.trading import IssueKind, OrderJournal, OrderRunner, RunStatus

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
PRICES = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
# ALPHA 30%를 사고 BETA를 모두 판다.
TARGET = TargetWeights(as_of=NOW, weights={ALPHA: Decimal("0.3")}, cash={Currency.KRW: Decimal("0.7")})


class Clock:
    """테스트가 옮길 수 있는 시계.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def setup(tmp_path: Path, broker_class):
    """1,000만 원 계좌(BETA 100주, 현금 900만 원)와 위험 관리 설정, 주문 기록.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def make(settings: str = 'max_position_weight = "0.5"\n', cost_model=None, adopt: bool = True):
        risk_dir = tmp_path / "risk"
        risk_dir.mkdir(exist_ok=True)
        (risk_dir / "risk.toml").write_text(settings, encoding="utf-8")
        broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
        clock = Clock()
        journal = OrderJournal(tmp_path / "journal")
        runner = OrderRunner(
            broker=broker,
            gate=RiskGate(risk_dir / "risk.toml"),
            journal=journal,
            cost_model=cost_model or ZeroCostModel(),
            clock=clock,
        )
        if adopt:
            runner.adopt(prices=PRICES)
        return runner, broker, journal, clock, risk_dir

    return make


def _types(journal: OrderJournal) -> list[str]:
    return [record["type"] for record in journal.records()]


def test_normal_flow_sells_first_and_records(setup) -> None:
    """맞춰 보기 → 계좌 상태 → 배분 → 위험 관리 → 매도 먼저·매수 나중 → 기록.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup()

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.DONE
    assert result.run_id == "2026-12-24-daily"
    assert [(r.side, r.instrument, r.quantity) for r in broker.placed] == [
        (OrderSide.SELL, BETA, Decimal(100)),
        (OrderSide.BUY, ALPHA, Decimal(300)),
    ]
    assert [r.client_order_id for r in broker.placed] == ["20261224-daily-001", "20261224-daily-002"]
    assert [o.order_id for o in result.orders] == ["B1", "B2"]
    assert _types(journal) == [
        "adopted", "run_started", "snapshot", "reconciled", "account_state", "allocation",
        "decision", "decision", "submitting", "placed", "submitting", "placed", "snapshot", "run_finished",
    ]
    records = journal.records()
    state = next(r for r in records if r["type"] == "account_state")["state"]
    assert state["equity"] == "10000000" and state["baseline_equity"] == "10000000"
    assert state["day_start_equity"] == "10000000" and state["cash"] == "9000000"
    assert records[-1]["status"] == "done" and records[-1]["placed"] == 2


def test_risk_rejection_skips_only_rejected(setup) -> None:
    """위험 관리가 거부한 주문은 내지 않고, 판정을 기록한다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup('max_position_weight = "0.5"\nmax_order_value = 1000000\n')

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.DONE
    assert [r.side for r in broker.placed] == [OrderSide.SELL]
    rejected = [d for d in result.decisions if not d.approved]
    assert [r.reason for r in rejected[0].rejections] == [RejectReason.ORDER_VALUE]
    decisions = [r for r in journal.records() if r["type"] == "decision"]
    assert [d["approved"] for d in decisions] == [True, False]
    assert decisions[1]["rejections"][0]["reason"] == "order_value"


def test_halt_before_run(setup) -> None:
    """긴급 정지가 켜져 있으면 아무 주문도 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, risk_dir = setup()
    (risk_dir / "HALT").touch()

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.HALTED
    assert broker.placed == []
    assert all(d.rejections[0].reason is RejectReason.HALTED for d in result.decisions)


def test_halt_while_placing(setup) -> None:
    """주문 중에 긴급 정지가 켜지면 남은 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, risk_dir = setup()
    broker.on_place = lambda request: (risk_dir / "HALT").touch()

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.HALTED
    assert len(broker.placed) == 1


def test_broken_risk_settings_place_nothing(setup) -> None:
    """위험 관리 설정이 망가졌으면 아무 주문도 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, _ = setup("max_daily_loss = 0.03\n")

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.HALTED
    assert broker.placed == []


def test_same_run_twice_places_once(setup) -> None:
    """같은 날 같은 회차를 다시 돌리면 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, _ = setup()
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.DONE

    again = runner.run_once(target=TARGET, prices=PRICES)

    assert again.status is RunStatus.ALREADY_RAN
    assert len(broker.placed) == 2


def test_open_own_orders_stop_next_run_and_fills_pass(setup) -> None:
    """기록의 주문이 미체결이면 멈추고, 체결된 뒤에는 범위 안이라 다음 날 돈다. 하루 시작 평가액은 다시 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    runner, broker, journal, clock, _ = setup()
    runner.run_once(target=TARGET, prices=PRICES)

    second = runner.run_once(target=TARGET, prices=PRICES, run_name="second")
    assert second.status is RunStatus.RECONCILE_STOPPED
    assert {i.kind for i in second.issues} == {IssueKind.OWN_OPEN_ORDER}

    broker.fill_all()
    third = runner.run_once(target=TARGET, prices=PRICES, run_name="third")
    assert third.status is RunStatus.DONE
    assert third.issues == ()
    states = [r["state"] for r in journal.records() if r["type"] == "account_state"]
    assert states[-1]["day_start_equity"] == states[0]["day_start_equity"]
    assert states[-1]["order_count_today"] == 2

    clock.now = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.DONE


def test_unknown_order_and_position_stop(setup) -> None:
    """증권사에만 있는 보유는 멈추고 주문하지 않는다. 사람이 받아들이면 다시 돈다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    runner, broker, _, _, _ = setup()
    broker.positions[ALPHA] = Decimal(7)

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.RECONCILE_STOPPED
    assert [(i.kind, i.instrument) for i in result.issues] == [(IssueKind.POSITION_MISMATCH, ALPHA)]
    assert broker.placed == []
    runner.adopt(prices=PRICES)
    assert runner.run_once(target=TARGET, prices=PRICES, run_name="retry").status is RunStatus.DONE


def test_unfinished_run_and_not_adopted(setup) -> None:
    """받아들이지 않았으면 멈추고, 끝나지 않은 회차가 있으면 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup(adopt=False)
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.NOT_ADOPTED

    runner.adopt(prices=PRICES)
    journal.append("run_started", at=NOW, run="2026-12-23-daily", day="2026-12-23")
    result = runner.run_once(target=TARGET, prices=PRICES)
    assert result.status is RunStatus.INTERRUPTED
    assert "2026-12-23-daily" in result.message
    assert broker.placed == []


def test_broker_errors(setup) -> None:
    """첫 조회가 실패하면 멈추고, 주문이 실패하면 남은 주문을 내지 않는다. 실패한 주문은 다음 맞춰 보기의 범위에 든다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup()
    broker.fail_snapshot = True
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.BROKER_ERROR
    assert broker.placed == []
    assert journal.records()[-1]["status"] == "broker_error"

    broker.fail_snapshot = False
    broker.fail_place_at = 1
    failed = runner.run_once(target=TARGET, prices=PRICES, run_name="again")
    assert failed.status is RunStatus.PLACE_FAILED
    assert broker.placed == []
    assert "place_failed" in _types(journal)

    broker.fail_place_at = None
    later = runner.run_once(target=TARGET, prices=PRICES, run_name="later")
    assert later.status is RunStatus.DONE
    assert len(broker.placed) == 2


def test_live_account_is_refused(setup) -> None:
    """실전 계좌에는 주문하지 않고 받아들이지도 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#1-원칙
    """
    runner, broker, _, _, _ = setup()
    broker.account_mode = AccountMode.LIVE

    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.LIVE_ACCOUNT
    assert broker.placed == []
    with pytest.raises(ValueError):
        runner.adopt(prices=PRICES)


def test_locked_journal(setup) -> None:
    """다른 프로세스가 기록을 잡고 있으면 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
    """
    runner, broker, journal, _, _ = setup()

    with OrderJournal(journal.path.parent).lock():
        assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.LOCKED
    assert broker.placed == []


def test_transfers_and_readoption_keep_baseline(setup) -> None:
    """입출금은 기준 평가액에 더하고, 다시 받아들여도 기준을 잇는다.

    @doc: knowledge/semantic/design/EngineTrading.md#5-평가액
    """
    runner, broker, journal, _, _ = setup()
    runner.record_transfer(Decimal(1_000_000), note="deposit")
    broker.cash += Decimal(1_000_000)
    with pytest.raises(ValueError):
        runner.record_transfer(Decimal(0))

    assert journal.view().baseline_equity == Decimal(11_000_000)
    runner.adopt(prices=PRICES, note="checked")
    assert journal.view().baseline_equity == Decimal(11_000_000)
    runner.adopt(prices=PRICES, baseline_equity=Decimal(12_000_000))
    assert journal.view().baseline_equity == Decimal(12_000_000)
    runner.run_once(target=TARGET, prices=PRICES)
    state = next(r for r in journal.records() if r["type"] == "account_state")["state"]
    assert state["baseline_equity"] == "12000000" and state["equity"] == "11000000"


def test_adopt_refuses_open_orders(setup) -> None:
    """미체결 주문이 있으면 받아들이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    runner, broker, _, _, _ = setup()
    runner.run_once(target=TARGET, prices=PRICES)

    with pytest.raises(ValueError, match="open orders"):
        runner.adopt(prices=PRICES)


def test_missing_prices(setup) -> None:
    """보유의 가격이 없으면 계좌 오류, 목표 종목의 가격이 없으면 배분 오류다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, _ = setup()
    assert runner.run_once(target=TARGET, prices={ALPHA: Decimal(10_000)}).status is RunStatus.ACCOUNT_ERROR
    result = runner.run_once(target=TARGET, prices={BETA: Decimal(10_000)}, run_name="b")
    assert result.status is RunStatus.ALLOCATION_ERROR
    assert broker.placed == []
    with pytest.raises(ValueError):
        runner.run_once(target=TARGET, prices=PRICES, run_name="Bad Name")
    with pytest.raises(TypeError):
        runner.run_once(target=TARGET, prices={ALPHA: 10_000.0})  # type: ignore[dict-item]


def test_kis_cost_model(setup) -> None:
    """KisCostModel을 받아 그날의 세율로 배분한다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup(cost_model=KisCostModel.bankis())

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.DONE
    allocation = next(r for r in journal.records() if r["type"] == "allocation")
    assert Decimal(allocation["total_cost"]) > 0
    assert json.dumps(allocation)


def test_does_not_import_llm() -> None:
    """주문 구성 요소는 LLM 패키지를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#1-원칙
    """
    code = (
        "import sys, roboframework.trading; "
        "bad = [m for m in sys.modules if m.startswith('roboframework.llm')]; "
        "raise SystemExit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_dry_run_reviews_without_writing(setup) -> None:
    """시험 회차는 판정까지 하고 주문하지 않으며 기록에 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#62-시험-회차
    """
    runner, broker, journal, _, _ = setup()
    before = journal.records()

    result = runner.run_once(target=TARGET, prices=PRICES, dry_run=True)

    assert result.status is RunStatus.DONE and result.dry_run
    assert len(result.decisions) == 2 and result.orders == ()
    assert broker.placed == []
    assert journal.records() == before
    real = runner.run_once(target=TARGET, prices=PRICES)
    assert real.status is RunStatus.DONE and not real.dry_run
    with pytest.raises(TypeError):
        runner.run_once(target=TARGET, prices=PRICES, dry_run=1)  # type: ignore[arg-type]
