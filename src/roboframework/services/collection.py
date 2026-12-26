"""수집 서비스의 일정: 수집마다 때를 알아내고 한 번에 하나씩 부른다.

@doc: knowledge/semantic/design/Deploy.md#8-수집-서비스
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import Protocol

from roboframework.collector import CollectionStopped
from roboframework.market import Market, require_aware
from roboframework.marketdata import FailureKind
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState
from roboframework.services.runner import LOGGER_NAME, error_place

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
RETRY_INTERVAL = timedelta(hours=2)
# 아직 묻지 않은 것이 남은 채 멈춘 수집을 다시 할 때까지의 시간. 12시부터 잠깐만 켜 두는 날을 위해 짧다.
SOON_RETRY_INTERVAL = timedelta(minutes=5)
# 잠든 컴퓨터가 깨어났을 때 오래 기다리지 않도록 시계를 다시 보는 간격.
MAX_WAIT = timedelta(seconds=60)

# 2026-12-17에 서버의 파일이 10:55에 바뀐 것을 보고 정했다. 더 일찍 받으면 전날 것이 남는다.
MASTER_FILES_TIME = time(12)
# 그날의 마스터 파일이 바뀐 뒤여야 그날 상장된 ETF가 목록에 있다.
ETF_COMPONENTS_TIME = time(12)
# 막힌 네트워크에서 8분쯤 걸려도 자정 전에 끝나는 시각.
SAME_DAY_LAST_TRY = time(23, 30)
# 지나간 날을 되살릴 수 없어 그날만 받는 수집.
_SAME_DAY_TIMES = {
    CollectionJob.MASTER_FILES: MASTER_FILES_TIME,
    CollectionJob.ETF_COMPONENTS: ETF_COMPONENTS_TIME,
}
# 주말에도 하는, 지나간 날을 되살릴 수 있는 수집. 7시 30분의 목표 만들기 전에 끝나게 한다.
_DAILY_TIMES = {CollectionJob.DISCLOSURES: time(6)}
_WEEKDAY_TIMES = {
    CollectionJob.DAILY_BARS: time(13),
    # 장이 끝난 날(20:30, Data.md 9.6)의 시세를 다음 날 장 시작 전에 갖춘다.
    CollectionJob.DAILY_RAW_KIS: time(20, 30),
    CollectionJob.MINUTE_BARS: time(20, 30),
}

# 저녁 일봉이 밤새 실패했을 때 개장 전에 자주 다시 해 보는 때(I75). 목표 서비스의 마지막 다시 만들기와 맞춘다.
MORNING_RETRY_START = time(6, 30)
MORNING_RETRY_END = time(8, 30)
MORNING_RETRY_INTERVAL = timedelta(minutes=10)
# 사람이 고치거나 한도가 풀려야 하는 멈춤은 아침에도 당기지 않는다.
_NO_MORNING_RETRY = frozenset({FailureKind.AUTH, FailureKind.DAILY_LIMIT, FailureKind.STORAGE})

JOB_LABELS = {
    CollectionJob.MASTER_FILES: "테마·업종 파일",
    CollectionJob.ETF_COMPONENTS: "ETF 구성",
    CollectionJob.DAILY_BARS: "일봉",
    CollectionJob.DAILY_RAW_KIS: "저녁 일봉",
    CollectionJob.MINUTE_BARS: "1분봉",
    CollectionJob.DISCLOSURES: "공시",
}


class DailyFlowsLike(Protocol):
    """CollectionLoop가 부르는 날마다 갱신(services.collection_flows.DailyFlows)의 모양.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """

    def due(self) -> datetime | None: ...

    def quiet(self, now: datetime) -> bool: ...

    def run(self, slot: datetime) -> None: ...


class CollectionInterrupted(BaseException):
    """종료하거나 급한 수집에 자리를 내주려고 하던 수집을 끊는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """


class EveningRatesStopped(CollectionStopped):
    """저녁 일봉에서 임시 원주가, 지수 종가, 수정주가는 받고 CD 금리만 멈췄다. 아침에 당기지 않는다(8.4).

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """


class RetrySoon(Exception):
    """수집이 멈췄지만 아직 묻지 않은 것이 남아 곧 다시 한다. problem은 끝내지 못한 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


