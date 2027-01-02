"""체결 내역 읽기의 단위 테스트. 증권사는 가짜이고 외부 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, TradeSide, ZeroCostModel
from roboframework.broker import AccountMode, OrderFillSummary, OrderSide
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main
from roboframework.trading.fills import record_fills

DAY1 = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
DAY2 = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
TRADE_DAY = date(2026, 12, 24)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
GAMMA = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)
PRICES = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
COSTS = KisCostModel.bankis()


def _summary(order_id: str, instrument: Instrument, side: OrderSide, quantity: int, price: int, **extra):
    return OrderFillSummary(
        order_id=order_id,
        instrument=instrument,
        side=side,
        filled_quantity=Decimal(quantity),
        average_price=Decimal(price),
        filled_amount=Decimal(quantity * price),
        ordered_at=datetime(2026, 12, 24, 0, 1, tzinfo=UTC),
        **extra,
    )


@pytest.fixture
def account(tmp_path: Path, broker_class):
    """받아들인 계좌에서 하루 회차를 돌아 B1(BETA 100주 매도)과 B2(ALPHA 300주 매수)를 낸 상태.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    paths = AccountPaths(tmp_path / "account")
    risk = tmp_path / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    now = {"at": DAY1}

    def runner() -> OrderRunner:
        return OrderRunner(
            broker=broker,
            gate=RiskGate(risk),
            journal=OrderJournal(paths.folder),
            cost_model=ZeroCostModel(),
            clock=lambda: now["at"],
        )

    runner().adopt(prices=PRICES)
    target = TargetWeights(as_of=DAY1, weights={ALPHA: Decimal("0.3")}, cash={Currency.KRW: Decimal("0.7")})
    assert runner().run_once(target=target, prices=PRICES).status is RunStatus.DONE

    def again(at: datetime):
        now["at"] = at
        return runner().run_once(target=target, prices=PRICES, run_name="later")

    def run_on(at: datetime, weight: str):
        now["at"] = at
        changed = TargetWeights(as_of=at, weights={ALPHA: Decimal(weight)}, cash={Currency.KRW: 1 - Decimal(weight)})
        return runner().run_once(target=changed, prices=PRICES)

    return {"paths": paths, "broker": broker, "journal": OrderJournal(paths.folder), "again": again, "tmp": tmp_path,
            "run_on": run_on}


def _record(account):
    return record_fills(account["journal"], account["broker"], day=TRADE_DAY, cost_model=COSTS, at=DAY2)


def _fills(account) -> list[dict]:
    return [r for r in account["journal"].records() if r["type"] == "fill"]


def test_all_filled_with_estimated_cost(account) -> None:
    """모두 체결: 주문마다 fill 줄 하나, 증권사가 주지 않은 비용은 null, 어림은 estimated_cost에 따로.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    account["broker"].fill_summaries = [
        _summary("B1", BETA, OrderSide.SELL, 100, 10_050),
        _summary("B2", ALPHA, OrderSide.BUY, 300, 9_990, notified_at=datetime(2026, 12, 24, 0, 2, tzinfo=UTC)),
    ]

    report = _record(account)

    assert report.issues == () and report.unchanged == 0
    sell, buy = _fills(account)
    assert sell["client_order_id"] == "20261224-daily-001" and sell["order_id"] == "B1"
    assert sell["side"] == "sell" and sell["instrument"]["symbol"] == "000002"
    assert sell["filled_quantity"] == "100" and sell["added_quantity"] == "100"
    assert sell["average_price"] == "10050" and sell["filled_amount"] == "1005000"
    assert sell["fee"] is None and sell["tax"] is None and sell["day"] == "2026-12-24"
    assert sell["original_order_id"] is None and sell["notified_at"] is None
    expected = COSTS.on(TRADE_DAY).estimate(side=TradeSide.SELL, instrument=BETA, quantity=100, price=Decimal(10_050))
    assert Decimal(sell["estimated_cost"]) == expected > 0
    assert buy["notified_at"] == "2026-12-24T00:02:00+00:00"
    assert "run" not in buy


def test_broker_fee_and_tax_kept_apart_from_estimate(account) -> None:
    """증권사가 비용을 주면 fee·tax에 그대로 두고 어림과 섞지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    account["broker"].fill_summaries = [
        _summary("B1", BETA, OrderSide.SELL, 100, 10_000, fee=Decimal(150), tax=Decimal(2000))
    ]

    _record(account)

    [line] = _fills(account)
    assert line["fee"] == "150" and line["tax"] == "2000" and line["estimated_cost"] != "2150"


