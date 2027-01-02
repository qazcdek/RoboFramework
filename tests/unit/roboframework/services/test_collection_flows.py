"""시세 밖 자료의 날마다 갱신(8.8)을 가짜 시계와 가짜 수집으로 본다. 실제 시세는 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.services.collection import BreakPoint, CollectionLoop
from roboframework.services.collection_flows import (
    DailyFlows,
    FlowsState,
    flows_from_env,
    flows_state_file,
    flows_status_lines,
    read_flows_state,
)
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState
from roboframework.services.telegram_folder import TelegramFolder

EVENING = CollectionJob.DAILY_RAW_KIS
MASTER = CollectionJob.MASTER_FILES
JOBS = (MASTER, EVENING)
OK = {"enabled": ["investor"], "results": {"investor": {
    "done": 2700, "failed": [], "finished": True, "stopped": None, "windows": 2700, "added": 30, "confirmed": 900,
    "stale": 0, "dropped": 0, "universe_partial": False}}}


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    """2026년 12월의 한국 시각. 14일이 월요일이다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    return datetime(2026, 12, day, hour, minute, tzinfo=Market.KR.timezone)


class World:
    """시계, 부른 수집과 갱신의 기록. 기다리면 시계가 가고 끝 시각이 되면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """

    def __init__(self, tmp_path: Path, now: datetime, *, flows: bool = True) -> None:
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir()
        self.telegram_dir = tmp_path / "telegram"
        self.telegram_dir.mkdir()
        self.now = now
        self.flows = flows
        self.calls: list[tuple[str, datetime]] = []
        self.actions: dict[str, Callable[[], Any]] = {}
        self.flow_reports: list[Mapping[str, Any] | Exception] = []
        self.flow_minutes = 12

    def run(self, until: datetime, jobs: tuple[CollectionJob, ...] = JOBS) -> None:
        """서비스를 새로 켜서 until까지 돌린다."""
        world = self

        class Stop(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                world.now += timedelta(seconds=timeout or 0)
                if world.now >= until:
                    self.set()
                return self.is_set()

        break_point = BreakPoint(Stop())
        self.break_point = break_point

        def make(job: CollectionJob) -> Callable[[], str | None]:
            def call() -> str | None:
                self.calls.append((job.value, self.now))
                return self.actions.get(job.value, lambda: None)()

            return call

        def run_flows() -> Mapping[str, Any]:
            self.calls.append(("flows", self.now))
            # 1분마다 요청을 보내는 것처럼 시계를 보내며 끊는 곳을 거친다.
            for _ in range(self.flow_minutes):
                break_point.check()
                self.now += timedelta(minutes=1)
            report = self.flow_reports.pop(0) if self.flow_reports else OK
            if isinstance(report, Exception):
                raise report
            return report

        state = CollectionState(self.data_dir)
        flows = DailyFlows(self.data_dir, ("investor",), run_flows, state, jobs, telegram_dir=self.telegram_dir,
                           clock=lambda: self.now) if self.flows else None
        CollectionLoop({job: make(job) for job in jobs}, state, break_point, clock=lambda: self.now,
                       flows=flows).run()

    def caught_up(self, evening: datetime, master: datetime | None = None, flows: datetime | None = None) -> None:
        """그 예정 시각들까지는 이미 마쳤다고 적는다(켜자마자 지난 것을 하지 않게)."""
        state = CollectionState(self.data_dir)
        state.put(EVENING, replace(state.job(EVENING), completed_slot=evening))
        if master is not None:
            state.put(MASTER, replace(state.job(MASTER), completed_slot=master))
        if flows is not None:
            DailyFlows(self.data_dir, ("investor",), lambda: OK, state, JOBS, clock=lambda: self.now)._put(
                FlowsState(completed_slot=flows))

    def times(self, name: str) -> list[datetime]:
        return [moment for called, moment in self.calls if called == name]

    def notices(self) -> list[str]:
        return [item.content["text"] for item in TelegramFolder(self.telegram_dir).outbox()]


def _fail(name: str = "TRANSIENT") -> Callable[[], str | None]:
    def fail() -> str | None:
        raise RuntimeError(name)

    return fail


def test_setting_reads_the_names_and_is_off_when_empty() -> None:
    """비었으면 꺼짐(빈 튜플), 이름은 FLOW_ORDER 차례, 모르는 이름은 변수 이름을 담은 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    assert flows_from_env({}) == ()
    assert flows_from_env({"ROBOFRAMEWORK_DAILY_FLOWS": " "}) == ()
    assert flows_from_env({"ROBOFRAMEWORK_DAILY_FLOWS": "off"}) == ()
    assert flows_from_env({"ROBOFRAMEWORK_DAILY_FLOWS": "credit,investor"}) == ("investor", "credit")
    assert flows_from_env({"ROBOFRAMEWORK_DAILY_FLOWS": "all"}) == ("investor", "short_sale", "credit", "loan")
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_DAILY_FLOWS"):
        flows_from_env({"ROBOFRAMEWORK_DAILY_FLOWS": "prices"})


def test_off_is_the_same_as_before(tmp_path: Path) -> None:
    """끄면 부르는 차례와 state.json이 앞과 바이트까지 같고 flows.json을 만들지 않는다. 켜도 state.json은 같다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()
    off = World(tmp_path / "off", kst(14, 11), flows=False)
    on = World(tmp_path / "on", kst(14, 11))
    on.flow_minutes = 0
    for world in (off, on):
        world.caught_up(kst(11, 20, 30), kst(13, 12))
        world.run(kst(16, 12))
    state = "services/collection/state.json"
    assert (off.data_dir / state).read_bytes() == (on.data_dir / state).read_bytes()
    assert [c for c in on.calls if c[0] != "flows"] == off.calls
    assert not flows_state_file(off.data_dir).exists()
    # 켜자마자 지난 금요일 것을 받고, 그 뒤로는 저녁 일봉마다 한 번이다.
    assert on.times("flows") == [kst(14, 11), kst(14, 20, 30), kst(15, 20, 30)]


def test_runs_once_after_the_evening_bars_of_the_slot(tmp_path: Path) -> None:
    """저녁 일봉을 마친 뒤 한 번만, 주말에는 하지 않고, 다시 켜도 마친 예정 시각은 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(18, 20))
    world.caught_up(kst(17, 20, 30), kst(18, 12), kst(17, 20, 30))
    world.run(kst(21, 0))  # 금요일 저녁부터 월요일 새벽까지
    assert world.times("flows") == [world.times(EVENING.value)[0]]
    assert world.times("flows")[0] == kst(18, 20, 30)
    world.run(kst(21, 12))
    assert len(world.times("flows")) == 1
    state = read_flows_state(world.data_dir)
    assert state.completed_slot == kst(18, 20, 30) and state.problem is None
    assert state.results["investor"]["added"] == 30


def test_waits_for_the_evening_bars_and_skips_the_target_hours(tmp_path: Path) -> None:
    """저녁 일봉이 밤새 실패해 아침 07:10에야 끝나면, 06:30~09:00을 비켜 09:00에 받는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12), kst(11, 20, 30))
    world.actions[EVENING.value] = _fail()
    world.run(kst(15, 7, 5))
    assert world.times("flows") == []
    world.actions.pop(EVENING.value)
    world.run(kst(15, 10))
    assert world.times(EVENING.value)[-1] == kst(15, 7, 5)
    assert world.times("flows") == [kst(15, 9)]


