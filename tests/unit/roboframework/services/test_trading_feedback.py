"""매매 서비스의 피드백 반영(F6, 13.11)을 가짜 시계와 가짜 명령, 진짜 피드백 폴더와 텔레그램 폴더로 본다.

실제 LLM과 텔레그램은 부르지 않는다. 봇의 표시(`held`, `inbox`, `sent`, 답)와 피드백 서비스의 해석 결과는 시험이
파일로 쓴다.

@doc: knowledge/semantic/design/Deploy.md#13115-시험
"""

import hashlib
import json
import random
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.feedback import files as feedback_files
from roboframework.feedback.change import parse_answer
from roboframework.feedback.files import (
    FeedbackPaths,
    HeldMark,
    InboxText,
    Interpreted,
    SentMark,
    context_sha256,
)
from roboframework.feedback.prompt import masked_for, masked_joined
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_folder import StoredAnswer, TelegramFolder
from roboframework.services.trading import TradingDays, TradingDayState, TradingLoop
from roboframework.services.trading_feedback import TradingFeedback, feedback_tail
from tests.unit.roboframework.services.test_trading_service import DAY, World, kst

TRADE = f"trade-{DAY}"
LIST = f"list-{DAY}"
# 원래 안: 매수 둘(o1 삼성전자 10주, o2 SK하이닉스 4주)과 매도 하나(o3).
ORDERS = [
    ("005930", "buy", 10, 72000),
    ("000660", "buy", 4, 200000),
    ("035720", "sell", 5, 50000),
]


def preview(day: date, caps: dict[str, int] | None = None) -> dict:
    """주문 명령의 --preview-out을 흉내 낸 미리 보기. caps(조정 파일의 상한)가 있으면 매수를 줄인다.

    @doc: knowledge/semantic/design/Deploy.md#13115-시험
    """
    orders = []
    for symbol, side, quantity, price in ORDERS:
        if side == "buy" and caps is not None:
            quantity = min(quantity, caps.get(symbol, 0))
            if quantity == 0:
                continue
        orders.append({
            "symbol": symbol, "side": side, "quantity": str(quantity), "price": str(price),
            "amount": str(quantity * price), "held_before": "0" if side == "buy" else "5",
            "target_weight": "0.05", "approved": True, "reasons": [],
        })
    bought = sum(Decimal(o["amount"]) for o in orders if o["side"] == "buy")
    sold = sum(Decimal(o["amount"]) for o in orders if o["side"] == "sell")
    return {
        "format": "roboframework.order-preview", "format_version": 1, "day": day.isoformat(),
        "price_day": (day - timedelta(days=3)).isoformat(), "attempt": 33, "equity": "10000000",
        "cash_before": "1000000", "cash_after": str(Decimal(1000000) - bought + sold), "target_cash": "0.1",
        "orders": orders, "unfilled": [], "issues": [],
    }


class FeedbackWorld:
    """13절 시험의 World에 피드백을 켠 매매 고리를 붙인다. 시험 회차는 이 세계가 흉내 낸다(조정 파일을 읽어 줄임).

    봇과 피드백 서비스 대신 시험이 파일을 쓴다(`text`, `interpret`, `deliver`, `press`).

    @doc: knowledge/semantic/design/Deploy.md#13115-시험
    """

    def __init__(
        self, tmp_path: Path, *, approval_days: int = 3, holidays: object = None, feedback: bool = True
    ) -> None:
        self.base = World(tmp_path, approval_days=approval_days, holidays=holidays)
        self.settings = replace(self.base.settings, feedback=feedback)
        self.base.commands.settings = self.settings
        self.dry_runs: list[tuple[tuple[str, ...], float]] = []
        self.dry_code = 0
        self.during_dry_run: Callable[[], None] | None = None
        self.paths = FeedbackPaths(self.settings.telegram_dir / "feedback")
        self.folder = TelegramFolder(self.settings.telegram_dir)
        self.days = TradingDays(self.settings.trading_dir)
        self.delivered: list[str] = []
        self._update = 0
        self.restart()

    def restart(self) -> None:
        """매매 서비스를 다시 켠다(메모리의 것은 사라진다)."""
        self.loop = TradingLoop(
            self.settings, self.run, self.base.stop, clock=lambda: self.base.now, background=lambda work: work()
        )
        self.base.loop = self.loop

    @property
    def now(self) -> datetime:
        return self.base.now

    def run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        if "--dry-run" not in args:
            return self.base.commands(module, args, timeout, interruptible)
        self.dry_runs.append((tuple(args), timeout))
        self.base.commands.calls.append((module, tuple(args)))
        out = Path(args[args.index("--preview-out") + 1])
        caps = None
        if "--adjust" in args:
            record = json.loads(Path(args[args.index("--adjust") + 1]).read_text())
            caps = {buy["symbol"]: buy["max_quantity"] for buy in record["buys"]}
        if self.during_dry_run is not None:
            self.during_dry_run()
        if self.dry_code in (0, 3):
            out.write_text(json.dumps(preview(DAY, caps)))
        return CommandResult(self.dry_code if self.dry_code is not None else None, "", "")

    def at(self, hour: int, minute: int = 0, second: int = 0) -> None:
        self.base.now = kst(DAY, hour, minute) + timedelta(seconds=second)
        self.base.targets.tick()
        self.loop.tick()

    # 봇과 피드백 서비스의 몫

    def deliver(self) -> list[str]:
        """봇처럼 보낼 함의 확인 요청과 목록을 보내고 sent 표시를 쓴다. 보낸 요청 이름들."""
        sent = []
        for item in self.folder.outbox():
            content = item.content or {}
            if content.get("kind") in ("confirmation", "order_list"):
                self.base.now += timedelta(seconds=1)
                feedback_files.write_sent(self.paths, SentMark(content["request_id"], "sent", sent_at=self.now,
                                                               message_id=len(self.delivered) + 1))
                sent.append(content["request_id"])
                self.delivered.append(content["request_id"])
            self.folder.remove(item)
        return sent

    def text(self, body: str) -> int:
        """사용자가 글을 보냈다(봇: held 다음 inbox)."""
        self._update += 1
        feedback_files.write_held(self.paths, HeldMark(DAY.isoformat(), self.now, "text"))
        feedback_files.write_inbox(self.paths, InboxText(DAY.isoformat(), self._update, 100 + self._update,
                                                          self.now, body))
        return self._update

    def interpret(self, seq: int, changes: list[dict]) -> None:
        """피드백 서비스가 그날 받은 글 모두를 읽어 낸 결과."""
        context = feedback_files.read_context(self.paths, DAY.isoformat())
        texts = feedback_files.read_inbox(self.paths, DAY.isoformat())
        joined = masked_joined(masked_for(context.orders, [t.text for t in texts]))
        answer = json.dumps({"format": "roboframework.feedback-change", "format_version": 1, "changes": changes,
                             "not_understood": [], "refused": []})
        item = Interpreted.ok(DAY.isoformat(), seq, [t.update_id for t in texts],
                              parse_answer(answer, orders=context.orders, masked_text=joined),
                              context_sha256=context_sha256(context))
        feedback_files.write_interpreted(self.paths, item)

    def fail(self, seq: int, kind: str) -> None:
        texts = feedback_files.read_inbox(self.paths, DAY.isoformat())
        feedback_files.write_interpreted(self.paths, Interpreted.failed(DAY.isoformat(), seq,
                                                                        [t.update_id for t in texts], kind))

    def press(self, request_id: str, decision: str = "approved", *, expired: bool = False) -> None:
        self.folder.write_answer(StoredAnswer(request_id=request_id, decision=decision, expired=expired,
                                              answered_at=self.now))

    def polled(self, at: datetime) -> None:
        feedback_files.write_json_file(self.paths.root / "bot_polled.json", {
            "format": "roboframework.feedback-bot-polled", "format_version": 1, "polled_at": at.isoformat()})

    # 보기

    def state(self) -> TradingDayState:
        return self.days.read(DAY)

    def outbox(self) -> list[dict]:
        return [item.content for item in self.folder.outbox()]

    def texts(self) -> list[str]:
        return [item["text"] for item in self.outbox() if item.get("kind") == "text"]

    def orders(self) -> list[tuple[str, ...]]:
        """진짜 주문 회차의 인자들."""
        return [args for _, args in self.base.commands.calls if args[0] == "run" and "--dry-run" not in args]

    def copy(self) -> str:
        return str(self.settings.trading_dir / "service" / "targets" / f"{DAY}.json")

    def adjust(self, request_id: str) -> Path:
        return self.settings.trading_dir / "service" / "adjust" / f"{request_id}.json"

    def morning(self) -> str:
        """07:30 목표, 08:00 아침 메시지, 봇이 보냄. 아침 요청 이름."""
        self.at(7, 30)
        self.at(8)
        (morning,) = [r for r in self.deliver() if r in (TRADE, LIST)]
        return morning


