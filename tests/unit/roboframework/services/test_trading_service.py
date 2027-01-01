"""매매 서비스(와 목표 서비스를 함께 돌린 하루)의 단위 테스트. 시계와 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import hashlib
import itertools
import json
import re
import threading
import time as time_module
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.allocation import KisCostModel
from roboframework.broker import OrderRequest, OrderSide, OrderStatus, OrderType
from roboframework.market import AssetClass, Instrument, Market
from roboframework.risk import AccountState, RiskLimits, review_orders
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.order_preview import (
    list_summary_message,
    order_list_messages,
    read_preview,
    summary_message,
)
from roboframework.services.targets import TargetsLoop, TargetsServiceSettings, result_path
from roboframework.services.telegram_folder import AutoRequest, StoredAnswer, TelegramFolder
from roboframework.services.trading import (
    TradingDays,
    TradingDayState,
    TradingLoop,
    TradingServiceSettings,
)
from roboframework.trading.preview import preview_record
from roboframework.trading.results import result_record
from roboframework.trading.runner import RunStatus
from roboframework.trading.split import is_unsplittable, split_sells

KST = Market.KR.timezone
DAY = date(2027, 1, 4)  # 월요일
HOLIDAY = date(2027, 1, 5)


def preview_of(day: date) -> dict:
    """주문 명령의 --preview-out을 흉내 낸 미리 보기(매수 하나).

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    return {
        "format": "roboframework.order-preview",
        "format_version": 1,
        "day": day.isoformat(),
        "price_day": (day - timedelta(days=3)).isoformat(),
        "attempt": 33,
        "equity": "10000000",
        "cash_before": "10000000",
        "cash_after": "7840000",
        "target_cash": "0.1",
        "orders": [
            {"symbol": "005930", "side": "buy", "quantity": "3", "price": "72000", "amount": "216000",
             "held_before": "0", "target_weight": "0.0216", "approved": True, "reasons": []},
        ],
        "unfilled": [],
        "issues": [],
    }


# 매매 고리의 다음 tick(CHECK_INTERVAL). 목록 단계를 마친 tick에서는 주문하지 않는다(13.5.2).
NEXT_TICK = timedelta(seconds=30)


def kst(day: date, hour: int, minute: int = 0) -> datetime:
    """한국 시각.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    return datetime.combine(day, time(hour, minute), KST)


class FakeCommands:
    """부른 명령을 적고 정해 둔 결과를 준다. 목표와 주문 명령이 쓰는 파일도 흉내 낸다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, settings: TradingServiceSettings, clock: Callable[[], datetime]) -> None:
        self.settings = settings
        self.clock = clock
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.targets_code = 0
        self.targets_reason = "stale"
        self.dry_run = CommandResult(0, "order c1 buy 005930 3: approved\n", "")
        self.writes_preview = True
        self.preview_fields: dict[str, object] = {}
        self.order_code = 0
        self.writes_result = True
        # 주문 회차가 결과 파일에 적을 낸 주문.
        self.orders = [{"symbol": "005930", "side": "buy", "quantity": "3", "status": "filled"}]
        # 장 마감 뒤의 체결 적기와 올리기가 차례로 낼 결과. 마지막 것을 되풀이한다.
        self.fills = [CommandResult(0, "fills of the day: 1 written, 0 unchanged, 0 issues\n", "")]
        self.syncs = [CommandResult(0, "trading_runs: added 1, already there 0\n", "")]
        self.holdings = CommandResult(0, "", "")
        self.sync_error: Exception | None = None
        # 회원 로그인 확인(13.9)의 결과.
        self.session = CommandResult(0, '{"status": "ok"}', "")

    def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        self.calls.append((module, tuple(args)))
        assert timeout > 0
        if args[0] == "targets":
            assert interruptible
            day = args[args.index("--date") + 1]
            if self.targets_code == 0:
                (self.settings.targets_dir / f"{day}.json").write_text("{}")
                return CommandResult(0, "{}", "")
            reason = {"targets": None, "reason": self.targets_reason, "message": "prices are old"}
            return CommandResult(self.targets_code, json.dumps(reason), "error: prices are old\n")
        if args[0] == "check-session":
            assert interruptible and list(args) == ["check-session", "--json"]
            return self.session
        if args[0] == "paper-holdings":
            assert interruptible and self.settings.paper_holdings_file is not None
            assert tuple(args) == ("paper-holdings", "--output", str(self.settings.paper_holdings_file))
            return self.holdings
        if args[0] in ("fills", "sync"):
            assert interruptible
            if args[0] == "sync" and self.sync_error is not None:
                raise self.sync_error
            queue = self.fills if args[0] == "fills" else self.syncs
            return queue.pop(0) if len(queue) > 1 else queue[0]
        if "--dry-run" in args:
            out = Path(args[args.index("--preview-out") + 1])
            day = date.fromisoformat(out.stem[:10])  # <날짜>-<request_id>.json
            if self.writes_preview and self.dry_run.code in (0, 3):
                out.write_text(json.dumps(preview_of(day) | self.preview_fields))
            return self.dry_run
        assert not interruptible
        if self.writes_result:
            record = {
                "at": self.clock().isoformat(),
                "run_id": f"{self.clock().date()}-daily",
                "dry_run": False,
                "status": "auto_off" if self.order_code == 4 else "done",
                "exit_code": self.order_code,
                "message": None,
                "orders": self.orders,
                "decisions": [
                    {"symbol": "000660", "side": "buy", "quantity": "1", "approved": False, "reasons": ["max_order_value"]}
                ],
                "issues": [],
            }
            (self.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
        return CommandResult(self.order_code, "", "" if self.writes_result else "stopped: BrokerError: down\n")

    def names(self) -> list[str]:
        return ["dry-run" if "--dry-run" in args else args[0] for _, args in self.calls]


class World:
    """임시 폴더, 가짜 시계와 명령으로 만든 목표 서비스와 매매 서비스 한 쌍. 둘은 목표 폴더로만 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(
        self,
        tmp_path: Path,
        *,
        approval_days: int = 3,
        holidays: object = None,
        mode: str | None = "paper",
        alias: str | None = None,
        paper_holdings_file: Path | None = None,
    ) -> None:
        folders = {}
        for name in ("trading", "data", "journal", "targets", "telegram"):
            (tmp_path / name).mkdir()
            folders[name] = tmp_path / name
        if mode is not None:
            adopted = {"type": "adopted", "snapshot": {"mode": mode}, "baseline_equity": "10000000"}
            lines = [{"type": "run_started", "at": "2026-12-01T00:00:00+00:00", "run": "r0", "day": "2026-12-01"}, adopted]
            (folders["trading"] / "journal.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        (tmp_path / "research.json").write_text("{}")
        (tmp_path / "risk.toml").write_text("")
        holiday_file = tmp_path / "holidays.json"
        holiday_file.write_text(json.dumps(holidays or {"2027": [HOLIDAY.isoformat()]}))
        self.targets_settings = TargetsServiceSettings(
            data_dir=folders["data"],
            journal_dir=folders["journal"],
            research_settings=tmp_path / "research.json",
            targets_dir=folders["targets"],
            holidays_file=holiday_file,
        )
        self.settings = TradingServiceSettings(
            trading_dir=folders["trading"],
            targets_dir=folders["targets"],
            risk_settings=tmp_path / "risk.toml",
            telegram_dir=folders["telegram"],
            holidays_file=holiday_file,
            approval_days=approval_days,
            sync_alias=alias,
            paper_holdings_file=paper_holdings_file,
        )
        self.now = kst(DAY, 7)
        self.commands = FakeCommands(self.settings, lambda: self.now)
        self.stop = threading.Event()
        # 아침 확인은 스레드 대신 그 자리에서 돌려 차례를 정해 둔다.
        self.loop = TradingLoop(
            self.settings,
            self.commands,
            self.stop,
            clock=lambda: self.now,
            background=lambda work: work(),
        )
        self.targets = TargetsLoop(self.targets_settings, self.commands, self.stop, clock=lambda: self.now)
        self.folder = TelegramFolder(self.settings.telegram_dir)
        self.days = TradingDays(self.settings.trading_dir)

    def at(self, moment: datetime) -> None:
        """두 서비스가 함께 켜져 있을 때의 한 번."""
        self.now = moment
        self.targets.tick()
        self.loop.tick()

    def trading_at(self, moment: datetime) -> None:
        """매매 서비스만 켜져 있을 때의 한 번."""
        self.now = moment
        self.loop.tick()

    def targets_at(self, moment: datetime) -> None:
        """목표 서비스만 켜져 있을 때의 한 번."""
        self.now = moment
        self.targets.tick()

    def outbox(self) -> list[dict]:
        return [item.content for item in self.folder.outbox()]

    def texts(self) -> list[str]:
        """보낼 함의 글. 아침 목록(order_list)은 빼고 본다(그것은 lists()가 본다)."""
        return [item["text"] for item in self.outbox() if item["kind"] != "order_list"]

    def lists(self) -> list[dict]:
        return [item for item in self.outbox() if item["kind"] == "order_list"]

    def answer(self, decision: str, *, expired: bool = False, day: date = DAY) -> None:
        self.folder.write_answer(
            StoredAnswer(
                request_id=f"trade-{day}", decision=decision, expired=expired, answered_at=self.now
            )
        )


def test_approved_day_makes_targets_asks_and_orders(tmp_path: Path) -> None:
    """07:30 목표, 08:00 확인 요청(미리 보기 판정 포함, 만료 09:00), 승인 뒤 09:01 주문과 결과 알림.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 29))
    assert world.commands.calls == []

    world.at(kst(DAY, 7, 30))
    assert world.commands.names() == ["targets"]
    args = world.commands.calls[0][1]
    assert args[args.index("--date") + 1] == "2027-01-04"
    assert args[args.index("--targets-dir") + 1] == str(world.settings.targets_dir)

    world.at(kst(DAY, 8))
    listing, confirmation = world.outbox()
    assert listing == {"kind": "text", "text": "[모의매매] 2027-01-04 주문 목록 (매도 0, 매수 1)\n매수\n- 005930 매수 3주 216,000원"}
    assert confirmation["kind"] == "confirmation"
    assert confirmation["request_id"] == "trade-2027-01-04"
    assert confirmation["expires_at"] == kst(DAY, 9).isoformat()
    assert "승인 1/3번째 날" in confirmation["text"]
    assert "목표: 1층 예측과 고정 규칙으로 정했다." in confirmation["text"]
    preview_file = world.settings.trading_dir / "service" / "previews" / "2027-01-04-trade-2027-01-04.json"
    assert world.commands.calls[1] == (
        "roboframework.trading",
        ("run", "--targets", str(world.settings.trading_dir / "service" / "targets" / "2027-01-04.json"), "--dry-run", "--preview-out", str(preview_file)),
    )

    world.answer("approved")
    world.at(kst(DAY, 9))
    assert world.commands.names() == ["targets", "dry-run"]
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "dry-run", "run"]
    result = world.texts()[-1]
    assert "주문 결과: done (종료 코드 0)" in result
    assert "주문 005930 buy 3: filled" in result
    assert "거부 000660 buy 1: max_order_value" in result
    state = world.days.read(DAY)
    assert (state.approval, state.order["status"]) == ("approved", "done")

    world.at(kst(DAY, 9, 5))
    assert len(world.commands.calls) == 3


@pytest.mark.parametrize(("approval_days", "preview_code"), [(3, 0), (0, 0), (3, 1), (0, 1)])
def test_paper_settlement_debt_warns_without_approval_list_or_order(
    tmp_path: Path, approval_days: int, preview_code: int,
) -> None:
    """미리 보기에서 모의 미수금을 확인하면 승인과 주문을 멈추고 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path, approval_days=approval_days)
    world.commands.dry_run = CommandResult(
        preview_code, f"run {DAY}-daily: done (dry run), exit code {preview_code}\nunpaid: 1000\n",
        "error: cannot write preview made-up.json: OSError\n" if preview_code else "",
    )
    for hour, minute in [(7, 30), (8, 0), (8, 5), (9, 1)]:
        world.at(kst(DAY, hour, minute))

    assert world.commands.names() == ["targets", "dry-run"]
    assert not world.lists()
    (notice,) = world.outbox()
    assert notice["kind"] == "text" and "원화 미수금 1,000원" in notice["text"]
    assert "매수·매도 주문을 내지 않았다" in notice["text"]
    assert ("주문 미리 보기가 실패했다" in notice["text"]) == bool(preview_code)
    state = world.days.read(DAY)
    assert state.approval is None and state.confirmation == {"status": "failed", "detail": "paper_unpaid"}

    world.trading_at(kst(DAY, 16))
    assert world.commands.names()[-1] == "fills"
    assert sum("미수금" in text for text in world.texts()) == 1


@pytest.mark.parametrize("which", ["alias", "dedicated", "stale", "future"])
def test_order_warning_reads_only_the_current_paper_debt_result(tmp_path: Path, which: str) -> None:
    """미리 보기 뒤 미수금이 생겼을 때 현재 회차의 결과로만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    command = world.loop._run_module

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        result = command(module, args, timeout, interruptible)
        if args[0] == "run" and "--dry-run" not in args:
            path = world.settings.trading_dir / "last_result.json"
            record = json.loads(path.read_text())
            record.update(unpaid="1000", orders=[], decisions=[])
            if which == "stale":
                record["at"] = kst(DAY, 8).isoformat()
            if which == "future":
                record["at"] = kst(DAY, 9, 2).isoformat()
            if which in {"dedicated", "future"}:
                dedicated = path.parent / "results" / f"{DAY}-daily.json"
                dedicated.parent.mkdir()
                dedicated.write_text(json.dumps(record))
            if which == "dedicated":
                path.unlink()
                return CommandResult(1, "", "last result alias write failed\n")
            path.write_text(json.dumps(record))
        return result

    world.loop._run_module = run
    world.trading_at(kst(DAY, 9, 1))
    world.trading_at(kst(DAY, 9, 5))

    assert world.commands.names() == ["targets", "dry-run", "run"]
    observed = which in {"alias", "dedicated"}
    assert sum("미수금" in text for text in world.texts()) == int(observed)
    state = world.days.read(DAY)
    assert state.order is not None and state.order["status"] == "done"
    assert state.order.get("detail") == ("paper_unpaid" if observed else None)


@pytest.mark.parametrize("stale_alias", [False, True])
def test_restart_uses_the_saved_paper_debt_and_retries_the_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stale_alias: bool,
) -> None:
    """미수 결과까지 적고 재시작한 날은 주문을 다시 부르지 않고 보낼 함에 알림을 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    started = kst(DAY, 9, 1)
    world.days.write(replace(
        world.days.read(DAY), approval="approved", order={"status": "started", "at": started.isoformat()},
    ))
    path = world.settings.trading_dir / "results" / f"{DAY}-daily.json"
    path.parent.mkdir()
    record = {
        "at": started.isoformat(), "run_id": f"{DAY}-daily", "dry_run": False, "status": "done",
        "exit_code": 0, "unpaid": "1000", "orders": [],
    }
    path.write_text(json.dumps(record))
    if stale_alias:
        alias = world.settings.trading_dir / "last_result.json"
        alias.write_text(json.dumps(record | {"at": kst(DAY, 8).isoformat(), "unpaid": "9000"}))
    post_text = world.loop._folder.post_text
    attempts = 0

    def post_once_writable(text: str, **offers: object) -> Path:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("made up outbox failure")
        return post_text(text, **offers)

    monkeypatch.setattr(world.loop._folder, "post_text", post_once_writable)
    for minute in (2, 3, 4):
        world.trading_at(kst(DAY, 9, minute))

    assert world.commands.names() == ["targets", "dry-run"]
    assert attempts == 2 and sum("원화 미수금 1,000원" in text for text in world.texts()) == 1
    state = world.days.read(DAY)
    assert state.order == {"status": "done", "exit_code": 0, "at": started.isoformat(), "detail": "paper_unpaid"}


@pytest.mark.parametrize(("decision", "expired", "why"), [("rejected", False, "거절"), ("approved", True, "만료"), (None, False, "만료")])
def test_no_approval_means_no_order(tmp_path: Path, decision: str | None, expired: bool, why: str) -> None:
    """거절, 만료 뒤의 답, 답 없음이면 주문하지 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    if decision is not None:
        world.answer(decision, expired=expired)

    world.at(kst(DAY, 9, 1))

    assert world.commands.names() == ["targets", "dry-run"]
    assert world.texts()[-1] == f"[모의매매] 2027-01-04 승인이 없어({why}) 오늘은 주문하지 않았다."
    assert world.days.read(DAY).order == {"status": "skipped", "detail": "rejected" if why == "거절" else "expired"}


def test_approvals_are_counted_from_past_days(tmp_path: Path) -> None:
    """승인한 날이 설정 수에 이르면 더 묻지 않고 바로 주문한다. 거절한 날은 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path, approval_days=2)
    world.days.write(TradingDayState(day=date(2026, 12, 28), approval="approved"))
    world.days.write(TradingDayState(day=date(2026, 12, 29), approval="rejected"))

    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert "승인 2/2번째 날" in world.outbox()[-1]["text"]

    world.days.write(TradingDayState(day=date(2026, 12, 30), approval="approved"))
    nxt = DAY + timedelta(days=2)
    world.at(kst(nxt, 7, 30))
    world.at(kst(nxt, 8))
    world.at(kst(nxt, 9, 1))
    assert world.commands.names()[-3:] == ["targets", "dry-run", "run"]
    assert world.days.read(nxt).approval_needed is False
    assert [item["request_id"] for item in world.lists()] == [f"list-{nxt}"]


def test_zero_approval_days_never_asks(tmp_path: Path) -> None:
    """승인 거래일 수가 0이면 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path, approval_days=0)
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    assert world.commands.names() == ["targets", "dry-run", "run"]
    assert not any(item["kind"] == "confirmation" for item in world.outbox())


def test_failed_targets_stop_the_day(tmp_path: Path) -> None:
    """목표가 실패하면 그날은 멈추고 까닭을 알리며 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.commands.targets_code = 3

    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)

    assert world.commands.names() == ["targets"]
    assert world.texts() == ["[모의매매] 2027-01-04 목표를 만들지 못해 오늘은 주문하지 않는다: stale: prices are old"]


def test_only_a_refused_retrained_policy_offers_the_way_back(tmp_path: Path) -> None:
    """가리키는 파일의 정책이 `no_policy`로 거부된 날의 알림에만 되돌리기의 표시가 붙는다. 글은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
    """
    for name, reason, extra in (("plain", None, {}), ("retrained", "no_policy", {"offer": "rollback"})):
        (tmp_path / name).mkdir()
        world = World(tmp_path / name)
        result = {"day": DAY.isoformat(), "status": "failed", "detail": "no_policy: x"} | ({"reason": reason} if reason else {})
        path = world.settings.targets_dir / "service" / f"{DAY}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result), encoding="utf-8")
        world.at(kst(DAY, 7, 30))
        assert world.outbox() == [{
            "kind": "text", "text": "[모의매매] 2027-01-04 목표를 만들지 못해 오늘은 주문하지 않는다: no_policy: x", **extra}]


def test_failed_dry_run_sends_no_confirmation(tmp_path: Path) -> None:
    """미리 보기가 실패하면 확인 요청을 보내지 않고 그날 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.commands.dry_run = CommandResult(1, "", "stopped: StalePricesError: old\n")

    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)

    assert world.commands.names() == ["targets", "dry-run"]
    assert world.texts() == [
        "[모의매매] 2027-01-04 주문 미리 보기가 실패해 오늘은 주문하지 않는다: 종료 코드 1, stopped: StalePricesError: old"
    ]


def _approval_world(tmp_path: Path, *, live: bool) -> World:
    tmp_path.mkdir(exist_ok=True)
    world = World(tmp_path, mode="live" if live else "paper")
    if live:
        world.loop._settings = replace(world.settings, account="live")
        world.settings.trading_dir.chmod(0o700)
        target = world.settings.targets_dir / f"{DAY}.json"
        target.write_text(json.dumps({"account": "live"}))
        result = result_path(world.settings.targets_dir, DAY)
        result.parent.mkdir()
        result.write_text(json.dumps({"day": DAY.isoformat(), "status": "done", "file": target.name, "account": "live"}))
        world.trading_at(kst(DAY, 7, 30))
    else:
        world.at(kst(DAY, 7, 30))
    return world


