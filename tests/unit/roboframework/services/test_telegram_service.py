"""텔레그램 봇 서비스의 단위 테스트. 연결과 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import io
import json
import threading
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.marketdata import FailureKind
from roboframework.notify.telegram import (
    ChatMessage,
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    MessageContent,
    TelegramError,
    TelegramMaybeSent,
    TelegramNotSent,
)
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_live import LiveDesk
from roboframework.services.telegram_service import (
    CONFLICT_WAIT,
    FIRST_BACKOFF,
    HELP_TEXT,
    CHAT_REPLY_TEXT,
    BotLoop,
    HOLD_LIMIT,
    MAYBE_SENT_LIMIT,
    OUTBOX_BUDGET,
    TelegramInUseError,
    TelegramLock,
    TelegramServiceSettings,
)
from roboframework.storage.master_files import MasterFileStore

NOW = datetime(2027, 1, 4, 0, 0, tzinfo=UTC)


class FakeBot:
    """보낸 것을 적고 정해 둔 사건과 오류를 주는 가짜 연결.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.confirmations: list[tuple[str, str, datetime]] = []
        self.events: list[object] = []
        self.poll_error: TelegramError | None = None
        self.send_error: TelegramError | None = None
        # 보내기마다 받은 선택(quick, timeout_seconds). 봇 고리는 언제나 기다리지 않고 보낸다.
        self.options: list[tuple[bool, float | None]] = []
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def send_text(self, text: str, *, quick: bool = False, timeout_seconds: float | None = None) -> object:
        self.options.append((quick, timeout_seconds))
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(text)
        return ()

    def send_confirmation(
        self, request_id: str, text: str, *, expires_at: datetime, quick: bool = False, timeout_seconds: float | None = None
    ) -> object:
        self.options.append((quick, timeout_seconds))
        if self.send_error is not None:
            raise self.send_error
        self.confirmations.append((request_id, text, expires_at))
        return None

    def poll(self, timeout: int = 25, *, quick: bool = False, send_timeout_seconds: float | None = None) -> tuple[object, ...]:
        assert timeout == 10 and quick and send_timeout_seconds == 3.0
        if self.poll_error is not None:
            raise self.poll_error
        events, self.events = tuple(self.events), []
        return events


class FakeCommands:
    """부른 명령을 적고 성공을 주는 가짜.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        self.calls.append((module, tuple(args)))
        return CommandResult(0, f"{module} {' '.join(args)} ok\n", "")


@pytest.fixture(autouse=True)
def _posted_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함 파일 이름의 시각을 시험의 `NOW`로 맞춘다(늦게 보낸 글의 만든 때 줄은 그것을 보는 시험에서만 나온다)."""
    from types import SimpleNamespace

    from roboframework.services import telegram_folder

    monkeypatch.setattr(telegram_folder, "time", SimpleNamespace(time_ns=lambda: int(NOW.timestamp()) * 10**9))


@pytest.fixture
def setup(tmp_path: Path) -> tuple[BotLoop, FakeBot, TelegramFolder, FakeCommands]:
    """가짜 연결과 명령, 임시 텔레그램 폴더로 만든 봇 고리.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    bot, folder, commands = FakeBot(), TelegramFolder(tmp_path), FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, monotonic=bot.monotonic)
    return loop, bot, folder, commands


def _command(name: CommandName, *args: str) -> Command:
    return Command(name=name, args=args, message_id=1, sent_at=NOW)


def test_outbox_is_sent_in_order_and_removed(setup) -> None:
    """보낼 함을 둔 순서로 보내고 지운다. 확인 요청은 버튼과 만료를 붙여 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    loop, bot, folder, _ = setup
    folder.post_text("first")
    folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(hours=1))
    folder.post_text("third")

    assert loop.step() == 0.0

    assert bot.sent == ["first", "third"]
    assert bot.confirmations == [("trade-2027-01-04", "approve?", NOW + timedelta(hours=1))]
    assert list(folder.outbox()) == []


def test_unsendable_items_move_to_failed_and_the_rest_go_on(setup) -> None:
    """만료된 확인 요청, 틀린 파일, 텔레그램이 400으로 거절한 것은 failed/로 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    loop, bot, folder, _ = setup
    folder.post_confirmation("old", "approve?", expires_at=NOW - timedelta(minutes=1))
    (folder.folder / "outbox" / "0-broken.json").write_text("{")
    loop.send_outbox()
    assert sorted(path.name for path in (folder.folder / "failed").iterdir())[0] == "0-broken.json"
    assert len(list((folder.folder / "failed").iterdir())) == 2

    folder.post_text("refused")
    bot.send_error = TelegramError("bad", code=400)
    loop.send_outbox()
    assert len(list((folder.folder / "failed").iterdir())) == 3


def test_connection_failure_keeps_the_outbox_and_backs_off(setup) -> None:
    """연결이 실패하면 보낼 것을 남기고 5초부터 두 배씩 기다린다. 성공하면 처음으로 돌아간다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    folder.post_text("later")
    bot.send_error = TelegramError("down", kind=FailureKind.TRANSIENT, code=502)

    tries = []
    for _ in range(3):
        before = len(bot.options)
        assert loop.step() == 0.0  # 기다리지 않고 받기로 간다
        tries.append(len(bot.options) - before)
        loop.step()  # 다음에 보낼 시각 전에는 보내지 않는다
        assert len(bot.options) == before + 1
        bot.now += FIRST_BACKOFF * 2 ** len(tries[:-1]) - 0.5
        loop.step()
        assert len(bot.options) == before + 1
        bot.now += 0.5
    assert tries == [1, 1, 1] and len(list(folder.outbox())) == 1

    bot.send_error = None
    bot.now += 60  # 셋째 실패 뒤에는 그 파일만 1분 기다린다(뒤로 돌림)
    assert loop.step() == 0.0
    assert bot.sent == ["later"]
    bot.poll_error = TelegramError("down", code=502)
    assert loop.step() == FIRST_BACKOFF


def test_conflict_waits_a_minute(setup) -> None:
    """다른 곳의 봇이 받고 있어 409가 오면 1분 기다린다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, _, _ = setup
    bot.poll_error = TelegramError("conflict", code=409)
    assert loop.step() == CONFLICT_WAIT


def test_button_answers_go_to_the_answer_file(setup) -> None:
    """버튼 응답을 답 파일에 쓰고, 처음 답만 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    loop, bot, folder, _ = setup
    bot.events = [
        ConfirmationAnswer(request_id="trade-2027-01-04", decision=Decision.APPROVED, expired=False, answered_at=NOW),
        ConfirmationAnswer(request_id="trade-2027-01-04", decision=Decision.REJECTED, expired=False, answered_at=NOW),
    ]

    loop.step()

    answer = folder.read_answer("trade-2027-01-04")
    assert (answer.decision, answer.expired) == ("approved", False)


def test_commands_call_only_status_halt_and_resume(setup) -> None:
    """/status는 주문 기록과 위험 관리 상태, /halt와 /resume은 긴급 정지 명령을 부른다. 나머지는 도움말이다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, bot, _, commands = setup
    bot.events = [
        _command(CommandName.STATUS),
        _command(CommandName.HALT, "test", "run"),
        _command(CommandName.RESUME),
        _command(CommandName.HELP),
        _command(CommandName.UNKNOWN),
    ]

    loop.step()

    assert commands.calls == [
        ("roboframework.trading", ("status",)),
        ("roboframework.risk", ("status",)),
        ("roboframework.risk", ("halt", "--reason", "telegram: test run")),
        ("roboframework.risk", ("resume",)),
    ]
    assert bot.sent[0].startswith("[주문 기록]\nroboframework.trading status ok")
    assert "[위험 관리]\nroboframework.risk status ok" in bot.sent[0]
    assert bot.sent[3:] == [HELP_TEXT, HELP_TEXT]
    paper, controls = HELP_TEXT.split("\n\n", 1)
    assert paper.startswith("쓸 수 있는 명령\n모의투자 조회\n")
    assert "/paper_portfolio" in paper and "조회 시각" in paper
    assert "/paper_fills" in paper and "기존 /fills" in paper
    assert controls.startswith("계좌 상태·제어\n")
    assert all(command in controls for command in ("/status", "/halt", "/resume", "/auto"))
    assert "/paper_halt" in controls and "/paper_resume" in controls
    assert "연결된 모든 계좌 긴급 정지" in controls


def test_failed_command_shows_its_exit_code(setup) -> None:
    """실패한 명령은 출력과 종료 코드를 답한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, _, _, _ = setup
    loop._run_module = lambda module, args, timeout, interruptible: CommandResult(2, "", "no risk settings\n")
    assert loop.answer_command("resume", ()) == "[긴급 정지 끄기]\nno risk settings\n(종료 코드 2)"