def test_flows_are_cut_when_the_target_hours_come(tmp_path: Path) -> None:
    """06:30이 오면 요청 사이에서 끊고, 09:00 뒤에 다시 받는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(15, 6, 25))
    world.caught_up(kst(14, 20, 30), kst(14, 12), kst(11, 20, 30))
    world.run(kst(15, 9, 30))
    assert world.times("flows") == [kst(15, 6, 25), kst(15, 9)]
    assert read_flows_state(world.data_dir).completed_slot == kst(14, 20, 30)


def test_flows_yield_to_a_job_that_comes_due(tmp_path: Path) -> None:
    """받는 중에 다른 수집(12시의 테마·업종 파일)이 할 때가 되면 끊고 그것을 먼저 한 뒤 다시 받는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(15, 11, 55))
    world.caught_up(kst(14, 20, 30), kst(14, 12), kst(11, 20, 30))
    world.run(kst(15, 12, 30))
    assert world.calls[:3] == [("flows", kst(15, 11, 55)), (MASTER.value, kst(15, 12)), ("flows", kst(15, 12))]
    assert read_flows_state(world.data_dir).completed_slot == kst(14, 20, 30)


def test_failures_are_kept_and_told_once_a_day(tmp_path: Path) -> None:
    """끝나지 못하면 2시간 뒤에 다시 하고, 이어서 두 번째부터 하루에 한 번만 알린다. 마치면 수를 되돌린다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12), kst(11, 20, 30))
    stopped = {"enabled": ["investor"], "results": {"investor": {**OK["results"]["investor"], "stopped": "AUTH"}}}
    world.flow_reports = [{"enabled": ["investor"], "error": "StorageError"}, stopped, RuntimeError("boom"),
                          RuntimeError("boom")]
    world.run(kst(15, 5, 0))
    assert world.times("flows") == [kst(14, 20, 30), kst(14, 22, 42), kst(15, 0, 54), kst(15, 3, 6)]
    state = read_flows_state(world.data_dir)
    assert state.failures == 4 and state.problem == "RuntimeError"
    # 14일에 한 번. 15일 새벽의 것은 07시까지 미룬다(마지막 글로 바꿈).
    assert world.notices() == ["[수집] 시세 밖 자료를 2번 이어서 받지 못했다: investor AUTH"]
    assert state.pending_alert == "[수집] 시세 밖 자료를 4번 이어서 받지 못했다: RuntimeError"
    assert state.alerted_on is not None and state.alerted_on.isoformat() == "2026-12-14"
    world.flow_reports = [RuntimeError("boom")]
    world.run(kst(15, 12))  # 다시 켬: 기다리지 않고 바로, 그 뒤 09:00에 마침
    assert world.times("flows")[4:] == [kst(15, 5), kst(15, 9)]
    assert world.notices()[1:] == ["[수집] 시세 밖 자료를 5번 이어서 받지 못했다: RuntimeError"]  # 07시에 한 번
    state = read_flows_state(world.data_dir)
    assert (state.failures, state.problem) == (0, None)


def test_failed_symbols_alone_finish_the_day(tmp_path: Path) -> None:
    """실패한 종목만 있으면 마친 것으로 보고 수를 남긴다(다음 날 다시 묻는다).

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12), kst(11, 20, 30))
    world.flow_reports = [{"enabled": ["investor"], "results": {"investor": {
        **OK["results"]["investor"], "failed": ["000001", "000002"]}}}]
    world.run(kst(15, 1))
    assert world.times("flows") == [kst(14, 20, 30)]
    assert read_flows_state(world.data_dir).results["investor"]["failed"] == ["000001", "000002"]
    lines = flows_status_lines(world.data_dir, ("investor",))
    assert lines[1] == "[시세 밖 자료] 켬 (투자자별 매매)"
    assert lines[-1] == "  투자자별 매매: 더한 판 30, 같은 값 900, 실패한 종목 2"


