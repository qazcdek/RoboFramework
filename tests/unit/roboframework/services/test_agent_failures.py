"""실패로 끝난 에이전트 단위의 기록과 하루 한 번의 알림의 단위 테스트. systemd와 텔레그램은 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
"""

import datetime as dt
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.agents.paths import AgentPaths
from roboframework.notify.telegram import TelegramMaybeSent, TelegramNotSent
from roboframework.services import agent_schedule as schedule
from roboframework.services import telegram_agents
from roboframework.services.agent_failures import (
    FAILURES_FILE,
    KEEP,
    failure_kind,
    failure_lines,
    failures_since,
    note_ended,
)
from roboframework.services.telegram_agents import FAILURES_BACK, WEEKLY_RETRY, AgentsDesk, ChildRunner

NAMES = [job.name for job in schedule.JOBS]
NOW = dt.datetime(2027, 1, 5, 3, 0, tzinfo=dt.UTC)  # 화 12:00 KST
DAY = dt.timedelta(days=1)
EXIT_2 = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "2"}


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """임시 에이전트 폴더와 홈만 있는 환경.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    for name in ("agents", "home", "telegram"):
        (tmp_path / name).mkdir(mode=0o700)
    return {"HOME": str(tmp_path / "home"), "PATH": os.environ.get("PATH", ""),
            "ROBOFRAMEWORK_AGENTS_DIR": str(tmp_path / "agents"),
            "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "telegram")}


def _record(env: dict[str, str], name: str) -> Path:
    return Path(env["ROBOFRAMEWORK_AGENTS_DIR"]) / "runs" / name / FAILURES_FILE


@pytest.mark.parametrize(("result", "status", "expected"), [
    ("success", "0", None), ("", "", None), ("success", "TERM", None),
    ("exit-code", "143", None), ("exit-code", "130", None),
    ("timeout", "143", ("timeout", "")), ("timeout", "KILL", ("timeout", "")), ("timeout", "0", ("timeout", "")),
    ("exit-code", "2", ("exit", "2")), ("exit-code", "203", ("exit", "203")), ("exit-code", "137", ("signal", "KILL")),
    ("signal", "KILL", ("signal", "KILL")), ("core-dump", "SEGV", ("signal", "SEGV")),
    ("signal", "/home/x secret", ("signal", "")), ("oom-kill", "KILL", ("memory", "")),
    ("resources", "", ("other", "")), ("exit-code", "/secret", ("other", "")),
])
def test_only_failures_have_a_kind(result: str, status: str, expected: tuple[str, str] | None) -> None:
    """잘 끝난 것과 멈추라는 말을 듣고 끝난 것은 실패가 아니고, 시간 한도는 끝난 코드와 상관없이 실패다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    assert failure_kind({"SERVICE_RESULT": result, "EXIT_STATUS": status}) == expected


@pytest.mark.parametrize("name", NAMES)
def test_every_unit_notes_its_failure(env: dict[str, str], name: str) -> None:
    """다섯 회차 모두 실패하면 시각과 갈래만 남고, 쉬거나 멈춘 회차는 파일도 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    lines: list[str] = []
    for quiet in ({"SERVICE_RESULT": "success"}, {}, {**EXIT_2, "EXIT_STATUS": "143"}):
        assert schedule.run_cli("ended", job=name, environ={**env, **quiet}, now=NOW, say=lines.append) == 0
    assert lines == [] and not _record(env, name).exists()

    secret = {**env, **EXIT_2, "GEMINI_API_KEY": "not-real"}
    assert schedule.run_cli("ended", job=name, environ=secret, now=NOW, say=lines.append) == 0

    assert json.loads(_record(env, name).read_text(encoding="utf-8")) == {
        "failures": [{"at": NOW.isoformat(), "kind": "exit", "detail": "2"}]}
    assert _record(env, name).stat().st_mode & 0o777 == 0o600


def test_failure_before_the_first_round_does_not_look_like_a_stop(env: dict[str, str]) -> None:
    """첫 회차가 폴더를 만들기 앞에 실패해도 `control/`이 함께 생겨 멈춘 것으로 보이지 않는다. 쓰던 폴더에서
    사라졌으면 `STOP`과 함께 생겨 멈춘 채다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    paths = AgentPaths(Path(env["ROBOFRAMEWORK_AGENTS_DIR"]))
    note_ended("collect", {**env, **EXIT_2}, now=NOW)
    assert paths.control_dir.is_dir() and not paths.stopped()
    paths.control_dir.rmdir()
    note_ended("collect", {**env, **EXIT_2}, now=NOW)
    assert paths.stop_file.exists() and paths.stopped()


