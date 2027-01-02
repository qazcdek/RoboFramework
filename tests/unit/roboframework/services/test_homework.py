"""숙제 서비스의 단위 테스트. 시계와 run_week는 가짜이고, 숙제 폴더는 진짜 HomeworkBook이다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.experiments.homework import HomeworkBook, HomeworkPlan, week_of
from roboframework.market import Market
from roboframework.services.cli import main
from roboframework.services.collection_state import DataFolderLock
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.homework import (
    COMPUTE_LOCK_NAME,
    COMPUTE_WANTED_NAME,
    ComputeLock,
    compute_lock_text,
    HomeworkBookings,
    HomeworkInUseError,
    HomeworkLock,
    HomeworkLoop,
    HomeworkSettings,
    HomeworkState,
    describe_homework,
    executor_cannot_open,
    homework_window,
    is_homework_running,
    pause_reason,
)

KST = Market.KR.timezone
SCHEDULE = {"weekday": "saturday", "start": "01:00", "end_weekday": "sunday", "end": "22:00"}
PLAN = {
    "format": "roboframework.homework-plan",
    "format_version": 1,
    "revision": 1,
    "weekly": {"screenings": 1, "variants": 3, "alpha_slots": 1},
    "screening": {
        "alphas": 10,
        "sources": {"public_list": 0.5, "variation": 0.5},
        "target": {"name": "forward_return", "params": {"horizon_days": 20}},
        "make_pairs": True,
        "explore_rate": 0.05,
        "level": 1,
    },
    "variants": {
        "width": "small",
        "kinds": {"hyperparameter": 0.4, "features": 0.3, "training": 0.2, "architecture": 0.1},
        "architectures": ["rank_linear_with_average", "boosted_trees", "small_cnn"],
        "fallback": "/experiments/base.json",
    },
    "schedule": SCHEDULE,
    "budget": {"max_hours": 30, "workers": 1, "max_memory_gb": 8},
    "review_weeks": 4,
}


def kst(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """2027년의 한국 시각. 1월 9일이 토요일(2027-W01)이다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    return datetime(2027, month, day, hour, minute, tzinfo=KST)


class World:
    """가짜 시계와 가짜 run_week. 기다리면 시계가 가고, 끝 시각이 되면 멈춘다.

    할 일마다 걸리는 시간(`hours`)만큼 시계를 옮기고 done으로 적는다. `kill_at`의 할 일을
    시작하면 꺼진 것처럼 running으로 남기고 돌아온다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, folder: Path, now: datetime) -> None:
        self.now = now
        self.book = HomeworkBook(folder)
        self.book.save_plan(HomeworkPlan.from_json(json.dumps(PLAN)))
        self.hours: dict[str, float] = {}
        self.kinds: dict[str, str] = {}
        self.started: list[tuple[str, datetime]] = []
        self.runs: list[str] = []
        self.kill_at: str | None = None
        # 서비스가 기다릴 때마다(시계를 옮기기 전에) 부른다. 잠금을 밖에서 보는 시험이 쓴다.
        self.watch: Callable[[], None] | None = None

    def tasks(self, **hours: float) -> None:
        """다음에 정할 주의 할 일과 걸리는 시간."""
        self.hours = hours

    def plan(self, week: str) -> None:
        if week in self.book.weeks():
            return
        tasks = [{"id": name, "kind": self.kinds.get(name, "variant")} for name in self.hours]
        self.book.begin_week(week, {"plan_revision": 1, "tasks": tasks})

    def run(
        self, week: str, should_stop: Callable[[], bool], *, ends_at: datetime | None = None
    ) -> Any:
        self.runs.append(week)
        booked = "-B" in week
        for task in self.book.week(week).tasks["tasks"]:
            name = task["id"]
            status = self.book.week(week).status(name)
            if status in ("done", "failed", "skipped"):
                continue
            if booked and ends_at is not None and self.now >= ends_at:
                self.book.update(week, name, status="skipped", reason="the booking is over")
                continue
            if not booked and week_of(self.now) != week:
                self.book.update(week, name, status="skipped")
                continue
            if should_stop():
                break
            if status == "running":
                # 숙제 설계 10절: 꺼지는 동안 돌던 것은 한 번만 다시 한다.
                self.book.update(week, name, retries=1)
            self.started.append((name, self.now))
            self.book.update(week, name, status="running")
            if name == self.kill_at:
                self.kill_at = None
                return self.book.week(week)
            seconds = self.hours.get(name, 1) * 3600
            self.now += timedelta(seconds=seconds)
            self.book.update(week, name, status="done", seconds=seconds)
        return self.book.week(week)

    def loop(self, until: datetime, stop: threading.Event | None = None) -> None:
        """서비스를 새로 켜서 until까지 돌린다."""
        world = self

        class Stop(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                if world.watch is not None:
                    world.watch()
                world.now += timedelta(seconds=timeout or 0)
                if world.now >= until:
                    self.set()
                return self.is_set()

        self.stop = stop or Stop()
        HomeworkLoop(self, self.stop, clock=lambda: self.now).run()

    def start_times(self) -> dict[str, datetime]:
        """할 일마다 처음 시작한 시각."""
        found: dict[str, datetime] = {}
        for name, moment in self.started:
            found.setdefault(name, moment)
        return found


@pytest.mark.parametrize(
    ("now", "window"),
    [
        (kst(1, 9, 0, 59), (kst(1, 9, 1), kst(1, 10, 22))),
        (kst(1, 9, 1), (kst(1, 9, 1), kst(1, 10, 22))),
        (kst(1, 10, 21, 59), (kst(1, 9, 1), kst(1, 10, 22))),
        (kst(1, 10, 22), (kst(1, 16, 1), kst(1, 17, 22))),
        (kst(1, 13, 9), (kst(1, 16, 1), kst(1, 17, 22))),
    ],
)
def test_window(now: datetime, window: tuple[datetime, datetime]) -> None:
    """지금을 담은 창, 창 밖이면 다음 창이다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    assert homework_window(SCHEDULE, now) == window


