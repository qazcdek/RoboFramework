"""텔레그램 봇 서비스의 단위 테스트. 연결과 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.marketdata import FailureKind
from roboframework.notify.telegram import (
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    TelegramError,
)
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_service import (
    CONFLICT_WAIT,
    FIRST_BACKOFF,
    HELP_TEXT,
    BotLoop,
    TelegramInUseError,
    TelegramLock,
    TelegramServiceSettings,
)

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

    def send_text(self, text: str) -> object:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(text)
        return ()

    def send_confirmation(self, request_id: str, text: str, *, expires_at: datetime) -> object:
        if self.send_error is not None:
            raise self.send_error
        self.confirmations.append((request_id, text, expires_at))
        return None

    def poll(self, timeout: int = 25) -> tuple[object, ...]:
        assert timeout == 10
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


@pytest.fixture
def setup(tmp_path: Path) -> tuple[BotLoop, FakeBot, TelegramFolder, FakeCommands]:
    """가짜 연결과 명령, 임시 텔레그램 폴더로 만든 봇 고리.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    bot, folder, commands = FakeBot(), TelegramFolder(tmp_path), FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW)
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

    assert [loop.step(), loop.step(), loop.step()] == [FIRST_BACKOFF, FIRST_BACKOFF * 2, FIRST_BACKOFF * 4]
    assert len(list(folder.outbox())) == 1

    bot.send_error = None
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
        bot, TelegramFolder(telegram), commands, threading.Event(), clock=lambda: NOW,
        trading_dir=trading,
    )
    text = loop.answer_command("status", ())
    assert text.endswith("[이력 올리기]\n이력 올리기: 다시 로그인함 (2027-01-04 07:40 확인)")


# ---- 자동 투자 스위치(14.4, 13.10) ----


def _auto_loop(tmp_path: Path) -> tuple[BotLoop, FakeBot, TelegramFolder, FakeCommands, Path]:
    trading, telegram = tmp_path / "trading", tmp_path / "telegram"
    trading.mkdir()
    telegram.mkdir()
    bot, folder, commands = FakeBot(), TelegramFolder(telegram), FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOW, trading_dir=trading)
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
    """진짜 연결(가짜 HTTP)로 받으면 정한 대화가 아닌 곳의 /halt, /auto off는 듣지 않고, 정한 대화의 /auto off는 보낸 시각과 함께 요청이 된다.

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
    assert len(sent) == 2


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
    assert loop.step() == FIRST_BACKOFF
    assert not folder.list_sent("list-2027-01-04") and len(list(folder.outbox())) == 1
    bot.send_error = None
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
