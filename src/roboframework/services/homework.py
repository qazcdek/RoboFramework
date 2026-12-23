"""숙제 서비스: 주말마다와 예약한 때에 숙제를 한 번에 하나씩 돌리고, 멈추면 다음에 이어 한다.

@doc: knowledge/semantic/design/Deploy.md#12-숙제-서비스
"""

import fcntl
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Mapping
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from roboframework.market import Market, require_aware
from roboframework.services.collection_settings import data_dir_from_env
from roboframework.services.runner import LOGGER_NAME, error_place

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_FINISHED = frozenset({"done", "failed", "skipped"})
_WEEK_NAME = re.compile(r"\d{4}-W\d{2}")
_BOOKED_NAME = re.compile(r"(\d{4}-W\d{2})-B([1-9]\d*)")
BOOKING_TIME_FORMAT = "%Y-%m-%d %H:%M"

JOURNAL_DIR_ENV = "ROBOFRAMEWORK_JOURNAL_DIR"
RESEARCH_SETTINGS_ENV = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
SCREENING_DIR_ENV = "ROBOFRAMEWORK_SCREENING_DIR"
HOMEWORK_DIR_ENV = "ROBOFRAMEWORK_HOMEWORK_DIR"

# 끝 시각 앞 이만큼부터는 어림이 남은 시간보다 긴 할 일을 시작하지 않는다.
LATE_HOURS = timedelta(hours=6)
# 마친 적이 없는 종류의 할 일의 어림. LATE_HOURS와 같아 마지막 6시간에는 시작하지 않는다.
UNKNOWN_ESTIMATE = LATE_HOURS
# 12시의 수집(테마·업종 파일, ETF 구성)과 겹치지 않게 새 할 일을 시작하지 않는 때.
NOON_BREAK = (time(11, 30), time(12, 30))
# 할 일이 없을 때 시계를 다시 보는 간격.
MAX_WAIT = timedelta(seconds=60)


@dataclass(frozen=True, slots=True, kw_only=True)
class HomeworkSettings:
    """숙제 서비스의 폴더와 연구 설정 파일. 키는 필요 없다.

    @doc: knowledge/semantic/design/Deploy.md#121-설정
    """

    data_dir: Path
    journal_dir: Path
    research_settings: Path
    screening_dir: Path
    homework_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "HomeworkSettings":
        """환경 변수에서 읽는다. 없거나 틀린 경로는 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#121-설정
        """
        data_dir = data_dir_from_env(environ)
        journal_dir = _existing(environ, JOURNAL_DIR_ENV, None, folder=True)
        return cls(
            data_dir=data_dir,
            journal_dir=journal_dir,
            research_settings=_existing(environ, RESEARCH_SETTINGS_ENV, None, folder=False),
            screening_dir=_existing(
                environ, SCREENING_DIR_ENV, journal_dir.parent / "screenings", folder=True
            ),
            homework_dir=_existing(
                environ, HOMEWORK_DIR_ENV, journal_dir.parent / "homework", folder=True
            ),
        )


def homework_dir_from_env(environ: Mapping[str, str]) -> Path:
    """예약 명령이 쓰는 숙제 폴더. HomeworkSettings.from_env와 같은 기본값과 검사다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    journal_dir = _existing(environ, JOURNAL_DIR_ENV, None, folder=True)
    return _existing(environ, HOMEWORK_DIR_ENV, journal_dir.parent / "homework", folder=True)


def is_homework_configured(environ: Mapping[str, str]) -> bool:
    """숙제의 상태를 보일지. 시도 기록 폴더가 정해져 있으면 참이다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    return bool(environ.get(JOURNAL_DIR_ENV))


def _existing(
    environ: Mapping[str, str], name: str, default: Path | None, *, folder: bool
) -> Path:
    raw = environ.get(name, "")
    if not raw:
        if default is None:
            raise ValueError(f"{name} is required")
        path = default
    else:
        try:
            path = Path(raw).expanduser()
        except RuntimeError as error:
            raise ValueError(f"{name}={raw!r}: {error}") from error
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path, got {str(path)!r}")
    if folder and not path.is_dir():
        raise ValueError(f"{name}: folder {str(path)!r} does not exist")
    if not folder and not path.is_file():
        raise ValueError(f"{name}: file {str(path)!r} does not exist")
    return path