def test_week_runs_in_the_window_and_skips_the_noon_collection(tmp_path: Path) -> None:
    """토 01:00에 시작하고, 11:30~12:30에는 새로 시작하지 않으며, 마친 주를 적는다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    world = World(tmp_path, kst(1, 8, 22))
    world.tasks(a=4, b=4, c=3, d=4)

    world.loop(kst(1, 11, 9))

    # c가 12:00에 끝나지만 d는 12:30까지 시작하지 않는다.
    assert world.start_times() == {
        "a": kst(1, 9, 1),
        "b": kst(1, 9, 5),
        "c": kst(1, 9, 9),
        "d": kst(1, 9, 12, 30),
    }
    assert HomeworkState(tmp_path).last_finished_week == "2027-W01"
    assert world.runs == ["2027-W01", "2027-W01"]


def test_running_task_is_not_cut_at_noon_or_at_the_end(tmp_path: Path) -> None:
    """돌던 할 일은 쉬는 때와 끝 시각을 넘겨도 끝까지 하고, 다음 할 일은 다음 창까지 미룬다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    world = World(tmp_path, kst(1, 10, 15))
    # 지난 주에 같은 종류를 7시간 걸려 마쳤다. 남은 시간이 그보다 짧으면 시작하지 않는다.
    old = {"plan_revision": 1, "tasks": [{"id": "old", "kind": "variant"}]}
    world.book.begin_week("2026-W53", old)
    world.book.update("2026-W53", "old", status="done", seconds=7 * 3600)
    world.tasks(a=2, b=2, c=1)

    world.loop(kst(1, 11, 9))

    # 15:00에 남은 시간은 7시간이라 a를 시작하고, 17:00에는 5시간이라 b를 시작하지 않는다.
    assert world.start_times() == {"a": kst(1, 10, 15)}
    assert world.book.week("2027-W01").status("b") == "skipped"
    assert world.book.week("2027-W01").status("c") == "skipped"