@pytest.fixture
def world(tmp_path: Path) -> FeedbackWorld:
    """승인하는 날(첫날)의 세계.

    @doc: knowledge/semantic/design/Deploy.md#13115-시험
    """
    (tmp_path / "approval").mkdir()
    return FeedbackWorld(tmp_path / "approval")


@pytest.fixture
def list_world(tmp_path: Path) -> FeedbackWorld:
    """목록 날(승인이 필요 없는 날)의 세계.

    @doc: knowledge/semantic/design/Deploy.md#13115-시험
    """
    (tmp_path / "list").mkdir()
    return FeedbackWorld(tmp_path / "list", approval_days=0)


def _revise(world: FeedbackWorld, changes: list[dict] | None = None) -> str:
    """아침 → 글 → 해석 → 바뀐 안을 보낼 함에 넣고 봇이 보낼 때까지. 바뀐 안의 이름."""
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, changes or [{"op": "drop", "ref": "o1"}])
    world.at(8, 11)
    (revision,) = [r for r in world.deliver() if "-r" in r]
    return revision


# ---- 아침


def test_morning_writes_the_context_and_feedback_lines(world: FeedbackWorld, list_world: FeedbackWorld) -> None:
    """아침 메시지를 넣기 전에 목록(cutoff_at 포함)을 쓰고, 요약 끝에 글로 바꾸는 줄을 붙인다. 목록 날은 끝 두 줄을 바꾼다.

    @doc: knowledge/semantic/design/Deploy.md#13111-아침
    """
    world.at(7, 30)
    world.at(8)
    context = feedback_files.read_context(world.paths, DAY.isoformat())
    assert [(o.ref, o.symbol, o.side) for o in context.orders] == [
        ("o1", "005930", "buy"), ("o2", "000660", "buy"), ("o3", "035720", "sell")]
    assert context.cutoff_at == kst(DAY, 8, 45)
    summary = world.outbox()[-1]["text"]
    assert summary.endswith("\n".join(feedback_tail(list_day=False, cutoff_at=kst(DAY, 8, 45))))
    assert "줄이거나 빼는 것만, 오늘 주문만 바꿀 수 있어요(08:45까지)." in summary
    assert "버튼을 누르지 않으면 오늘은 주문하지 않아요. 짧은 인사도 글로 봐요." in summary
    list_world.at(7, 30)
    list_world.at(8)
    texts = list_world.outbox()[-1]["texts"]
    assert "아직 글로는 바꿀 수 없어요." not in texts[-1]
    assert "글을 보내면 오늘은 버튼으로 고른 안만 주문해요." in texts[-1]
    assert "받았다는 답이 없으면 전달되지 않은 것이에요." in texts[-1]


def test_context_is_not_written_again(world: FeedbackWorld) -> None:
    """그날의 목록이 이미 있으면 다시 쓰지 않는다(그 전의 해석이 invalid가 되지 않게).

    @doc: knowledge/semantic/design/Deploy.md#13111-아침
    """
    world.morning()
    path = world.paths.context_file(DAY.isoformat())
    before = path.read_bytes()
    TradingFeedback(world.loop).write_context(world.state(), world.settings.trading_dir / "nowhere.json", {})
    assert path.read_bytes() == before


# ---- 끈 때는 지금과 같다


def _plain_day(world: object, at: Callable[..., None]) -> None:
    at(7, 30)
    at(8)
    at(8, 30)
    at(9, 1)


def test_off_is_byte_for_byte_the_same(tmp_path: Path) -> None:
    """끄면(기본) 상태 파일, 보낼 함, 명령의 인자가 이 기능 전과 바이트까지 같고 피드백 폴더를 만들지 않는다.
    피드백 폴더에 글이 있어도(봇만 켬) 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1311-피드백-반영f6-켤-때만
    """
    for approval_days in (3, 0):
        (tmp_path / f"a{approval_days}").mkdir()
        (tmp_path / f"b{approval_days}").mkdir()
        plain = World(tmp_path / f"a{approval_days}", approval_days=approval_days)
        off = FeedbackWorld(tmp_path / f"b{approval_days}", approval_days=approval_days, feedback=False)
        plain.commands.writes_preview = True

        def plain_at(hour: int, minute: int = 0) -> None:
            plain.at(kst(DAY, hour, minute))

        if approval_days:
            plain_at(7, 30)
            plain_at(8)
            off.at(7, 30)
            off.at(8)
            plain.answer("approved")
            off.press(TRADE)
        feedback_files.write_held(off.paths, HeldMark(DAY.isoformat(), off.now, "text"))
        for at in (plain_at, off.at):
            _plain_day(None, at)
        assert not (plain.settings.telegram_dir / "feedback").exists()
        plain_state = plain.days.path(DAY).read_bytes()
        off_state = off.days.path(DAY).read_bytes()
        assert off_state == plain_state.replace(bytes(str(plain.settings.trading_dir), "utf-8"),
                                                bytes(str(off.settings.trading_dir), "utf-8")).replace(
            bytes(str(plain.settings.targets_dir), "utf-8"), bytes(str(off.settings.targets_dir), "utf-8"))
        assert b'"requests"' not in off_state
        assert [item.content for item in plain.folder.outbox()][-1] == off.outbox()[-1]
        assert [args[0] for _, args in plain.commands.calls] == [args[0] for _, args in off.base.commands.calls]
        assert not (off.paths.root / "closed").exists() and not (off.paths.root / "context").exists()


