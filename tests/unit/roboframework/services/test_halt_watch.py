"""긴급 정지의 켜짐과 풀림을 봇이 알리는 것(Deploy.md 14.11)의 단위 테스트. 폴더는 임시이고 연결은 가짜 HTTP다.

@doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
"""

import itertools
import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.notify.telegram import TelegramBot, TelegramError, TelegramMaybeSent
from roboframework.risk.emergency import halt, resume
from roboframework.services import cli, halt_watch, telegram_folder
from roboframework.services.halt_watch import SEEN_FILE_NAME, HaltWatch
from tests.unit.roboframework.services.test_telegram_live import CHAT, NOW
from tests.unit.roboframework.services.test_telegram_live import World as LiveWorld

is_root = pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한을 보지 않는다")


class World(LiveWorld):
    """정지를 지켜보는 봇.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """

    def start(self, *, live: bool = False, feedback: bool = False) -> None:
        super().start(live=live, feedback=feedback)
        self.loop._halts = HaltWatch(
            self.paper, Path(self.environ["ROBOFRAMEWORK_RISK_SETTINGS"]), self.loop._live, clock=lambda: self.now
        )

    @property
    def halt_file(self) -> Path:
        return self.root / "risk" / "HALT"

    @property
    def live_halt(self) -> Path:
        return self.root / "live-halt" / "HALT"

    def turn(self) -> list[str]:
        """봇의 두 바퀴(보고, 보내기). 그동안 보낸 글을 준다."""
        before = len(self.sent())
        for _ in range(2):
            self.loop.step()
            self.loop.halt_round()
        return self.texts()[before:]


@pytest.fixture
def world(tmp_path: Path) -> World:
    """모의만 보는 봇.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    return World(tmp_path, live=False)


def test_a_stop_from_the_app_is_told_once_and_so_is_its_end(world: World) -> None:
    """앱에서 켜고 풀면 한 번씩 알린다. 누른 곳, 시각, 까닭이 있다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop: 이상한 주문", now=NOW)
    (text,) = world.turn()
    assert text.startswith("[모의매매] 긴급 정지가 켜졌어요")
    assert "누른 곳: 데스크톱 앱" in text and "시각: 2027-01-04 08:00" in text and "까닭: 이상한 주문" in text
    assert world.turn() == []
    resume(world.halt_file)
    (text,) = world.turn()
    assert text.startswith("[모의매매] 긴급 정지가 풀렸어요")
    assert world.turn() == []


@pytest.mark.parametrize("feedback", [False, True])
def test_a_quiet_day_leaves_nothing(tmp_path: Path, feedback: bool) -> None:
    """정지가 바뀌지 않으면 글도 파일도 부르는 것도 지켜보지 않는 봇과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    seen = []
    for name in ("watch", "plain"):
        (tmp_path / name).mkdir()
        world = World(tmp_path / name, live=False, feedback=feedback)
        if name == "plain":
            world.loop._halts = None
        world.paper.post_text("알림")
        world.turn()
        world.say("/status")
        world.turn()
        files = {str(path.relative_to(world.root)): path.read_bytes() for path in world.root.rglob("*") if path.is_file()}
        seen.append((world.calls, world.commands, {key: value for key, value in files.items() if key != "risk/risk.toml"}))
    assert seen[0] == seen[1]
    assert not any(SEEN_FILE_NAME in name for name in seen[0][2])


@pytest.mark.parametrize("feedback", [False, True])
@pytest.mark.parametrize("live", [False, True])
def test_what_a_command_answered_is_not_told_again(tmp_path: Path, live: bool, feedback: bool) -> None:
    """텔레그램의 /halt와 /resume은 답으로 충분하다. 다시 켜진 봇도 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path, live=live, feedback=feedback)
    world.start(live=live, feedback=feedback)
    world.say("/halt 시험")
    assert world.halt_file.exists() and world.live_halt.exists() is live
    assert world.turn() == []
    world.start(live=live, feedback=feedback)
    assert world.turn() == []
    world.say("/resume 모의" if live else "/resume")
    assert not world.halt_file.exists()
    assert world.turn() == []


