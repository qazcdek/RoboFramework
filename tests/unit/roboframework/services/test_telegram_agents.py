"""봇의 에이전트 창구의 단위 테스트. 텔레그램은 가짜(가짜 연결, 가짜 HTTP)이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#1475-시험
"""

import json
import logging
import os
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.agents.paths import AgentPaths, prepare_folders
from roboframework.marketdata import FailureKind
from roboframework.marketdata.http import HttpResponse
from roboframework.notify.telegram import (
    Command,
    CommandName,
    ConfirmationAnswer,
    Decision,
    TelegramBot,
    TelegramMaybeSent,
    TelegramNotSent,
)
from roboframework.services import telegram_agents
from roboframework.services.cli import EXIT_BAD_SETTINGS, _agents_desk, _run_telegram
from roboframework.services.commands import CommandResult
from roboframework.services.telegram_agents import (
    ACTION_TIMEOUT,
    AGENTS_DIR_ENV,
    AGENTS_ENV,
    BUSY_TEXT,
    CHILD_ENV,
    FIRST_WAIT,
    LATE_RESUME_TEXT,
    MAX_BYTES,
    QUEUE_LIMIT,
    WEEKLY_RETRY,
    WEEKLY_TIMEOUT,
    AgentButton,
    AgentCommand,
    AgentsDesk,
    ChildRunner,
    agents_dir,
    in_quiet_hours,
    post,
)
from roboframework.services.telegram_agents_bot import (
    BUTTON_PREFIXES,
    EXTRA_COMMANDS,
    PRESS_NOTICE,
    REFUSED_NOTICE,
    AgentsReceiver,
)
from roboframework.services.telegram_feedback import FeedbackDesk
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.services.telegram_service import HELP_TEXT, BotLoop

# 월요일 12:00 KST(조용한 아침 밖).
NOON = datetime(2027, 1, 4, 3, 0, tzinfo=UTC)
WEEK = "2026-W53"
CARD = "c-0123456789abcdef"
OURS = 1001
# 켠 봇이 연결에 주는 것(cli와 같음).
ON = {"button_prefixes": BUTTON_PREFIXES, "extra_commands": EXTRA_COMMANDS}


class FakeBot:
    """보낸 것을 적고 정해 둔 사건과 오류를 주는 가짜 연결.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.buttons: list[tuple[str, list[list[tuple[str, str]]]]] = []
        self.options: list[tuple[bool, float | None]] = []
        self.events: list[object] = []
        self.send_error: Exception | None = None
        self.now = 0.0
        self.chat_id = OURS
        self.caught_up = True

    def monotonic(self) -> float:
        return self.now

    def send_text(self, text: str, *, quick: bool = False, timeout_seconds: float | None = None) -> object:
        self.options.append((quick, timeout_seconds))
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(text)
        return ()

    def send_buttons(self, text: str, rows, *, plain: bool = False, link_preview: bool = True, quick: bool = False,
                     timeout_seconds: float | None = None) -> object:
        assert rows and plain and not link_preview  # 진짜 연결은 버튼이 없으면 받지 않는다
        self.options.append((quick, timeout_seconds))
        if self.send_error is not None:
            raise self.send_error
        self.buttons.append((text, [list(row) for row in rows]))
        return None

    def poll(self, timeout: int = 25, *, quick: bool = False, send_timeout_seconds: float | None = None) -> tuple:
        events, self.events = tuple(self.events), []
        return events


class FakeChild:
    """부른 인자를 적고 정해 둔 답을 주는 가짜 자식 프로세스.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], float]] = []
        self.answer: tuple[int | None, str] = (0, json.dumps({"ok": True, "reply": "모든 에이전트를 멈췄습니다."}))
        self.weekly: tuple[int | None, str] = (0, json.dumps({"ok": True, "week": WEEK, "result": "already_sent"}))

    def __call__(self, args: Sequence[str], timeout: float) -> tuple[int | None, str]:
        if args[0] == "failures":  # 실패 알림의 시험은 test_agent_failures에 있다
            return 0, json.dumps({"ok": True, "failures": [], "until": None})
        self.calls.append((tuple(args), timeout))
        return self.weekly if args[0] == "weekly" else self.answer


class FakeCommands:
    """부른 명령을 적고 성공을 주는 가짜.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        self.calls.append((module, tuple(args)))
        return CommandResult(0, "ok\n", "")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """시험의 시계 하나. 창구의 파일 이름의 시각도 이것을 따른다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    now = [NOON]
    fake = SimpleNamespace(time_ns=lambda: int(now[0].timestamp() * 10**9), monotonic=time.monotonic)
    monkeypatch.setattr(telegram_agents, "time", fake)
    return now


def _desk(tmp_path: Path, clock: list[datetime]) -> tuple[AgentsDesk, FakeBot, FakeChild]:
    bot, child = FakeBot(), FakeChild()
    desk = AgentsDesk(tmp_path, child, threading.Event(), clock=lambda: clock[0], monotonic=bot.monotonic)
    return desk, bot, child


def _weekly(week: str = WEEK, *, data: str | None = None) -> dict:
    return {
        "kind": "weekly",
        "id": f"agents-weekly-{week}",
        "text": "에이전트 주간 요약 2026-12-28~2027-01-03\n카드 1: 「*굵게* [링크](http://x)」",
        "buttons": [
            [{"text": "모두 멈춤", "data": data or f"ag:stop:{week}"}],
            [{"text": "카드 1 거절", "data": f"ag:reject:{week}:{CARD}"}],
        ],
    }


def _names(folder: Path) -> list[str]:
    return sorted(os.listdir(folder)) if folder.is_dir() else []


def test_off_by_default_and_without_the_folder(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """켜는 값이 없거나 `off`면 꺼져 있고 로그도 없다. `on`이어도 폴더가 없거나 값이 틀리면 꺼지고 예외는 없다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    agents = tmp_path / "agents"
    stop = threading.Event()
    with caplog.at_level(logging.DEBUG):
        assert agents_dir({}) is None
        assert agents_dir({AGENTS_ENV: "off", AGENTS_DIR_ENV: str(tmp_path)}) is None
        assert _agents_desk(tmp_path, {}, stop) is None
        assert _agents_desk(tmp_path, {AGENTS_ENV: " ", AGENTS_DIR_ENV: str(tmp_path)}, stop) is None
        assert _agents_desk(tmp_path, {AGENTS_ENV: "off", AGENTS_DIR_ENV: str(tmp_path)}, stop) is None
    assert caplog.records == []

    assert agents_dir({AGENTS_ENV: "on"}) is None
    assert agents_dir({AGENTS_ENV: "on", AGENTS_DIR_ENV: str(agents)}) is None  # 없는 폴더
    assert agents_dir({AGENTS_ENV: "on", AGENTS_DIR_ENV: "relative"}) is None
    assert agents_dir({AGENTS_ENV: "yes", AGENTS_DIR_ENV: str(tmp_path)}) is None
    assert _agents_desk(tmp_path, {AGENTS_ENV: "on", AGENTS_DIR_ENV: str(agents)}, stop) is None
    agents.mkdir()
    link = tmp_path / "link"
    link.symlink_to(agents)
    assert agents_dir({AGENTS_ENV: "on", AGENTS_DIR_ENV: str(link)}) is None
    assert agents_dir({AGENTS_ENV: "ON", AGENTS_DIR_ENV: str(agents)}) == agents
    assert isinstance(_agents_desk(tmp_path, {AGENTS_ENV: "on", AGENTS_DIR_ENV: str(agents)}, stop), AgentsDesk)


def test_off_loop_ignores_agent_events_and_keeps_its_help(tmp_path: Path) -> None:
    """창구를 끈 고리는 창구의 사건에 아무것도 하지 않고 도움말도 앞과 같다. `agents/` 폴더를 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    bot, folder, commands = FakeBot(), TelegramFolder(tmp_path), FakeCommands()
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOON, monotonic=bot.monotonic)
    bot.events = [
        AgentButton(data=f"ag:stop:{WEEK}", update_id=1),
        AgentCommand(name="agents", args=("stop",), update_id=2),
        Command(name=CommandName.UNKNOWN, args=("stop",), message_id=3, sent_at=NOON),
    ]

    assert loop.step() == 0.0
    loop.agents_round()

    assert bot.sent == [HELP_TEXT] and bot.buttons == [] and commands.calls == []
    assert not (tmp_path / "agents").exists()


