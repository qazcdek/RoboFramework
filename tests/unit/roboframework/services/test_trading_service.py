"""매매 서비스(와 목표 서비스를 함께 돌린 하루)의 단위 테스트. 시계와 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import hashlib
import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.commands import CommandResult
from roboframework.services.targets import TargetsLoop, TargetsServiceSettings, result_path
from roboframework.services.telegram_folder import StoredAnswer, TelegramFolder
from roboframework.services.trading import (
    TradingDays,
    TradingDayState,
    TradingLoop,
    TradingServiceSettings,
)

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
        self.dry_run = CommandResult(0, "order c1 buy 005930 3: approved\n", "")
        self.writes_preview = True
        self.order_code = 0
        self.writes_result = True

    def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        self.calls.append((module, tuple(args)))
        assert timeout > 0
        if args[0] == "targets":
            assert interruptible
            day = args[args.index("--date") + 1]
            if self.targets_code == 0:
                (self.settings.targets_dir / f"{day}.json").write_text("{}")
                return CommandResult(0, "{}", "")
            reason = {"targets": None, "reason": "stale", "message": "prices are old"}
            return CommandResult(self.targets_code, json.dumps(reason), "error: prices are old\n")
        if "--dry-run" in args:
            out = Path(args[args.index("--preview-out") + 1])
            day = date.fromisoformat(out.stem)
            if self.writes_preview and self.dry_run.code in (0, 3):
                out.write_text(json.dumps(preview_of(day)))
            return self.dry_run
        assert not interruptible
        if self.writes_result:
            record = {
                "at": self.clock().isoformat(),
                "status": "done",
                "exit_code": self.order_code,
                "message": None,
                "orders": [{"symbol": "005930", "side": "buy", "quantity": "3", "status": "filled"}],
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
        self, tmp_path: Path, *, approval_days: int = 3, holidays: object = None, mode: str | None = "paper"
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
        )
        self.now = kst(DAY, 7)
        self.commands = FakeCommands(self.settings, lambda: self.now)
        self.stop = threading.Event()
        self.loop = TradingLoop(self.settings, self.commands, self.stop, clock=lambda: self.now)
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
        return [item["text"] for item in self.outbox()]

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
    preview_file = world.settings.trading_dir / "service" / "previews" / "2027-01-04.json"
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
    assert world.commands.names()[-2:] == ["targets", "run"]
    assert world.days.read(nxt).approval_needed is False


def test_zero_approval_days_never_asks(tmp_path: Path) -> None:
    """승인 거래일 수가 0이면 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#135-승인과-알림
    """
    world = World(tmp_path, approval_days=0)
    for moment in (kst(DAY, 7, 30), kst(DAY, 8), kst(DAY, 9, 1)):
        world.at(moment)
    assert world.commands.names() == ["targets", "run"]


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


@pytest.mark.parametrize("content", [None, "not json", '{"format": "other", "format_version": 1}'])
def test_missing_or_broken_preview_sends_no_confirmation(tmp_path: Path, content: str | None) -> None:
    """미리 보기 파일이 없거나 깨졌으면 주문 목록도 확인 요청도 보내지 않고 알리며 그날 멈춘다.

    지난 회차의 파일이 남아 있어도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1351-승인-요청-메시지
    """
    world = World(tmp_path)
    previews = world.settings.trading_dir / "service" / "previews"
    previews.mkdir(parents=True)
    (previews / "2027-01-04.json").write_text(json.dumps(preview_of(DAY)))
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
    """확인 요청 전에 사본이 바뀌었으면 승인 요청을 보내지 않고 그날 멈춘다. 옛 상태 파일(사본 없음)도 같다.

    @doc: knowledge/semantic/design/Deploy.md#133-하루의-차례
    """
    world = World(tmp_path)
    world.at(kst(DAY, 7, 30))
    (world.settings.trading_dir / "service" / "targets" / "2027-01-04.json").write_text('{"changed": true}')
    world.at(kst(DAY, 8))

    assert all(item["kind"] == "text" for item in world.outbox())
    assert world.texts() == ["[모의매매] 2027-01-04 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: 목표 파일이 목표를 받은 뒤 바뀜"]

    (tmp_path / "old").mkdir()
    old = World(tmp_path / "old", approval_days=0)
    old.at(kst(DAY, 7, 30))
    state = old.days.read(DAY)
    old.days.write(replace(state, targets={k: v for k, v in state.targets.items() if k != "copy"}))
    old.at(kst(DAY, 9, 1))
    assert "run" not in old.commands.names()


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

    for moment in (kst(DAY, 7, 30), kst(DAY, 9, 1)):
        world.at(moment)

    assert world.texts()[-1] == "[모의매매] 2027-01-04 주문 결과: 끝나지 못함 (종료 코드 1)\nstopped: BrokerError: down"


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
    assert read.data_dir is None
    data = TradingServiceSettings.from_env({**environ, "ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data")})
    assert data.data_dir == tmp_path / "data"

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