def test_record_is_bounded_and_a_broken_one_starts_again(env: dict[str, str]) -> None:
    """기록은 끝의 KEEP개만 남고, 깨진 기록은 새로 시작한다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    path = _record(env, "execute")
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")
    assert note_ended("execute", {**env, **EXIT_2}, now=NOW)
    row = {"at": NOW.isoformat(), "kind": "signal", "detail": "SEGV"}
    path.write_text(json.dumps({"failures": [row] * KEEP}), encoding="utf-8")
    assert note_ended("execute", {**env, **EXIT_2}, now=NOW)
    rows = json.loads(path.read_text(encoding="utf-8"))["failures"]
    assert len(rows) == KEEP and rows[-1]["kind"] == "exit"
    assert failures_since(Path(env["ROBOFRAMEWORK_AGENTS_DIR"]), NAMES, since=NOW - DAY, now=NOW)["unreadable"] == []


def test_missing_folder_is_not_made_and_links_are_not_followed(env: dict[str, str], tmp_path: Path) -> None:
    """에이전트 폴더가 없거나 이름 폴더가 링크면 적지 않고 1로 끝난다. 글에 경로가 없다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    lines: list[str] = []
    missing = {**env, **EXIT_2, "ROBOFRAMEWORK_AGENTS_DIR": str(tmp_path / "none")}
    assert schedule.run_cli("ended", job="model", environ=missing, now=NOW, say=lines.append) == 1
    assert not (tmp_path / "none").exists()
    (tmp_path / "other").mkdir()
    (tmp_path / "agents" / "runs").mkdir()
    (tmp_path / "agents" / "runs" / "model").symlink_to(tmp_path / "other")
    assert schedule.run_cli("ended", job="model", environ={**env, **EXIT_2}, now=NOW, say=lines.append) == 1
    assert list((tmp_path / "other").iterdir()) == [] and str(tmp_path) not in "".join(lines)
    assert schedule.run_cli("ended", environ=env, now=NOW, say=lines.append) == 2


def test_failures_are_counted_after_the_last_notice(env: dict[str, str]) -> None:
    """앞에 알린 시각 뒤의 것만 세고, 깨진 기록은 다른 이름을 막지 않는다. 앞날의 것은 그때가 된 뒤에 센다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    root = Path(env["ROBOFRAMEWORK_AGENTS_DIR"])
    for at in (NOW - DAY, NOW - DAY / 2, NOW - DAY / 4, NOW + DAY):
        note_ended("execute", {**env, "SERVICE_RESULT": "timeout"}, now=at)
    for broken in ('{"failures": [{"at": "2027-01-05T00:00:00", "kind": "exit", "detail": "2"}]}',  # 시간대가 없음
                   '{"failures": [{"at": "2027-01-05T00:00:00+00:00", "kind": "/secret", "detail": ""}]}', "[]"):
        _record(env, "model").parent.mkdir(parents=True, exist_ok=True)
        _record(env, "model").write_text(broken, encoding="utf-8")
        assert failures_since(root, NAMES, since=NOW - DAY, now=NOW) == {
            "failures": [{"job": "execute", "kind": "timeout", "detail": "", "count": 2}],
            "until": (NOW - DAY / 4).isoformat(), "unreadable": ["model"]}


def test_lines_hold_only_the_fixed_shapes() -> None:
    """글로 바꾸는 것은 정한 이름, 갈래, 수뿐이다. 다른 모양이 섞이면 아무것도 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    good = {"job": "execute", "kind": "timeout", "detail": "", "count": 2}
    assert failure_lines([good, {**good, "kind": "exit", "detail": "2", "count": 1}]) == [
        "- roboframework-agent-execute: 시간 한도 (2번), 종료 코드 2 (1번)"]
    assert failure_lines([]) == []
    for bad in ({"job": "/home/x"}, {"kind": "글"}, {"kind": []}, {"detail": "a secret"}, {"count": "2"}, {"count": 0}):
        assert failure_lines([good, {**good, **bad}]) is None
    assert failure_lines([], ["model", "trade"]) == ["기록을 읽지 못한 회차: model, trade"]
    assert failure_lines([good], ["/home/x"]) is None and failure_lines([good], "model") is None
    assert failure_lines(None) is None and failure_lines(["x"]) is None


