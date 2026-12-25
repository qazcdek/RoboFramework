"""텔레그램 봇 연결 roboframework.notify.telegram을 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import json
import logging
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.notify import (
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    TelegramBot,
    TelegramError,
    escape_markdown,
)
from roboframework.notify.telegram import main

TOKEN = "123456789:AAEXAMPLEtokenEXAMPLEtoken0000000000"
CHAT = 424242
OTHER_CHAT = 777
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
KST = Market.KR.timezone


def _ok(result: object) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())


def _fail(status: int, description: str, **extra: object) -> HttpResponse:
    body = {"ok": False, "error_code": status, "description": description, **extra}
    return HttpResponse(status=status, body=json.dumps(body).encode())


def _message(message_id: int = 10, chat_id: int = CHAT) -> dict[str, Any]:
    return {"message_id": message_id, "date": 1_798_092_000, "chat": {"id": chat_id}, "text": "x"}


def _text_update(update_id: int, text: str, chat_id: int = CHAT) -> dict[str, Any]:
    message = {**_message(100 + update_id, chat_id), "text": text}
    return {"update_id": update_id, "message": message}


def _button_update(update_id: int, data: str, chat_id: int = CHAT) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "from": {"id": chat_id},
            "message": _message(50, chat_id),
            "data": data,
        },
    }


class FakeTelegram:
    """Telegram Bot API를 흉내 내는 가짜 HTTP. 메서드마다 응답을 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.next_message_id = 50
        self.responses: dict[str, list[HttpResponse | Exception]] = {
            "getUpdates": [_ok([])],
            "answerCallbackQuery": [_ok(True)],
            "editMessageText": [_ok(True)],
        }

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        method = request.url.rsplit("/", 1)[-1]
        if method == "sendMessage" and method not in self.responses:
            self.next_message_id += 1
            return _ok({"message_id": self.next_message_id, "chat": {"id": CHAT}, "date": 0})
        queue = self.responses[method]
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, Exception):
            raise response
        return response

    def calls(self, method: str) -> list[dict[str, Any]]:
        return [
            json.loads(r.body or b"")
            for r in self.requests
            if r.url.rsplit("/", 1)[-1] == method
        ]


@pytest.fixture
def fake() -> FakeTelegram:
    """가짜 Telegram Bot API.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakeTelegram()


@pytest.fixture
def clock() -> list[datetime]:
    """봇이 읽는 지금 시각. 테스트가 바꾼다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return [NOW]


@pytest.fixture
def sleeps() -> list[float]:
    """가짜 sleep이 받은 기다린 시간.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return []


@pytest.fixture
def make_bot(
    tmp_path: Path, fake: FakeTelegram, clock: list[datetime], sleeps: list[float]
) -> Callable[..., TelegramBot]:
    """가짜 HTTP·시계·기다리기로 봇을 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def make(**overrides: object) -> TelegramBot:
        arguments: dict[str, object] = {
            "token": TOKEN,
            "chat_id": CHAT,
            "state_path": tmp_path / "bot" / "state.json",
            "http": fake,
            "clock": lambda: clock[0],
            "monotonic": lambda: 0.0,
            "sleep": sleeps.append,
        }
        arguments.update(overrides)
        return TelegramBot(**arguments)  # type: ignore[arg-type]

    return make


def _started(make_bot: Callable[..., TelegramBot], fake: FakeTelegram) -> TelegramBot:
    """처음 받기(쌓인 것 버리기)를 마친 봇. 받기 위치는 5다."""
    fake.responses["getUpdates"] = [_ok([_text_update(4, "/resume")])]
    bot = make_bot()
    assert bot.poll() == ()
    return bot


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"token": ""}, ValueError),
        ({"token": 5}, TypeError),
        ({"chat_id": "424242"}, TypeError),
        ({"chat_id": True}, TypeError),
        ({"state_path": 3}, TypeError),
        ({"call_interval": timedelta(seconds=-1)}, ValueError),
        ({"max_rate_limit_retries": -1}, ValueError),
        ({"http": "web"}, TypeError),
    ],
)
def test_constructor_checks_arguments(
    make_bot: Callable[..., TelegramBot], overrides: dict[str, object], error: type
) -> None:
    """만들기의 인자 검사.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    """
    with pytest.raises(error) as raised:
        make_bot(**overrides)
    assert TOKEN not in str(raised.value)