def test_plain_connection_does_not_hear_agent_buttons_and_commands(tmp_path: Path) -> None:
    """창구를 끈 봇이 쓰는 원래 연결은 `ag:` 버튼에 사건도 알림도 내지 않고 `/agents`는 모르는 명령이다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    calls, http = _http([[], [_press(1, f"ag:stop:{WEEK}"), _text(2, "/agents stop")]])
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=tmp_path / "state.json",
                      call_interval=timedelta(0), http=http, clock=lambda: NOON)
    bot.poll(0)

    events = bot.poll(0)

    assert [type(event) for event in events] == [Command] and events[0].name is CommandName.UNKNOWN
    assert [method for method, _ in calls] == ["getUpdates", "getUpdates"]


def test_button_and_command_go_to_the_child_and_the_reply_is_sent_once(tmp_path: Path, clock: list[datetime]) -> None:
    """버튼과 명령은 자식에 넘기고 그 답을 창구의 보낼 함에 둔 뒤 꾸밈 없는 글로 한 번 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    desk, bot, child = _desk(tmp_path, clock)

    assert desk.take(AgentButton(data=f"ag:reject:{WEEK}:{CARD}", update_id=1))
    assert desk.take(AgentCommand(name="card", args=("reject", CARD), update_id=2))
    assert desk.take(AgentCommand(name="card", args=("reject", CARD), update_id=2))  # 다시 온 업데이트
    assert not desk.take(Command(name=CommandName.HALT, args=(), message_id=1, sent_at=NOON))
    assert desk._jobs.qsize() == 2
    while not desk._jobs.empty():
        desk.work_once(desk._jobs.get_nowait())

    assert [call[0] for call in child.calls if call[0][0] != "weekly"] == [
        ("button", "--data", f"ag:reject:{WEEK}:{CARD}"),
        ("command", "--name", "card", "--", "reject", CARD),
    ]
    assert all(timeout == ACTION_TIMEOUT for call, timeout in child.calls if call[0] != "weekly")
    assert desk.send_one(bot) is None and desk.send_one(bot) is None and desk.send_one(bot) is None
    assert bot.sent == ["모든 에이전트를 멈췄습니다."] * 2
    assert bot.options == [(True, 5.0)] * 2
    assert _names(tmp_path / "agents" / "outbox") == []


def test_wrong_shapes_are_left_to_the_engine_and_a_full_queue_says_so(tmp_path: Path, clock: list[datetime]) -> None:
    """모양이 틀린 버튼과 인자는 엔진이 모르는 버튼과 쓰는 법으로 답하게 넘긴다. 줄이 차면 받지 않았다고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    desk, bot, _ = _desk(tmp_path, clock)

    desk.take(AgentButton(data="ag:stop:2027-W01; rm -rf /", update_id=1))
    desk.take(AgentCommand(name="card", args=("reject", "../../etc/passwd"), update_id=2))
    desk.take(AgentCommand(name="agents", args=("a",) * 5, update_id=3))

    assert [desk._jobs.get_nowait() for _ in range(3)] == [
        ("button", "--data", "ag:unknown"),
        ("command", "--name", "card", "--"),
        ("command", "--name", "agents", "--"),
    ]
    for number in range(QUEUE_LIMIT + 1):
        desk.take(AgentCommand(name="agents", args=("stop",), update_id=10 + number))
    assert desk._jobs.qsize() == QUEUE_LIMIT
    desk.send_one(bot)
    assert bot.sent == [BUSY_TEXT]


def test_failed_and_slow_child_gets_a_fixed_reply(tmp_path: Path, clock: list[datetime]) -> None:
    """자식이 시간 안에 끝나지 않거나 실패하거나 답이 틀리면 정해 둔 글로 답하고 창구는 이어 돈다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    desk, bot, child = _desk(tmp_path, clock)
    job = ("command", "--name", "agents", "--", "stop")

    for child.answer in [(None, ""), (1, json.dumps({"ok": False, "error": "AgentRefused"})), (0, "not json"),
                         (0, json.dumps({"ok": True, "reply": 7}))]:
        desk.work_once(job)
        desk.send_one(bot)

    def broken(args: Sequence[str], timeout: float) -> tuple[int | None, str]:
        raise OSError("no python")

    desk._run_child = broken
    desk.work_once(job)
    desk.send_one(bot)

    assert len(bot.sent) == 5 and all(text.startswith("[에이전트] 처리하지 못했습니다(") for text in bot.sent)
    assert "시간 안에 끝나지 않음" in bot.sent[0] and "종료 코드 1" in bot.sent[1]


def test_weekly_summary_is_made_once_a_week_outside_the_morning(tmp_path: Path, clock: list[datetime]) -> None:
    """주간 요약은 월요일 06:00(KST)부터, 아침 07:00~09:10 밖에서 주마다 한 번 만든다. 실패하면 30분 뒤에 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, child = _desk(tmp_path, clock)

    def weekly_calls() -> int:
        return sum(1 for call, _ in child.calls if call[0] == "weekly")

    for early in (datetime(2027, 1, 3, 20, 59, tzinfo=UTC),  # 월 05:59 KST
                  datetime(2027, 1, 3, 22, 0, tzinfo=UTC),  # 월 07:00 KST
                  datetime(2027, 1, 4, 0, 9, tzinfo=UTC)):  # 월 09:09 KST
        clock[0] = early
        desk.work_once()
    assert weekly_calls() == 0

    clock[0] = datetime(2027, 1, 3, 21, 0, tzinfo=UTC)  # 월 06:00 KST
    child.weekly = (1, json.dumps({"ok": False, "error": "AgentFileError"}))
    desk.work_once()
    desk.work_once()
    assert weekly_calls() == 1 and child.calls[-1] == (("weekly",), WEEKLY_TIMEOUT)

    bot.now += WEEKLY_RETRY
    child.weekly = (None, "")
    desk.work_once()  # 같은 주의 두 번째 실패는 알리지 않는다
    assert desk.send_one(bot) is None and desk.send_one(bot) is None
    assert len(bot.sent) == 1 and "만들지 못했습니다(까닭: 오류 AgentFileError)" in bot.sent[0]
    assert "/agents stop" in bot.sent[0]  # 멈춤 버튼이 든 요약이 없는 주에도 멈추는 길을 알린다
    restarted, bot2, child2 = _desk(tmp_path, clock)
    child2.weekly = (None, "")
    restarted.work_once()  # 다시 켜도 그 주에는 다시 알리지 않는다
    assert restarted.send_one(bot2) is None and bot2.sent == []

    bot.now += WEEKLY_RETRY
    child.weekly = (0, json.dumps({"ok": True, "week": WEEK, "result": "sent"}))
    desk.work_once()
    clock[0] = datetime(2027, 1, 10, 14, 0, tzinfo=UTC)  # 같은 주의 일요일 23:00 KST
    desk.work_once()
    assert weekly_calls() == 3

    clock[0] = datetime(2027, 1, 11, 3, 0, tzinfo=UTC)  # 다음 월요일 12:00 KST
    desk.work_once()
    assert weekly_calls() == 4
    assert in_quiet_hours(datetime(2027, 1, 5, 8, 0)) and not in_quiet_hours(datetime(2027, 1, 5, 9, 10))


def test_same_weekly_id_is_sent_once_across_restarts_and_crashes(
    tmp_path: Path, clock: list[datetime], caplog: pytest.LogCaptureFixture
) -> None:
    """같은 id의 주간 요약은 한 번만 보낸다: 겹친 파일, 다시 켠 봇, 표시를 쓰고 보내기 전에 죽은 것 모두.

    보낸 것이 분명하면 조용히 지우고, 표시가 `sending`이면 `agents/failed/`로 옮기고 오류 로그를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, _ = _desk(tmp_path, clock)
    folder = tmp_path / "agents"
    post(folder, _weekly())
    post(folder, _weekly())

    assert desk.send_one(bot) is None and desk.send_one(bot) is None

    text, rows = bot.buttons[0]
    assert len(bot.buttons) == 1 and bot.sent == []
    assert text == _weekly()["text"]  # 꾸밈 글자를 바꾸지 않고 그대로
    assert rows == [[("모두 멈춤", f"ag:stop:{WEEK}")], [("카드 1 거절", f"ag:reject:{WEEK}:{CARD}")]]
    mark = json.loads((folder / "sent" / f"agents-weekly-{WEEK}.json").read_text(encoding="utf-8"))
    assert mark["step"] == "sent" and _names(folder / "outbox") == []

    restarted, bot2, _ = _desk(tmp_path, clock)  # 다시 켠 봇에 엔진이 같은 id를 다시 넘김
    post(folder, _weekly())
    assert restarted.send_one(bot2) is None and bot2.buttons == [] and _names(folder / "outbox") == []
    assert _names(folder / "failed") == [] and not [r for r in caplog.records if r.levelno >= logging.ERROR]

    # 표시를 쓰고 보내기 전에 죽었다: 다음 봇은 그 id를 보내지 않는다.
    (folder / "sent" / "agents-weekly-2027-W01.json").write_text('{"step": "sending"}', encoding="utf-8")
    post(folder, _weekly("2027-W01"))
    assert restarted.send_one(bot2) is None and bot2.buttons == [] and _names(folder / "outbox") == []
    assert len(_names(folder / "failed")) == 1
    assert [r for r in caplog.records if r.levelno >= logging.ERROR and "stopped while sending" in r.getMessage()]


