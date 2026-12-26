"""주문 기록의 단위 테스트.

@doc: knowledge/semantic/design/EngineTrading.md#3-주문-기록
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker import (
    AccountMode,
    AccountSnapshot,
    CashBalance,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
)
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.trading import JournalError, JournalLockedError, OrderJournal
from roboframework.trading.records import (
    decode_instrument,
    decode_snapshot,
    encode_instrument,
    encode_request,
    encode_snapshot,
)

AT = datetime(2026, 12, 24, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)


def _request(cid: str, quantity: int = 5, side: OrderSide = OrderSide.BUY) -> OrderRequest:
    return OrderRequest(
        instrument=ALPHA,
        side=side,
        quantity=Decimal(quantity),
        order_type=OrderType.MARKET,
        client_order_id=cid,
    )


def _snapshot(positions: dict, open_orders: tuple[Order, ...] = ()) -> AccountSnapshot:
    return AccountSnapshot(
        mode=AccountMode.PAPER,
        balances=[CashBalance(currency=Currency.KRW, cash=Decimal(100), available=Decimal(90))],
        positions=[Position(instrument=i, quantity=q, average_price=Decimal("1.5")) for i, q in positions.items()],
        open_orders=open_orders,
        taken_at=AT,
    )


def test_records_round_trip() -> None:
    """종목과 계좌 조회는 줄로 바꿨다 되돌리면 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
    """
    future = Instrument(
        market=Market.KR,
        symbol="101W3000",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2027, 3, 11),
        multiplier=Decimal(250_000),
    )
    order = Order(
        order_id="B1",
        request=_request("c1"),
        status=OrderStatus.PARTIALLY_FILLED,
        filled_quantity=Decimal(2),
        submitted_at=AT,
    )
    snapshot = _snapshot({ALPHA: Decimal(3)}, (order,))

    assert decode_instrument(json.loads(json.dumps(encode_instrument(future)))) == future
    assert encode_instrument(ALPHA) == {"market": "KR", "symbol": "000001", "asset_class": "stock"}
    assert decode_snapshot(json.loads(json.dumps(encode_snapshot(snapshot)))) == snapshot


def test_view_builds_known_account_and_amounts(tmp_path: Path) -> None:
    """마지막 조회의 보유, 그 뒤의 주문, 기준 평가액, 하루 시작 평가액, 오늘 주문을 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """
    journal = OrderJournal(tmp_path / "j")
    open_order = Order(
        order_id="B0",
        request=_request("old", 4, OrderSide.SELL),
        status=OrderStatus.PARTIALLY_FILLED,
        filled_quantity=Decimal(1),
        submitted_at=AT,
    )
    journal.append("adopted", at=AT, snapshot=encode_snapshot(_snapshot({BETA: Decimal(9)})),
                   baseline_equity="1000", note="")
    journal.append("transfer", at=AT, amount="200", note="deposit")
    journal.append("transfer", at=AT, amount="-50", note="")
    journal.append("run_started", at=AT, run="2026-12-24-daily", day="2026-12-24")
    journal.append("snapshot", at=AT, run="2026-12-24-daily", phase="before",
                   snapshot=encode_snapshot(_snapshot({ALPHA: Decimal(10)}, (open_order,))))
    journal.append("account_state", at=AT, run="2026-12-24-daily", state={"day_start_equity": "990", "equity": "980"})
    journal.append("submitting", at=AT, run="2026-12-24-daily", request=encode_request(_request("c1")), value="50000")
    journal.append("place_failed", at=AT, run="2026-12-24-daily", client_order_id="c1", error="x")
    journal.append("submitting", at=AT, run="2026-12-24-daily", request=encode_request(_request("c2", 2)), value="20000")
    journal.append("run_finished", at=AT, run="2026-12-24-daily", status="place_failed", placed=0)

    view = journal.view()

    assert view.adopted
    assert view.runs == {"2026-12-24-daily": "place_failed"}
    assert view.unfinished == ()
    assert view.baseline_equity == Decimal(1150)
    assert view.day_start_equity(date(2026, 12, 24)) == Decimal(990)
    assert view.day_start_equity(date(2026, 12, 25)) is None
    assert [view.loss_base(date(2026, 12, day)) for day in (23, 24, 25, 31)] == [1150, 990, 980, 980]
    assert view.ordered_today(date(2026, 12, 24)) == (Decimal(70000), 2)
    assert view.ordered_today(date(2026, 12, 23)) == (Decimal(0), 0)
    assert view.known.positions == {ALPHA: Decimal(10)}
    assert [(p.client_order_id, p.quantity) for p in view.known.pending] == [
        ("old", Decimal(3)),
        ("c1", Decimal(5)),
        ("c2", Decimal(2)),
    ]
    assert view.known.client_order_ids == {"old", "c1", "c2"}


def test_adoption_settles_unfinished_runs(tmp_path: Path) -> None:
    """받아들이기 앞의 끝나지 않은 회차는 문제 삼지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#43-계좌-받아들이기
    """
    journal = OrderJournal(tmp_path)
    journal.append("run_started", at=AT, run="r1", day="2026-12-23")
    assert journal.view().unfinished == ("r1",)
    journal.append("adopted", at=AT, snapshot=encode_snapshot(_snapshot({})), baseline_equity="1", note="")
    journal.append("run_started", at=AT, run="r2", day="2026-12-24")

    assert journal.view().unfinished == ("r2",)


@pytest.mark.parametrize(
    "text",
    [
        "{not json}\n",
        '{"at": "x"}\n',
        '{"type": "mystery", "at": "x"}\n',
        '{"type": "transfer", "at": "x", "amount": "abc"}\n',
        '{"type": "placed", "at": "x"}\n',
        '{"type": "transfer", "at": "x", "amount": "1"}',
    ],
)
def test_broken_journal(tmp_path: Path, text: str) -> None:
    """JSON이 아니거나, 종류가 없거나 모르거나, 값이 틀리거나, 끊긴 줄은 JournalError다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """
    journal = OrderJournal(tmp_path)
    journal.path.write_text(text, encoding="utf-8")

    with pytest.raises(JournalError):
        journal.view()


def test_lock_is_exclusive(tmp_path: Path) -> None:
    """잠금은 하나만 잡힌다. 풀면 다시 잡힌다.

    @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
    """
    journal = OrderJournal(tmp_path / "j")
    other = OrderJournal(tmp_path / "j")

    with journal.lock():
        with pytest.raises(JournalLockedError):
            with other.lock():
                pass
    with other.lock():
        pass


def test_append_requires_aware_time_and_paths(tmp_path: Path) -> None:
    """시각은 시간대가 있어야 하고, 폴더는 절대 경로여야 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
    """
    journal = OrderJournal(tmp_path)
    with pytest.raises(ValueError):
        journal.append("transfer", at=datetime(2026, 12, 24), amount="1")
    with pytest.raises(ValueError):
        OrderJournal(Path("relative"))
    with pytest.raises(TypeError):
        OrderJournal(str(tmp_path))  # type: ignore[arg-type]
    assert OrderJournal.from_env({"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}).path == tmp_path / "journal.jsonl"
    with pytest.raises(ValueError):
        OrderJournal.from_env({})
    assert journal.records() == []


def test_last_run_and_error(tmp_path: Path) -> None:
    """마지막 회차와 그 회차의 마지막 오류를 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """
    journal = OrderJournal(tmp_path)
    assert journal.view().last_run is None
    journal.append("run_started", at=AT, run="r1", day="2026-12-23")
    journal.append("error", at=AT, run="r1", error="old")
    journal.append("run_finished", at=AT, run="r1", status="broker_error", placed=0)
    journal.append("run_started", at=AT, run="r2", day="2026-12-24")
    journal.append("error", at=AT, run="r2", error="first")
    journal.append("error", at=AT, run="r2", error="second")

    view = journal.view()

    assert view.last_run == "r2"
    assert view.last_error == "second"


@pytest.mark.parametrize("state", [
    {"day_start_equity": "990"}, {"day_start_equity": "990", "equity": "NaN"},
    {"day_start_equity": "990", "equity": "-1"}, {"day_start_equity": "Infinity", "equity": "990"},
])
def test_broken_equity_is_a_broken_line(tmp_path: Path, state: dict[str, str]) -> None:
    """하루 손실의 기준이 될 평가액이 깨졌으면 짐작하지 않고 망가진 줄로 본다.

    @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
    """
    journal = OrderJournal(tmp_path / "j")
    journal.append("run_started", at=AT, run="r", day="2026-12-24")
    journal.append("account_state", at=AT, run="r", state=state)
    with pytest.raises(JournalError):
        journal.view()
