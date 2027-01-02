"""수집의 때, 차례, 실패, 종료의 단위 테스트. 시계와 수집은 가짜다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.collector import CollectionStopped, is_raw_day_published, is_session_settled
from roboframework.market import Market
from roboframework.services.collection import (
    BreakPoint,
    CollectionInterrupted,
    CollectionLoop,
    RetrySoon,
    latest_slot,
)
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState, JobState
from roboframework.storage import StopRecord

MASTER = CollectionJob.MASTER_FILES
ETF = CollectionJob.ETF_COMPONENTS
DAILY = CollectionJob.DAILY_BARS
MINUTE = CollectionJob.MINUTE_BARS
EVENING = CollectionJob.DAILY_RAW_KIS
DISCLOSURES = CollectionJob.DISCLOSURES
# 공시는 날마다 6시라 따로 시험한다.
EXCEPT_DISCLOSURES = tuple(job for job in CollectionJob if job is not DISCLOSURES)


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    """2026년 12월의 한국 시각. 14일이 월요일이다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    return datetime(2026, 12, day, hour, minute, tzinfo=Market.KR.timezone)


class World:
    """시계와, 부른 수집의 기록. 기다리면 시계가 가고 끝 시각이 되면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, data_dir: Path, now: datetime) -> None:
        self.now = now
        self.data_dir = data_dir
        self.calls: list[tuple[CollectionJob, datetime]] = []
        self.actions: dict[CollectionJob, Callable[[], str | None]] = {}

    def run(self, until: datetime, jobs: tuple[CollectionJob, ...] = EXCEPT_DISCLOSURES) -> None:
        """서비스를 새로 켜서 until까지 돌린다."""
        world = self

        class Stop(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                world.now += timedelta(seconds=timeout or 0)
                if world.now >= until:
                    self.set()
                return self.is_set()

        self.break_point = BreakPoint(Stop())

        def make(job: CollectionJob) -> Callable[[], str | None]:
            def call() -> str | None:
                self.calls.append((job, self.now))
                return self.actions.get(job, lambda: None)()

            return call

        CollectionLoop(
            {job: make(job) for job in jobs},
            CollectionState(self.data_dir),
            self.break_point,
            clock=lambda: self.now,
        ).run()

    def times(self, job: CollectionJob) -> list[datetime]:
        """그 수집을 부른 시각."""
        return [moment for called, moment in self.calls if called is job]


def _stopped() -> str | None:
    raise CollectionStopped(
        StopRecord(
            collector="master_theme", kind="TRANSIENT", action="확인한다.", stopped_at=kst(14, 12)
        )
    )


@pytest.mark.parametrize(
    ("job", "now", "slot"),
    [
        (MASTER, kst(14, 11, 59), None),
        (MASTER, kst(14, 12), kst(14, 12)),
        (MASTER, kst(19, 13), kst(19, 12)),
        (ETF, kst(14, 11, 59), None),
        (ETF, kst(19, 13), kst(19, 12)),
        (DAILY, kst(14, 12, 59), kst(11, 13)),
        (DAILY, kst(14, 13), kst(14, 13)),
        (DAILY, kst(20, 23), kst(18, 13)),
        (MINUTE, kst(15, 0), kst(14, 20, 30)),
        (MINUTE, kst(19, 21), kst(18, 20, 30)),
    ],
)
def test_latest_slot(job: CollectionJob, now: datetime, slot: datetime | None) -> None:
    """날이 바뀌는 때와 주말의 예정 시각이 맞다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    assert latest_slot(job, now) == slot