def test_weekly_not_received_is_tried_again_and_maybe_sent_is_not(tmp_path: Path, clock: list[datetime]) -> None:
    """텔레그램이 받지 않은 것(429)은 표시를 지우고 기다렸다 다시 보낸다. 닿았는지 모르는 실패는 다시 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, _ = _desk(tmp_path, clock)
    folder = tmp_path / "agents"
    post(folder, _weekly())
    bot.send_error = TelegramNotSent("sendMessage failed", kind=FailureKind.RATE_LIMIT, code=429, retry_after=3)

    assert desk.send_one(bot) is bot.send_error
    assert not (folder / "sent" / f"agents-weekly-{WEEK}.json").exists() and len(_names(folder / "outbox")) == 1
    bot.send_error = None
    assert desk.send_one(bot) is None and bot.buttons == []  # 기다리는 동안은 보내지 않는다
    bot.now += FIRST_WAIT
    assert desk.send_one(bot) is None and len(bot.buttons) == 1

    post(folder, _weekly("2027-W01"))
    bot.send_error = TelegramMaybeSent("sendMessage failed: timed out", kind=FailureKind.TRANSIENT)
    assert desk.send_one(bot) is bot.send_error
    bot.send_error = None
    post(folder, _weekly("2027-W01"))
    assert desk.send_one(bot) is None and len(bot.buttons) == 1
    assert len(_names(folder / "failed")) == 2 and _names(folder / "outbox") == []

    post(folder, _weekly("2027-W02"))
    bot.send_error = TelegramNotSent("sendMessage failed: bad button", kind=FailureKind.UNKNOWN, code=400)
    assert desk.send_one(bot) is bot.send_error
    assert len(_names(folder / "failed")) == 3 and _names(folder / "outbox") == []


@pytest.mark.parametrize("change", [
    {"id": "req-1"},
    {"id": "agents-weekly-../x"},
    {"text": " "},
    {"text": 3},
    {"buttons": [[{"text": "승인", "data": "a:20270104-1"}]]},
    {"buttons": [[{"text": "승인", "data": f"ag:stop:{WEEK}\n"}]]},
    {"buttons": [[{"text": "x" * 41, "data": f"ag:stop:{WEEK}"}]]},
    {"buttons": [[]]},
    {"buttons": "ag:stop"},
    {"buttons": [[{"text": "멈춤", "data": f"ag:stop:{WEEK}"}]] * 9},
    {"kind": "confirmation"},
])
def test_malformed_weekly_files_are_not_sent(tmp_path: Path, clock: list[datetime], change: dict) -> None:
    """모양이 틀린 파일은 보내지 않고 `agents/failed/`로 옮긴다. 승인 버튼의 `data`(`a:…`)를 단 글은 보낼 수 없다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, _ = _desk(tmp_path, clock)
    folder = tmp_path / "agents"
    post(folder, {**_weekly(), **change})
    (folder / "outbox" / "00000000000000000001-1-000001.json").write_text("{not json", encoding="utf-8")

    assert desk.send_one(bot) is None

    assert bot.buttons == [] and bot.sent == []
    assert _names(folder / "outbox") == [] and len(_names(folder / "failed")) == 2
    assert not (folder / "sent").exists()


def test_weekly_waits_through_the_morning_and_old_files_are_dropped(tmp_path: Path, clock: list[datetime]) -> None:
    """아침 07:00~09:10(KST)에는 주간 요약을 보내지 않고 답은 보낸다. 오래 남은 것은 보내지 않고 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, _ = _desk(tmp_path, clock)
    folder = tmp_path / "agents"
    clock[0] = datetime(2027, 1, 4, 23, 30, tzinfo=UTC)  # 화 08:30 KST
    post(folder, _weekly())
    post(folder, {"kind": "reply", "text": "이미 멈춰 있습니다."})

    assert desk.send_one(bot) is None and desk.send_one(bot) is None
    assert bot.sent == ["이미 멈춰 있습니다."] and bot.buttons == []

    clock[0] = datetime(2027, 1, 5, 0, 10, tzinfo=UTC)  # 화 09:10 KST
    assert desk.send_one(bot) is None and len(bot.buttons) == 1

    post(folder, _weekly("2027-W01"))
    post(folder, {"kind": "reply", "text": "늦은 답"})
    clock[0] += timedelta(days=3, minutes=1)
    assert desk.send_one(bot) is None
    assert len(bot.buttons) == 1 and bot.sent == ["이미 멈춰 있습니다."] and len(_names(folder / "failed")) == 2


def test_long_text_is_cut(tmp_path: Path, clock: list[datetime]) -> None:
    """한도보다 긴 글은 잘라 한 통으로 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    desk, bot, _ = _desk(tmp_path, clock)
    post(tmp_path / "agents", {"kind": "reply", "text": "가" * 5000})

    desk.send_one(bot)

    assert len(bot.sent[0]) == 3500 and bot.sent[0].endswith("…")


def _loop(tmp_path: Path, clock: list[datetime]) -> tuple[BotLoop, AgentsDesk, FakeBot, FakeChild, FakeCommands]:
    desk, bot, child = _desk(tmp_path, clock)
    commands = FakeCommands()
    loop = BotLoop(bot, TelegramFolder(tmp_path), commands, threading.Event(), clock=lambda: clock[0],
                   monotonic=bot.monotonic, agents=desk)
    return loop, desk, bot, child, commands


def test_halt_in_the_same_batch_runs_without_waiting_for_the_child(tmp_path: Path, clock: list[datetime]) -> None:
    """창구의 사건은 줄에 넣기만 한다: 자식이 멈춰 있어도 같은 묶음의 `/halt`와 버튼 응답은 바로 다뤄진다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    loop, desk, bot, child, commands = _loop(tmp_path, clock)
    release, started = threading.Event(), threading.Event()

    def stuck(args: Sequence[str], timeout: float) -> tuple[int | None, str]:
        started.set()
        release.wait(30)
        return 0, json.dumps({"ok": True, "reply": "늦은 답"})

    desk._run_child = stuck
    desk._stop = threading.Event()
    thread = threading.Thread(target=desk._work, daemon=True)
    thread.start()
    bot.events = [
        AgentCommand(name="agents", args=("stop",), update_id=1),
        AgentButton(data=f"ag:stop:{WEEK}", update_id=2),
        Command(name=CommandName.HALT, args=("급함",), message_id=3, sent_at=NOON),
        ConfirmationAnswer(request_id="20270104-1", decision=Decision.APPROVED, expired=False, answered_at=NOON),
    ]

    began = time.monotonic()
    assert loop.step() == 0.0
    loop.agents_round()
    took = time.monotonic() - began

    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: 급함"))]
    assert bot.sent == ["[긴급 정지]\nok"]
    answer = TelegramFolder(tmp_path).read_answer("20270104-1")
    assert answer is not None and answer.decision == "approved"
    assert started.wait(5) and took < 2.0
    desk._stop.set()
    release.set()
    thread.join(5)


def test_agents_round_sends_only_when_the_trading_outbox_is_clear(tmp_path: Path, clock: list[datetime]) -> None:
    """창구의 글은 매매의 보낼 함이 비고 받기와 보내기가 멀쩡할 때만, 한 번에 하나 보낸다. 매매의 보낼 함에 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    loop, desk, bot, _, _ = _loop(tmp_path, clock)
    folder = TelegramFolder(tmp_path)
    post(tmp_path / "agents", {"kind": "reply", "text": "답 하나"})
    post(tmp_path / "agents", {"kind": "reply", "text": "답 둘"})
    assert _names(tmp_path / "outbox") == []

    waiting = folder.post_text("매매 알림")
    loop.agents_round()
    assert bot.sent == []  # 매매의 보낼 함에 남은 것이 있다
    waiting.unlink()

    loop._receiving_down = True
    loop.agents_round()
    loop._receiving_down = False
    loop._send_after = bot.now + 10
    loop.agents_round()
    assert bot.sent == []
    loop._send_after = None

    loop.agents_round()
    assert bot.sent == ["답 하나"]
    loop.agents_round()
    assert bot.sent == ["답 하나", "답 둘"]