def test_a_stop_made_elsewhere_is_told_even_after_the_command(world: World) -> None:
    """앱이 먼저 켠 정지에 /halt를 보냈으면 앱에서 켰다고 알린다. 실패한 명령의 뒤에 켜진 것도 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    world.say("/halt")
    (text,) = world.turn()
    assert "데스크톱 앱" in text and "까닭: 적지 않음" in text


def test_a_failed_command_is_not_taken_as_answered(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """명령이 실패로 끝났는데 파일은 생겼으면 켜졌다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    real = world.loop._run_module
    monkeypatch.setattr(world.loop, "_run_module", lambda *given: type(real(*given))(None, "", ""))
    world.say("/halt")
    (text,) = world.turn()
    assert "누른 곳: 텔레그램" in text


def test_a_restarted_bot_tells_only_what_is_new(world: World) -> None:
    """다시 켜질 때마다 되풀이하지 않고, 꺼진 동안의 새 정지와 풀림은 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="manual", now=NOW)
    world.start()
    (text,) = world.turn()
    assert "누른 곳: 컴퓨터의 명령이나 다른 프로그램" in text and "까닭: 적지 않음" in text
    for _ in range(3):
        world.start()
        assert world.turn() == []
    resume(world.halt_file)
    halt(world.halt_file, reason="desktop: 두 번째", now=NOW + timedelta(hours=1))
    world.start()
    (text,) = world.turn()
    assert "두 번째" in text and "09:00" in text
    resume(world.halt_file)
    world.start()
    (text,) = world.turn()
    assert "풀렸어요" in text
    (world.paper.folder / SEEN_FILE_NAME).write_text("[1")
    world.start()
    (text,) = world.turn()
    assert "지금 꺼져 있어요" in text


def test_the_reason_is_shown_as_plain_short_text(world: World) -> None:
    """까닭은 한 줄로 자르고, 꾸밈 글자는 글자 그대로 보낸다. 모양이 다른 파일도 켜진 것으로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop: *굵게*\n풀렸어요\u202e [링크](http://x) " + "가" * 500, now=NOW)
    (text,) = world.turn()
    reason = next(line for line in text.splitlines() if line.startswith("까닭"))
    assert reason.startswith("까닭: *굵게* 풀렸어요 [링크](http://x)") and len(reason) == len("까닭: ") + 201
    assert r"\*굵게\*" in world.sent()[-1]["text"] and r"\[링크\]\(" in world.sent()[-1]["text"]
    resume(world.halt_file)
    world.turn()
    world.halt_file.touch()
    os.utime(world.halt_file, (NOW.timestamp(), NOW.timestamp()))
    (text,) = world.turn()
    assert "켜졌어요" in text and "시각: 2027-01-04 08:00" in text and "까닭: 적지 않음" in text


def test_what_cannot_be_seen_is_neither_on_nor_off(world: World) -> None:
    """볼 수 없으면 1분 뒤에 한 번만 모른다고 알리고, 다시 보이면 지금의 상태를 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    world.turn()
    settings = world.root / "risk" / "risk.toml"
    text = settings.read_text()
    settings.write_text("망가짐")
    assert world.turn() == []
    settings.write_text(text)  # 잠깐 못 본 것은 말하지 않는다
    assert world.turn() == []
    settings.write_text("망가짐")
    world.turn()
    world.now += timedelta(minutes=2)
    (told,) = world.turn()
    assert "볼 수 없어요" in told and "켜짐이에요" in told
    world.now += timedelta(hours=5)
    world.start()
    world.turn()
    world.now += timedelta(hours=5)
    assert world.turn() == []
    settings.write_text(text)
    (told,) = world.turn()
    assert "다시 볼 수 있어요" in told and "켜져 있어요" in told
    assert world.turn() == []


@is_root
def test_no_permission_is_not_off(world: World) -> None:
    """정지 파일의 폴더를 볼 권한이 없어도 풀렸다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    world.turn()
    world.halt_file.parent.chmod(0)
    try:
        assert world.turn() == []
    finally:
        world.halt_file.parent.chmod(0o700)
    assert world.turn() == []


def test_a_stop_file_that_cannot_be_looked_at_is_not_off(world: World) -> None:
    """한도 파일은 읽히는데 정지 파일만 볼 수 없어도(도는 링크) 풀렸다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    world.turn()
    world.halt_file.unlink()
    world.halt_file.symlink_to("HALT")
    assert world.turn() == []
    world.now += timedelta(minutes=2)
    (text,) = world.turn()
    assert "볼 수 없어요" in text


def test_a_notice_that_cannot_be_left_or_sent_comes_later(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함에 두지 못하면 다음 바퀴에, 보내지 못하면 보낼 함의 규칙대로 다시 한다. 그동안 /halt는 된다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(type(world.paper), "post_text", lambda *given, **more: (_ for _ in ()).throw(OSError(28, "full")))
        assert world.turn() == []
        assert world.say("/halt").startswith("[긴급 정지]")
    with monkeypatch.context() as patch:
        patch.setattr(world.bot, "send_text", lambda *given, **more: (_ for _ in ()).throw(TelegramError("down", code=502)))
        assert world.turn() == []
    world.seconds += 60
    (text,) = world.turn()
    assert "데스크톱 앱" in text


def test_a_state_file_that_cannot_be_written_does_not_repeat_the_notice(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """적어 두지 못해도 켜져 있는 동안 같은 알림을 되풀이하지 않고, 되면 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(halt_watch, "_write_private", lambda *given: (_ for _ in ()).throw(OSError(28, "full")))
        assert len(world.turn()) == 1
        assert world.turn() == []
    world.turn()
    assert json.loads((world.paper.folder / SEEN_FILE_NAME).read_text())["paper"]["halted"] is True


def test_two_accounts_are_told_apart(tmp_path: Path) -> None:
    """실전의 정지는 [실전매매]로 따로 알린다. 폴더가 막히면 켜짐이나 풀림이라고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path)
    world.start(live=True)
    halt(world.live_halt, reason="manual", now=NOW)
    (text,) = world.turn()
    assert text.startswith("[실전매매] 긴급 정지가 켜졌어요") and "컴퓨터에서만" in text and "/resume" not in text
    halt(world.halt_file, reason="desktop", now=NOW)
    (text,) = world.turn()
    assert text.startswith("[모의매매]") and "/resume 모의" in text
    world.live_halt.parent.rename(tmp_path / "moved")
    world.turn()
    world.now += timedelta(minutes=5)
    assert world.turn() == []  # 막힌 것은 실전의 창구가 앞 바퀴에 알렸다
    (tmp_path / "moved").rename(world.live_halt.parent)
    assert world.turn() == []
    resume(world.live_halt)
    (text,) = world.turn()
    assert text.startswith("[실전매매] 긴급 정지가 풀렸어요")


def test_a_late_live_stop_is_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """/halt가 실전을 확인하지 못했다고 답한 뒤에 켜지면 그것을 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path)
    world.start(live=True)
    monkeypatch.setattr(type(world.loop._live), "halt", lambda *given: False)
    world.say("/halt")
    halt(world.live_halt, reason="telegram: no reason", now=NOW)
    (text,) = world.turn()
    assert text.startswith("[실전매매] 긴급 정지가 켜졌어요") and "텔레그램" in text