def test_empty_requests_are_not_written_and_old_files_still_read() -> None:
    """requests가 비면 to_json에 없고, 옛 상태 파일(requests 없음)도 읽는다. 틀린 requests와 skipped의 모양.

    @doc: knowledge/semantic/design/Deploy.md#134-상태-파일
    """
    state = TradingDayState(day=DAY)
    assert "requests" not in json.loads(state.to_json())
    entry = {"request_id": f"{TRADE}-r1", "kind": "revision", "adjust_sha256": "a" * 64, "status": "put", "seq": 1}
    full = replace(state, approval="skipped", requests=(entry,))
    assert TradingDayState.from_json(full.to_json()) == full
    for bad in (
        [{"request_id": f"{TRADE}-r1", "status": "put"}],  # 바뀐 안에 해시가 없음
        [{"request_id": f"{TRADE}-c1", "status": "put", "adjust_sha256": "a" * 64}],
        [{"request_id": f"trade-2027-01-05-c1", "status": "put"}],  # 다른 날
        [{"request_id": f"{TRADE}-k1", "status": "put"}],  # 봇의 -k는 여기에 없다
        [{"request_id": f"{TRADE}-c1", "status": "sent"}],
        [{"request_id": f"{TRADE}-c1", "status": "put"}, {"request_id": f"{TRADE}-c1", "status": "put"}],
        [{"request_id": f"{TRADE}-c1", "status": "put", "seq": 0}],
        {"request_id": f"{TRADE}-c1"},
    ):
        data = json.loads(state.to_json())
        data["requests"] = bad
        with pytest.raises(ValueError):
            TradingDayState.from_json(json.dumps(data))


# ---- 2.5의 표


def test_approved_revision_orders_with_the_adjust_file(world: FeedbackWorld) -> None:
    """바뀐 안: 조정 파일을 쓰고 -r을 적은 뒤 --adjust로 시험 회차, 바뀐 안의 버튼 메시지, 승인하면 그 조정으로 주문.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.at(8, 10, 30)
    assert world.dry_runs[-1][0][-1].endswith(f"{TRADE}.json")  # 아직 해석이 없다(기다림)
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    world.at(8, 11)
    adjust = world.adjust(f"{TRADE}-r1")
    record = json.loads(adjust.read_text())
    assert {buy["symbol"]: buy["max_quantity"] for buy in record["buys"]} == {"005930": 0, "000660": 4}
    assert (adjust.stat().st_mode & 0o777) == 0o600
    digest = hashlib.sha256(adjust.read_bytes()).hexdigest()
    args, timeout = world.dry_runs[-1]
    assert args == ("run", "--targets", world.copy(), "--dry-run", "--preview-out",
                    str(world.settings.trading_dir / "service" / "previews" / f"{DAY}-{TRADE}-r1.json"),
                    "--adjust", str(adjust))
    assert timeout == 180.0
    *listing, confirmation = world.outbox()
    assert listing[0]["text"].startswith("[모의매매] 2027-01-04 주문 목록 (매도 1, 매수 1)")
    assert confirmation["request_id"] == f"{TRADE}-r1" and confirmation["supersedes"] == TRADE
    assert confirmation["expires_at"] == kst(DAY, 9).isoformat()
    assert "- 005930 매수: 10주 → 사지 않음" in confirmation["text"]
    assert "바꾼 뒤의 주문이에요." in confirmation["text"]
    assert world.state().requests == ({"request_id": f"{TRADE}-r1", "kind": "revision", "adjust_sha256": digest,
                                       "status": "put", "seq": 1},)
    assert feedback_files.read_done(world.paths, DAY.isoformat(), 1).outcome == "revision"
    world.deliver()
    world.press(f"{TRADE}-r1")
    world.at(9, 1)
    assert feedback_files.read_closed(world.paths, DAY.isoformat()) is not None
    assert world.orders() == [("run", "--targets", world.copy(), "--adjust", str(adjust), "--adjust-sha256", digest)]
    state = world.state()
    assert (state.approval, state.order["status"]) == ("approved", "done")


def test_cap_is_written_as_up_to(world: FeedbackWorld) -> None:
    """상한은 "5주"가 아니라 "5주까지"로 적는다(9.1의 F6).

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    _revise(world, [{"op": "cap_quantity", "ref": "o1", "max_quantity": 5}])
    assert world.adjust(f"{TRADE}-r1").exists()
    world.at(8, 12)
    assert json.loads(world.adjust(f"{TRADE}-r1").read_text())["buys"][1]["max_quantity"] == 5


def _sent_k(world: FeedbackWorld, reasks: str, plan: str, sha: str | None) -> str:
    request_id = f"{TRADE}-k1"
    world.base.now += timedelta(seconds=5)
    feedback_files.write_sent(world.paths, SentMark(request_id, "sent", sent_at=world.now, message_id=77,
                                                    reasks=reasks, plan=plan, adjust_sha256=sha))
    return request_id


@pytest.mark.parametrize("row", [
    "revision", "reasked_revision", "confirm_original", "reasked_original", "trade", "rejected",
    "held_no_answer", "no_answer", "unreadable", "stray_answer",
])
def test_each_row_of_the_order_table_on_an_approval_day(world: FeedbackWorld, row: str) -> None:
    """승인하는 날 2.5의 줄마다 주문할 안, 승인한 날로 셈, 알림.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    if row in ("revision", "reasked_revision", "stray_answer"):
        revision = _revise(world)
        digest = world.state().requests[0]["adjust_sha256"]
        if row == "revision":
            world.press(revision)
        elif row == "reasked_revision":
            world.press(_sent_k(world, revision, "revised", digest))
        else:
            world.press(TRADE)  # 대체된 요청의 답(옛 봇)
    elif row in ("confirm_original", "reasked_original", "held_no_answer"):
        world.morning()
        world.at(8, 10)
        world.text("안녕")
        world.fail(1, "budget")
        world.at(8, 11)
        (confirm,) = world.deliver()
        assert confirm == f"{TRADE}-c1"
        if row == "confirm_original":
            world.press(confirm)
        elif row == "reasked_original":
            world.press(_sent_k(world, confirm, "original", None))
    else:
        world.morning()
        if row == "trade":
            world.press(TRADE)
        elif row == "rejected":
            world.press(TRADE, "rejected")
        elif row == "unreadable":
            (world.paths.root / "sent" / f"{TRADE}-c9.json").write_text("{broken")
    world.at(9, 1)
    state = world.state()
    revised = ("run", "--targets", world.copy(), "--adjust", str(world.adjust(f"{TRADE}-r1")), "--adjust-sha256")
    if row in ("revision", "reasked_revision"):
        assert world.orders()[0][:-1] == revised and state.approval == "approved"
    elif row in ("confirm_original", "reasked_original", "trade"):
        assert world.orders() == [("run", "--targets", world.copy())] and state.approval == "approved"
    else:
        assert world.orders() == [] and state.order["status"] == "skipped"
        assert state.approval == ("rejected" if row == "rejected" else "expired")
        expected = {
            "rejected": "[모의매매] 2027-01-04 승인이 없어(거절) 오늘은 주문하지 않았다.",
            "no_answer": "[모의매매] 2027-01-04 승인이 없어(만료) 오늘은 주문하지 않았다.",
            "held_no_answer": "[모의매매] 2027-01-04 글을 보낸 날이라 버튼으로 고른 안만 주문하는데, "
                              "답이 없어 오늘은 주문하지 않았어요.",
        }.get(row)
        if expected is not None:
            assert world.texts()[-1] == expected
        else:
            assert "오늘 요청과 답의 상태를 확실히 알 수 없어 주문하지 않았다" in world.texts()[-1]
            assert state.order["detail"] == "feedback_unclear"


def test_reask_without_its_hash_does_not_order(world: FeedbackWorld) -> None:
    """앞 판의 재현: 대상과 안이 없는 -k의 sent 표시는 읽지 못한 것이라 그 승인으로 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    _revise(world)
    world.base.now += timedelta(seconds=5)
    feedback_files.write_json_file(world.paths.root / "sent" / f"{TRADE}-k1.json", {
        "format": "roboframework.feedback-sent", "format_version": 1, "request_id": f"{TRADE}-k1",
        "status": "sent", "sent_at": world.now.isoformat()})
    world.press(f"{TRADE}-k1")
    world.at(9, 1)
    assert world.orders() == [] and world.state().order["detail"] == "feedback_unclear"