def test_desk_failures_do_not_stop_the_loop_and_429_holds_all_sending(tmp_path: Path, clock: list[datetime]) -> None:
    """창구가 예외를 내도 고리는 이어 돌고, 텔레그램이 받지 않은 429는 모든 보내기의 멈춤으로 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    loop, desk, bot, _, commands = _loop(tmp_path, clock)
    post(tmp_path / "agents", {"kind": "reply", "text": "답"})
    bot.send_error = TelegramNotSent("sendMessage failed", kind=FailureKind.RATE_LIMIT, code=429, retry_after=7)

    loop.agents_round()

    assert loop._sending_blocked() and loop._hold_is_rate_limit
    bot.send_error = None
    bot.now += 7

    def broken(bot: object) -> None:
        raise RuntimeError("desk is broken")

    desk.send_one = broken  # type: ignore[method-assign]
    loop.agents_round()
    bot.events = [Command(name=CommandName.HALT, args=(), message_id=1, sent_at=NOON)]
    assert loop.step() == 0.0
    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: no reason"))]


def test_help_lists_agent_commands_only_when_on(tmp_path: Path, clock: list[datetime]) -> None:
    """창구를 켠 봇의 도움말에는 에이전트 명령이 덧붙는다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    loop, _, _, _, _ = _loop(tmp_path, clock)

    text = loop.answer_command("help", ())

    assert text.startswith(HELP_TEXT) and "/agents stop" in text and "/card reject" in text


def _text(update_id: int, text: str, *, chat: int = OURS, kind: str = "private", sender: int = OURS) -> dict:
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": 1798934400, "chat": {"id": chat, "type": kind},
        "from": {"id": sender, "is_bot": False}, "text": text}}


def _press(update_id: int, data: str, *, chat: int = OURS, kind: str = "private", sender: int = OURS) -> dict:
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "data": data, "from": {"id": sender, "is_bot": False},
        "message": {"message_id": 5, "date": 0, "chat": {"id": chat, "type": kind}}}}


def _http(batches: list[list[dict]]):
    calls: list[tuple[str, dict]] = []

    def http(request):
        method = request.url.rsplit("/", 1)[1]
        payload = json.loads(request.body)
        calls.append((method, payload))
        if method == "getUpdates":
            result: object = batches.pop(0) if batches else []
        elif method == "sendMessage":
            result = {"message_id": 100 + len(calls), "chat": {"id": OURS}, "date": 0}
        else:
            result = True
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    return calls, http


def _connection(tmp_path: Path, http) -> TelegramBot:
    return TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=tmp_path / "state.json",
                       call_interval=timedelta(0), http=http, clock=lambda: NOON, max_rate_limit_retries=0, **ON)


def test_connection_hears_only_the_user_of_the_private_chat(tmp_path: Path) -> None:
    """`ag:` 버튼과 `/agents`, `/card`는 등록한 1:1 대화의 사용자 것만 사건이 된다. 그 밖은 원래 연결과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    calls, http = _http([[], [
        _text(1, "/agents stop"),
        _text(2, f"/card@robo_bot reject {CARD}"),
        _press(3, f"ag:stop:{WEEK}"),
        _text(4, "/agents stop", chat=2002, sender=2002),  # 다른 대화
        _press(5, f"ag:stop:{WEEK}", chat=2002, sender=2002),
        _text(6, "/agents resume", kind="group"),  # 등록한 대화가 1:1이 아님
        _press(7, f"ag:resume:{WEEK}", sender=3003),  # 다른 사람
        _text(8, "/halt 급함"),
        _text(9, "/agentsx stop"),
        _press(10, "ag:" + "x" * 70),
    ]])
    receiver = AgentsReceiver(_connection(tmp_path, http), clock=lambda: NOON)
    receiver.poll(0)

    events = receiver.poll(0, quick=True, send_timeout_seconds=3.0)

    sent_at = datetime.fromtimestamp(1798934400, UTC)
    assert events == (
        AgentCommand(name="agents", args=("stop",), update_id=1, sent_at=sent_at),
        AgentCommand(name="card", args=("reject", CARD), update_id=2, sent_at=sent_at),
        AgentButton(data=f"ag:stop:{WEEK}", update_id=3),
        Command(name=CommandName.UNKNOWN, args=("resume",), message_id=6,
                sent_at=datetime.fromtimestamp(1798934400, UTC), update_id=6),
        Command(name=CommandName.HALT, args=("급함",), message_id=8,
                sent_at=datetime.fromtimestamp(1798934400, UTC), update_id=8),
        Command(name=CommandName.UNKNOWN, args=("stop",), message_id=9,
                sent_at=datetime.fromtimestamp(1798934400, UTC), update_id=9),
    )
    # 받는 동안에는 알림을 띄우지 않는다. 부르면 마지막 것 하나만 띄운다.
    assert [method for method, _ in calls] == ["getUpdates", "getUpdates"]
    assert receiver.show_notice() and not receiver.show_notice()
    notices = [(payload["callback_query_id"], payload["text"]) for method, payload in calls
               if method == "answerCallbackQuery"]
    assert notices == [("cb10", REFUSED_NOTICE)]


@pytest.mark.parametrize("deferred", [False, True])
def test_connection_keeps_approvals_as_they_were(tmp_path: Path, deferred: bool) -> None:
    """승인 버튼은 원래 연결과 같은 사건과 상태가 된다(미루는 받기에서도). 같은 묶음의 `ag:` 버튼은 따로 온다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    batch = [_press(1, f"ag:stop:{WEEK}"), _press(2, "a:20270104-1")]
    results = []
    for on in (False, True):
        folder = tmp_path / str(on)
        folder.mkdir()
        calls, http = _http([[], list(batch)])
        bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=folder / "state.json",
                          call_interval=timedelta(0), http=http, clock=lambda: NOON, **(ON if on else {}))
        receiver = AgentsReceiver(bot, clock=lambda: NOON) if on else bot
        receiver.poll(0)
        bot.send_confirmation("20270104-1", "주문할까요", expires_at=NOON + timedelta(hours=1))
        options = {"save_offset": False, "defer_answers": True} if deferred else {}
        events = receiver.poll(0, quick=True, send_timeout_seconds=3.0, **options)
        answers = [event for event in events if isinstance(event, ConfirmationAnswer)]
        results.append((answers, [event for event in events if not isinstance(event, ConfirmationAnswer)],
                        json.loads((folder / "state.json").read_text(encoding="utf-8")),
                        [(method, payload) for method, payload in calls if method != "getUpdates"]))

    (plain_answers, plain_rest, plain_state, plain_calls), (answers, rest, state, calls) = results
    assert answers == plain_answers and len(answers) == 1 and answers[0].decision is Decision.APPROVED
    assert plain_rest == [] and rest == [AgentButton(data=f"ag:stop:{WEEK}", update_id=1)]
    assert state == plain_state
    assert calls == plain_calls