class BreakPoint:
    """수집을 끊어도 되는 곳. 요청을 보내기 전과 다시 시도하기를 기다릴 때 부른다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """

    def __init__(self, stop: threading.Event) -> None:
        self.stop = stop
        self.must_yield: Callable[[], bool] = lambda: False

    def check(self) -> None:
        """끊어야 하면 CollectionInterrupted를 낸다."""
        if self.stop.is_set() or self.must_yield():
            raise CollectionInterrupted

    def sleep(self, seconds: float) -> None:
        """seconds초를 기다린다. 종료 신호가 오면 바로 끊는다."""
        self.check()
        self.stop.wait(seconds)
        self.check()


def latest_slot(job: CollectionJob, now: datetime) -> datetime | None:
    """now까지 온 가장 늦은 예정 시각을 돌려준다. 그날만 받는 수집은 오늘 것만 본다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    local = require_aware(now, "now").astimezone(_KST)
    day = local.date()
    if job in _SAME_DAY_TIMES:
        slot = datetime.combine(day, _SAME_DAY_TIMES[job], _KST)
        return slot if slot <= local else None
    if job in _DAILY_TIMES:
        at = _DAILY_TIMES[job]
        return datetime.combine(day if local.time() >= at else day - timedelta(days=1), at, _KST)
    at = _WEEKDAY_TIMES[job]
    if local.time() < at:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return datetime.combine(day, at, _KST)


class CollectionLoop:
    """할 때가 된 수집을 차례대로 하나씩 한다. 실패는 그 수집만 미룬다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """

    def __init__(
        self,
        jobs: Mapping[CollectionJob, Callable[[], str | None]],
        state: CollectionState,
        break_point: BreakPoint,
        *,
        clock: Callable[[], datetime] | None = None,
        flows: "DailyFlowsLike | None" = None,
        financials: "DailyFlowsLike | None" = None,
    ) -> None:
        self._jobs = {job: jobs[job] for job in CollectionJob if job in jobs}
        # 시세 밖 자료의 날마다 갱신(8.8). 켰을 때만 있고, 할 수집이 없을 때만 부른다.
        self._flows = flows
        # 분기 재무의 날마다 수집(8.10). 켰을 때만 있고, 할 수집도 받을 시세 밖 자료도 없을 때만 부른다.
        self._financials = financials
        self._state = state
        self._break_point = break_point
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        # 다시 켜면 바로 해 보도록 파일에서 읽지 않고 기억만 한다.
        self._waiting: dict[CollectionJob, tuple[datetime, datetime]] = {}

    def run(self) -> None:
        """종료할 때까지 수집한다."""
        stop = self._break_point.stop
        while not stop.is_set():
            due = ((job, self._due_slot(job)) for job in self._jobs)
            job, slot = next(((job, slot) for job, slot in due if slot is not None), (None, None))
            flows_slot = self._flows.due() if job is None and self._flows is not None else None
            idle = job is None and flows_slot is None
            financials_slot = self._financials.due() if idle and self._financials is not None else None
            if flows_slot is not None:
                self._run_extra(self._flows, flows_slot, "시세 밖 자료")
            elif financials_slot is not None:
                self._run_extra(self._financials, financials_slot, "분기 재무", before=self._flows)
            elif job is None:
                stop.wait(MAX_WAIT.total_seconds())
            else:
                self._run_job(job, slot)

    def _run_extra(
        self, extra: "DailyFlowsLike | None", slot: datetime, label: str, *, before: "DailyFlowsLike | None" = None
    ) -> None:
        """시세 밖 자료(8.8)나 분기 재무(8.10)를 받는다. 다른 수집이나 before가 할 때가 되거나 목표 만들기의 때가 오면 끊는다."""
        assert extra is not None
        self._break_point.must_yield = lambda: (
            extra.quiet(self._clock())
            or any(self._due_slot(item) is not None for item in self._jobs)
            or (before is not None and before.due() is not None)
        )
        try:
            extra.run(slot)
        except CollectionInterrupted:
            _LOG.info("%s 수집을 끊었다. 다음에 다시 받는다.", label)
        finally:
            self._break_point.must_yield = lambda: False

    def _due_slot(self, job: CollectionJob) -> datetime | None:
        """지금 해야 할 예정 시각. 할 때가 아니면 None이다."""
        now = self._clock()
        slot = latest_slot(job, now)
        if slot is None:
            return None
        completed = self._state.job(job).completed_slot
        # 지금보다 늦은 예정 시각은 시계가 틀렸을 때 적힌 것이다.
        if completed is not None and slot <= completed <= now:
            return None
        tried_slot, retry_at = self._waiting.get(job, (None, now))
        is_waiting = tried_slot == slot and now < retry_at <= now + RETRY_INTERVAL
        return None if is_waiting else slot

    def _yield_rule(self, job: CollectionJob, slot: datetime) -> Callable[[], bool]:
        if job is CollectionJob.ETF_COMPONENTS:
            # 자정에는 수집기가 받은 것을 저장하고 끝낸다. 여기서 끊으면 그것을 잃는다.
            return lambda: False
        if job is CollectionJob.MASTER_FILES:
            # 자정을 넘겨 받으면 새 날의 파일로 너무 일찍 남는다.
            return lambda: latest_slot(job, self._clock()) != slot
        if job is CollectionJob.DISCLOSURES:
            # 첫 실행이 몇 시간 걸려도 다른 수집을 막지 않는다. 끊긴 구간은 다음에 잇는다.
            others = [item for item in self._jobs if item is not job]
            return lambda: any(self._due_slot(item) is not None for item in others)
        urgent = [item for item in _SAME_DAY_TIMES if item in self._jobs]
        return lambda: any(self._due_slot(item) is not None for item in urgent)

    def _run_job(self, job: CollectionJob, slot: datetime) -> None:
        label = JOB_LABELS[job]
        started = self._clock()
        state = self._state.job(job)
        state = replace(
            state, first_attempt_at=state.first_attempt_at or started, last_attempt_at=started
        )
        self._state.put(job, state)
        self._break_point.must_yield = self._yield_rule(job, slot)
        _LOG.info("%s 수집을 시작한다.", label)
        interval = RETRY_INTERVAL
        kind: str | None = None
        morning = True
        try:
            problem = self._jobs[job]()
        except CollectionInterrupted:
            _LOG.info("%s 수집을 끊었다. 다음에 이어서 받는다.", label)
            return
        except RetrySoon as soon:
            problem, interval = soon.problem, SOON_RETRY_INTERVAL
        except CollectionStopped as stopped:
            problem = f"{stopped.record.collector} {stopped.reason}"
            kind = stopped.record.kind
            # 목표에 필요한 것은 받았으면 아침에 당기지 않는다(8.4).
            morning = not isinstance(stopped, EveningRatesStopped)
        except Exception as error:
            # 예외의 글에는 키가 있을 수 있다.
            problem = f"{type(error).__name__} ({error_place(error)})"
            _LOG.error("%s 수집에서 예상하지 못한 오류가 났다: %s", label, problem)
        finally:
            self._break_point.must_yield = lambda: False
        now = self._clock()
        if problem is None:
            self._waiting.pop(job, None)
            done = replace(
                state, last_success_at=now, completed_slot=slot, problem=None, retry_at=None
            )
            self._state.put(job, done)
            _LOG.info("%s 수집을 마쳤다.", label)
            return
        retry_at = _retry_at(job, now, interval, kind, morning=morning)
        self._waiting[job] = (slot, retry_at)
        self._state.put(job, replace(state, problem=problem, retry_at=retry_at))
        _LOG.warning(
            "%s 수집을 끝내지 못했다: %s. %s 뒤에 다시 한다.",
            label,
            problem,
            retry_at.astimezone(_KST).strftime("%Y-%m-%d %H:%M"),
        )


def _retry_at(
    job: CollectionJob, now: datetime, interval: timedelta, kind: str | None = None, *, morning: bool = True
) -> datetime:
    retry_at = now + interval
    if job is CollectionJob.DAILY_RAW_KIS and morning and kind not in _NO_MORNING_RETRY:
        return _morning_retry(now, retry_at)
    if job not in _SAME_DAY_TIMES:
        return retry_at
    # 그날이 지나면 되살릴 수 없으므로 자정 전에 한 번 더 해 본다.
    last_try = datetime.combine(now.astimezone(_KST).date(), SAME_DAY_LAST_TRY, _KST)
    return min(retry_at, last_try) if now < last_try else retry_at


def _morning_retry(now: datetime, retry_at: datetime) -> datetime:
    """평일 06:30~08:30에는 저녁 일봉의 다음 시도를 10분 뒤로 당긴다(06:30 전이면 06:30으로)."""
    local = now.astimezone(_KST)
    if local.weekday() >= 5:
        return retry_at
    start = datetime.combine(local.date(), MORNING_RETRY_START, _KST)
    end = datetime.combine(local.date(), MORNING_RETRY_END, _KST)
    sooner = max(start, now + MORNING_RETRY_INTERVAL)
    return min(retry_at, sooner) if sooner <= end else retry_at