def test_lock_allows_one_bot_per_folder(tmp_path: Path) -> None:
    """같은 텔레그램 폴더에는 봇 하나만 돈다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    folder = TelegramFolder(tmp_path)
    with TelegramLock(folder):
        with pytest.raises(TelegramInUseError):
            with TelegramLock(folder):
                pass
    with TelegramLock(folder):
        pass


def test_settings_need_an_existing_folder(tmp_path: Path) -> None:
    """텔레그램 폴더는 이미 있는 절대 경로다.

    @doc: knowledge/semantic/design/Deploy.md#141-설정
    """
    assert TelegramServiceSettings.from_env({"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path)}).telegram_dir == tmp_path
    for value in ("", "relative", str(tmp_path / "none")):
        with pytest.raises(ValueError, match="ROBOFRAMEWORK_TELEGRAM_DIR"):
            TelegramServiceSettings.from_env({"ROBOFRAMEWORK_TELEGRAM_DIR": value})


def test_run_commands_refuse_bad_settings(tmp_path: Path) -> None:
    """설정이 틀리거나 토큰이 없으면 run trading과 run telegram은 2로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    stop = threading.Event()
    stop.set()
    environ = {"ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "beat")}
    assert main(["run", "trading"], environ=environ, stop=stop) == 2
    telegram = {**environ, "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path), "TELEGRAM_CHAT_ID": "1"}
    assert main(["run", "telegram"], environ=telegram, stop=stop) == 2


def test_second_bot_on_the_same_folder_returns_three(tmp_path: Path) -> None:
    """같은 텔레그램 폴더를 다른 봇이 쓰고 있으면 run telegram은 3으로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    stop = threading.Event()
    stop.set()
    environ = {
        "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "beat"),
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path),
        "TELEGRAM_CHAT_ID": "1",
        "TELEGRAM_BOT_TOKEN": "bot-token-value",
    }
    with TelegramLock(TelegramFolder(tmp_path)):
        assert main(["run", "telegram"], environ=environ, stop=stop) == 3


def test_status_shows_the_member_session(tmp_path: Path) -> None:
    """계좌 폴더가 있으면 /status 끝에 회원 로그인 확인의 상태 글을 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    from roboframework.services.session_check import SessionStore

    trading = tmp_path / "trading"
    telegram = tmp_path / "telegram"
    telegram.mkdir()
    SessionStore(trading).write(
        {"status": "signed_in_again", "checked_at": "2027-01-04T07:40:00+09:00"}
    )
    bot, commands = FakeBot(), FakeCommands()
    loop = BotLoop(
        bot, TelegramFolder(telegram), commands, threading.Event(), clock=lambda: NOW, monotonic=bot.monotonic,
        trading_dir=trading,
    )
    text = loop.answer_command("status", ())
    assert text.endswith("[이력 올리기]\n이력 올리기: 다시 로그인함 (2027-01-04 07:40 확인)")


# ---- 자동 투자 스위치(14.4, 13.10) ----


def _auto_loop(
    tmp_path: Path, *, account: str | None = None, data_dir: Path | None = None, live_dir: Path | None = None
) -> tuple[BotLoop, FakeBot, TelegramFolder, FakeCommands, Path]:
    trading, telegram = tmp_path / "trading", tmp_path / "telegram"
    trading.mkdir()
    telegram.mkdir()
    bot, folder, commands = FakeBot(), TelegramFolder(telegram), FakeCommands()
    live = None
    if live_dir is not None:
        halt_dir = tmp_path / "live_halt"
        halt_dir.mkdir()
        live = LiveDesk(str(live_dir), str(halt_dir), paper=folder)
    loop = BotLoop(
        bot, folder, commands, threading.Event(), clock=lambda: NOW, monotonic=bot.monotonic,
        trading_dir=trading, account=account, data_dir=data_dir, live=live,
    )
    return loop, bot, folder, commands, trading


def test_auto_shows_the_switch_without_writing(tmp_path: Path) -> None:
    """/auto는 계좌 폴더의 스위치를 읽기만 한다. 없으면 켜짐, 꺼졌으면 바꾼 곳과 시각과 까닭, 망가졌으면 꺼짐과 까닭.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    import json

    loop, _, _, commands, trading = _auto_loop(tmp_path)
    assert loop.answer_command("auto", ()) == "[자동 투자] 켜짐"
    switch = trading / "auto_trading.json"
    switch.write_text(
        json.dumps({"enabled": False, "changed_at": "2027-01-04T00:00:00+00:00", "changed_by": "app", "reason": "연말 휴가"})
    )
    assert loop.answer_command("auto", ("status",)) == "[자동 투자] 꺼짐 (앱, 2027-01-04 09:00, 까닭: 연말 휴가)"
    switch.write_text("{broken")
    assert loop.answer_command("auto", ()).startswith("[자동 투자] 꺼짐 (스위치 파일이 망가짐: auto_trading.json")
    assert commands.calls == []
    assert sorted(path.name for path in trading.iterdir()) == ["auto_trading.json"]


@pytest.mark.parametrize(("account", "told"), [
    (None, "[자동 투자] 켜짐"), ("", "[자동 투자] 켜짐"), ("paper", "[자동 투자] 켜짐"), ("live", "[자동 투자] 꺼짐 (-)"),
    ("real", "[자동 투자] 상태를 읽지 못했다: ROBOFRAMEWORK_ACCOUNT must be paper or live")])
def test_auto_reads_the_switch_of_the_account(tmp_path: Path, account: str | None, told: str) -> None:
    """스위치 파일이 없으면 모의는 켜짐, 실전은 꺼짐이다. 계좌의 이름이 틀려도 봇은 뜨고 상태만 모른다고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    _, bot, folder, commands, trading = _auto_loop(tmp_path)
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, monotonic=bot.monotonic,
                   trading_dir=trading, account=account)
    assert loop.answer_command("auto", ()).startswith(told)


def test_auto_off_and_on_hand_a_request_to_the_trading_service(tmp_path: Path) -> None:
    """/auto off [까닭]과 /auto on은 텔레그램 폴더에 요청 하나를 두고(요청 시각은 메시지의 보낸 시각), 스위치 파일은 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    from roboframework.services.telegram_service import AUTO_HANDED, AUTO_OFF_HANDED

    loop, _, folder, commands, trading = _auto_loop(tmp_path)
    sent = NOW - timedelta(minutes=3)
    reply = loop.answer_command("auto", ("off", "연말", "휴가"), sent_at=sent)
    assert reply == AUTO_OFF_HANDED
    assert "도는 중이면 끝난 뒤에 바뀐다" in reply and "/halt" in reply
    request = folder.peek_auto_request()
    assert (request.enabled, request.reason, request.requested_at) == (False, "연말 휴가", sent)
    assert loop.answer_command("auto", ()).endswith("\n처리를 기다리는 요청: 끄기")

    assert folder.take_auto_request() == request
    folder.finish_auto_request()
    assert loop.answer_command("auto", ("ON", "ignored"), sent_at=NOW) == AUTO_HANDED
    request = folder.peek_auto_request()
    assert (request.enabled, request.reason, request.requested_at) == (True, None, NOW)
    assert not (trading / "auto_trading.json").exists()
    assert commands.calls == []


def test_fills_only_passes_the_request_from_the_bot_to_the_paper_folder(tmp_path: Path) -> None:
    """보낸 시각으로 요청을 하나 남기고 접수만 답한다. 처리 중인 같은 날 요청도 합친다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, bot, folder, commands, trading = _auto_loop(tmp_path)
    sent = NOW - timedelta(seconds=30)
    bot.events = [
        Command(name=CommandName.FILLS, args=(), message_id=1, sent_at=sent),
        Command(name=CommandName.FILLS, args=(), message_id=2, sent_at=NOW),
    ]
    loop.step()
    assert ["요청했어요" in text for text in bot.sent] == [True, False] and "이미 받았어요" in bot.sent[-1]
    assert commands.calls == [] and list(trading.iterdir()) == []
    assert (folder.folder / "fills_request.json").stat().st_mode & 0o777 == 0o600
    assert folder.take_fills_request() == sent
    assert "이미 받았어요" in loop.answer_command("fills", (), sent_at=NOW)
    assert folder.take_fills_request() == sent and not (folder.folder / "fills_request.json").exists()
    folder.finish_fills_request()
    assert folder.take_fills_request() is None


@pytest.mark.parametrize(("account", "args", "days_before"), [(None, ("live",), 0), ("live", (), 0), ("unknown", (), 0), (None, (), 1)])
def test_fills_rejects_arguments_and_non_paper_or_old_requests(
    tmp_path: Path, account: str | None, args: tuple[str, ...], days_before: int
) -> None:
    """인자, 다른 계좌와 다른 날의 요청으로는 파일을 쓰거나 명령을 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, _, folder, commands, _ = _auto_loop(tmp_path, account=account)
    reply = loop.answer_command("fills", args, sent_at=NOW - timedelta(days=days_before))
    assert reply.startswith("[모의매매]") and "요청했어요" not in reply
    assert folder.take_fills_request() is None and commands.calls == []
    assert "/fills" in HELP_TEXT


def _portfolio_snapshot(*positions: tuple[str, str], mode: str = "paper") -> dict:
    return {
        "mode": mode, "taken_at": "2027-01-03T23:58:22+00:00", "balances": [], "open_orders": [],
        "positions": [
            {"instrument": {"market": "KR", "symbol": code, "asset_class": "stock"},
             "quantity": quantity, "average_price": "75000"}
            for code, quantity in positions
        ],
        "account_id": "private-account-12345678", "path": "/fake/account-folder",
    }  # fmt: skip


def _portfolio_journal(trading: Path, adopted: dict, latest: dict | None = None) -> Path:
    rows = [{"type": "adopted", "snapshot": adopted, "baseline_equity": "500000"}]
    if latest is not None:
        rows.append({"type": "snapshot", "run": "fake-daily", "snapshot": latest})
    journal = trading / "journal.jsonl"
    journal.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return journal


def _portfolio_master(data: Path) -> None:
    file = "kospi_code.mst"
    rows = {"005930": "삼성전자", "000660": "SK하이닉스"}
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        lines = [f"{code:<9}{'KR7' + code + '003':<12}{name}" + "S" * 227 for code, name in rows.items()]
        archive.writestr(file, "\n".join(lines).encode("cp949"))
    MasterFileStore(data).write(Market.KR, file, content.getvalue(), datetime(2027, 1, 3, tzinfo=UTC))


def test_paper_portfolio_uses_the_latest_paper_snapshot_and_local_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """앱과 같은 저장 조회를 읽어 가격이 없어도 종목과 수량, 한국 시각만 보여준다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    from roboframework.api import reading

    data = tmp_path / "data"
    _portfolio_master(data)
    loop, bot, folder, commands, trading = _auto_loop(tmp_path, account="paper", data_dir=data)
    latest = _portfolio_snapshot(("005930", "7"), ("00A1B2", "2.50"), ("000660", "12"))
    journal = _portfolio_journal(trading, _portfolio_snapshot(("035420", "99")), latest)
    with journal.open("a", encoding="utf-8") as stream:
        stream.write('{"type": "snapshot",')
    original = journal.read_bytes()
    monkeypatch.setattr(reading, "read_market", lambda *args: pytest.fail("looked up market prices"))
    bot.events = [Command(name=CommandName.PAPER_PORTFOLIO, args=(), message_id=1, sent_at=NOW)]
    loop.step()

    (text,) = bot.sent
    assert "2027-01-04 08:58:22 (한국 시각)" in text
    assert text.splitlines()[-3:] == ["SK하이닉스  12주", "삼성전자  7주", "00A1B2  2.5주"]
    assert all(raw not in text for raw in ("035420", "000660", "005930", "75000", "private-account", "/fake/"))
    assert commands.calls == [] and list(trading.iterdir()) == [journal] and journal.read_bytes() == original
    assert list(folder.outbox()) == []


def test_live_portfolio_shows_local_names_without_reading_the_paper_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """실전 파일의 종목만 이름으로 보여주며 모의 장부와 증권사에 접근하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    from roboframework.api import reading

    data, live = tmp_path / "data", tmp_path / "live"
    _portfolio_master(data)
    live.mkdir()
    positions = [{"symbol": "005930", "quantity": "7"}, {"symbol": "00A1B2", "quantity": "2.5"}]
    snapshot = {"version": 1, "as_of": "2027-01-03T23:58:22+00:00", "positions": positions}
    file = live / "live_portfolio.json"
    file.write_text(json.dumps(snapshot), encoding="utf-8")
    loop, bot, _, commands, trading = _auto_loop(tmp_path, data_dir=data, live_dir=live)
    _portfolio_journal(trading, _portfolio_snapshot(("000660", "28")))
    monkeypatch.setattr(reading, "read_journal", lambda *args: pytest.fail("read an account journal"))
    monkeypatch.setattr(reading, "read_market", lambda *args: pytest.fail("looked up market prices"))
    bot.events = [Command(name=CommandName.LIVE_PORTFOLIO, args=(), message_id=1, sent_at=NOW)]
    loop.step()

    (reply,) = bot.sent
    assert reply.startswith("[실전매매] 보유 종목\n조회 기준 2027-01-04 08:58:22")
    assert reply.splitlines()[-2:] == ["삼성전자  7주", "00A1B2  2.5주"]
    assert "005930" not in reply and "SK하이닉스" not in reply and commands.calls == []
    assert "/live_portfolio" in loop.answer_command("help", ())
    assert "쪽 번호 하나" in loop.answer_command("live_portfolio", ("0",))
    assert "1~1쪽" in loop.answer_command("live_portfolio", ("2",))
    file.write_text('{"bad": "/fake/account-folder"}', encoding="utf-8")
    assert loop.answer_command("live_portfolio", ()) == "[실전매매] 실전 계좌의 보유 종목을 읽지 못했어요."
    file.unlink()
    assert "기록이 아직 없어요" in loop.answer_command("live_portfolio", ())


def test_live_portfolio_never_falls_back_to_a_paper_folder(tmp_path: Path) -> None:
    """실전 창구가 없거나 모의와 폴더가 겹쳐도 모의 보유를 실전으로 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    loop, _, folder, _, trading = _auto_loop(tmp_path)
    _portfolio_journal(trading, _portfolio_snapshot(("005930", "7")))
    assert "설정되지 않아" in loop.answer_command("live_portfolio", ())
    assert "/live_portfolio" not in loop.answer_command("help", ())
    loop._live = LiveDesk(str(folder.folder), "", paper=folder)
    assert loop.answer_command("live_portfolio", ()) == "[실전매매] 실전 계좌의 보유 종목을 읽지 못했어요."


def test_paper_portfolio_uses_codes_if_the_local_master_cannot_be_unpacked(tmp_path: Path) -> None:
    """수신 확인이 있는 마스터라도 열 수 없으면 종목 코드를 표시한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    data = tmp_path / "data"
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("kospi_code.mst", b"saved master")
    invalid_zip = bytearray(content.getvalue())
    header = invalid_zip.index(b"PK\x01\x02")
    invalid_zip[header + 10 : header + 12] = (123).to_bytes(2, "little")
    MasterFileStore(data).write(Market.KR, "kospi_code.mst", bytes(invalid_zip), datetime(2027, 1, 3, tzinfo=UTC))
    loop, _, _, _, trading = _auto_loop(tmp_path, data_dir=data)
    _portfolio_journal(trading, _portfolio_snapshot(("005930", "7")))
    assert "005930  7주" in loop.answer_command("paper_portfolio", ())


def test_paper_portfolio_pages_show_each_holding_once_and_fit_a_message(tmp_path: Path) -> None:
    """20종목씩 순서대로 보이며 마지막 쪽과 잘못 고른 쪽을 표시한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, _, _, commands, trading = _auto_loop(tmp_path)
    codes = [f"{number:06d}" for number in range(1, 44)]
    _portfolio_journal(trading, _portfolio_snapshot(*((code, "9" * 28) for code in reversed(codes))))
    seen = []
    for page in range(1, 4):
        args = () if page == 1 else (f"{page:02d}",)
        reply = loop.answer_command("paper_portfolio", args)
        assert f"{page}/3쪽 · 총 43종목" in reply and len(reply.encode("utf-16-le")) // 2 <= 3900
        seen.extend(line.split()[0] for line in reply.splitlines() if line.endswith("주"))
        assert (f"다음 쪽 /paper_portfolio {page + 1}" in reply) is (page < 3)
    assert seen == codes and "1~3쪽" in loop.answer_command("paper_portfolio", ("4",))
    assert commands.calls == []


def test_paper_portfolio_hides_only_invalid_positions_on_the_page(tmp_path: Path) -> None:
    """표시할 수 없는 행의 원문은 버리고 같은 쪽의 다른 보유는 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, _, _, _, trading = _auto_loop(tmp_path)
    _portfolio_journal(trading, _portfolio_snapshot(("12345678-01", "3"), ("005930", "12"), ("000660", "9" * 39)))
    reply = loop.answer_command("paper_portfolio", ())
    assert "005930  12주" in reply and "보유 항목 2개는 읽지 못했어요" in reply
    assert "12345678-01" not in reply and "000660" not in reply and "9" * 39 not in reply


@pytest.mark.parametrize("args", [("0",), ("-1",), ("+1",), ("2", "3"), ("１",), ("9" * 5000,), ("live",)])
def test_paper_portfolio_rejects_malformed_pages_before_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]) -> None:
    """양의 ASCII 쪽 번호 하나만 받고 원본 인자는 답에 내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    from roboframework.api import reading

    loop, _, _, _, trading = _auto_loop(tmp_path)
    _portfolio_journal(trading, _portfolio_snapshot())
    monkeypatch.setattr(reading, "read_journal", lambda *args: pytest.fail("read the journal for a bad page"))
    assert "양의 쪽 번호 하나" in loop.answer_command("paper_portfolio", args)


@pytest.mark.parametrize(("case", "expected"), [
    ("missing", "조회 기록이 아직 없어요"), ("empty", "보유 종목이 없어요"), ("unconfigured", "폴더가 설정되지 않아"),
    ("broken", "읽지 못했어요"), ("deep_json", "읽지 못했어요"), ("read_error", "읽지 못했어요"),
    ("bot_live", "모의 계좌에서만"), ("bot_unknown", "모의 계좌에서만"), ("marker", "모의 계좌에서만"),
    ("dangling_marker", "모의 계좌에서만"), ("last_live", "모의 계좌에서만"),
    ("unsafe_symbol", "읽지 못했어요"), ("journal_link", "읽지 못했어요"),
])  # fmt: skip
def test_paper_portfolio_distinguishes_absence_and_failure_without_exposing_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, expected: str
) -> None:
    """없는 기록, 빈 보유, 읽기 실패와 실전 경계를 구분해 안전한 말로 답한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    from roboframework.api import reading

    bot_mode = {"bot_live": "live", "bot_unknown": "sandbox"}.get(case)
    loop, _, _, commands, trading = _auto_loop(tmp_path, account=bot_mode)
    if case == "unconfigured":
        loop._trading_dir = None
    secret = "/fake/account-folder/12345678-01"
    if case not in ("missing", "unconfigured"):
        positions = () if case == "empty" else ((secret if case == "unsafe_symbol" else "005930", "7"),)
        latest = _portfolio_snapshot(*positions, mode="live" if case == "last_live" else "paper")
        journal = _portfolio_journal(trading, _portfolio_snapshot(), latest)
        if case == "broken":
            journal.write_text(f"{{wrong record {secret}\n", encoding="utf-8")
        if case == "deep_json":
            journal.write_text("[" * 2000 + "]" * 2000 + "\n", encoding="utf-8")
        if case == "marker":
            (trading / "account.json").write_text(secret, encoding="utf-8")
        if case == "dangling_marker":
            (trading / "account.json").symlink_to("missing")
        if case == "journal_link":
            behind = trading / "other.jsonl"
            journal.rename(behind)
            journal.symlink_to(behind)
        if case == "read_error":
            def unreadable(*args):
                raise OSError(secret)

            monkeypatch.setattr(reading, "read_journal", unreadable)
    reply = loop.answer_command("paper_portfolio", ())
    assert expected in reply and secret not in reply and "12345678-01" not in reply
    if case == "empty":
        assert "2027-01-04 08:58:22" in reply
    if case in ("marker", "dangling_marker", "bot_live", "bot_unknown", "last_live", "journal_link"):
        assert "005930" not in reply
    assert commands.calls == []
    assert "/paper_portfolio" in HELP_TEXT and "/paper_fills" in HELP_TEXT and "/fills" in HELP_TEXT
    assert loop.answer_command("portfolio", ()) == HELP_TEXT


def test_on_does_not_overwrite_a_pending_off(tmp_path: Path) -> None:
    """처리되지 않은 끄기가 있으면 켜기는 그것을 덮지 않고 넘기지 않는다. 끄기는 켜기를 덮는다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    from roboframework.services.telegram_service import AUTO_ON_HELD

    loop, _, folder, _, _ = _auto_loop(tmp_path)
    loop.answer_command("auto", ("off",), sent_at=NOW)
    assert loop.answer_command("auto", ("on",), sent_at=NOW) == AUTO_ON_HELD
    assert folder.peek_auto_request().enabled is False

    folder.take_auto_request()
    folder.finish_auto_request()
    loop.answer_command("auto", ("on",), sent_at=NOW)
    loop.answer_command("auto", ("off",), sent_at=NOW)
    assert folder.peek_auto_request().enabled is False