class SlowTelegram:
    """가짜 시계 위의 가짜 텔레그램: 호출 간격은 진짜 연결의 1초이고 버튼의 알림은 정한 만큼 늦게 답한다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """

    def __init__(self, batches: list[list[dict]], notice_seconds: float) -> None:
        self.now = 1000.0
        self.notice_seconds = notice_seconds
        self.calls, self._http = _http(batches)
        self.notice_times: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def clock(self) -> datetime:
        return NOON + timedelta(seconds=self.now - 1000.0)

    def http(self, request) -> HttpResponse:
        if request.url.endswith("/answerCallbackQuery"):
            self.notice_times.append(self.now)
            self.now += self.notice_seconds
        return self._http(request)


def _halt_run(folder: Path, on: bool, batch: list[dict], notice_seconds: float):
    """한 묶음을 끈 봇이나 켠 봇(진짜 연결, 간격 1초)으로 돌려 매매 쪽 일의 때와 호출을 준다."""
    folder.mkdir()
    telegram = SlowTelegram([[], batch], notice_seconds)
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=folder / "state.json",
                      http=telegram.http, clock=telegram.clock, monotonic=telegram.monotonic, sleep=telegram.sleep,
                      max_rate_limit_retries=0, **(ON if on else {}))
    halted: list[float] = []

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        halted.append(telegram.now)
        return CommandResult(0, "ok\n", "")

    desk = AgentsDesk(folder, FakeChild(), threading.Event(), clock=telegram.clock, monotonic=telegram.monotonic)
    loop = BotLoop(bot, TelegramFolder(folder), run, threading.Event(), clock=telegram.clock,
                   monotonic=telegram.monotonic, agents=desk if on else None)
    loop.step()
    bot.send_confirmation("20270104-1", "주문할까요", expires_at=NOON + timedelta(hours=1))
    telegram.now += 5
    assert loop.step() == 0.0
    step_ended = telegram.now
    loop.agents_round()
    answer = TelegramFolder(folder).read_answer("20270104-1")
    others = [(method, payload) for method, payload in telegram.calls
              if not str(payload.get("callback_query_id", "")).startswith("cb-ag")]
    return halted, step_ended, answer, others, telegram, desk


@pytest.mark.parametrize("notice_seconds", [0.0, 2.9])
def test_halt_and_approval_are_as_fast_as_with_the_desk_off(tmp_path: Path, notice_seconds: float) -> None:
    """`ag:stop` 10번과 승인 버튼, `/halt`가 한 묶음에 와도 정지와 승인의 때, 답, 호출이 끈 봇과 같다.

    버튼의 알림은 그 뒤에 하나만 띄운다. 호출 간격은 진짜 연결과 같은 1초다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    batch = []
    for number in range(1, 11):
        press = _press(number, f"ag:stop:{WEEK}")
        press["callback_query"]["id"] = f"cb-ag{number}"
        batch.append(press)
    batch += [_press(11, "a:20270104-1"), _text(12, "/halt 급함")]

    halted_off, ended_off, answer_off, calls_off, telegram_off, _ = _halt_run(
        tmp_path / "off", False, batch, notice_seconds)
    halted, ended, answer, calls, telegram, desk = _halt_run(tmp_path / "on", True, batch, notice_seconds)

    assert halted == halted_off and len(halted) == 1
    assert ended == ended_off and calls == calls_off
    assert answer == answer_off and answer is not None and answer.decision == "approved"
    # 끈 봇은 승인의 알림만, 켠 봇은 거기에 창구의 알림 하나를 맨 뒤에 더한다.
    assert len(telegram_off.notice_times) == 1 and len(telegram.notice_times) == 2
    assert telegram.notice_times[-1] >= ended and telegram.calls[-1][1]["callback_query_id"] == "cb-ag10"
    assert desk._jobs.qsize() == 10


def test_late_notice_is_dropped(tmp_path: Path) -> None:
    """받은 지 오래된 버튼의 알림은 띄우지 않고 버린다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    telegram = SlowTelegram([[], [_press(1, f"ag:stop:{WEEK}")]], 0.0)
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=tmp_path / "state.json",
                      http=telegram.http, clock=telegram.clock, monotonic=telegram.monotonic, sleep=telegram.sleep, **ON)
    receiver = AgentsReceiver(bot, clock=telegram.clock)
    receiver.poll(0)
    receiver.poll(0)
    telegram.now += 10.5

    assert not receiver.show_notice() and telegram.notice_times == []


def test_buttons_and_commands_keep_their_order(tmp_path: Path, clock: list[datetime]) -> None:
    """다시 돌림 버튼 뒤에 보낸 `/agents stop`은 뒤에 넘긴다(멈춘 것이 다시 돌지 않는다).

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    late = _text(3, "/agents resume")
    fresh = _text(4, "/agents resume")
    for update in (stop := _text(2, "/agents stop"), fresh):
        update["message"]["date"] = int(NOON.timestamp()) - 590
    late["message"]["date"] = int(NOON.timestamp()) - 601
    calls, http = _http([[], [_press(1, f"ag:resume:{WEEK}"), stop, late, fresh]])
    bot = _connection(tmp_path, http)
    desk = AgentsDesk(tmp_path, FakeChild(), threading.Event(), clock=lambda: NOON)
    loop = BotLoop(bot, TelegramFolder(tmp_path), FakeCommands(), threading.Event(), clock=lambda: NOON, agents=desk)
    loop.step()

    loop.step()

    assert [desk._jobs.get_nowait() for _ in range(desk._jobs.qsize())] == [
        ("button", "--data", f"ag:resume:{WEEK}"),
        ("command", "--name", "agents", "--", "stop"),
        ("command", "--name", "agents", "--", "resume"),  # 10분이 넘지 않은 것
    ]
    loop.agents_round()  # 알림
    loop.agents_round()  # 늦은 것의 답
    assert [payload["text"] for method, payload in calls if method == "answerCallbackQuery"] == [PRESS_NOTICE]
    assert desk._refusals == [] and sum(method == "sendMessage" for method, _ in calls) == 1


def test_resume_pressed_at_an_unknown_time_is_not_heard(tmp_path: Path, clock: list[datetime]) -> None:
    """봇이 켜진 뒤 첫 묶음과 10분 넘게 받지 못한 뒤의 묶음의 다시 돌림 버튼은 듣지 않는다. 멈춤은 듣는다.

    @doc: knowledge/semantic/design/Deploy.md#1472-받기
    """
    now = clock
    (tmp_path / "state.json").write_text(json.dumps({"version": 1, "offset": 1, "confirmations": {}}))
    full = [_press(number, "ag:unknown") for number in range(3, 103)]
    batches = [
        [_press(1, f"ag:resume:{WEEK}"), _press(2, f"ag:stop:{WEEK}")],  # 켜진 뒤 첫 묶음
        [_press(200, f"ag:resume:{WEEK}")],
        full,  # 10분 넘게 받지 못한 뒤: 100개를 꽉 채워 왔으니 밀린 것이 더 있다
        [_press(201, f"ag:resume:{WEEK}")],
        [_press(202, f"ag:resume:{WEEK}")],
    ]
    _, http = _http(batches)
    connection = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=tmp_path / "state.json",
                             call_interval=timedelta(0), http=http, clock=lambda: now[0], **ON)
    bot = AgentsReceiver(connection, clock=lambda: now[0])
    late = [[event.late for event in bot.poll(0)] for _ in range(2)]
    assert late == [[True, True], [False]]
    now[0] += timedelta(minutes=10, seconds=1)
    assert all(event.late for event in bot.poll(0))
    assert [event.late for event in bot.poll(0)] == [True]
    assert [event.late for event in bot.poll(0)] == [False]

    desk = AgentsDesk(tmp_path, FakeChild(), threading.Event(), clock=lambda: now[0])
    sender = FakeBot()
    desk.take(AgentButton(data=f"ag:resume:{WEEK}", update_id=1, late=True))
    desk.take(AgentButton(data=f"ag:stop:{WEEK}", update_id=2, late=True))
    assert desk._jobs.qsize() == 1 and desk._jobs.get_nowait()[-1] == f"ag:stop:{WEEK}"
    desk.send_one(sender)
    desk.send_one(sender)
    assert sender.sent == [LATE_RESUME_TEXT]


def test_desk_and_feedback_work_in_one_loop(tmp_path: Path) -> None:
    """글 받기(14.6)와 창구를 함께 켠 고리: `/halt`가 먼저이고, 승인과 글과 창구가 서로 막지 않는다.

    진짜 연결(미루는 받기)과 진짜 글 받기로 돌린다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    trading, folder = tmp_path / "trading", TelegramFolder(tmp_path / "telegram")
    for path in (trading, tmp_path / "telegram"):
        path.mkdir(mode=0o700)
    batch = [
        _press(1, f"ag:resume:{WEEK}"), _text(2, "/agents stop"), _press(3, "a:20270104-1"),
        _text(4, "오늘은 쉬자"), _text(5, "/halt 급함"),
    ]
    for update in batch:
        if "message" in update:
            update["message"]["date"] = int(NOON.timestamp())
    calls, http = _http([[], [], batch])
    bot = TelegramBot(token="123456:test-token-not-real", chat_id=OURS, state_path=folder.state_file,
                      call_interval=timedelta(0), http=http, clock=lambda: NOON, max_rate_limit_retries=0, **ON)
    bot.poll(0)
    feedback = FeedbackDesk(bot, folder, trading, chat_id=OURS, clock=lambda: NOON, monotonic=time.monotonic)
    feedback.start()
    bot.send_confirmation("20270104-1", "주문할까요", expires_at=NOON + timedelta(hours=1))
    commands, desk = FakeCommands(), AgentsDesk(folder.folder, FakeChild(), threading.Event(), clock=lambda: NOON)
    loop = BotLoop(bot, folder, commands, threading.Event(), clock=lambda: NOON, feedback=feedback, agents=desk)
    loop.step()  # 다 받은 때를 적는다
    before = len(calls)

    assert loop.step() == 0.0

    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: 급함"))]
    assert [desk._jobs.get_nowait() for _ in range(desk._jobs.qsize())] == [
        ("button", "--data", f"ag:resume:{WEEK}"), ("command", "--name", "agents", "--", "stop")]
    assert folder.read_answer("20270104-1") is not None and loop._unresolved == []
    assert json.loads(folder.state_file.read_text(encoding="utf-8"))["offset"] == 6  # 받기 위치까지 남겼다
    notices = [payload["callback_query_id"] for method, payload in calls[before:] if method == "answerCallbackQuery"]
    assert notices == ["cb3"]  # 고리 안에서는 승인의 알림만

    for item in folder.outbox():
        folder.remove(item)
    loop.agents_round()
    assert calls[-1][0] == "answerCallbackQuery" and calls[-1][1]["callback_query_id"] == "cb1"