def test_slots_match_collector_readiness() -> None:
    """예정 시각은 수집기가 받을 수 있다고 보는 첫 순간이다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    before = timedelta(microseconds=1)

    assert is_raw_day_published(date(2026, 12, 11), kst(14, 13))
    assert not is_raw_day_published(date(2026, 12, 11), kst(14, 13) - before)
    assert is_session_settled(date(2026, 12, 14), kst(14, 20, 30))
    assert not is_session_settled(date(2026, 12, 14), kst(14, 20, 30) - before)


def test_each_job_runs_once_per_slot(tmp_path: Path) -> None:
    """금요일부터 월요일까지 켜 두면 예정 시각마다 한 번씩 한다. 주말은 그날만 받는 것만이다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(18, 11))
    state = CollectionState(tmp_path)
    state.put(DAILY, JobState(completed_slot=kst(17, 13)))
    state.put(MINUTE, JobState(completed_slot=kst(17, 20, 30)))
    state.put(EVENING, JobState(completed_slot=kst(17, 20, 30)))

    world.run(kst(21, 23))

    assert world.times(MASTER) == [kst(day, 12) for day in (18, 19, 20, 21)]
    assert world.times(ETF) == world.times(MASTER)
    assert world.times(DAILY) == [kst(18, 13), kst(21, 13)]
    assert world.times(MINUTE) == [kst(18, 20, 30), kst(21, 20, 30)]
    assert world.times(EVENING) == world.times(MINUTE)


def test_missed_slots_run_at_start_in_priority_order(tmp_path: Path) -> None:
    """오래 꺼져 있다 켜지면 밀린 것을 바로, 테마·업종 파일부터 한 번씩 한다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(19, 15))

    world.run(kst(19, 16))

    assert world.calls == [(job, kst(19, 15)) for job in (MASTER, ETF, DAILY, EVENING, MINUTE)]


def test_restart_does_not_repeat_finished_slots(tmp_path: Path) -> None:
    """마친 것은 다시 켜도 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(14, 21))
    world.run(kst(14, 22))
    world.calls.clear()

    world.run(kst(14, 23))

    assert world.calls == []


def test_slot_from_a_wrong_clock_is_ignored(tmp_path: Path) -> None:
    """지금보다 늦은 예정 시각을 마쳤다는 기록은 믿지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    CollectionState(tmp_path).put(DAILY, JobState(completed_slot=kst(30, 13)))
    world = World(tmp_path, kst(14, 14))

    world.run(kst(14, 15), (DAILY,))

    assert world.times(DAILY) == [kst(14, 14)]


@pytest.mark.parametrize("job", [MASTER, ETF])
def test_failed_same_day_jobs_are_retried_until_the_day_ends(
    tmp_path: Path, job: CollectionJob
) -> None:
    """멈추면 2시간마다, 마지막은 23시 30분에 다시 하고 새 날은 12시부터 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 9))
    world.actions[job] = _stopped

    world.run(kst(15, 13), (job,))

    assert world.times(job) == [
        *(kst(14, hour) for hour in (12, 14, 16, 18, 20, 22)),
        kst(14, 23, 30),
        kst(15, 12),
    ]
    state = CollectionState(tmp_path).job(job)
    assert state.problem == "master_theme TRANSIENT"
    assert state.last_success_at is None
    assert state.retry_at == kst(15, 14)


def test_stop_with_unasked_items_is_retried_in_minutes(tmp_path: Path) -> None:
    """아직 묻지 않은 것이 남은 멈춤은 5분 뒤에, 실패한 것만 남으면 2시간 뒤에 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 12))
    results = iter(["soon", "soon", "stopped"])

    def collect() -> str | None:
        if next(results, None) == "soon":
            raise RetrySoon("etf_component TRANSIENT")
        return _stopped()

    world.actions[ETF] = collect

    world.run(kst(14, 15), (ETF,))

    assert world.times(ETF) == [kst(14, 12), kst(14, 12, 5), kst(14, 12, 10), kst(14, 14, 10)]
    state = CollectionState(tmp_path).job(ETF)
    assert state.problem == "master_theme TRANSIENT"
    assert state.retry_at == kst(14, 16, 10)


@pytest.mark.parametrize("error", [RuntimeError("secret-text"), KeyError("secret-text")])
def test_failure_does_not_stop_other_jobs(
    tmp_path: Path, error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """예상하지 못한 예외도 그 수집만 미루고, 글은 로그와 상태 파일에 남기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 21))

    def fail() -> str | None:
        raise error

    world.actions[MASTER] = fail

    world.run(kst(14, 22))

    assert [job for job, _ in world.calls] == [MASTER, ETF, DAILY, EVENING, MINUTE]
    assert type(error).__name__ in (CollectionState(tmp_path).job(MASTER).problem or "")
    files = [path.read_text() for path in tmp_path.rglob("*.json")]
    assert files and not any("secret-text" in text for text in [*files, caplog.text])