def test_repr_hides_token(make_bot: Callable[..., TelegramBot]) -> None:
    """repr에는 대화 id만 있고 토큰은 없다.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    """
    bot = make_bot()
    assert repr(bot) == f"TelegramBot(chat_id={CHAT})"
    assert bot.chat_id == CHAT


def test_from_env_reads_token_and_chat(tmp_path: Path, fake: FakeTelegram) -> None:
    """from_env는 토큰을 lookup으로, 대화 id를 환경 변수로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    """
    bot = TelegramBot.from_env(
        state_path=tmp_path / "state.json",
        lookup={"TELEGRAM_BOT_TOKEN": TOKEN}.get,
        environ={"TELEGRAM_CHAT_ID": " -100123 "},
        http=fake,
        monotonic=lambda: 0.0,
        sleep=lambda seconds: None,
    )
    assert bot.chat_id == -100123
    bot.send_text("안녕")
    assert fake.requests[0].url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"


@pytest.mark.parametrize(
    ("lookup", "environ", "message"),
    [
        ({}.get, {"TELEGRAM_CHAT_ID": "1"}, "TELEGRAM_BOT_TOKEN is not set"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN}.get, {}, "TELEGRAM_CHAT_ID is not set"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN}.get, {"TELEGRAM_CHAT_ID": "me"}, "must be an integer"),
    ],
)
def test_from_env_failures_name_the_key(
    tmp_path: Path,
    lookup: Callable[[str], str | None],
    environ: dict[str, str],
    message: str,
) -> None:
    """키가 없거나 틀리면 이름만 담은 TelegramError다.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    """
    with pytest.raises(TelegramError, match=message):
        TelegramBot.from_env(state_path=tmp_path / "s.json", lookup=lookup, environ=environ)