def test_buttons_are_sent_as_plain_text(tmp_path: Path, clock: list[datetime]) -> None:
    """주간 요약은 `parse_mode` 없이 글 그대로 한 통으로 보내고, 꾸밈 글자를 바꾸지 않는다. 빈 글은 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    calls, http = _http([])
    bot = _connection(tmp_path, http)
    text = "요약 *굵게* _기울임_ [링크](http://x) `코드`"

    desk, _, _ = _desk(tmp_path, clock)
    rows = [[{"text": "모두 멈춤", "data": f"ag:stop:{WEEK}"}]]
    post(tmp_path / "agents", {**_weekly(), "text": text, "buttons": rows})

    assert desk.send_one(bot) is None

    assert calls == [("sendMessage", {
        "chat_id": OURS, "text": text, "link_preview_options": {"is_disabled": True},
        "reply_markup": {"inline_keyboard": [[{"text": "모두 멈춤", "callback_data": f"ag:stop:{WEEK}"}]]},
    })]
    with pytest.raises(ValueError):
        bot.send_buttons(" ", [[("모두 멈춤", f"ag:stop:{WEEK}")]], plain=True)


def test_warning_without_buttons_is_sent_as_text(tmp_path: Path, clock: list[datetime]) -> None:
    """버튼이 없는 글(보낸 기록이 깨졌다는 경고)은 `send_text`로 한 번 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    calls, http = _http([])
    desk, _, _ = _desk(tmp_path, clock)
    identifier = f"agents-weekly-{WEEK}-record-broken"
    for _ in range(2):
        post(tmp_path / "agents", {"kind": "weekly", "id": identifier, "text": "기록이 깨졌습니다", "buttons": []})

    assert desk.send_one(_connection(tmp_path, http)) is None and desk.send_one(_connection(tmp_path, http)) is None

    assert [(method, payload["text"], "reply_markup" in payload) for method, payload in calls] == [
        ("sendMessage", "기록이 깨졌습니다", False)]
    assert _names(tmp_path / "agents" / "failed") == []


def test_stranger_command_gets_the_help_in_its_order(tmp_path: Path) -> None:
    """다른 사람과 봇의 `/agents`는 창구에 가지 않고 모르는 명령의 답을 보낸 차례대로 받는다. `ag:`와 `message_id`가 없는
    버튼도 창구에 간다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    robot = _text(3, "/agents stop")
    robot["message"]["from"]["is_bot"] = True
    empty, bare = _press(5, "ag:"), _press(6, f"ag:stop:{WEEK}")
    del bare["callback_query"]["message"]["message_id"]
    calls, http = _http([[], [_text(1, "/card reject x", sender=3003), _text(2, "/auto maybe"), robot, empty, bare]])
    desk = AgentsDesk(tmp_path, FakeChild(), threading.Event(), clock=lambda: NOON)
    loop = BotLoop(_connection(tmp_path, http), TelegramFolder(tmp_path), FakeCommands(), threading.Event(),
                   clock=lambda: NOON, agents=desk)
    loop.step()

    loop.step()

    sent = [payload["text"][:3] for method, payload in calls if method == "sendMessage"]
    assert len(sent) == 3 and sent[0] == sent[2] == "쓸 수" and sent[1] != sent[0]
    assert [desk._jobs.get_nowait() for _ in range(desk._jobs.qsize())] == [
        ("button", "--data", "ag:unknown"), ("button", "--data", f"ag:stop:{WEEK}")]


def test_round_that_tried_a_notice_sends_no_text(tmp_path: Path, clock: list[datetime]) -> None:
    """알림이 실패해도 그 바퀴에는 글을 보내지 않고 다음 바퀴에 보낸다.

    @doc: knowledge/semantic/design/Deploy.md#1473-보내기
    """
    calls, plain = _http([[], [_press(1, f"ag:stop:{WEEK}")]])

    def http(request) -> HttpResponse:
        response = plain(request)
        if request.url.endswith("/answerCallbackQuery"):
            return HttpResponse(status=400, body=b'{"ok": false, "error_code": 400, "description": "too old"}')
        return response

    desk = AgentsDesk(tmp_path, FakeChild(), threading.Event(), clock=lambda: NOON)
    loop = BotLoop(_connection(tmp_path, http), TelegramFolder(tmp_path), FakeCommands(), threading.Event(),
                   clock=lambda: NOON, agents=desk)
    loop.step()
    loop.step()
    post(tmp_path / "agents", {"kind": "reply", "text": "답"})

    loop.agents_round()
    assert [method for method, _ in calls][2:] == ["answerCallbackQuery"]
    loop.agents_round()
    assert [method for method, _ in calls][3:] == ["sendMessage"]


@pytest.mark.parametrize("value", ["", "off", "on"])
def test_service_gives_the_connection_the_extra_names_only_when_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """`run telegram`은 창구를 켰을 때만 연결에 더 받을 앞말과 명령을 준다. 끄면 부르는 인자가 이 기능 전과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1474-연결의-공개-자리와-받기
    """
    given: list[dict] = []

    def from_env(**options):
        given.append(options)
        raise ValueError("stop here")

    monkeypatch.setattr(TelegramBot, "from_env", from_env)
    (tmp_path / "agents").mkdir()
    (tmp_path / "telegram").mkdir()
    environ = {"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram"), AGENTS_ENV: value,
               AGENTS_DIR_ENV: str(tmp_path / "agents")}

    assert _run_telegram(None, environ, threading.Event()) == EXIT_BAD_SETTINGS  # type: ignore[arg-type]

    (options,) = given
    base = {"state_path", "environ", "lookup", "max_rate_limit_retries"}
    assert set(options) == base | (set(ON) if value == "on" else set())
    if value == "on":
        assert options["button_prefixes"] == ("ag",) and options["extra_commands"] == ("agents", "card")


def _child_env(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    agents, telegram, home = tmp_path / "agents", tmp_path / "telegram", tmp_path / "home"
    for folder in (agents, telegram, home):
        folder.mkdir(mode=0o700)
    environ = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        AGENTS_DIR_ENV: str(agents),
        "ROBOFRAMEWORK_TELEGRAM_DIR": str(telegram),
        "TELEGRAM_BOT_TOKEN": "123456:test-token-not-real",
        "TELEGRAM_CHAT_ID": str(OURS),
        "KIS_PAPER_APP_SECRET": "not-real",
        "GEMINI_API_KEY": "not-real",
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(home / "not-real.key"),
        "ROBOFRAMEWORK_SECRETS_FILE": str(home / "not-real.json"),
    }
    if "PYTHONPATH" in os.environ:
        environ["PYTHONPATH"] = os.environ["PYTHONPATH"]
    return environ, agents, telegram


def test_child_gets_no_token_and_no_keys(tmp_path: Path) -> None:
    """자식에 넘기는 환경에는 텔레그램 토큰과 대화방, 증권사와 LLM의 키가 없다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    environ, _, _ = _child_env(tmp_path)

    passed = ChildRunner(environ)._environ

    assert set(passed) <= set(CHILD_ENV) and AGENTS_DIR_ENV in passed
    assert not any("TOKEN" in name or "SECRET" in name or "API_KEY" in name or "CHAT" in name for name in CHILD_ENV)
    assert "not-real" not in " ".join(passed.values())  # 값도, 키 저장소의 자리도 넘어가지 않는다


