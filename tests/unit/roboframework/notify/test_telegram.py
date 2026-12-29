"""텔레그램 봇 연결 roboframework.notify.telegram을 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import hashlib
import json
import logging
import stat
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.notify import (
    AnswerOutcome,
    ButtonPress,
    ChatMessage,
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    ExtraCommand,
    MessageContent,
    TelegramBot,
    TelegramError,
    TelegramMaybeSent,
    TelegramNotSent,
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
        # 채우면 getUpdates가 실제 규칙을 따른다: 받은 offset 앞의 업데이트는 지우고(잊고) 남은 것을 준다.
        self.queue: list[dict[str, Any]] | None = None

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        method = request.url.rsplit("/", 1)[-1]
        if method == "getUpdates" and self.queue is not None:
            offset = json.loads(request.body or b"{}").get("offset", 0)
            if offset < 0:
                return _ok(self.queue[offset:])
            self.queue = [update for update in self.queue if update["update_id"] >= offset]
            return _ok(list(self.queue))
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
        "allowed_updates": ["message", "edited_message", "callback_query"],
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
    """이 대화의 명령만 해석하고 다른 대화는 버리며 위치는 올린다. 명령이 아닌 글은 따로 나온다(M5-T7).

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
    assert [event.update_id for event in events if isinstance(event, ChatMessage)] == [8, 11]
    assert tuple(event for event in events if isinstance(event, Command)) == (
        Command(
            name=CommandName.STATUS,
            args=(),
            message_id=105, update_id=5,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.HALT,
            args=("오늘", "장"),
            message_id=107, update_id=7,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.HELP,
            args=(),
            message_id=109, update_id=9,
            sent_at=datetime.fromtimestamp(1_798_092_000, UTC),
        ),
        Command(
            name=CommandName.UNKNOWN,
            args=("005930",),
            message_id=110, update_id=10,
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
        Command(name=CommandName.AUTO, args=(), message_id=105, update_id=5, sent_at=sent),
        Command(name=CommandName.AUTO, args=("off", "휴가", "중"), message_id=106, update_id=6, sent_at=sent),
        Command(name=CommandName.AUTO, args=("on",), message_id=108, update_id=8, sent_at=sent),
    )
    assert f"another chat {OTHER_CHAT}" in caplog.text
    bot.poll()
    assert fake.calls("getUpdates")[-1]["offset"] == 10


@pytest.mark.parametrize(
    ("name", "mixed_case", "command", "args", "unknown"),
    [
        ("fills", "FiLLs", "fills", ("오늘", "ABC"), "fill"),
        ("paper_fills", "PaPeR_FiLLs", "fills", ("오늘", "ABC"), "paper_fill"),
        ("paper_portfolio", "PaPeR_PoRtFoLiO", "paper_portfolio", ("02",), "portfolio"),
        ("live_portfolio", "LiVe_PoRtFoLiO", "live_portfolio", ("02",), "portfolio"),
    ],
)
def test_poll_parses_account_commands_only_from_new_messages_in_the_allowed_chat(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    name: str,
    mixed_case: str,
    command: str,
    args: tuple[str, ...],
    unknown: str,
) -> None:
    """허락한 대화의 새 명령만 받고, 대소문자와 봇 이름을 처리해 인자를 그대로 넘긴다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    edited = _text_update(8, f"/{name}")
    fake.responses["getUpdates"] = [
        _ok(
            [
                _text_update(5, f"/{name}"),
                _text_update(6, f"/{mixed_case}@RoboBot  {' '.join(args)}"),
                _text_update(7, f"/{name}", chat_id=OTHER_CHAT),
                {"update_id": 8, "edited_message": edited["message"]},
                _text_update(9, "/help"),
                _text_update(10, f"/{unknown}"),
            ]
        ),
        _ok([]),
    ]
    sent = datetime.fromtimestamp(1_798_092_000, UTC)
    assert bot.poll() == (
        Command(name=CommandName(command), args=(), message_id=105, update_id=5, sent_at=sent),
        Command(name=CommandName(command), args=args, message_id=106, update_id=6, sent_at=sent),
        Command(name=CommandName.HELP, args=(), message_id=109, update_id=9, sent_at=sent),
        Command(name=CommandName.UNKNOWN, args=(), message_id=110, update_id=10, sent_at=sent),
    )
    assert bot.poll() == ()
    assert fake.calls("getUpdates")[-1]["offset"] == 11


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
        ConfirmationAnswer(request_id="early", decision=Decision.APPROVED, expired=False, answered_at=at, update_id=5),
        ConfirmationAnswer(request_id="late", decision=Decision.REJECTED, expired=True, answered_at=at, update_id=6),
        ConfirmationAnswer(request_id="no", decision=Decision.REJECTED, expired=False, answered_at=at, update_id=7),
        ConfirmationAnswer(request_id="ghost", decision=Decision.REJECTED, expired=True, answered_at=at, update_id=8),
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
        request_id="quiet", decision=Decision.REJECTED, expired=True, answered_at=clock[0], update_id=6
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
    # 기본 동작은 그대로이고, 다 기다린 뒤의 실패는 보내지 못한 실패이며 자르지 않은 retry_after를 담는다.
    assert isinstance(raised.value, TelegramNotSent) and raised.value.retry_after == 999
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


def test_chat_messages_carry_their_shape_and_hide_text(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """명령이 아닌 메시지는 글, 때, update_id, 보낸 사람, 1:1, 전달, 고침, 종류를 담고 글은 repr과 로그에 없다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    private = {"id": CHAT, "type": "private"}
    base = {"date": 1_798_092_000, "chat": private, "from": {"id": 9001, "is_bot": False}}
    secret = "내 계좌 비밀 메모"
    fake.responses["getUpdates"] = [
        _ok(
            [
                {"update_id": 5, "message": {**base, "message_id": 20, "text": secret}},
                {"update_id": 6, "message": {**base, "message_id": 21, "photo": [{"file_id": "p"}], "caption": "차트"}},
                {"update_id": 7, "message": {**base, "message_id": 22, "sticker": {"file_id": "s"}}},
                {"update_id": 8, "message": {**base, "message_id": 23, "animation": {}, "document": {}}},
                {"update_id": 9, "message": {**base, "message_id": 24, "text": "옮김", "forward_origin": {"type": "user"}}},
                {"update_id": 10, "edited_message": {**base, "message_id": 20, "text": "고친 글", "edit_date": 1}},
                {"update_id": 11, "edited_message": {**base, "message_id": 25, "text": "/halt"}},
                {"update_id": 12, "message": {**base, "chat": {"id": OTHER_CHAT, "type": "private"}, "message_id": 26, "text": "남"}},
                {"update_id": 13, "message": {"message_id": 27, "date": 1_798_092_000, "chat": {"id": CHAT, "type": "group"}, "new_chat_title": "t"}},
            ]
        ),
    ]
    with caplog.at_level(logging.DEBUG):
        events = bot.poll()
    messages = [event for event in events if isinstance(event, ChatMessage)]
    assert len(events) == len(messages) == 7
    first = messages[0]
    assert (first.update_id, first.message_id, first.text, first.content) == (5, 20, secret, MessageContent.TEXT)
    assert first.sent_at == datetime.fromtimestamp(1_798_092_000, UTC)
    assert (first.sender_id, first.private, first.forwarded, first.edited) == (9001, True, False, False)
    assert [(m.content, m.text) for m in messages[1:4]] == [
        (MessageContent.PHOTO, "차트"),
        (MessageContent.STICKER, None),
        (MessageContent.ANIMATION, None),
    ]
    assert messages[4].forwarded and messages[4].text == "옮김"
    assert messages[5].edited and messages[5].text == "고친 글" and messages[5].update_id == 10
    last = messages[6]
    assert (last.content, last.private, last.sender_id) == (MessageContent.OTHER, False, None)
    assert secret not in repr(first) and secret not in caplog.text and "고친 글" not in caplog.text


def test_unsaved_offset_refuses_the_next_poll_until_saved(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    tmp_path: Path,
) -> None:
    """저장하지 않은 위치가 있으면 다음 poll을 거절해, 텔레그램이 앞 글을 지우지 않게 한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    state_file = tmp_path / "bot" / "state.json"
    fake.queue = [_text_update(5, "안녕"), _text_update(6, "/status")]
    events = bot.poll(save_offset=False)
    assert [(type(event), event.update_id) for event in events] == [(ChatMessage, 5), (Command, 6)]
    assert json.loads(state_file.read_text())["offset"] == 5
    with pytest.raises(RuntimeError):
        bot.poll()
    with pytest.raises(RuntimeError):
        bot.poll(save_offset=False)
    # 거절한 poll은 텔레그램을 부르지 않으므로 앞 글이 남아 있다.
    assert [update["update_id"] for update in fake.queue] == [5, 6]
    # 저장하기 전에 다시 켜면 저장된 위치부터 같은 글을 다시 받는다(부르는 쪽이 update_id로 거른다).
    restarted = make_bot()
    again = restarted.poll(save_offset=False)
    assert [event.update_id for event in again] == [5, 6]
    bot.save_offset()
    assert json.loads(state_file.read_text())["offset"] == 7
    bot.save_offset()
    fake.queue.append(_text_update(7, "/halt"))
    (halt,) = bot.poll()
    assert isinstance(halt, Command) and halt.name is CommandName.HALT and halt.update_id == 7
    with pytest.raises(TypeError):
        bot.poll(save_offset=1)  # type: ignore[arg-type]


def test_unsaved_offset_still_saves_button_answers(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    tmp_path: Path,
) -> None:
    """위치를 나중에 남겨도 버튼 응답의 답은 바로 남아 다시 와도 사건이 두 번 나지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("req-1", "살까요?", expires_at=NOW + timedelta(minutes=5))
    fake.responses["getUpdates"] = [_ok([_button_update(5, "a:req-1")])]
    (answer,) = bot.poll(save_offset=False)
    assert isinstance(answer, ConfirmationAnswer) and answer.decision is Decision.APPROVED
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())
    assert saved["offset"] == 5 and saved["confirmations"]["req-1"]["decision"] == "approved"
    assert make_bot().poll() == ()