def test_last_hours_take_only_tasks_known_to_fit(tmp_path: Path) -> None:
    """끝 시각 앞 6시간에는 마친 적이 없는 종류를 시작하지 않고, 짧다고 알려진 것은 시작한다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    world = World(tmp_path, kst(1, 10, 17))
    old = {"plan_revision": 1, "tasks": [{"id": "old", "kind": "screening"}]}
    world.book.begin_week("2026-W53", old)
    world.book.update("2026-W53", "old", status="done", seconds=3600)
    world.kinds = {"short": "screening", "new": "alpha"}
    world.tasks(short=1, new=1)

    world.loop(kst(1, 10, 21))

    assert list(world.start_times()) == ["short"]
    assert pause_reason(world.book, "2027-W01", world.now) is not None


def test_stopped_service_resumes_the_task_it_was_running(tmp_path: Path) -> None:
    """돌던 할 일 중에 꺼지면 running으로 남고, 다시 켜면 그 할 일부터 이어 하고 주를 마친다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """
    world = World(tmp_path, kst(1, 9, 2))
    world.tasks(a=1, b=1, c=1)
    world.kill_at = "b"
    stop = threading.Event()
    original = world.run

    def run_and_stop(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        found = original(week, should_stop, **options)
        stop.set()
        return found

    world.run = run_and_stop  # type: ignore[method-assign]
    world.loop(kst(1, 9, 3), stop)
    assert world.book.week("2027-W01").status("b") == "running"
    assert HomeworkState(tmp_path).last_finished_week is None

    world.run = original  # type: ignore[method-assign]
    world.loop(kst(1, 9, 9))

    assert [name for name, _ in world.started] == ["a", "b", "b", "c"]
    assert world.book.week("2027-W01").progress["b"]["retries"] == 1
    assert HomeworkState(tmp_path).last_finished_week == "2027-W01"


def test_stop_signal_starts_no_new_task(tmp_path: Path) -> None:
    """종료 신호가 있으면 새 할 일을 시작하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """
    world = World(tmp_path, kst(1, 9, 2))
    world.tasks(a=1)
    stop = threading.Event()
    stop.set()

    world.loop(kst(1, 9, 3), stop)

    assert world.started == []


def test_unfinished_last_week_is_closed_on_monday(tmp_path: Path) -> None:
    """주가 끝난 뒤 켜지면 지난 주의 남은 할 일을 skipped로 두고 이어서 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """
    world = World(tmp_path, kst(1, 11, 8))
    world.book.begin_week(
        "2027-W01", {"plan_revision": 1, "tasks": [{"id": "a", "kind": "variant"}]}
    )
    world.book.update("2027-W01", "a", status="running")

    world.loop(kst(1, 11, 9))

    assert world.book.week("2027-W01").status("a") == "skipped"
    assert world.started == []
    assert HomeworkState(tmp_path).last_finished_week == "2027-W01"


def test_without_a_plan_the_service_waits(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """계획이 없으면 아무것도 돌리지 않고 경고를 한 번 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """
    world = World(tmp_path / "other", kst(1, 9, 2))
    world.book = HomeworkBook(tmp_path / "empty")
    world.tasks(a=1)

    world.loop(kst(1, 9, 4))

    assert world.runs == []
    assert caplog.text.count("숙제의 계획이 없어 기다린다") == 1


def _folders(tmp_path: Path) -> dict[str, str]:
    for name in ("data", "journal", "screenings", "homework"):
        (tmp_path / name).mkdir(exist_ok=True)
    (tmp_path / "research.json").write_text("{}")
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data"),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(tmp_path / "journal"),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(tmp_path / "research.json"),
    }


def test_settings_default_to_folders_beside_the_journal(tmp_path: Path) -> None:
    """검사 기록과 숙제 폴더는 기본으로 시도 기록 폴더 옆이고, 키는 필요 없다.

    @doc: knowledge/semantic/design/Deploy.md#121-설정
    """
    settings = HomeworkSettings.from_env(_folders(tmp_path))

    assert settings.screening_dir == tmp_path / "screenings"
    assert settings.homework_dir == tmp_path / "homework"
    assert settings.research_settings == tmp_path / "research.json"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ROBOFRAMEWORK_JOURNAL_DIR", ""),
        ("ROBOFRAMEWORK_JOURNAL_DIR", "relative/journal"),
        ("ROBOFRAMEWORK_RESEARCH_SETTINGS", "/no/such/file.json"),
        ("ROBOFRAMEWORK_HOMEWORK_DIR", "/no/such/folder"),
    ],
)
def test_wrong_settings_name_the_variable(tmp_path: Path, name: str, value: str) -> None:
    """없거나 틀린 경로는 변수 이름을 담은 ValueError이고, run homework는 2로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#121-설정
    """
    environ = {**_folders(tmp_path), name: value}

    with pytest.raises(ValueError, match=name):
        HomeworkSettings.from_env(environ)
    stop = threading.Event()
    stop.set()
    assert main(["run", "homework"], environ=environ, stop=stop) == 2


def test_lock_is_on_the_homework_folder_not_the_data_folder(tmp_path: Path) -> None:
    """숙제는 숙제 폴더에만 잠금을 잡아, 수집이 같은 데이터 폴더의 잠금을 쥘 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    environ = _folders(tmp_path)
    data = tmp_path / "data"

    with HomeworkLock(tmp_path / "homework"):
        assert is_homework_running(tmp_path / "homework")
        with pytest.raises(HomeworkInUseError):
            with HomeworkLock(tmp_path / "homework"):
                pass
        stop = threading.Event()
        stop.set()
        assert main(["run", "homework"], environ=environ, stop=stop) == 3
        assert list(data.iterdir()) == []
        with DataFolderLock(data):
            pass
    assert not is_homework_running(tmp_path / "homework")