def test_child_is_killed_with_its_group_and_its_last_output_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """한도를 넘긴 자식은 자기가 띄운 프로세스까지 함께 끝낸다. 출력이 길면 끝쪽(답이 있는 줄)을 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    fake, pid_file = tmp_path / "python", tmp_path / "pid"
    monkeypatch.setattr(telegram_agents.sys, "executable", str(fake))
    fake.write_text(f"#!/bin/sh\nsleep 600 &\necho $! > {pid_file}.part\nmv {pid_file}.part {pid_file}\nwait\n")
    fake.chmod(0o700)
    # 컴퓨터가 바쁘면 셸이 한도 안에 손자를 띄우지 못할 수 있다. 그때는 볼 손자가 없으므로 한도를 늘려 다시 한다.
    for timeout in (1.0, 4.0, 16.0, 64.0):
        code, _ = ChildRunner({"PATH": os.environ["PATH"]})(("weekly",), timeout)
        assert code is None
        if pid_file.exists():
            break
    grandchild, until = int(pid_file.read_text()), time.monotonic() + 60
    while _alive(grandchild) and time.monotonic() < until:
        time.sleep(0.05)
    assert not _alive(grandchild)

    fake.write_text(f"#!/bin/sh\nhead -c {MAX_BYTES * 2} /dev/zero | tr '\\0' x\necho\necho '{{\"reply\": \"답\"}}'\n")
    code, out = ChildRunner({"PATH": os.environ["PATH"]})(("weekly",), 30.0)
    assert code == 0 and len(out.encode()) <= MAX_BYTES and telegram_agents._child_answer(out) == {"reply": "답"}


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def test_real_child_runs_the_engine_and_hands_the_weekly_summary_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """진짜 자식 프로세스와 진짜 엔진 함수: 명령이 `STOP`을 만들고 지우며, 주간 요약 한 통을 창구의 보낼 함에 한 번 둔다.

    그 한 통을 창구가 버튼과 함께 보내고, 그 글의 버튼(멈춤)이 엔진에 닿는다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, agents, telegram = _child_env(tmp_path)
    run = ChildRunner(environ)

    code, out = run(("command", "--name", "agents", "--", "stop"), 60.0)
    assert code == 0 and json.loads(out)["reply"] == "모든 에이전트를 멈췄습니다. 다음 할 일 앞에서 멈춥니다."
    assert (agents / "control" / "STOP").is_file()
    code, out = run(("command", "--name", "agents", "--", "resume"), 60.0)
    assert code == 0 and not (agents / "control" / "STOP").exists()
    code, out = run(("command", "--name", "card", "--", "reject", CARD), 60.0)
    assert code == 0 and json.loads(out)["reply"] == f"{CARD} 카드가 없습니다."
    code, out = run(("command", "--name", "card", "--"), 60.0)
    assert code == 0 and json.loads(out)["reply"].startswith("쓰는 법:")
    code, out = run(("button", "--data", "ag:unknown"), 60.0)
    assert code == 0 and json.loads(out)["reply"] == "모르는 버튼입니다."

    code, out = run(("weekly",), 60.0)
    first = json.loads(out)
    assert code == 0 and first["result"] == "sent"
    code, out = run(("weekly",), 60.0)
    assert code == 0 and json.loads(out) == {"ok": True, "week": first["week"], "result": "already_sent"}
    names = _names(telegram / "agents" / "outbox")
    assert len(names) == 1 and _names(telegram / "outbox") == []
    content = json.loads((telegram / "agents" / "outbox" / names[0]).read_text(encoding="utf-8"))
    assert content["kind"] == "weekly" and content["id"] == f"agents-weekly-{first['week']}"

    bot = FakeBot()
    # 자식은 진짜 시계로 돈다. 이 시험이 아침 07:00~09:10(KST)에 돌아도 보내게 한다.
    monkeypatch.setattr(telegram_agents, "in_quiet_hours", lambda now: False)
    desk = AgentsDesk(telegram, run, threading.Event())
    assert desk.send_one(bot) is None
    text, rows = bot.buttons[0]
    assert text.startswith("에이전트 주간 요약 ") and rows == [[("모두 멈춤", f"ag:stop:{first['week']}")]]

    assert desk.take(AgentButton(data=rows[0][0][1], update_id=1))
    desk.work_once(desk._jobs.get_nowait())
    assert (agents / "control" / "STOP").is_file()
    assert desk.send_one(bot) is None and bot.sent == ["모든 에이전트를 멈췄습니다. 다음 할 일 앞에서 멈춥니다."]


def _modes(agents: Path, *, others: int, control: int) -> None:
    for folder in sorted((path for path in (agents, *agents.rglob("*")) if path.is_dir()), reverse=True):
        inside = folder == agents / "control" or agents / "control" in folder.parents
        folder.chmod(control if inside else others)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the folder modes")
def test_real_child_writes_only_the_control_folder(tmp_path: Path) -> None:
    """에이전트 폴더를 읽기만 할 수 있고 `control/`만 쓸 수 있어도(봇의 붙임) 멈춤, 주간 요약, 실패 읽기가 된다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, agents, _ = _child_env(tmp_path)
    prepare_folders(AgentPaths(agents))
    run = ChildRunner(environ)
    _modes(agents, others=0o500, control=0o700)
    try:
        for args in (("command", "--name", "agents", "--", "stop"), ("weekly",),
                     ("failures", "--since", NOON.isoformat())):
            code, out = run(args, 60.0)
            assert code == 0, out
        assert (agents / "control" / "STOP").is_file() and (agents / "control" / "weekly_sent.jsonl").is_file()
    finally:
        _modes(agents, others=0o700, control=0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the folder modes")
@pytest.mark.parametrize("missing", [False, True])
def test_stop_that_cannot_be_written_is_not_told_as_done(
    tmp_path: Path, clock: list[datetime], missing: bool
) -> None:
    """`control/`에 쓸 수 없거나 없는데 만들 수 없으면 `/agents stop`은 멈췄다고 답하지 않고 처리하지 못했다고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, agents, telegram = _child_env(tmp_path)
    prepare_folders(AgentPaths(agents))
    if missing:
        (agents / "control" / "decisions").rmdir()
        (agents / "control").rmdir()
    desk = AgentsDesk(telegram, ChildRunner(environ), threading.Event(), clock=lambda: clock[0])
    _modes(agents, others=0o500, control=0o500)
    try:
        reply = desk._answer(("command", "--name", "agents", "--", "stop"))
    finally:
        _modes(agents, others=0o700, control=0o700)
    assert reply.startswith("[에이전트] 처리하지 못했습니다") and "멈췄습니다" not in reply
    assert not (agents / "control" / "STOP").exists()