@pytest.mark.parametrize("row", ["as_is", "not_sent", "held_no_answer", "revision", "skip", "bot_dead"])
def test_each_row_of_the_order_table_on_a_list_day(list_world: FeedbackWorld, row: str) -> None:
    """목록 날: 글이 없으면 그대로, 목록을 보내지 못하면 그대로와 첫 줄, 글을 보냈는데 답이 없으면 주문하지 않음(예 6),
    바뀐 안을 승인하면 그 조정, 쉬기면 주문하지 않음, 봇이 죽었으면 그대로와 그 사실의 첫 줄.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    world = list_world
    if row == "not_sent":
        world.at(7, 30)
        world.at(8)
        world.folder.remove(next(iter(world.folder.outbox())))
    else:
        assert world.morning() == LIST
    if row in ("as_is", "skip", "revision"):
        world.polled(kst(DAY, 8, 59))
    if row == "held_no_answer":
        world.at(8, 30)
        world.text("오늘은 조금만")
    elif row == "revision":
        world.at(8, 10)
        world.text("삼성전자 빼줘")
        world.interpret(1, [{"op": "drop", "ref": "o1"}])
        world.at(8, 11)
        world.deliver()
        world.press(f"{LIST}-r1")
    elif row == "skip":
        world.at(8, 10)
        world.text("오늘은 쉬자")
        world.interpret(1, [{"op": "skip_day"}])
        world.at(8, 11)
    elif row == "bot_dead":
        world.polled(kst(DAY, 8, 20))
    world.at(9, 1)
    orders, state, texts = world.orders(), world.state(), world.texts()
    if row in ("as_is", "not_sent", "bot_dead"):
        assert orders == [("run", "--targets", world.copy())]
        first = texts[-1].splitlines()[0]
        if row == "as_is":
            assert first == "[모의매매] 2027-01-04 주문 결과: done (종료 코드 0)"
        elif row == "not_sent":
            assert first == "[모의매매] 2027-01-04 아침 목록을 보내지 못한 채 주문했어요."
        else:
            assert first == ("[모의매매] 2027-01-04 봇이 글을 받지 못하고 있어요(마지막으로 받은 때 08:20). "
                             "보낸 글이 있었다면 반영하지 못한 채 원래 안대로 주문했어요.")
    elif row == "revision":
        assert orders[0][3] == "--adjust" and state.approval is None
    elif row == "held_no_answer":
        assert orders == [] and state.order["detail"] == "feedback_no_answer"
        assert texts[-1].endswith("답이 없어 오늘은 주문하지 않았어요.")
    else:
        assert orders == [] and state.approval == "skipped"
        assert state.order["detail"] == "feedback_skip"


def test_bot_that_never_polled_counts_as_dead(list_world: FeedbackWorld) -> None:
    """봇이 받은 기록이 없는 목록 날도 그대로 주문하고 첫 줄에 적는다. 승인하는 날은 지금처럼 답이 없으면 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    list_world.morning()
    list_world.at(9, 1)
    assert "마지막으로 받은 때 기록 없음" in list_world.texts()[-1].splitlines()[0]


def test_bot_dead_while_a_revision_waits_never_orders_it(list_world: FeedbackWorld) -> None:
    """바뀐 안의 확인을 기다리던 목록 날에 봇이 죽으면(답 없음) 바뀐 안으로도 원래 안으로도 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    world = list_world
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    world.at(8, 11)
    world.polled(kst(DAY, 8, 11))
    world.at(9, 1)
    assert world.orders() == [] and world.state().order["detail"] == "feedback_no_answer"


# ---- 피드백 서비스와 시험 회차의 실패


def test_dead_feedback_service_gets_a_confirm_original(world: FeedbackWorld) -> None:
    """해석이 오지 않으면 no_service_at(개장 7분 전)에 원래 안 확인(피드백 서비스가 응답하지 않음)을 한 번 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.at(8, 52, 59)
    assert world.outbox() == []
    world.at(8, 53)
    (confirmation,) = world.outbox()
    assert confirmation["request_id"] == f"{TRADE}-c1" and confirmation["supersedes"] == TRADE
    assert "피드백 서비스가 응답하지 않음" in confirmation["text"]
    state = world.state()
    assert "feedback_no_service" in state.notices
    assert state.requests == ({"request_id": f"{TRADE}-c1", "kind": "confirm_original", "status": "put",
                               "reason": "no_service"},)
    world.at(8, 53, 30)
    assert len(world.outbox()) == 1