def test_status_shows_the_week_the_tasks_and_the_next_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """status는 수집 뒤에 숙제의 지금 주, 할 일마다의 상태, 다음 시작 시각을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    environ = _folders(tmp_path)
    settings = HomeworkSettings.from_env(environ)
    assert "계획이 없음" in describe_homework(settings, datetime.now(UTC))

    book = HomeworkBook(settings.homework_dir)
    book.save_plan(HomeworkPlan.from_json(json.dumps(PLAN)))
    tasks = [{"id": "screen", "kind": "screening"}, {"id": "v1", "kind": "variant"}]
    book.begin_week("2027-W01", {"plan_revision": 1, "tasks": tasks})
    book.update("2027-W01", "screen", status="done", seconds=60)

    text = describe_homework(settings, kst(1, 8, 9))
    assert "숙제 서비스: 꺼져 있음" in text
    assert "계획: 판 1" in text
    assert "이번 주 2027-W01: 할 일 2개 (done 1, pending 1)" in text
    assert "v1 (variant): pending" in text
    assert "다음 시작: 2027-01-09 01:00" in text

    HomeworkState(settings.homework_dir).finish("2027-W01", kst(1, 9, 5))
    assert "다음 시작: 2027-01-16 01:00" in describe_homework(settings, kst(1, 9, 6))

    assert main(["status"], environ=environ) == 0
    out = capsys.readouterr().out
    assert out.index("[테마·업종 파일]") < out.index("[숙제]")
    collection_only = {"ROBOFRAMEWORK_DATA_DIR": environ["ROBOFRAMEWORK_DATA_DIR"]}
    assert main(["status"], environ=collection_only) == 0
    assert "[숙제]" not in capsys.readouterr().out


# ── 예약 ────────────────────────────────────────────────────────────────


def _book(folder: Path, at: datetime) -> str:
    booking, _ = HomeworkBookings(folder).add(at, week_of)
    return booking.name


def test_book_command_writes_names_keeps_one_per_time_and_cancels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """book homework가 회차 이름을 내고, 같은 시각은 새로 적지 않으며, 지운 번호를 다시 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    environ = _folders(tmp_path)
    homework = tmp_path / "homework"

    def book(*argv: str) -> tuple[int, str]:
        code = main(["book", "homework", *argv], environ=environ)
        return code, capsys.readouterr().out.strip()

    assert book("--at", "2027-01-13 09:00") == (0, "2027-W02-B1")
    assert book("--at", "2027-01-14 13:30") == (0, "2027-W02-B2")
    assert book("--at", "2027-01-13 09:00") == (0, "2027-W02-B1")
    assert book("--at", "2027-01-18 09:00") == (0, "2027-W03-B1")
    assert [item.name for item in HomeworkBookings(homework).read()] == [
        "2027-W02-B1",
        "2027-W02-B2",
        "2027-W03-B1",
    ]
    assert HomeworkBookings(homework).read()[0].at == kst(1, 13, 9)

    assert book("--cancel", "2027-W02-B2") == (0, "2027-W02-B2")
    assert book("--cancel", "2027-W02-B2")[0] == 2
    assert book("--at", "2027-01-15 09:00") == (0, "2027-W02-B2")
    HomeworkState(homework).finish_booking("2027-W02-B2", kst(1, 15, 10))
    book("--cancel", "2027-W02-B2")
    assert book("--at", "2027-01-16 09:00") == (0, "2027-W02-B3")