# ── 때 ──────────────────────────────────────────────────────────────────


def homework_window(schedule: Mapping[str, str], now: datetime) -> tuple[datetime, datetime]:
    """now를 담은 숙제의 창(시작, 끝). 창 밖이면 다음 창이다. 시각은 한국 시각이다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    local = require_aware(now, "now").astimezone(_KST)
    start_day = _WEEKDAYS.index(schedule["weekday"])
    end_day = _WEEKDAYS.index(schedule["end_weekday"])
    start_at, end_at = _clock_time(schedule["start"]), _clock_time(schedule["end"])
    # 이번 주의 시작 요일부터 거꾸로 한 주를 보고, 끝이 지나지 않은 가장 이른 창을 고른다.
    back = (local.weekday() - start_day) % 7
    for offset in (-back - 7, -back, 7 - back):
        start = datetime.combine(local.date() + timedelta(days=offset), start_at, _KST)
        length = (end_day - start_day) % 7
        end = datetime.combine(start.date() + timedelta(days=length), end_at, _KST)
        if end <= start:
            end += timedelta(days=7)
        if local < end:
            return start, end
    raise AssertionError("unreachable: a window ends within two weeks")


def _clock_time(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def in_noon_break(now: datetime) -> bool:
    """11:30~12:30(한국 시각)이면 참. 12시의 수집과 겹치지 않게 새 할 일을 시작하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    local = require_aware(now, "now").astimezone(_KST).time()
    return NOON_BREAK[0] <= local < NOON_BREAK[1]


def estimate_seconds(book: Any, kind: str) -> float:
    """같은 종류의 할 일이 마친 시간 가운데 가장 긴 것. 마친 적이 없으면 UNKNOWN_ESTIMATE.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    longest = 0.0
    for week in book.weeks():
        found = book.week(week)
        kinds = {task["id"]: task.get("kind") for task in found.tasks.get("tasks", ())}
        for task_id, progress in found.progress.items():
            if kinds.get(task_id) == kind and progress.get("status") == "done":
                longest = max(longest, float(progress.get("seconds") or 0))
    return longest or UNKNOWN_ESTIMATE.total_seconds()


def next_task(found: Any) -> Mapping[str, Any] | None:
    """run_week가 다음에 할 할 일. 모두 끝났으면 None.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    for task in found.tasks.get("tasks", ()):
        if found.status(task["id"]) not in _FINISHED:
            return task
    return None


def pause_reason(book: Any, week: str, now: datetime) -> str | None:
    """지금 새 할 일을 시작하지 않는 까닭. 시작해도 되면 None.

    @doc: knowledge/semantic/design/Deploy.md#122-때
    """
    start, end = homework_window(book.plan().schedule, now)
    if now < start or now >= end:
        return "outside the homework window"
    if in_noon_break(now):
        return "the noon collection runs"
    left = end - now
    if left <= LATE_HOURS:
        # 아직 정하지 않은 주는 정한 뒤 run_week가 할 일마다 다시 묻는다.
        task = next_task(book.week(week)) if week in book.weeks() else None
        estimate = None if task is None else estimate_seconds(book, task.get("kind", ""))
        if estimate is not None and estimate > left.total_seconds():
            return "the next task may not end before the window does"
    return None


# ── 상태 파일과 잠금 ─────────────────────────────────────────────────────


def _service_folder(homework_dir: Path) -> Path:
    return homework_dir / "service"