def test_handle_passes_the_message_time(setup) -> None:
    """받은 명령은 메시지의 보낸 시각을 요청 시각으로 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, bot, folder, _ = setup
    sent = NOW - timedelta(minutes=20)
    seen: list[object] = []
    loop.answer_command = lambda name, args, sent_at=None: seen.append(sent_at) or "ok"  # type: ignore[method-assign]
    bot.events = [Command(name=CommandName.HELP, args=(), message_id=1, sent_at=sent)]
    loop.step()
    assert seen == [sent]


def test_auto_refuses_bad_reasons_and_words(tmp_path: Path) -> None:
    """200자를 넘는 까닭과 모르는 말은 요청을 두지 않고 까닭을 답한다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    loop, _, folder, _, _ = _auto_loop(tmp_path)
    assert loop.answer_command("auto", ("off", "x" * 201)).startswith("[자동 투자] 까닭이 틀려 넘기지 않았다")
    assert loop.answer_command("auto", ("maybe",)).startswith("[자동 투자] /auto, /auto off")
    assert folder.peek_auto_request() is None


def test_help_tells_auto_from_halt() -> None:
    """도움말에 /auto와 긴급 정지와의 차이가 한 줄 있다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    assert "/auto" in HELP_TEXT
    assert "긴급 정지는 지금 모든 주문을 바로 막고, 자동 투자 끄기는 앞으로 매일의 새 매매를 하지 않는" in HELP_TEXT


def test_commands_from_another_chat_are_not_heard(tmp_path: Path) -> None:
    """진짜 연결(가짜 HTTP)이 다른 대화의 명령을 버리고 지정된 대화의 요청만 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    import json

    from roboframework.marketdata.http import HttpResponse
    from roboframework.notify.telegram import TelegramBot

    ours, other = 1001, 2002
    batches: list[list[dict]] = [
        [],
        [
            {"update_id": 1, "message": {"message_id": 1, "date": 0, "chat": {"id": other}, "text": "/halt stop"}},
            {"update_id": 2, "message": {"message_id": 2, "date": 0, "chat": {"id": other}, "text": "/auto off"}},
            {"update_id": 3, "message": {"message_id": 3, "date": 0, "chat": {"id": ours}, "text": "/status"}},
            {"update_id": 4, "message": {"message_id": 4, "date": 1798934400, "chat": {"id": ours}, "text": "/auto off 휴가"}},
            {"update_id": 5, "message": {"message_id": 5, "date": 0, "chat": {"id": other}, "text": "/paper_portfolio"}},
            {"update_id": 6, "message": {"message_id": 6, "date": 0, "chat": {"id": ours}, "text": "/paper_portfolio"}},
        ],
    ]
    sent: list[str] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        payload = json.loads(request.body)
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
        elif method == "sendMessage":
            assert payload["chat_id"] == ours
            sent.append(payload["text"])
            result = {"message_id": 10 + len(sent), "chat": {"id": ours}, "date": 0}
        else:
            result = True
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    telegram, trading = tmp_path / "telegram", tmp_path / "trading"
    telegram.mkdir()
    trading.mkdir()
    folder = TelegramFolder(telegram)
    bot = TelegramBot(
        token="123456:test-token-not-real", chat_id=ours, state_path=folder.state_file,
        call_interval=timedelta(0), http=http, clock=lambda: NOW,
    )
    commands = FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, trading_dir=trading)
    loop.step()
    loop.step()

    assert commands.calls == [("roboframework.trading", ("status",)), ("roboframework.risk", ("status",))]
    request = folder.peek_auto_request()  # 정한 대화의 /auto off만 닿았다
    assert request is not None and (request.enabled, request.reason) == (False, "휴가")
    assert request.requested_at == datetime.fromtimestamp(1798934400, UTC)
    assert len(sent) == 3 and sum("조회 기록이 아직 없어요" in text for text in sent) == 1