_PREVIEW_NEXT = "그다음 컴퓨터의 터미널에서 `python -m roboframework.trading status`를 보고"


def _preview_explanation(status: str, detail: str) -> str:
    if status == "interrupted":
        return (
            f"앞의 회차({detail})가 도중에 멈춰 끝나지 않았어요. 그때 주문이 나갔을 수 있으니 증권사 앱에서 주문과 체결을 확인하세요. "
            f"{_PREVIEW_NEXT} `adopt`로 계좌를 다시 받아들이세요."
        )
    return f"주문 기록의 {detail}. 고치거나 지우지 말고 먼저 사본을 남기세요. {_PREVIEW_NEXT} 까닭을 확인하세요."


@pytest.mark.parametrize(("status", "detail"), [
    ("interrupted", "2027-01-04-daily"), ("interrupted", "앞의 회차"),
    ("journal_error", "5번째 줄이 깨졌어요"), ("journal_error", "읽을 수 없거나 마지막 줄이 끊겼어요"),
])
def test_live_dry_run_prefers_the_safe_engine_explanation(tmp_path: Path, status: str, detail: str) -> None:
    """실전 미리 보기 실패는 안내에 안전한 설명과 다음 명령만 쓰고 그날 승인을 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = _approval_world(tmp_path, live=True)
    raw = "/fake/private/journal 12345678-01"
    note = _preview_explanation(status, detail)
    stdout = f"run None: {status} (dry run), exit code 1\nmessage: {raw}\nexplain: {note}\n"
    world.commands.dry_run = CommandResult(1, stdout, raw)
    world.trading_at(kst(DAY, 8))
    world.trading_at(kst(DAY, 9, 1))

    assert world.commands.names() == ["dry-run"]
    (alert,) = world.outbox()
    assert alert["kind"] == "text" and note in alert["text"]
    assert "/fake/private/journal" not in alert["text"] and "12345678-01" not in alert["text"]
    assert world.days.read(DAY).confirmation == {"status": "failed", "detail": note}


@pytest.mark.parametrize(("case", "expected"), [
    ("legacy", "legacy error"), ("blank", "legacy error"), ("duplicate", "legacy error"),
    ("path", "legacy error"), ("relative", "legacy error"), ("windows", "legacy error"), ("control", "legacy error"),
    ("filename", "legacy error"), ("account_as_date", "legacy error"), ("unicode_account", "legacy error"),
    ("run_suffix", "legacy error"),
    ("other_status", "legacy error"), ("paper", "종료 코드 1, legacy error"),
    ("timeout", "시간 안에 끝나지 않음"),
])
def test_an_unusable_explanation_keeps_the_existing_notice(case: str, expected: str) -> None:
    """옛 엔진의 실패, 다른 상태, 모의, 또는 잘못된 설명은 기존 오류 안내를 그대로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    from roboframework.services import trading

    note = {
        "legacy": "", "blank": "explain: \n", "duplicate": "explain: one\nexplain: two\n",
        "path": "explain: /fake/private/folder\n", "relative": "explain: fake/private/folder\n",
        "windows": "explain: C:folder\n", "control": "explain: first\vsecond\n",
        "filename": f"explain: {_preview_explanation('journal_error', 'journal.jsonl의 5번째 줄이 깨졌어요')}\n",
        "account_as_date": f"explain: {_preview_explanation('journal_error', '5번째 줄(20250101)이 깨졌어요')}\n",
        "unicode_account": f"explain: {_preview_explanation('journal_error', '１２３４５６７８번째 줄이 깨졌어요')}\n",
        "run_suffix": f"explain: {_preview_explanation('interrupted', '2027-01-04-20250101')}\n",
    }.get(case, f"explain: {_preview_explanation('journal_error', '5번째 줄이 깨졌어요')}\n")
    status = {"other_status": "broker_error", "run_suffix": "interrupted"}.get(case, "journal_error")
    result = CommandResult(None if case == "timeout" else 1, f"run None: {status} (dry run), exit code 1\n{note}", "legacy error")
    assert trading._dry_run_failure(result, is_live=case != "paper") == expected


def test_the_engine_explanation_is_masked_and_shortened() -> None:
    """계좌처럼 보이는 숫자는 가리고, 실제 회차 날짜는 남기면서 한 줄 길이를 제한한다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    from roboframework.services import trading

    number_like_account = _preview_explanation("journal_error", "20250101번째 줄이 깨졌어요")
    result = CommandResult(1, f"run None: journal_error (dry run), exit code 1\nexplain: {number_like_account}\n", "")
    found = trading._dry_run_failure(result, is_live=True)
    assert found == _preview_explanation("journal_error", "(가림)번째 줄이 깨졌어요")

    names = [f"{DAY + timedelta(days=index)}-daily" for index in range(25)]
    note = _preview_explanation("interrupted", ", ".join(names))
    result = CommandResult(1, f"run None: interrupted (dry run), exit code 1\nexplain: {note}\n", "")
    found = trading._dry_run_failure(result, is_live=True)
    assert found == _preview_explanation("interrupted", "2027-01-04-daily 외 24회차")
    assert len(found) <= 300 and "`python -m roboframework.trading status`" in found and "`adopt`" in found


@pytest.mark.parametrize("live", [False, True])
def test_an_approval_includes_the_cash_difference_once(tmp_path: Path, live: bool) -> None:
    """모의와 실전의 승인 글에 선택된 한 줄만 보이고 승인 절차는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = _approval_world(tmp_path, live=live)
    note = "현금이 기록보다 2,000,000원 많음"
    world.commands.preview_fields["cash_check"] = {"text": note, "actual": "12345678-01", "problem": None}
    world.trading_at(kst(DAY, 8))
    (approval,) = [item for item in world.outbox() if item["kind"] == "confirmation"]
    assert approval["text"].count(note) == 1 and "12345678-01" not in approval["text"]
    assert world.days.read(DAY).confirmation["request_id"] == approval["request_id"]


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("fail", [None, "notice", "confirmation", "already_too_long"])
def test_a_cash_line_at_the_size_limit_preserves_the_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live: bool, fail: str | None
) -> None:
    """경고만 길이를 넘기면 승인 요청을 먼저 적는다. 별도 알림 오류와 원래도 긴 글은 구분한다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    from roboframework.notify import live as live_notice
    from roboframework.services import order_preview

    ordinary = _approval_world(tmp_path / "ordinary", live=live)
    ordinary.trading_at(kst(DAY, 8))
    (plain,) = [item["text"] for item in ordinary.outbox() if item["kind"] == "confirmation"]
    limit = len(plain.encode("utf-16-le")) // 2 if live else len(plain)
    module, field = (live_notice, "_TEXT_LIMIT") if live else (order_preview, "MESSAGE_LIMIT")
    monkeypatch.setattr(module, field, limit - (fail == "already_too_long"))

    world = _approval_world(tmp_path / "cash", live=live)
    note = "현금이 기록보다 2,000,000원 많음"
    world.commands.preview_fields["cash_check"] = {"text": note}
    folder = world.loop._folder
    post_text = folder.post_text

    def post(text: str, **kwargs: object) -> None:
        if fail == "notice" and note in text:
            raise OSError("cannot write the notice")
        post_text(text, **kwargs)

    def refuse_confirmation(*args: object, **kwargs: object) -> None:
        raise OSError("cannot write the confirmation")

    monkeypatch.setattr(folder, "post_text", post)
    if fail == "confirmation":
        monkeypatch.setattr(folder, "post_confirmation", refuse_confirmation)
        with pytest.raises(OSError, match="cannot write the confirmation"):
            world.trading_at(kst(DAY, 8))
    else:
        world.trading_at(kst(DAY, 8))

    confirmations = [item["text"] for item in world.outbox() if item["kind"] == "confirmation"]
    notices = [item["text"] for item in world.outbox() if item["kind"] == "text" and note in item["text"]]
    assert confirmations == ([plain] if fail in (None, "notice") else [])
    assert len(notices) == (1 if fail is None else 0)


@pytest.mark.parametrize("content", [None, "not json", '{"format": "other", "format_version": 1}'])
def test_missing_or_broken_preview_sends_no_confirmation(tmp_path: Path, content: str | None) -> None:
    """미리 보기 파일이 없거나 깨졌으면 주문 목록도 확인 요청도 보내지 않고 알리며 그날 멈춘다.

    지난 회차의 파일이 남아 있어도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    previews = world.settings.trading_dir / "service" / "previews"
    previews.mkdir(parents=True)
    (previews / "2027-01-04-trade-2027-01-04.json").write_text(json.dumps(preview_of(DAY)))
    world.commands.writes_preview = False
    if content is not None:
        world.commands.dry_run = CommandResult(0, "", "")
        original = world.commands.__call__

        def writing(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
            result = original(module, args, timeout, interruptible)
            if "--dry-run" in args:
                Path(args[args.index("--preview-out") + 1]).write_text(content)
            return result

        world.loop = TradingLoop(world.settings, writing, world.stop, clock=lambda: world.now)

    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)

    assert world.commands.names() == ["targets", "dry-run"]
    assert all(item["kind"] == "text" for item in world.outbox())
    (text,) = world.texts()
    assert text.startswith("[모의매매] 2027-01-04 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: ")
    assert world.days.read(DAY).confirmation["status"] == "failed"


@pytest.mark.parametrize(("mode", "tag"), [("paper", "[모의매매]"), ("live", "[매매]")])
def test_prefix_follows_the_account_mode(tmp_path: Path, mode: str, tag: str) -> None:
    """모든 글의 머리말은 주문 기록의 adopted 줄의 계좌 종류로 정한다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path, mode=mode)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert all(text.startswith(f"{tag} 2027-01-04 ") for text in world.texts())
    assert world.outbox()[-1]["text"].startswith(f"{tag} 2027-01-04 오늘 주문을 승인할까요?")
    assert "앞서 보낸 주문 목록 메시지: 1개" in world.outbox()[-1]["text"]


@pytest.mark.parametrize("journal", [None, "broken", '{"type": "adopted", "snapshot": {"mode": "other"}}\n'])
def test_unknown_account_mode_sends_no_confirmation(tmp_path: Path, journal: str | None) -> None:
    """계좌 종류를 모르면(기록 없음, 깨짐, 모르는 값) 승인 요청을 보내지 않고 모름 머리말로 알린 뒤 그날 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path, mode=None)
    if journal is not None:
        (world.settings.trading_dir / "journal.jsonl").write_text(journal)
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)

    assert world.commands.names() == ["targets"]
    assert world.texts() == ["[매매: 계좌 종류 모름] 2027-01-04 계좌 종류를 알 수 없어 승인 요청을 보내지 않고 오늘은 주문하지 않는다."]


def test_order_uses_the_approved_copy_even_if_the_original_changes(tmp_path: Path) -> None:
    """목표를 받을 때 계좌 폴더에 권한 600의 사본을 두고, 미리 보기와 주문은 사본을 쓴다. 원본이 바뀌어도 승인한 사본으로 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    target = world.settings.targets_dir / "2027-01-04.json"
    copy = world.settings.trading_dir / "service" / "targets" / "2027-01-04.json"
    approved = target.read_bytes()
    state = world.days.read(DAY)
    assert state.targets["copy"] == str(copy)
    assert state.targets["sha256"] == hashlib.sha256(approved).hexdigest()
    assert copy.read_bytes() == approved and copy.stat().st_mode & 0o777 == 0o600

    target.write_text('{"changed": "before the preview"}')
    world.at(kst(DAY, 8))
    world.answer("approved")
    target.write_text('{"changed": "after the approval"}')
    world.at(kst(DAY, 9, 1))

    assert world.commands.names() == ["targets", "dry-run", "run"]
    for _, args in world.commands.calls[1:]:
        assert args[args.index("--targets") + 1] == str(copy)
    assert copy.read_bytes() == approved
    assert world.days.read(DAY).order["status"] == "done"


@pytest.mark.parametrize("approval_days", [3, 0])
def test_changed_copy_means_no_order(tmp_path: Path, approval_days: int) -> None:
    """사본이 받은 뒤 바뀌었거나 없어졌으면 승인했어도, 승인이 필요 없는 날에도 주문하지 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    copy = world.settings.trading_dir / "service" / "targets" / "2027-01-04.json"
    world.at(kst(DAY, 8))
    world.answer("approved")
    copy.write_text('{"changed": true}')
    world.at(kst(DAY, 9, 1))

    assert "run" not in world.commands.names()
    assert world.texts()[-1] == "[모의매매] 2027-01-04 목표 파일이 목표를 받은 뒤 바뀌어 오늘은 주문하지 않았다."
    assert world.days.read(DAY).order == {"status": "skipped", "detail": "targets changed"}


def test_changed_copy_before_the_preview_sends_no_confirmation(tmp_path: Path) -> None:
    """미리 보기를 부르기 전에 사본이 바뀌었으면 미리 보기를 부르지 않고, 부르는 동안 바뀌면 승인 요청을 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    copy = world.settings.trading_dir / "service" / "targets" / "2027-01-04.json"
    copy.write_text('{"changed": true}')
    world.at(kst(DAY, 8))

    assert "dry-run" not in world.commands.names()
    assert world.texts() == ["[모의매매] 2027-01-04 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: 목표 파일이 목표를 받은 뒤 바뀜"]

    (tmp_path / "during").mkdir()
    during = World(tmp_path / "during")
    original = during.commands.__call__

    def changing(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        result = original(module, args, timeout, interruptible)
        if "--dry-run" in args:
            Path(args[args.index("--targets") + 1]).write_text('{"changed": "during the preview"}')
        return result

    during.loop = TradingLoop(during.settings, changing, during.stop, clock=lambda: during.now)
    during.at(kst(DAY, 7, 30))
    during.at(kst(DAY, 8))
    assert all(item["kind"] == "text" for item in during.outbox())
    assert during.texts() == ["[모의매매] 2027-01-04 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: 목표 파일이 목표를 받은 뒤 바뀜"]


@pytest.mark.parametrize("approval_days", [3, 0])
def test_old_state_without_a_copy_calls_neither_preview_nor_order(tmp_path: Path, approval_days: int) -> None:
    """사본이 없는 옛 상태 파일인 날은 미리 보기도 주문도 부르지 않고 그 까닭을 알린다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    state = world.days.read(DAY)
    world.days.write(replace(state, targets={k: v for k, v in state.targets.items() if k != "copy"}))
    world.at(kst(DAY, 8))
    world.at(kst(DAY, 9, 1))

    assert world.commands.names() == ["targets"]
    if approval_days:
        assert world.texts() == ["[모의매매] 2027-01-04 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: 목표의 사본이 없는 옛 상태 파일"]
        assert world.days.read(DAY).confirmation == {"status": "failed", "detail": "목표의 사본이 없는 옛 상태 파일"}
    else:
        assert world.texts() == ["[모의매매] 2027-01-04 목표의 사본이 없는 옛 상태 파일이라 오늘은 주문하지 않았다."]
        assert world.days.read(DAY).order == {"status": "skipped", "detail": "no approved copy"}


def test_making_the_targets_again_needs_the_day_state_removed_too(tmp_path: Path) -> None:
    """매매 서비스가 목표를 받은 뒤에는 목표 폴더의 파일 둘을 치워도 받은 사본을 쓴다. 그날의 상태 파일도 치우면 새 목표를
    받는다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    original = world.settings.targets_dir / f"{DAY}.json"
    copy = world.settings.trading_dir / "service" / "targets" / f"{DAY}.json"

    def make_again(content: str) -> None:
        original.unlink()
        (world.settings.targets_dir / "service" / f"{DAY}.json").unlink()
        world.targets_at(kst(DAY, 7, 40))
        original.write_text(content)
        world.trading_at(kst(DAY, 7, 41))

    make_again('{"attempt": 33}')
    assert copy.read_text() == "{}"
    (world.settings.trading_dir / "service" / "days" / f"{DAY}.json").unlink()
    make_again('{"attempt": 34}')
    assert copy.read_text() == '{"attempt": 34}'
    world.trading_at(kst(DAY, 8))
    assert world.outbox()[-1]["request_id"] == f"trade-{DAY}"


def _remake(world: World, content: str, at: datetime) -> None:
    """사람이 그날의 파일 셋을 치우고 목표를 다시 만든다(13.7.4의 "그날 되돌리기")."""
    folder = world.settings.targets_dir
    for path in (folder / f"{DAY}.json", folder / "service" / f"{DAY}.json", world.days.path(DAY)):
        path.unlink()
    world.targets_at(at)
    (folder / f"{DAY}.json").write_text(content)
    world.trading_at(at)


def _orders(world: World) -> int:
    return world.commands.names().count("run")


def _asked_file(world: World) -> Path:
    return world.settings.trading_dir / "service" / "asked" / f"{DAY}.json"


@pytest.mark.parametrize("answer", ["approved", "rejected", None])
def test_an_approval_is_not_used_for_targets_made_again(tmp_path: Path, answer: str | None) -> None:
    """승인한 뒤 그날의 목표를 다시 만들면 앞의 답을 쓰지 않고 새 이름으로 다시 묻는다. 새 답이 있어야만 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    _remake(world, '{"attempt": 34}', kst(DAY, 8, 20))
    notice, _, confirmation = world.outbox()[-3:]
    assert notice["text"].startswith("[모의매매] 2027-01-04 오늘의 목표가 바뀌었다. 앞서 보낸 승인 요청과 거기에 한 답은 쓰지 않는다.")
    assert confirmation["request_id"] == f"trade-{DAY}-c1" and confirmation["again"] is True
    if answer is not None:
        world.folder.write_answer(StoredAnswer(
            request_id=f"trade-{DAY}-c1", decision=answer, expired=False, answered_at=world.now))
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == (1 if answer == "approved" else 0)
    assert world.days.read(DAY).approval == (answer or "expired")


def test_each_remake_asks_with_a_new_name_and_the_same_targets_do_not(tmp_path: Path) -> None:
    """또 바뀌면 또 새 이름이다. 상태 파일만 치워 목표가 그대로면 사람이 본 주문이므로 앞의 요청과 답을 그대로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    _remake(world, '{"attempt": 34}', kst(DAY, 8, 10))
    _remake(world, '{"attempt": 35}', kst(DAY, 8, 20))
    assert world.outbox()[-1]["request_id"] == f"trade-{DAY}-c2"
    world.folder.write_answer(StoredAnswer(
        request_id=f"trade-{DAY}-c2", decision="approved", expired=False, answered_at=world.now))
    world.days.path(DAY).unlink()
    world.trading_at(kst(DAY, 8, 30))
    assert world.outbox()[-1]["request_id"] == f"trade-{DAY}-c2"
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == 1


@pytest.mark.parametrize("approval_days", [3, 0])
def test_targets_made_again_too_late_are_not_ordered(tmp_path: Path, approval_days: int) -> None:
    """개장이 지나 다시 묻거나 목록을 보낼 수 없으면 그날은 주문하지 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    _remake(world, '{"attempt": 34}', kst(DAY, 9))
    for minute in (1, 2):
        world.trading_at(kst(DAY, 9, minute))
    assert _orders(world) == 0
    assert "새 목표로는 오늘 주문하지 않았다" in world.texts()[-1]
    assert world.days.read(DAY).order == {"status": "skipped", "detail": "targets_remade"}