def test_late_data_is_retried_and_restart_retries_at_once(tmp_path: Path) -> None:
    """아직 올라오지 않은 자료는 2시간 뒤에, 서비스를 다시 켜면 바로 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 13))
    world.actions[DAILY] = lambda: "아직 올라오지 않음: 2026-12-11"

    world.run(kst(14, 16), (DAILY,))
    world.run(kst(14, 16, 30), (DAILY,))

    assert world.times(DAILY) == [kst(14, 13), kst(14, 15), kst(14, 16)]


def test_new_slot_does_not_wait_for_the_retry(tmp_path: Path) -> None:
    """다시 하기를 기다리다가도 새 예정 시각이 오면 바로 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 12, 30))
    world.actions[DAILY] = lambda: "늦음"

    world.run(kst(14, 14), (DAILY,))

    assert world.times(DAILY) == [kst(14, 12, 30), kst(14, 13)]


@pytest.mark.parametrize("urgent", [MASTER, ETF])
def test_long_job_yields_to_same_day_jobs(tmp_path: Path, urgent: CollectionJob) -> None:
    """긴 수집 중에 그날만 받는 수집을 할 때가 되면 끊고, 그것을 먼저 한 뒤 이어서 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 11, 30))

    def long_job() -> str | None:
        for _ in range(60):
            world.break_point.check()
            world.now += timedelta(minutes=1)
        return None

    world.actions[MINUTE] = long_job

    world.run(kst(14, 14), (urgent, MINUTE))

    assert world.calls == [(MINUTE, kst(14, 11, 30)), (urgent, kst(14, 12)), (MINUTE, kst(14, 12))]


def test_master_files_do_not_cross_midnight(tmp_path: Path) -> None:
    """자정이 지나면 요청을 더 보내지 않고 다음 12시를 기다린다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(14, 23, 58))
    requests: list[datetime] = []

    def slow() -> str | None:
        for _ in range(4):
            world.break_point.check()
            requests.append(world.now)
            world.now += timedelta(minutes=1)
        return None

    world.actions[MASTER] = slow

    world.run(kst(15, 12), (MASTER,))

    assert requests == [kst(14, 23, 58), kst(14, 23, 59)]
    assert CollectionState(tmp_path).job(MASTER).completed_slot is None


def test_etf_components_are_not_cut_at_midnight(tmp_path: Path) -> None:
    """자정에 끊으면 저장하지 않은 것을 잃으므로, 수집기가 스스로 끝내게 둔다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(14, 23, 59))

    def slow() -> str | None:
        world.now += timedelta(minutes=2)
        world.break_point.check()
        return "2026-12-14에 받지 못한 ETF: 1개"

    world.actions[ETF] = slow

    world.run(kst(15, 12, 30), (MASTER, ETF))

    assert world.times(ETF) == [kst(14, 23, 59), kst(15, 12)]


def test_stop_interrupts_at_the_break_point(tmp_path: Path) -> None:
    """종료하면 끊는 곳에서 멈추고, 마치지 않은 것은 다시 켤 때 한다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 21))

    def stopped_while_waiting() -> str | None:
        world.break_point.sleep(30)
        world.break_point.stop.set()
        world.break_point.sleep(30)
        raise AssertionError("must not continue")

    world.actions[DAILY] = stopped_while_waiting
    world.run(kst(15, 0), (DAILY, MINUTE))

    assert [job for job, _ in world.calls] == [DAILY]
    assert CollectionState(tmp_path).job(DAILY).completed_slot is None
    with pytest.raises(CollectionInterrupted):
        world.break_point.check()