def test_order_list_is_sent_without_buttons_and_marked(setup) -> None:
    """아침 목록은 글을 차례로 버튼 없이 보내고, 다 보낸 뒤 보낸 표시를 쓰고 지운다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    loop, bot, folder, _ = setup
    folder.post_order_list("list-2027-01-04", ["목록", "요약"], expires_at=NOW + timedelta(hours=1))
    assert not folder.list_sent("list-2027-01-04")

    assert loop.step() == 0.0

    assert bot.sent == ["목록", "요약"] and bot.confirmations == []
    assert folder.list_sent("list-2027-01-04") and not folder.list_sent("list-2027-01-05")
    assert list(folder.outbox()) == []


def test_order_list_after_the_open_is_not_sent(setup, tmp_path: Path) -> None:
    """만료(개장 시각)가 지난 목록은 보내지 않고 failed/로 옮기며 보낸 표시를 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
    """
    loop, bot, folder, _ = setup
    folder.post_order_list("list-2027-01-04", ["목록"], expires_at=NOW)
    loop.step()
    assert bot.sent == [] and not folder.list_sent("list-2027-01-04")
    assert len(list((tmp_path / "failed").iterdir())) == 1


def test_order_list_cut_off_is_sent_again_without_mark(setup) -> None:
    """보내다 끊기면 표시 없이 남기고 다음에 처음부터 다시 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    loop, bot, folder, _ = setup
    folder.post_order_list("list-2027-01-04", ["목록", "요약"], expires_at=NOW + timedelta(hours=1))
    bot.send_error = TelegramError("down", kind=FailureKind.TRANSIENT, code=502)
    assert loop.step() == 0.0
    assert not folder.list_sent("list-2027-01-04") and len(list(folder.outbox())) == 1
    bot.send_error = None
    bot.now += FIRST_BACKOFF
    loop.step()
    assert bot.sent == ["목록", "요약"] and folder.list_sent("list-2027-01-04")