@pytest.mark.parametrize("is_sent", [True, False])
def test_a_changed_list_day_orders_only_after_the_new_list_was_sent(tmp_path: Path, is_sent: bool) -> None:
    """목록 날(S65)에 목표가 바뀌면 새 이름의 목록을 다시 보내고, 봇이 보낸 표시가 있어야만 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.folder.write_list_sent(f"list-{DAY}", sent_at=world.now)
    _remake(world, '{"attempt": 34}', kst(DAY, 8, 20))
    assert [item["request_id"] for item in world.lists()] == [f"list-{DAY}", f"relist-{DAY}-1"]
    assert "앞서 보낸 주문 목록과 답은 쓰지 않는다" in world.texts()[-1]
    if is_sent:
        world.folder.write_list_sent(f"relist-{DAY}-1", sent_at=world.now)
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == int(is_sent)
    assert ("새 목표의 주문 목록을 보냈는지 확인하지 못함" in world.texts()[-1]) != is_sent
    assert "아침 목록을 보내지 못한" not in world.texts()[-1]


@pytest.mark.parametrize("approval_days", [3, 0])
def test_a_day_asked_by_an_older_version_goes_on(tmp_path: Path, approval_days: int) -> None:
    """보인 목표의 기록이 없는 앞 판의 날은 앞처럼 이어 간다: 다시 묻지 않고 앞의 답으로 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    _asked_file(world).unlink()
    before = len(world.outbox())
    world.answer("approved")
    world.trading_at(kst(DAY, 8, 30))
    assert len(world.outbox()) == before
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == 1


def test_an_answer_without_a_record_is_not_used_for_new_targets(tmp_path: Path) -> None:
    """앞 판이 물어 답을 받은 날에 그날의 상태를 치우고 목표를 다시 만들어도, 답이 남아 있으므로 새 이름으로 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    _asked_file(world).unlink()
    _remake(world, '{"attempt": 34}', kst(DAY, 8, 20))
    assert world.outbox()[-1]["request_id"] == f"trade-{DAY}-c1"
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == 0


def _crash_before_the_state(world: World, monkeypatch: pytest.MonkeyPatch, content: str, at: datetime) -> None:
    """새 목표를 기록에 적은 뒤 보내기 전에 죽는다."""
    with monkeypatch.context() as patch:
        def die(*args: object, **kwargs: object) -> None:
            raise KeyboardInterrupt

        patch.setattr(world.folder.__class__, "post_order_list", die)
        patch.setattr(world.folder.__class__, "post_confirmation", die)
        with pytest.raises(KeyboardInterrupt):
            _remake(world, content, at)


@pytest.mark.parametrize("trouble", ["outbox", "restart_after_open", "dry_run_fails"])
def test_a_new_list_that_was_recorded_but_not_sent_is_not_ordered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    """목록 날에 새 목표를 기록에 적은 뒤 목록을 보내지 못하면(보낼 함의 오류, 죽고 개장 뒤에 다시 뜸, 다시 뜬 뒤 시험
    회차 실패) 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.folder.write_list_sent(f"list-{DAY}", sent_at=world.now)
    if trouble == "outbox":
        with monkeypatch.context() as patch:
            def full(*args: object, **kwargs: object) -> None:
                raise OSError(28, "No space left on device")

            patch.setattr(world.folder.__class__, "post_order_list", full)
            _remake(world, '{"attempt": 34}', kst(DAY, 8, 20))
    else:
        _crash_before_the_state(world, monkeypatch, '{"attempt": 34}', kst(DAY, 8, 20))
        if trouble == "dry_run_fails":
            world.commands.dry_run = CommandResult(1, "", "stopped: down\n")
            world.trading_at(kst(DAY, 8, 40))
    for minute in (1, 2, 3):
        world.trading_at(kst(DAY, 9, minute))
    assert _orders(world) == 0
    assert "새 목표로는 오늘 주문하지 않았다" in world.texts()[-1]


@pytest.mark.parametrize("error", [PermissionError(13, "denied"), OSError(28, "No space left on device")])
@pytest.mark.parametrize("is_everything_full", [False, True])
@pytest.mark.parametrize("is_remade", [False, True])
@pytest.mark.parametrize("approval_days", [3, 0])
def test_a_record_that_cannot_be_written_does_not_kill_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, is_everything_full: bool, is_remade: bool,
    approval_days: int,
) -> None:
    """기록을 쓰지 못하면 한 번 알리고 끝낸다: 승인하는 날과 목표가 바뀐 날은 주문하지 않고, 바뀌지 않은 목록 날은 목록을
    만들지 못한 날처럼 주문한다. 상태 파일까지 쓰지 못하면 어느 날이든 주문하지 않고, 죽지도 되풀이해 알리지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    from roboframework.services.asked_targets import AskedTargets

    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    if is_remade:
        world.at(kst(DAY, 8))
        world.answer("approved")

    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(AskedTargets, "add", fail)
    if is_remade:
        _remake(world, '{"attempt": 34}', kst(DAY, 7, 45))
    if is_everything_full:
        monkeypatch.setattr(TradingDays, "write", fail)
    before = len(world.texts())
    for moment in (kst(DAY, 8, 20), kst(DAY, 8, 21), kst(DAY, 9, 1), kst(DAY, 9, 2)):
        world.trading_at(moment)
    told = world.texts()[before:]
    assert _orders(world) == int(approval_days == 0 and not is_remade and not is_everything_full)
    assert len(told) == 1 and "/service/" not in told[0], told
    why = "디스크 자리 부족" if error.errno == 28 else "PermissionError"
    if approval_days or not is_remade:
        assert why in told[0]
    # 다시 띄우면 이어 갈 수 있는 때(상태를 적지 못했고 개장 전)에만 그렇게 말한다.
    assert ("다시 띄우면 이어 간다" in told[0]) == is_everything_full
    if approval_days:
        assert "승인을 묻지 못했다" in told[0] and ("목표가 바뀌어" in told[0]) == is_remade


@pytest.mark.parametrize("back_at", [(8, 30), (9, 10), (9, 40)])
@pytest.mark.parametrize("is_remade", [False, True])
@pytest.mark.parametrize("approval_days", [3, 0])
def test_a_day_goes_on_or_is_told_once_when_the_disk_has_room_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, back_at: tuple[int, int], is_remade: bool, approval_days: int
) -> None:
    """기록, 상태, 보낼 함을 모두 쓰지 못하다가 자리가 생기면, 바뀌지 않은 날은 묻기부터 이어 가고(한 번만 묻고 한 번만
    주문한다) 이어 갈 수 없는 날은 그 까닭을 정확히 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    from roboframework.services import trading
    from roboframework.services.asked_targets import AskedTargets

    world = World(tmp_path, approval_days=approval_days)
    world.at(kst(DAY, 7, 30))
    if is_remade:
        world.at(kst(DAY, 8))
        world.answer("approved")
        _remake(world, '{"attempt": 34}', kst(DAY, 7, 45))
    before = len(world.outbox())

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(AskedTargets, "add", full)
        patch.setattr(TradingDays, "write", full)
        for name in ("post_text", "post_confirmation", "post_order_list"):
            patch.setattr(world.folder.__class__, name, full)
        patch.setattr(trading, "is_writable", lambda folder: False)
        for minute in (10, 11, 12):
            world.trading_at(kst(DAY, 8, minute))
        assert sum("--dry-run" in str(call) for call in world.commands.calls) <= 1 + is_remade
    assert len(world.outbox()) == before
    world.trading_at(kst(DAY, *back_at))
    can_ask = back_at < (9, 0) and not is_remade
    new = world.outbox()[before:]
    if can_ask:
        assert not any("주문하지 않는다" in str(item.get("text")) for item in new)
        if approval_days:
            world.answer("approved")
    else:
        told = [str(item.get("text")) for item in new if "디스크 자리 부족" in str(item.get("text"))]
        can_order = not approval_days and not is_remade and back_at < (9, 30)
        assert len(told) == int(not can_order), new
    for moment in (kst(DAY, 9, 45) if back_at > (9, 30) else kst(DAY, 9, 12), kst(DAY, 9, 46)):
        world.trading_at(moment)
    ordered = can_ask or (not approval_days and not is_remade and back_at < (9, 30))
    assert _orders(world) == int(ordered)
    asked = [item for item in world.outbox()[before:] if item.get("request_id")]
    assert len(asked) == int(can_ask)
    assert sum("디스크 자리 부족" in str(item.get("text")) for item in world.outbox()[before:]) == int(not ordered)
    assert not any("늦게 켜져" in text for text in world.texts())


def test_an_unreadable_record_means_no_order(tmp_path: Path) -> None:
    """보인 목표의 기록을 읽지 못하면 무엇을 보였는지 모르므로 묻지도 주문하지도 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    for broken in ("{", "[]", '{"day": "2027-01-04", "requests": []}'):
        _asked_file(world).write_text(broken)
        world.days.path(DAY).unlink()
        world.trading_at(kst(DAY, 8, 30))
        assert "기록을 읽지 못해 오늘은 주문하지 않는다" in world.texts()[-1]
    world.trading_at(kst(DAY, 9, 1))
    assert _orders(world) == 0


def test_confirmation_compares_with_the_previous_run(tmp_path: Path) -> None:
    """주문 기록에 전날 회차가 있으면 확인 요청의 요약에 전날 대비 평가금액과 새로 사는 종목을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    journal = world.settings.trading_dir / "journal.jsonl"
    state = {"type": "account_state", "at": "2026-12-31T00:01:00+00:00", "run": "r1", "state": {"equity": "9500000"}}
    started = {"type": "run_started", "at": "2026-12-31T00:01:00+00:00", "run": "r1", "day": "2026-12-31"}
    journal.write_text(journal.read_text() + json.dumps(started) + "\n" + json.dumps(state) + "\n")
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))

    text = world.outbox()[-1]["text"]
    assert "전날(2026-12-31) 대비 평가금액: +500,000원 (+5.3%)" in text
    assert "새로 사는 종목: 1종목 (005930)" in text


def test_holidays_and_weekends_do_nothing(tmp_path: Path) -> None:
    """휴장일과 주말에는 아무것도 부르지 않고 알리지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    world = World(tmp_path)
    for day in (HOLIDAY, date(2027, 1, 9)):
        for moment in (kst(day, 7, 30), kst(day, 8), kst(day, 9, 1)):
            world.at(moment)
    assert world.commands.calls == []
    assert world.outbox() == []


def test_unknown_year_is_told_once_and_not_traded(tmp_path: Path) -> None:
    """휴장일 파일에 그해가 없으면 주문하지 않고 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    world = World(tmp_path, holidays={"2026": []})
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    assert world.commands.calls == []
    assert len(world.texts()) == 1
    assert "휴장일을 알 수 없어" in world.texts()[0]


def test_late_start_skips_the_day(tmp_path: Path) -> None:
    """목표는 왔지만 매매 서비스가 09:30이 지나 켜지면 그날은 하지 않고 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.targets_at(kst(DAY, 7, 30))
    world.trading_at(kst(DAY, 9, 30))
    world.trading_at(kst(DAY, 10))
    assert world.commands.names() == ["targets"]
    assert world.texts() == ["[모의매매] 2027-01-04 늦게 켜져 오늘은 하지 않았다."]


def test_targets_that_never_arrive_stop_the_day_once(tmp_path: Path) -> None:
    """매매 서비스는 목표 결과 파일을 기다리고, 09:30까지 오지 않으면 그날 멈추며 한 번 알린다. 목표 서비스도 09:30 뒤에는 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.trading_at(moment)
    assert world.texts() == [] and world.days.read(DAY).targets is None

    world.at(kst(DAY, 9, 30))
    world.at(kst(DAY, 9, 45))

    assert world.commands.calls == []
    assert world.texts() == ["[모의매매] 2027-01-04 목표가 개장 30분 뒤까지 오지 않아 오늘은 주문하지 않는다. 목표 서비스를 본다."]
    assert world.days.read(DAY).targets == {"status": "failed", "detail": "not arrived"}


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("{broken", "읽을 수 없음"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": "../escape.json"}), "파일 이름이 아님"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": ".."}), "파일 이름이 아님"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": "sub/2027-01-04.json"}), "파일 이름이 아님"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": "/tmp/2027-01-04.json"}), "파일 이름이 아님"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": "sub\\2027-01-04.json"}), "파일 이름이 아님"),
        (json.dumps({"day": "2027-01-04", "status": "done", "file": "2027-01-04.json"}), "이 없음"),
        (json.dumps({"day": "2027-01-03", "status": "done", "file": "2027-01-04.json"}), "모양이 틀림"),
    ],
)
def test_bad_targets_result_stops_the_day(tmp_path: Path, content: str, detail: str) -> None:
    """깨졌거나 다른 날이거나 목표 폴더 밖이나 없는 목표 파일을 가리키는 결과 파일은 목표 실패로 다룬다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    path = result_path(world.settings.targets_dir, DAY)
    path.parent.mkdir()
    path.write_text(content)
    # 목표 폴더 밖이나 하위 폴더에 진짜 파일이 있어도 받지 않는다.
    (world.settings.targets_dir / "sub").mkdir()
    (world.settings.targets_dir / "sub" / "2027-01-04.json").write_text("{}")
    (tmp_path / "escape.json").write_text("{}")

    world.trading_at(kst(DAY, 7, 30))

    assert world.commands.calls == []
    assert len(world.texts()) == 1 and world.texts()[0].startswith("[모의매매] 2027-01-04 목표를 만들지 못해")
    assert detail in world.texts()[0]


@pytest.mark.parametrize("account", [None, "paper"])
@pytest.mark.parametrize("where", ["result", "targets", "copy"])
def test_targets_of_another_account_are_never_shown(tmp_path: Path, account: str | None, where: str) -> None:
    """결과 파일, 목표 파일, 받은 뒤의 사본 가운데 어느 것이 실전의 것이어도 미리 보기도 승인도 주문도 없이 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    world = World(tmp_path)
    world.loop._settings = replace(world.settings, account=account)
    target, result = world.settings.targets_dir / f"{DAY}.json", result_path(world.settings.targets_dir, DAY)
    result.parent.mkdir()
    other = {"account": "live"}
    target.write_text(json.dumps(other if where == "targets" else {}))
    record = {"day": DAY.isoformat(), "status": "done", "file": target.name}
    result.write_text(json.dumps(record | (other if where == "result" else {})))
    world.trading_at(kst(DAY, 7, 30))
    # 결과 파일과 목표 파일은 받는 자리에서 막는다. 확인 요청 때까지 두지 않는다.
    assert ((world.days.read(DAY).targets or {})["status"] == "failed") is (where != "copy")
    if where == "copy":
        # 이 검사가 없던 판이 받아 둔 사본이다. 해시는 맞다.
        copy = world.settings.trading_dir / "service" / "targets" / f"{DAY}.json"
        copy.write_text(json.dumps(other))
        state = world.days.read(DAY)
        digest = hashlib.sha256(copy.read_bytes()).hexdigest()
        world.days.write(replace(state, targets={**(state.targets or {}), "sha256": digest}))
    world.trading_at(kst(DAY, 8))
    world.trading_at(kst(DAY, 9, 1))
    assert world.commands.calls == []
    assert all(item["kind"] == "text" for item in world.outbox())
    assert "다른 계좌(live)의 것임(정한 계좌는 paper)" in world.texts()[0]


@pytest.mark.parametrize(("in_result", "in_targets", "is_mine"), [
    ("live", "live", True), (None, "live", False), ("live", None, False), ("paper", "live", False), ("live", "paper", False)])
def test_a_live_loop_takes_only_named_targets(
    tmp_path: Path, in_result: str | None, in_targets: str | None, is_mine: bool
) -> None:
    """실전으로 정한 고리(지금은 설정이 막아 뜨지 않음)는 결과와 목표에 모두 실전이라 적힌 것만 받는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    world = World(tmp_path)
    world.loop._settings = replace(world.settings, account="live")
    result = result_path(world.settings.targets_dir, DAY)
    result.parent.mkdir()
    named = [{} if name is None else {"account": name} for name in (in_result, in_targets)]
    (world.settings.targets_dir / f"{DAY}.json").write_text(json.dumps(named[1]))
    result.write_text(json.dumps({"day": DAY.isoformat(), "status": "done", "file": f"{DAY}.json"} | named[0]))
    world.trading_at(kst(DAY, 7, 30))
    assert (world.days.read(DAY).targets or {})["status"] == ("done" if is_mine else "failed")


@pytest.mark.parametrize("approval_days", [3, 0])
@pytest.mark.parametrize("is_told_early", [True, False])
def test_a_wrong_account_is_told_once_and_not_repeated(tmp_path: Path, approval_days: int, is_told_early: bool) -> None:
    """주문 명령이 틀린 계좌라고 멈추면 우리말로 한 번 알리고, 여러 번 돌고 다시 켜도 그날 명령을 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    world = World(tmp_path, approval_days=approval_days)
    if is_told_early:
        world.commands.dry_run = CommandResult(1, "run None: wrong_account (dry run), exit code 1\nmessage: x\n", "")
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    if approval_days:
        world.answer("approved")
    inner = world.commands

    def run(module: str, args: tuple[str, ...], timeout: float, interruptible: bool) -> CommandResult:
        done = inner(module, args, timeout, interruptible)
        if args[0] != "run" or "--dry-run" in args:
            return done
        record = {"at": world.now.isoformat(), "status": "wrong_account", "message": "the targets name live", "orders": [],
                  "decisions": [], "issues": [], "account": "paper"}
        (world.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
        return CommandResult(1, "", "")

    world.loop._run_module = run
    for minute in range(1, 29):
        world.trading_at(kst(DAY, 9, minute))
        if minute == 10:
            world.loop = TradingLoop(world.settings, run, world.stop, clock=lambda: world.now, background=lambda work: work())
    is_stopped_early = is_told_early and approval_days > 0
    assert inner.names() == ["targets", "dry-run", *([] if is_stopped_early else ["run"])]
    told = [text for text in world.texts() if "정한 계좌의 것이 아닌 것이 있어 주문하지 않고 멈췄다" in text]
    assert len(told) == 1
    if not is_stopped_early:
        assert "주문 결과: wrong_account (종료 코드 1)" in told[0] and "저절로 풀리지 않으니" in told[0]


def test_a_live_refusal_is_told_in_plain_words(tmp_path: Path) -> None:
    """실전의 검사에 걸린 회차와 계좌 금액의 한도를 우리말로 적고, 이름은 주문 구성 요소의 것과 같다. 까닭의 메시지는 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    from roboframework.risk.review import RejectReason
    from roboframework.services import trading

    assert (trading.WRONG_ACCOUNT, trading.LIVE_REFUSED) == (RunStatus.WRONG_ACCOUNT.value, RunStatus.LIVE_REFUSED.value)
    world = World(tmp_path)
    refused = {"symbol": "005930", "side": "buy", "quantity": "1", "approved": False, "reasons": [RejectReason.ACCOUNT_VALUE.value]}
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "live_refused", "message": "there is no live permit", "orders": [],
              "decisions": [refused], "issues": []}
    lines = result_lines(world, record)
    assert lines[:2] == [f"{trading.LIVE_REFUSED_TEXT}. 까닭은 아래의 메시지다.", "메시지: there is no live permit"]
    assert lines[2].startswith("계좌 금액이 정한 한도를 넘어 오늘은 새로 사지 않았다.")
    assert lines[3:] == ["거부 005930 buy 1: 계좌 금액의 한도를 넘음"]
    world.commands.dry_run = CommandResult(1, "run None: live_refused (dry run), exit code 1\nprices from x\nmessage: no permit\n", "")
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert world.texts() == [
        f"[모의매매] {DAY} 주문 미리 보기가 실패해 오늘은 주문하지 않는다: {trading.LIVE_REFUSED_TEXT}: no permit"]


@pytest.mark.parametrize("status", ["done", "place_failed"])
def test_a_live_run_that_locks_itself_is_told(tmp_path: Path, status: str) -> None:
    """실전이 스스로 잠갔으면 다 돈 날이어도 둘째 줄에 말한다. 까닭은 가리고 자르고, 가리지 않은 메시지를 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world = World(tmp_path)
    world.loop._settings = replace(world.settings, account="live")
    world.settings.trading_dir.chmod(0o700)
    (world.settings.trading_dir / "stopped.json").write_text("[")
    why = "place_failed: account 12345678-01 " + "x " * 400
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": status, "message": why, "stopped": why, "orders": [], "decisions": [],
              "issues": []}
    lines = result_lines(world, record)
    assert lines[0] == "실전이 스스로 잠겼어요. 까닭을 본 뒤 `live clear`를 하기 전에는 다음 날에도 주문하지 않아요."
    assert lines[1].startswith("까닭: place_failed: account (가림) x x") and len(lines[1]) == len("까닭: ") + 301
    assert len(lines) == 2


