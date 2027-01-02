"""텔레그램 `/transfer` 대기열, 명령 해석, 저녁 소액 차액 자동 보정 시험.

@doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
"""

import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance, Order, OrderRequest, OrderSide, OrderStatus, OrderType
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.notify.telegram import CommandName, _COMMANDS
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_service import BotLoop
from roboframework.services.transfer_requests import (
    finish_transfer_request,
    take_transfer_requests,
    write_transfer_request,
)
from roboframework.trading.cash_check import AUTO_ADJUST_PREFIX, reconcile_small_cash_diff
from roboframework.trading.journal import OrderJournal
from roboframework.trading.records import encode_snapshot

AT = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)


def _snapshot(cash: int, *, mode: AccountMode = AccountMode.LIVE, open_orders: list[Order] | None = None, taken_at: datetime = AT) -> AccountSnapshot:
    return AccountSnapshot(
        mode=mode,
        balances=[CashBalance(currency=Currency.KRW, cash=Decimal(cash), available=Decimal(cash))],
        positions=[],
        open_orders=open_orders or [],
        taken_at=taken_at,
    )


def _journal(tmp_path: Path, cash: int, *, mode: AccountMode = AccountMode.LIVE) -> OrderJournal:
    journal = OrderJournal(tmp_path / "journal")
    journal.append("adopted", at=AT, snapshot=encode_snapshot(_snapshot(cash, mode=mode)), baseline_equity=str(cash), note="init")
    return journal


def test_transfer_command_registered_and_queues_request(tmp_path: Path) -> None:
    """`/transfer` 명령이 등록되어 있고 요청을 `transfer_requests/`에 쌓는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    assert _COMMANDS["transfer"] is CommandName.TRANSFER
    folder = TelegramFolder(tmp_path / "tg")
    service = BotLoop(None, folder, None, threading.Event(), clock=lambda: AT)  # type: ignore[arg-type]
    reply = service.answer_transfer(("+1,000,000", "월급", "입금"), sent_at=AT)
    assert "입금 +1,000,000원" in reply and "월급 입금" in reply

    items = take_transfer_requests(folder.folder)
    assert len(items) == 1
    taking_path, req, problem = items[0]
    assert problem is None and req is not None
    assert req.amount == Decimal(1_000_000) and req.note == "월급 입금"
    finish_transfer_request(taking_path)
    assert take_transfer_requests(folder.folder) == []


def test_transfer_rejects_bad_inputs_and_handles_multiple_requests(tmp_path: Path) -> None:
    """잘못된 입력은 거부하고 연속된 여러 요청을 모두 보존한다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    folder = TelegramFolder(tmp_path / "tg")
    service = BotLoop(None, folder, None, threading.Event(), clock=lambda: AT)  # type: ignore[arg-type]
    assert "사용법" in service.answer_transfer(())
    assert "0이 아닌" in service.answer_transfer(("0",))
    assert "0이 아닌" in service.answer_transfer(("100만",))
    assert "[자동보정]" in service.answer_transfer(("+1000", "[자동보정]", "위조"))

    write_transfer_request(folder.folder, amount=Decimal(100_000), note="first", requested_at=AT)
    write_transfer_request(folder.folder, amount=Decimal(-50_000), note="second", requested_at=AT)
    items = take_transfer_requests(folder.folder)
    assert {req.note for _, req, _ in items if req is not None} == {"first", "second"}


def test_evening_small_cash_diff_auto_adjusts_and_large_diff_only_warns(tmp_path: Path) -> None:
    """저녁 조회에서 5% 이하 차액은 `[자동보정]` transfer 줄로 맞추고, 5% 초과는 경고만 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    journal = _journal(tmp_path, 5_000_000)
    # 5,000,000 기준 5% = 250,000원. 120,000원 적음 -> 자동 보정.
    _, notice = reconcile_small_cash_diff(journal, _snapshot(4_880_000), at=AT, account=AccountMode.LIVE)
    assert notice is not None and AUTO_ADJUST_PREFIX in notice and "-120,000원" in notice
    transfers = [r for r in journal.records() if r["type"] == "transfer"]
    assert len(transfers) == 1 and transfers[0]["amount"] == "-120000"
    assert AUTO_ADJUST_PREFIX in transfers[0]["note"]

    # 다시 같은 잔고로 부르면(이후 시각) 차액 0이라 중복 기록되지 않는다.
    later = AT + timedelta(minutes=1)
    _, repeat = reconcile_small_cash_diff(journal, _snapshot(4_880_000, taken_at=later), at=later, account=AccountMode.LIVE)
    assert repeat is None and len([r for r in journal.records() if r["type"] == "transfer"]) == 1

    # 5% 초과(1,000,000원 차이) -> 자동 보정하지 않고 경고만 낸다.
    _, warn = reconcile_small_cash_diff(journal, _snapshot(3_880_000, taken_at=later), at=later, account=AccountMode.LIVE)
    assert warn is not None and "현금 경고" in warn
    assert len([r for r in journal.records() if r["type"] == "transfer"]) == 1


def test_evening_auto_adjust_skips_open_orders_and_wrong_account(tmp_path: Path) -> None:
    """미체결 주문이 있거나 다른 계좌 응답이면 자동 보정을 건너뛴다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    journal = _journal(tmp_path, 5_000_000, mode=AccountMode.LIVE)
    open_order = Order(
        order_id="O1",
        request=OrderRequest(
            instrument=ALPHA,
            side=OrderSide.BUY,
            quantity=Decimal(1),
            order_type=OrderType.MARKET,
            client_order_id="20270101-daily-001",
        ),
        status=OrderStatus.PENDING,
        filled_quantity=Decimal(0),
        submitted_at=AT,
    )
    _, notice_open = reconcile_small_cash_diff(
        journal, _snapshot(4_900_000, open_orders=[open_order]), at=AT, account=AccountMode.LIVE
    )
    assert notice_open is None
    _, notice_wrong = reconcile_small_cash_diff(
        journal, _snapshot(4_900_000, mode=AccountMode.PAPER), at=AT, account=AccountMode.LIVE
    )
    assert notice_wrong is None
    assert [r for r in journal.records() if r["type"] == "transfer"] == []
    # 스냅샷 시각 이후에 들어온 입금은 오래된 잔고로 지워 버리지 않는다.
    journal.append("transfer", at=AT, amount="200000", note="동시 입금")
    concurrent_chk, notice_concurrent = reconcile_small_cash_diff(
        journal, _snapshot(5_000_000), at=AT, account=AccountMode.LIVE
    )
    assert notice_concurrent is None and concurrent_chk.problem == "concurrent transfer after snapshot"
    assert len([r for r in journal.records() if r["type"] == "transfer"]) == 1