@pytest.mark.parametrize(
    ("now", "slot"),
    [
        (kst(19, 5, 59), kst(18, 6)),
        (kst(19, 6), kst(19, 6)),  # 토요일에도 한다
        (kst(20, 23), kst(20, 6)),
    ],
)
def test_disclosures_slot_is_six_every_day(now: datetime, slot: datetime) -> None:
    """공시의 예정 시각은 주말을 포함한 날마다 6시다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    assert latest_slot(DISCLOSURES, now) == slot


def test_disclosures_run_once_a_day_including_weekends(tmp_path: Path) -> None:
    """공시는 날마다 6시에 한 번 하고, 다시 켜도 그날은 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    world = World(tmp_path, kst(18, 5))
    CollectionState(tmp_path).put(DISCLOSURES, JobState(completed_slot=kst(17, 6)))
    world.run(kst(20, 5), (DISCLOSURES,))
    world.run(kst(20, 12), (DISCLOSURES,))

    assert world.times(DISCLOSURES) == [kst(18, 6), kst(19, 6), kst(20, 6)]


def test_long_first_disclosures_run_yields_to_every_other_job(tmp_path: Path) -> None:
    """공시 첫 실행이 길면 다른 수집(일봉)이 할 때 끊고, 그것을 먼저 한 뒤 공시를 잇는다. 공시는 그날 한 번으로 친다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(17, 12, 30))
    for job in (MASTER, ETF):
        CollectionState(tmp_path).put(job, JobState(completed_slot=kst(17, 12)))
    CollectionState(tmp_path).put(DAILY, JobState(completed_slot=kst(16, 13)))
    CollectionState(tmp_path).put(DISCLOSURES, JobState(completed_slot=kst(16, 6)))
    requests: list[datetime] = []

    def first_run() -> str | None:
        for _ in range(120):
            world.break_point.check()
            requests.append(world.now)
            world.now += timedelta(minutes=1)
        return None

    world.actions[DISCLOSURES] = first_run

    world.run(kst(17, 16), (MASTER, ETF, DAILY, DISCLOSURES))

    assert world.calls == [(DISCLOSURES, kst(17, 12, 30)), (DAILY, kst(17, 13)), (DISCLOSURES, kst(17, 13))]
    assert len(requests) == 30 + 120
    assert CollectionState(tmp_path).job(DISCLOSURES).completed_slot == kst(17, 6)


def _evening_stop(kind: str) -> Callable[[], str | None]:
    def stop() -> str | None:
        raise CollectionStopped(
            StopRecord(collector="daily_raw_kis", kind=kind, action="확인한다.", stopped_at=kst(14, 20, 30))
        )

    return stop


def test_failed_evening_bars_are_retried_overnight_and_often_before_the_open(tmp_path: Path) -> None:
    """저녁 일봉이 밤새 실패하면 2시간마다 다시 하고, 평일 06:30~08:30에는 10분마다 당겨 개장 전에 종가를 받는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(14, 20, 30))
    failures = iter(range(9))

    def evening() -> str | None:
        if next(failures, None) is not None:
            return _evening_stop("TRANSIENT")()
        return None

    world.actions[EVENING] = evening
    world.run(until=kst(15, 9), jobs=(EVENING,))
    times = world.times(EVENING)
    assert times[:5] == [kst(14, 20, 30), kst(14, 22, 30), kst(15, 0, 30), kst(15, 2, 30), kst(15, 4, 30)]
    assert times[5:10] == [kst(15, 6, 30), kst(15, 6, 40), kst(15, 6, 50), kst(15, 7), kst(15, 7, 10)]
    assert len(times) == 10  # 아홉 번 실패한 뒤 07:10에 받았다
    assert CollectionState(tmp_path).job(EVENING).completed_slot == kst(14, 20, 30)