@pytest.mark.parametrize("has_file", [True, False])
def test_a_lock_that_was_not_written_is_not_called_locked(tmp_path: Path, has_file: bool) -> None:
    """엔진이 잠그지 못했다고 했거나 잠금 파일이 없으면 잠겼다고 하지 않고 /halt를 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world = World(tmp_path)
    world.loop._settings = replace(world.settings, account="live")
    world.settings.trading_dir.chmod(0o700)
    why = "wrong_account: x"
    if has_file:
        (world.settings.trading_dir / "stopped.json").write_text("[")
        why = f"wrong_account: {'x ' * 400} (NOT locked: stopped.json cannot be written: OSError)"
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "wrong_account", "message": why, "stopped": why, "orders": [],
              "decisions": [], "issues": []}
    text = "\n".join(result_lines(world, record))
    assert "스스로 잠그지 못했어요. 지금 /halt" in text and "스스로 잠겼어요" not in text and "잠겨 있어요" not in text


def test_a_result_that_does_not_mention_the_lock_ends_with_it(tmp_path: Path) -> None:
    """회차의 결과가 다른 까닭이어도 실전이 잠겨 있으면 글의 끝에 붙인다. 모의는 그 파일을 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    world = World(tmp_path)
    world.settings.trading_dir.chmod(0o700)
    (world.settings.trading_dir / "stopped.json").write_text("[")
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "live_refused", "message": "there is no live permit", "orders": [],
              "decisions": [], "issues": []}
    paper = result_lines(world, record)
    world.loop._settings = replace(world.settings, account="live")
    live = result_lines(world, record)
    assert live[: len(paper)] == paper and live[len(paper)].startswith("실전이 잠겨 있어요.") and len(live) == len(paper) + 2


def test_live_messages_and_error_lines_are_masked_and_cut(tmp_path: Path) -> None:
    """실전의 메시지, 문제, 표준 오류 줄은 계좌번호와 키 꼴을 가리고 자른다. 모의의 줄은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services import trading

    secret = "account 12345678-01 " + "x " * 400
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "halted", "message": secret, "orders": [], "decisions": [],
              "issues": [{"kind": "k", "symbol": None, "detail": secret}]}
    said = {}
    for account in (None, "live"):
        (tmp_path / str(account)).mkdir()
        world = World(tmp_path / str(account))
        world.settings.trading_dir.chmod(0o700)
        world.loop._settings = replace(world.settings, account=account)
        failed = CommandResult(1, "", f"{secret}\n")
        without = world.loop._result_text(DAY, failed, kst(DAY, 9, 1))
        (world.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
        said[account] = [without, world.loop._result_text(DAY, failed, kst(DAY, 9, 1)),
                         trading._dry_run_failure(failed, is_live=account == "live")]
        world.commands.fills = [failed]
        world.now = kst(DAY, 16)
        world.loop._after_close(DAY)
        said[account].append((world.days.read(DAY).after_close or {})["detail"])
    assert all("12345678-01" in text and secret.strip() in text for text in said[None])
    assert said[None][1].count(secret.strip()) == 3
    for text in said["live"]:
        assert "12345678" not in text and "account (가림)" in text and "x " * 200 not in text


@pytest.mark.parametrize(("message", "cause"), [
    ("live trading is locked since 2026-12-28T00:03:00+00:00: reconcile_stopped: order 12345678-01",
     "12-28 09:03에 잠김, reconcile_stopped: order (가림)"),
    ("live trading is locked: 2026-12-28-daily started at 2026-12-28T00:03:00+00:00 and did not finish",
     "12-28 09:03에 시작한 2026-12-28-daily 이 끝나지 않은 채 남았어요. 그때 주문이 나갔을 수 있어요."),
    ("live trading is locked: stopped.json has another format", "stopped.json has another format"),
    ("live trading is locked since yesterday: a: b", "알 수 없는 때에 잠김, a: b"),
    ("live trading is locked since 9999-12-31T23:59:00+00:00: a: b", "알 수 없는 때에 잠김, a: b"),
    ("live trading is locked since 0001-01-01T00:00:00+23:00: a: b", "알 수 없는 때에 잠김, a: b"),
])  # fmt: skip
def test_a_locked_live_account_says_so_the_next_day(tmp_path: Path, message: str, cause: str) -> None:
    """잠긴 다음 날의 미리 보기와 주문 결과는 허가 따위가 아니라 잠긴 것을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services import trading

    expected = (
        "실전이 스스로 잠긴 채라 주문하지 않았어요. 까닭을 본 뒤 `live clear`를 하기 전에는 다음 날에도 주문하지 않아요.\n"
        f"까닭: {cause}"
    )
    result = CommandResult(1, f"run None: live_refused (dry run), exit code 1\nprices from x\nmessage: {message}\n", "")
    assert trading._dry_run_failure(result) == expected
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "live_refused", "message": message, "orders": [], "decisions": [],
              "issues": []}
    assert result_lines(World(tmp_path), record) == expected.splitlines()


def test_the_lock_words_are_the_engines(tmp_path: Path) -> None:
    """글을 고르는 모양이 엔진이 정말 쓰는 글과 맞는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.trading_live import locked_text
    from roboframework.trading.accounts import AccountPaths
    from roboframework.trading.live_stop import LiveStop

    tmp_path.chmod(0o700)
    paths = AccountPaths(tmp_path)
    paths.account_file.write_text("{}")
    stop = LiveStop(paths)
    assert stop.refusal() is None and locked_text(None, None) is None and locked_text(None, "no permit") is None
    assert stop.arm("run-1", kst(DAY, 9, 3))
    assert f"{DAY:%m-%d} 09:03에 시작한 run-1" in (locked_text(None, stop.refusal()) or "")
    stop.lock("run-1", "place_failed", "down", kst(DAY, 9, 4))
    assert f"{DAY:%m-%d} 09:04에 잠김, place_failed: down" in (locked_text(None, stop.refusal()) or "")
    paths.live_stop_file.write_text("[")
    assert "잠긴 채라" in (locked_text(None, stop.refusal()) or "")


@pytest.mark.parametrize("lock", [None, "running", "broken"])
def test_a_live_day_that_cannot_finish_says_if_it_is_locked(tmp_path: Path, lock: str | None) -> None:
    """실전의 명령이 결과 없이 끝나거나 체결을 끝내 적지 못하면 잠금 파일을 보고 말한다. 모의의 말은 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.trading.accounts import AccountPaths
    from roboframework.trading.live_stop import LiveStop

    world = World(tmp_path)
    world.loop._settings = replace(world.settings, account="live")
    paths = AccountPaths(world.settings.trading_dir)
    paths.folder.chmod(0o700)
    if lock == "running":
        assert LiveStop(paths).arm(f"fills-{DAY}", kst(DAY, 16))
    elif lock == "broken":
        paths.live_stop_file.write_text("[")
    world.loop._after_close_failed(TradingDayState(day=DAY), {"fills": 1, "detail": "체결 적기: 종료 코드 1"}, 5)
    told = world.texts()[0]
    ended = world.loop._result_text(DAY, CommandResult(1, "", "boom\n"), kst(DAY, 9, 1))
    assert "주문이 나갔을 수 있어요" in ended and "나갔을 수" not in told and told.endswith("체결 적기: 종료 코드 1")
    for text in (told, ended):
        assert "그대로" not in text and "증권사 앱에서" in text
        assert ("실전이 잠겨 있어요" in text, "잠기지 않았어요" in text) == (lock is not None, lock is None)
        assert ("`live clear`를 하기 전에는 다음 날에도" in text) is (lock is not None)
        assert (f"{DAY:%m-%d} 16:00에 시작한 fills-{DAY} 이 끝나지 않은 채" in text) is (lock == "running")


def test_a_paper_day_that_cannot_finish_says_what_it_said(tmp_path: Path) -> None:
    """모의의 글은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path)
    assert world.loop._result_text(DAY, CommandResult(1, "", "boom\n"), kst(DAY, 9, 1)) == (
        f"[매매] {DAY} 주문 결과: 끝나지 못함 (종료 코드 1)\nboom"
    )
    world.loop._after_close_failed(TradingDayState(day=DAY), {"fills": 1, "detail": "x"}, 3)
    assert world.texts()[0].endswith("(3번 시도). 주문과 다음 날 매매는 그대로 한다.\nx")


def test_the_switch_is_read_and_written_for_the_account(tmp_path: Path) -> None:
    """실전으로 정한 고리는 스위치 파일이 없으면 꺼짐으로 보고 켜기를 거절한다. 모의는 앞과 같이 켜짐으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    said = {}
    for account in (None, "paper", "live"):
        for enabled in (True, False):
            folder = tmp_path / f"{account}-{enabled}"
            folder.mkdir()
            world = World(folder, mode=None)
            world.loop._settings = replace(world.settings, account=account)
            world.folder.write_auto_request(AutoRequest(enabled=enabled, reason=None, requested_at=world.now))
            world.trading_at(world.now)
            said[account, enabled] = world.texts()[-1]
    for account in (None, "paper"):
        assert said[account, True] == "[자동 투자] 이미 켜져 있다." and said[account, False] == "[자동 투자] 껐다."
    assert said["live", True].startswith("[실전매매] [자동 투자] 바꾸지 못했다:") and said["live", False] == "[실전매매] [자동 투자] 이미 꺼져 있다."


def test_a_named_paper_day_is_the_same_as_before(tmp_path: Path) -> None:
    """모의로 정한 날은 이름이 없는 옛 목표로도, 이름이 있는 목표로도 정하지 않은 날과 같은 인자와 글로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    seen = []
    for name, account, content in (("a", None, {}), ("b", "paper", {}), ("c", "paper", {"account": "paper"})):
        (tmp_path / name).mkdir()
        world = World(tmp_path / name)
        world.loop._settings = replace(world.settings, account=account)
        result = result_path(world.settings.targets_dir, DAY)
        result.parent.mkdir()
        (world.settings.targets_dir / f"{DAY}.json").write_text(json.dumps(content))
        result.write_text(json.dumps({"day": DAY.isoformat(), "status": "done", "file": f"{DAY}.json"} | content))
        world.trading_at(kst(DAY, 7, 30))
        world.trading_at(kst(DAY, 8))
        world.answer("approved")
        world.trading_at(kst(DAY, 9, 1))
        assert world.commands.names() == ["dry-run", "run"]
        seen.append((str(world.commands.calls).replace(str(tmp_path / name), ""), world.texts()))
    assert seen[0] == seen[1] == seen[2]


def test_start_between_steps_catches_up_in_order(tmp_path: Path) -> None:
    """08:30에 켜지면 목표와 확인 요청을 바로 한다. 확인 요청이 09:00 뒤라면 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.at(kst(DAY, 8, 30))
    assert world.commands.names() == ["targets", "dry-run"]
    assert world.outbox()[-1]["kind"] == "confirmation"

    (tmp_path / "late").mkdir()
    other = World(tmp_path / "late")
    other.at(kst(DAY, 9, 5))
    assert other.commands.names() == ["targets"]
    assert all(item["kind"] == "text" for item in other.outbox())
    assert other.days.read(DAY).order == {"status": "skipped", "detail": "expired"}


def test_restart_reruns_an_unfinished_order_but_not_finished_steps(tmp_path: Path) -> None:
    """다시 켜면 마친 단계는 하지 않고, 시작만 적힌 주문은 다시 부른다(주문 명령이 멱등이다).

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    state = world.days.read(DAY)
    world.days.write(TradingDayState(day=DAY, targets=state.targets, approval_needed=False, order={"status": "started", "at": kst(DAY, 9, 1).isoformat()}))

    world.at(kst(DAY, 9, 40))

    assert world.commands.names() == ["targets", "run"]


def split_day(limits: RiskLimits, *, placed: int | None = None, statuses: tuple[OrderStatus, ...] = (),
              held: dict[str, tuple[int, int]] | None = None, status: RunStatus = RunStatus.DONE) -> dict:
    """주문 구성 요소의 나누기, 위험 관리, 결과 파일 함수로 만든 나눠 판 날의 회차 결과. placed는 낸 주문의 수, held는
    종목마다 (보유, 가격)이다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    given = held or {"000660": (3, 175000), "005930": (3000, 72000)}
    stocks = [Instrument(symbol=symbol, market=Market.KR, asset_class=AssetClass.STOCK) for symbol in given]
    prices = {stock: Decimal(given[stock.symbol][1]) for stock in stocks}
    state = AccountState(
        cash=Decimal(0), equity=Decimal(300_000_000), day_start_equity=Decimal(300_000_000),
        baseline_equity=Decimal(300_000_000), holdings={stock: Decimal(given[stock.symbol][0]) for stock in stocks},
        last_prices=prices, ordered_value_today=Decimal(0), order_count_today=0)
    orders = [OrderRequest(client_order_id=f"20270104-daily-{number:03d}", instrument=stock, side=OrderSide.SELL,
                           order_type=OrderType.MARKET, quantity=state.holdings[stock])
              for number, stock in enumerate(stocks, 1)]
    orders = split_sells(orders, state, limits)
    decisions = review_orders(limits, state, orders, halted=False)
    unsplittable = frozenset(order.client_order_id for order in orders if is_unsplittable(order, state, limits))
    approved = [decision.request for decision in decisions if decision.approved][:placed]
    done = [SimpleNamespace(order_id="1", request=request, status=status) for request, status in itertools.zip_longest(
        approved, statuses[:len(approved)], fillvalue=OrderStatus.FILLED)]
    result = SimpleNamespace(run_id="r", status=status, dry_run=False, message=None, issues=(), decisions=decisions,
                             orders=done, adjusted=None, account=state, unsplittable=unsplittable, stopped=None,
                             allocation=SimpleNamespace(trades={}, target_shares={}))
    record = result_record(result, at=kst(DAY, 9, 2), exit_code=3)  # type: ignore[arg-type]
    target = SimpleNamespace(target=SimpleNamespace(weights={}), attempt=None, cash=Decimal(1))
    shown = preview_record(result, target=target, day=DAY, price_day=DAY, prices=prices,  # type: ignore[arg-type]
                           cost_model=KisCostModel(stock_fee_rate=Decimal(0), etf_fee_rate=Decimal(0)))
    return record | {"preview": shown}


def result_lines(world: "World", record: dict) -> list[str]:
    """그 결과 파일로 만든 주문 결과 알림의 첫 줄 뒤.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    (world.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
    return world.loop._result_text(DAY, CommandResult(3, "", ""), kst(DAY, 9, 1)).splitlines()[1:]


def test_split_sells_are_told_per_stock(tmp_path: Path) -> None:
    """나눠 판 매도의 조각은 결과 알림에서 종목마다 묶이고, 못 판 나머지와 낸 기록이 없는 조각을 그 아래에 적는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path)
    lines = result_lines(world, split_day(RiskLimits(), statuses=(OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED)))
    assert lines[0] == "주문 000660 sell 3: filled"
    # 같은 회차의 미리 보기도 종목마다 하나이고 오늘 파는 수와 남는 수가 결과와 같다.
    path = tmp_path / "preview.json"
    path.write_text(json.dumps(split_day(RiskLimits())["preview"]))
    preview = read_preview(path, DAY)
    assert [(order.symbol, order.approved) for order in preview.orders] == [("000660", True), ("005930", True)]
    whole = preview.orders[1]
    assert whole.quantity + whole.rest == 3000 and whole.rest_amount == whole.rest * 72000
    match = re.fullmatch(r"주문 005930 sell (\d+) \(주문 (\d+)개로 나눔\): partially_filled 1, filled (\d+)", lines[1])
    assert match is not None and int(match[2]) == int(match[3]) + 1 == whole.pieces and int(match[1]) == whole.quantity
    assert lines[2:] == [f"- 오늘 못 판 {3000 - int(match[1])}주: 하루 금액 한도. 다음 거래일에 다시 셈해 이어 판다."]

    lines = result_lines(world, split_day(RiskLimits(), placed=2))
    assert re.fullmatch(r"주문 005930 sell \d+ \(주문 1개로 나눔\): filled 1", lines[1])
    assert re.fullmatch(r"- 낸 기록이 없는 주문 \d+개, \d+주", lines[2]) and lines[3].startswith("- 오늘 못 판")
    lines = result_lines(world, split_day(RiskLimits(max_daily_order_value=Decimal(10**9)), placed=0))
    assert len(lines) == 1 and lines[0].startswith("주문 005930 sell: 낸 기록이 없는 주문") and lines[0].endswith("3000주")
    record = split_day(RiskLimits())
    for decision in record["decisions"]:
        decision |= {"approved": False, "reasons": ["halted"]}
    assert result_lines(world, record | {"orders": []}) == ["거부 000660 sell 3: halted", "거부 005930 sell 3000: halted"]


def test_a_sell_put_off_by_the_daily_limit_is_not_a_job_for_a_person(tmp_path: Path) -> None:
    """처음 한도에서 16종목을 1,500만 원씩 모두 팔면 세 종목은 한 조각도 들지 못한다. 승인 글, 아침 목록, 결과 알림이 모두
    하루 한도 때문이고 다음 거래일에 이어 판다고 적고, 주문 하나의 한도를 까닭으로 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    held = {f"{number:06d}": (200, 75000) for number in range(16)}
    record = split_day(RiskLimits(), held=held)
    path = tmp_path / "preview.json"
    path.write_text(json.dumps(record["preview"]))
    preview = read_preview(path, DAY)
    assert [order.symbol for order in preview.orders if order.is_put_off] == ["000013", "000014", "000015"]
    (listing,) = order_list_messages(preview, {})
    assert "(매도 16, 매수 0)" in listing
    assert listing.count("[오늘 못 팖: 하루 금액 한도. 다음 거래일에 이어 판다]") == 3
    approval = summary_message(preview, {}, nth=1, total=3, expires_at=kst(DAY, 9))
    morning = list_summary_message(preview, {}, order_at=kst(DAY, 9, 1))
    for text in (listing, approval, morning):
        assert "order_value" not in text and "주문 하나의 금액 한도" not in text
    for text in (approval, morning):
        assert "위험 관리: 16건 중 13건 통과, 3건 막힘\n오늘 다 팔지 못하는 종목: 16종목" in text
        assert "이어 판다. 한도를 고치지 않아도 된다." in text
    put_off = [line for line in result_lines(world, record) if line.startswith("오늘 못 판")]
    assert put_off == [f"오늘 못 판 0000{number} sell 200: 하루 금액 한도. 다음 거래일에 다시 셈해 이어 판다." for number in (13, 14, 15)]


@pytest.mark.parametrize("daily", [10**9, 10**7, 12 * 10**6])
def test_a_sell_that_cannot_be_split_is_a_job_for_a_person(tmp_path: Path, daily: int) -> None:
    """1주 값이 한도를 넘는 매도는 하루 한도에 함께 걸려도 이어 판다고 하지 않고 직접 팔라고 적는다. 표시가 없는 옛 파일의 글은 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    record = split_day(RiskLimits(max_daily_order_value=Decimal(daily)), held={"000001": (3, 11_000_000)})
    words = "1주 값이 한도를 넘어 내일도 팔리지 않는다. 증권사 앱에서 직접 판다"
    assert result_lines(world, record) == [f"오늘 못 판 000001 sell 3: {words}."]
    path = tmp_path / "preview.json"

    def texts() -> tuple[str, str, str]:
        path.write_text(json.dumps(record["preview"]))
        preview = read_preview(path, DAY)
        (listing,) = order_list_messages(preview, {})
        return (listing, summary_message(preview, {}, nth=1, total=3, expires_at=kst(DAY, 9)),
                list_summary_message(preview, {}, order_at=kst(DAY, 9, 1)))

    listing, *summaries = texts()
    assert f"[오늘 못 팖: {words}]" in listing
    for text in summaries:
        assert f"- 000001 매도: {words}" in text
        assert "직접 팔아야 하는 종목: 1종목 (000001). 판 뒤에는 계좌를 다시 받아들여야" in text
        assert "이어 판다" not in text and "오늘 다 팔지 못하는 종목" not in text

    (shown,), (decision,) = record["preview"]["orders"], record["decisions"]
    decision["reasons"] = ["halted"]
    assert result_lines(world, record) == [f"오늘 못 판 000001 sell 3: halted. {words}."]
    decision["reasons"] = shown["reasons"]
    del shown["unsplittable"], decision["unsplittable"]
    old = "\n".join([*texts(), *result_lines(world, record)])
    assert words not in old and "직접 팔아야" not in old
    assert ("이어 판다" in old) is (daily < 10**9)