class HomeworkState:
    """숙제 폴더의 service/state.json. 마지막으로 마친 주와 끝난 예약 회차를 적는다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """

    def __init__(self, homework_dir: Path) -> None:
        self._path = _service_folder(homework_dir) / "state.json"
        self.last_finished_week: str | None = None
        self.finished_bookings: tuple[str, ...] = ()
        try:
            content = json.loads(self._path.read_text(encoding="utf-8"))
            content = content if isinstance(content, dict) else {}
            week = content.get("last_finished_week")
            self.last_finished_week = week if isinstance(week, str) else None
            names = content.get("finished_bookings")
            if isinstance(names, list):
                self.finished_bookings = tuple(name for name in names if isinstance(name, str))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            _LOG.warning("숙제 상태 파일을 읽을 수 없어 빈 상태로 시작한다: %s", type(error).__name__)

    def finish(self, week: str, now: datetime) -> None:
        """그 주를 마친 주로 적는다. 쓰지 못하면 로그만 남긴다."""
        self.last_finished_week = week
        self._save(now)

    def finish_booking(self, name: str, now: datetime) -> None:
        """그 예약 회차를 끝난 예약으로 적는다. 쓰지 못하면 로그만 남긴다."""
        if name not in self.finished_bookings:
            self.finished_bookings = (*self.finished_bookings, name)
        self._save(now)

    def _save(self, now: datetime) -> None:
        content = {
            "last_finished_week": self.last_finished_week,
            "finished_bookings": list(self.finished_bookings),
            "updated_at": now.astimezone(UTC).isoformat(),
        }
        temporary = self._path.with_name(self._path.name + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(content) + "\n", encoding="utf-8")
            os.replace(temporary, self._path)
        except OSError as error:
            _LOG.error("숙제 상태 파일을 쓸 수 없다: %s", type(error).__name__)


class HomeworkInUseError(Exception):
    """같은 숙제 폴더를 다른 숙제 서비스가 쓰고 있다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """


class HomeworkLock:
    """숙제 폴더의 service/service.lock을 with로 쥔다. 데이터 폴더에는 잠금을 잡지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """

    def __init__(self, homework_dir: Path) -> None:
        self._path = _service_folder(homework_dir) / "service.lock"
        self._descriptor: int | None = None

    def __enter__(self) -> "HomeworkLock":
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            raise HomeworkInUseError(
                f"another homework service is using {self._path.parent.parent}"
            ) from None
        self._descriptor = descriptor
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None


def is_homework_running(homework_dir: Path) -> bool:
    """숙제 서비스가 잠금을 쥐고 있으면 참.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    try:
        descriptor = os.open(_service_folder(homework_dir) / "service.lock", os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


# ── 예약 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Booking:
    """일회성 예약 하나. name은 회차 이름 `<주>-B<n>`, at은 예약 시각이다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """

    name: str
    at: datetime


def parse_booking_time(text: str) -> datetime:
    """"YYYY-MM-DD HH:MM"(한국 시각)을 읽는다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    try:
        moment = datetime.strptime(text, BOOKING_TIME_FORMAT)
    except (TypeError, ValueError):
        raise ValueError(f"booking time must look like 2026-12-23 13:30, got {text!r}") from None
    return moment.replace(tzinfo=_KST)