def test_slow_revised_dry_run_is_cut_and_told_once(world: FeedbackWorld) -> None:
    """시험 회차의 한도는 3분과 REVISION_SEND_LIMIT까지 남은 것 가운데 짧은 것이고, 넘겨 끝나면 넣지 않고 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 50)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])

    def slow() -> None:
        world.base.now = kst(DAY, 8, 55) + timedelta(seconds=1)

    world.during_dry_run = slow
    world.at(8, 53, 30)
    assert world.dry_runs[-1][1] == 90.0
    assert world.outbox() == []
    assert world.state().requests[0]["status"] == "discarded"
    assert feedback_files.read_done(world.paths, DAY.isoformat(), 1) is None
    world.during_dry_run = None
    world.at(8, 55, 30)
    world.at(8, 56)
    (notice,) = world.texts()
    assert notice.startswith("[모의매매] 2027-01-04 시간이 모자라")
    assert "feedback_too_late" in world.state().notices


@pytest.mark.parametrize("trouble", ["exit", "copy", "adjust_during"])
def test_failed_or_tampered_dry_run_sends_the_original(world: FeedbackWorld, trouble: str) -> None:
    """시험 회차가 실패하거나, 시험 회차 전에 목표 사본이 바뀌었거나(첫째 해시), 도는 중에 조정 파일이 바뀌면(둘째 해시)
    바뀐 안을 넣지 않고 원래 안 확인(바꾼 안을 확인하지 못함)을 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    calls = len(world.dry_runs)
    if trouble == "exit":
        world.dry_code = 1
    elif trouble == "copy":
        Path(world.copy()).write_text('{"changed": true}')
    else:
        world.during_dry_run = lambda: world.adjust(f"{TRADE}-r1").write_text("{}")
    world.at(8, 11)
    assert len(world.dry_runs) == calls + (0 if trouble == "copy" else 1)
    (confirmation,) = world.outbox()
    assert confirmation["request_id"] == f"{TRADE}-c1" and "바꾼 안을 확인하지 못함" in confirmation["text"]
    assert [r["status"] for r in world.state().requests] == ["discarded", "put"]


def test_changed_adjust_file_means_no_order(world: FeedbackWorld) -> None:
    """셋째 해시: 승인한 바뀐 안의 조정 파일이 주문 전에 바뀌면 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    revision = _revise(world)
    world.press(revision)
    world.adjust(revision).write_text('{"buys": []}')
    world.at(9, 1)
    assert world.orders() == []
    assert world.state().order == {"status": "skipped", "detail": "adjust changed"}
    assert world.texts()[-1] == "[모의매매] 2027-01-04 승인한 바뀐 안의 조정 파일이 바뀌어 오늘은 주문하지 않았다."


def test_auto_off_in_the_revised_dry_run_ends_the_day(world: FeedbackWorld) -> None:
    """바뀐 안의 시험 회차가 4(자동 투자 꺼짐)이면 13.10대로 그날을 끝내고 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    world.dry_code = 4
    world.at(8, 11)
    state = world.state()
    assert state.order["detail"] == "auto_off" and state.requests[0]["status"] == "discarded"
    world.press(TRADE)
    world.at(9, 1)
    assert world.orders() == []


def test_new_text_during_the_dry_run_discards_that_plan(world: FeedbackWorld) -> None:
    """시험 회차 중에 그 결과가 담지 않은 새 글이 오면 그 안을 넣지 않고 done을 discarded로 쓴다(8.2).

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    world.during_dry_run = lambda: world.text("하이닉스도 빼")
    world.at(8, 11)
    assert world.outbox() == []
    assert feedback_files.read_done(world.paths, DAY.isoformat(), 1).outcome == "discarded"


def test_skip_day_closes_buttons_and_tells(world: FeedbackWorld) -> None:
    """쉬기: 주문하지 않는다고 먼저 적고, 그날의 버튼을 닫으라고 넣고 예 4로 알린다. 승인한 날로 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("오늘은 쉬자")
    world.interpret(1, [{"op": "skip_day"}])
    world.at(8, 11)
    close, told = world.outbox()
    assert close == {"kind": "close_confirmation", "request_id": TRADE, "note": "오늘은 쉬기로 했어요"}
    assert told["text"].startswith("[모의매매] 2027-01-04 오늘은 쉬자는 뜻으로 이해했어요.")
    state = world.state()
    assert (state.approval, state.order["detail"]) == ("rejected", "feedback_skip")
    world.press(TRADE)
    world.at(9, 1)
    assert world.orders() == [] and world.days.approved_before(DAY + timedelta(days=2)) == 0


def test_late_opening_day_moves_every_time(tmp_path: Path) -> None:
    """늦게 여는 날(2027-01-04 10:00): 목록의 cutoff_at 09:45, no_service 09:53, 만료 10:00, 주문 10:01.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    late = {"2027": {"holidays": [], "late_open": {"2027-01-04": "10:00"}}}
    world = FeedbackWorld(tmp_path, approval_days=0, holidays=late)
    world.morning()
    assert feedback_files.read_context(world.paths, DAY.isoformat()).cutoff_at == kst(DAY, 9, 45)
    world.at(9, 30)
    world.text("삼성전자 빼줘")
    world.at(9, 52, 59)
    assert world.outbox() == []
    world.at(9, 53)
    (confirmation,) = world.outbox()
    assert confirmation["expires_at"] == kst(DAY, 10).isoformat() and "(10:00까지" not in confirmation["text"]
    assert "10:00까지 답이 없으면" in confirmation["text"]
    world.deliver()
    world.press(f"{LIST}-c1")
    world.at(10)
    assert world.orders() == []
    world.at(10, 1)
    assert world.orders() == [("run", "--targets", world.copy())]


# ---- 다시 켜짐과 아무 때나 죽기


def test_queued_request_left_in_the_outbox_is_not_put_twice(world: FeedbackWorld, monkeypatch) -> None:
    """보낼 함에 넣은 뒤 put으로 적기 전에 죽으면, 다시 켰을 때 put으로 적고 done을 마저 쓴다(두 번 넣지 않음).

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])

    class Killed(BaseException):
        pass

    original = TradingFeedback._finish_put

    def die(self, state, request_id):
        raise Killed

    monkeypatch.setattr(TradingFeedback, "_finish_put", die)
    with pytest.raises(Killed):
        world.at(8, 11)
    monkeypatch.setattr(TradingFeedback, "_finish_put", original)
    world.restart()
    world.at(8, 11, 30)
    confirmations = [item for item in world.outbox() if item.get("kind") == "confirmation"]
    assert [item["request_id"] for item in confirmations] == [f"{TRADE}-r1"]
    assert world.state().requests[0]["status"] == "put"
    assert feedback_files.read_done(world.paths, DAY.isoformat(), 1).outcome == "revision"


class _Killed(BaseException):
    """아무 때나 죽는 것을 흉내 낸다(except Exception에 잡히지 않게)."""


def _kill_after(monkeypatch, calls: int, before: bool) -> list[int]:
    """파일을 쓰는 곳(상태 파일, 보낼 함, 피드백 표시, 조정 파일)의 calls번째에서 죽인다. before면 쓰기 전에."""
    count = [0]

    def wrap(function):
        def wrapped(*args, **kwargs):
            count[0] += 1
            if count[0] == calls and before:
                raise _Killed
            result = function(*args, **kwargs)
            if count[0] == calls:
                raise _Killed
            return result
        return wrapped

    monkeypatch.setattr(TradingDays, "write", wrap(TradingDays.write))
    monkeypatch.setattr(TelegramFolder, "_post", wrap(TelegramFolder._post))
    for name in ("write_done", "write_closed", "write_context", "write_json_file"):
        monkeypatch.setattr(feedback_files, name, wrap(getattr(feedback_files, name)))
    return count