def test_unreadable_or_unwritable_state_does_not_stop_the_service(tmp_path: Path, monkeypatch) -> None:
    """flows.json이 깨졌으면 빈 상태로 시작하고, 쓰지 못해도 서비스는 계속한다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    path = flows_state_file(world.data_dir)
    path.write_text("{broken")
    assert read_flows_state(world.data_dir).completed_slot is None
    from roboframework.services import collection_flows

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(collection_flows, "write_json", full)
    world.run(kst(14, 22))
    # 지난 금요일 것(켜자마자)과 오늘 것. 쓰지 못해도 기억한 값으로 계속한다.
    assert world.times("flows") == [kst(14, 20), kst(14, 20, 30)]


def test_night_alerts_wait_until_seven(tmp_path: Path) -> None:
    """새벽(07시 앞)에 알릴 때가 되면 07시까지 미뤄 한 번 보낸다. 그사이 마치면 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(15, 0, 30))
    world.caught_up(kst(14, 20, 30), kst(14, 12), kst(11, 20, 30))
    world.flow_reports = [RuntimeError("boom")] * 3
    world.run(kst(15, 6, 0))
    assert world.notices() == []
    assert read_flows_state(world.data_dir).pending_alert == "[수집] 시세 밖 자료를 3번 이어서 받지 못했다: RuntimeError"
    world.flow_reports = [RuntimeError("boom")]
    world.run(kst(15, 7, 5))
    assert world.notices() == ["[수집] 시세 밖 자료를 4번 이어서 받지 못했다: RuntimeError"]
    assert read_flows_state(world.data_dir).pending_alert is None

    (tmp_path / "b").mkdir()
    other = World(tmp_path / "b", kst(15, 0, 30))
    other.caught_up(kst(14, 20, 30), kst(14, 12), kst(11, 20, 30))
    other.flow_reports = [RuntimeError("boom")] * 3
    other.run(kst(15, 6, 0))
    other.run(kst(15, 7, 5))  # 06:00의 다시 하기에서 마침
    assert other.notices() == [] and read_flows_state(other.data_dir).pending_alert is None