@pytest.mark.parametrize("reason", ["daily_loss", "total_loss"])
def test_a_day_stopped_by_losses_still_asks_and_runs(tmp_path: Path, reason: str) -> None:
    """매수가 모두 손실 한도에 막혀 나갈 주문이 없는 날에도 승인을 묻고, 승인하면 회차를 돌린 뒤 까닭을 한 번 쉬운 말로 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    world.commands.dry_run = CommandResult(3, "", "")
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert world.outbox()[-1]["kind"] == "confirmation"
    world.answer("approved")
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "dry-run", "run"]
    refused = [{"symbol": symbol, "side": "buy", "quantity": "1", "approved": False, "reasons": [reason]}
               for symbol in ("005930", "000660")]
    record = {"at": kst(DAY, 9, 2).isoformat(), "status": "done", "orders": [], "decisions": refused, "issues": []}
    first, *lines = result_lines(world, record)
    which = "하루" if reason == "daily_loss" else "누적"
    assert first.startswith(f"{which} 손실 한도에 닿아 오늘은 새로 사지 않았다. 매도는 막지 않는다. ")
    assert ("오늘의 평가액을 적었으므로 더 잃지 않으면 다음 거래일에 풀린다." in first) is (reason == "daily_loss")
    assert lines == [f"거부 {symbol} buy 1: {which} 손실 한도에 닿음" for symbol in ("005930", "000660")]


@pytest.mark.parametrize(("status", "words"), [
    (RunStatus.HALTED, "긴급 정지를 풀면 다음 거래일에"), (RunStatus.AUTO_OFF, "자동 투자를 다시 켜면 다음 거래일에")])
def test_a_stopped_day_does_not_promise_to_go_on(tmp_path: Path, status: RunStatus, words: str) -> None:
    """멈춘 날의 결과 알림은 다시 켜야 이어 판다고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path)
    held = {f"{number:06d}": (200, 75000) for number in range(14)} | {"000099": (3000, 72000)}
    lines = [line for line in result_lines(world, split_day(RiskLimits(), held=held, status=status, placed=3))
             if "이어 판다" in line]
    assert len(lines) >= 2 and all(words in line for line in lines)


def test_order_failure_without_result_file_is_reported(tmp_path: Path) -> None:
    """주문 명령이 결과 파일 없이 멈추면 표준 오류의 마지막 줄을 알린다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path, approval_days=0)
    world.commands.writes_result = False
    world.commands.order_code = 1
    (world.settings.trading_dir / "last_result.json").write_text(
        json.dumps({"at": kst(DAY - timedelta(days=3), 9, 1).isoformat(), "status": "done"})
    )

    for moment in (kst(DAY, 7, 30), kst(DAY, 9, 1), kst(DAY, 9, 1) + NEXT_TICK):
        world.at(moment)

    assert world.texts()[-1] == (
        "[모의매매] 2027-01-04 아침 목록을 보내지 못했어요.\n까닭: 개장이 지나 만들지 않음\n"
        "주문 결과: 끝나지 못함 (종료 코드 1)\nstopped: BrokerError: down"
    )


def test_broken_state_file_stops_the_day_once(tmp_path: Path) -> None:
    """깨진 상태 파일은 덮어쓰지 않고 그날 멈추며 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    world = World(tmp_path)
    path = world.days.path(DAY)
    path.parent.mkdir(parents=True)
    path.write_text("{broken")

    world.trading_at(kst(DAY, 7, 30))
    world.trading_at(kst(DAY, 8))

    assert world.commands.calls == []
    assert len(world.texts()) == 1 and "상태 파일이 깨져" in world.texts()[0]
    assert path.read_text() == "{broken"


def test_settings_are_read_from_the_environment(tmp_path: Path) -> None:
    """매매 설정은 데이터·시도 기록·연구 설정 없이 목표 폴더만 읽는다. 틀리면 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """
    world = World(tmp_path)
    s = world.settings
    environ = {
        "ROBOFRAMEWORK_TRADING_DIR": str(s.trading_dir),
        "ROBOFRAMEWORK_TARGETS_DIR": str(s.targets_dir),
        "ROBOFRAMEWORK_RISK_SETTINGS": str(s.risk_settings),
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(s.telegram_dir),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
    }
    read = TradingServiceSettings.from_env(environ)
    assert read == s
    assert read.approval_days == 3
    assert TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_APPROVAL_DAYS": "0"}).approval_days == 0
    assert read.account is None
    assert TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_ACCOUNT": "paper"}).account == "paper"
    for wrong, why in (("live", "LIVE_LEDGER_DIR is not a folder"), ("real", "must be paper or live")):
        with pytest.raises(ValueError, match=why):
            TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_ACCOUNT": wrong})
        stop = threading.Event()
        stop.set()
        assert main(["run", "trading"], environ={**environ, "ROBOFRAMEWORK_ACCOUNT": wrong}, stop=stop) == 2
    assert read.data_dir is None
    data = TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data")})
    assert data.data_dir == tmp_path / "data"
    assert read.sync_alias is None
    assert TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_SYNC_ALIAS": "  "}).sync_alias is None
    assert TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_SYNC_ALIAS": " 모의1 "}).sync_alias == "모의1"

    for name, value in [("ROBOFRAMEWORK_APPROVAL_DAYS", "-1"), ("ROBOFRAMEWORK_MARKET_HOLIDAYS", "/no/file"), ("ROBOFRAMEWORK_TRADING_DIR", "relative")]:
        with pytest.raises(ValueError, match=name):
            TradingServiceSettings.from_env({**environ, name: value})
    for name in ("ROBOFRAMEWORK_TELEGRAM_DIR", "ROBOFRAMEWORK_TARGETS_DIR"):
        without = dict(environ)
        del without[name]
        with pytest.raises(ValueError, match=name):
            TradingServiceSettings.from_env(without)


def test_late_opening_day_moves_expiry_order_and_deadline(tmp_path: Path) -> None:
    """늦게 여는 날은 만료가 개장 시각, 주문이 개장 1분 뒤, 건너뛰기 기준이 개장 30분 뒤다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    late = {"2027": {"holidays": [], "late_open": {"2027-01-04": "10:00"}}}
    world = World(tmp_path, holidays=late)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert world.outbox()[-1]["expires_at"] == kst(DAY, 10).isoformat()

    world.answer("approved")
    world.at(kst(DAY, 9, 45))
    assert world.commands.names() == ["targets", "dry-run"]
    world.at(kst(DAY, 10, 1))
    assert world.commands.names() == ["targets", "dry-run", "run"]

    (tmp_path / "other").mkdir()
    other = World(tmp_path / "other", holidays=late)
    other.at(kst(DAY, 10, 15))
    assert other.commands.names() == ["targets"]
    other.at(kst(DAY + timedelta(days=1), 9, 45))
    assert other.texts()[-1].startswith("[모의매매] 2027-01-05 목표가 개장 30분 뒤까지 오지 않아")


# ---- 13.8 장 마감 뒤 체결 적기와 투자 이력 올리기 ----

NEXT_DAY = date(2027, 1, 6)  # HOLIDAY 다음 거래일
SIGNED_OUT = CommandResult(1, "", "stopped: SESSION_EXPIRED: the session expired (run sign-in first)\n")
NETWORK_DOWN = CommandResult(1, "", "stopped: NETWORK: cannot reach supabase\n")


def _ordered_day(world: World, day: date = DAY) -> None:
    """승인이 필요 없는 날의 목표와 주문까지 돌린다(개장 뒤의 tick은 늦음만 적고 같은 tick에서 주문한다)."""
    world.at(kst(day, 7, 30))
    world.at(kst(day, 9, 1))


def _after_close_calls(world: World) -> list[tuple[str, ...]]:
    return [args for _, args in world.commands.calls if args[0] in ("fills", "sync")]


def _paper_order_completed(world: World) -> Path:
    world.commands.orders = [dict(world.commands.orders[0], order_id="paper-order-1", status="pending")]
    _ordered_day(world)
    return world.settings.trading_dir / "last_result.json"


@pytest.mark.parametrize("outcome", [
    CommandResult(0, "fills of the day: 0 written", ""),
    CommandResult(0, "fills of the day: 1 written (partial)", ""),
    CommandResult(1, "", "sensitive raw error"),
    CommandResult(None, "", ""),
])
def test_paper_fills_is_attempted_once_after_30_minutes_and_again_at_close(tmp_path: Path, outcome: CommandResult) -> None:
    """30분 뒤 한 번만 맡기고, 비거나 부분 체결이거나 실패해도 주문과 저녁 처리는 유지한다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    result_path = _paper_order_completed(world)
    receipt = result_path.read_bytes()
    before = world.days.read(DAY).order
    notices = world.texts()
    world.commands.fills = [outcome, world.commands.fills[0]]
    world.trading_at(kst(DAY, 9, 30))
    assert _after_close_calls(world) == []
    world.trading_at(kst(DAY, 9, 31))
    assert _after_close_calls(world) == [("fills", "--date", DAY.isoformat())]
    assert world.days.read(DAY).order == {**before, "early_fills_at": kst(DAY, 9, 31).isoformat()}
    assert world.days.read(DAY).after_close is None
    assert result_path.read_bytes() == receipt and world.texts() == notices

    world.loop = TradingLoop(world.settings, world.commands, world.stop, clock=lambda: world.now, background=lambda work: work())
    world.trading_at(kst(DAY, 10))
    assert len(_after_close_calls(world)) == 1
    world.trading_at(kst(DAY, 16))
    assert [call[0] for call in _after_close_calls(world)] == ["fills", "fills", "sync"]
    assert world.days.read(DAY).after_close["status"] == "done" and result_path.read_bytes() == receipt


@pytest.mark.parametrize("state", ["legacy_result", "per_run_result", "placed", "stale", "wrong_run", "dry", "no_id",
                                  "wrong_account", "live_service", "live_folder", "live_marker", "unknown_folder",
                                  "invalid_mark", "deep_result", "closed"])
def test_paper_fills_checks_the_current_paper_order_and_market_hours(tmp_path: Path, state: str) -> None:
    """옛 상태를 읽되 현재 모의의 실제 주문 근거와 장중 시각이 맞을 때만 조회한다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    mode = {"live_folder": "live", "unknown_folder": "unknown"}.get(state, "paper")
    world = World(tmp_path, approval_days=0, mode=mode)
    # 설정/장부가 서로 다른 경우에도 이미 끝난 상태의 새 조회만 검증한다.
    at, run = kst(DAY, 9, 1).isoformat(), f"{DAY}-daily"
    order = {"order_id": "paper-order-1", "status": "pending"}
    marked = {"early_fills_at": {"bad": 1}} if state == "invalid_mark" else {}
    world.days.write(TradingDayState(day=DAY, order={"status": "done", "at": at, **marked}))
    record = {"at": at, "run_id": run, "dry_run": False, "orders": [order]}
    if state == "stale":
        record["at"] = kst(DAY - timedelta(days=1), 9, 1).isoformat()
    elif state == "wrong_run":
        record["run_id"] = f"{DAY}-other"
    elif state == "dry":
        record["dry_run"] = True
    elif state == "no_id":
        record["orders"] = [{"status": "pending"}]
    elif state == "wrong_account":
        record["account"] = "live"
    result_path = world.settings.trading_dir / "last_result.json"
    if state == "per_run_result":
        durable = world.settings.trading_dir / "results" / f"{run}.json"
        durable.parent.mkdir()
        durable.write_text(json.dumps(record))
        record = record | {"orders": [], "status": "already_ran"}
    if state == "placed":
        journal = world.settings.trading_dir / "journal.jsonl"
        with journal.open("a") as stream:
            stream.write(json.dumps({"type": "run_started", "run": run, "day": DAY.isoformat()}) + "\n")
            stream.write(json.dumps({"type": "placed", "run": run, "order": order}) + "\n")
        record = record | {"orders": [], "status": "already_ran"}
    result_path.write_text("[" * 2000 + "]" * 2000 if state == "deep_result" else json.dumps(record))
    if state == "live_service":
        world.loop._settings = replace(world.settings, account="live")
    if state == "live_marker":
        (world.settings.trading_dir / "account.json").write_text("{}")
    world.trading_at(kst(DAY, 15, 30) if state == "closed" else kst(DAY, 10))
    expected = state in ("legacy_result", "per_run_result", "placed")
    assert len(_after_close_calls(world)) == expected and world.texts() == []
    if state in ("invalid_mark", "deep_result"):
        world.trading_at(kst(DAY, 16))
        assert world.days.read(DAY).after_close["status"] == "done"


def test_manual_paper_fills_does_not_advance_the_automatic_time(tmp_path: Path) -> None:
    """일찍 받은 수동 요청과 그 뒤 자동 확인을 독립적으로 처리한다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0)
    _paper_order_completed(world)
    assert world.folder.write_fills_request(kst(DAY, 9, 11))
    assert not world.folder.write_fills_request(kst(DAY, 9, 11))
    world.trading_at(kst(DAY, 9, 11))
    assert "모의 체결을 확인했어요" in world.texts()[-1]
    assert len(_after_close_calls(world)) == 1 and "early_fills_at" not in world.days.read(DAY).order
    world.trading_at(kst(DAY, 9, 31))
    assert len(_after_close_calls(world)) == 2


def test_late_open_does_not_extend_the_automatic_fills_window(tmp_path: Path) -> None:
    """10시에 여는 날에도 15:30 뒤에는 장중 조회를 따라잡지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    late = {"2027": {"holidays": [], "late_open": {DAY.isoformat(): "10:00"}}}
    world = World(tmp_path, approval_days=0, holidays=late)
    world.commands.orders = [{"order_id": "paper-order-1", "status": "pending", "symbol": "005930", "side": "buy", "quantity": "3"}]
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 10, 1))
    world.trading_at(kst(DAY, 15, 30))
    assert world.commands.names() == ["targets", "run"]
    world.trading_at(kst(DAY, 17))
    assert _after_close_calls(world) == [("fills", "--date", DAY.isoformat(), "--adjust-small-cash")]


def test_retry_of_an_already_completed_order_uses_the_original_completion_for_fills(tmp_path: Path) -> None:
    """접수 뒤 상태를 적기 전에 다시 켜도 이미 끝난 회차의 완료 시각으로 조회 때를 정한다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    order = {"status": "started", "at": kst(DAY, 9, 1).isoformat()}
    world.days.write(replace(world.days.read(DAY), order=order))
    run, original = f"{DAY}-daily", kst(DAY, 9, 2).isoformat()
    with (world.settings.trading_dir / "journal.jsonl").open("a") as stream:
        for entry in (
            {"type": "run_started", "run": run, "day": DAY.isoformat()},
            {"type": "placed", "run": run, "order": {"order_id": "paper-order-1"}},
            {"type": "run_finished", "run": run, "at": original},
        ):
            stream.write(json.dumps(entry) + "\n")

    def resume(module: str, args: tuple[str, ...], timeout: float, interruptible: bool) -> CommandResult:
        if args[0] != "run":
            return world.commands(module, args, timeout, interruptible)
        record = {"at": world.now.isoformat(), "status": "already_ran", "run_id": run, "dry_run": False, "orders": []}
        (world.settings.trading_dir / "last_result.json").write_text(json.dumps(record))
        return CommandResult(0, "already ran", "")

    world.loop._run_module = resume
    world.trading_at(kst(DAY, 10))
    recorded = world.days.read(DAY).order
    assert recorded["early_fills_from"] == original and recorded["early_fills_at"] == kst(DAY, 10).isoformat()
    assert _after_close_calls(world) == [("fills", "--date", DAY.isoformat())]


def test_manual_fills_retries_the_notice_without_another_broker_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """답을 보낼 함에 못 쓸 때 요청을 남기고, 다음 고리에서 답만 다시 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0)
    _paper_order_completed(world)
    assert world.folder.write_fills_request(kst(DAY, 9, 15))
    post = world.loop._folder.post_text
    tries = 0

    def flaky(text: str, **kwargs: object) -> None:
        nonlocal tries
        if "모의 체결을 확인했어요" in text:
            tries += 1
            if tries == 1:
                raise OSError("outbox unavailable")
        post(text, **kwargs)

    monkeypatch.setattr(world.loop._folder, "post_text", flaky)
    world.trading_at(kst(DAY, 9, 15))
    assert (world.folder.folder / ".fills_request.taking").exists()
    world.trading_at(kst(DAY, 9, 16))
    assert world.folder.take_fills_request() is None and tries == 2 and len(_after_close_calls(world)) == 1


@pytest.mark.parametrize("mode", ["together", "joins_running"])
def test_the_one_paper_fills_worker_serves_overlapping_requests_and_delays_close(tmp_path: Path, mode: str) -> None:
    """수동과 자동이 겹치면 한 번만 부르고 진행 중 마감 작업은 기다린다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    _paper_order_completed(world)
    pending: list[Callable[[], None]] = []
    world.loop._background = pending.append
    if mode == "together":
        assert world.folder.write_fills_request(kst(DAY, 9, 31))
    world.trading_at(kst(DAY, 9, 31))
    if mode == "joins_running":
        assert world.folder.write_fills_request(kst(DAY, 9, 31))
    assert not world.folder.write_fills_request(kst(DAY, 9, 32))
    assert world.days.read(DAY).order["early_fills_at"] == kst(DAY, 9, 31).isoformat()
    world.trading_at(kst(DAY, 16))
    assert len(pending) == 1 and _after_close_calls(world) == []
    pending.pop()()
    assert len(_after_close_calls(world)) == 1 and "모의 체결을 확인했어요" in world.texts()[-1]
    world.trading_at(kst(DAY, 16, 1))
    assert [entry[0] for entry in _after_close_calls(world)] == ["fills", "fills", "sync"]


@pytest.mark.parametrize("case", ["no_order", "old", "holiday", "fails"])
def test_unavailable_manual_fills_is_consumed_with_a_safe_answer(tmp_path: Path, case: str) -> None:
    """지난날, 휴장일, 주문 없음, 조회 실패는 직접 까닭을 알려 주되 명령 원문은 싣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0)
    if case == "fails":
        _paper_order_completed(world)
        world.commands.fills = [CommandResult(1, "raw output", "raw private error")]
    date = HOLIDAY if case == "holiday" else DAY
    sent = DAY - timedelta(days=1) if case == "old" else date
    assert world.folder.write_fills_request(kst(sent, 9, 9))
    world.trading_at(kst(date, 9, 10))
    note = world.texts()[-1]
    assert note.startswith("[모의매매]") and "raw" not in note
    assert len(_after_close_calls(world)) == (case == "fails")
    assert world.folder.take_fills_request() is None


def test_after_close_records_fills_then_uploads(tmp_path: Path) -> None:
    """개장 7시간 뒤(16:00)에 체결 적기, 그다음 올리기를 한 번 부르고, 장중에는 부르지 않으며 알림을 더하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    _ordered_day(world)
    world.at(kst(DAY, 15, 59))
    assert _after_close_calls(world) == []
    notices = world.texts()

    world.at(kst(DAY, 16))
    assert _after_close_calls(world) == [("fills", "--date", "2027-01-04", "--adjust-small-cash"), ("sync", "--alias", "모의1")]
    step = world.days.read(DAY).after_close
    assert step["status"] == "done" and step["attempts"] == 1 and step["fills"] == 0 and step["sync"] == 0
    assert world.days.read(DAY).order["status"] == "done"

    world.at(kst(DAY, 17))
    assert len(_after_close_calls(world)) == 2
    assert world.texts() == notices