@pytest.mark.parametrize("approve", ["revision", "trade", None])
def test_random_kills_never_order_an_unapproved_plan(tmp_path: Path, monkeypatch, approve: str | None) -> None:
    """쓰는 곳마다(앞과 뒤) 죽이고 다시 켜도: 승인하지 않은 안으로 주문하지 않고, 주문 인자는 하나뿐이며, 바뀐 안은 하나만
    넣고, 바뀐 안으로 주문하면 승인한 -r의 해시다.

    @doc: knowledge/semantic/design/Deploy.md#13115-시험
    """
    rng = random.Random(7)
    points = list(range(1, 40))
    rng.shuffle(points)
    for case, point in enumerate(points[:24]):
        for before in (False, True):
            root = tmp_path / f"{case}-{before}"
            root.mkdir()
            world = FeedbackWorld(root)
            with monkeypatch.context() as patch:
                _kill_after(patch, point, before)
                _day_with_kills(world, approve)
            _day_with_kills(world, approve)  # 죽지 않은 판으로 끝까지
            orders = set(world.orders())
            revisions = [r for r in world.delivered if "-r" in r]
            assert len(revisions) <= 1
            assert len(orders) <= 1
            if approve is None:
                assert orders == set()
            for args in orders:
                if "--adjust" in args:
                    assert approve == "revision"
                    digest = args[-1]
                    assert any(r.get("adjust_sha256") == digest and r["request_id"] in world.delivered
                               for r in world.state().requests)
                elif approve != "trade":
                    # 원래 안은 아침 요청을 승인했거나, 바뀐 안을 넣지 못해 원래 안 확인을 승인했을 때만
                    assert approve == "revision" and any("-c" in r for r in world.delivered)


def _day_with_kills(world: FeedbackWorld, approve: str | None) -> None:
    """죽으면 다시 켜고 이어 가며 그날을 끝까지 돈다. 사용자는 받은 마지막 요청을 승인한다."""
    steps = [(7, 30), (8, 0), (8, 10), (8, 11), (8, 11, 30), (8, 12), (8, 20), (8, 53), (9, 1), (9, 1, 30)]
    for step in steps:
        for _ in range(3):
            try:
                world.at(*step)
                break
            except _Killed:
                world.restart()
        try:
            delivered = world.deliver()
        except _Killed:
            delivered = []
        if step == (8, 10) and not feedback_files.read_inbox(world.paths, DAY.isoformat()):
            try:
                world.text("삼성전자 빼줘")
            except _Killed:
                pass
        if step == (8, 10) and feedback_files.read_inbox(world.paths, DAY.isoformat()) and not (
                feedback_files.read_interpreted(world.paths, DAY.isoformat())):
            try:
                world.interpret(1, [{"op": "drop", "ref": "o1"}])
            except _Killed:
                pass
        for request_id in delivered:
            wanted = (approve == "trade" and request_id == TRADE) or (
                approve == "revision" and ("-r" in request_id or "-c" in request_id))
            if wanted and world.folder.read_answer(request_id) is None:
                try:
                    world.press(request_id)
                except _Killed:
                    pass


# ---- 켜기 전에 고칠 다섯(M5-T7의 평가에서 재현됨)