class HomeworkBookings:
    """숙제 폴더의 service/bookings.json. 쓰는 동안 service/bookings.lock을 쥔다.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """

    def __init__(self, homework_dir: Path) -> None:
        self._homework_dir = homework_dir
        self._path = _service_folder(homework_dir) / "bookings.json"

    def read(self) -> tuple[Booking, ...]:
        """예약들. 이른 시각부터다. 없으면 빈 것, 깨졌으면 ValueError."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        try:
            content = json.loads(text)
            found = []
            for item in content["bookings"]:
                name, at = item["name"], datetime.fromisoformat(item["at"])
                if not (isinstance(name, str) and _BOOKED_NAME.fullmatch(name)):
                    raise ValueError(f"bad booking name {name!r}")
                found.append(Booking(name, require_aware(at, "at")))
        except (TypeError, KeyError, ValueError) as error:
            raise ValueError(f"cannot read {self._path}: {error!r}") from error
        return tuple(sorted(found, key=lambda booking: (booking.at, booking.name)))

    def add(self, at: datetime, week_of: Callable[[datetime], str]) -> tuple[Booking, bool]:
        """at에 예약을 적는다. 같은 시각의 예약이 있으면 그것과 거짓을 돌려준다."""
        require_aware(at, "at")
        with self._locked():
            bookings = self.read()
            for booking in bookings:
                if booking.at == at:
                    return booking, False
            week = week_of(at)
            used = [_booked_number(booking.name, week) for booking in bookings]
            used += [_booked_number(name, week) for name in HomeworkState(self._homework_dir).finished_bookings]
            folder = self._homework_dir / "weeks"
            if folder.is_dir():
                used += [_booked_number(path.name, week) for path in folder.iterdir()]
            booking = Booking(f"{week}-B{max(used, default=0) + 1}", at)
            self._write((*bookings, booking))
            return booking, True

    def cancel(self, name: str) -> bool:
        """그 이름의 예약을 지운다. 없으면 거짓."""
        with self._locked():
            bookings = self.read()
            left = tuple(booking for booking in bookings if booking.name != name)
            if len(left) == len(bookings):
                return False
            self._write(left)
            return True

    def _write(self, bookings: tuple[Booking, ...]) -> None:
        content = {
            "bookings": [{"name": item.name, "at": item.at.isoformat()} for item in bookings]
        }
        temporary = self._path.with_name(self._path.name + ".tmp")
        temporary.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self._path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path.with_name("bookings.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)


def _booked_number(name: str, week: str) -> int:
    matched = _BOOKED_NAME.fullmatch(name)
    return int(matched.group(2)) if matched and matched.group(1) == week else 0


def booking_end(book: Any, booking: Booking) -> datetime:
    """예약의 끝: 예약 시각 + 지금 계획의 max_hours.

    @doc: knowledge/semantic/design/Deploy.md#126-일회성-예약
    """
    return booking.at + timedelta(hours=float(book.plan().budget["max_hours"]))


# ── 돌리기 ──────────────────────────────────────────────────────────────


class HomeworkWork(Protocol):
    """서비스가 부르는 숙제의 일. 진짜는 ExperimentHomework, 테스트는 가짜다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """

    book: Any

    def plan(self, name: str) -> None:
        """그 회차를 아직 정하지 않았으면 정해 적는다."""

    def run(
        self, name: str, should_stop: Callable[[], bool], *, ends_at: datetime | None = None
    ) -> Any:
        """그 회차의 할 일을 run_week로 돌린다. 예약 회차는 끝(ends_at)을 넘긴다."""


class ExperimentHomework:
    """실험 명령의 `homework run`과 같은 실행기로 plan_week, begin_week, run_week를 부른다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """

    def __init__(self, settings: HomeworkSettings, *, clock: Callable[[], datetime]) -> None:
        # 학습 라이브러리와 시세 모듈은 이 서비스에서만 가져온다.
        from roboframework.backtest import ResearchSettings
        from roboframework.experiments.homework import HomeworkBook
        from roboframework.experiments.journal import ExperimentJournal
        from roboframework.experiments.screening import ScreeningJournal

        self._settings = settings
        self._clock = clock
        self._research = ResearchSettings.from_json(
            settings.research_settings.read_text(encoding="utf-8")
        )
        self._journal = ExperimentJournal(settings.journal_dir)
        self._screenings = ScreeningJournal(settings.screening_dir)
        self.book = HomeworkBook(settings.homework_dir)

    def plan(self, week: str) -> None:
        """그 회차를 아직 정하지 않았으면 정해 적는다."""
        from roboframework.experiments.homework import plan_week
        from roboframework.experiments.journal import quarter_at

        if week in self.book.weeks():
            return
        tasks = plan_week(
            self.book.plan(),
            journal=self._journal,
            screenings=self._screenings,
            settings=self._research,
            week=week,
            quarter=quarter_at(self._clock()),
        )
        self.book.begin_week(week, tasks)

    def run(
        self, week: str, should_stop: Callable[[], bool], *, ends_at: datetime | None = None
    ) -> Any:
        """그 회차의 할 일을 run_week로 돌린다. 예약 회차는 끝(ends_at)을 넘긴다."""
        import functools

        from roboframework.backtest import StoredDailyMarketData, require_stored_indexes
        from roboframework.experiments.homework import run_week
        from roboframework.experiments.runner import ExperimentRunner

        today = self._clock().astimezone(_KST).date()
        data_dir = self._settings.data_dir
        runner = ExperimentRunner(
            journal=self._journal,
            settings=self._research,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=today),
            screenings=self._screenings,
            require_indexes=functools.partial(require_stored_indexes, data_dir, end=today),
        )
        extra: dict[str, Any] = {} if ends_at is None else {"ends_at": ends_at}
        return run_week(
            runner,
            self.book,
            week,
            journal=self._journal,
            screenings=self._screenings,
            clock=self._clock,
            should_stop=should_stop,
            **extra,
        )


class HomeworkLoop:
    """창 안에서 이번 주의 숙제를 돌리고, 멈추면 다음에 이어 한다.

    @doc: knowledge/semantic/design/Deploy.md#123-차례와-이어-하기
    """

    def __init__(
        self,
        work: HomeworkWork,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._work = work
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._state = HomeworkState(Path(work.book.directory))
        self._bookings = HomeworkBookings(Path(work.book.directory))
        self._warned_no_plan = False
        self._warned_bookings = False

    def run(self) -> None:
        """종료할 때까지 돈다."""
        from roboframework.experiments.homework import week_of

        while not self._stop.is_set():
            try:
                waited = self._step(week_of)
            except Exception as error:
                _LOG.error(
                    "숙제에서 예상하지 못한 오류가 났다: %s (%s)",
                    type(error).__name__,
                    error_place(error),
                )
                waited = False
            if not waited:
                self._wait(MAX_WAIT)

    def _step(self, week_of: Callable[[datetime], str]) -> bool:
        """한 번 해 본다. 스스로 기다렸으면 참이다."""
        book = self._work.book
        if not book.revisions():
            if not self._warned_no_plan:
                _LOG.warning(
                    "숙제의 계획이 없어 기다린다. 실험 명령의 homework plan --plan-file로 넣는다."
                )
                self._warned_no_plan = True
            return False
        now = self._clock()
        week = week_of(now)
        for old in book.weeks():
            if not _WEEK_NAME.fullmatch(old):
                continue
            if old < week and next_task(book.week(old)) is not None:
                _LOG.info("지난 주 %s의 남은 숙제를 skipped로 두고 요약한다.", old)
                self._work.run(old, lambda: False)
                self._state.finish(old, self._clock())
        booking = self._due_booking(now)
        if booking is not None:
            self._run_booking(booking)
            return False
        if self._state.last_finished_week == week:
            return False
        if pause_reason(book, week, now) is not None:
            return False
        self._work.plan(week)
        if next_task(book.week(week)) is None:
            self._state.finish(week, self._clock())
            return False
        _LOG.info("%s 숙제를 시작한다.", week)
        self._work.run(week, lambda: self._should_stop(week))
        if next_task(book.week(week)) is None:
            self._state.finish(week, self._clock())
            _LOG.info("%s 숙제를 마쳤다.", week)
            return False
        if self._stop.is_set():
            reason = "stopping"
        else:
            reason = pause_reason(book, week, self._clock()) or "tasks are left"
        _LOG.info("%s 숙제를 멈췄다: %s", week, reason)
        return False

    def _due_booking(self, now: datetime) -> Booking | None:
        """예약 시각이 지났고 끝나지 않은 가장 이른 예약."""
        try:
            bookings = self._bookings.read()
            self._warned_bookings = False
        except ValueError as error:
            if not self._warned_bookings:
                _LOG.warning("예약 파일을 읽을 수 없어 예약이 없는 것으로 본다: %s", error)
                self._warned_bookings = True
            return None
        for booking in bookings:
            if booking.at <= now and booking.name not in self._state.finished_bookings:
                return booking
        return None

    def _run_booking(self, booking: Booking) -> None:
        book = self._work.book
        name = booking.name
        end = booking_end(book, booking)
        planned = name in book.weeks()
        if self._clock() >= end:
            if planned and next_task(book.week(name)) is not None:
                _LOG.info("예약 %s의 끝이 지나 남은 숙제를 skipped로 두고 요약한다.", name)
                self._work.run(name, lambda: False, ends_at=end)
            else:
                _LOG.info("예약 %s의 끝이 지났다.", name)
            self._state.finish_booking(name, self._clock())
            return
        if in_noon_break(self._clock()):
            return
        self._work.plan(name)
        if next_task(book.week(name)) is None:
            self._state.finish_booking(name, self._clock())
            return
        _LOG.info("예약 %s 숙제를 시작한다.", name)
        self._work.run(name, lambda: self._should_stop_booking(name, end), ends_at=end)
        if next_task(book.week(name)) is None:
            self._state.finish_booking(name, self._clock())
            _LOG.info("예약 %s 숙제를 마쳤다.", name)
        else:
            _LOG.info("예약 %s 숙제를 멈췄다.", name)

    def _should_stop_booking(self, name: str, end: datetime) -> bool:
        if self._stop.is_set():
            return True
        now = self._clock()
        if now >= end:
            _LOG.info("새 숙제를 시작하지 않는다: the booking is over")
            return True
        if in_noon_break(now):
            _LOG.info("새 숙제를 시작하지 않는다: the noon collection runs")
            return True
        try:
            names = {booking.name for booking in self._bookings.read()}
        except ValueError:
            return False
        if name not in names:
            _LOG.info("새 숙제를 시작하지 않는다: the booking was cancelled")
            return True
        return False

    def _should_stop(self, week: str) -> bool:
        if self._stop.is_set():
            return True
        due = self._due_booking(self._clock())
        if due is not None:
            _LOG.info("예약 %s를 먼저 하려고 새 숙제를 시작하지 않는다.", due.name)
            return True
        reason = pause_reason(self._work.book, week, self._clock())
        if reason is not None:
            _LOG.info("새 숙제를 시작하지 않는다: %s", reason)
            return True
        return False

    def _wait(self, interval: timedelta) -> None:
        self._stop.wait(interval.total_seconds())


# ── 상태 보기 ────────────────────────────────────────────────────────────


def describe_homework(settings: HomeworkSettings, now: datetime) -> str:
    """숙제 서비스가 켜져 있는지, 지금 주의 할 일과 다음 시작 시각을 적은 글. 숙제 폴더를 읽기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#124-상태-파일-잠금-상태-보기
    """
    from roboframework.experiments.homework import HomeworkBook, week_of

    running = is_homework_running(settings.homework_dir)
    lines = ["[숙제]", f"  숙제 서비스: {'켜져 있음' if running else '꺼져 있음'}"]
    book = HomeworkBook(settings.homework_dir)
    try:
        revisions = book.revisions()
        if not revisions:
            lines.append("  계획이 없음. 실험 명령의 homework plan --plan-file로 넣는다.")
            return "\n".join(lines)
        plan = book.plan()
        week = week_of(now)
        lines.append(f"  계획: 판 {revisions[-1]}")
        if week in book.weeks():
            found = book.week(week)
            tasks = found.tasks.get("tasks", ())
            counts: dict[str, int] = {}
            for task in tasks:
                status = found.status(task["id"])
                counts[status] = counts.get(status, 0) + 1
            summary = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
            lines.append(f"  이번 주 {week}: 할 일 {len(tasks)}개 ({summary})")
            for task in tasks:
                status = found.status(task["id"])
                lines.append(f"    {task['id']} ({task.get('kind', '?')}): {status}")
        else:
            lines.append(f"  이번 주 {week}: 아직 정하지 않음")
        state = HomeworkState(settings.homework_dir)
        lines.append(f"  마지막으로 마친 주: {state.last_finished_week or '없음'}")
        lines.extend(_describe_bookings(settings.homework_dir, book, state, now))
        start, end = homework_window(plan.schedule, now)
        if state.last_finished_week == week or now >= end:
            start, _ = homework_window(plan.schedule, end + timedelta(days=1))
        if now < start:
            lines.append(f"  다음 시작: {start:%Y-%m-%d %H:%M} (한국 시각)")
        else:
            lines.append(f"  지금 창 안이다. 끝: {end:%Y-%m-%d %H:%M} (한국 시각)")
    except (OSError, ValueError, KeyError) as error:
        lines.append(f"  숙제 기록을 읽을 수 없음: {type(error).__name__}")
    return "\n".join(lines)


def _describe_bookings(
    homework_dir: Path, book: Any, state: HomeworkState, now: datetime
) -> list[str]:
    try:
        bookings = HomeworkBookings(homework_dir).read()
    except ValueError as error:
        return [f"  예약 파일을 읽을 수 없음: {error}"]
    if not bookings:
        return ["  예약: 없음"]
    lines = ["  예약:"]
    planned = set(book.weeks())
    for booking in bookings:
        if booking.name in state.finished_bookings:
            status = "끝남"
        elif booking.at <= now:
            status = "할 차례"
        else:
            status = "기다림"
        line = f"    {booking.name}: {booking.at.astimezone(_KST):%Y-%m-%d %H:%M} (한국 시각), {status}"
        if booking.name in planned:
            found = book.week(booking.name)
            tasks = found.tasks.get("tasks", ())
            done = sum(1 for task in tasks if found.status(task["id"]) in _FINISHED)
            line += f", 할 일 {done}/{len(tasks)}개 끝남"
        lines.append(line)
    return lines