def test_partial_then_more_and_running_twice(account) -> None:
    """일부 체결 뒤 더 체결되면 새 줄을 더하고 옛 줄은 그대로다. 같은 값으로 두 번 돌리면 적지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    broker = account["broker"]
    broker.fill_summaries = [_summary("B2", ALPHA, OrderSide.BUY, 100, 10_000)]
    _record(account)
    first = _fills(account)

    again = _record(account)
    assert again.written == () and again.unchanged == 1 and _fills(account) == first

    broker.fill_summaries = [_summary("B2", ALPHA, OrderSide.BUY, 300, 10_020)]
    later = _record(account)

    lines = _fills(account)
    assert lines[0] == first[0]
    assert len(lines) == 2 and lines[1]["filled_quantity"] == "300" and lines[1]["added_quantity"] == "200"
    assert later.issues == ()


def test_no_fills(account) -> None:
    """체결이 없으면 아무것도 적지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    report = _record(account)

    assert report.written == () and report.unchanged == 0 and report.issues == ()
    assert _fills(account) == []


def test_unknown_and_mismatched_orders_are_reported(account) -> None:
    """우리 주문이 아닌 체결과 종목·방향이 다른 체결은 적지 않고 문제로 알린다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    account["broker"].fill_summaries = [
        _summary("X9", GAMMA, OrderSide.BUY, 5, 1_000),
        _summary("B1", BETA, OrderSide.BUY, 100, 10_000),
        _summary("B2", ALPHA, OrderSide.BUY, 300, 10_000),
    ]

    report = _record(account)

    assert [(i.kind, i.order_id, i.symbol) for i in report.issues] == [
        ("unknown_order", "X9", "000003"),
        ("mismatch", "B1", "000002"),
    ]
    assert [line["order_id"] for line in _fills(account)] == ["B2"]


def test_modified_order_links_by_original(account) -> None:
    """정정 주문은 원주문 번호로 우리 주문에 잇고, 정정 전후 합이 주문 수량을 넘으면 알린다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    broker = account["broker"]
    broker.fill_summaries = [
        _summary("B2", ALPHA, OrderSide.BUY, 100, 10_000),
        _summary("M7", ALPHA, OrderSide.BUY, 200, 10_010, original_order_id="B2"),
    ]

    report = _record(account)

    original, modified = _fills(account)
    assert modified["client_order_id"] == original["client_order_id"] == "20261224-daily-002"
    assert modified["order_id"] == "M7" and modified["original_order_id"] == "B2"
    assert report.issues == ()
    broker.fill_summaries = [
        _summary("B2", ALPHA, OrderSide.BUY, 100, 10_000),
        _summary("M7", ALPHA, OrderSide.BUY, 250, 10_010, original_order_id="B2"),
    ]
    report = _record(account)
    assert [i.kind for i in report.issues] == ["overfilled"]
    broker.fill_summaries = [_summary("M7", ALPHA, OrderSide.BUY, 240, 10_010, original_order_id="B2")]
    assert [i.kind for i in _record(account).issues] == ["decreased"]