def test_stop_wait_is_shorter_than_the_unit_limit() -> None:
    """부르는 명령이 멈추라는 말을 듣고 기다리는 때는 단위의 TimeoutStopSec보다 짧다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    assert schedule.STOP_WAIT < 60


@pytest.mark.parametrize(("body", "expected"), [
    ("trap 'exit 0' TERM; echo up; while :; do sleep 0.05; done", 0),
    ("trap 'exit 1' TERM; echo up; while :; do sleep 0.05; done", 143),  # 멈추는 길에 1로 끝나도 멈춘 것이다
    ("echo up; exec sleep 600", 143),
    ("trap '' TERM; echo up; exec sleep 600", 143),  # 듣지 않는 자식은 STOP_WAIT 뒤에 SIGKILL로 끝난다
])
def test_asked_to_stop_is_told_from_a_failure(body: str, expected: int) -> None:
    """부르는 명령이 SIGTERM을 받아 멈춘 것은 자식이 어떻게 끝나든 0이나 143이다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    code = ("import sys\nfrom roboframework.services import agent_schedule as s\ns.STOP_WAIT = 1.0\n"
            "import os\nsys.exit(s.spawn_child(['/bin/sh', '-c', sys.argv[1]], dict(os.environ)))")
    process = subprocess.Popen([sys.executable, "-c", code, body], stdout=subprocess.PIPE)
    try:
        assert process.stdout is not None and process.stdout.readline() == b"up\n"
        time.sleep(0.2)  # 부모의 신호 처리기가 달릴 때를 준다
        process.send_signal(signal.SIGTERM)
        assert process.wait(30) == expected
    finally:
        process.kill()
        process.wait()


def test_signals_on_top_of_each_other_start_one_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    """첫 신호의 처리기가 타이머를 켜는 바로 그때 둘째 신호가 와도 타이머는 한 번만 켜진다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    starts = []

    class Timer(threading.Timer):
        def start(self) -> None:
            starts.append(1)
            if len(starts) == 1:
                signal.raise_signal(signal.SIGINT)
            super().start()

    monkeypatch.setattr(schedule.threading, "Timer", Timer)
    # 자식이 부모(이 시험)에 보낸다. 처리기가 달린 뒤에 오게 조금 기다린다.
    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        code = schedule.spawn_child(["/bin/sh", "-c", "sleep 0.5; kill -TERM $PPID; exec sleep 600"],
                                    {"PATH": os.environ.get("PATH", "")})
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert code == 143 and starts == [1]


def test_overlapping_signals_never_break_the_caller() -> None:
    """SIGTERM과 SIGINT가 거의 함께 오는 것을 되풀이해도 부르는 명령은 오류 없이 멈춘 코드로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    script = """
import os, signal, threading, time
from roboframework.services import agent_schedule as s
def nothing(*_):  # SIG_IGN은 자식에게 이어져 자식이 신호를 듣지 않는다
    pass
def send(over):
    while nothing in (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)):
        time.sleep(0.001)
    # 기다림에 들어가기 바로 앞에 온 신호는 다음 신호가 와야 처리되므로(파이썬의 한계) 끝날 때까지 보낸다.
    while not over.is_set():
        os.kill(os.getpid(), signal.SIGTERM); os.kill(os.getpid(), signal.SIGINT)
        over.wait(0.01)
for _ in range(100):
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, nothing)
    over = threading.Event()
    sender = threading.Thread(target=send, args=(over,)); sender.start()
    try:
        assert s.spawn_child(["/bin/sleep", "60"], {}) in (130, 143)
    finally:
        over.set(); sender.join()
print("done")
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout == "done\n", done.stderr


def test_child_killed_by_itself_is_a_failure() -> None:
    """자식만 신호로 죽으면 128+신호라 기록에 신호로 남는다.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    code = schedule.spawn_child(["/bin/sh", "-c", "kill -KILL $$"], {"PATH": os.environ.get("PATH", "")})
    assert code == 137
    assert failure_kind({"SERVICE_RESULT": "exit-code", "EXIT_STATUS": str(code)}) == ("signal", "KILL")