def test_after_close_retries_after_a_network_failure(tmp_path: Path) -> None:
    """올리기가 통신 실패면 30분 뒤에 다시 하고, 이미 된 체결 적기는 다시 부르지 않는다. 되면 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.syncs = [NETWORK_DOWN, world.commands.syncs[0]]
    _ordered_day(world)
    notices = world.texts()

    world.at(kst(DAY, 16))
    step = world.days.read(DAY).after_close
    assert step["status"] == "pending" and step["attempts"] == 1
    assert "올리기: 종료 코드 1, stopped: NETWORK: cannot reach supabase" in step["detail"]
    world.at(kst(DAY, 16, 29))
    assert len(_after_close_calls(world)) == 2

    world.at(kst(DAY, 16, 30))
    assert _after_close_calls(world)[2:] == [("sync", "--alias", "모의1")]
    assert world.days.read(DAY).after_close["status"] == "done"
    assert world.texts() == notices


@pytest.mark.parametrize("export_code", [0, 1, None])
def test_after_close_publishes_paper_holdings_once_without_blocking_sync(tmp_path: Path, export_code: int | None) -> None:
    """체결이 끝난 뒤 한 번 보유를 맡기고, 보유의 실패와 이력의 재시도를 따로 기록한다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    output = tmp_path / "holdings" / "paper_holdings.json"
    world = World(tmp_path, approval_days=0, alias="모의1", paper_holdings_file=output)
    world.commands.holdings = CommandResult(export_code, "", "")
    world.commands.syncs = [NETWORK_DOWN, world.commands.syncs[0]]
    _ordered_day(world)
    world.at(kst(DAY, 15, 59))
    assert "paper-holdings" not in world.commands.names()

    start = len(world.commands.calls)
    world.at(kst(DAY, 16))
    assert world.commands.names()[start:] == ["fills", "paper-holdings", "check-session", "sync"]
    step = world.days.read(DAY).after_close
    status = "done" if export_code == 0 else "failed"
    assert step["holdings"] == status and step["status"] == "pending"

    world.at(kst(DAY, 16, 30))
    assert world.commands.names()[start:] == ["fills", "paper-holdings", "check-session", "sync", "sync"]
    step = world.days.read(DAY).after_close
    assert step["holdings"] == status and step["status"] == "done"
    assert step["fills"] == step["sync"] == 0


def test_after_close_waits_for_successful_fills_before_reading_paper_holdings(tmp_path: Path) -> None:
    """체결 기록이 실패한 시도에는 보유 조회를 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    world = World(tmp_path, approval_days=0, paper_holdings_file=tmp_path / "holdings" / "paper_holdings.json")
    world.commands.fills = [CommandResult(1, "", "stopped: BrokerError: down\n"), world.commands.fills[0]]
    _ordered_day(world)
    start = len(world.commands.calls)

    world.at(kst(DAY, 16))
    assert world.commands.names()[start:] == ["fills"]
    assert "holdings" not in world.days.read(DAY).after_close

    world.at(kst(DAY, 16, 30))
    assert world.commands.names()[start:] == ["fills", "fills", "paper-holdings"]
    assert world.days.read(DAY).after_close["holdings"] == "done"


def test_after_close_retries_the_fills_too(tmp_path: Path) -> None:
    """체결 적기가 실패해도 올리기는 부르고, 다음 시도에 체결 적기를 다시 부른다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.fills = [CommandResult(1, "", "stopped: BrokerError: down\n"), world.commands.fills[0]]
    _ordered_day(world)
    world.at(kst(DAY, 16))
    assert [args[0] for args in _after_close_calls(world)] == ["fills", "sync"]
    assert world.days.read(DAY).after_close["detail"] == "체결 적기: 종료 코드 1, stopped: BrokerError: down"
    world.at(kst(DAY, 16, 30))
    assert [args[0] for args in _after_close_calls(world)] == ["fills", "sync", "fills", "sync"]
    assert world.days.read(DAY).after_close["status"] == "done"


def test_signed_out_upload_tells_the_sign_in_command_once(tmp_path: Path) -> None:
    """로그인이 풀렸으면 다시 하지 않고 바로 한 번 알리며, 다시 로그인하는 명령을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.syncs = [SIGNED_OUT]
    _ordered_day(world)
    world.at(kst(DAY, 16))
    text = world.texts()[-1]
    assert text.startswith("[모의매매] 2027-01-04 투자 이력을 올리지 못했다: 회원 로그인이 풀렸다.")
    assert "run --rm --entrypoint python trading -m roboframework.trading sign-in --email <회원 이메일>" in text
    assert world.days.read(DAY).after_close["status"] == "failed"

    count = len(world.texts())
    for hour in (16, 17, 18, 21):
        world.at(kst(DAY, hour, 30))
    assert len(_after_close_calls(world)) == 2
    assert len(world.texts()) == count


def test_upload_config_error_is_not_retried(tmp_path: Path) -> None:
    """올리기가 설정 오류(2)면 다시 하지 않고 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.syncs = [CommandResult(2, "", "error: SUPABASE_URL is not set\n")]
    _ordered_day(world)
    world.at(kst(DAY, 16))
    world.at(kst(DAY, 16, 30))
    assert len(_after_close_calls(world)) == 2
    assert world.texts()[-1] == (
        "[모의매매] 2027-01-04 장 마감 뒤 기록을 마치지 못했다(1번 시도). 주문과 다음 날 매매는 그대로 한다.\n"
        "올리기: 종료 코드 2, error: SUPABASE_URL is not set"
    )


def test_failed_upload_is_told_once_a_day_even_after_a_restart(tmp_path: Path) -> None:
    """끝내 안 되면 네 번째 시도 뒤에 한 번만 알리고, 그 뒤와 다시 켠 뒤에는 부르지도 알리지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.syncs = [NETWORK_DOWN]
    _ordered_day(world)
    count = len(world.texts())
    for moment in (kst(DAY, 16), kst(DAY, 16, 30), kst(DAY, 17), kst(DAY, 17, 30)):
        world.at(moment)
    assert [args[0] for args in _after_close_calls(world)] == ["fills", "sync", "sync", "sync", "sync"]
    assert world.texts()[count:] == [
        "[모의매매] 2027-01-04 장 마감 뒤 기록을 마치지 못했다(4번 시도). 주문과 다음 날 매매는 그대로 한다.\n"
        "올리기: 종료 코드 1, stopped: NETWORK: cannot reach supabase"
    ]
    world.at(kst(DAY, 18))
    world.loop = TradingLoop(world.settings, world.commands, world.stop, clock=lambda: world.now)
    world.at(kst(DAY, 18, 30))
    assert len(_after_close_calls(world)) == 5
    assert len(world.texts()) == count + 1


@pytest.mark.parametrize("cause", ["journal", "broker", "network"])
def test_fills_of_a_wrong_account_do_not_promise_the_next_day(tmp_path: Path, cause: str) -> None:
    """틀린 계좌로 체결 적기가 실패하면 다음 날 매매가 그대로라고 하지 않는다. 글은 주문 구성 요소의 진짜 거절에서 얻는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    from roboframework.broker import AccountMode
    from roboframework.trading.fills import WrongAccountError, record_fills
    from roboframework.trading.journal import OrderJournal, other_account

    if cause == "journal":
        adopted = {"type": "adopted", "snapshot": {"mode": "live"}}
        error = f"stopped: {other_account([adopted], AccountMode.PAPER)}"
    elif cause == "broker":
        with pytest.raises(WrongAccountError) as refused:
            record_fills(
                OrderJournal(tmp_path), SimpleNamespace(mode=AccountMode.LIVE), day=DAY,  # type: ignore[arg-type]
                cost_model=KisCostModel.bankis(), at=kst(DAY, 16), account=AccountMode.PAPER)
        error = f"stopped: {refused.value}"
    else:
        error = "stopped: BrokerError: down"
    world = World(tmp_path, approval_days=0)
    world.commands.fills = [CommandResult(1, "", error + "\n")]
    _ordered_day(world)
    for moment in (kst(DAY, 16), kst(DAY, 16, 30), kst(DAY, 17), kst(DAY, 17, 30), kst(DAY, 18)):
        world.at(moment)
    assert [args[0] for args in _after_close_calls(world)] == ["fills"] * 4
    head, detail = world.texts()[-1].splitlines()
    is_wrong = cause != "network"
    assert ("그대로 한다" in head) is not is_wrong and ("고치지 않으면 다음 날 매매도 멈춘다" in head) is is_wrong
    assert detail == ("체결 적기: 주문 기록이나 증권사 연결이 정한 계좌의 것이 아니다" if is_wrong else f"체결 적기: 종료 코드 1, {error}")


def test_after_close_does_not_start_after_22(tmp_path: Path) -> None:
    """22:00 뒤에는 새로 시작하지 않는다. 한 번도 못 했으면 알리지 않고, 하다 남았으면 그때 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    (tmp_path / "late").mkdir()
    world = World(tmp_path, approval_days=0, alias="모의1")
    _ordered_day(world)
    count = len(world.texts())
    world.at(kst(DAY, 22))
    assert _after_close_calls(world) == [] and len(world.texts()) == count

    late = World(tmp_path / "late", approval_days=0, alias="모의1")
    late.commands.syncs = [NETWORK_DOWN]
    _ordered_day(late)
    late.at(kst(DAY, 21, 50))
    late.at(kst(DAY, 22, 20))
    assert len(_after_close_calls(late)) == 2
    assert "장 마감 뒤 기록을 마치지 못했다(1번 시도)" in late.texts()[-1]
    assert late.days.read(DAY).after_close["status"] == "failed"


def test_without_an_alias_only_the_fills_are_recorded(tmp_path: Path) -> None:
    """별칭이 없으면 올리기를 끄고 체결만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0)
    _ordered_day(world)
    world.at(kst(DAY, 16))
    assert _after_close_calls(world) == [("fills", "--date", "2027-01-04", "--adjust-small-cash")]
    step = world.days.read(DAY).after_close
    assert step["status"] == "done" and step["sync"] == "off"


def test_failed_upload_leaves_orders_and_the_next_day_alone(tmp_path: Path) -> None:
    """올리기가 실패하거나 서비스 안에서 예외가 나도 그날 주문 결과 알림은 이미 갔고, 다음 거래일은 그대로 돈다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.syncs = [SIGNED_OUT]
    _ordered_day(world)
    assert "주문 결과: done" in world.texts()[-1]
    world.at(kst(DAY, 16))
    assert world.days.read(DAY).order["status"] == "done"

    world.commands.sync_error = RuntimeError("boom")
    _ordered_day(world, NEXT_DAY)
    assert world.days.read(NEXT_DAY).order["status"] == "done"
    assert "주문 결과: done" in world.texts()[-1] and "2027-01-06" in world.texts()[-1]
    world.at(kst(NEXT_DAY, 16))  # 예외를 내지 않는다.
    assert world.days.read(NEXT_DAY).after_close is None
    world.commands.sync_error = None
    world.commands.syncs = [CommandResult(0, "", "")]
    world.at(kst(NEXT_DAY, 16, 30))
    assert world.days.read(NEXT_DAY).after_close["status"] == "done"


def test_a_day_without_orders_still_records_and_uploads(tmp_path: Path) -> None:
    """목표가 실패해 주문하지 않은 날에도 장 마감 뒤 체결 적기와 올리기를 한다.

    @doc: knowledge/semantic/design/Deploy.md#138-투자-이력-올리기
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.targets_code = 1
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 9, 1))
    assert "run" not in world.commands.names()
    world.at(kst(DAY, 16))
    assert [args[0] for args in _after_close_calls(world)] == ["fills", "sync"]
    assert world.days.read(DAY).after_close["status"] == "done"


# ---- 13.9 회원 로그인 확인 ----


def _session_calls(world: World) -> list[tuple[str, ...]]:
    return [args for _, args in world.commands.calls if args[0] == "check-session"]


def test_morning_session_check_runs_once_a_day_even_on_holidays(tmp_path: Path) -> None:
    """올리기가 켜졌으면 07:40에 한 번 확인하고, 휴장일에도 한 번 하며, 다시 켜도 되풀이하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.at(kst(DAY, 7, 30))
    assert _session_calls(world) == []
    world.at(kst(DAY, 7, 40))
    world.at(kst(DAY, 7, 45))
    assert len(_session_calls(world)) == 1
    world.at(kst(HOLIDAY, 7, 40))
    world.at(kst(HOLIDAY, 9, 1))
    assert len(_session_calls(world)) == 2
    assert [name for name in world.commands.names() if name != "check-session"] == ["targets"]
    again = TradingLoop(
        world.settings, world.commands, world.stop, clock=lambda: world.now,
        background=lambda work: work(),
    )
    again.tick()
    assert len(_session_calls(world)) == 2


def test_no_session_check_when_upload_is_off(tmp_path: Path) -> None:
    """올리기가 꺼졌으면(별칭 없음) 확인하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0)
    _ordered_day(world)
    world.at(kst(DAY, 16))
    assert _session_calls(world) == []


def test_session_check_runs_before_the_first_upload(tmp_path: Path) -> None:
    """장 마감 뒤 첫 시도에서 체결 적기 다음, 올리기 앞에 확인한다. 다시 하는 시도에서는 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    _ordered_day(world)
    world.commands.calls.clear()
    world.commands.syncs = [CommandResult(1, "", "network down\n"), CommandResult(0, "", "")]
    world.at(kst(DAY, 16))
    assert [args[0] for _, args in world.commands.calls] == ["fills", "check-session", "sync"]
    world.at(kst(DAY, 16, 30))
    assert [args[0] for _, args in world.commands.calls][3:] == ["sync"]
    assert world.days.read(DAY).after_close["session"] == "ok"


@pytest.mark.parametrize("status", ["needs_password", "wrong_password", "other_user", "signed_out_by_user"])
def test_human_work_skips_the_upload_without_a_second_notice(tmp_path: Path, status: str) -> None:
    """사람이 할 일이면 올리기를 부르지 않고 실패로 세지 않으며, 13.8의 로그인 알림을 겹쳐 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    _ordered_day(world)
    world.commands.session = CommandResult(0, json.dumps({"status": status}), "")
    before = len(world.texts())
    world.at(kst(DAY, 16))
    assert _after_close_calls(world) == [("fills", "--date", "2027-01-04", "--adjust-small-cash")]
    step = world.days.read(DAY).after_close
    assert step["status"] == "done" and step["sync"] == f"skipped: {status}"
    added = world.texts()[before:]
    assert len(added) == (0 if status == "signed_out_by_user" else 1)
    assert all("회원 로그인이 풀렸다" not in text for text in added)


def test_slow_session_check_does_not_delay_the_order(tmp_path: Path) -> None:
    """아침 확인이 끝나지 않아도(따로 된 스레드) 승인 요청과 주문은 제때 한다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    release = threading.Event()
    started = threading.Event()
    fake = world.commands

    def slow(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if args[0] == "check-session":
            started.set()
            release.wait(10)
        return fake(module, args, timeout, interruptible)

    world.loop = TradingLoop(world.settings, slow, world.stop, clock=lambda: world.now)
    try:
        world.at(kst(DAY, 7, 40))
        assert started.wait(5)
        world.at(kst(DAY, 9, 1))
        world.at(kst(DAY, 9, 1) + NEXT_TICK)
        assert world.days.read(DAY).order["status"] == "done"
        world.at(kst(DAY, 9, 2))  # 아직 도는 확인을 다시 띄우지 않는다
    finally:
        release.set()
    for _ in range(100):
        if _session_calls(world):
            break
        time_module.sleep(0.05)
    assert len(_session_calls(world)) == 1


def test_session_check_failure_keeps_trading(tmp_path: Path) -> None:
    """확인이 시간 한도를 넘거나 깨져도 주문과 올리기는 그대로 한다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.session = CommandResult(None, "", "")
    _ordered_day(world)
    world.at(kst(DAY, 16))
    assert world.days.read(DAY).order["status"] == "done"
    assert world.days.read(DAY).after_close["status"] == "done"
    assert _after_close_calls(world)[-1] == ("sync", "--alias", "모의1")


def _session_notices(world: World) -> list[str]:
    return [text for text in world.texts() if "투자 이력을 올릴 회원 계정" in text]


def test_after_close_waits_for_a_running_morning_check(tmp_path: Path) -> None:
    """저녁에 처음 켜 아침 확인이 도는 동안에는 장 마감 뒤 단계를 미루고, 같은 알림을 두 번 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    _ordered_day(world)
    (world.settings.trading_dir / "service" / "session.json").unlink()
    world.commands.calls.clear()
    world.commands.session = CommandResult(0, json.dumps({"status": "needs_password"}), "")
    before = len(_session_notices(world))
    waiting: list[Callable[[], None]] = []
    world.loop = TradingLoop(
        world.settings, world.commands, world.stop, clock=lambda: world.now, background=waiting.append
    )
    world.at(kst(DAY, 16))
    assert len(waiting) == 1 and _after_close_calls(world) == [] and _session_calls(world) == []
    assert world.days.read(DAY).after_close is None
    waiting.pop()()
    world.at(kst(DAY, 16) + timedelta(seconds=30))
    assert [args[0] for _, args in world.commands.calls] == ["check-session", "fills", "check-session"]
    step = world.days.read(DAY).after_close
    assert step["attempts"] == 1 and step["sync"] == "skipped: needs_password"
    assert len(_session_notices(world)) == before + 1
    world.at(kst(DAY, 16, 1))
    assert waiting == []


def test_morning_check_that_cannot_start_a_thread_keeps_the_loop(tmp_path: Path) -> None:
    """스레드를 띄우지 못해도 tick 밖으로 예외가 나가지 않고, 그날은 다시 띄우지 않으며 올리기 전 확인은 한다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    tries: list[int] = []

    def cannot_start(work: Callable[[], None]) -> None:
        tries.append(1)
        raise RuntimeError("can't start new thread")

    world.loop = TradingLoop(
        world.settings, world.commands, world.stop, clock=lambda: world.now, background=cannot_start
    )
    world.at(kst(DAY, 7, 40))
    world.at(kst(DAY, 7, 41))
    assert tries == [1] and not world.loop._checking.is_set()
    world.at(kst(DAY, 9, 1))
    world.at(kst(DAY, 9, 1) + NEXT_TICK)
    assert world.days.read(DAY).order["status"] == "done"
    world.at(kst(DAY, 16))
    assert _session_calls(world) == [("check-session", "--json")]
    assert world.days.read(DAY).after_close["status"] == "done"


def test_stopped_session_checks_are_done_again(tmp_path: Path) -> None:
    """멈춤 신호에 끊긴 아침 확인과 올리기 전 확인은 한 것으로 세지 않고 다음에 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    world = World(tmp_path, approval_days=0, alias="모의1")
    world.commands.session = CommandResult(None, "", "")
    world.stop.set()
    world.at(kst(DAY, 7, 40))
    world.stop.clear()
    world.commands.session = CommandResult(0, '{"status": "ok"}', "")
    world.at(kst(DAY, 7, 41))
    assert len(_session_calls(world)) == 2
    _ordered_day(world)
    world.commands.calls.clear()
    world.commands.session = CommandResult(None, "", "")
    world.stop.set()
    world.at(kst(DAY, 16))
    assert world.days.read(DAY).after_close is None
    world.stop.clear()
    world.commands.session = CommandResult(0, '{"status": "ok"}', "")
    world.at(kst(DAY, 16) + timedelta(seconds=30))
    assert [args[0] for _, args in world.commands.calls] == ["fills", "check-session", "fills", "check-session", "sync"]
    step = world.days.read(DAY).after_close
    assert step["status"] == "done" and step["attempts"] == 1 and step["session"] == "ok"



# ---- I75 묵은 종가로 거부된 날 ----


def _close(world: World, day: date) -> None:
    from decimal import Decimal

    from roboframework.storage import IndexCloseStore

    IndexCloseStore(world.targets_settings.data_dir).update(Market.KR, "KOSPI", {day: Decimal("2500")})


def _stale_morning(world: World) -> None:
    _close(world, date(2026, 12, 30))
    world.commands.targets_code, world.commands.targets_reason = 5, "stale_calendar"
    world.at(kst(DAY, 7, 30))


def _waiting_texts(world: World) -> list[str]:
    return [text for text in world.texts() if "종가를 기다리는 중" in text]


def test_close_arriving_after_the_refusal_still_trades_once(tmp_path: Path) -> None:
    """07:30에 거부된 뒤 종가가 오면 그날 목표를 받아 한 번 묻고 한 번 주문한다. 기다림은 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    _stale_morning(world)
    world.at(kst(DAY, 7, 31))
    world.at(kst(DAY, 8))
    assert len(_waiting_texts(world)) == 1
    assert "08:30까지 오면 목표를 다시 만든다" in _waiting_texts(world)[0]
    assert world.days.read(DAY).targets is None and world.outbox()[-1]["kind"] == "text"
    again = TradingLoop(world.settings, world.commands, world.stop, clock=lambda: world.now,
                        background=lambda work: work())
    world.loop = again
    world.at(kst(DAY, 8, 5))
    assert len(_waiting_texts(world)) == 1  # 다시 켜도 되풀이하지 않는다

    _close(world, date(2026, 12, 31))
    world.commands.targets_code = 0
    world.at(kst(DAY, 8, 10))
    assert world.commands.names().count("targets") == 2
    assert world.commands.names().count("dry-run") == 1
    world.answer("approved")
    world.at(kst(DAY, 8, 11))
    world.at(kst(DAY, 9, 1))
    world.at(kst(DAY, 9, 2))
    assert world.commands.names().count("dry-run") == 1 and world.commands.names().count("run") == 1
    assert [item["kind"] for item in world.outbox()].count("confirmation") == 1
    assert world.days.read(DAY).order["status"] == "done"