def test_test_command_prints_chat_messages_without_text(
    fake: FakeTelegram,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """시험 명령의 poll은 명령이 아닌 메시지의 글 대신 길이만 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#86-시험-명령
    """
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    keys = {"lookup": {"TELEGRAM_BOT_TOKEN": TOKEN}.get, "environ": {"TELEGRAM_CHAT_ID": str(CHAT)}}
    state = ["--state-path", str(tmp_path / "state.json")]
    assert main(["poll", *state, "--timeout", "0"], http=fake, **keys) == 0  # type: ignore[arg-type]
    fake.responses["getUpdates"] = [_ok([_text_update(1, "비밀 글")])]
    assert main(["poll", *state, "--timeout", "0"], http=fake, **keys) == 0  # type: ignore[arg-type]
    output = capsys.readouterr().out
    assert "message text length 4" in output and "비밀" not in output



@pytest.mark.parametrize(
    "weird",
    [
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "날짜 없음", "message_id": 1}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "/status", "message_id": 1}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "x", "message_id": "1", "date": 1}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "x", "message_id": 1, "date": 10**20}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "/halt", "message_id": 1, "date": -10**15}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "text": "x", "message_id": 1, "date": 1.5}},
        {"update_id": 5, "message": {"chat": {"id": CHAT}, "sticker": {}, "message_id": True, "date": 1}},
        {"update_id": 5, "edited_message": {"chat": {"id": CHAT}, "text": "고침", "message_id": 1}},
        {"update_id": 5, "edited_message": {"chat": {"id": CHAT}, "text": "고침", "message_id": 1, "date": 10**20}},
        {"update_id": 5, "message": "글"},
        {"update_id": 5, "message": {"chat": "x", "text": "x"}},
        {"update_id": 5, "callback_query": {"id": 1, "data": None, "message": {"chat": {"id": CHAT}}}},
        {"update_id": 5, "callback_query": "x"},
        {"update_id": 5, "channel_post": {"text": "x"}},
    ],
)
def test_halt_after_any_weird_update_still_arrives(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
    weird: dict[str, Any],
) -> None:
    """이상한 업데이트 하나가 받기를 멈추지 않는다: 버리고 위치를 올려 그 뒤의 /halt가 닿는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _started(make_bot, fake)
    fake.queue = [weird, _text_update(6, "/halt")]
    with caplog.at_level(logging.WARNING):
        events = bot.poll()
    halts = [event for event in events if isinstance(event, Command)]
    assert [(event.name, event.update_id) for event in halts] == [(CommandName.HALT, 6)]
    assert bot.poll() == ()
    assert fake.calls("getUpdates")[-1]["offset"] == 7



def test_quick_send_does_not_wait_on_rate_limit(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, sleeps: list[float]
) -> None:
    """quick이면 429에서 자지 않고 다시 보내지 않으며 retry_after를 담은 TelegramNotSent를 바로 낸다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    bot = make_bot()
    fake.responses["sendMessage"] = [_fail(429, "Too Many Requests", parameters={"retry_after": 120})]
    with pytest.raises(TelegramNotSent) as raised:
        bot.send_text("알림", quick=True)
    assert (raised.value.kind, raised.value.retry_after) == (FailureKind.RATE_LIMIT, 120)
    # 호출 간격(1초)만 지키고 429의 기다림(120초)은 없다.
    assert all(seconds <= 1 for seconds in sleeps) and len(fake.calls("sendMessage")) == 1
    with pytest.raises(TelegramNotSent):
        bot.send_markdown("*굵게*", quick=True)
    with pytest.raises(TelegramNotSent):
        bot.send_confirmation("q-1", "살까요?", expires_at=NOW + timedelta(minutes=5), quick=True)
    fake.responses["editMessageText"] = [_fail(429, "Too Many Requests")]
    with pytest.raises(TelegramNotSent) as edited:
        bot.edit_message(51, "고침", quick=True)
    assert edited.value.retry_after == 1
    assert all(seconds <= 1 for seconds in sleeps) and len(fake.calls("sendMessage")) == 3


