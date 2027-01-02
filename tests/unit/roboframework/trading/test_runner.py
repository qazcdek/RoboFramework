"""하루 주문 한 회의 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
"""

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from roboframework.allocation import KisCostModel, ZeroCostModel
from roboframework.broker import AccountMode, CashBalance, OrderSide
from roboframework.broker.kis import KisPaperBroker
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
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


def test_paper_round_records_the_target_bytes_it_used(setup) -> None:
    """모의 회차가 실제 읽은 목표 파일의 지문을 회차의 첫 줄에 기록한다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, _, journal, _, _ = setup()
    digest = "a" * 64
    preview = runner.run_once(target=TARGET, prices=PRICES, targets_sha256=digest, dry_run=True)
    assert preview.status is RunStatus.DONE and _types(journal) == ["adopted"]
    result = runner.run_once(target=TARGET, prices=PRICES, targets_sha256=digest)
    assert result.status is RunStatus.DONE
    assert journal.records()[1]["target_sha256"] == digest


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


@pytest.mark.parametrize("available", ["0", "50000"])
def test_paper_settlement_debt_stops_both_sides_without_changing_buying_power(
    setup, monkeypatch: pytest.MonkeyPatch, available: str,
) -> None:
    """D+2 예수금이 음수인 모의 계좌는 매수 가능 금액과 관계없이 매매하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup()
    balance = CashBalance(currency=Currency.KRW, cash=Decimal("-1000"), available=Decimal(available))
    monkeypatch.setattr(broker, "_get_balances", lambda: [balance])

    preview = runner.run_once(target=TARGET, prices=PRICES, dry_run=True)

    assert preview.status is RunStatus.DONE and preview.unpaid == Decimal("1000")
    assert preview.account is not None and preview.account.cash == Decimal(available)
    assert preview.cash is not None and preview.cash.actual == Decimal("-1000")
    assert preview.decisions == () and broker.placed == []
    assert _types(journal) == ["adopted"]

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.DONE and result.unpaid == Decimal("1000")
    assert result.allocation is not None and result.allocation.unpaid == result.unpaid
    assert result.allocation.trades == {} and result.allocation.target_shares == {BETA: 100}
    assert result.decisions == () and broker.placed == []
    assert next(row["unpaid"] for row in journal.records() if row["type"] == "allocation") == "1000"
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.ALREADY_RAN