def test_close_that_never_arrives_skips_the_day_with_the_reason(tmp_path: Path) -> None:
    """마지막 시각까지 종가가 오지 않으면 목표 서비스가 실패로 바꾸고, 매매 서비스는 까닭을 알리고 그날을 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    _stale_morning(world)
    world.at(kst(DAY, 8, 29))
    world.at(kst(DAY, 8, 30))
    world.at(kst(DAY, 9, 1))
    state = world.days.read(DAY)
    assert state.targets["status"] == "failed" and "08:30까지 직전 거래일의 종가가 오지 않음" in state.targets["detail"]
    assert any("목표를 만들지 못해 오늘은 주문하지 않는다" in text for text in world.texts())
    assert "dry-run" not in world.commands.names() and "run" not in world.commands.names()


def test_close_near_the_approval_deadline_is_asked_before_the_open(tmp_path: Path) -> None:
    """마지막 시각 바로 전에 오면 확인 요청을 보내고, 만료(개장)는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    _stale_morning(world)
    _close(world, date(2026, 12, 31))
    world.commands.targets_code = 0
    world.at(kst(DAY, 8, 29))
    confirmation = [item for item in world.outbox() if item["kind"] == "confirmation"]
    assert len(confirmation) == 1 and confirmation[0]["expires_at"] == kst(DAY, 9).isoformat()


def test_other_target_failures_still_stop_the_day(tmp_path: Path) -> None:
    """묵은 종가가 아닌 실패는 지금처럼 그날을 멈추고 기다린다고 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    _close(world, date(2026, 12, 30))
    world.commands.targets_code, world.commands.targets_reason = 4, "stale_quotes"
    world.at(kst(DAY, 7, 30))
    assert world.days.read(DAY).targets["status"] == "failed"
    assert _waiting_texts(world) == []


def test_waiting_without_a_deadline_text_is_still_safe(tmp_path: Path) -> None:
    """마지막 시각을 읽을 수 없는 기다림도 주문하지 않고, 건너뛰기 기준에 그날을 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    path = result_path(world.settings.targets_dir, DAY)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"day": DAY.isoformat(), "status": "waiting", "detail": "stale_calendar: x"}))
    world.trading_at(kst(DAY, 7, 31))
    assert "마지막 시각까지 오면" in _waiting_texts(world)[0]
    world.trading_at(kst(DAY, 9, 30))
    assert world.days.read(DAY).targets == {"status": "failed", "detail": "not arrived"}
    assert "run" not in world.commands.names()


def test_waiting_for_adjusted_prices_names_them(tmp_path: Path) -> None:
    """목표 서비스가 수정주가를 기다리면(`stale_adjusted`) 알림이 그것을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    world = World(tmp_path)
    path = result_path(world.settings.targets_dir, DAY)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "day": DAY.isoformat(), "status": "waiting", "reason": "stale_adjusted", "detail": "stale_adjusted: x",
        "retry_until": kst(DAY, 8, 30).isoformat(),
    }))  # fmt: skip
    world.trading_at(kst(DAY, 7, 31))
    assert world.texts() == ["[모의매매] 2027-01-04 마지막 날의 수정주가를 기다리는 중이다. 08:30까지 오면 목표를 다시 만든다: stale_adjusted: x"]


# ---- 자동 투자 스위치(13.10) ----

AUTO_OFF_NOTICE = "자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다."


def _auto_off_dry_run() -> CommandResult:
    return CommandResult(4, "auto trading: off\n", "auto trading is off; no orders today\n")


def test_auto_off_dry_run_ends_the_day_without_asking(tmp_path: Path) -> None:
    """시험 회차가 4이면 확인 요청 없이 그날을 끝내고 한 번 알린다. 목표와 장 마감 뒤 단계는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    world.commands.dry_run = _auto_off_dry_run()
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))

    assert world.commands.names() == ["targets", "dry-run"]
    assert world.outbox() == [{"kind": "text", "text": f"[모의매매] 2027-01-04 {AUTO_OFF_NOTICE}"}]
    state = world.days.read(DAY)
    assert state.confirmation == {"status": "auto_off"}
    assert (state.order["status"], state.order["detail"]) == ("skipped", "auto_off")
    assert state.auto_off and state.is_over
    assert "auto_off_told" in state.notices

    world.at(kst(DAY, 8, 30))
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "dry-run"]
    assert len(world.outbox()) == 1

    world.at(kst(DAY, 16))
    assert world.commands.names() == ["targets", "dry-run", "fills"]


def test_turning_on_after_an_auto_off_dry_run_does_not_order(tmp_path: Path) -> None:
    """시험 회차가 4였던 날은 도중에 다시 켜도(스위치가 켜짐, 시험 회차가 성공할 상태) 진짜 회차를 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    world.commands.dry_run = _auto_off_dry_run()
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))

    world.commands.dry_run = CommandResult(0, "", "")
    world.folder.write_auto_request(AutoRequest(enabled=True, reason=None, requested_at=world.now))
    world.answer("approved")
    for moment in (kst(DAY, 8, 1), kst(DAY, 9), kst(DAY, 9, 1), kst(DAY, 9, 10)):
        world.at(moment)

    assert "run" not in world.commands.names()
    assert world.days.read(DAY).order["detail"] == "auto_off"


def test_auto_off_order_round_is_not_a_failure(tmp_path: Path) -> None:
    """승인이 필요 없는 날 진짜 회차가 4이고 낸 주문이 없으면, 주문 결과 대신 꺼짐 알림 하나만 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)
    world.commands.order_code = 4
    world.commands.orders = []
    for moment in (kst(DAY, 7, 30), kst(DAY, 9, 1), kst(DAY, 9, 5)):
        world.at(moment)

    assert world.commands.names() == ["targets", "run"]
    assert world.texts() == [f"[모의매매] 2027-01-04 {AUTO_OFF_NOTICE}\n오늘은 다시 켜도 주문하지 않아요."]
    order = world.days.read(DAY).order
    assert (order["status"], order["exit_code"], order["detail"]) == ("done", 4, "auto_off")


def test_auto_off_after_approval_reports_the_orders_already_placed(tmp_path: Path) -> None:
    """승인 뒤 진짜 회차 도중에 꺼져(4) 낸 주문이 있으면, 꺼져 남은 주문을 내지 않았다는 말과 함께 낸 주문을 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    world.commands.order_code = 4
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    world.at(kst(DAY, 9, 1))

    text = world.texts()[-1]
    assert text.startswith("[모의매매] 2027-01-04 자동 투자가 꺼져 남은 주문을 내지 않았다.\n")
    assert "주문 결과: auto_off (종료 코드 4)" in text
    assert "주문 005930 buy 3: filled" in text
    state = world.days.read(DAY)
    assert state.order["detail"] == "auto_off" and "auto_off_told" in state.notices


def _trading_days(start: date, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if day.weekday() < 5 and day != HOLIDAY:
            days.append(day)
        day += timedelta(days=1)
    return days


def _run_day(world: World, day: date) -> None:
    for moment in (kst(day, 7, 30), kst(day, 9, 1), kst(day, 9, 5)):
        world.at(moment)


def test_auto_off_is_told_on_the_first_day_and_then_weekly(tmp_path: Path) -> None:
    """꺼진 채로 며칠이 지나면 끈 첫날과 그 뒤 7일마다 한 번만 알린다. 목표가 실패한 날은 건너뛰고 센다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)
    world.commands.order_code = 4
    world.commands.orders = []
    told: list[date] = []
    for day in _trading_days(DAY, 12):
        world.commands.targets_code = 3 if day == date(2027, 1, 7) else 0
        before = len(world.texts())
        _run_day(world, day)
        if any(AUTO_OFF_NOTICE in text for text in world.texts()[before:]):
            told.append(day)

    assert told == [date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)]


def test_auto_off_is_told_again_after_it_was_on(tmp_path: Path) -> None:
    """켜진 날(주문한 날)이 끼면 다시 끈 첫날로 보아 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)
    first, on_day, again = _trading_days(DAY, 3)
    world.commands.order_code = 4
    world.commands.orders = []
    _run_day(world, first)
    world.commands.order_code = 0
    _run_day(world, on_day)
    world.commands.order_code = 4
    before = len(world.texts())
    _run_day(world, again)

    assert world.texts()[before:] == [f"[모의매매] {again} {AUTO_OFF_NOTICE}\n오늘은 다시 켜도 주문하지 않아요."]
    assert world.days.last_auto_off_notice(again) is None
    assert world.days.last_auto_off_notice(on_day) == first


def _switch(world: World) -> dict:
    return json.loads((world.settings.trading_dir / "auto_trading.json").read_text())


def test_telegram_request_turns_the_switch_off_and_on(tmp_path: Path) -> None:
    """텔레그램 폴더의 요청을 tick마다 스위치에 옮기고(쉬는 날, 07:30 전에도) 결과를 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    world.now = kst(HOLIDAY, 6)
    world.folder.write_auto_request(AutoRequest(enabled=False, reason="연말 휴가", requested_at=world.now))
    world.trading_at(kst(HOLIDAY, 6) + timedelta(seconds=30))

    switch = _switch(world)
    assert (switch["enabled"], switch["changed_by"], switch["reason"]) == (False, "telegram", "연말 휴가")
    assert world.texts() == ["[자동 투자] 껐다(까닭: 연말 휴가)."]
    assert world.folder.peek_auto_request() is None
    assert not (world.settings.telegram_dir / "auto_request.json").exists()

    world.folder.write_auto_request(AutoRequest(enabled=False, reason=None, requested_at=world.now))
    world.trading_at(kst(HOLIDAY, 6, 1))
    world.folder.write_auto_request(AutoRequest(enabled=True, reason=None, requested_at=world.now))
    world.trading_at(kst(HOLIDAY, 6, 2))
    world.trading_at(kst(HOLIDAY, 6, 3))

    assert world.texts()[1:] == ["[자동 투자] 이미 꺼져 있다.", "[자동 투자] 켰다."]
    assert _switch(world)["enabled"] is True


def test_broken_telegram_request_is_removed_and_told(tmp_path: Path) -> None:
    """읽지 못하는 요청은 바꾸지 않고 지우며 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    (world.settings.telegram_dir / "auto_request.json").write_text("{broken")
    world.trading_at(kst(DAY, 6, 12))

    assert not (world.settings.trading_dir / "auto_trading.json").exists()
    assert world.texts()[0].startswith("[자동 투자] 요청 파일을 읽지 못해 지웠다.")
    assert not (world.settings.telegram_dir / "auto_request.json").exists()
    assert not (world.settings.telegram_dir / ".auto_request.taking").exists()


def test_late_off_is_applied_before_the_order(tmp_path: Path) -> None:
    """서비스가 꺼져 있던 동안 둔 오래된 끄기도 버리지 않고, 같은 tick에 회차를 부르기 앞에 적용한 뒤 늦었다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.folder.write_auto_request(AutoRequest(enabled=False, reason="휴가", requested_at=kst(DAY, 6)))
    world.commands.order_code = 4  # 주문 명령은 꺼진 스위치를 보고 4를 낸다
    world.commands.orders = []
    seen: list[bool] = []
    inner = world.loop._run_module

    def run_module(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if args[0] == "run":
            seen.append(_switch(world)["enabled"])
        return inner(module, args, timeout, interruptible)

    world.loop._run_module = run_module
    world.at(kst(DAY, 9, 1))
    world.at(kst(DAY, 9, 1) + NEXT_TICK)
    assert seen == [False]

    assert _switch(world)["enabled"] is False
    texts = world.texts()
    assert texts[0] == "[자동 투자] 요청이 늦게 닿았지만(01-04 06:00) 껐다(까닭: 휴가)."
    # 회차보다 스위치가 먼저 바뀌었다.
    assert world.commands.names() == ["targets", "run"]
    assert world.days.read(DAY).auto_off


def test_old_on_does_not_undo_an_app_off(tmp_path: Path) -> None:
    """앱에서 끈 뒤에 닿은, 그보다 앞서 보낸 켜기는 적용하지 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    (world.settings.trading_dir / "auto_trading.json").write_text(
        json.dumps({"enabled": False, "changed_at": kst(DAY, 6, 5).isoformat(), "changed_by": "app", "reason": None})
    )
    world.folder.write_auto_request(AutoRequest(enabled=True, reason=None, requested_at=kst(DAY, 6, 4)))
    world.trading_at(kst(DAY, 6, 6))

    assert _switch(world)["enabled"] is False
    assert world.texts() == ["[자동 투자] 켜기 요청(01-04 06:04)보다 뒤에 앱에서 바꿔 켜지 않았다."]
    assert not (world.settings.telegram_dir / ".auto_request.taking").exists()


@pytest.mark.parametrize(
    ("sent", "text"),
    [
        (kst(DAY, 5, 0), "[자동 투자] 켜기 요청이 늦게 닿아(01-04 05:00) 켜지 않았다. 다시 보낸다."),
        (kst(DAY, 6, 3), "[자동 투자] 켜기 요청의 시각이 미래라 켜지 않았다."),
    ],
)
def test_on_sent_while_the_bot_was_down_or_from_the_future_is_skipped(tmp_path: Path, sent: datetime, text: str) -> None:
    """봇이 꺼진 동안 보낸 켜기(보낸 시각이 10분보다 오래됨)와 미래 시각의 켜기는 적용하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    (world.settings.trading_dir / "auto_trading.json").write_text(
        json.dumps({"enabled": False, "changed_at": kst(DAY, 4).isoformat(), "changed_by": "telegram", "reason": None})
    )
    world.folder.write_auto_request(AutoRequest(enabled=True, reason=None, requested_at=sent))
    world.trading_at(kst(DAY, 6, 1))

    assert _switch(world)["enabled"] is False
    assert world.texts() == [text]


def test_off_left_after_a_crash_is_applied_next_tick(tmp_path: Path) -> None:
    """옮긴 뒤 죽어 남은 `.auto_request.taking`의 끄기는 다음 tick에 먼저 적용하고, 새 요청은 그다음 tick이다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)
    world.folder.write_auto_request(AutoRequest(enabled=False, reason="먼저", requested_at=kst(DAY, 6)))
    assert world.folder.take_auto_request() is not None  # 옮겼고, 여기서 죽었다
    world.folder.write_auto_request(AutoRequest(enabled=False, reason="나중", requested_at=kst(DAY, 6, 1)))

    world.trading_at(kst(DAY, 6, 2))
    assert _switch(world)["reason"] == "먼저"
    assert (world.settings.telegram_dir / "auto_request.json").exists()
    world.trading_at(kst(DAY, 6, 3))
    assert world.texts() == ["[자동 투자] 껐다(까닭: 먼저).", "[자동 투자] 이미 꺼져 있다."]
    assert not (world.settings.telegram_dir / ".auto_request.taking").exists()


def test_unwritable_off_is_kept_and_told_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """스위치를 쓰지 못한 끄기는 지우지 않고 다시 하며, 한 번만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    import roboframework.services.trading as trading
    from roboframework.trading.auto_switch import AutoSwitchError

    def refuse(*args: object, **kwargs: object) -> None:
        raise AutoSwitchError("unwritable", "auto_trading.json cannot be written: PermissionError")

    world = World(tmp_path)
    monkeypatch.setattr(trading, "set_auto_switch", refuse)
    world.folder.write_auto_request(AutoRequest(enabled=False, reason=None, requested_at=kst(DAY, 6)))
    world.trading_at(kst(DAY, 6, 1))
    world.trading_at(kst(DAY, 6, 2))
    assert len(world.texts()) == 1 and world.texts()[0].startswith("[자동 투자] 끄지 못했다.")
    assert (world.settings.telegram_dir / ".auto_request.taking").exists()

    monkeypatch.undo()
    world.trading_at(kst(DAY, 6, 3))
    assert _switch(world)["enabled"] is False
    assert not (world.settings.telegram_dir / ".auto_request.taking").exists()


def test_telegram_cannot_turn_on_a_live_account(tmp_path: Path) -> None:
    """실전 계좌에서 켜는 요청은 바꾸지 않고 까닭을 알린다(S43).

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, mode="live")
    (world.settings.trading_dir / "auto_trading.json").write_text(
        json.dumps({"enabled": False, "changed_at": "2027-01-01T00:00:00+00:00", "changed_by": "app", "reason": None})
    )
    world.now = kst(DAY, 6)
    world.folder.write_auto_request(AutoRequest(enabled=True, reason=None, requested_at=world.now))
    world.trading_at(kst(DAY, 6, 1))

    assert world.texts()[0].startswith("[자동 투자] 바꾸지 못했다: ")
    assert _switch(world)["enabled"] is False


def _refuse_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    import roboframework.services.trading as trading
    from roboframework.trading.auto_switch import AutoSwitchError

    def refuse(*args: object, **kwargs: object) -> None:
        raise AutoSwitchError("unwritable", "auto_trading.json cannot be written: PermissionError")

    monkeypatch.setattr(trading, "set_auto_switch", refuse)


@pytest.mark.parametrize("approval_days", [3, 0])
def test_unwritten_off_blocks_asking_and_ordering_then_skips_the_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approval_days: int
) -> None:
    """받은 끄기를 스위치에 쓰지 못하는 동안 확인 요청과 주문을 부르지 않고, 개장 30분 뒤에 그날을 건너뛰며 알린다. 장 마감 뒤 단계는 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=approval_days)
    _refuse_switch(monkeypatch)
    world.folder.write_auto_request(AutoRequest(enabled=False, reason=None, requested_at=kst(DAY, 7)))
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 8, 30), kst(DAY, 9, 1), kst(DAY, 9, 10)):
        world.at(moment)
    assert world.commands.names() == ["targets"]
    assert world.outbox() and all(item["kind"] == "text" for item in world.outbox())

    world.at(kst(DAY, 9, 30))
    state = world.days.read(DAY)
    assert state.order == {"status": "skipped", "detail": "auto_off_unwritten"}
    assert world.texts()[-1].startswith("[모의매매] 2027-01-04 받은 자동 투자 끄기를 스위치에 쓰지 못한 채")
    world.at(kst(DAY, 16))
    assert world.commands.names() == ["targets", "fills"]