def test_morning_retries_stop_at_8_30(tmp_path: Path) -> None:
    """08:30을 넘는 시도는 당기지 않고 2시간 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(15, 8, 15))
    world.actions[EVENING] = _evening_stop("TRANSIENT")
    world.run(until=kst(15, 11), jobs=(EVENING,))
    assert world.times(EVENING) == [kst(15, 8, 15), kst(15, 8, 25), kst(15, 10, 25)]


@pytest.mark.parametrize("kind", ["AUTH", "DAILY_LIMIT", "STORAGE"])
def test_morning_retries_are_not_pulled_for_stops_people_must_fix(tmp_path: Path, kind: str) -> None:
    """인증 오류, 하루 한도, 저장 오류로 멈췄으면 아침에도 당기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(15, 6, 30))
    world.actions[EVENING] = _evening_stop(kind)
    world.run(until=kst(15, 9), jobs=(EVENING,))
    assert world.times(EVENING) == [kst(15, 6, 30), kst(15, 8, 30)]


def test_no_morning_retry_on_weekends(tmp_path: Path) -> None:
    """주말 아침에는 당기지 않는다(다음 평일 아침에 당긴다).

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    world = World(tmp_path, kst(19, 6, 30))
    world.actions[EVENING] = _evening_stop("TRANSIENT")
    world.run(until=kst(19, 9), jobs=(EVENING,))
    assert world.times(EVENING) == [kst(19, 6, 30), kst(19, 8, 30)]


def test_morning_retries_are_not_pulled_when_only_rates_failed(tmp_path: Path) -> None:
    """원주가, 지수 종가, 수정주가는 받고 CD 금리만 멈췄으면(EveningRatesStopped) 아침에도 2시간 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    from roboframework.services.collection import EveningRatesStopped

    def extras() -> str | None:
        raise EveningRatesStopped(
            StopRecord(collector="daily_rates", kind="TRANSIENT", action="확인한다.", stopped_at=kst(15, 6, 30))
        )

    world = World(tmp_path, kst(15, 6, 30))
    world.actions[EVENING] = extras
    world.run(until=kst(15, 9), jobs=(EVENING,))
    assert world.times(EVENING) == [kst(15, 6, 30), kst(15, 8, 30)]


@pytest.mark.parametrize(
    ("failing", "extras_only"),
    [
        ({"collect_adjusted"}, False),
        ({"collect_interest_rates"}, True),
        ({"collect_adjusted", "collect_interest_rates"}, False),
        ({"collect_index_closes"}, False),
        ({"collect_kospi200_closes", "collect_interest_rates"}, False),
    ],
)
def test_evening_marks_stops_that_left_the_target_inputs_whole(failing: set[str], extras_only: bool) -> None:
    """저녁 일봉은 지수 종가나 수정주가가 멈췄으면 멈춤을 그대로, CD 금리만 멈췄으면 EveningRatesStopped로 낸다. 단계는 모두 해 본다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    from roboframework.services.collection import EveningRatesStopped
    from roboframework.services.collection_jobs import collect_evening

    called: list[str] = []

    class Collector:
        def __getattr__(self, name: str):
            def step() -> None:
                called.append(name)
                if name in failing:
                    raise CollectionStopped(
                        StopRecord(collector=name, kind="TRANSIENT", action="확인한다.", stopped_at=kst(14, 21))
                    )

            return step

    with pytest.raises(CollectionStopped) as raised:
        collect_evening(Collector())  # type: ignore[arg-type]

    assert isinstance(raised.value, EveningRatesStopped) is extras_only
    first = next(name for name in called if name in failing)
    assert raised.value.record.collector == first
    assert called == [
        "collect_provisional_raw",
        "collect_index_closes",
        "collect_kospi200_closes",
        "collect_adjusted",
        "collect_interest_rates",
    ]