def test_timeout_covers_the_whole_call_and_may_have_sent(make_bot: Callable[..., TelegramBot], tmp_path: Path) -> None:
    """시간 한도는 호출 하나 전체에 걸리고, 넘으면 보냈는지 모르는 TelegramMaybeSent를 바로 낸다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    release = threading.Event()
    calls: list[str] = []

    def hanging(request: HttpRequest) -> HttpResponse:
        # 주소 찾기나 연결에서 멈춘 것처럼 돌아오지 않는다.
        calls.append(request.url.rsplit("/", 1)[-1])
        release.wait(5)
        return _ok({"message_id": 1, "chat": {"id": CHAT}, "date": 0})

    bot = make_bot(http=hanging)
    started = time.monotonic()
    with pytest.raises(TelegramMaybeSent) as raised:
        bot.send_text("알림", timeout_seconds=0.05)
    release.set()
    assert time.monotonic() - started < 2
    assert raised.value.kind is FailureKind.TRANSIENT and "timed out after 0.05 s" in str(raised.value)
    assert TOKEN not in str(raised.value) and calls == ["sendMessage"]
    for bad in (0, -1, 301, float("nan")):
        with pytest.raises(ValueError):
            bot.send_text("알림", timeout_seconds=bad)
    with pytest.raises(TypeError):
        bot.send_text("알림", quick="yes")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        bot.send_text("알림", timeout_seconds=True)


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_fail(429, "Too Many Requests"), TelegramNotSent),
        (_fail(400, "Bad Request: can't parse entities"), TelegramNotSent),
        (_fail(403, "Forbidden"), TelegramNotSent),
        (_fail(409, "Conflict"), TelegramNotSent),
        (_fail(502, "Bad Gateway"), TelegramMaybeSent),
        (HttpResponse(status=200, body=b"not json"), TelegramMaybeSent),
        (_ok({"chat": {"id": CHAT}}), TelegramMaybeSent),
        (ConnectionResetError("reset"), TelegramMaybeSent),
        (TimeoutError("timed out"), TelegramMaybeSent),
    ],
)
def test_failures_say_whether_the_message_may_have_gone(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, response: object, kind: type
) -> None:
    """보내지 못한 실패(429, 4xx)와 보냈는지 모르는 실패(시간 초과, 연결, 5xx, 모양 틀림)를 예외 타입으로 나눈다.

    @doc: knowledge/semantic/design/Connectors.md#85-실패와-다시-보내기
    """
    fake.responses["sendMessage"] = [response]  # type: ignore[list-item]
    with pytest.raises(kind) as raised:
        make_bot().send_text("알림", quick=True)
    assert isinstance(raised.value, TelegramError)
    other = TelegramMaybeSent if kind is TelegramNotSent else TelegramNotSent
    assert not isinstance(raised.value, other)


def test_poll_can_answer_buttons_without_waiting(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    sleeps: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """버튼 응답에 대한 답(answerCallbackQuery, 메시지 고치기)도 quick이면 429에서 기다리지 않고 경고만 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#82-보내기
    """
    bot = _started(make_bot, fake)
    bot.send_confirmation("q-2", "살까요?", expires_at=NOW + timedelta(minutes=5))
    limited = _fail(429, "Too Many Requests", parameters={"retry_after": 60})
    fake.responses["answerCallbackQuery"] = [limited]
    fake.responses["editMessageText"] = [limited]
    fake.responses["getUpdates"] = [_ok([_button_update(5, "a:q-2")])]
    with caplog.at_level(logging.WARNING):
        (answer,) = bot.poll(quick=True, send_timeout_seconds=1)
    assert isinstance(answer, ConfirmationAnswer) and answer.decision is Decision.APPROVED
    assert all(seconds <= 1 for seconds in sleeps)
    assert len(fake.calls("answerCallbackQuery")) == 1 and len(fake.calls("editMessageText")) == 1
    assert "cannot answer a callback query" in caplog.text and "cannot close confirmation" in caplog.text
    with pytest.raises(ValueError):
        bot.poll(send_timeout_seconds=0)



def _deferred_bot(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime]
) -> TelegramBot:
    """확인 요청 "d-1"(5분 뒤 만료)을 보낸, 처음 받기를 마친 봇."""
    bot = _started(make_bot, fake)
    bot.send_confirmation("d-1", "살까요?", expires_at=NOW + timedelta(minutes=5))
    clock[0] = NOW + timedelta(minutes=1)
    return bot


def test_deferred_answer_shows_nothing_until_the_bot_resolves(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """미루면 poll은 알림도 고치기도 답 남기기도 하지 않고, resolve가 정한 결과를 남기고 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)
    assert isinstance(answer, ConfirmationAnswer) and answer.decision is Decision.APPROVED
    assert fake.calls("answerCallbackQuery") == [] and fake.calls("editMessageText") == []
    state_file = tmp_path / "bot" / "state.json"
    assert json.loads(state_file.read_text())["confirmations"]["d-1"]["decision"] is None
    with pytest.raises(RuntimeError):
        bot.save_offset()
    bot.resolve(answer, AnswerOutcome.APPROVED)
    saved = json.loads(state_file.read_text())["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"]) == ("approved", True)
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == ["승인함"]
    (edit,) = fake.calls("editMessageText")
    assert edit["text"].endswith("✅ 승인함 15:01") and edit["reply_markup"] == {"inline_keyboard": []}
    bot.save_offset()
    with pytest.raises(ValueError):
        bot.resolve(answer, AnswerOutcome.APPROVED)


@pytest.mark.parametrize(
    ("outcome", "note", "notice", "line"),
    [
        (AnswerOutcome.REJECTED, None, "거절함", "❌ 거절함 15:01"),
        (AnswerOutcome.RETRY, None, "다시 확인 필요", "🔁 다시 확인 필요"),
        (AnswerOutcome.RETRY, "값이 바뀌어 다시 묻습니다.", "다시 확인 필요", "값이 바뀌어 다시 묻습니다\\."),
    ],
)
def test_bot_chooses_what_the_screen_shows_and_the_request_closes(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    clock: list[datetime],
    tmp_path: Path,
    outcome: AnswerOutcome,
    note: str | None,
    notice: str,
    line: str,
) -> None:
    """봇이 고른 결과와 글이 알림과 메시지에 보이고, 거절과 다시 확인은 요청을 닫아 다시 눌러도 답이 하나다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)
    bot.resolve(answer, outcome, note=note)  # type: ignore[arg-type]
    bot.save_offset()
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == [notice]
    assert fake.calls("editMessageText")[-1]["text"].endswith(line)
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"]) == ("rejected", True)
    fake.queue = [_button_update(6, "a:d-1")]
    assert bot.poll(save_offset=False, defer_answers=True) == ()
    assert fake.calls("answerCallbackQuery")[-1]["text"] == "이미 응답함"


def test_crash_before_resolving_leaves_no_false_result_and_redelivers(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime]
) -> None:
    """정하기 전에 죽으면 화면에 결과가 없고, 다시 켜면 같은 응답을 다시 받는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1")]
    (first,) = bot.poll(save_offset=False, defer_answers=True)
    # 여기서 죽었다고 본다: 새 봇을 같은 상태 파일로 켠다.
    restarted = make_bot()
    (again,) = restarted.poll(save_offset=False, defer_answers=True)
    assert again == first
    assert fake.calls("answerCallbackQuery") == [] and fake.calls("editMessageText") == []
    restarted.resolve(again, AnswerOutcome.APPROVED)
    restarted.save_offset()
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == ["승인함"]