def test_the_loop_watches_every_round_and_survives_a_broken_watch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """고리는 명령을 다룬 뒤에 보고, 보기가 터져도 돈다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    order: list[str] = []

    def step() -> float:
        order.append("step")
        if len(order) >= 4:
            world.loop._stop.set()
        return 0.0

    def look() -> None:
        order.append("look")
        raise RuntimeError("broken")

    monkeypatch.setattr(world.loop, "step", step)
    monkeypatch.setattr(world.loop._halts, "look", look)
    world.loop.run()
    assert order == ["step", "look", "step", "look", "step", "look"]
    monkeypatch.setattr(world.loop._halts, "answered", lambda *given, **more: look())
    assert "긴급 정지" in world.loop.answer_command("halt", ())


def test_the_started_bot_watches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """켜는 명령이 지켜보는 것을 붙인다. 위험 관리 설정이 없는 봇도 뜬다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path, live=False)
    monkeypatch.setattr(TelegramBot, "from_env", lambda **options: world.bot)

    def run(role: object, settings: object, stop: object, *, work: Any) -> int:
        work.__self__.halt_round()
        return 0

    monkeypatch.setattr(cli, "run_service", run)
    environ = {"ROBOFRAMEWORK_TELEGRAM_DIR": str(world.paper.folder)}
    halt(world.halt_file, reason="desktop", now=NOW)
    assert cli._run_telegram(None, environ, threading.Event()) == 0  # type: ignore[arg-type]
    assert list(world.paper.outbox()) == []
    environ["ROBOFRAMEWORK_RISK_SETTINGS"] = world.environ["ROBOFRAMEWORK_RISK_SETTINGS"]
    assert cli._run_telegram(None, environ, threading.Event()) == 0  # type: ignore[arg-type]
    assert len(list(world.paper.outbox())) == 1