def test_order_list_request_id_cannot_escape(setup) -> None:
    """보낸 표시의 이름은 폴더 밖을 가리키지 못한다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    _, _, folder, _ = setup
    for bad in ("../x", "", ".hidden", "a/b"):
        with pytest.raises(ValueError):
            folder.post_order_list(bad, ["x"], expires_at=NOW + timedelta(hours=1))
        with pytest.raises(ValueError):
            folder.list_sent(bad)


def test_list_already_marked_sent_is_not_sent_again(setup) -> None:
    """보낸 표시가 있는 `request_id`의 목록은(다시 켜져 보낼 함에 남았거나 다시 둠) 보내지 않고 지운다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    loop, bot, folder, _ = setup
    folder.write_list_sent("list-2027-01-04", sent_at=NOW)
    folder.post_order_list("list-2027-01-04", ["목록", "요약"], expires_at=NOW + timedelta(hours=1))
    folder.post_order_list("list-2027-01-05", ["다른 날"], expires_at=NOW + timedelta(hours=1))
    restarted = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: NOW, monotonic=bot.monotonic)
    assert restarted.step() == 0.0
    assert bot.sent == ["다른 날"] and list(folder.outbox()) == []


# ---- 14.5 명령이 아닌 글 ----

SECRET = "계좌 12345678-01 비밀번호는 0000"


def _chat(update_id: int, *, private: bool = True, forwarded: bool = False, edited: bool = False,
          text: str | None = SECRET, content: MessageContent = MessageContent.TEXT) -> ChatMessage:
    return ChatMessage(
        update_id=update_id, message_id=update_id + 1000, sent_at=NOW, text=text, content=content,
        sender_id=7, private=private, forwarded=forwarded, edited=edited,
    )


def test_private_text_gets_the_guide(setup) -> None:
    """1:1 대화의 글과 사진에 "아직 글로는 바꿀 수 없어요."와 멈추는 방법으로 답한다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, _, _ = setup
    bot.events = [_chat(1), _chat(2, text=None, content=MessageContent.PHOTO)]
    loop.step()
    assert bot.sent == [CHAT_REPLY_TEXT, CHAT_REPLY_TEXT]
    lines = CHAT_REPLY_TEXT.splitlines()
    assert lines[0] == "아직 글로는 바꿀 수 없어요." and "/halt" in lines[1] and "/auto off" in lines[1]


@pytest.mark.parametrize("kind", ["group", "forwarded", "edited"])
def test_group_forwarded_and_edited_messages_get_no_answer(setup, kind: str) -> None:
    """1:1이 아니거나 전달한 글이거나 고친 글이면 답하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, _, _ = setup
    bot.events = [_chat(1, private=kind != "group", forwarded=kind == "forwarded", edited=kind == "edited")]
    loop.step()
    assert bot.sent == []


def test_same_message_is_answered_once(setup) -> None:
    """같은 업데이트나 같은 메시지가 다시 와도 한 번만 답한다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, _, _ = setup
    bot.events = [_chat(1), _chat(1)]
    loop.step()
    again = ChatMessage(
        update_id=99, message_id=1001, sent_at=NOW, text="x", content=MessageContent.TEXT,
        sender_id=7, private=True, forwarded=False, edited=False,
    )
    bot.events = [again]
    loop.step()
    assert bot.sent == [CHAT_REPLY_TEXT]


def test_many_messages_get_at_most_three_answers_in_ten_minutes(tmp_path: Path) -> None:
    """짧은 때에 글이 많이 와도 10분에 3번까지만 답하고, 10분이 지나면 다시 답한다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    now = [NOW]
    bot, folder = FakeBot(), TelegramFolder(tmp_path)
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: now[0])
    bot.events = [_chat(index) for index in range(1, 21)]
    loop.step()
    assert len(bot.sent) == 3
    now[0] = NOW + timedelta(minutes=9, seconds=59)
    bot.events = [_chat(30)]
    loop.step()
    assert len(bot.sent) == 3
    now[0] = NOW + timedelta(minutes=10)
    bot.events = [_chat(31), _chat(32)]
    loop.step()
    assert len(bot.sent) == 5


def test_failed_answer_keeps_buttons_and_commands_working(setup) -> None:
    """답을 보내지 못해도 예외가 나가지 않고 같은 tick의 버튼 응답과 명령은 그대로 다루며, 그 글에 다시 답하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, folder, commands = setup
    calls = {"n": 0}
    real = bot.send_text

    def flaky(text: str, **options: object) -> object:
        if text == CHAT_REPLY_TEXT:
            calls["n"] += 1
            raise TelegramError("down", kind=FailureKind.TRANSIENT, code=502)
        return real(text, **options)  # type: ignore[arg-type]

    bot.send_text = flaky  # type: ignore[method-assign]
    answer = ConfirmationAnswer(request_id="trade-2027-01-04", decision=Decision.APPROVED, expired=False, answered_at=NOW)
    bot.events = [_chat(1), answer, _command(CommandName.HALT, "stop")]
    assert loop.step() == 0.0
    assert folder.read_answer("trade-2027-01-04").decision == "approved"
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: stop"))]
    assert bot.sent[-1].startswith("[긴급 정지]")
    bot.events = [_chat(1)]
    loop.step()
    assert CHAT_REPLY_TEXT not in bot.sent and calls["n"] == 1


def test_message_text_is_not_logged_or_written(setup, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """글의 내용은 로그와 텔레그램 폴더의 파일에 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, _, _ = setup
    caplog.set_level("DEBUG")
    bot.events = [_chat(1), _chat(2, edited=True), _chat(3, forwarded=True)]
    loop.step()
    assert SECRET not in caplog.text and "12345678" not in caplog.text
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert "12345678" not in path.read_text(encoding="utf-8", errors="replace")



def test_a_batch_runs_every_command_before_any_reply_and_the_guide_last(setup) -> None:
    """한 묶음의 버튼 응답과 명령을 모두 다룬 뒤에 명령의 답을, 맨 뒤에 안내 답을 보낸다. 보내기는 모두 기다리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#145-명령이-아닌-글
    """
    loop, bot, folder, commands = setup
    log: list[str] = []
    real_send = bot.send_text

    def send(text: str, **options: object) -> object:
        log.append("send " + text.split("\n", 1)[0])
        return real_send(text, **options)  # type: ignore[arg-type]

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        log.append(f"run {args[0]}")
        return FakeCommands.__call__(commands, module, args, timeout, interruptible)

    bot.send_text = send  # type: ignore[method-assign]
    loop._run_module = run  # type: ignore[attr-defined]
    answer = ConfirmationAnswer(request_id="trade-2027-01-04", decision=Decision.APPROVED, expired=False, answered_at=NOW)
    bot.events = [_chat(1), _command(CommandName.STATUS), answer, _command(CommandName.HALT, "stop")]
    assert loop.step() == 0.0
    assert log == ["run status", "run status", "run halt", "send [주문 기록]", "send [긴급 정지]", f"send {CHAT_REPLY_TEXT.splitlines()[0]}"]
    assert folder.read_answer("trade-2027-01-04").decision == "approved"
    assert bot.options == [(True, 10.0), (True, 10.0), (True, 5.0)]