def test_order_goes_on_once_the_off_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """쓰지 못하던 끄기가 풀려 스위치에 쓰이면 평소대로 잇는다(회차는 꺼진 스위치를 보고 4로 끝난다).

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)
    _refuse_switch(monkeypatch)
    world.folder.write_auto_request(AutoRequest(enabled=False, reason=None, requested_at=kst(DAY, 7)))
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets"]

    monkeypatch.undo()
    world.commands.order_code, world.commands.orders = 4, []
    world.at(kst(DAY, 9, 2))
    world.at(kst(DAY, 9, 2) + NEXT_TICK)
    assert _switch(world)["enabled"] is False
    assert world.commands.names() == ["targets", "run"]
    assert world.days.read(DAY).auto_off


def test_request_that_cannot_be_taken_blocks_the_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """요청 파일을 가져오지 못한 tick에는 확인 요청을 부르지 않고, 처음 막혔을 때 한 번만 사실대로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path)

    def broken(self: object) -> None:
        raise PermissionError("telegram folder")

    world.at(kst(DAY, 7, 30))
    monkeypatch.setattr(TelegramFolder, "take_auto_request", broken)
    world.at(kst(DAY, 7, 40))
    world.at(kst(DAY, 8))
    world.at(kst(DAY, 8, 1))
    assert world.commands.names() == ["targets"]
    told = [text for text in world.texts() if "자동 투자 요청을 읽지 못해" in text]
    assert told == [
        "[모의매매] 자동 투자 요청을 읽지 못해 풀릴 때까지 확인 요청과 주문을 부르지 않는다. "
        "텔레그램 폴더의 권한을 본다: 요청 파일을 가져오지 못함(PermissionError)"
    ]
    assert not any("끄기" in text for text in world.texts())

    monkeypatch.undo()
    world.at(kst(DAY, 8, 2))
    assert world.commands.names() == ["targets", "dry-run"]


def test_unreadable_request_until_the_deadline_skips_the_day_with_the_true_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """요청 파일을 끝내 가져오지 못하면 개장 30분 뒤에 건너뛰고, 끄기를 받았다고 말하지 않는다. 다시 막히면 또 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """
    world = World(tmp_path, approval_days=0)

    def broken(self: object) -> None:
        raise PermissionError("telegram folder")

    monkeypatch.setattr(TelegramFolder, "take_auto_request", broken)
    for moment in (kst(DAY, 7, 30), kst(DAY, 9, 1), kst(DAY, 9, 30)):
        world.at(moment)
    assert world.commands.names() == ["targets"]
    assert world.days.read(DAY).order == {"status": "skipped", "detail": "auto_request_unreadable"}
    last = world.texts()[-1]
    assert last.startswith("[모의매매] 2027-01-04 자동 투자 요청을 읽지 못해 개장 30분 뒤가 지나")
    assert "끄기" not in last

    monkeypatch.undo()
    world.trading_at(kst(DAY, 10))
    monkeypatch.setattr(TelegramFolder, "take_auto_request", broken)
    before = len(world.texts())
    world.trading_at(kst(DAY, 10, 1))
    world.trading_at(kst(DAY, 10, 2))
    assert len([t for t in world.texts()[before:] if "자동 투자 요청을 읽지 못해" in t]) == 1


# ---- 13.5.2 아침 목록 ----


def _bot_sends_lists(world: World) -> None:
    """봇처럼 보낼 함의 아침 목록을 보냈다고 표시하고 지운다."""
    for item in world.folder.outbox():
        if item.content and item.content["kind"] == "order_list":
            world.folder.write_list_sent(item.content["request_id"], sent_at=world.now)
            world.folder.remove(item)


def test_list_day_sends_the_list_without_buttons_and_orders(tmp_path: Path) -> None:
    """승인이 필요 없는 날 08:00에 버튼 없는 목록(주문 목록과 요약)을 두고, 답을 기다리지 않고 09:01에 그대로 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 7, 59))
    assert world.commands.names() == ["targets"]
    world.at(kst(DAY, 8))
    (item,) = world.lists()
    assert item["request_id"] == "list-2027-01-04" and item["expires_at"] == kst(DAY, 9).isoformat()
    listing, summary = item["texts"]
    assert listing.startswith("[모의매매] 2027-01-04 주문 목록 (매도 0, 매수 1)")
    lines = summary.splitlines()
    assert lines[0] == "[모의매매] 2027-01-04 오늘은 이렇게 주문해요. 답이 없으면 개장 1분 뒤에 이대로 주문해요."
    assert lines[1] == "주문 시각: 09:01"
    assert lines[-2] == "아직 글로는 바꿀 수 없어요."
    assert "/halt(/resume까지 이어져요)" in lines[-1] and "/auto off(주문 전에 닿으면 오늘 주문도 멈추고" in lines[-1]
    assert "승인" not in summary and "글로 적어" not in summary and "계좌번호" not in summary
    preview = world.settings.trading_dir / "service" / "previews" / "2027-01-04-list-2027-01-04.json"
    assert world.commands.calls[1][1][-1] == str(preview)
    assert world.days.read(DAY).confirmation["kind"] == "order_list"
    assert not any(content["kind"] == "confirmation" for content in world.outbox())

    _bot_sends_lists(world)
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "dry-run", "run"]
    result = world.texts()[-1]
    assert result.startswith("[모의매매] 2027-01-04 주문 결과: done") and "아침 목록" not in result
    assert world.days.read(DAY).approval is None


def test_restart_does_not_send_the_list_twice(tmp_path: Path) -> None:
    """같은 날 다시 켜도 목록이 두 번 가지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    restarted = TradingLoop(world.settings, world.commands, world.stop, clock=lambda: world.now)
    world.now = kst(DAY, 8, 5)
    restarted.tick()
    assert len(world.lists()) == 1 and world.commands.names() == ["targets", "dry-run"]


def test_unsent_list_still_orders_and_says_so(tmp_path: Path) -> None:
    """봇이 개장까지 목록을 보내지 못했으면(보낸 표시 없음) 그대로 주문하고 결과 알림의 첫 줄에 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    assert world.commands.names() == ["targets", "dry-run", "run"]
    lines = world.texts()[-1].splitlines()
    assert lines[0] == "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요."
    assert lines[1].startswith("주문 결과: done (종료 코드 0)")


@pytest.mark.parametrize("problem", ["dry_run", "preview", "unknown_mode"])
def test_list_that_cannot_be_made_still_orders(tmp_path: Path, problem: str) -> None:
    """시험 회차 실패, 읽을 수 없는 미리 보기, 모르는 계좌 종류면 목록 없이 그대로 주문하고 까닭을 결과 알림에 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0, mode=None if problem == "unknown_mode" else "paper")
    if problem == "dry_run":
        world.commands.dry_run = CommandResult(1, "", "stopped: BrokerError: down\n")
    if problem == "preview":
        world.commands.writes_preview = False
    for moment in (kst(DAY, 7, 30), kst(DAY, 8)):
        world.at(moment)
    assert world.lists() == [] and world.texts() == []
    state = world.days.read(DAY)
    assert state.confirmation["status"] == "list_failed" and not state.is_over
    world.at(kst(DAY, 9, 1))
    assert world.commands.names()[-1] == "run"
    lines = world.texts()[-1].splitlines()
    assert lines[0].endswith("2027-01-04 아침 목록을 보내지 못한 채 주문했어요.")
    assert lines[1].startswith("까닭: ") and lines[2].startswith("주문 결과: done")


def test_auto_off_list_day_sends_no_list_and_no_order(tmp_path: Path) -> None:
    """자동 투자가 꺼진 날은 목록을 보내지 않고 승인하는 날과 같이 그날을 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.commands.dry_run = CommandResult(4, "", "stopped: AUTO_OFF\n")
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    assert world.lists() == [] and world.commands.names() == ["targets", "dry-run"]
    assert world.days.read(DAY).order["detail"] == "auto_off"
    assert "자동 투자가 꺼져 있어" in world.texts()[-1]


def test_list_on_a_late_opening_day(tmp_path: Path) -> None:
    """늦게 여는 날(10:00)에도 목록은 08:00에 가고, 만료는 10:00, 주문 시각은 10:01이다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    late = {"2027": {"holidays": [], "late_open": {"2027-01-04": "10:00"}}}
    world = World(tmp_path, approval_days=0, holidays=late)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    (item,) = world.lists()
    assert item["expires_at"] == kst(DAY, 10).isoformat()
    assert item["texts"][-1].splitlines()[1] == "주문 시각: 10:01"
    _bot_sends_lists(world)
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "dry-run"]
    world.at(kst(DAY, 10, 1))
    assert world.commands.names() == ["targets", "dry-run", "run"]


def test_list_too_late_is_not_sent(tmp_path: Path) -> None:
    """개장 뒤에 켜져 목록을 만들면 보내지 않고 주문하며 그렇다고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    world.trading_at(kst(DAY, 9, 1))
    assert world.lists() == []
    assert world.days.read(DAY).confirmation == {"status": "skipped", "detail": "too late"}
    # 시험 회차를 부르지 않고 늦음만 적은 tick이므로 같은 tick에서 주문한다.
    assert world.commands.names() == ["targets", "run"]
    assert world.texts()[-1].splitlines()[:2] == [
        "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요.",
        "까닭: 개장이 지나 만들지 않음",
    ]


def test_approval_day_is_unchanged_by_the_list(tmp_path: Path) -> None:
    """승인하는 날은 버튼 있는 확인 요청만 가고 목록은 가지 않으며, 결과 알림에 목록의 줄이 없다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    assert world.lists() == [] and world.outbox()[-1]["kind"] == "confirmation"
    world.answer("approved")
    world.at(kst(DAY, 9, 1))
    assert world.texts()[-1].startswith("[모의매매] 2027-01-04 주문 결과: done")


def _slow_dry_run(world: World, *, until: datetime | None, code: int | None, during=None) -> list[float]:
    """시험 회차가 시간이 흐르게 한다. `until`이 없으면 받은 한도만큼 흐른다. 받은 한도를 돌려줄 목록에 적는다."""
    timeouts: list[float] = []
    inner = world.loop._run_module

    def run_module(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if "--dry-run" not in args:
            return inner(module, args, timeout, interruptible)
        timeouts.append(timeout)
        if during is not None:
            during()
        world.now = until if until is not None else world.now + timedelta(seconds=timeout)
        if code is None:
            return CommandResult(None, "", "")
        return inner(module, args, timeout, interruptible)

    world.loop._run_module = run_module
    return timeouts


def test_stalled_list_dry_run_is_cut_at_five_minutes_and_orders_on_time(tmp_path: Path) -> None:
    """목록 날의 시험 회차가 멈추면 5분에 끊고 목록 없이 적은 뒤, 그 tick에서는 주문하지 않고 09:01에 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    timeouts = _slow_dry_run(world, until=None, code=None)
    world.at(kst(DAY, 8))
    assert timeouts == [300.0] and world.now == kst(DAY, 8, 5)
    state = world.days.read(DAY)
    assert state.confirmation == {"status": "list_failed", "detail": "시험 회차가 시간 한도 안에 끝나지 않음"}
    assert world.lists() == [] and world.commands.names() == ["targets"] and state.order is None
    world.at(kst(DAY, 8, 5) + NEXT_TICK)
    assert world.commands.names() == ["targets"]
    world.at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "run"]
    lines = world.texts()[-1].splitlines()
    assert lines[:2] == [
        "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요.",
        "까닭: 시험 회차가 시간 한도 안에 끝나지 않음",
    ]


def test_list_dry_run_never_runs_past_the_opening(tmp_path: Path) -> None:
    """개장 2분 전에 시작한 목록의 시험 회차는 한도가 2분이다(개장을 넘지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    timeouts = _slow_dry_run(world, until=None, code=None)
    world.trading_at(kst(DAY, 8, 58))
    assert timeouts == [120.0] and world.now == kst(DAY, 9)
    assert world.commands.names() == ["targets"]
    world.trading_at(kst(DAY, 9, 1))
    assert world.commands.names() == ["targets", "run"]


def test_list_dry_run_that_ends_after_the_opening_is_not_sent(tmp_path: Path) -> None:
    """시험 회차가 개장을 넘겨 끝나면 목록을 보내지 않고, 같은 tick에서 주문하지 않으며 다음 tick에 주문하고 까닭을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    _slow_dry_run(world, until=kst(DAY, 9, 5), code=0)
    world.at(kst(DAY, 8))
    assert world.lists() == [] and world.commands.names() == ["targets", "dry-run"]
    assert world.days.read(DAY).confirmation == {"status": "skipped", "detail": "too late to send"}
    world.at(kst(DAY, 9, 5) + NEXT_TICK)
    assert world.commands.names() == ["targets", "dry-run", "run"]
    assert world.texts()[-1].splitlines()[:2] == [
        "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요.",
        "까닭: 개장이 지나 보내지 않음",
    ]


def test_auto_off_sent_during_the_list_dry_run_stops_the_order(tmp_path: Path) -> None:
    """시험 회차가 도는 동안(08:30) 보낸 `/auto off`는 다음 tick에 스위치에 닿고, 주문 회차는 꺼진 스위치를 본다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))

    def send_off() -> None:
        world.folder.write_auto_request(AutoRequest(enabled=False, reason=None, requested_at=kst(DAY, 8, 30)))

    timeouts = _slow_dry_run(world, until=kst(DAY, 9), code=None, during=send_off)
    world.commands.order_code, world.commands.orders = 4, []
    seen: list[bool] = []
    slow = world.loop._run_module

    def run_module(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if args[0] == "run" and "--dry-run" not in args:
            seen.append(_switch(world)["enabled"])
        return slow(module, args, timeout, interruptible)

    world.loop._run_module = run_module
    world.at(kst(DAY, 8, 0))
    assert timeouts == [300.0] and seen == []  # 개장에 끝나도 같은 tick에서 주문하지 않는다
    world.at(kst(DAY, 9) + NEXT_TICK)
    assert _switch(world)["enabled"] is False and seen == []
    world.at(kst(DAY, 9, 1))
    assert seen == [False] and world.days.read(DAY).auto_off
    assert not any("주문했어요" in text for text in world.texts())


def test_stalled_list_dry_run_on_a_late_opening_day(tmp_path: Path) -> None:
    """늦게 여는 날(10:00)에도 목록의 시험 회차는 5분이고, 개장 2분 전이면 2분이며, 주문은 10:01이다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    late = {"2027": {"holidays": [], "late_open": {"2027-01-04": "10:00"}}}
    world = World(tmp_path, approval_days=0, holidays=late)
    world.at(kst(DAY, 7, 30))
    timeouts = _slow_dry_run(world, until=None, code=None)
    world.trading_at(kst(DAY, 9, 58))
    assert timeouts == [120.0]
    world.trading_at(kst(DAY, 10) + NEXT_TICK)
    assert world.commands.names() == ["targets"]
    world.trading_at(kst(DAY, 10, 1))
    assert world.commands.names() == ["targets", "run"]

    (tmp_path / "early").mkdir()
    other = World(tmp_path / "early", approval_days=0, holidays=late)
    other.at(kst(DAY, 7, 30))
    early = _slow_dry_run(other, until=None, code=None)
    other.at(kst(DAY, 8))
    assert early == [300.0] and other.commands.names() == ["targets"]


def test_day_without_orders_says_the_list_was_not_sent(tmp_path: Path) -> None:
    """목록을 보내지 못한 날에 낸 주문이 없으면 첫 줄은 "아침 목록을 보내지 못했어요."다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.commands.orders = []
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    lines = world.texts()[-1].splitlines()
    assert lines[0] == "[모의매매] 2027-01-04 아침 목록을 보내지 못했어요."
    assert lines[1].startswith("주문 결과: done")


@pytest.mark.parametrize("value", ["null", '"yes"'])
def test_unknown_approval_needed_is_an_approval_day(tmp_path: Path, value: str) -> None:
    """상태 파일의 `approval_needed`가 `null`이거나 읽을 수 없으면 승인이 필요한 날로 보아 버튼 있는 확인 요청을 보내고, 답이 없으면 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    world = World(tmp_path, approval_days=0)
    world.at(kst(DAY, 7, 30))
    path = world.days.path(DAY)
    data = json.loads(path.read_text())
    assert data["approval_needed"] is False
    path.write_text(path.read_text().replace('"approval_needed": false', f'"approval_needed": {value}'))
    assert world.days.read(DAY).needs_approval
    world.at(kst(DAY, 8))
    assert world.lists() == [] and world.outbox()[-1]["kind"] == "confirmation"
    world.at(kst(DAY, 9, 1))
    assert "run" not in world.commands.names()
    assert world.texts()[-1] == "[매매] 2027-01-04 승인이 없어(만료) 오늘은 주문하지 않았다.".replace("[매매]", "[모의매매]")


def test_start_29_minutes_30_seconds_after_opening_still_orders(tmp_path: Path) -> None:
    """개장 29분 30초 뒤에 켜져도 늦음만 적은 그 tick에서 주문하므로, 다음 tick(개장 30분 뒤)의 늦음에 걸려 빠지지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.targets_at(kst(DAY, 7, 30))
    world.trading_at(kst(DAY, 9, 29) + NEXT_TICK)
    assert world.commands.names() == ["targets", "run"]
    assert world.days.read(DAY).order["status"] == "done"
    world.trading_at(kst(DAY, 9, 30))
    assert world.commands.names() == ["targets", "run"]
    assert not any("늦게 켜져" in text for text in world.texts())


def test_auto_off_notice_on_a_list_day_says_turning_on_does_not_order_today(tmp_path: Path) -> None:
    """목록 날의 꺼짐 알림에는 "오늘은 다시 켜도 주문하지 않아요."를 더하고, 승인하는 날의 알림은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.commands.dry_run = CommandResult(4, "", "stopped: AUTO_OFF\n")
    for moment in (kst(DAY, 7, 30), kst(DAY, 8)):
        world.at(moment)
    assert world.texts()[-1] == (
        "[모의매매] 2027-01-04 자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다.\n"
        "오늘은 다시 켜도 주문하지 않아요."
    )
    (tmp_path / "approval").mkdir()
    asking = World(tmp_path / "approval")
    asking.commands.dry_run = CommandResult(4, "", "stopped: AUTO_OFF\n")
    for moment in (kst(DAY, 7, 30), kst(DAY, 8)):
        asking.at(moment)
    assert asking.texts()[-1] == (
        "[모의매매] 2027-01-04 자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다."
    )


@pytest.mark.parametrize("orders", [False, True])
def test_order_round_auto_off_on_a_list_day_says_turning_on_does_not_order_today(tmp_path: Path, orders: bool) -> None:
    """목록 날 주문 회차가 `4`로 끝난 꺼짐 알림(낸 주문 없음)과 일부만 주문하고 꺼진 알림에도 "오늘은 다시 켜도 주문하지 않아요."가 붙는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path, approval_days=0)
    world.commands.order_code = 4
    if not orders:
        world.commands.orders = []
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    lines = world.texts()[-1].splitlines()
    if orders:
        assert lines[0] == "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요."
        assert lines[1] == "자동 투자가 꺼져 남은 주문을 내지 않았다."
        assert lines[2] == "오늘은 다시 켜도 주문하지 않아요."
        assert "주문 결과: auto_off" in lines[3]
    else:
        assert lines == [
            "[모의매매] 2027-01-04 자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다.",
            "오늘은 다시 켜도 주문하지 않아요.",
        ]
    assert world.days.read(DAY).auto_off


def test_order_round_auto_off_on_an_approval_day_is_unchanged(tmp_path: Path) -> None:
    """승인하는 날 주문 회차가 `4`로 끝난 알림에는 그 줄을 붙이지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    world = World(tmp_path)
    world.commands.order_code = 4
    world.at(kst(DAY, 7, 30))
    world.at(kst(DAY, 8))
    world.answer("approved")
    world.at(kst(DAY, 9, 1))
    assert "오늘은 다시 켜도" not in world.texts()[-1]
    assert world.texts()[-1].startswith("[모의매매] 2027-01-04 자동 투자가 꺼져 남은 주문을 내지 않았다.\n")


def test_a_live_refusal_reads_as_a_sentence_and_the_paper_one_is_unchanged() -> None:
    """실전에서는 명령의 머리말과 종료 코드 1을 떼고 까닭만 말한다. 다른 코드는 뒤에 적는다. 모의의 글은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    from roboframework.services.trading import _command_failure
    from roboframework.trading.live_guard import NO_PERMIT

    for head in ("stopped: ", "stopped: LiveRefused: "):
        refused = CommandResult(1, "", f"warning\n{head}{NO_PERMIT}\n")
        assert _command_failure(refused, is_live=True) == NO_PERMIT
        assert _command_failure(refused) == f"종료 코드 1, {head}{NO_PERMIT}"
    assert _command_failure(CommandResult(2, "", "stopped: bad settings\n"), is_live=True) == "bad settings (종료 코드 2)"
    assert _command_failure(CommandResult(1, "", ""), is_live=True) == "종료 코드 1"