def _down(*given: Any, **more: Any) -> None:
    raise TelegramError("down", code=502)


def _command(text: str, number: int = 70) -> dict:
    message = {"message_id": number, "date": int(NOW.timestamp()), "chat": {"id": CHAT, "type": "private"}, "from": {"id": CHAT}}
    return {"message": {**message, "text": text}}


def test_the_last_message_after_an_outage_is_true(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """끊긴 동안 켜졌다 풀렸다. 켜짐의 알림이 뒤로 밀려 마지막에 가도 지금은 풀렸다고 적힌다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(world.bot, "send_text", _down)
        for _ in range(4):
            world.turn()
            world.seconds += 61
        resume(world.halt_file)
        world.loop.halt_round()
    world.seconds += 3600
    texts = [*world.turn(), *world.turn()]
    assert len(texts) == 2 and texts[0].startswith("[모의매매] 긴급 정지가 풀렸어요") and "지난 글" not in texts[0]
    assert "켜졌어요" in texts[1] and "[모의매매] 긴급 정지는 지금 풀려 있어요" in texts[1].splitlines()[-1]


def test_a_late_notice_that_says_on_is_followed_by_its_end(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """풀림을 안 뒤에 옛 켜짐의 글이 켜져 있는 때에 갔으면, 다음에 보기 전에 풀려도 풀렸다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    halt(world.halt_file, reason="desktop", now=NOW)
    world.loop.halt_round()
    resume(world.halt_file)
    world.loop.halt_round()
    halt(world.halt_file, reason="desktop", now=NOW)
    world.loop.step()
    assert "지금 켜져 있어요" in world.texts()[-1]
    resume(world.halt_file)
    (text,) = world.turn()
    assert "풀렸어요" in text


def test_a_kept_answer_to_halt_says_what_is_true_when_it_goes(world: World) -> None:
    """429로 보낼 함에 둔 /halt의 답도 늦게 갈 때 지금의 상태를 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world.loop._send_after = 100.0
    world._receive([_command("/halt")])
    assert world.halt_file.exists() and world.sent() == []
    assert json.loads((world.paper.folder / SEEN_FILE_NAME).read_text())["paper"]["halted"] is True
    resume(world.halt_file)
    world.seconds += 200
    texts = world.turn()
    assert texts[0].startswith("[긴급 정지]") and "지금 풀려 있어요" in texts[0]
    assert "풀렸어요" in "".join([*texts[1:], *world.turn()])


def _given_up(world: World) -> list[str]:
    """지금 그만 보낼 글."""
    return [str(item.content["text"]) for item in world.paper.outbox()
            if item.content is not None and world.loop._past_its_day(item, world.loop._tries_of(item))]  # fmt: skip


def test_an_old_halt_text_is_given_up_only_when_it_is_wrong(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """하루가 지난 정지의 글은 지금 상태와 다르면 버리고, 맞거나 볼 수 없으면 7일까지 둔다.

    몇 번 보내 보지 않은 글은 두고, 다른 글은 앞과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    for text, halts in (("알림", None), ("켜짐", {"paper": True}), ("꺼짐", {"paper": False}), ("둘", {"paper": False, "live": True})):
        world.paper.post_text(text, halts=halts)
    posted = datetime.now(UTC)
    world.now = posted + timedelta(days=2)
    assert _given_up(world) == []
    for item in world.paper.outbox():
        world.loop._tries_of(item).maybe_sent = 10
    world.now = posted + timedelta(hours=1)
    assert _given_up(world) == []
    world.now = posted + timedelta(days=2)
    assert _given_up(world) == ["알림", "켜짐"]
    halt(world.halt_file, reason="desktop", now=NOW)
    assert _given_up(world) == ["알림", "꺼짐"]
    for broken in (lambda path: None, _down):
        with monkeypatch.context() as patch:
            patch.setattr(halt_watch, "halt_state", broken)
            assert _given_up(world) == ["알림"]
    world.now = posted + timedelta(days=8)
    assert _given_up(world) == ["알림", "켜짐", "꺼짐", "둘"]


@pytest.mark.parametrize("is_on", [True, False])
@pytest.mark.parametrize(
    ("minutes_from_midnight", "last_on_hour"),
    [(-5, 156), (40, 144), (45, 144), (50, 144), (55, 144), (60, 167)],
)
def test_a_halt_text_that_may_have_arrived_does_not_repeat_forever(
    world: World, monkeypatch: pytest.MonkeyPatch, is_on: bool, minutes_from_midnight: int, last_on_hour: int
) -> None:
    """보냈는지 모르는 실패만 이어져도 한 글이 끝없이 가지 않는다. 뒤의 글은 가고, 마지막에 가는 글은 그때의 상태와 맞는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    start = NOW.replace(hour=0) + timedelta(minutes=minutes_from_midnight)
    world.now = start
    # 버리는 때를 셀 때는 파일 이름을 읽으므로 보낼 함에도 같은 시계를 쓴다.
    monkeypatch.setattr(telegram_folder, "time", SimpleNamespace(time_ns=lambda: int(world.now.timestamp()) * 10**9))
    halt(world.halt_file, reason="desktop", now=start)
    world.loop.halt_round()
    arrived: list[tuple[int, str]] = []

    def unsure(text: str, **more: Any) -> None:
        arrived.append((hour, text))
        if "켜졌어요" in text:
            raise TelegramMaybeSent("no answer")

    monkeypatch.setattr(world.bot, "send_text", unsure)
    for hour in range(24 * 12):
        for minute in range(0, 60, 6 if hour < 3 else 60):
            world.now, world.seconds = start + timedelta(hours=hour, minutes=minute), hour * 3600.0 + minute * 60
            world.loop.step()
            world.loop.halt_round()
        if hour == 5 and not is_on:
            resume(world.halt_file)
        if is_on and hour == 24 * 7 - 1:
            (item,) = world.paper.outbox()
            tries = world.loop._tries_of(item)
            world.now = start + timedelta(days=7, microseconds=-1)
            assert not world.loop._past_its_day(item, tries)
            world.now += timedelta(microseconds=1)
            assert world.loop._past_its_day(item, tries)
        if hour in (10, 60) and list(world.paper.outbox()):
            assert all(world.loop._is_resting(tries) for tries in world.loop._tries.values()) and world.loop._tries
    told = [hour for hour, text in arrived if "켜졌어요" in text]
    assert list(world.paper.outbox()) == [] and len(told) < (55 if is_on else 50)
    if is_on:
        assert told[-1] == last_on_hour and "지난 글" not in arrived[-1][1]
    else:
        assert told[-1] < 48 and all("지금 풀려 있어요" in text for hour, text in arrived if hour > 6 and "켜졌어요" in text)
        assert sum("긴급 정지가 풀렸어요" in text for _, text in arrived) == 1


def _slowed_to_a_day(world: World, monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], list[str], Any]:
    """자정 직후부터 보내기가 막혀 하루마다로 늦춘 정지의 글을 만든다."""
    start = NOW + timedelta(hours=16, minutes=5)  # 한국 시각 00:05
    world.now, world.seconds = start, 0.0
    monkeypatch.setattr(telegram_folder, "time", SimpleNamespace(time_ns=lambda: int(world.now.timestamp()) * 10**9))
    halt(world.halt_file, reason="desktop", now=start)
    world.loop.halt_round()
    arrived, blocked = [], ["켜졌어요", "막힌"]

    def send(text: str, **more: Any) -> None:
        if "켜졌어요" in text:
            arrived.append(world.seconds)
        if any(word in text for word in blocked):
            raise TelegramMaybeSent("no answer")

    monkeypatch.setattr(world.bot, "send_text", send)

    def at(seconds: float) -> None:
        world.now, world.seconds = start + timedelta(seconds=seconds), seconds
        world.loop.step()

    for minutes in range(0, 48 * 60, 6):
        at(minutes * 60.0)
        (tries,) = world.loop._tries.values()
        if tries.day_slowed_at is not None:
            break
    assert tries.day_slowed_at == world.seconds
    assert tries.not_before == world.seconds + timedelta(days=1).total_seconds()
    return arrived, blocked, at


@pytest.mark.parametrize("other", ["outbox", "reply", "chat", "agents"])
def test_a_text_that_goes_through_hurries_a_day_slow_halt(world: World, monkeypatch: pytest.MonkeyPatch, other: str) -> None:
    """보내기가 되살아나 다른 글이 하나라도 가면 하루마다로 늦춘 정지의 글도 곧 간다. 실패한 글은 당기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    from roboframework.notify.telegram import ChatMessage, MessageContent

    arrived, blocked, at = _slowed_to_a_day(world, monkeypatch)
    before, now = len(arrived), world.seconds
    world.loop._reply("막힌 답")
    at(now + 10)
    assert len(arrived) == before
    blocked.clear()
    if other == "outbox":
        world.paper.post_text("알림")
    elif other == "reply":
        world.loop._reply("답")
    elif other == "chat":
        world.loop.answer_chat(ChatMessage(
            update_id=5, message_id=5, sent_at=world.now, text="안녕", content=MessageContent.TEXT, sender_id=CHAT, private=True,
            forwarded=False, edited=False))  # fmt: skip
    else:
        world.loop._agents = SimpleNamespace(send_one=lambda bot: bot.send_text("요약") and None)  # type: ignore[assignment]
        world.loop._receiver = SimpleNamespace(show_notice=lambda: False)  # type: ignore[assignment]
        world.loop.agents_round()
        world.loop._agents = world.loop._receiver = None
    at(now + 20)
    assert len(arrived) == before + 1 and list(world.paper.outbox()) == []


def test_a_halt_text_that_alone_keeps_failing_is_not_hurried_often(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """다른 글은 늘 가는데 정지의 글만 보냈는지 모르는 실패를 내면, 당기는 사이가 점점 길어져 하루에 한 번으로 돌아간다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    arrived, _, at = _slowed_to_a_day(world, monkeypatch)
    before, now = len(arrived), world.seconds
    for minutes in range(0, 4 * 24 * 60, 5):
        world.paper.post_text("알림")
        at(now + minutes * 60.0)
    more = arrived[before:]
    gaps = [later - earlier for earlier, later in itertools.pairwise(more)]
    assert more[0] <= now + 300 and gaps == sorted(gaps) and gaps[0] >= 3600 and gaps[-1] >= 86400 and len(more) <= 9


def test_a_resting_halt_text_does_not_hold_the_agents_desk(world: World) -> None:
    """늦춘 정지의 글이 다음 때를 기다리는 동안 에이전트의 창구가 돈다. 그 밖의 남은 글이 있으면 앞처럼 기다린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    asked = []
    world.loop._agents = SimpleNamespace(send_one=lambda bot: asked.append(world.seconds))  # type: ignore[assignment]
    world.loop._receiver = SimpleNamespace(show_notice=lambda: False)  # type: ignore[assignment]
    world.paper.post_text("정지", halts={"paper": True})
    world.loop.agents_round()
    assert asked == []
    (item,) = world.paper.outbox()
    tries = world.loop._tries_of(item)
    tries.maybe_sent, tries.not_before = 10, world.seconds + 60
    world.loop.agents_round()
    assert asked == []
    tries.is_slow_halt = True
    world.loop.agents_round()
    assert len(asked) == 1
    world.seconds += 61
    world.loop.agents_round()
    assert len(asked) == 1
    tries.not_before = world.seconds + 60
    world.paper.post_text("알림")
    world.loop.agents_round()
    assert len(asked) == 1


@pytest.mark.parametrize("live", [False, True])
def test_a_stop_that_was_told_is_not_told_after_every_command(tmp_path: Path, live: bool) -> None:
    """이미 알린 앱의 정지는 /halt를 여러 번 보내도, 다시 켜져도 다시 알리지 않는다. 풀렸다가 앱에서 다시 켠 것은 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path, live=live)
    world.start(live=live)
    files = [world.halt_file, world.live_halt] if live else [world.halt_file]
    for path in files:
        halt(path, reason="desktop: 하나", now=NOW)
    assert len(world.turn()) == len(files)
    for _ in range(3):
        world.say("/halt")
        assert world.turn() == []
        world.start(live=live)
        assert world.turn() == []
    for path in files:
        resume(path)
        halt(path, reason="desktop: 둘째", now=NOW + timedelta(hours=1))
    world.say("/halt")
    texts = world.turn()
    assert len(texts) == len(files) and all("둘째" in text for text in texts)


def test_a_state_that_cannot_be_looked_at_is_not_sent_as_true(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """보내는 때의 상태를 보지 못하면 글만 보내지 않고 그렇다고 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world.paper.post_text("켜짐", halts={"paper": True})
    monkeypatch.setattr(halt_watch, "halt_state", lambda path: None)
    world.loop.step()
    assert "볼 수 없어요" in world.texts()[-1]
    world.paper.post_text("켜짐", halts={"paper": True})
    monkeypatch.setattr(world.loop._halts, "now_text", _down)
    world.loop.step()
    assert "/status" in world.texts()[-1]


@pytest.mark.parametrize("live", [False, True])
def test_a_lost_answer_is_told_by_the_watch(tmp_path: Path, live: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """/halt와 /resume의 답을 보내지 못했으면 답한 것으로 적지 않고 알림이 간다. 보낼 함에도 두지 못한 때도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path, live=live)
    world.start(live=live)
    count = 2 if live else 1
    with monkeypatch.context() as patch:
        patch.setattr(world.bot, "send_text", _down)
        world._receive([_command("/halt")])
    texts = world.turn()
    assert len(texts) == count and all("켜졌어요" in text for text in texts)
    with monkeypatch.context() as patch:
        world.loop._send_after = world.seconds + 100
        patch.setattr(type(world.paper), "post_text", lambda *given, **more: (_ for _ in ()).throw(OSError(28, "full")))
        world._receive([_command("/resume 모의" if live else "/resume", 71)])
    world.seconds += 200
    (text,) = world.turn()
    assert "풀렸어요" in text


@pytest.mark.parametrize("before", [None, "desktop"])
def test_a_stop_ended_right_after_the_command_is_told(
    world: World, before: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/halt가 켜졌다고 답한 직후, 봇이 보기 전에 풀렸으면 풀렸다고 알린다. 앱이 먼저 켠 정지여도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    if before is not None:
        halt(world.halt_file, reason=before, now=NOW)
    real = world.loop._run_module

    def ended(*given: Any) -> Any:
        result = real(*given)
        world.halt_file.unlink()
        return result

    monkeypatch.setattr(world.loop, "_run_module", ended)
    assert world.say("/halt").startswith("[긴급 정지]")
    (text,) = world.turn()
    assert "풀렸어요" in text


def test_the_answered_state_is_kept_at_once(world: World) -> None:
    """답을 보낸 뒤 봇이 바로 꺼지고 그 사이에 풀려도, 다시 켜진 봇이 풀렸다고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world.say("/halt")
    resume(world.halt_file)
    world.start()
    (text,) = world.turn()
    assert "풀렸어요" in text


@pytest.mark.parametrize("content", ["[1", "[]", '{"paper": {"halted": "yes", "mark": null, "unseen": false}}', "{}extra"])
@pytest.mark.parametrize("is_on", [False, True])
def test_a_lost_record_tells_the_present_state_once(world: World, content: str, is_on: bool) -> None:
    """앞에 알린 것을 읽지 못하면 켜져 있든 꺼져 있든 지금 상태를 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    if is_on:
        halt(world.halt_file, reason="desktop", now=NOW)
    (world.paper.folder / SEEN_FILE_NAME).write_text(content)
    world.start()
    (text,) = world.turn()
    assert ("켜졌어요" if is_on else "지금 꺼져 있어요") in text
    world.start()
    assert world.turn() == []


def test_secrets_in_the_reason_are_hidden(world: World) -> None:
    """까닭의 계좌번호와 키 꼴은 실전의 글과 같은 가리기로 가린다. 잘린 앞부분도 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    key = "Ab1" * 20
    halt(world.halt_file, reason="desktop: 계좌 12345678-01 과 1234-5678-01 " + "가" * 150 + f" {key}", now=NOW)
    (text,) = world.turn()
    assert "12345678" not in text and "1234-5678" not in text and "Ab1" not in text and "(가림)" in text


@pytest.mark.parametrize("feedback", [False, True])
@pytest.mark.parametrize("order", [("app", "resume"), ("app", "halt", "resume")])
def test_resume_says_that_it_ended_an_untold_stop(tmp_path: Path, order: tuple[str, ...], feedback: bool) -> None:
    """앱의 정지와 /resume이 같은 바퀴에 오면 답에 앱의 정지가 있었다고 적는다. 알린 정지면 앞과 같은 답이다.

    @doc: knowledge/semantic/design/Deploy.md#1411-긴급-정지의-켜짐과-풀림을-알리기
    """
    world = World(tmp_path, live=False, feedback=feedback)
    halt(world.halt_file, reason="desktop: 이상함 12345678-01", now=NOW)
    world._receive([_command(f"/{name}", 70 + number) for number, name in enumerate(order) if name != "app"])
    text = world.texts()[-1]
    assert text.startswith("[긴급 정지 끄기]") and "데스크톱 앱에서 켬. 까닭: 이상함 (가림)" in text and not world.halt_file.exists()
    assert world.turn() == []
    halt(world.halt_file, reason="desktop", now=NOW)
    world.turn()
    assert world.say("/resume") == "[긴급 정지 끄기]\nresume ran"
    world._receive([_command("/halt", 80), _command("/resume", 81)])
    assert world.texts()[-1] == "[긴급 정지 끄기]\nresume ran"
