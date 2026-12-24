"""실시간 호가 서비스: 거래일마다 장중에 실시간 호가·체결 수집기를 한 번 돌린다.

받고 저장하는 일은 수집기가 하고, 서비스는 때, 넘길 종목, 다시 켜짐과 알림만 맡는다.

@doc: knowledge/semantic/design/Deploy.md#15-실시간-호가-서비스
"""

import fcntl
import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import TracebackType
from typing import Protocol

from roboframework.market import Market, require_aware
from roboframework.marketdata.kis import KisEnvironment
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.runner import LOGGER_NAME, error_place
from roboframework.services.targets import TARGETS_DIR_ENV, existing_path
from roboframework.services.telegram_folder import TELEGRAM_DIR_ENV, TelegramFolder
from roboframework.storage import RealtimeDayLog, RealtimeDayRecord

_LOG = logging.getLogger(LOGGER_NAME)
_MARKET = Market.KR
_KST = _MARKET.timezone

DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
SESSIONS_ENV = "ROBOFRAMEWORK_REALTIME_SESSIONS"
_SESSION_NAMES = {"live": KisEnvironment.LIVE, "paper": KisEnvironment.PAPER}
_KEY_PREFIX = {KisEnvironment.LIVE: "KIS", KisEnvironment.PAPER: "KIS_PAPER"}

# 동시호가가 개장 30분 전에 시작한다.
START_BEFORE_OPEN = timedelta(minutes=30)
# 수집기가 끊는 때(장 끝 10분 뒤). 이 뒤에 켜지면 그날은 하지 않는다.
END_TIME = time(15, 40)
RETRY_INTERVAL = timedelta(minutes=1)
CHECK_INTERVAL = timedelta(seconds=30)