def test_many_failed_symbols_do_not_finish(tmp_path: Path) -> None:
    """실패한 종목이 자료마다 5%를 넘으면 끝나지 못한 것으로 보고 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12), kst(11, 20, 30))
    many = [f"{n:06d}" for n in range(200)]
    world.flow_reports = [{"enabled": ["investor"], "results": {"investor": {
        **OK["results"]["investor"], "done": 2500, "failed": many}}}]
    world.run(kst(14, 22))
    state = read_flows_state(world.data_dir)
    assert state.problem == "investor 실패한 종목 200/2700" and state.completed_slot == kst(11, 20, 30)


def test_status_shows_waiting_for_the_evening_bars(tmp_path: Path) -> None:
    """받을 때가 왔는데 그 저녁 일봉을 아직 마치지 않았으면 status가 "저녁 일봉을 기다림"을 보인다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(14, 20))
    world.caught_up(kst(11, 20, 30), kst(14, 12), kst(11, 20, 30))
    lines = flows_status_lines(world.data_dir, ("investor",), enabled_jobs=JOBS, now=kst(14, 21))
    assert "  저녁 일봉을 기다림(2026-12-14 20:30 KST 예정분)" in lines
    assert not any("기다림" in line for line in flows_status_lines(world.data_dir, ("investor",),
                                                                  enabled_jobs=(MASTER,), now=kst(14, 21)))


def test_alert_after_seven_clears_the_pending_one(tmp_path: Path) -> None:
    """06:59에 미뤄 둔 알림이 남은 채 07시 뒤의 실패가 먼저 알리면, 미뤄 둔 글을 비워 그날 두 번 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    world = World(tmp_path, kst(15, 7, 1))
    state = CollectionState(world.data_dir)
    flows = DailyFlows(world.data_dir, ("investor",), lambda: OK, state, JOBS, telegram_dir=world.telegram_dir,
                       clock=lambda: world.now)
    flows._put(FlowsState(problem="RuntimeError", failures=3,
                          pending_alert="[수집] 시세 밖 자료를 3번 이어서 받지 못했다: RuntimeError"))
    flows._put(flows._alert(replace(flows.state, failures=4), world.now))
    assert flows.state.pending_alert is None
    world.now = kst(15, 7, 2)
    flows._send_pending(world.now)
    assert world.notices() == ["[수집] 시세 밖 자료를 4번 이어서 받지 못했다: RuntimeError"]

    # 옛 판이 비우지 않고 남긴 상태(그날 이미 알림)를 만나도 보내지 않고 비운다.
    flows._put(replace(flows.state, pending_alert="[수집] 남은 글"))
    flows._send_pending(kst(15, 8))
    assert len(world.notices()) == 1 and flows.state.pending_alert is None