class Bot:
    """보낸 글을 적는 가짜 연결.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.error: Exception | None = None

    def send_text(self, text: str, **_: object) -> object:
        """글을 적거나 정해 둔 오류를 낸다.

        @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
        """
        if self.error is not None:
            raise self.error
        self.sent.append(text)
        return ()


class Desk:
    """가짜 시계의 창구. 자식은 진짜 기록을 읽는 함수를 부르거나 정해 둔 답을 준다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """

    def __init__(self, env: dict[str, str]) -> None:
        self.env, self.bot, self.now, self.mono = env, Bot(), NOW, 0.0
        self.calls = 0
        self.answer: tuple[int | None, str] | OSError | None = None
        self.restart()

    def restart(self) -> None:
        """봇을 다시 켠 것처럼 창구를 새로 만든다.

        @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
        """
        self.desk = AgentsDesk(Path(self.env["ROBOFRAMEWORK_TELEGRAM_DIR"]), self._child, threading.Event(),
                               clock=lambda: self.now, monotonic=lambda: self.mono)

    def _child(self, args: Sequence[str], timeout: float) -> tuple[int | None, str]:
        if args[0] == "weekly":
            return 0, json.dumps({"ok": True, "result": "already_sent"})
        self.calls += 1
        if isinstance(self.answer, OSError):
            raise self.answer
        if self.answer is not None:
            return self.answer
        found = failures_since(Path(self.env["ROBOFRAMEWORK_AGENTS_DIR"]), NAMES,
                               since=dt.datetime.fromisoformat(args[2]), now=self.now)
        return 0, json.dumps({"ok": True, **found})

    def fail(self, name: str = "execute", **result: str) -> None:
        """지금 끝난 실패 하나를 적는다.

        @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
        """
        assert note_ended(name, {**self.env, **(result or EXIT_2)}, now=self.now)

    def step(self, forward: dt.timedelta = dt.timedelta(0)) -> list[str]:
        """때를 옮겨 한 바퀴 돌고 그때 보낸 글을 준다.

        @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
        """
        self.now += forward
        self.mono += forward.total_seconds()
        before = len(self.bot.sent)
        self.desk.work_once()
        for _ in range(3):
            self.desk.send_one(self.bot)  # type: ignore[arg-type]
        return self.bot.sent[before:]


@pytest.fixture
def desk(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Desk:
    """창구 하나. 보낼 함 파일의 이름에 드는 때도 가짜 시계를 따른다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    made = Desk(env)
    monkeypatch.setattr(telegram_agents, "time",
                        SimpleNamespace(time_ns=lambda: int(made.now.timestamp() * 10**9), monotonic=time.monotonic))
    return made


def test_notice_is_bundled_once_a_day(env: dict[str, str], desk: Desk) -> None:
    """실패가 여럿이어도 하루 한 통이고, 알린 뒤의 실패는 다음 날 09:10 뒤에 묶인다. 다시 켜도 두 번 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    for name in NAMES:
        desk.fail(name)
    desk.fail("execute", SERVICE_RESULT="timeout")
    (text,) = desk.step(dt.timedelta(minutes=1))
    assert all(f"roboframework-agent-{name}: " in text for name in NAMES) and "시간 한도 (1번)" in text
    assert env["ROBOFRAMEWORK_AGENTS_DIR"] not in text

    desk.now += dt.timedelta(hours=1)
    desk.fail("model")
    assert desk.step(dt.timedelta(hours=1)) == []
    desk.restart()
    assert desk.step(dt.timedelta(minutes=1)) == []
    desk.now = NOW + DAY - dt.timedelta(hours=2, minutes=51)  # 다음 날 09:09 KST
    assert desk.step() == []
    (text,) = desk.step(dt.timedelta(minutes=1))
    assert "model: 종료 코드 2 (1번)" in text and "execute" not in text
    assert desk.step(DAY) == []  # 새 실패가 없는 날은 조용하다


def test_notice_not_received_is_bundled_again_the_next_day(desk: Desk) -> None:
    """그날 보내지 못한 알림은 버리고 다음 날 같은 실패를 한 통에 다시 묶는다. 닿았는지 모르는 것은 다시 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    desk.fail()
    desk.bot.error = TelegramNotSent("no", code=None)
    assert desk.step(dt.timedelta(minutes=1)) == []
    desk.now += dt.timedelta(hours=1)
    desk.fail()
    desk.bot.error = None
    (text,) = desk.step(DAY)
    assert "종료 코드 2 (2번)" in text

    desk.now += dt.timedelta(hours=1)
    desk.fail()
    desk.bot.error = TelegramMaybeSent("unknown")
    assert desk.step(DAY) == []
    desk.bot.error = None
    assert desk.step(DAY) == []