def test_from_env_hides_lookup_failure(tmp_path: Path) -> None:
    """lookup의 예외 글은 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#81-만들기
    """

    def leaky(name: str) -> str:
        raise RuntimeError(f"broken {TOKEN}")

    with pytest.raises(TelegramError) as raised:
        TelegramBot.from_env(state_path=tmp_path / "s.json", lookup=leaky, environ={})
    assert TOKEN not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_escape_markdown_escapes_every_special_character() -> None:
    """MarkdownV2의 특수 문자와 역슬래시 앞에 역슬래시를 붙인다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    special = "\\_*[]()~`>#+-=|{}.!"
    assert escape_markdown(special) == "".join("\\" + c for c in special)
    assert escape_markdown("수익률 1.5% (KOSPI)") == "수익률 1\\.5% \\(KOSPI\\)"
    with pytest.raises(TypeError):
        escape_markdown(5)  # type: ignore[arg-type]


def test_send_text_escapes_and_splits_long_text(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """긴 글은 줄바꿈에서 나누고 한도보다 긴 줄은 자르며 조각마다 이스케이프한다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    line = "가" * 3000
    text = f"{line}\n{line}\n" + "😀" * 2100 + "\n끝."
    sent = make_bot().send_text(text)
    bodies = fake.calls("sendMessage")
    assert len(sent) == len(bodies) == 4
    assert [len(b["text"].encode("utf-16-le")) // 2 for b in bodies[:3]] == [3000, 3000, 4096]
    assert bodies[3]["text"] == "😀" * 52 + "\n끝\\."
    assert all(b["parse_mode"] == "MarkdownV2" and b["chat_id"] == CHAT for b in bodies)
    assert sent[0].chat_id == CHAT
    with pytest.raises(ValueError):
        make_bot().send_text(" \n ")


def test_send_markdown_is_sent_as_is_and_not_split(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """MarkdownV2 글은 그대로 보내고 한도보다 길면 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    bot = make_bot()
    bot.send_markdown("*굵게* " + escape_markdown("1.5"))
    assert fake.calls("sendMessage")[0]["text"] == "*굵게* 1\\.5"
    with pytest.raises(ValueError):
        bot.send_markdown("a" * 4097)


def test_send_confirmation_has_buttons_expiry_and_state(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path
) -> None:
    """확인 요청은 요청 id가 든 두 버튼과 만료 시각을 달고 상태 파일에 남는다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    bot = make_bot()
    sent = bot.send_confirmation("order-20261224-1", "매수 3건을 낼까요?", expires_at=NOW + timedelta(minutes=10))
    (body,) = fake.calls("sendMessage")
    assert body["reply_markup"] == {
        "inline_keyboard": [
            [
                {"text": "승인", "callback_data": "a:order-20261224-1"},
                {"text": "거절", "callback_data": "r:order-20261224-1"},
            ]
        ]
    }
    assert body["text"].endswith("\\(만료: 2026\\-12\\-24 15:10 KST\\)")
    path = tmp_path / "bot" / "state.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    saved = json.loads(path.read_text())["confirmations"]["order-20261224-1"]
    assert saved == {
        "expires_at": (NOW + timedelta(minutes=10)).isoformat(),
        "message_id": sent.message_id,
        "decision": None,
        "text": "매수 3건을 낼까요?\n\n(만료: 2026-12-24 15:10 KST)",
        "closed": False,
    }
    with pytest.raises(ValueError):
        bot.send_confirmation("order-20261224-1", "다시", expires_at=NOW + timedelta(minutes=10))


@pytest.mark.parametrize(
    ("request_id", "text", "expires_at", "error"),
    [
        ("bad id", "x", NOW + timedelta(minutes=1), ValueError),
        ("a" * 61, "x", NOW + timedelta(minutes=1), ValueError),
        ("ok", " ", NOW + timedelta(minutes=1), ValueError),
        ("ok", "x", NOW, ValueError),
        ("ok", "x", datetime(2026, 12, 25), ValueError),
        ("ok", "a" * 4090, NOW + timedelta(minutes=1), ValueError),
    ],
)
def test_send_confirmation_checks_arguments_before_sending(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    request_id: str,
    text: str,
    expires_at: datetime,
    error: type,
) -> None:
    """요청 id, 글, 만료 시각이 틀리면 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    with pytest.raises(error):
        make_bot().send_confirmation(request_id, text, expires_at=expires_at)
    assert fake.requests == []


def test_edit_message_and_not_modified(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """메시지 고치기는 이스케이프한 글과 빈 키보드를 보내고, 글이 같다는 400은 성공으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    bot = make_bot()
    bot.edit_message(51, "승인됨.")
    assert fake.calls("editMessageText")[0] == {
        "chat_id": CHAT,
        "message_id": 51,
        "text": "승인됨\\.",
        "parse_mode": "MarkdownV2",
        "reply_markup": {"inline_keyboard": []},
    }
    fake.responses["editMessageText"] = [
        _fail(400, "Bad Request: message is not modified: specified new message content is the same")
    ]
    bot.edit_message(51, "승인됨.")
    fake.responses["editMessageText"] = [_fail(400, "Bad Request: message to edit not found")]
    with pytest.raises(TelegramError) as raised:
        bot.edit_message(51, "승인됨.")
    assert (raised.value.kind, raised.value.code) == (FailureKind.UNKNOWN, 400)


def test_first_poll_skips_backlog_and_saves_offset(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path
) -> None:
    """처음 받기는 쌓인 업데이트를 사건으로 내지 않고 받기 위치만 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    assert fake.calls("getUpdates")[0] == {
        "offset": -1,
        "timeout": 0,
        "allowed_updates": ["message", "callback_query"],
    }
    assert json.loads((tmp_path / "bot" / "state.json").read_text())["offset"] == 5
    fake.responses["getUpdates"] = [_ok([])]
    bot.poll(timeout=7)
    assert fake.calls("getUpdates")[1]["offset"] == 5
    assert fake.calls("getUpdates")[1]["timeout"] == 7


def test_first_poll_with_empty_queue_starts_from_zero(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """쌓인 것이 없으면 받기 위치는 0이고 다음 받기는 긴 폴링이다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = make_bot()
    assert bot.poll() == ()
    bot.poll()
    assert fake.calls("getUpdates")[1]["offset"] == 0
    assert fake.calls("getUpdates")[1]["timeout"] == 25


def test_poll_parses_commands_and_drops_other_chats(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """이 대화의 명령만 해석하고 다른 대화와 명령이 아닌 글은 버리며 위치는 올린다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    fake.responses["getUpdates"] = [
        _ok(
            [
                _text_update(7, "/halt@RoboBot 오늘 장"),
                _text_update(5, "/status"),
                _text_update(6, "/halt", chat_id=OTHER_CHAT),
                _text_update(8, "안녕"),
                _text_update(9, "/start"),
                _text_update(10, "/buy 005930"),
                {"update_id": 11, "message": {**_message(), "text": None}},
            ]
        ),
        _ok([]),
    ]
    with caplog.at_level(logging.WARNING):
        events = bot.poll()
    assert events == (
        Command(
            name=CommandName.STATUS,
            args=(),
            message_id=105,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.HALT,
            args=("오늘", "장"),
            message_id=107,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.HELP,
            args=(),
            message_id=109,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.UNKNOWN,
            args=("005930",),
            message_id=110,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
    )
    assert f"another chat {OTHER_CHAT}" in caplog.text
    bot.poll()
    assert fake.calls("getUpdates")[-1]["offset"] == 12


def test_poll_parses_auto_with_its_words_and_drops_other_chats(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """/auto는 뒤의 글까지 인자로 그대로 넘기고, 허락하지 않은 대화의 /auto는 듣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    fake.responses["getUpdates"] = [
        _ok(
            [
                _text_update(5, "/auto"),
                _text_update(6, "/auto off 휴가 중"),
                _text_update(7, "/auto off", chat_id=OTHER_CHAT),
                _text_update(8, "/auto@RoboBot on"),
                _text_update(9, "/auto on", chat_id=OTHER_CHAT),
            ]
        ),
        _ok([]),
    ]
    with caplog.at_level(logging.WARNING):
        events = bot.poll()
    sent = datetime.fromtimestamp(1_798_092_000, UTC)
    assert events == (
        Command(name=CommandName.AUTO, args=(), message_id=105, sent_at=sent),
        Command(name=CommandName.AUTO, args=("off", "휴가", "중"), message_id=106, sent_at=sent),
        Command(name=CommandName.AUTO, args=("on",), message_id=108, sent_at=sent),
    )
    assert f"another chat {OTHER_CHAT}" in caplog.text
    bot.poll()
    assert fake.calls("getUpdates")[-1]["offset"] == 10


def test_button_answers_approve_reject_expire_unknown_and_repeat(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    clock: list[datetime],
    tmp_path: Path,
) -> None:
    """버튼 응답: 만료 전은 누른 대로, 만료 뒤와 모르는 요청은 거절, 두 번째 응답은 버린다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("early", "a", expires_at=NOW + timedelta(minutes=5))
    bot.send_confirmation("late", "b", expires_at=NOW + timedelta(minutes=1))
    bot.send_confirmation("no", "c", expires_at=NOW + timedelta(minutes=5))
    clock[0] = NOW + timedelta(minutes=2)
    fake.responses["getUpdates"] = [
        _ok(
            [
                _button_update(5, "a:early"),
                _button_update(6, "a:late"),
                _button_update(7, "r:no"),
                _button_update(8, "a:ghost"),
                _button_update(9, "r:early"),
                _button_update(10, "a:early", chat_id=OTHER_CHAT),
                _button_update(11, "zzz"),
            ]
        )
    ]
    events = bot.poll()
    at = NOW + timedelta(minutes=2)
    assert events == (
        ConfirmationAnswer(request_id="early", decision=Decision.APPROVED, expired=False, answered_at=at),
        ConfirmationAnswer(request_id="late", decision=Decision.REJECTED, expired=True, answered_at=at),
        ConfirmationAnswer(request_id="no", decision=Decision.REJECTED, expired=False, answered_at=at),
        ConfirmationAnswer(request_id="ghost", decision=Decision.REJECTED, expired=True, answered_at=at),
    )
    notices = [(c["callback_query_id"], c["text"]) for c in fake.calls("answerCallbackQuery")]
    assert notices == [
        ("cb-5", "승인함"),
        ("cb-6", "만료되어 거절함"),
        ("cb-7", "거절함"),
        ("cb-8", "만료되어 거절함"),
        ("cb-9", "이미 응답함"),
    ]
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]
    assert {k: v["decision"] for k, v in saved.items()} == {
        "early": "approved",
        "late": "rejected",
        "no": "rejected",
    }
    edits = fake.calls("editMessageText")
    assert [(c["message_id"], c["text"]) for c in edits] == [
        (51, "a\n\n\\(만료: 2026\\-12\\-24 15:05 KST\\)\n\n✅ 승인함 15:02"),
        (52, "b\n\n\\(만료: 2026\\-12\\-24 15:01 KST\\)\n\n⌛ 만료되어 거절함"),
        (53, "c\n\n\\(만료: 2026\\-12\\-24 15:05 KST\\)\n\n❌ 거절함 15:02"),
    ]
    assert all(c["reply_markup"] == {"inline_keyboard": []} for c in edits)
    fake.responses["getUpdates"] = [_ok([_button_update(12, "r:early")])]
    assert make_bot().poll() == ()
    assert len(fake.calls("editMessageText")) == 3


def test_expired_unanswered_confirmation_is_closed_once(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    clock: list[datetime],
    tmp_path: Path,
) -> None:
    """답 없이 만료된 확인 요청은 다음 poll에서 버튼을 없애고 만료됨을 한 번만 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("quiet", "매수할까요?", expires_at=NOW + timedelta(minutes=5))
    fake.responses["getUpdates"] = [_ok([])]
    assert bot.poll() == ()
    assert fake.calls("editMessageText") == []
    clock[0] = NOW + timedelta(minutes=5)
    assert bot.poll() == ()
    (edit,) = fake.calls("editMessageText")
    assert edit["message_id"] == 51
    assert edit["text"].endswith("KST\\)\n\n⌛ 만료됨")
    assert edit["reply_markup"] == {"inline_keyboard": []}
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["quiet"]
    assert (saved["decision"], saved["closed"]) == (None, True)
    assert make_bot().poll() == ()
    assert len(fake.calls("editMessageText")) == 1
    fake.responses["getUpdates"] = [_ok([_button_update(6, "a:quiet")])]
    (answer,) = make_bot().poll()
    assert answer == ConfirmationAnswer(
        request_id="quiet", decision=Decision.REJECTED, expired=True, answered_at=clock[0]
    )
    assert fake.calls("editMessageText")[-1]["text"].endswith("⌛ 만료되어 거절함")


def test_failed_edit_keeps_decision_and_warns(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """메시지 고치기가 실패해도 결정은 돌려주고 남기며 경고만 남긴다. 다시 고치지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("x1", "a", expires_at=NOW + timedelta(minutes=5))
    fake.responses["getUpdates"] = [_ok([_button_update(5, "a:x1")])]
    fake.responses["editMessageText"] = [_fail(400, "Bad Request: message to edit not found")]
    with caplog.at_level(logging.WARNING, logger="roboframework.notify.telegram"):
        (answer,) = bot.poll()
    assert isinstance(answer, ConfirmationAnswer) and answer.decision is Decision.APPROVED
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == ["승인함"]
    assert "cannot close confirmation x1" in caplog.text
    assert TOKEN not in caplog.text
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["x1"]
    assert saved["decision"] == "approved"
    fake.responses["getUpdates"] = [_ok([])]
    assert bot.poll() == ()
    assert len(fake.calls("editMessageText")) == 1


def test_old_state_without_text_and_long_text_still_close(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path
) -> None:
    """보낸 글이 없는 옛 상태 파일은 요청 id로 대신 쓰고, 한도를 넘는 글은 줄여 결과 줄을 넣는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    path = tmp_path / "state.json"
    soon = (NOW + timedelta(minutes=5)).isoformat()
    path.write_text(
        json.dumps(
            {
                "offset": 5,
                "confirmations": {
                    "legacy": {"expires_at": soon, "message_id": 7, "decision": None},
                    "long": {
                        "expires_at": soon,
                        "message_id": 8,
                        "decision": None,
                        "text": "가" * 4096,
                        "closed": False,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    fake.responses["getUpdates"] = [_ok([_button_update(5, "a:legacy"), _button_update(6, "r:long")])]
    events = make_bot(state_path=path).poll()
    assert [e.decision for e in events] == [Decision.APPROVED, Decision.REJECTED]  # type: ignore[union-attr]
    legacy, long = fake.calls("editMessageText")
    assert legacy["text"] == "확인 요청 legacy\n\n✅ 승인함 15:00"
    assert long["text"].endswith("가\n\n❌ 거절함 15:00")
    assert len(long["text"]) == 4096


def test_failed_callback_notice_does_not_lose_events(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """버튼 알림 띄우기가 실패해도 사건은 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("x1", "a", expires_at=NOW + timedelta(minutes=5))
    fake.responses["getUpdates"] = [_ok([_button_update(5, "a:x1")])]
    fake.responses["answerCallbackQuery"] = [_fail(400, "query is too old")]
    (answer,) = bot.poll()
    assert isinstance(answer, ConfirmationAnswer) and answer.decision is Decision.APPROVED


def test_state_write_failure_keeps_offset(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """상태 파일을 못 쓰면 사건을 돌려주지 않고 위치도 올리지 않아 다음에 다시 받는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    import roboframework.notify.telegram as telegram

    bot = _started(make_bot, fake)
    fake.responses["getUpdates"] = [_ok([_text_update(5, "/halt")])]
    original = telegram.write_private_file

    def fail(path: Path, text: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(telegram, "write_private_file", fail)
    with pytest.raises(TelegramError) as raised:
        bot.poll()
    assert raised.value.kind is FailureKind.STORAGE
    monkeypatch.setattr(telegram, "write_private_file", original)
    (command,) = bot.poll()
    assert command.name is CommandName.HALT  # type: ignore[union-attr]
    assert [c["offset"] for c in fake.calls("getUpdates")[1:]] == [5, 5]


def test_malformed_state_is_storage_error(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path
) -> None:
    """읽지 못하는 상태 파일은 STORAGE 오류이고 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    path = tmp_path / "state.json"
    path.write_text('{"offset": "five", "confirmations": {}}', encoding="utf-8")
    with pytest.raises(TelegramError) as raised:
        make_bot(state_path=path).poll()
    assert raised.value.kind is FailureKind.STORAGE
    assert fake.requests == []


def test_old_confirmations_are_pruned(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path
) -> None:
    """만료가 7일보다 지난 확인 요청은 상태 파일을 쓸 때 버린다.

    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    path = tmp_path / "state.json"
    old = (NOW - timedelta(days=8)).isoformat()
    recent = (NOW - timedelta(days=6)).isoformat()
    path.write_text(
        json.dumps(
            {
                "offset": 3,
                "confirmations": {
                    "old": {"expires_at": old, "message_id": 1, "decision": None},
                    "recent": {"expires_at": recent, "message_id": 2, "decision": "approved"},
                },
            }
        ),
        encoding="utf-8",
    )
    make_bot(state_path=path).poll()
    assert set(json.loads(path.read_text())["confirmations"]) == {"recent"}


def test_poll_checks_timeout(make_bot: Callable[..., TelegramBot]) -> None:
    """긴 폴링 시간은 0~25초의 정수다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    with pytest.raises(ValueError):
        make_bot().poll(26)
    with pytest.raises(TypeError):
        make_bot().poll(True)


def test_rate_limit_waits_retry_after_then_fails(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, sleeps: list[float]
) -> None:
    """429는 retry_after만큼 기다려 다시 보내고, 횟수를 넘으면 RATE_LIMIT 오류다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """
    limited = _fail(429, "Too Many Requests: retry after 3", parameters={"retry_after": 3})
    fake.responses["sendMessage"] = [
        limited,
        _ok({"message_id": 9, "chat": {"id": CHAT}, "date": 0}),
    ]
    (sent,) = make_bot().send_text("알림")
    assert sent.message_id == 9
    assert 3 in sleeps
    assert len(fake.calls("sendMessage")) == 2
    fake.responses["sendMessage"] = [_fail(429, "Too Many Requests", parameters={"retry_after": 999})]
    with pytest.raises(TelegramError) as raised:
        make_bot(max_rate_limit_retries=1).send_text("알림")
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, 429)
    assert 60 in sleeps


@pytest.mark.parametrize(
    ("response", "kind", "code"),
    [
        (_fail(401, "Unauthorized"), FailureKind.AUTH, 401),
        (_fail(404, "Not Found"), FailureKind.AUTH, 404),
        (_fail(403, "Forbidden: bot was blocked by the user"), FailureKind.AUTH, 403),
        (_fail(502, "Bad Gateway"), FailureKind.TRANSIENT, 502),
        (_fail(409, "Conflict: terminated by other getUpdates request"), FailureKind.UNKNOWN, 409),
        (HttpResponse(status=200, body=b"not json"), FailureKind.MALFORMED, 200),
        (HttpResponse(status=502, body=b"<html>"), FailureKind.TRANSIENT, 502),
        (_ok({"chat": {"id": CHAT}}), FailureKind.MALFORMED, None),
    ],
)
def test_failures_have_kinds(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    response: HttpResponse,
    kind: FailureKind,
    code: int | None,
) -> None:
    """실패마다 종류와 코드가 정해져 있다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """
    fake.responses["sendMessage"] = [response]
    with pytest.raises(TelegramError) as raised:
        make_bot().send_text("알림")
    assert (raised.value.kind, raised.value.code) == (kind, code)
    assert len(fake.calls("sendMessage")) == 1


def test_network_failure_is_not_resent_and_hides_token(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, caplog: pytest.LogCaptureFixture
) -> None:
    """연결 실패는 다시 보내지 않고, 예외와 로그에서 주소의 토큰을 가린다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """
    caplog.set_level(logging.DEBUG)
    fake.responses["sendMessage"] = [
        MarketDataError(f"POST /bot{TOKEN}/sendMessage failed: timed out", kind=FailureKind.TRANSIENT)
    ]
    with pytest.raises(TelegramError) as raised:
        make_bot().send_text("알림")
    assert raised.value.kind is FailureKind.TRANSIENT
    assert raised.value.__cause__ is None
    assert TOKEN not in str(raised.value)
    assert "/bot***/sendMessage" in str(raised.value)
    assert len(fake.calls("sendMessage")) == 1
    fake.responses["sendMessage"] = [_fail(400, f"Bad Request: token {TOKEN}")]
    with pytest.raises(TelegramError) as raised:
        make_bot().send_text("알림")
    assert TOKEN not in str(raised.value)
    assert TOKEN not in caplog.text


def test_test_command_sends_and_polls(
    fake: FakeTelegram,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """send-test는 시험 글과 확인 요청을 보내고 poll은 받은 사건을 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#86-시험-명령
    """
    # 시험 명령은 실제 호출 간격(1초)을 쓰므로 기다리기를 막는다.
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    keys = {"lookup": {"TELEGRAM_BOT_TOKEN": TOKEN}.get, "environ": {"TELEGRAM_CHAT_ID": str(CHAT)}}
    state = ["--state-path", str(tmp_path / "state.json")]
    assert main(["send-test", *state], http=fake, **keys) == 0  # type: ignore[arg-type]
    output = capsys.readouterr().out
    assert "sent message 51" in output and "sent confirmation 52" in output
    first, second = fake.calls("sendMessage")
    assert "reply_markup" not in first and "reply_markup" in second
    assert main(["poll", *state, "--timeout", "0"], http=fake, **keys) == 0  # type: ignore[arg-type]
    fake.responses["getUpdates"] = [_ok([_text_update(1, "/status")])]
    assert main(["poll", *state, "--timeout", "0"], http=fake, **keys) == 0  # type: ignore[arg-type]
    assert "command status" in capsys.readouterr().out
    fake.responses["sendMessage"] = [_fail(401, "Unauthorized")]
    assert main(["send-test", *state], http=fake, **keys) == 1  # type: ignore[arg-type]
    error = capsys.readouterr().err
    assert "AUTH" in error and TOKEN not in error


def test_redirect_is_a_failure_even_with_ok_body(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """3xx는 본문이 ok여도 성공이 아니고 다시 보내지 않는다. 토큰과 Location은 글에 없다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """
    fake.responses["sendMessage"] = [
        HttpResponse(
            status=302,
            body=json.dumps({"ok": True, "result": {"message_id": 1, "chat": {"id": CHAT}, "date": 0}}).encode(),
            headers={"location": f"https://x.example/bot{TOKEN}/sendMessage"},
        )
    ]
    with pytest.raises(TelegramError) as raised:
        make_bot().send_text("안녕")
    assert raised.value.kind is FailureKind.UNKNOWN
    assert TOKEN not in str(raised.value) and "x.example" not in str(raised.value)
    assert len(fake.calls("sendMessage")) == 1