def test_rate_limited_guide_holds_sending_without_waiting(setup) -> None:
    """안내 답이 429면 기다리지 않고 한 번으로 끝내며, `retry_after` 동안 보낼 함과 안내 답을 보내지 않는다. 명령의 답은 보낼 함에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, commands = setup
    bot.send_error = TelegramNotSent("sendMessage failed: HTTP 429", code=429, retry_after=30)
    bot.events = [_chat(1)]
    assert loop.step() == 0.0
    assert len(bot.options) == 1  # 다시 보내지 않았다
    bot.send_error = None
    folder.post_text("alert")
    bot.events = [_chat(2), _command(CommandName.HALT, "stop")]
    bot.now += 29
    assert loop.step() == 0.0
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: stop"))]
    assert bot.sent == [] and len(bot.options) == 1
    assert [item.content["text"].split("\n", 1)[0] for item in folder.outbox()] == ["alert", "[긴급 정지]"]
    bot.now += 1
    loop.step()
    assert bot.sent[0] == "alert" and bot.sent[1].startswith("[긴급 정지]") and list(folder.outbox()) == []


@pytest.mark.parametrize("kind", ["confirmation", "text"])
def test_outbox_failures_are_kept_and_sent_again(setup, kind: str) -> None:
    """보낼 함의 429는 `retry_after` 뒤에, 보냈는지 모르는 실패(시간 초과)는 5초 뒤에 다시 보낸다(승인 요청과 알림을 놓치지 않음).

    그동안의 `/halt`는 같은 바퀴에서 실행된다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, commands = setup
    if kind == "confirmation":
        folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(hours=1))
    else:
        folder.post_text("[매매] 실패")
    bot.send_error = TelegramNotSent("sendMessage failed: HTTP 429", code=429, retry_after=7)
    bot.events = [_command(CommandName.HALT, "stop")]
    assert loop.step() == 0.0
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: stop"))]
    assert len(list(folder.outbox())) == 2  # 맡은 것과 /halt의 답
    bot.send_error = TelegramMaybeSent("sendMessage failed: timed out after 10 s", kind=FailureKind.TRANSIENT)
    bot.now += 6.9
    loop.step()
    assert len(bot.options) == 1
    bot.now += 0.1
    loop.step()
    assert len(bot.options) == 2 and len(list(folder.outbox())) == 2
    bot.send_error = None
    bot.now += FIRST_BACKOFF
    loop.step()
    assert list(folder.outbox()) == []
    sent = bot.confirmations[0][0] if kind == "confirmation" else bot.sent[0]
    assert sent in ("trade-2027-01-04", "[매매] 실패") and bot.sent[-1].startswith("[긴급 정지]")


def test_outbox_stops_after_its_time_budget(setup) -> None:
    """한 바퀴에서 보낼 함에 쓰는 시간이 다 되면 남은 것은 다음 바퀴에 보내고 받기로 간다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    real_send = bot.send_text

    def slow(text: str, **options: object) -> object:
        bot.now += 6
        return real_send(text, **options)  # type: ignore[arg-type]

    bot.send_text = slow  # type: ignore[method-assign]
    for index in range(5):
        folder.post_text(f"m{index}")
    loop.step()
    assert bot.sent == ["m0", "m1", "m2"] and OUTBOX_BUDGET == 15.0
    loop.step()
    assert bot.sent == ["m0", "m1", "m2", "m3", "m4"]


def _real_bot(tmp_path: Path, http, sleeps: list[float]):
    from roboframework.notify.telegram import TelegramBot

    telegram = tmp_path / "telegram"
    telegram.mkdir()
    folder = TelegramFolder(telegram)
    folder.state_file.write_text('{"offset": 1, "confirmations": {}}')
    bot = TelegramBot(
        token="123456:test-token-not-real", chat_id=1001, state_path=folder.state_file,
        call_interval=timedelta(0), http=http, clock=lambda: NOW, sleep=sleeps.append, max_rate_limit_retries=0,
    )
    return bot, folder


@pytest.mark.parametrize("failure", ["429", "timeout", "cut"])
def test_real_bot_send_failures_do_not_delay_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """진짜 `TelegramBot`과 가짜 HTTP로: 보낼 함과 안내 답을 보내다 429, 시간 초과, 끊김이 나도 잠들지 않고 같은 바퀴의 `/halt`를 곧바로 실행한다.

    보낼 함의 파일은 남고, 다음에 보낼 시각 뒤에 다시 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    import json
    import time

    from roboframework.marketdata import MarketDataError
    from roboframework.marketdata.http import HttpResponse
    from roboframework.services import telegram_service

    monkeypatch.setattr(telegram_service, "SEND_TIMEOUT", 0.3)
    monkeypatch.setattr(telegram_service, "CHAT_SEND_TIMEOUT", 0.3)
    batches = [[
        {"update_id": 1, "message": {"message_id": 1, "date": 0, "chat": {"id": 1001, "type": "private"},
                                     "from": {"id": 7}, "text": "hello"}},
        {"update_id": 2, "message": {"message_id": 2, "date": 0, "chat": {"id": 1001, "type": "private"},
                                     "from": {"id": 7}, "text": "/halt stop"}},
    ]]
    broken = {"on": True}
    hang = threading.Event()
    sent: list[str] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
            return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())
        if method == "sendMessage" and broken["on"]:
            if failure == "429":
                body = {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 40}}
                return HttpResponse(status=429, body=json.dumps(body).encode())
            if failure == "timeout":
                hang.wait(5)
            raise MarketDataError("POST /sendMessage failed: connection reset", kind=FailureKind.TRANSIENT)
        sent.append(json.loads(request.body)["text"])
        result = {"message_id": 10 + len(sent), "chat": {"id": 1001}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    sleeps: list[float] = []
    bot, folder = _real_bot(tmp_path, http, sleeps)
    folder.post_text("alert")
    commands = FakeCommands()
    now = [0.0]
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, monotonic=lambda: now[0])
    started = time.monotonic()
    assert loop.step() == 0.0
    took = time.monotonic() - started
    hang.set()
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: stop"))]
    assert sleeps == [] and took < 3
    assert sent == [] and len(list(folder.outbox())) >= 1
    broken["on"] = False
    now[0] += 41
    loop.step()
    assert sent[0] == "alert" and list(folder.outbox()) == []
    if failure == "429":
        assert "긴급 정지" in sent[1]  # 받지 않은 답은 보낼 함에 두었다가 보냈다



def _failing_for(bot: FakeBot, errors: dict[str, Exception]) -> list[str]:
    """정한 글에만 오류를 내는 보내기로 바꾼다. 시도한 글의 차례를 돌려준다."""
    tried: list[str] = []
    real = bot.send_text

    def send(text: str, **options: object) -> object:
        head = text.split("\n", 1)[0]  # 늦게 보낸 글에 붙는 만든 때 줄은 빼고 본다
        tried.append(head)
        bot.options.append((bool(options.get("quick")), options.get("timeout_seconds")))  # type: ignore[arg-type]
        if head in errors:
            raise errors[head]
        bot.sent.append(head)
        return ()

    bot.send_text = send  # type: ignore[method-assign]
    del real
    return tried