@pytest.mark.parametrize("which", ["trade", "revision"])
def test_expired_approval_is_no_answer(world: FeedbackWorld, which: str) -> None:
    """(1) 답 파일이 approved여도 expired면 답이 없는 것이다: 아침 요청도 바뀐 안도 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    if which == "trade":
        world.morning()
        world.press(TRADE, expired=True)
    else:
        world.press(_revise(world), expired=True)
    world.at(9, 1)
    assert world.orders() == []
    state = world.state()
    assert state.approval == "expired" and state.order["status"] == "skipped"


def test_switched_off_does_not_order_a_day_the_on_version_handled(tmp_path: Path) -> None:
    """(2) 끈 판은 requests가 있거나 order.plan이 revised인 날에 주문하지 않고 알린다(원래 안으로 다시 부르지 않음).

    @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
    """
    world = FeedbackWorld(tmp_path)
    world.press(_revise(world))
    world.settings = replace(world.settings, feedback=False)
    world.restart()
    world.at(9, 1)
    assert world.orders() == []
    assert world.state().order == {"status": "skipped", "detail": "feedback_switched_off"}
    assert world.texts()[-1] == ("[모의매매] 2027-01-04 피드백을 켠 판이 오늘의 요청을 다루던 날이라 피드백을 끈 지금은 "
                                 "주문하지 않았다. 확인한 뒤 내일부터 이어 간다.")

    (tmp_path / "second").mkdir()
    other = FeedbackWorld(tmp_path / "second", approval_days=0, feedback=False)
    other.at(7, 30)
    state = other.state()
    other.days.write(replace(state, order={"status": "started", "at": other.now.isoformat(), "plan": "revised",
                                           "reason": "approved_revision", "request_id": f"{LIST}-r1",
                                           "adjust_sha256": "a" * 64}))
    other.at(9, 1)
    # 켠 판이 주문 명령을 부른 뒤 죽은 날이다. 나갔을 수 있으므로 "주문하지 않았다"고 말하지 않는다.
    assert other.orders() == [] and other.state().order["detail"] == "order_unconfirmed"
    assert other.state().order["previous"]["plan"] == "revised"
    assert "주문하지 않았다" not in other.texts()[-1]


class _Die(BaseException):
    """시험에서 죽는 것을 흉내 낸다."""


UNCONFIRMED = ("[모의매매] 2027-01-04 주문 단계를 시작한 기록이 남아 있는데 피드백 설정이 바뀌어 다시 부르지 않았다. "
               "주문이 나갔는지 확인하지 못했으니 증권사 앱에서 확인한다.")


class _DieAfterOrder:
    """주문 명령(시험 회차가 아닌 `run`)을 부른 바로 뒤에 죽는 명령. 주문은 이미 나갔다."""

    def __init__(self, real: Any) -> None:
        self.real = real

    def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        result = self.real(module, args, timeout, interruptible)
        if module == "roboframework.trading" and args and args[0] == "run" and "--dry-run" not in args:
            raise _Die
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


def test_on_version_dies_after_ordering_and_off_version_does_not_say_not_ordered(tmp_path: Path) -> None:
    """켠 판이 바뀐 안을 주문한 직후 죽고 끈 판으로 켜면, 다시 부르지 않고 주문이 나갔는지 모른다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
    """
    world = FeedbackWorld(tmp_path)
    world.press(_revise(world))
    real = world.base.commands
    world.base.commands = _DieAfterOrder(real)
    with pytest.raises(_Die):
        world.at(9, 1)
    world.base.commands = real
    assert len(world.orders()) == 1 and world.state().order["status"] == "started"
    world.settings = replace(world.settings, feedback=False)
    world.restart()
    world.at(9, 2)
    assert len(world.orders()) == 1
    assert world.texts()[-1] == UNCONFIRMED
    order = world.state().order
    assert order["status"] == "skipped" and order["detail"] == "order_unconfirmed"
    world.at(9, 3)
    assert world.texts().count(UNCONFIRMED) == 1


def test_off_version_dies_after_ordering_and_on_version_resumes_the_original(tmp_path: Path) -> None:
    """끈 판이 목록 날에 주문한 직후 죽고 켠 판으로 켜면, 2.5의 표로 다시 정하지 않고 끈 판이 다시 켜졌을 때와
    같은 원래 안으로 이어 부른다. 틀린 불안(주문이 나갔는지 모름)도 "주문하지 않았다"도 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
    """
    world = FeedbackWorld(tmp_path, approval_days=0, feedback=False)
    world.at(7, 30)
    world.deliver()
    real = world.base.commands
    world.base.commands = _DieAfterOrder(real)
    with pytest.raises(_Die):
        for minute in range(31, 60):
            world.at(7, minute)
        for minute in range(0, 10):
            world.at(9, minute)
    world.base.commands = real
    assert len(world.orders()) == 1
    started = world.state().order
    assert started["status"] == "started" and "plan" not in started
    world.settings = replace(world.settings, feedback=True)
    world.restart()
    world.at(9, 20)
    orders = world.orders()
    assert len(orders) == 2 and orders[1] == orders[0]
    assert UNCONFIRMED not in world.texts()
    assert all("주문하지 않" not in text for text in world.texts())
    order = world.state().order
    assert order["status"] == "done"
    world.at(9, 21)
    assert len(world.orders()) == 2


@pytest.mark.parametrize("unreadable", [False, True])
def test_off_version_started_on_a_day_with_a_text_is_not_resumed(tmp_path: Path, unreadable: bool) -> None:
    """목록 날 08:20에 글을 보냈고 끈 판이 주문 명령을 부르기 직전에 죽었다. 켠 판은 고르지 않은 원래 안으로 잇지 않고
    주문이 나갔는지 모른다고 한 번 알린다(S65). 글의 표시를 읽지 못해도 같다.

    @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
    """
    world = FeedbackWorld(tmp_path, approval_days=0, feedback=False)
    world.at(7, 30)
    world.at(8)
    world.deliver()
    world.at(8, 20)
    world.text("삼성전자 빼줘")
    if unreadable:
        (held,) = [path for path in world.paths.root.rglob("*") if path.is_file() and "held" in str(path)]
        held.write_text("{broken", encoding="utf-8")
    real = world.base.commands

    class DieBeforeOrder(_DieAfterOrder):
        def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
            if module == "roboframework.trading" and args and args[0] == "run" and "--dry-run" not in args:
                raise _Die
            return self.real(module, args, timeout, interruptible)

    world.base.commands = DieBeforeOrder(real)
    with pytest.raises(_Die):
        for minute in range(0, 10):
            world.at(9, minute)
    world.base.commands = real
    started = world.state().order
    assert started["status"] == "started" and "plan" not in started and world.orders() == []
    world.settings = replace(world.settings, feedback=True)
    world.restart()
    world.at(9, 20)
    world.at(9, 21)
    assert world.orders() == []
    assert world.texts().count(UNCONFIRMED) == 1 and world.texts()[-1] == UNCONFIRMED
    order = world.state().order
    assert order["detail"] == "order_unconfirmed" and order["previous"] == started


def test_off_version_started_on_an_unapproved_approval_day_is_not_resumed(tmp_path: Path) -> None:
    """승인하는 날인데 승인이 적혀 있지 않은 `started`(안이 없음)는 켠 판이 이어 부르지 않고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
    """
    world = FeedbackWorld(tmp_path, approval_days=0, feedback=False)
    world.at(7, 30)
    world.deliver()
    real = world.base.commands
    world.base.commands = _DieAfterOrder(real)
    with pytest.raises(_Die):
        for minute in range(31, 60):
            world.at(7, minute)
        for minute in range(0, 10):
            world.at(9, minute)
    world.base.commands = real
    world.days.write(replace(world.state(), approval_needed=True, approval=None))
    world.settings = replace(world.settings, feedback=True)
    world.restart()
    world.at(9, 20)
    assert len(world.orders()) == 1
    assert world.texts()[-1] == UNCONFIRMED
    assert world.state().order["detail"] == "order_unconfirmed"


def test_skip_told_after_a_restart(world: FeedbackWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """(4) 쉬기를 적은 직후 죽으면, 다시 켤 때 버튼 닫기와 알림, done을 마저 한다. 이미 넣은 닫기는 다시 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("오늘은 쉬자")
    world.interpret(1, [{"op": "skip_day"}])
    real = TradingFeedback._tell_skip

    def die(self, state, texts):
        raise _Die

    monkeypatch.setattr(TradingFeedback, "_tell_skip", die)
    with pytest.raises(_Die):
        world.at(8, 11)
    assert world.outbox() == [] and world.state().order["detail"] == "feedback_skip"
    monkeypatch.setattr(TradingFeedback, "_tell_skip", real)
    world.restart()
    world.at(8, 11, 30)
    close, told = world.outbox()
    assert close == {"kind": "close_confirmation", "request_id": TRADE, "note": "오늘은 쉬기로 했어요"}
    assert told["text"].startswith("[모의매매] 2027-01-04 오늘은 쉬자는 뜻으로 이해했어요.")
    assert "feedback_skip_told" in world.state().notices
    assert feedback_files.read_done(world.paths, DAY.isoformat(), 1).outcome == "skip"
    world.at(8, 12)
    assert len(world.outbox()) == 2