def test_real_child_refuses_bad_folders_and_names_only_the_error(tmp_path: Path) -> None:
    """에이전트 폴더가 계좌 폴더와 겹치거나 알림이 `none`이면 자식은 하지 않는다. 오류는 이름만 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    environ, agents, telegram = _child_env(tmp_path)
    overlapping = {**environ, "ROBOFRAMEWORK_TRADING_DIR": str(agents)}

    code, out = ChildRunner(overlapping)(("command", "--name", "agents", "--", "stop"), 60.0)

    assert code == 1 and json.loads(out) == {"ok": False, "error": "AgentRefused"}
    assert not (agents / "control" / "STOP").exists()

    (agents / "agents.toml").write_text('[choices]\nnotify = "none"\n', encoding="utf-8")
    code, out = ChildRunner(environ)(("weekly",), 60.0)
    assert code == 0 and json.loads(out) == {"ok": True, "result": "notify_none"}
    assert not (telegram / "agents").exists() and not (agents / "control" / "weekly_sent.jsonl").exists()


@pytest.mark.parametrize("settings", ["missing", "wrong_value", "not_toml", "not_utf8", "unreadable"])
def test_weekly_with_the_stop_button_goes_out_with_a_bad_settings_file(tmp_path: Path, settings: str) -> None:
    """`agents.toml`이 없거나, 틀리거나, 읽을 권한이 없어도 진짜 자식이 멈춤 버튼이 든 요약을 창구의 보낼 함에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, agents, telegram = _child_env(tmp_path)
    file = agents / "agents.toml"
    if settings != "missing":
        file.write_bytes({"wrong_value": b'[choices]\nnotify = "nobody"\n', "not_toml": b"notify = = none\n",
                          "not_utf8": b'[choices]\nnotify = "\xff"\n'}.get(settings, b'[choices]\nnotify = "none"\n'))
    if settings == "unreadable":
        file.chmod(0)
        if os.access(file, os.R_OK):
            pytest.skip("this user (root) reads files of any mode")

    code, out = ChildRunner(environ)(("weekly",), 60.0)

    assert code == 0 and json.loads(out)["result"] == "sent"
    (name,) = _names(telegram / "agents" / "outbox")
    content = json.loads((telegram / "agents" / "outbox" / name).read_text(encoding="utf-8"))
    assert content["buttons"][0][0]["text"] == "모두 멈춤" and content["buttons"][0][0]["data"].startswith("ag:stop:")
    assert ("agents.toml" in content["text"]) == (settings != "missing")


@pytest.mark.parametrize("ledger", [
    "reached", "below", "unset", "blank", "relative", "missing", "no_summary", "not_a_folder", "unreadable",
    "inside_unreadable", "not_json", "wrong_shape", "link",
])
def test_weekly_counts_confirmations_and_goes_out_without_them(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, ledger: str
) -> None:
    """확인 장부의 폴더: 문턱에 이르면 요약에 그 줄이 있다. 값이나 폴더가 없거나 읽지 못하거나 요약 파일이 깨져도 멈춤
    버튼이 든 요약이 간다. 장부에 있는 후보의 이름, 값, 합격은 글에도 자식의 답에도 로그에도 없다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, _, telegram = _child_env(tmp_path)
    parent, secret = tmp_path / "ledgers", "ab12" * 16
    folder = parent / "layer1"
    parent.mkdir()
    count = {"format": "roboframework.leaks-summary", "format_version": 1, "threshold": 10, "after_review": 2,
             "confirmations": 9 if ledger == "below" else 11}
    if ledger == "not_a_folder":
        folder.write_text(secret, encoding="utf-8")
    elif ledger != "missing":
        folder.mkdir()
        record, summary = folder / f"{secret}.json", folder / "leaks_summary.json"
        record.write_text(json.dumps({"name": "비밀후보", "passed": True, "ir": 0.98765}), encoding="utf-8")
        broken_body = {"not_json": f"{secret} 비밀후보 0.98765", "wrong_shape": json.dumps({**count, "threshold": secret})}
        if ledger == "link":
            summary.symlink_to(record)
        elif ledger != "no_summary":
            summary.write_text(broken_body.get(ledger, json.dumps(count)), encoding="utf-8")
    if ledger != "unset":
        environ[telegram_agents.CONFIRMATIONS_ENV] = {"blank": " ", "relative": "ledgers"}.get(ledger, str(folder))
    closed = {"unreadable": folder, "inside_unreadable": parent}.get(ledger)
    if closed is not None:
        closed.chmod(0)
        if os.access(closed, os.R_OK):
            pytest.skip("this user (root) reads folders of any mode")
    outs = []

    def run(args: Sequence[str], _: float) -> tuple[int | None, str]:
        code, out = ChildRunner(environ)(args, 60.0)
        outs.append(out)
        return code, out

    with caplog.at_level(logging.INFO):
        AgentsDesk(telegram, run, threading.Event(), clock=lambda: NOON)._weekly_if_due()
    if closed is not None:
        closed.chmod(0o700)

    (name,) = _names(telegram / "agents" / "outbox")
    content = json.loads((telegram / "agents" / "outbox" / name).read_text(encoding="utf-8"))
    assert json.loads(outs[0])["result"] == "sent" and content["buttons"][0][0]["text"] == "모두 멈춤"
    assert ("확인을 11번 돌려" in content["text"]) == (ledger == "reached")
    assert ("확인을 돌린 횟수" in content["text"]) == (
        ledger in ("unreadable", "inside_unreadable", "not_json", "wrong_shape", "link", "not_a_folder"))
    assert ("cannot count confirmations" in caplog.text) == (
        ledger in ("relative", "missing", "not_a_folder", "inside_unreadable"))
    for text in (json.dumps(content, ensure_ascii=False), *outs, caplog.text):
        assert not any(word in text for word in (secret, "비밀후보", "0.98765", "passed", str(parent)))


def test_confirmations_overlay_is_read_only_and_on_the_bot_only() -> None:
    """확인 장부의 폴더는 덧붙임 구성 하나가 봇에만 읽기 전용으로 붙인다. 창구를 켜는 구성은 그 값을 요구하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1471-켜기와-넘기는-길
    """
    deploy = Path(__file__).parents[4] / "deploy"
    files = {path.name: path.read_text(encoding="utf-8") for path in deploy.glob("*.yaml")}
    assert [name for name, text in files.items() if telegram_agents.CONFIRMATIONS_ENV in text] == [
        "compose.trading.confirmations.yaml"]
    text = files["compose.trading.confirmations.yaml"]
    assert [line for line in text.splitlines() if line.startswith("  ") and not line.startswith("   ")] == ["  telegram:"]
    assert text.count("type: bind") == text.count("read_only: true") == text.count("create_host_path: false") == 1


def test_bot_with_the_real_connection_answers_agents_after_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """진짜 연결(가짜 HTTP)과 진짜 자식으로 한 묶음: `/halt`가 먼저 실행되고, `/agents stop`의 답은 뒤 고리에 온다.

    @doc: knowledge/semantic/design/Deploy.md#1475-시험
    """
    environ, agents, telegram = _child_env(tmp_path)
    calls, http = _http([[], [_text(1, "/agents stop"), _text(2, "/halt")]])
    bot = _connection(telegram, http)
    folder, commands = TelegramFolder(telegram), FakeCommands()
    monkeypatch.setattr(telegram_agents, "in_quiet_hours", lambda now: False)
    desk = AgentsDesk(telegram, ChildRunner(environ), threading.Event())
    loop = BotLoop(bot, folder, commands, threading.Event(), agents=desk)
    loop.step()

    assert loop.step() == 0.0
    loop.agents_round()

    assert commands.calls == [("roboframework.risk", ("halt", "--reason", "telegram: no reason"))]
    sent = [payload["text"] for method, payload in calls if method == "sendMessage"]
    assert len(sent) == 1 and "긴급 정지" in sent[0] and not (agents / "control" / "STOP").exists()

    desk.work_once(desk._jobs.get_nowait())
    loop.agents_round()

    assert (agents / "control" / "STOP").is_file()
    sent = [payload for method, payload in calls if method == "sendMessage"]
    assert sent[-1]["text"].startswith("모든 에이전트를 멈췄습니다") and len(sent) == 2
    assert "parse_mode" in sent[-1]  # 답은 다른 답과 같은 길(send_text)로 간다