def test_a_file_failing_three_times_moves_behind_and_slows_after_the_limit(tmp_path: Path) -> None:
    """같은 파일이 잇달아 3번 실패하면 뒤로 돌려 뒤의 파일이 간다. 받기가 되는 동안의 보냈는지 모르는 실패가 10번이면
    한 시간마다로 늦추고, 둔 날(KST)이 지나면 failed/로 옮긴다. 다시 시도는 25초 한도다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    bot, folder = FakeBot(), TelegramFolder(tmp_path)
    clock = [NOW]
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: clock[0], monotonic=bot.monotonic)
    folder.post_text("stuck")
    folder.post_text("next")
    tried = _failing_for(bot, {"stuck": TelegramMaybeSent("sendMessage failed: HTTP 502", code=502)})

    def advance(seconds: float) -> None:
        bot.now += seconds
        clock[0] += timedelta(seconds=seconds)

    for wait in (FIRST_BACKOFF, FIRST_BACKOFF * 2):
        loop.step()
        assert bot.sent == []
        advance(wait)
    loop.step()  # 셋째 실패: 뒤로 돌리고 같은 바퀴에 뒤의 파일을 보낸다
    assert tried == ["stuck", "stuck", "stuck", "next"] and bot.sent == ["next"]
    assert bot.options[0] == (True, 10.0) and bot.options[1] == (True, 25.0)
    folder.post_text("newer")
    advance(1)
    loop.step()  # 뒤로 돌린 파일은 기다리고 새 파일은 간다
    assert bot.sent == ["next", "newer"]
    while tried.count("stuck") < MAYBE_SENT_LIMIT:
        advance(300)
        loop.step()
    assert len(list(folder.outbox())) == 1  # 버리지 않고 늦춘다
    advance(3599)
    loop.step()
    assert tried.count("stuck") == MAYBE_SENT_LIMIT
    advance(1)
    loop.step()
    assert tried.count("stuck") == MAYBE_SENT_LIMIT + 1 and len(list(folder.outbox())) == 1
    clock[0] = datetime(2027, 1, 4, 15, 1, tzinfo=UTC)  # KST 다음 날 00:01
    advance(3600)
    loop.step()
    assert list(folder.outbox()) == [] and len(list((folder.folder / "failed").iterdir())) == 1


def test_not_sent_failures_are_not_limited(setup) -> None:
    """텔레그램이 받지 않은 실패(400이 아닌 4xx)는 두 번 가지 않으므로 한도 없이 남겨 다시 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    folder.post_text("alert")
    tried = _failing_for(bot, {"alert": TelegramNotSent("sendMessage failed: HTTP 403", code=403)})
    for _ in range(30):
        loop.step()
        bot.now += 300
    assert tried.count("alert") > MAYBE_SENT_LIMIT and len(list(folder.outbox())) == 1


def test_long_retry_after_is_capped_so_the_confirmation_is_tried_again(setup) -> None:
    """429의 `retry_after`가 한 시간이어도 5분 뒤에 승인 요청을 다시 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(hours=1))
    bot.send_error = TelegramNotSent("sendMessage failed: HTTP 429", code=429, retry_after=3600)
    loop.step()
    bot.send_error = None
    bot.now += HOLD_LIMIT - 1
    loop.step()
    assert bot.confirmations == []
    bot.now += 1
    loop.step()
    assert [c[0] for c in bot.confirmations] == ["trade-2027-01-04"] and HOLD_LIMIT == 300


@pytest.mark.parametrize(("retry_after", "wait"), [(17, 17.0), (3600, 300.0), (None, FIRST_BACKOFF)])
def test_receiving_429_waits_only_retry_after(setup, retry_after, wait) -> None:
    """받기의 429는 `retry_after`만큼만(길어야 5분) 기다리고, 없으면 지금처럼 5초부터 늘린다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, _, _ = setup
    bot.poll_error = TelegramNotSent("getUpdates failed: HTTP 429", code=429, retry_after=retry_after)
    assert loop.step() == wait


def test_outbox_budget_is_checked_between_pieces_of_a_long_text(setup) -> None:
    """긴 글은 조각(3500자까지)으로 나눠 보내고, 조각 사이에서 시간 몫이 다 되면 멈췄다가 다음 바퀴에 남은 조각부터 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    from roboframework.services.telegram_service import PIECE_LIMIT, _pieces

    loop, bot, folder, _ = setup
    lines = [f"{index:04d} " + "가" * 1000 for index in range(15)]
    text = "\n".join(lines)
    pieces = _pieces([text])
    assert len(pieces) == 5 and all(len(piece.encode("utf-16-le")) // 2 <= PIECE_LIMIT for piece in pieces)
    assert "\n".join(pieces) == text
    real = bot.send_text

    def slow(piece: str, **options: object) -> object:
        bot.now += 6
        return real(piece, **options)  # type: ignore[arg-type]

    bot.send_text = slow  # type: ignore[method-assign]
    folder.post_text(text)
    loop.step()
    assert bot.sent == pieces[:3] and len(list(folder.outbox())) == 1
    loop.step()
    assert bot.sent == pieces and list(folder.outbox()) == []
    long_line = "😀" * 4000
    assert [len(p.encode("utf-16-le")) // 2 for p in _pieces([long_line])] == [3500, 3500, 1000]


def test_unrecorded_confirmation_tap_is_not_written_and_the_second_message_approves(tmp_path: Path) -> None:
    """진짜 `TelegramBot`과 가짜 HTTP·시계로: 승인 요청이 닿았지만 502로 실패해 그 버튼이 `expired`로 오면, 보낼 함에 아직 있고 만료 전이므로 답 파일을 쓰지 않는다. 다시 보낸 둘째 메시지의 승인은 승인으로 남는다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    import json

    from roboframework.marketdata.http import HttpResponse

    updates: list[list[dict]] = []
    delivered: list[int] = []
    sends = {"n": 0}

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        if method == "getUpdates":
            result: object = updates.pop(0) if updates else []
        elif method == "sendMessage":
            sends["n"] += 1
            delivered.append(sends["n"])
            if sends["n"] == 1:  # 닿았으나 답이 깨짐
                return HttpResponse(status=502, body=b'{"ok": false, "error_code": 502, "description": "Bad Gateway"}')
            result = {"message_id": 100 + sends["n"], "chat": {"id": 1001}, "date": 0}
        else:
            result = True
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    def tap(update_id: int, message_id: int) -> dict:
        return {"update_id": update_id, "callback_query": {
            "id": f"cb{update_id}", "data": "a:trade-2027-01-04",
            "message": {"message_id": message_id, "date": 0, "chat": {"id": 1001}}}}

    bot, folder = _real_bot(tmp_path, http, [])
    folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(hours=1))
    now = [0.0]
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: NOW, monotonic=lambda: now[0])
    updates.append([tap(1, 101)])
    loop.step()
    assert folder.read_answer("trade-2027-01-04") is None and len(list(folder.outbox())) == 1
    now[0] += FIRST_BACKOFF
    updates.append([tap(2, 102)])
    loop.step()
    answer = folder.read_answer("trade-2027-01-04")
    assert answer is not None and answer.decision == "approved" and not answer.expired
    assert delivered == [1, 2] and list(folder.outbox()) == []


def test_really_expired_answer_is_still_written(setup) -> None:
    """보낼 함에 그 요청이 없거나 만료가 지났으면 `expired` 답을 지금처럼 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    folder.post_confirmation("trade-2027-01-05", "approve?", expires_at=NOW - timedelta(minutes=1))
    bot.events = [ConfirmationAnswer(request_id="trade-2027-01-05", decision=Decision.REJECTED, expired=True, answered_at=NOW)]
    loop.step()
    answer = folder.read_answer("trade-2027-01-05")
    assert answer is not None and answer.expired


@pytest.mark.parametrize("case", ["429-3600", "slow-12s"])
def test_real_bot_confirmation_reaches_before_opening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """평가의 두 재현을 진짜 `TelegramBot`과 가짜 HTTP·시계로: 429 한 번(`retry_after` 3600)이나 답이 늘 12초여도 승인 요청이 개장 전에 연결의 상태에 적힌다.

    12초는 시간 한도를 줄여(10초 → 0.12초, 25초 → 0.3초, 답 0.15초) 같은 비율로 본다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    import json
    import time

    from roboframework.marketdata.http import HttpResponse
    from roboframework.services import telegram_service

    monkeypatch.setattr(telegram_service, "SEND_TIMEOUT", 0.12)
    monkeypatch.setattr(telegram_service, "LONG_SEND_TIMEOUT", 0.3)
    sends = {"n": 0}

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        if method == "getUpdates":
            return HttpResponse(status=200, body=b'{"ok": true, "result": []}')
        sends["n"] += 1
        if case == "429-3600" and sends["n"] == 1:
            body = {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 3600}}
            return HttpResponse(status=429, body=json.dumps(body).encode())
        if case == "slow-12s":
            time.sleep(0.15)
        result = {"message_id": 100 + sends["n"], "chat": {"id": 1001}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    bot, folder = _real_bot(tmp_path, http, [])
    opening = 90 * 60.0  # 07:30에 두고 09:00 개장
    folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(seconds=opening))
    now = [0.0]
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: NOW, monotonic=lambda: now[0])
    while list(folder.outbox()) and now[0] < opening:
        loop.step()
        now[0] += 10
    state = json.loads(folder.state_file.read_text())
    assert "trade-2027-01-04" in state["confirmations"] and now[0] <= HOLD_LIMIT + 20