def test_paper_debt_preserves_account_reconciliation(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """미수금을 알면서도 다른 맞춰 보기 오류는 그대로 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, _, _, _ = setup()
    balance = CashBalance(currency=Currency.KRW, cash=Decimal("-1000"), available=Decimal("50000"))
    monkeypatch.setattr(broker, "_get_balances", lambda: [balance])
    broker.positions[ALPHA] = Decimal(1)

    result = runner.run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.RECONCILE_STOPPED and result.unpaid == Decimal("1000")
    assert result.issues and result.allocation is None and broker.placed == []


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


@pytest.mark.parametrize(
    ("refusals", "recovery", "recovery_status"),
    [
        pytest.param(1, None, None, id="recovers"),
        pytest.param(4, "trade", RunStatus.DONE, id="one-approved-recovery"),
        pytest.param(4, "throttled", RunStatus.BROKER_ERROR, id="recovery-throttled"),
        pytest.param(4, "unknown", RunStatus.RECONCILE_STOPPED, id="unknown-day-order"),
        pytest.param(4, "history-fails", RunStatus.BROKER_ERROR, id="history-read-failed"),
    ],
)
def test_paper_ledger_throttle_in_order_round(
    tmp_path: Path, refusals: int, recovery: str | None, recovery_status: RunStatus | None,
) -> None:
    """모의 잔고의 호출 제한과 첫 조회 실패 뒤 한 번의 지정 복구를 확인한다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    balance = "VTTC8434R"
    calls: list[tuple[str, str]] = []
    history_requests: list[int] = []
    open_orders: list[dict[str, str]] = []
    history: list[dict[str, str]] = []
    fail_history = False
    waits: list[float] = []
    refusals_left = 0

    def reply(payload: dict, status: int = 200) -> HttpResponse:
        return HttpResponse(status=status, body=json.dumps(payload).encode())

    def fake_http(request: HttpRequest) -> HttpResponse:
        nonlocal refusals_left
        url = urlsplit(request.url)
        tr_id = request.headers.get("tr_id", "")
        calls.append((request.method, tr_id))
        if url.path == "/oauth2/tokenP":
            return reply({"access_token": "PAPER-FIXTURE-TOKEN", "expires_in": 86400})
        if tr_id == balance and refusals_left:
            refusals_left -= 1
            return reply({"rt_cd": "1", "msg_cd": "EGW00215", "msg1": "rate limit exceeded"}, status=500)
        if tr_id == "VTTC0012U":
            body = json.loads(request.body or b"{}")
            assert request.method == "POST"
            assert body["PDNO"] == ALPHA.symbol and body["ORD_DVSN"] == "01" and body["ORD_QTY"] == "300"
            open_orders.append({
                "ord_dt": "20261224", "ord_tmd": "090000", "odno": "0000000001", "pdno": body["PDNO"],
                "ord_qty": body["ORD_QTY"], "tot_ccld_qty": "0", "rmn_qty": body["ORD_QTY"],
            })
            return reply({"rt_cd": "0", "output": {"ODNO": "0000000001", "ORD_TMD": "090000"}})
        assert request.method == "GET"
        query = parse_qs(url.query)
        if tr_id == "VTTC0081R" and query.get("INQR_DVSN") == ["01"]:
            assert query["INQR_STRT_DT"] == query["INQR_END_DT"] == ["20261224"]
            history_requests.append(len(calls) - 1)
            if fail_history:
                return reply({"rt_cd": "1", "msg_cd": "EGW00000"}, status=500)
            return reply({"rt_cd": "0", "output1": history, "output2": {"tot_ord_qty": str(len(history))}})
        payload = {
            balance: {"output1": [], "output2": [{"prvs_rcdl_excc_amt": "10000000"}]},
            "VTTC8908R": {"output": {"nrcvb_buy_amt": "10000000"}},
            "VTTC0081R": {"output1": open_orders},
        }[tr_id]
        return reply({"rt_cd": "0", **payload})

    broker = KisPaperBroker(
        app_key="TEST-PAPER-KEY", app_secret="TEST-PAPER-SECRET", account_number="00000000",
        token_path=tmp_path / "token.json", order_journal_path=tmp_path / "broker-orders.json",
        http=fake_http, clock=Clock(), monotonic=lambda: 0.0, sleep=waits.append, call_interval=timedelta(0),
    )
    risk = tmp_path / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    journal = OrderJournal(tmp_path / "journal")
    runner = OrderRunner(broker=broker, gate=RiskGate(risk), journal=journal, cost_model=ZeroCostModel(), clock=Clock())
    runner.adopt(prices=PRICES)
    calls.clear()
    refusals_left = refusals

    result = runner.run_once(target=TARGET, prices=PRICES)

    expected_status = RunStatus.DONE if refusals == 1 else RunStatus.BROKER_ERROR
    expected_count = int(refusals == 1)
    assert result.status is expected_status
    balance_attempts = refusals + expected_count
    assert calls[:balance_attempts] == [("GET", balance)] * balance_attempts
    if not expected_count:
        assert len(calls) == balance_attempts
    assert waits == list(range(1, min(refusals, 3) + 1))
    assert [tr_id for method, tr_id in calls if method == "POST"] == ["VTTC0012U"] * expected_count
    assert [order.request.client_order_id for order in result.orders] == ["20261224-daily-001"] * expected_count
    assert _types(journal).count("submitting") == expected_count
    assert _types(journal).count("placed") == expected_count
    finished = journal.records()[-1]
    assert finished["type"] == "run_finished"
    assert finished["status"] == expected_status.value and finished["placed"] == expected_count

    call_count = len(calls)
    assert runner.run_once(target=TARGET, prices=PRICES).status is RunStatus.ALREADY_RAN
    assert len(calls) == call_count and journal.records()[-1] == finished
    assert history_requests == []

    if recovery is None:
        return
    before = journal.records()
    refusals_left = 4 if recovery == "throttled" else 0
    fail_history = recovery == "history-fails"
    if recovery == "unknown":
        history.append({
            "ord_dt": "20261224", "ord_tmd": "090000", "odno": "0000000099", "pdno": ALPHA.symbol,
            "ord_qty": "1", "tot_ccld_qty": "1", "rmn_qty": "0", "rjct_qty": "0", "cncl_cfrm_qty": "0",
            "cncl_yn": "N", "sll_buy_dvsn_cd": "02", "ord_dvsn_cd": "01",
        })

    retried = runner.run_once(target=TARGET, prices=PRICES, recover_paper_snapshot=True)

    records = journal.records()
    assert retried.status is recovery_status
    assert retried.run_id == result.run_id == "2026-12-24-daily"
    assert records[:len(before)] == before
    start = records[len(before)]
    assert start["type"] == "run_started" and start["run"] == result.run_id and start["recovered"] is True
    assert len(history_requests) == int(recovery != "throttled")
    posts = [index for index, call in enumerate(calls) if call == ("POST", "VTTC0012U")]
    assert len(posts) == int(recovery == "trade")
    if posts:
        assert history_requests[0] < posts[0]
        assert [order.request.client_order_id for order in retried.orders] == ["20261224-daily-001"]
    assert _types(journal).count("submitting") == _types(journal).count("placed") == len(posts)
    assert records[-1]["type"] == "run_finished"
    assert records[-1]["status"] == retried.status.value and records[-1]["placed"] == len(posts)

    call_count = len(calls)
    assert runner.run_once(target=TARGET, prices=PRICES, recover_paper_snapshot=True).status is RunStatus.ALREADY_RAN
    assert len(calls) == call_count and journal.records() == records


@pytest.mark.parametrize("after_submit", [False, True], ids=["other-snapshot-error", "unconfirmed-submit"])
def test_paper_snapshot_recovery_rejects_other_failures(setup, monkeypatch: pytest.MonkeyPatch, after_submit: bool) -> None:
    """다른 첫 조회 오류와 접수 여부를 모르는 주문 뒤에는 복구하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    runner, broker, journal, _, _ = setup()
    broker.fail_snapshot = not after_submit
    broker.fail_place_at = 1 if after_submit else None
    failed = runner.run_once(target=TARGET, prices=PRICES)
    assert failed.status is (RunStatus.PLACE_FAILED if after_submit else RunStatus.BROKER_ERROR)
    records = journal.records()
    assert ("submitting" in _types(journal)) is after_submit
    assert records[-1]["placed"] == 0

    def unexpected_snapshot() -> None:
        pytest.fail("a refused recovery must not query the broker")

    monkeypatch.setattr(broker, "snapshot", unexpected_snapshot)
    denied = runner.run_once(target=TARGET, prices=PRICES, recover_paper_snapshot=True)
    assert denied.status is RunStatus.ALREADY_RAN
    assert broker.placed == [] and journal.records() == records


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


def _day(clock: Clock, day: int, hour: int = 0) -> None:
    clock.now = datetime(2026, 12, day, hour, 0, tzinfo=UTC)


def _fallen(price: str) -> dict[Instrument, Decimal]:
    return {ALPHA: Decimal(10_000), BETA: Decimal(price)}


def _held_beta(setup, **options):
    """BETA 500주와 현금 500만 원(1,000만 원)을 받아들인 계좌."""
    runner, broker, journal, clock, risk_dir = setup(adopt=False, **options)
    broker.cash, broker.positions = Decimal(5_000_000), {BETA: Decimal(500)}
    runner.adopt(prices=PRICES)
    return runner, broker, journal, clock, risk_dir


# BETA 50%를 그대로 든다. 매매가 없는 날을 만든다.
HOLD = TargetWeights(as_of=NOW, weights={BETA: Decimal("0.5")}, cash={Currency.KRW: Decimal("0.5")})
# BETA를 모두 팔고 ALPHA를 산다.
SWITCH = TargetWeights(as_of=NOW, weights={ALPHA: Decimal("0.3")}, cash={Currency.KRW: Decimal("0.7")})


def _reasons(result) -> dict[OrderSide, list[RejectReason]]:
    return {d.request.side: [r.reason for r in d.rejections] for d in result.decisions}


def _starts(journal: OrderJournal) -> list[str]:
    return [r["state"]["day_start_equity"] for r in journal.records() if r["type"] == "account_state"]


@pytest.mark.parametrize(("price", "blocked"), [("9400", True), ("9402", False), ("11000", False)])
def test_daily_loss_blocks_buys_when_run_once_a_day(setup, price: str, blocked: bool) -> None:
    """하루 한 번 도는 회차에서 앞 거래일부터의 손실이 한도(3%)에 닿으면 매수만 막히고 매도는 나간다.

    @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
    """
    runner, broker, journal, clock, _ = _held_beta(setup)
    assert runner.run_once(target=HOLD, prices=PRICES).status is RunStatus.DONE
    assert broker.placed == []
    _day(clock, 28)

    dry = runner.run_once(target=SWITCH, prices=_fallen(price), dry_run=True)
    result = runner.run_once(target=SWITCH, prices=_fallen(price))

    assert result.status is RunStatus.DONE
    assert _reasons(dry) == _reasons(result) == {
        OrderSide.SELL: [], OrderSide.BUY: [RejectReason.DAILY_LOSS] if blocked else []}
    assert [r.side for r in broker.placed] == [OrderSide.SELL] + ([] if blocked else [OrderSide.BUY])
    assert _starts(journal) == ["10000000", "10000000"]


def test_daily_loss_first_run_gap_and_the_next_day(setup) -> None:
    """받아들인 뒤의 첫 회차는 기준 평가액부터, 쉰 뒤는 쉬기 앞부터 세고, 막힌 다음 날은 풀린다. 시험 회차는 풀지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
    """
    runner, broker, journal, clock, _ = _held_beta(setup)
    _day(clock, 28)
    first = runner.run_once(target=SWITCH, prices=_fallen("9400"), dry_run=True)
    assert _reasons(first)[OrderSide.BUY] == [RejectReason.DAILY_LOSS]
    runner.run_once(target=HOLD, prices=_fallen("9800"))
    broker.open = []  # 비중을 맞추는 작은 매수는 체결되지 않고 끝났다.
    # 29일은 스위치가 꺼진 날처럼 계좌 상태가 없다. 30일에는 28일부터의 손실(9,900,000 → 9,600,000)을 센다.
    journal.append("run_started", at=clock.now, run="2026-12-29-daily", day="2026-12-29")
    journal.append("run_finished", at=clock.now, run="2026-12-29-daily", status="auto_off", placed=0)
    for day in (30, 31):
        _day(clock, day)
        dry = runner.run_once(target=SWITCH, prices=_fallen("9200"), dry_run=True)
        assert _reasons(dry)[OrderSide.BUY] == [RejectReason.DAILY_LOSS]
    # 진짜 회차가 돌아 평가액이 남으면 다음 날은 그 평가액부터 센다.
    runner.run_once(target=HOLD, prices=_fallen("9200"))
    clock.now = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)
    after = runner.run_once(target=SWITCH, prices=_fallen("9200"))
    assert _reasons(after) == {OrderSide.SELL: [], OrderSide.BUY: []}
    assert _starts(journal) == ["10000000", "9900000", "9600000"]


@pytest.mark.parametrize("amount", ["-4000000", "4000000"])
def test_daily_loss_leaves_out_transfers(setup, amount: str) -> None:
    """적은 입금과 출금은 하루의 손익으로 세지 않는다. 같은 날 회차 사이의 것도 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#52-입출금
    """
    runner, broker, journal, clock, _ = _held_beta(setup)
    moved = Decimal(amount)
    runner.run_once(target=HOLD, prices=PRICES)
    broker.cash += moved
    runner.record_transfer(moved)
    _day(clock, 28)
    assert _reasons(runner.run_once(target=SWITCH, prices=PRICES, dry_run=True))[OrderSide.BUY] == []
    lost = runner.run_once(target=SWITCH, prices=_fallen("9100"), dry_run=True)
    assert _reasons(lost)[OrderSide.BUY] == [RejectReason.DAILY_LOSS]
    runner.run_once(target=TargetWeights(as_of=NOW, weights={}, cash={Currency.KRW: Decimal(1)}), prices=PRICES)
    broker.fill_all()
    broker.cash += moved / 4
    runner.record_transfer(moved / 4)
    again = runner.run_once(target=SWITCH, prices=PRICES, run_name="second")
    assert _reasons(again)[OrderSide.BUY] == []
    assert _starts(journal) == ["10000000", str(10_000_000 + int(moved)), str(Decimal(10_000_000) + moved + moved / 4)]


def test_daily_loss_survives_adopting_again_and_same_day_runs(setup) -> None:
    """다시 받아들이거나 같은 날 회차를 다시 돌려도 손실이 지워지지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
    """
    runner, broker, journal, clock, _ = _held_beta(setup)
    runner.run_once(target=HOLD, prices=PRICES)
    _day(clock, 28)
    fallen = _fallen("9400")
    runner.adopt(prices=fallen, baseline_equity=Decimal(9_700_000))
    for name in ("daily", "second"):
        assert runner.run_once(target=HOLD, prices=fallen, run_name=name).status is RunStatus.DONE
        result = runner.run_once(target=SWITCH, prices=fallen, run_name="look", dry_run=True)
        assert _reasons(result)[OrderSide.BUY] == [RejectReason.DAILY_LOSS]
    assert _starts(journal) == ["10000000"] * 3


def test_daily_loss_base_falls_back_to_the_baseline_or_stops(setup) -> None:
    """기준이 0 이하가 되면 기준 평가액을 쓰고, 그것도 0 이하면 멈춘다. 새 기준 평가액으로 받아들이면 다시 돈다.

    @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
    """
    runner, broker, journal, clock, _ = _held_beta(setup)
    runner.run_once(target=HOLD, prices=PRICES)
    runner.record_transfer(Decimal(-10_000_000))
    _day(clock, 28)
    stopped = runner.run_once(target=HOLD, prices=PRICES)
    assert stopped.status is RunStatus.ACCOUNT_ERROR and broker.placed == []
    runner.adopt(prices=PRICES, baseline_equity=Decimal(10_200_000))
    assert runner.run_once(target=HOLD, prices=PRICES, run_name="again").status is RunStatus.DONE
    assert _starts(journal)[-1] == "10200000"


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