@pytest.mark.parametrize("at", ["2027-01-13", "2027-13-01 09:00", "tomorrow", "2027-01-13T09:00"])
def test_book_command_with_a_wrong_time_exits_two(
    tmp_path: Path, at: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """시각의 모양이 틀리거나 설정이 틀리면 2로 끝나고 아무것도 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    environ = _folders(tmp_path)

    assert main(["book", "homework", "--at", at], environ=environ) == 2
    assert HomeworkBookings(tmp_path / "homework").read() == ()
    assert main(["book", "homework", "--at", "2027-01-13 09:00"], environ={}) == 2
    with pytest.raises(SystemExit) as raised:
        main(["book", "homework"], environ=environ)
    assert raised.value.code == 2


def test_past_booking_runs_at_once_outside_the_window_and_only_once(tmp_path: Path) -> None:
    """지난 예약은 주말 창 밖이어도 바로 돌고, 끝난 예약은 다시 켜도 다시 돌리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    world = World(tmp_path, kst(1, 13, 9))
    world.tasks(a=1, b=1)
    name = _book(tmp_path, kst(1, 13, 8))

    world.loop(kst(1, 13, 12))

    assert name == "2027-W02-B1"
    assert world.start_times() == {"a": kst(1, 13, 9), "b": kst(1, 13, 10)}
    assert world.runs == [name]
    assert HomeworkState(tmp_path).finished_bookings == (name,)
    assert HomeworkState(tmp_path).last_finished_week is None

    world.loop(kst(1, 13, 15))

    assert world.runs == [name]


def test_booking_waits_for_its_time_and_for_the_noon_collection(tmp_path: Path) -> None:
    """예약 시각까지 기다리고, 11:30~12:30에는 새 할 일을 시작하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    world = World(tmp_path, kst(1, 13, 9))
    world.tasks(a=1, b=1)
    _book(tmp_path, kst(1, 13, 10, 30))

    world.loop(kst(1, 13, 15))

    assert world.start_times() == {"a": kst(1, 13, 10, 30), "b": kst(1, 13, 12, 30)}


def test_booking_goes_before_the_week(tmp_path: Path) -> None:
    """예약 시각이 되면 주 회차는 돌던 할 일을 마친 뒤 멈추고, 예약을 먼저 한 뒤 이어 한다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    world = World(tmp_path, kst(1, 9, 1))
    world.tasks(a=1, b=1)
    name = _book(tmp_path, kst(1, 9, 1, 30))

    world.loop(kst(1, 9, 9))

    # 할 일 사이마다 서비스는 1분 쉬고 다시 고른다.
    assert world.started == [
        ("a", kst(1, 9, 1)),
        ("a", kst(1, 9, 2, 1)),
        ("b", kst(1, 9, 3, 1)),
        ("b", kst(1, 9, 4, 2)),
    ]
    assert world.runs[:3] == ["2027-W01", name, "2027-W01"]
    assert world.book.week(name).status("b") == "done"
    assert HomeworkState(tmp_path).finished_bookings == (name,)
    assert HomeworkState(tmp_path).last_finished_week == "2027-W01"


def test_booking_past_its_end_skips_what_is_left(tmp_path: Path) -> None:
    """예약의 끝(예약 시각 + max_hours)이 지나면 남은 할 일을 건너뛰고 끝난 예약으로 적는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    world = World(tmp_path, kst(1, 14, 15))
    world.tasks(a=1, b=1)
    started = _book(tmp_path, kst(1, 13, 8))
    never = _book(tmp_path, kst(1, 13, 9))
    world.plan(started)
    world.book.update(started, "a", status="done", seconds=3600)

    world.loop(kst(1, 14, 16))

    assert world.started == []
    assert world.book.week(started).status("b") == "skipped"
    assert never not in world.book.weeks()
    assert HomeworkState(tmp_path).finished_bookings == (started, never)


def test_cancelled_booking_stops_after_the_running_task(tmp_path: Path) -> None:
    """도는 중에 예약을 지우면 돌던 할 일을 마친 뒤 멈추고 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    world = World(tmp_path, kst(1, 13, 9))
    world.tasks(a=1, b=1)
    name = _book(tmp_path, kst(1, 13, 9))
    original = world.book.update

    def update(week: str, task_id: str, **fields: Any) -> None:
        original(week, task_id, **fields)
        if task_id == "a" and fields.get("status") == "done":
            HomeworkBookings(tmp_path).cancel(name)

    world.book.update = update  # type: ignore[method-assign]
    world.loop(kst(1, 13, 15))

    assert [task for task, _ in world.started] == ["a"]
    assert world.book.week(name).status("b") == "pending"


def test_status_shows_the_bookings(tmp_path: Path) -> None:
    """status는 예약마다 이름, 시각, 상태와 정했으면 할 일의 수를 적는다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    environ = _folders(tmp_path)
    settings = HomeworkSettings.from_env(environ)
    homework = settings.homework_dir
    book = HomeworkBook(homework)
    book.save_plan(HomeworkPlan.from_json(json.dumps(PLAN)))
    assert "예약: 없음" in describe_homework(settings, kst(1, 13, 9))

    done = _book(homework, kst(1, 12, 9))
    due = _book(homework, kst(1, 13, 8))
    later = _book(homework, kst(1, 14, 9))
    book.begin_week(due, {"plan_revision": 1, "tasks": [{"id": "a"}, {"id": "b"}]})
    book.update(due, "a", status="done")
    HomeworkState(homework).finish_booking(done, kst(1, 12, 12))

    text = describe_homework(settings, kst(1, 13, 9))

    assert f"{done}: 2027-01-12 09:00 (한국 시각), 끝남" in text
    assert f"{due}: 2027-01-13 08:00 (한국 시각), 할 차례, 할 일 1/2개 끝남" in text
    assert f"{later}: 2027-01-14 09:00 (한국 시각), 기다림" in text


def test_week_waits_while_the_executor_holds_the_compute_lock(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """제안 실행기가 계산 잠금을 쥐고 있으면 할 일을 시작하지 않고 기다리며, 돌리는 동안은 숙제가 쥔다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    world = World(tmp_path, kst(1, 9, 0, 58))
    world.tasks(a=1)
    executor = ComputeLock(tmp_path)
    assert executor.acquire()
    world.loop(kst(1, 9, 3))
    assert world.started == []
    assert caplog.text.count("제안 실행기가 계산 잠금을 쥐고 있어 기다린다") == 1
    executor.release()

    held: list[bool | None] = []
    original = world.run

    def run_and_look(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        held.append(ComputeLock(tmp_path).held_by_other())
        return original(week, should_stop, **options)

    world.run = run_and_look  # type: ignore[method-assign]
    world.loop(kst(1, 9, 6))
    assert world.start_times()["a"] == kst(1, 9, 3)
    assert held and held[0] is True
    assert ComputeLock(tmp_path).held_by_other() is False


def _seen(world: World, tmp_path: Path) -> list[tuple[datetime, bool | None, bool]]:
    """기다릴 때마다 (시각, 밖에서 본 잠금이 쥐어 있는지, compute.wanted가 있는지)를 적게 한다."""
    seen: list[tuple[datetime, bool | None, bool]] = []
    world.watch = lambda: seen.append(
        (world.now, ComputeLock(tmp_path).held_by_other(), (tmp_path / COMPUTE_WANTED_NAME).exists()))
    return seen


def test_lock_file_is_made_once_at_start_and_never_replaced(tmp_path: Path) -> None:
    """뜰 때 잠금 파일이 없으면 만들고(600), 있으면 지우거나 바꿔치기하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 13, 9))
    world.loop(kst(1, 13, 9, 2))
    lock = tmp_path / COMPUTE_LOCK_NAME
    assert lock.is_file() and lock.stat().st_mode & 0o777 == 0o600
    inode = lock.stat().st_ino
    world.loop(kst(1, 13, 9, 4))
    assert lock.stat().st_ino == inode


def test_lock_is_kept_through_the_noon_break_while_tasks_are_left(tmp_path: Path) -> None:
    """주말 창에서 할 일이 남은 동안은 점심에 쉴 때도 잠금을 쥔다. 12:05의 실행기는 쥐지 못하고, 쉬는 동안
    compute.wanted는 쓰지 않는다. 주를 마치면 푼다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 8, 22))
    world.tasks(a=4, b=4, c=3, d=4)
    seen = _seen(world, tmp_path)
    world.loop(kst(1, 9, 18))
    at_noon = [held for moment, held, _ in seen if moment == kst(1, 9, 12, 5)]
    assert at_noon == [True]
    executor = ComputeLock(tmp_path)
    assert all(not wanted for _, _, wanted in seen)
    after = [held for moment, held, _ in seen if moment >= kst(1, 9, 16, 31)]
    assert after and not any(after)
    assert executor.acquire()
    executor.release()