def test_real_bot_slow_button_answers_do_not_delay_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """진짜 `TelegramBot`과 가짜 HTTP로: 버튼 알림이 늘 걸려도 3초 한도(줄여 0.1초)로 끊고, 버튼 5번 뒤의 `/halt`를 같은 바퀴에 실행한다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    import json
    import time

    from roboframework.marketdata.http import HttpResponse
    from roboframework.services import telegram_service

    monkeypatch.setattr(telegram_service, "BUTTON_TIMEOUT", 0.1)
    hang = threading.Event()
    batch = [
        {"update_id": index, "callback_query": {"id": f"cb{index}", "data": f"a:trade-{index}",
                                                "message": {"message_id": index, "date": 0, "chat": {"id": 1001}}}}
        for index in range(1, 6)
    ] + [{"update_id": 6, "message": {"message_id": 6, "date": 0, "chat": {"id": 1001, "type": "private"},
                                      "from": {"id": 7}, "text": "/halt stop"}}]
    batches = [batch]

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
            return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())
        if method == "answerCallbackQuery":
            hang.wait(5)
            return HttpResponse(status=200, body=b'{"ok": true, "result": true}')
        result = {"message_id": 50, "chat": {"id": 1001}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    bot, folder = _real_bot(tmp_path, http, [])
    commands = FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, monotonic=lambda: 0.0)
    started = time.monotonic()
    loop.step()
    took = time.monotonic() - started
    hang.set()
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: stop"))]
    assert took < 3 and telegram_service.BUTTON_TIMEOUT == 0.1


@pytest.mark.parametrize(
    ("down_minutes", "only_sending"), [(32, False), (55, False), (180, False), (32, True)]
)
def test_real_bot_outage_does_not_lose_the_confirmation_or_alert(tmp_path: Path, down_minutes: int, only_sending: bool) -> None:
    """진짜 `TelegramBot`과 가짜 HTTP·시계로: 인터넷이 32분·55분·3시간 끊기거나, 받기는 되고 보내기만 32분 503이어도
    승인 요청과 급락 알림을 잃지 않는다. 끊긴 동안의 실패는 세지 않고, 받기가 다시 되면 바로 보낸다. 늦은 알림에는 만든 때가 붙는다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    import json

    from roboframework.marketdata import MarketDataError
    from roboframework.marketdata.http import HttpResponse
    from roboframework.notify.telegram import TelegramBot

    t = [0.0]
    down_until = down_minutes * 60.0
    sent: list[str] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        down = t[0] < down_until
        if down and not only_sending:
            raise MarketDataError(f"POST /{method} failed: network is unreachable", kind=FailureKind.TRANSIENT)
        if method == "getUpdates":
            return HttpResponse(status=200, body=b'{"ok": true, "result": []}')
        if down:
            return HttpResponse(status=503, body=b'{"ok": false, "error_code": 503, "description": "Service Unavailable"}')
        sent.append(json.loads(request.body)["text"])
        result = {"message_id": 100 + len(sent), "chat": {"id": 1001}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    telegram = tmp_path / "telegram"
    telegram.mkdir()
    folder = TelegramFolder(telegram)
    folder.state_file.write_text('{"offset": 1, "confirmations": {}}')
    now = lambda: NOW + timedelta(seconds=t[0])  # noqa: E731
    bot = TelegramBot(
        token="123456:test-token-not-real", chat_id=1001, state_path=folder.state_file,
        call_interval=timedelta(0), http=http, clock=now, sleep=lambda _: None, max_rate_limit_retries=0,
    )
    folder.post_confirmation("trade-2027-01-04", "approve?", expires_at=NOW + timedelta(hours=4))
    folder.post_text("[모의매매] 장중 알림 09:00\n005930 최근 급락 -5%")
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=now, monotonic=lambda: t[0])
    end = down_until + 2 * 3600
    while t[0] < end and list(folder.outbox()):
        wait = loop.step()
        t[0] += wait if wait else 10.0  # 성공한 받기는 긴 폴링으로 10초쯤 걸린다
    state = json.loads(folder.state_file.read_text())
    assert "trade-2027-01-04" in state["confirmations"]
    alerts = [text for text in sent if "급락" in text]
    assert alerts and "늦게 보냄" in alerts[0] and list(folder.outbox()) == []
    assert not (folder.folder / "failed").exists() or list((folder.folder / "failed").iterdir()) == []
    if not only_sending:
        assert len(sent) == 2 and t[0] < down_until + 60  # 다시 되자마자 한 번씩


def _slowed(tmp_path: Path, posted: datetime, monkeypatch: pytest.MonkeyPatch):
    """둔 때가 `posted`인 알림 하나를 받기가 되는 동안 10번 실패시켜 한 시간마다로 늦춘 고리."""
    from types import SimpleNamespace

    from roboframework.services import telegram_folder

    monkeypatch.setattr(telegram_folder, "time", SimpleNamespace(time_ns=lambda: int(posted.timestamp()) * 10**9))
    bot, folder = FakeBot(), TelegramFolder(tmp_path)
    clock = [posted]
    loop = BotLoop(bot, folder, FakeCommands(), threading.Event(), clock=lambda: clock[0], monotonic=bot.monotonic)
    folder.post_text("stuck")
    tried = _failing_for(bot, {"stuck": TelegramMaybeSent("sendMessage failed: HTTP 502", code=502)})

    def advance(seconds: float) -> None:
        bot.now += seconds
        clock[0] += timedelta(seconds=seconds)

    while tried.count("stuck") < MAYBE_SENT_LIMIT:
        loop.step()
        advance(300)
    return loop, bot, folder, tried, clock, advance


def test_reconnecting_does_not_clear_the_wait_of_a_slowed_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """받기가 끊겼다 이어져도 한 시간마다로 늦춘 파일의 기다림은 지우지 않는다(자주 끊겨도 같은 글이 수백 번 가지 않음).

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, tried, _, advance = _slowed(tmp_path, NOW, monkeypatch)
    for _ in range(20):  # 끊김과 이어짐을 되풀이한다
        bot.poll_error = TelegramError("down", kind=FailureKind.TRANSIENT, code=None)
        loop.step()
        bot.poll_error = None
        loop.step()
        loop.step()
        advance(60)
    assert tried.count("stuck") <= MAYBE_SENT_LIMIT + 1 and len(list(folder.outbox())) == 1


def test_reconnecting_clears_waits_and_sends_in_the_next_round(setup) -> None:
    """다시 이어진 고리에서는 기다림만 지우고, 보내기는 다음 고리에서 한 번 한다(보낼 함을 잇달아 두 번 보내지 않음).

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    loop, bot, folder, _ = setup
    folder.post_text("alert")
    bot.send_error = TelegramMaybeSent("sendMessage failed: network is unreachable", kind=FailureKind.TRANSIENT)
    bot.poll_error = TelegramError("down", kind=FailureKind.TRANSIENT, code=None)
    loop.step()
    assert len(bot.options) == 1
    bot.send_error = bot.poll_error = None
    loop.step()  # 받기가 다시 됨: 기다림만 지운다
    assert len(bot.options) == 1 and bot.sent == []
    loop.step()
    assert bot.sent == ["alert"] and len(bot.options) == 2


@pytest.mark.parametrize(
    ("posted_kst", "kept_until_kst"),
    [((9, 0), (24, 0)), ((23, 0), (35, 0))],  # 둔 날의 끝, 또는 둔 뒤 12시간(늦은 쪽)
)
def test_slowed_alert_is_dropped_at_the_later_of_day_end_and_twelve_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted_kst: tuple[int, int], kept_until_kst: tuple[int, int]
) -> None:
    """늦춘 알림은 둔 날(KST)의 끝과 둔 뒤 12시간 가운데 늦은 때가 지나야 failed/로 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#142-하나만-받기
    """
    from roboframework.market import Market

    kst = Market.KR.timezone
    posted = datetime(2027, 1, 4, *posted_kst, tzinfo=kst).astimezone(UTC)
    keep = datetime(2027, 1, 4, tzinfo=kst) + timedelta(hours=kept_until_kst[0])
    loop, bot, folder, tried, clock, advance = _slowed(tmp_path, posted, monkeypatch)
    clock[0] = keep - timedelta(minutes=1)
    bot.now += SLOW_WAIT_SECONDS
    loop.step()
    assert len(list(folder.outbox())) == 1
    clock[0] = keep
    bot.now += SLOW_WAIT_SECONDS
    loop.step()
    assert list(folder.outbox()) == [] and len(list((folder.folder / "failed").iterdir())) == 1


SLOW_WAIT_SECONDS = 3600.0