def test_query_failure_writes_nothing(account) -> None:
    """조회가 실패하면 BrokerError이고 아무것도 적지 않는다. 실전 계좌는 읽지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    from roboframework.broker import BrokerError

    before = account["journal"].records()
    account["broker"].fail_fills = True
    with pytest.raises(BrokerError):
        _record(account)
    assert account["journal"].records() == before
    account["broker"].fail_fills = False
    account["broker"].account_mode = AccountMode.LIVE
    with pytest.raises(ValueError, match="live"):
        _record(account)


def test_journal_with_fills_still_runs_and_syncs(account) -> None:
    """fill 줄이 든 기록도 회차와 상태가 그대로 읽고, 옛 기록(fill 없음)도 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """
    view_before = account["journal"].view()
    account["broker"].fill_summaries = [_summary("B1", BETA, OrderSide.SELL, 100, 10_000)]
    _record(account)

    view_after = account["journal"].view()
    assert view_after.known == view_before.known and view_after.runs == view_before.runs
    assert view_after.ordered_today(TRADE_DAY) == view_before.ordered_today(TRADE_DAY)
    account["broker"].fill_all()
    assert account["again"](DAY2).status is RunStatus.DONE


def test_fills_command_and_exit_codes(account, capsys: pytest.CaptureFixture[str]) -> None:
    """fills 명령: 적은 줄과 문제를 출력하고, 문제가 있으면 1, 날짜가 틀리면 2, 조회 실패는 1이다.

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    broker = account["broker"]
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(account["paths"].folder)}

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, clock=lambda: DAY2, broker_factory=lambda p, m: broker)

    broker.fill_summaries = [_summary("B1", BETA, OrderSide.SELL, 100, 10_000)]
    assert run("fills", "--date", "2026-12-24") == 0
    out = capsys.readouterr().out
    assert "fill 20261224-daily-001 (B1) sell 000002: +100 to 100 at 10000, estimated cost" in out
    assert "1 written, 0 unchanged, 0 issues" in out
    broker.fill_summaries.append(_summary("X9", GAMMA, OrderSide.BUY, 5, 1_000))
    assert run("fills", "--date", "2026-12-24") == 1
    assert "issue unknown_order X9 000003" in capsys.readouterr().err
    assert run("fills", "--date", "24-12-2026") == 2
    broker.fail_fills = True
    assert run("fills") == 1
    lines = (account["paths"].folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    assert sum(json.loads(line)["type"] == "fill" for line in lines) == 1


def test_same_order_number_on_another_day(account) -> None:
    """증권사가 다음 날 같은 주문 번호를 다시 쓰면 다른 주문으로 보고 새로 적는다(날짜와 번호가 열쇠).

    @doc: knowledge/semantic/design/EngineTrading.md#99-체결-내역
    """
    broker = account["broker"]
    broker.fill_summaries = [_summary("B1", BETA, OrderSide.SELL, 100, 10_000)]
    _record(account)
    broker.fill_all()
    broker.placed = []  # 다음 날 주문 번호가 B1부터 다시 매겨진다.
    next_day = date(2026, 12, 28)
    assert account["run_on"](datetime(2026, 12, 28, 0, 0, tzinfo=UTC), "0.1").status is RunStatus.DONE
    broker.fill_summaries = [_summary("B1", ALPHA, OrderSide.SELL, 100, 10_000)]

    report = record_fills(account["journal"], broker, day=next_day, cost_model=COSTS, at=DAY2)

    assert report.issues == () and report.unchanged == 0
    [written] = report.written
    assert written["day"] == "2026-12-28" and written["order_id"] == "B1"
    assert written["client_order_id"] == "20261228-daily-001" and written["added_quantity"] == "100"
    broker.fill_summaries = [_summary("B1", ALPHA, OrderSide.SELL, 50, 10_000)]
    smaller = record_fills(account["journal"], broker, day=next_day, cost_model=COSTS, at=DAY2)
    assert [issue.kind for issue in smaller.issues] == ["decreased"]
    broker.fill_summaries = [_summary("B1", BETA, OrderSide.SELL, 100, 10_000)]
    again = record_fills(account["journal"], broker, day=TRADE_DAY, cost_model=COSTS, at=DAY2)
    assert again.issues == () and again.unchanged == 1 and again.written == ()


def test_paper_pilot_requires_the_complete_broker_order_inventory(account, monkeypatch):
    """모의 검증의 증거를 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    broker = account["broker"]
    monkeypatch.setattr(broker, "get_day_orders", lambda day: ())
    ordinary = _record(account)
    assert ordinary.issues == ()
    pilot = record_fills(account["journal"], broker, day=TRADE_DAY, cost_model=COSTS, at=DAY2, paper_pilot=True)
    assert {(issue.kind, issue.order_id) for issue in pilot.issues} == {("missing_order", "B1"), ("missing_order", "B2")}