@dataclass(frozen=True, slots=True, kw_only=True)
class RealtimeServiceSettings:
    """실시간 호가 서비스의 설정.

    @doc: knowledge/semantic/design/Deploy.md#151-설정
    """

    data_dir: Path
    holidays_file: Path
    environments: tuple[KisEnvironment, ...] = (KisEnvironment.LIVE, KisEnvironment.PAPER)
    targets_dir: Path | None = None
    trading_dir: Path | None = None
    telegram_dir: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RealtimeServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#151-설정
        """
        return cls(
            data_dir=existing_path(environ, DATA_DIR_ENV, folder=True),
            holidays_file=existing_path(environ, HOLIDAYS_ENV, folder=False),
            environments=_environments(environ),
            targets_dir=_optional_folder(environ, TARGETS_DIR_ENV),
            trading_dir=_optional_folder(environ, TRADING_DIR_ENV),
            telegram_dir=_optional_folder(environ, TELEGRAM_DIR_ENV),
        )

    def key_names(self) -> tuple[str, ...]:
        """연 세션이 읽는 키 이름.

        @doc: knowledge/semantic/design/Deploy.md#155-키
        """
        return tuple(
            f"{_KEY_PREFIX[environment]}_{part}"
            for environment in self.environments
            for part in ("APP_KEY", "APP_SECRET")
        )


def _environments(environ: Mapping[str, str]) -> tuple[KisEnvironment, ...]:
    raw = environ.get(SESSIONS_ENV, "").strip() or "live,paper"
    names = [name.strip().lower() for name in raw.split(",") if name.strip()]
    if not names or any(name not in _SESSION_NAMES for name in names) or len(set(names)) != len(names):
        raise ValueError(f"{SESSIONS_ENV}={raw!r} must list live and/or paper once each")
    return tuple(_SESSION_NAMES[name] for name in names)


def _optional_folder(environ: Mapping[str, str], name: str) -> Path | None:
    return existing_path(environ, name, folder=True) if environ.get(name, "").strip() else None


def check_keys(settings: RealtimeServiceSettings, lookup: Callable[[str], str | None]) -> None:
    """연 세션의 키 이름이 키 저장소나 환경 변수에 있는지 본다. 없으면 이름만 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#151-설정
    """
    for name in settings.key_names():
        try:
            value = lookup(name)
        except Exception as error:  # 키 저장소의 예외에는 이름과 경로만 있다.
            raise ValueError(f"{name}: {type(error).__name__}: {error}") from None
        if not value:
            raise ValueError(f"{name} is required (secret store or environment)")


class RealtimeInUseError(Exception):
    """같은 데이터 폴더로 다른 실시간 호가 서비스가 돌고 있다.

    @doc: knowledge/semantic/design/Deploy.md#153-다시-켜짐
    """


class RealtimeLock:
    """`<데이터 폴더>/services/realtime/service.lock`의 flock. `with`로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#153-다시-켜짐
    """

    def __init__(self, data_dir: Path) -> None:
        self._path = Path(data_dir) / "services" / "realtime" / "service.lock"
        self._descriptor: int | None = None

    def __enter__(self) -> "RealtimeLock":
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            raise RealtimeInUseError(f"another realtime service is using {self._path.parent}") from None
        self._descriptor = descriptor
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None


class Sessions(Protocol):
    """그날의 세션 묶음. RealtimeSessions가 이 모양이다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """

    def close(self) -> None:
        """세션을 모두 닫는다."""


class Collector(Protocol):
    """그날 수집기. RealtimeQuoteCollector가 이 모양이다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """

    def collect_day(self, *, holdings: tuple[str, ...], targets: tuple[str, ...]) -> RealtimeDayRecord:
        """그날 받아 쌓고 그날 기록을 돌려준다."""


# 세션 묶음, 수집기에 줄 시계, 수집기에 줄 기다리기로 수집기를 만든다.
MakeCollector = Callable[[Sessions, Callable[[], datetime], Callable[[float], None]], Collector]


class RealtimeLoop:
    """거래일마다 장중에 수집기를 한 번 돌린다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """

    def __init__(
        self,
        settings: RealtimeServiceSettings,
        make_sessions: Callable[[], Sessions],
        make_collector: MakeCollector,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._make_sessions = make_sessions
        self._make_collector = make_collector
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._calendar = MarketCalendar(settings.holidays_file)
        self._log = RealtimeDayLog(settings.data_dir)
        self._folder = TelegramFolder(settings.telegram_dir) if settings.telegram_dir else None
        self._done: set[date] = set()
        self._retry_at: datetime | None = None
        self._told: set[tuple[date, str]] = set()

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(CHECK_INTERVAL.total_seconds())

    def tick(self) -> None:
        """할 때가 되었고 그날이 끝나지 않았으면 수집기를 부른다."""
        now = self._now()
        day = now.astimezone(_KST).date()
        if day in self._done:
            return
        try:
            if not self._calendar.is_trading_day(day):
                return
            start = datetime.combine(day, self._calendar.open_time(day), _KST) - START_BEFORE_OPEN
        except MarketCalendarError as error:
            self._tell_once(day, "calendar", f"[실시간] {day} 휴장일을 알 수 없어 오늘은 받지 않는다: {error}")
            return
        end = datetime.combine(day, END_TIME, _KST)
        if now < start or now >= end:
            return
        if self._retry_at is not None and now < self._retry_at:
            return
        earlier = self._log.read(_MARKET, day)
        if earlier is not None and earlier.finished_at is not None:
            self._done.add(day)
            return
        self._collect(day)

    def _collect(self, day: date) -> None:
        holdings, targets = self._holdings(), self._targets(day)
        _LOG.info("collecting realtime quotes of %s: %d holdings, %d targets", day, len(holdings), len(targets))
        sessions = self._make_sessions()
        try:
            collector = self._make_collector(sessions, self._collector_clock, self._stop.wait)
            record = collector.collect_day(holdings=holdings, targets=targets)
        except Exception as error:
            # 예외의 글에는 키가 있을 수 있다.
            kind = type(error).__name__
            _LOG.error("realtime quotes of %s stopped: %s (%s)", day, kind, error_place(error))
            self._retry_at = self._now() + RETRY_INTERVAL
            self._tell_once(day, "failed", f"[실시간] {day} 호가 수집이 멈췄다: {kind}. 1분 뒤 다시 붙는다.")
            return
        finally:
            sessions.close()
        self._retry_at = None
        if self._stop.is_set():
            # 멈춤 신호로 끝낸 날은 끝나지 않은 것으로 되돌려, 다시 켜면 이어 받게 한다.
            self._log.write(_MARKET, replace(record, finished_at=None, saved_at=self._now()))
            _LOG.info("realtime quotes of %s paused by the stop signal", day)
            return
        self._done.add(day)
        if not sum(record.rows.values()) or record.gaps:
            rows = ", ".join(f"{kind} {count}" for kind, count in sorted(record.rows.items())) or "없음"
            self._tell_once(day, "finished", f"[실시간] {day} 호가 수집을 마쳤다: 행 {rows}, 빈 구간 {len(record.gaps)}개")

    def _collector_clock(self) -> datetime:
        """멈춤 신호가 오면 그날 끝 뒤를 주어 수집기가 받기를 끝내게 하는 시계."""
        now = self._now()
        return now + timedelta(days=1) if self._stop.is_set() else now

    def _holdings(self) -> tuple[str, ...]:
        folder = self._settings.trading_dir
        if folder is None:
            return ()
        try:
            from roboframework.trading.journal import OrderJournal

            positions = OrderJournal(folder).view().known.positions
            return tuple(sorted(item.symbol for item, quantity in positions.items() if quantity > 0))
        except Exception as error:
            _LOG.warning("cannot read the holdings in %s: %s", folder, type(error).__name__)
            return ()

    def _targets(self, day: date) -> tuple[str, ...]:
        folder = self._settings.targets_dir
        if folder is None:
            return ()
        path = folder / f"{day.isoformat()}.json"
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            weights = document["target"]["weights"]
            return tuple(dict.fromkeys(str(item["symbol"]) for item in weights))
        except FileNotFoundError:
            return ()
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
            _LOG.warning("cannot read the targets %s: %s", path, type(error).__name__)
            return ()

    def _tell_once(self, day: date, key: str, text: str) -> None:
        if (day, key) in self._told:
            return
        self._told.add((day, key))
        _LOG.warning("%s", text)
        if self._folder is None:
            return
        try:
            self._folder.post_text(text)
        except OSError as error:
            _LOG.error("cannot leave the realtime notice: %s", type(error).__name__)

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")