def test_old_failures_and_no_records_are_silent(env: dict[str, str], desk: Desk) -> None:
    """기록이 없거나(설치하지 않은 컴퓨터) 이레보다 오래된 실패뿐이면 알리지 않고, 날마다 한 번만 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    assert desk.step() == [] and desk.step(dt.timedelta(hours=2)) == [] and desk.calls == 1
    assert list(Path(env["ROBOFRAMEWORK_AGENTS_DIR"]).iterdir()) == []
    desk.fail()
    assert desk.step(FAILURES_BACK + DAY) == []


def test_unreadable_record_is_told_in_the_notice(env: dict[str, str], desk: Desk) -> None:
    """읽지 못한 기록이 있으면 알림에 이름 한 줄이 든다. 새 실패가 없어도 하루 한 통이고, 다른 실패를 잃지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    desk.fail("model")
    record = _record(env, "model")
    good = record.read_text(encoding="utf-8")
    record.write_text("{broken", encoding="utf-8")
    (text,) = desk.step(dt.timedelta(minutes=1))
    assert text.startswith("[에이전트] 실패 기록을 읽지 못했습니다.\n기록을 읽지 못한 회차: model\n")
    assert desk.step(dt.timedelta(hours=1)) == []
    desk.fail("trade")
    (text,) = desk.step(DAY)
    assert "roboframework-agent-trade: 종료 코드 2 (1번)\n기록을 읽지 못한 회차: model\n" in text
    record.write_text(good, encoding="utf-8")
    assert desk.step(DAY) == []  # 고친 뒤에는 그친다(앞에 알린 때보다 앞선 실패)


@pytest.mark.parametrize("answer", [
    (None, ""), (1, '{"ok": false, "error": "AgentRefused"}'), (0, "x"), OSError("no"),
    (0, '{"ok": true, "failures": [{"job": "/secret", "kind": "exit", "detail": "2", "count": 1}]}'),
    (0, '{"ok": true, "failures": [{"job": "model", "kind": "exit", "detail": "2", "count": 1}], "until": "x"}'),
])
def test_unreadable_answer_sends_nothing_and_is_tried_again(
    desk: Desk, answer: tuple[int | None, str] | OSError
) -> None:
    """자식이 실패하거나 모양이 틀린 답을 주면 보내지 않고 30분 뒤에 다시 읽는다. 받은 멈춤 명령은 그대로 넘어간다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    desk.fail()
    desk.answer = answer
    assert desk.step() == [] and desk.step(dt.timedelta(minutes=1)) == [] and desk.calls == 1
    desk.answer = None
    assert len(desk.step(dt.timedelta(seconds=WEEKLY_RETRY))) == 1


def test_real_child_reads_the_records(env: dict[str, str]) -> None:
    """진짜 자식 프로세스가 기록을 읽어 센다. 알림을 `none`으로 한 사람에게는 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1476-실패로-끝난-회차의-알림
    """
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    now = dt.datetime.now(dt.UTC)
    note_ended("collect", {**env, "SERVICE_RESULT": "timeout"}, now=now - dt.timedelta(minutes=5))
    args = ("failures", "--since", (now - DAY).isoformat())
    code, out = ChildRunner(env)(args, 60.0)
    assert code == 0 and json.loads(out)["failures"] == [
        {"job": "collect", "kind": "timeout", "detail": "", "count": 1}]
    settings = Path(env["ROBOFRAMEWORK_AGENTS_DIR"]) / "agents.toml"
    settings.write_text('[choices]\nnotify = "none"\n', encoding="utf-8")
    code, out = ChildRunner(env)(args, 60.0)
    assert code == 0 and json.loads(out)["failures"] == []