def test_lock_is_let_go_when_the_window_ends_with_tasks_left(tmp_path: Path) -> None:
    """창이 끝나면 할 일이 남아도 잠금을 푼다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 10, 17))
    world.tasks(a=1, b=1)  # 마지막 6시간이라 어림을 모르는 할 일은 시작하지 않는다(쥐되 기다리지 않음)
    seen = _seen(world, tmp_path)
    world.loop(kst(1, 10, 23))
    before = [held for moment, held, _ in seen if moment < kst(1, 10, 22)]
    after = [held for moment, held, _ in seen if moment >= kst(1, 10, 22, 1)]
    assert world.started == []
    assert before and all(before)
    assert after and not any(after)
    assert not any(wanted for _, _, wanted in seen)


def test_friday_booking_holds_the_lock_into_saturday(tmp_path: Path) -> None:
    """금 23:30의 예약 숙제가 도는 동안 토 00:05의 실행기는 잠금을 쥐지 못한다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 8, 23, 29))
    world.tasks(a=0.5, b=0.5)
    _book(tmp_path, kst(1, 8, 23, 30))
    held: list[bool | None] = []
    original = world.run

    def run_and_look(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        result = original(week, lambda: (held.append(ComputeLock(tmp_path).held_by_other()), should_stop())[1],
                          **options)
        return result

    world.run = run_and_look  # type: ignore[method-assign]
    world.loop(kst(1, 9, 0, 40))
    assert world.start_times()["b"] == kst(1, 9, 0, 0)
    assert held and all(held)


def test_waiting_runnable_homework_refreshes_wanted_and_clears_it(tmp_path: Path) -> None:
    """돌 수 있는 숙제가 실행기의 잠금을 기다리면 compute.wanted를 10분보다 자주 새로 고치고, 얻으면 지운다.
    숙제를 버리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 9, 1))
    world.tasks(a=1)
    executor = ComputeLock(tmp_path)
    executor.ensure()
    assert executor.acquire()
    stamps: list[float] = []

    def look() -> None:
        wanted = tmp_path / COMPUTE_WANTED_NAME
        if wanted.exists():
            stamps.append(wanted.stat().st_mtime_ns)

    world.watch = look
    world.loop(kst(1, 9, 1, 25))
    assert len(stamps) >= 3 and world.started == []
    executor.release()
    world.watch = None
    world.loop(kst(1, 9, 3))
    assert world.start_times() == {"a": kst(1, 9, 1, 25)}
    assert not (tmp_path / COMPUTE_WANTED_NAME).exists()


def test_unusable_lock_file_is_shown_and_homework_still_runs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """잠금 파일이 링크라 열 수 없으면 오류를 한 번만 남기고 잠금 없이 돌며(실행기도 창을 열지 않음), 상태에
    까닭을 보인다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    (tmp_path / "elsewhere").write_text("")
    (tmp_path / COMPUTE_LOCK_NAME).symlink_to(tmp_path / "elsewhere")
    world = World(tmp_path, kst(1, 9, 1))
    world.tasks(a=1, b=1)
    world.loop(kst(1, 9, 4))
    assert set(world.start_times()) == {"a", "b"}
    assert caplog.text.count("계산 잠금 파일") == 1
    assert compute_lock_text(tmp_path).startswith("열 수 없음")
    (tmp_path / COMPUTE_LOCK_NAME).unlink()
    assert compute_lock_text(tmp_path).startswith("파일이 없음")


@pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한과 상관없이 연다")
def test_lock_file_of_another_user_makes_homework_wait(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """잠금 파일이 있는데 열지 못하면(다른 사용자 번호의 600 파일) 실행기는 열 수 있으므로 잠금 없이 돌지 않는다.
    기다리며 상태에 까닭을 보이고, 고치면 돌고 까닭을 지운다. 권한 0이 다른 사용자의 파일과 같은 오류를 낸다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    environ = _folders(tmp_path)
    folder = Path(environ["ROBOFRAMEWORK_JOURNAL_DIR"]).parent / "homework"
    folder.mkdir(exist_ok=True)
    lock = folder / COMPUTE_LOCK_NAME
    lock.touch(mode=0o600)
    lock.chmod(0)
    world = World(folder, kst(1, 9, 1))
    world.tasks(a=1)
    seen_wanted: list[bool] = []
    world.watch = lambda: seen_wanted.append((folder / COMPUTE_WANTED_NAME).exists())

    world.loop(kst(1, 9, 2))

    settings = HomeworkSettings.from_env(environ)
    assert world.started == [] and world.runs == [] and not any(seen_wanted)
    assert caplog.text.count("계산 잠금 파일") == 1 and "시작하지 않고 기다린다" in caplog.text
    assert "숙제는 할 일을 시작하지 않고 기다린다" in compute_lock_text(folder)
    text = describe_homework(settings, world.now)
    assert "숙제가 기다림: 계산 잠금 파일을 열지 못함(PermissionError" in text

    lock.chmod(0o600)
    # 다른 사용자가 상태를 보아도 서비스가 적은 까닭이 보인다.
    assert "숙제가 기다림:" in describe_homework(settings, world.now)
    world.loop(kst(1, 9, 5))
    assert set(world.start_times()) == {"a"}
    assert "숙제가 기다림:" not in describe_homework(settings, world.now)


def test_lock_file_that_cannot_be_opened_and_the_link_are_told_apart(tmp_path: Path) -> None:
    """실행기도 열 수 없음이 분명한 것은 없는 파일과 링크뿐이다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    lock = tmp_path / COMPUTE_LOCK_NAME
    assert executor_cannot_open(lock)
    lock.symlink_to(tmp_path / "elsewhere")
    assert executor_cannot_open(lock)
    lock.unlink()
    lock.touch(mode=0o600)
    assert not executor_cannot_open(lock)


@pytest.mark.parametrize("where", ["plan", "run", "old_week"])
def test_failing_homework_does_not_starve_the_executor(tmp_path: Path, where: str) -> None:
    """회차를 정하지 못하거나, 돌리다가, 또는 잠금을 보기 전에 늘 예외로 끝나는 숙제는 잠금을 붙들지 않고 compute.wanted도
    쓰지 않는다. 고쳐지면 잠금을 쥐고 돈다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 9, 1))
    world.tasks(a=1, b=1)
    if where == "old_week":
        world.book.begin_week("2026-W53", {"plan_revision": 1, "tasks": [{"id": "z", "kind": "variant"}]})
    broken = [True]
    plan, run = world.plan, world.run
    held_while_running: list[bool | None] = []

    def broken_plan(week: str) -> None:
        if broken[0] and where == "plan":
            raise RuntimeError("no data")
        plan(week)

    def broken_run(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        if broken[0] and where in ("run", "old_week"):
            raise RuntimeError("no data")
        if week != "2026-W53":
            held_while_running.append(ComputeLock(tmp_path).held_by_other())
        return run(week, should_stop, **options)

    world.plan, world.run = broken_plan, broken_run  # type: ignore[method-assign]
    seen: list[tuple[datetime, bool | None, bool]] = []
    executor = ComputeLock(tmp_path)
    fixed_at = kst(1, 9, 1, 10)

    def look_and_fix() -> None:
        seen.append((world.now, ComputeLock(tmp_path).held_by_other(), (tmp_path / COMPUTE_WANTED_NAME).exists()))
        if world.now == kst(1, 9, 1, 3):
            assert executor.acquire()  # 실행기의 창: 숙제가 늘 실패하는 동안 비키라고 하지 않는다
        if world.now == kst(1, 9, 1, 7):
            executor.release()
        if world.now == fixed_at:
            broken[0] = False

    world.watch = look_and_fix
    world.loop(kst(1, 9, 4))

    early = [(held, wanted) for moment, held, wanted in seen if moment <= fixed_at]
    assert len(early) == 11 and not any(wanted for _, wanted in early)
    assert [held for held, _ in early] == [False] * 4 + [True] * 4 + [False] * 3  # 실행기가 쥔 때만
    assert set(world.start_times()) >= {"a", "b"} and all(held_while_running)
    assert not (tmp_path / COMPUTE_WANTED_NAME).exists()


def test_failure_while_the_executor_holds_clears_wanted(tmp_path: Path) -> None:
    """기다린다고 알린 뒤에 예외로 끝나면 표시를 지우고, 성공할 때까지 다시 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 9, 1))
    world.tasks(a=1)
    executor = ComputeLock(tmp_path)
    assert executor.acquire()
    plan = world.plan

    def later_broken(week: str) -> None:
        if world.now >= kst(1, 9, 1, 5):
            raise RuntimeError("no data")
        plan(week)

    world.plan = later_broken  # type: ignore[method-assign]
    seen = _seen(world, tmp_path)
    world.loop(kst(1, 9, 1, 30))
    assert [wanted for moment, _, wanted in seen] == [True] * 5 + [False] * 25
    executor.release()