def test_skip_close_already_in_the_outbox_is_not_put_twice(world: FeedbackWorld,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """(4) 닫기를 넣은 뒤 알림 전에 죽으면, 다시 켤 때 닫기는 다시 넣지 않고 알림만 넣는다.

    @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
    """
    world.morning()
    world.at(8, 10)
    world.text("오늘은 쉬자")
    world.interpret(1, [{"op": "skip_day"}])
    real = TelegramFolder.post_text

    def die(self, text):
        raise _Die

    monkeypatch.setattr(TelegramFolder, "post_text", die)
    with pytest.raises(_Die):
        world.at(8, 11)
    monkeypatch.setattr(TelegramFolder, "post_text", real)
    world.restart()
    world.at(8, 11, 30)
    kinds = [item["kind"] for item in world.outbox()]
    assert kinds == ["close_confirmation", "text"]


def test_queued_approved_revision_orders_without_a_wrong_reason(world: FeedbackWorld,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """(5) 넣은 뒤 put으로 적기 전에 죽은 바뀐 안을 승인하고 주문 시각에 다시 켜면, 정리한 뒤 그 조정으로 주문한다.
    정리한 뒤에도 넣은 기록이 없으면 "조정 파일이 바뀌었다"가 아니라 기록이 없다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    world.morning()
    world.at(8, 10)
    world.text("삼성전자 빼줘")
    world.interpret(1, [{"op": "drop", "ref": "o1"}])
    real = TradingFeedback._finish_put

    def die(self, state, request_id):
        raise _Die

    monkeypatch.setattr(TradingFeedback, "_finish_put", die)
    with pytest.raises(_Die):
        world.at(8, 11)
    monkeypatch.setattr(TradingFeedback, "_finish_put", real)
    assert world.state().requests[0]["status"] == "queued"
    world.deliver()
    world.press(f"{TRADE}-r1")
    world.restart()
    world.at(9, 1)
    assert world.orders()[0][3] == "--adjust"
    assert not any("조정 파일" in text for text in world.texts())


def test_revision_without_a_put_record_is_unclear(world: FeedbackWorld) -> None:
    """(5) 승인한 바뀐 안의 넣은 기록(put)이 상태 파일에 없으면 확실히 알 수 없음으로 알리고 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    revision = _revise(world)
    world.press(revision)
    state = world.state()
    world.days.write(replace(state, requests=tuple({**r, "status": "discarded"} for r in state.requests)))
    world.at(9, 1)
    assert world.orders() == []
    assert world.state().order["detail"] == "feedback_unclear"
    assert world.texts()[-1] == ("[모의매매] 2027-01-04 오늘 요청과 답의 상태를 확실히 알 수 없어 주문하지 않았다"
                                 "(승인한 바뀐 안을 넣은 기록이 없음).")


# ---- 목표가 바뀐 날(13.5.3)


def _remake(world: FeedbackWorld, content: str, hour: int, minute: int) -> None:
    folder = world.settings.targets_dir
    for path in (folder / f"{DAY}.json", folder / "service" / f"{DAY}.json", world.days.path(DAY)):
        path.unlink()
    world.base.targets_at(kst(DAY, hour, minute))
    (folder / f"{DAY}.json").write_text(content)
    world.loop.tick()


def _deliver_all(world: FeedbackWorld) -> list[str]:
    """목록 날의 다시 보낸 목록은 피드백의 요청이 아니므로 봇이 보낸 표시만 쓴다."""
    sent = []
    for item in world.folder.outbox():
        content = item.content or {}
        if content.get("kind") == "order_list" and content["request_id"] != LIST:
            world.folder.write_list_sent(content["request_id"], sent_at=world.now)
            sent.append(content["request_id"])
            world.folder.remove(item)
    return sent + world.deliver()


@pytest.mark.parametrize("answer", ["new", "old", "old_reask"])
def test_remade_targets_are_asked_again_with_feedback_on(world: FeedbackWorld, answer: str) -> None:
    """피드백을 켠 승인하는 날: 앞의 승인은 쓰지 않고 `-c1`로 다시 묻는다. 봇이 앞 요청을 다시 물은 `-k1`의 승인도 쓰지
    않는다. 새 요청의 승인만 원래 안으로 주문한다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world.morning()
    world.press(TRADE)
    _remake(world, '{"attempt": 34}', 8, 20)
    (content,) = [item for item in world.outbox() if item["kind"] == "confirmation"]
    assert content["request_id"] == f"{TRADE}-c1" and content["again"] is True and "supersedes" not in content
    assert world.deliver() == [f"{TRADE}-c1"]
    if answer == "new":
        world.press(f"{TRADE}-c1")
    if answer == "old_reask":
        world.base.now += timedelta(seconds=5)
        feedback_files.write_sent(world.paths, SentMark(
            f"{TRADE}-k1", "sent", sent_at=world.now, message_id=9, reasks=TRADE, plan="original"))
        world.press(f"{TRADE}-k1")
    world.at(9, 1)
    assert len(world.orders()) == (1 if answer == "new" else 0)
    assert world.state().approval == ("approved" if answer == "new" else "expired")


def test_text_after_the_remade_request_revises_the_new_plan(world: FeedbackWorld) -> None:
    """다시 물은 뒤의 글은 새 목표의 안을 바꾼다. 앞의 바뀐 안과 이름이 겹치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    old = _revise(world)
    world.press(old)
    _remake(world, '{"attempt": 34}', 8, 20)
    assert f"{TRADE}-c1" in world.deliver()
    world.at(8, 21)
    assert world.deliver() == []  # 앞의 글은 이미 다뤘다
    world.at(8, 25)
    world.text("하이닉스 빼줘")
    world.interpret(2, [{"op": "drop", "ref": "o2"}])
    world.at(8, 26)
    (revision,) = world.deliver()
    assert revision == f"{TRADE}-r2"
    world.press(revision)
    world.at(9, 1)
    (order,) = world.orders()
    assert str(world.adjust(revision)) in order


@pytest.mark.parametrize("is_sent", [True, False])
def test_remade_list_day_with_feedback_on(list_world: FeedbackWorld, is_sent: bool) -> None:
    """피드백을 켠 목록 날: 새 목록을 보냈으면 S65대로 주문하고, 보내지 못했으면 주문하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = list_world
    world.morning()
    world.folder.write_list_sent(LIST, sent_at=world.now)
    _remake(world, '{"attempt": 34}', 8, 20)
    if is_sent:
        assert _deliver_all(world) == [f"re{LIST}-1"]
    world.at(9, 1)
    assert len(world.orders()) == int(is_sent)


def test_remade_list_day_does_not_use_an_old_button(list_world: FeedbackWorld) -> None:
    """목록 날에 글을 보내 바뀐 안을 승인한 뒤 목표가 바뀌면, 그 승인으로 주문하지 않고 새 단추로 다시 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = list_world
    world.press(_revise(world))
    _remake(world, '{"attempt": 34}', 8, 20)
    _deliver_all(world)
    world.at(8, 21)
    (content,) = [item for item in world.outbox() if item["kind"] == "confirmation"]
    assert content["request_id"] == f"{LIST}-c1" and content["again"] is True
    world.deliver()
    world.press(f"{LIST}-c1")
    world.at(9, 1)
    (order,) = world.orders()
    assert "--adjust" not in order


@pytest.mark.parametrize("approval_days", [3, 0])
@pytest.mark.parametrize("trouble", ["outbox", "restart_after_open", "dry_run_fails"])
def test_old_answers_are_not_used_when_the_new_request_was_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approval_days: int, trouble: str
) -> None:
    """피드백을 켠 날에 새 목표를 기록에 적은 뒤 보내지 못했으면, 앞의 승인도 답 없는 목록도 새 목표의 주문이 되지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
    """
    world = FeedbackWorld(tmp_path, approval_days=approval_days)
    morning = world.morning()
    if approval_days:
        world.press(TRADE)
    else:
        world.folder.write_list_sent(morning, sent_at=world.now)

    class Died(Exception):
        pass

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(28, "full") if trouble == "outbox" and not approval_days else Died

    with monkeypatch.context() as patch:
        patch.setattr(TelegramFolder, "post_order_list", fail)
        patch.setattr(TelegramFolder, "post_confirmation", fail)
        try:
            _remake(world, '{"attempt": 34}', 8, 20)
        except Died:
            world.restart()
    if trouble == "dry_run_fails":
        world.dry_code = 1
        world.at(8, 40)
    world.at(9, 1)
    world.at(9, 2)
    assert world.orders() == []