def test_double_press_gives_one_answer(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime]
) -> None:
    """한 poll에 같은 요청의 응답이 둘이면 첫 것만 사건이 되고 뒤 것은 정할 때 "이미 응답함"이다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1"), _button_update(6, "r:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)
    assert answer.update_id == 5 and answer.decision is Decision.APPROVED  # type: ignore[union-attr]
    bot.resolve(answer, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    notices = [(c["callback_query_id"], c["text"]) for c in fake.calls("answerCallbackQuery")]
    assert notices == [("cb-5", "승인함"), ("cb-6", "이미 응답함")]
    assert len(fake.calls("editMessageText")) == 1


def test_deferred_answers_guard_their_rules(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], sleeps: list[float]
) -> None:
    """미루기는 save_offset=False와만 쓰고, 만료나 모르는 요청은 승인할 수 없으며, quick이면 기다리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    with pytest.raises(ValueError):
        bot.poll(defer_answers=True)
    fake.queue = [_button_update(5, "a:ghost")]
    (ghost,) = bot.poll(save_offset=False, defer_answers=True)
    with pytest.raises(ValueError):
        bot.resolve(ghost, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        bot.resolve(ghost, AnswerOutcome.RETRY, note=" ")  # type: ignore[arg-type]
    other = ConfirmationAnswer(request_id="x", decision=Decision.APPROVED, expired=False, answered_at=NOW, update_id=99)
    with pytest.raises(ValueError):
        bot.resolve(other, AnswerOutcome.REJECTED)
    limited = _fail(429, "Too Many Requests", parameters={"retry_after": 60})
    fake.responses["answerCallbackQuery"] = [limited]
    bot.resolve(ghost, AnswerOutcome.REJECTED, quick=True, timeout_seconds=1)  # type: ignore[arg-type]
    assert all(seconds <= 1 for seconds in sleeps) and fake.calls("editMessageText") == []
    bot.save_offset()
    # 만료 뒤의 응답은 승인으로 정할 수 없다. 정하지 않은 동안 "만료됨"으로 닫지도 않는다.
    clock[0] = NOW + timedelta(minutes=10)
    fake.queue = [_button_update(6, "a:d-1")]
    (late,) = bot.poll(save_offset=False, defer_answers=True)
    assert late.expired  # type: ignore[union-attr]
    assert fake.calls("editMessageText") == []
    with pytest.raises(ValueError):
        bot.resolve(late, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    bot.resolve(late, AnswerOutcome.REJECTED, note="만료되어 거절함")  # type: ignore[arg-type]
    assert fake.calls("editMessageText")[-1]["text"].endswith("만료되어 거절함")


def test_resolve_saves_before_showing(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """답을 남기지 못하면 STORAGE 오류이고 화면에는 아무것도 띄우지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    import roboframework.notify.telegram as telegram

    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)

    def fail(path: Path, text: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(telegram, "write_private_file", fail)
    with pytest.raises(TelegramError) as raised:
        bot.resolve(answer, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    assert raised.value.kind is FailureKind.STORAGE
    assert fake.calls("answerCallbackQuery") == [] and fake.calls("editMessageText") == []



def test_unavailable_keeps_the_request_open_until_it_expires(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """만료 전의 UNAVAILABLE은 알림만 띄우고 답과 버튼을 남겨, 다시 누른 것이 새 사건이 된다. 만료 뒤면 닫는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1"), _button_update(6, "a:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)
    bot.resolve(answer, AnswerOutcome.UNAVAILABLE)  # type: ignore[arg-type]
    bot.save_offset()
    notices = [(c["callback_query_id"], c["text"]) for c in fake.calls("answerCallbackQuery")]
    assert notices == [("cb-5", "지금 받을 수 없음"), ("cb-6", "지금 받을 수 없음")]
    assert fake.calls("editMessageText") == []
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"]) == (None, False)
    # 다시 누르면 새 사건이 되고 이번에는 승인할 수 있다.
    fake.queue = [_button_update(7, "a:d-1")]
    (again,) = bot.poll(save_offset=False, defer_answers=True)
    assert again.update_id == 7  # type: ignore[union-attr]
    bot.resolve(again, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    bot.save_offset()
    assert fake.calls("editMessageText")[-1]["text"].endswith("✅ 승인함 15:01")
    # 만료 뒤의 UNAVAILABLE은 닫는다.
    bot.send_confirmation("d-2", "팔까요?", expires_at=clock[0] + timedelta(minutes=1))
    clock[0] += timedelta(minutes=2)
    fake.queue = [_button_update(8, "a:d-2")]
    (late,) = bot.poll(save_offset=False, defer_answers=True)
    bot.resolve(late, AnswerOutcome.UNAVAILABLE)  # type: ignore[arg-type]
    bot.save_offset()
    assert fake.calls("editMessageText")[-1]["text"].endswith("⚠️ 지금 받을 수 없음")
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["d-2"]
    assert (saved["decision"], saved["closed"]) == ("rejected", True)


def test_failed_state_write_does_not_block_the_next_poll(
    make_bot: Callable[..., TelegramBot],
    fake: FakeTelegram,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """poll이 상태를 쓰지 못해도 미룬 응답이 남아 다음 poll을 막지 않고, 버튼 응답과 /halt가 다시 온다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    import roboframework.notify.telegram as telegram

    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1"), _text_update(6, "/halt")]
    original = telegram.write_private_file

    def fail(path: Path, text: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(telegram, "write_private_file", fail)
    with pytest.raises(TelegramError):
        bot.poll(save_offset=False, defer_answers=True)
    monkeypatch.setattr(telegram, "write_private_file", original)
    events = bot.poll(save_offset=False, defer_answers=True)
    assert [type(event) for event in events] == [ConfirmationAnswer, Command]
    assert events[1].name is CommandName.HALT  # type: ignore[union-attr]
    bot.resolve(events[0], AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    bot.save_offset()


def test_already_recorded_approval_can_be_shown_after_expiry(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """봇이 이미 기록한 승인이라고 밝히면 만료 뒤에 다시 받은 응답도 "승인함"으로 맞추고, 밝히지 않으면 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.queue = [_button_update(5, "a:d-1")]
    bot.poll(save_offset=False, defer_answers=True)
    # 봇이 승인을 기록하고 화면을 고치기 전에 죽은 뒤 만료 뒤에 다시 켰다.
    clock[0] = NOW + timedelta(minutes=10)
    restarted = make_bot()
    (late,) = restarted.poll(save_offset=False, defer_answers=True)
    assert late.expired  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        restarted.resolve(late, AnswerOutcome.APPROVED)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        restarted.resolve(late, AnswerOutcome.REJECTED, already_recorded=True)  # type: ignore[arg-type]
    restarted.resolve(late, AnswerOutcome.APPROVED, already_recorded=True)  # type: ignore[arg-type]
    restarted.save_offset()
    assert fake.calls("answerCallbackQuery")[-1]["text"] == "승인함"
    assert fake.calls("editMessageText")[-1]["text"].endswith("✅ 승인함 15:10")
    saved = json.loads((tmp_path / "bot" / "state.json").read_text())["confirmations"]["d-1"]
    assert saved["decision"] == "approved"


# 확인 요청 목록과 닫기(M5-T7 F5)


def _state(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "bot" / "state.json").read_text())


def test_confirmations_lists_names_and_message_ids(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """파일이 없으면 None, 확인 요청이 없으면 빈 값, 있으면 이름과 메시지 번호다. 아무것도 바꾸지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = make_bot()
    assert bot.confirmations() is None
    assert not (tmp_path / "bot").exists() and fake.requests == []
    bot = _started(make_bot, fake)
    empty = bot.confirmations()
    assert empty is not None and dict(empty) == {}
    bot.send_confirmation("d-1", "살까요?", expires_at=NOW + timedelta(minutes=5))
    bot.send_confirmation("d-2", "팔까요?", expires_at=NOW + timedelta(minutes=5))
    before = (tmp_path / "bot" / "state.json").read_bytes()
    requests = len(fake.requests)
    listed = bot.confirmations()
    assert dict(listed or {}) == {"d-1": 51, "d-2": 52}
    with pytest.raises(TypeError):
        listed["d-3"] = 1  # type: ignore[index]
    assert (tmp_path / "bot" / "state.json").read_bytes() == before
    assert len(fake.requests) == requests
    # 다른 객체(다시 켠 봇)도 파일에서 읽는다. 답한 것과 닫은 것도 넣는다.
    fake.queue = [_button_update(5, "a:d-1")]
    clock[0] = NOW + timedelta(minutes=1)
    bot.poll()
    assert dict(make_bot().confirmations() or {}) == {"d-1": 51, "d-2": 52}


@pytest.mark.parametrize("content", [b"", b"{", b"[]", b'{"offset": 1}'])
def test_confirmations_unreadable_state_is_storage(
    make_bot: Callable[..., TelegramBot], tmp_path: Path, content: bytes
) -> None:
    """읽지 못하거나 형식이 틀린 상태 파일은 STORAGE다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    path = tmp_path / "bot" / "state.json"
    path.parent.mkdir()
    path.write_bytes(content)
    with pytest.raises(TelegramError) as raised:
        make_bot().confirmations()
    assert raised.value.kind is FailureKind.STORAGE
    assert path.read_bytes() == content


def test_confirmations_directory_state_is_storage(
    make_bot: Callable[..., TelegramBot], tmp_path: Path
) -> None:
    """상태 파일 자리가 폴더라 읽지 못해도 STORAGE다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    (tmp_path / "bot" / "state.json").mkdir(parents=True)
    with pytest.raises(TelegramError) as raised:
        make_bot().confirmations()
    assert raised.value.kind is FailureKind.STORAGE


def test_close_confirmation_records_then_edits(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """닫은 글을 먼저 남기고(답은 비움), 원래 글에 note를 붙여 버튼을 없앤 뒤 닫은 표시를 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    seen: list[dict[str, Any]] = []
    original = fake.__call__

    def watch(request: HttpRequest) -> HttpResponse:
        if request.url.endswith("/editMessageText"):
            seen.append(_state(tmp_path)["confirmations"]["d-1"])
        return original(request)

    bot = make_bot(http=watch)
    assert bot.close_confirmation("d-1", "다른 안을 아래에 보냈어요.") is True
    assert seen == [
        {
            "expires_at": (NOW + timedelta(minutes=5)).isoformat(),
            "message_id": 51,
            "decision": None,
            "text": seen[0]["text"],
            "closed": False,
            "note": "다른 안을 아래에 보냈어요.",
        }
    ]
    (edit,) = fake.calls("editMessageText")
    assert edit["message_id"] == 51
    assert edit["text"] == escape_markdown(f"{seen[0]['text']}\n\n다른 안을 아래에 보냈어요.")
    assert edit["reply_markup"] == {"inline_keyboard": []}
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"], saved["note"]) == (
        None,
        True,
        "다른 안을 아래에 보냈어요.",
    )


def test_close_confirmation_twice_is_the_same(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """두 번 불러도 같다. 두 번째는 HTTP를 부르지 않고 처음 글을 둔다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    assert bot.close_confirmation("d-1", "오늘은 쉬기로 했어요")
    before = (tmp_path / "bot" / "state.json").read_bytes()
    requests = len(fake.requests)
    assert bot.close_confirmation("d-1", "다른 글")
    assert make_bot().close_confirmation("d-1", "다른 글")
    assert len(fake.requests) == requests
    assert (tmp_path / "bot" / "state.json").read_bytes() == before


def test_close_confirmation_unknown_and_bad_arguments(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """모르는 이름, 틀린 이름과 note는 ValueError이고 아무것도 쓰거나 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    before = (tmp_path / "bot" / "state.json").read_bytes()
    requests = len(fake.requests)
    for request_id, note in [
        ("nope", "닫음"),
        ("bad id", "닫음"),
        ("d-1", ""),
        ("d-1", "   "),
        ("d-1", "x" * 201),
        ("d-1", 3),
    ]:
        with pytest.raises(ValueError):
            bot.close_confirmation(request_id, note)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        bot.close_confirmation("d-1", "닫음", quick="yes")  # type: ignore[arg-type]
    assert len(fake.requests) == requests
    assert (tmp_path / "bot" / "state.json").read_bytes() == before


def test_close_confirmation_leaves_answered_and_expired_requests(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """이미 답한 요청은 거짓이고 그대로, 답 없이 만료되어 닫은 요청은 참이고 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.send_confirmation("d-2", "팔까요?", expires_at=NOW + timedelta(minutes=2))
    fake.queue = [_button_update(5, "r:d-1")]
    bot.poll()
    clock[0] = NOW + timedelta(minutes=3)
    fake.queue = []
    bot.poll()
    assert _state(tmp_path)["confirmations"]["d-2"]["closed"] is True
    before = (tmp_path / "bot" / "state.json").read_bytes()
    edits = len(fake.calls("editMessageText"))
    assert bot.close_confirmation("d-1", "닫음") is False
    assert bot.close_confirmation("d-2", "닫음") is True
    assert (tmp_path / "bot" / "state.json").read_bytes() == before
    assert len(fake.calls("editMessageText")) == edits


def test_closed_request_is_not_edited_again_at_expiry(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """닫은 요청은 만료 때 "⌛ 만료됨"으로 다시 고치지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.close_confirmation("d-1", "다른 안을 아래에 보냈어요.")
    clock[0] = NOW + timedelta(minutes=10)
    fake.queue = []
    bot.poll()
    assert len(fake.calls("editMessageText")) == 1
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"]) == (None, True)


def test_close_resumes_after_dying_before_the_edit(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """상태에 쓴 뒤 고치기 전에 죽어도 다음 poll이 이어서 버튼을 없앤다. 만료 뒤라도 note로 고친다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    _deferred_bot(make_bot, fake, clock)

    def dying(request: HttpRequest) -> HttpResponse:
        if request.url.endswith("/editMessageText"):
            raise SystemExit("killed")
        return fake(request)

    with pytest.raises(SystemExit):
        make_bot(http=dying).close_confirmation("d-1", "다른 안을 아래에 보냈어요.")
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["closed"], saved["note"]) == (False, "다른 안을 아래에 보냈어요.")
    clock[0] = NOW + timedelta(minutes=10)
    fake.queue = []
    make_bot().poll()
    (edit,) = fake.calls("editMessageText")
    assert edit["text"].endswith(escape_markdown("다른 안을 아래에 보냈어요."))
    assert "만료됨" not in edit["text"]
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is True


def test_close_resumes_after_telegram_fails(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """텔레그램이 끊기면 경고만 남기고 참이다. 다음 poll이나 다시 부른 close가 이어서 고친다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.responses["editMessageText"] = [_fail(429, "Too Many Requests"), _ok(True)]
    assert bot.close_confirmation("d-1", "닫음", quick=True) is True
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is False
    assert bot.close_confirmation("d-1", "닫음") is True
    assert len(fake.calls("editMessageText")) == 2
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is True
    fake.queue = []
    bot.poll()
    assert len(fake.calls("editMessageText")) == 2


def test_close_poll_retries_until_telegram_answers(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """끊긴 동안은 간격을 늘려 가며(5초, 10초 …) 다시 해 보고, 그 시각 전의 poll은 고치지 않으며, 되면 그친다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    start = clock[0]
    fake.responses["editMessageText"] = [
        _fail(429, "Too Many Requests"),
        _fail(429, "Too Many Requests"),
        _ok(True),
    ]
    bot.close_confirmation("d-1", "닫음", quick=True)
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["close_retries"], saved["close_retry_at"]) == (1, (start + timedelta(seconds=5)).isoformat())
    fake.queue = []
    bot.poll(quick=True)
    bot.poll(quick=True)
    assert len(fake.calls("editMessageText")) == 1
    clock[0] = start + timedelta(seconds=5)
    bot.poll(quick=True)
    assert len(fake.calls("editMessageText")) == 2
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["closed"], saved["close_retries"]) == (False, 2)
    assert saved["close_retry_at"] == (clock[0] + timedelta(seconds=10)).isoformat()
    clock[0] += timedelta(seconds=9)
    bot.poll(quick=True)
    assert len(fake.calls("editMessageText")) == 2
    clock[0] += timedelta(seconds=1)
    bot.poll(quick=True)
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert saved["closed"] is True
    assert "close_retries" not in saved and "close_retry_at" not in saved
    bot.poll(quick=True)
    assert len(fake.calls("editMessageText")) == 3


def test_close_retry_waits_at_most_five_minutes_and_survives_a_restart(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """간격은 많아야 5분이고, 실패 수와 다음 시각은 상태 파일에 남아 다시 켠 봇도 잇는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    fake.responses["editMessageText"] = [_fail(429, "Too Many Requests")]
    bot.close_confirmation("d-1", "닫음", quick=True)
    fake.queue = []
    waits = []
    for _ in range(9):
        saved = _state(tmp_path)["confirmations"]["d-1"]
        due = datetime.fromisoformat(saved["close_retry_at"])
        waits.append((due - clock[0]).total_seconds())
        clock[0] = due
        bot.poll(quick=True)
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    # 다시 켠 봇: 다음 시각 전에는 고치지 않고, 그 뒤에는 남은 글로 고친다.
    count = len(fake.calls("editMessageText"))
    due = datetime.fromisoformat(_state(tmp_path)["confirmations"]["d-1"]["close_retry_at"])
    fake.responses["editMessageText"] = [_ok(True)]
    again = make_bot()
    clock[0] = due - timedelta(seconds=1)
    again.poll(quick=True)
    assert len(fake.calls("editMessageText")) == count
    clock[0] = due
    again.poll(quick=True)
    assert fake.calls("editMessageText")[-1]["text"].endswith(escape_markdown("닫음"))
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is True


def test_resolve_on_a_closed_request_reuses_the_close_note(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """닫은 요청에 늦게 온 응답을 note 없이 정하면, 다시 켠 뒤에도 닫을 때 남긴 글로 고친다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.close_confirmation("d-1", "다른 안을 아래에 보냈어요.")
    again = make_bot()
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = again.poll(save_offset=False, defer_answers=True)
    again.resolve(answer, AnswerOutcome.RETRY)
    assert fake.calls("editMessageText")[-1]["text"].endswith(escape_markdown("다른 안을 아래에 보냈어요."))
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"], saved["note"]) == ("rejected", True, "다른 안을 아래에 보냈어요.")
    again.save_offset()


def test_close_gives_up_on_a_400(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """400(메시지가 지워짐 등)은 다시 해도 되지 않으므로 닫은 것으로 한다. 글이 같다는 400은 성공이다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.send_confirmation("d-2", "팔까요?", expires_at=NOW + timedelta(minutes=5))
    fake.responses["editMessageText"] = [
        _fail(400, "Bad Request: message to edit not found"),
        _fail(400, "Bad Request: message is not modified"),
    ]
    assert bot.close_confirmation("d-1", "닫음")
    assert bot.close_confirmation("d-2", "닫음")
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is True
    assert _state(tmp_path)["confirmations"]["d-2"]["closed"] is True
    fake.queue = []
    bot.poll()
    assert len(fake.calls("editMessageText")) == 2


def test_close_state_write_failure_shows_nothing(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """상태 파일을 쓰지 못하면 STORAGE이고 메시지를 고치지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    folder = tmp_path / "bot"
    folder.chmod(0o500)
    try:
        with pytest.raises(TelegramError) as raised:
            bot.close_confirmation("d-1", "닫음")
    finally:
        folder.chmod(0o700)
    assert raised.value.kind is FailureKind.STORAGE
    assert fake.calls("editMessageText") == []
    assert "note" not in _state(tmp_path)["confirmations"]["d-1"]


def test_late_button_on_closed_request_is_not_approval(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """닫은 요청에 늦게 온 승인 버튼은 사건(withdrawn)으로 넘기고, 봇이 RETRY로 정한다. 승인은 막는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.close_confirmation("d-1", "다른 안을 아래에 보냈어요.")
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = bot.poll(save_offset=False, defer_answers=True)
    assert isinstance(answer, ConfirmationAnswer)
    assert (answer.decision, answer.withdrawn, answer.expired) == (Decision.REJECTED, True, False)
    with pytest.raises(ValueError):
        bot.resolve(answer, AnswerOutcome.APPROVED)
    bot.resolve(answer, AnswerOutcome.RETRY, note="이 안은 아래의 다른 안으로 바뀌었어요")
    saved = _state(tmp_path)["confirmations"]["d-1"]
    assert (saved["decision"], saved["closed"]) == ("rejected", True)
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == ["다시 확인 필요"]
    assert fake.calls("editMessageText")[-1]["text"].endswith(
        escape_markdown("이 안은 아래의 다른 안으로 바뀌었어요")
    )
    bot.save_offset()


def test_late_button_on_closed_request_cannot_stay_open(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """닫은 요청의 UNAVAILABLE은 열어 두지 않고 닫는다. already_recorded면 승인으로 맞춘다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.send_confirmation("d-2", "팔까요?", expires_at=NOW + timedelta(minutes=5))
    bot.close_confirmation("d-1", "닫음")
    bot.close_confirmation("d-2", "닫음")
    fake.queue = [_button_update(5, "a:d-1"), _button_update(6, "a:d-2")]
    first, second = bot.poll(save_offset=False, defer_answers=True)
    bot.resolve(first, AnswerOutcome.UNAVAILABLE)
    bot.resolve(second, AnswerOutcome.APPROVED, already_recorded=True)
    saved = _state(tmp_path)["confirmations"]
    assert (saved["d-1"]["decision"], saved["d-1"]["closed"]) == ("rejected", True)
    assert saved["d-2"]["decision"] == "approved"


def test_late_button_on_closed_request_without_deferring(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """미루지 않으면 답을 남기지 않고 메시지를 고치지 않으며 "이미 닫힌 요청"을 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    bot.close_confirmation("d-1", "닫음")
    before = _state(tmp_path)["confirmations"]
    fake.queue = [_button_update(5, "a:d-1")]
    (answer,) = bot.poll()
    assert isinstance(answer, ConfirmationAnswer)
    assert (answer.decision, answer.withdrawn) == (Decision.REJECTED, True)
    assert _state(tmp_path)["confirmations"] == before
    assert [c["text"] for c in fake.calls("answerCallbackQuery")] == ["이미 닫힌 요청"]
    assert len(fake.calls("editMessageText")) == 1


def test_old_state_files_still_read_and_unused_functions_change_nothing(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """note가 없는 옛 파일을 그대로 읽고, 두 함수를 부르지 않으면 파일에 note 칸이 생기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    path = tmp_path / "bot" / "state.json"
    path.parent.mkdir()
    old = {
        "offset": 5,
        "confirmations": {
            "o-1": {
                "expires_at": (NOW + timedelta(minutes=5)).isoformat(),
                "message_id": 7,
                "decision": None,
            }
        },
    }
    path.write_text(json.dumps(old))
    bot = make_bot()
    assert dict(bot.confirmations() or {}) == {"o-1": 7}
    bot.send_confirmation("d-1", "살까요?", expires_at=NOW + timedelta(minutes=5))
    clock[0] = NOW + timedelta(minutes=10)
    fake.queue = []
    bot.poll()
    assert "note" not in path.read_text()
    assert "close_retr" not in path.read_text()
    assert bot.close_confirmation("o-1", "닫음") is True



@pytest.mark.parametrize(
    "extra",
    [
        {"close_retries": -1, "close_retry_at": NOW.isoformat()},
        {"close_retries": True, "close_retry_at": NOW.isoformat()},
        {"close_retries": 1, "close_retry_at": "2027-01-12T10:00:00"},
    ],
)
def test_bad_close_retry_fields_are_a_storage_error(
    make_bot: Callable[..., TelegramBot], tmp_path: Path, extra: dict[str, object]
) -> None:
    """다시 고칠 칸의 모양이 틀리면(음수, 참·거짓, 시간대 없음) 상태 파일을 믿지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#84-상태-파일
    """
    path = tmp_path / "bot" / "state.json"
    path.parent.mkdir()
    item = {"expires_at": NOW.isoformat(), "message_id": 7, "decision": None, "note": "닫음", **extra}
    path.write_text(json.dumps({"offset": 5, "confirmations": {"o-1": item}}))
    with pytest.raises(TelegramError) as raised:
        make_bot().confirmations()
    assert raised.value.kind is FailureKind.STORAGE


def test_close_retry_far_in_the_future_after_a_clock_jump_is_due(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, clock: list[datetime], tmp_path: Path
) -> None:
    """시계가 앞으로 튀었을 때 적은 다음 시각이 5분보다 먼 앞날이면, 시계가 돌아온 뒤 때가 된 것으로 보고 고친다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _deferred_bot(make_bot, fake, clock)
    start = clock[0]
    fake.responses["editMessageText"] = [_fail(429, "Too Many Requests"), _ok(True)]
    # 시계가 하루 앞으로 튄 채 실패해 다음 시각이 하루 뒤로 적힌다.
    clock[0] = start + timedelta(days=1)
    bot.close_confirmation("d-1", "닫음", quick=True)
    fake.queue = []
    # 시계가 돌아왔다. 5분 안의 앞날이면 기다리지만, 하루 뒤는 때가 된 것이다.
    clock[0] = start
    bot.poll(quick=True)
    assert len(fake.calls("editMessageText")) == 2
    assert _state(tmp_path)["confirmations"]["d-1"]["closed"] is True


def _edited_update(update_id: int, text: str) -> dict[str, Any]:
    return {"update_id": update_id, "edited_message": {**_message(100 + update_id), "text": text}}


# 에이전트의 버튼과 명령이 섞인 한 묶음. 켜지 않은 봇에게는 모르는 것들이다.
_MIXED = [
    _button_update(5, "ag:stop:2026-W52"),
    _text_update(6, "/agents stop"),
    _button_update(7, "a:day-1"),
    _text_update(8, "/card@robo_bot reject c-0123456789abcdef"),
    _text_update(9, "/halt 급함"),
    _button_update(10, "zz:1"),
    _button_update(11, "ag:"),
    _button_update(12, "ag"),
    _button_update(13, "ag:resume:x", chat_id=OTHER_CHAT),
    _text_update(14, "/agents stop", chat_id=OTHER_CHAT),
    _edited_update(15, "/agents stop"),
    _text_update(16, "/nope"),
    _text_update(17, "그냥 글"),
    _button_update(18, "r:day-2"),
    _button_update(19, "a:day-1"),
    _text_update(20, "/status"),
]


def _transcript(bot: TelegramBot, fake: FakeTelegram, path: Path, *, defer: bool) -> str:
    """승인 요청 둘을 보내고 한 묶음을 받아 정한 뒤의 요청 전부, 사건, 상태 파일."""
    fake.requests.clear()
    for name in ("day-1", "day-2"):
        bot.send_confirmation(name, f"주문 {name}", expires_at=NOW + timedelta(hours=1))
    fake.responses["getUpdates"] = [_ok(_MIXED)]
    events = bot.poll(save_offset=not defer, defer_answers=defer)
    if defer:
        for event in events:
            if isinstance(event, ConfirmationAnswer):
                bot.resolve(event, AnswerOutcome(event.decision.value))
        bot.save_offset()
    requests = [
        [r.method, r.url, sorted(r.headers.items()), (r.body or b"").decode()] for r in fake.requests
    ]
    return json.dumps([requests, [repr(event) for event in events], path.read_text()], ensure_ascii=False)


@pytest.mark.parametrize(
    ("defer", "digest"),
    [
        (False, "599355963c0f6296751fc24a6db19d098b170f622552bf1de068ace4e800887f"),
        (True, "c9d0f5d912c28fd542a621dea89c6f563be4021930558c9946bc88f5bc9a7a29"),
    ],
)
def test_bot_without_extras_is_byte_identical_to_before(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path, defer: bool, digest: str
) -> None:
    """켜지 않은 봇의 요청, 사건, 상태 파일은 더 받는 자리가 생기기 전의 코드(54301cf)에서 뜬 값과 같다.

    지문은 그 코드에 같은 묶음을 주어 얻었다. 봇의 요청이나 화면을 일부러 바꿀 때만 새로 뜬다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    text = _transcript(_started(make_bot, fake), fake, tmp_path / "bot" / "state.json", defer=defer)
    assert hashlib.sha256(text.encode()).hexdigest() == digest, text


def _agents_bot(make_bot: Callable[..., TelegramBot], fake: FakeTelegram) -> TelegramBot:
    _started(make_bot, fake)
    return make_bot(button_prefixes=("ag",), extra_commands=("agents", "card"))


@pytest.mark.parametrize("defer", [False, True])
def test_extras_change_nothing_else_and_come_after_halt_and_approval(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, tmp_path: Path, defer: bool
) -> None:
    """켜도 요청과 상태 파일, 다른 사건은 그대로이고, 더 받은 것은 긴급 정지와 승인 뒤에 온다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    path = tmp_path / "bot" / "state.json"
    plain = json.loads(_transcript(_started(make_bot, fake), fake, path, defer=defer))
    path.unlink()
    fake.next_message_id = 50
    extra = json.loads(_transcript(_agents_bot(make_bot, fake), fake, path, defer=defer))
    assert extra[0] == plain[0] and extra[2] == plain[2]
    taken = ("update_id=6)", "update_id=8)")
    assert extra[1][:-4] == [event for event in plain[1] if not event.endswith(taken)]
    assert [event.split("(")[0] for event in extra[1][-4:]] == [
        "ButtonPress",
        "ExtraCommand",
        "ExtraCommand",
        "ButtonPress",
    ]
    assert "HALT" in "".join(extra[1][:-4]) and "cb-5" not in extra[1][-4]


def test_extra_events_carry_their_fields_and_drop_bad_shapes(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """버튼과 명령의 칸. 모양이 틀린 것은 버리고 뒤의 /halt는 온다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _agents_bot(make_bot, fake)
    command = _text_update(6, "/Card@robo_bot reject c-1")
    command["message"]["from"] = {"id": 9, "is_bot": True}
    command["message"]["chat"]["type"] = "group"
    # 뒤가 비었거나 글 번호가 없어도 서비스가 답할 수 있게 넘긴다.
    empty = _button_update(3000, "ag:")
    del empty["callback_query"]["message"]["message_id"]
    empty["callback_query"]["from"] = {"id": CHAT, "is_bot": False}
    empty["callback_query"]["message"]["chat"]["type"] = "private"
    bad: list[dict[str, Any]] = [
        {"update_id": 7, "callback_query": None},
        {"update_id": 8, "callback_query": {"id": "x", "data": "ag:stop"}},
        {"update_id": 9, "callback_query": {"id": 3, "data": "ag:stop", "message": _message()}},
        {"update_id": 10, "callback_query": {"id": "x", "data": "ag:stop", "message": {"message_id": 1}}},
        {"update_id": 11, "callback_query": {"id": "x", "data": ["ag:stop"], "message": _message()}},
    ]
    fake.responses["getUpdates"] = [_ok([_button_update(5, "ag:stop:2026-W52"), command, *bad, empty, _text_update(12, "/halt")])]
    halt, press, card, hollow = bot.poll()
    assert isinstance(halt, Command) and halt.name is CommandName.HALT
    assert press == ButtonPress(
        data="ag:stop:2026-W52",
        message_id=50,
        pressed_at=NOW,
        update_id=5,
        sender_id=CHAT,
        sender_is_bot=None,
        chat_type=None,
        callback_id="cb-5",
    )
    assert isinstance(hollow, ButtonPress)
    assert (hollow.data, hollow.message_id, hollow.sender_is_bot, hollow.chat_type) == ("ag:", None, False, "private")
    assert isinstance(card, ExtraCommand)
    assert (card.name, card.args, card.update_id, card.sender_id) == ("card", ("reject", "c-1"), 6, 9)
    assert (card.sender_is_bot, card.chat_type) == (True, "group")
    # 스스로 답하지 않는다.
    assert fake.calls("answerCallbackQuery") == []


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"button_prefixes": ("a",)}, ValueError),
        ({"button_prefixes": ("r",)}, ValueError),
        ({"button_prefixes": ("ag:",)}, ValueError),
        ({"button_prefixes": ("ag", "ag")}, ValueError),
        ({"button_prefixes": "ag"}, TypeError),
        ({"button_prefixes": (1,)}, TypeError),
        ({"extra_commands": "agents"}, TypeError),
        ({"extra_commands": ("/agents",)}, ValueError),
        *[
            ({"extra_commands": (name,)}, ValueError)
            for name in (
                "halt", "resume", "status", "auto", "fills", "paper_fills", "paper_portfolio", "live_portfolio", "help", "start"
            )
        ],
    ],
)
def test_extras_cannot_take_approval_or_built_in_names(
    make_bot: Callable[..., TelegramBot], overrides: dict[str, object], error: type
) -> None:
    """승인의 앞말과 긴급 정지 등 이미 있는 명령은 이 길로 받을 수 없다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    with pytest.raises(error):
        make_bot(**overrides)


def test_answer_press_never_holds_up_approval_or_the_next_poll(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, sleeps: list[float]
) -> None:
    """승인을 정하기 전에는 답하지 못하고, poll 하나에 한 번만 보내며, 429에 기다리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = _agents_bot(make_bot, fake)
    bot.send_confirmation("day-1", "주문", expires_at=NOW + timedelta(hours=1))
    fake.responses["getUpdates"] = [_ok([_button_update(5, "ag:stop:w"), _button_update(6, "a:day-1")])]
    answer, press = bot.poll(save_offset=False, defer_answers=True)
    assert isinstance(answer, ConfirmationAnswer) and isinstance(press, ButtonPress)
    with pytest.raises(RuntimeError):
        bot.answer_press(press, "멈춤")
    assert fake.calls("answerCallbackQuery") == []
    bot.resolve(answer, AnswerOutcome.APPROVED)
    bot.save_offset()
    assert [bot.answer_press(press, "가" * 300) for _ in range(3)] == [True, False, False]
    sent = [call for call in fake.calls("answerCallbackQuery") if call["callback_query_id"] == "cb-5"]
    assert len(sent) == 1 and len(sent[0]["text"]) == 200

    sleeps.clear()
    fake.responses["getUpdates"] = [_ok([_button_update(7, "ag:stop:w")])]
    (press,) = bot.poll()
    assert isinstance(press, ButtonPress)
    before = len(fake.requests)
    fake.responses["answerCallbackQuery"] = [_fail(429, "slow", parameters={"retry_after": 30}), _ok(True)]
    assert [bot.answer_press(press, "멈춤") for _ in range(3)] == [False, False, False]
    assert len(fake.requests) == before + 1 and 30 not in sleeps


def test_slow_but_successful_answers_delay_the_next_poll_once(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    """느리게 성공하는 답이 여럿이어도 다음 받기는 호출 간격과 답 하나의 한도(3.9초)까지만 늦는다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    _started(make_bot, fake)
    now = [100.0]
    limits: list[float | None] = []

    def slow(request: HttpRequest) -> HttpResponse:
        now[0] += 2.9 if request.url.endswith("answerCallbackQuery") else 0.0
        return fake(request)

    bot = make_bot(
        button_prefixes=("ag",),
        http=slow,
        monotonic=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    original = TelegramBot._send_within

    def spy(self: TelegramBot, request: HttpRequest, method: str, seconds: float) -> HttpResponse:
        limits.append(seconds)
        return original(self, request, method, seconds)

    monkeypatch.setattr(TelegramBot, "_send_within", spy)
    presses = [_button_update(update_id, "ag:stop:w") for update_id in range(5, 10)]
    fake.responses["getUpdates"] = [_ok(presses), _ok([_text_update(10, "/halt")])]
    events = bot.poll()
    received = now[0]
    assert [bot.answer_press(event, "멈춤") for event in events if isinstance(event, ButtonPress)] == [
        True,
        *[False] * 4,
    ]
    (halt,) = bot.poll()
    assert isinstance(halt, Command) and halt.name is CommandName.HALT
    assert now[0] - received <= 3.9 + 1e-9 and limits == [2.9]


def test_caught_up_says_whether_more_updates_may_wait(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """한 번에 받는 최대(100개)가 다 왔으면 밀린 것이 더 있을 수 있다. 받기 전과 실패는 거짓이다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    assert make_bot().caught_up is False
    bot = _started(make_bot, fake)
    assert bot.caught_up is True
    full = [_text_update(update_id, "글") for update_id in range(5, 105)]
    fake.responses["getUpdates"] = [_ok(full), _ok(full[:99]), _fail(500, "x")]
    bot.poll()
    assert bot.caught_up is False
    bot.poll()
    assert bot.caught_up is True
    with pytest.raises(TelegramError):
        bot.poll()
    assert bot.caught_up is False


def test_answer_press_gives_up_on_a_stalled_telegram(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    """답이 멈춰도 정한 시간 안에 거짓으로 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    monkeypatch.setattr("roboframework.notify.telegram._PRESS_ANSWER_SECONDS", 0.05)
    release = threading.Event()

    def stalled(request: HttpRequest) -> HttpResponse:
        if request.url.endswith("answerCallbackQuery"):
            release.wait(10)
        return fake(request)

    _started(make_bot, fake)
    bot = make_bot(button_prefixes=("ag",), http=stalled)
    fake.responses["getUpdates"] = [_ok([_button_update(5, "ag:stop:w")])]
    (press,) = bot.poll()
    assert isinstance(press, ButtonPress)
    started = time.monotonic()
    assert bot.answer_press(press, "멈춤") is False
    assert time.monotonic() - started < 5
    release.set()


def test_send_buttons_puts_the_keyboard_on_the_last_message(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """글은 이스케이프해 나눠 보내고 버튼은 마지막 글에만 단다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = make_bot(button_prefixes=("ag",))
    sent = bot.send_buttons("가" * 4096 + "\n끝.", [[("모두 멈춤", "ag:stop:w")], [("거절", "ag:reject:w:c-1")]])
    first, last = fake.calls("sendMessage")
    assert len(sent) == 2 and "reply_markup" not in first
    assert last["text"] == "\n끝\\."
    assert last["reply_markup"] == {
        "inline_keyboard": [
            [{"text": "모두 멈춤", "callback_data": "ag:stop:w"}],
            [{"text": "거절", "callback_data": "ag:reject:w:c-1"}],
        ]
    }


def test_send_buttons_plain_is_one_message_without_formatting_or_preview(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram
) -> None:
    """plain은 서식 없이 한 통이고 길면 보내기 전에 거절한다. 미리 보기 끄기는 따로 고른다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = make_bot(button_prefixes=("ag",))
    buttons = [[("모두 멈춤", "ag:stop:w")]]
    keyboard = {"inline_keyboard": [[{"text": "모두 멈춤", "callback_data": "ag:stop:w"}]]}
    bot.send_buttons("요약 (1.5%)\n끝.", buttons, plain=True, link_preview=False)
    assert fake.calls("sendMessage") == [
        {
            "chat_id": CHAT,
            "text": "요약 (1.5%)\n끝.",
            "reply_markup": keyboard,
            "link_preview_options": {"is_disabled": True},
        }
    ]
    for text in ("가" * 4097, "  "):
        with pytest.raises(ValueError):
            bot.send_buttons(text, buttons, plain=True)
    assert len(fake.requests) == 1


@pytest.mark.parametrize(
    "buttons",
    [
        [],
        [[]],
        [[("승인", "a:day-1")]],
        [[("x", "ag:")]],
        [[("x", "ag")]],
        [[("x", "zz:1")]],
        [[(" ", "ag:1")]],
        [[("x", "ag:" + "1" * 62)]],
    ],
)
def test_send_buttons_refuses_approval_and_bad_buttons(
    make_bot: Callable[..., TelegramBot], fake: FakeTelegram, buttons: list[list[tuple[str, str]]]
) -> None:
    """승인 버튼, 켜지 않은 앞말, 빈 버튼, 64바이트를 넘는 data는 보내기 전에 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#83-받기
    """
    bot = make_bot(button_prefixes=("ag",))
    with pytest.raises(ValueError):
        bot.send_buttons("글", buttons)
    with pytest.raises(ValueError):
        make_bot().send_buttons("글", [[("x", "ag:1")]])
    assert fake.requests == []