@pytest.mark.parametrize("executor_holds", [True, False])
def test_booking_starts_soon_after_one_plan_failure(tmp_path: Path, executor_holds: bool) -> None:
    """휴장일(1월 1일) 10:00의 예약이 plan에서 한 번 실패해도 다음 plan이 성공하면 풀린다. 실행기가 쥐고 있으면
    compute.wanted로 비키게 하고, 실행기가 일 하나를 마친 뒤 곧 시작한다. 두 계산은 겹치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 1, 10))
    world.tasks(a=0.5)
    _book(tmp_path, kst(1, 1, 10))
    executor = ComputeLock(tmp_path)
    if executor_holds:
        assert executor.acquire()  # 00:05에 연 12시간 창
    plan, run = world.plan, world.run
    failures = [RuntimeError("no data")]
    alone: list[tuple[bool, bool, bool]] = []

    def once_broken(week: str) -> None:
        if failures:
            raise failures.pop()
        plan(week)

    def run_and_look(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        alone.append((executor.held, bool(ComputeLock(tmp_path).held_by_other()),
                      (tmp_path / COMPUTE_WANTED_NAME).exists()))
        return run(week, should_stop, **options)

    world.plan, world.run = once_broken, run_and_look  # type: ignore[method-assign]
    seen: list[tuple[datetime, bool]] = []

    def look() -> None:
        wanted = (tmp_path / COMPUTE_WANTED_NAME).exists()
        seen.append((world.now, wanted))
        # 실행기는 10:05에 일 하나를 마치고, 그때 표시가 있을 때만 창을 닫는다.
        if world.now == kst(1, 1, 10, 5) and wanted:
            executor.release()

    world.watch = look
    world.loop(kst(1, 1, 11))

    started = kst(1, 1, 10, 6) if executor_holds else kst(1, 1, 10, 1)
    assert world.start_times() == {"a": started}
    assert alone == [(False, True, False)]
    assert [moment for moment, wanted in seen if wanted] == (
        [kst(1, 1, 10, minute) for minute in range(1, 6)] if executor_holds else [])


def test_plan_success_does_not_forgive_a_run_that_always_fails(tmp_path: Path) -> None:
    """run이 늘 실패하는 숙제는 그 사이 plan이 실패했다가 성공해도 compute.wanted를 쓰지 않는다. 실행기가 창을
    끝까지 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#183-계산-잠금
    """
    world = World(tmp_path, kst(1, 1, 10))
    world.tasks(a=0.5)
    _book(tmp_path, kst(1, 1, 10))
    executor = ComputeLock(tmp_path)
    plan = world.plan
    tried: list[bool] = []

    def flaky_plan(week: str) -> None:
        if world.now.minute % 3 == 0:
            raise RuntimeError("no data")
        plan(week)

    def broken_run(week: str, should_stop: Callable[[], bool], **options: Any) -> Any:
        tried.append(executor.held)
        raise RuntimeError("no data")

    world.plan, world.run = flaky_plan, broken_run  # type: ignore[method-assign]
    seen = _seen(world, tmp_path)
    note = world.watch
    assert note is not None

    def look() -> None:
        note()
        if world.now == kst(1, 1, 10, 5):
            assert executor.acquire()

    world.watch = look
    world.loop(kst(1, 1, 11))
    assert len(seen) == 60 and not any(wanted for _, _, wanted in seen)
    assert tried and not any(tried)  # 실행기가 쥔 동안에는 돌리지 않는다
    assert [held for _, held, _ in seen] == [False] * 6 + [True] * 54
    executor.release()


def test_the_runner_reads_trading_days_without_opening_the_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """숙제의 실행기는 실험 명령처럼 저장된 날의 목록으로 거래일을 안다. 오늘 뒤의 날은 없다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """
    from types import SimpleNamespace

    from roboframework.experiments import homework as experiments_homework
    from roboframework.experiments import runner as experiments_runner
    from roboframework.market import AssetClass, Instrument
    from roboframework.services.homework import ExperimentHomework
    from roboframework.storage import RawDailyBarStore

    given: dict[str, Any] = {}
    monkeypatch.setattr(experiments_runner, "ExperimentRunner", lambda **options: given.update(options))
    monkeypatch.setattr(experiments_homework, "run_week", lambda *args, **options: "done")
    days = [datetime(2026, 12, day).date() for day in (21, 22, 28)]
    stock = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    for day in days:
        RawDailyBarStore(tmp_path).replace_day(Market.KR, day, [], [stock], listed_shares={stock: 1})
    work = ExperimentHomework.__new__(ExperimentHomework)
    work.book = work._journal = work._research = work._screenings = None  # type: ignore[assignment]
    work._settings = SimpleNamespace(data_dir=tmp_path)  # type: ignore[assignment]
    work._clock = lambda: datetime(2026, 12, 27, 3, tzinfo=UTC)
    assert work.run("2026-W52", lambda: False) == "done"
    assert list(given["trading_days"]()) == days[:2]
