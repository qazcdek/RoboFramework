"""수집기들이 함께 쓰는 실패 처리. 에러 종류만 보고 다시 시도하거나 멈춘다.

@doc: knowledge/semantic/design/Data.md#8-실패-처리
"""

import errno
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time

from roboframework.market import Market, require_aware
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.storage import FailureLog, FailureRecord, StopLog, StopRecord, StorageError

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR


@dataclass(frozen=True, slots=True, kw_only=True)
class _Policy:
    """에러 종류 하나의 처리. 설계 8.1의 한 줄이다."""

    stop_after: int
    # 다시 시도하기 전에 기다릴 초. 비었으면 다시 시도하지 않는다.
    waits: tuple[float, ...] = ()
    # 사용자가 먼저 고쳐야 다시 시작할 수 있으면 참.
    needs_user: bool = False
    action: str


_POLICIES = {
    FailureKind.AUTH: _Policy(
        stop_after=1, needs_user=True, action="키, 만료일, 이용 신청, 허용 IP를 확인한다."
    ),
    FailureKind.RATE_LIMIT: _Policy(
        stop_after=3, waits=(2, 10), action="할 일 없음. 되풀이되면 호출 간격을 늘린다."
    ),
    FailureKind.DAILY_LIMIT: _Policy(
        stop_after=1, action="할 일 없음. 한도가 초기화된 뒤 이어서 받는다."
    ),
    FailureKind.TRANSIENT: _Policy(
        stop_after=3,
        waits=(5, 30),
        action="할 일 없음. 되풀이되면 인터넷 연결과 공급원의 공지를 확인한다.",
    ),
    FailureKind.INSTRUMENT: _Policy(stop_after=3, action="적힌 종목과 코드를 확인한다."),
    FailureKind.MALFORMED: _Policy(
        stop_after=1,
        needs_user=True,
        action="공급원의 응답 형식이 바뀌었는지 확인하고 프로그램을 고친다.",
    ),
    FailureKind.STORAGE: _Policy(
        stop_after=1,
        needs_user=True,
        action="디스크의 남은 공간, 폴더 권한, 로그에 적힌 깨진 파일을 확인한다.",
    ),
    FailureKind.UNKNOWN: _Policy(
        stop_after=3, waits=(5, 30), action="적힌 코드의 뜻을 찾아 에러 종류에 더한다."
    ),
}

# DART가 요청을 거절할 때 넘기는 쪽. 같은 요청에는 같은 답이 오므로 되풀이하지 않는다.
# @doc: knowledge/semantic/design/Data.md#81-처리표
DART_ERROR_PAGE = "error1.html"
# 서로 다른 요청이 이만큼 잇따라 거절되면 요청의 탓이 아니라고 보고 그날은 멈춘다.
_REFUSED_STOP_AFTER = 3
# 종류의 할 일로는 모자라는 코드의 할 일.
_CODE_ACTIONS = {
    DART_ERROR_PAGE: "DART가 요청을 거절했다. 요청의 모양 때문이거나 막혔거나 장애일 수 있다. 다음 실행이 다시 "
    "묻는다. 며칠 이어지면 로그에 적힌 요청과 DART의 공지를 확인한다.",
}

# 종류의 간격으로는 풀리지 않는 코드의 최소 간격(초).
_CODE_WAITS = {"EGW00133": 61.0}

# 무엇을 물어도 나는 것이 아니라 그 날이나 종목 탓일 수 있는 종류.
_ITEM_KINDS = frozenset(
    {
        FailureKind.INSTRUMENT,
        FailureKind.TRANSIENT,
        FailureKind.MALFORMED,
        FailureKind.UNKNOWN,
    }
)
_EARLIEST = datetime.min.replace(tzinfo=UTC)


class CollectionStopped(Exception):
    """수집이 멈췄다. 공급원의 글은 원인 예외에만 있다.

    @doc: knowledge/semantic/design/Data.md#85-failureguard
    """

    def __init__(self, record: StopRecord) -> None:
        super().__init__(
            f"{record.collector} stopped: kind={record.kind} code={record.code} "
            f"day={record.day} symbol={record.symbol}"
        )
        self.record = record

    @property
    def reason(self) -> str:
        """멈춘 이유의 종류와 코드."""
        return _reason_text(self.record.kind, self.record.code)

    @property
    def may_be_item(self) -> bool:
        """멈춘 날이나 종목 탓일 수 있으면 참."""
        return self.record.kind in _ITEM_KINDS


def failure_reason(error: MarketDataError) -> str:
    """실패의 종류와 코드만 담은 글을 돌려준다. 예외의 글은 키가 샐 수 있어 넣지 않는다.

    @doc: knowledge/semantic/design/Data.md#85-failureguard
    """
    return _reason_text(error.kind.value, error.code)


def storage_failure(error: Exception) -> MarketDataError:
    """저장소의 예외를 종류와 코드가 있는 실패로 바꾼다.

    @doc: knowledge/semantic/design/Data.md#85-failureguard
    """
    if isinstance(error, OSError):
        code = errno.errorcode.get(error.errno, type(error).__name__)
        return MarketDataError(str(error), kind=FailureKind.STORAGE, code=code)
    is_storage = isinstance(error, StorageError)
    kind = FailureKind.STORAGE if is_storage else FailureKind.MALFORMED
    return MarketDataError(str(error), kind=kind, code=type(error).__name__)


def in_turn[T](items: Iterable[T], failed_at: Callable[[T], datetime | None]) -> list[T]:
    """실패하지 않은 것을 원래 순서대로, 그 뒤에 실패한 지 오래된 것부터 늘어놓는다.

    @doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례
    """

    def turn(item: T) -> tuple[bool, datetime]:
        moment = failed_at(item)
        return moment is not None, moment or _EARLIEST

    return sorted(items, key=turn)


class FailureGuard:
    """수집 단계 하나의 실패를 세고, 다시 시도하고, 멈춘다.

    @doc: knowledge/semantic/design/Data.md#85-failureguard
    """

    def __init__(
        self,
        *,
        collector: str,
        stops: StopLog,
        clock: Callable[[], datetime],
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        failures: FailureLog | None = None,
    ) -> None:
        self._collector = collector
        self._stops = stops
        self._clock = clock
        self._sleep = sleep if sleep is not None else time.sleep
        self._on_stop = on_stop
        self._failures = failures
        self._failed: dict[str, FailureRecord] = {}
        self._counts: Counter[tuple[FailureKind, str | None]] = Counter()
        self._open_stop: StopRecord | None = None
        self._has_success = False

    def start(self) -> None:
        """실행을 시작한다. 하루 한도나 잇따른 거절로 쉬는 동안이면 부르지 않고 멈춘다."""
        self._has_success = False
        record = self.storage(lambda: self._stops.read(_MARKET, self._collector))
        self._open_stop = record if record is not None and record.is_open else None
        if (
            self._open_stop is not None
            and _rests_until_resume(self._open_stop)
            and self._open_stop.resume_at is not None
            and self._clock() < self._open_stop.resume_at
        ):
            raise CollectionStopped(self._open_stop)

    def start_anyway(self) -> CollectionStopped | None:
        """start()와 같되, 멈춤 기록이 깨졌으면 그 멈춤을 돌려주고 계속하게 한다."""
        try:
            self.start()
        except CollectionStopped as stop:
            if stop.record.kind != FailureKind.STORAGE:
                raise
            # 멈춤 기록은 잃어도 되지만, 지나가면 되살릴 수 없는 자료가 있다.
            return stop
        return None

    def call[T](
        self,
        fetch: Callable[[], T],
        *,
        day: date | None = None,
        symbol: str | None = None,
        key: str | None = None,
        skippable: bool = False,
        known: str | None = None,
        refusable: bool = False,
    ) -> T:
        """공급원을 부른다. 아직 올라오지 않은 자료와, skippable인 종목만의 실패는 그대로 낸다.

        known은 전에 적은 실패의 까닭이다. 같은 까닭으로 멈추면 알리지 않는다.
        DART_ERROR_PAGE의 거절은 되풀이하지 않는다. refusable이면 그대로 내어 부르는 쪽이 그 요청만 지나가게
        하고, 서로 다른 요청이 잇따라 거절되면 멈춘다. 전에도 거절된 요청(known)은 잇따름에 세지 않는다.
        """
        while True:
            try:
                result = fetch()
            except MarketDataError as error:
                if error.kind is FailureKind.NOT_READY:
                    _LOG.info("%s day=%s symbol=%s is not ready", self._collector, day, symbol)
                    raise
                if error.code == DART_ERROR_PAGE:
                    self._remember(key, error)
                    if not refusable:
                        raise self._stop(error, day, symbol, known) from error
                    if failure_reason(error) != known and self._count(error) >= _REFUSED_STOP_AFTER:
                        raise self._stop(error, day, symbol, known, rests=True) from error
                    raise
                count = self._count(error)
                policy = _POLICIES[error.kind]
                is_instrument = error.kind is FailureKind.INSTRUMENT
                if count >= policy.stop_after or (is_instrument and not skippable):
                    self._remember(key, error)
                    raise self._stop(error, day, symbol, known) from error
                _LOG.warning(
                    "%s day=%s symbol=%s failed %d of %d: %s",
                    self._collector,
                    day,
                    symbol,
                    count,
                    policy.stop_after,
                    failure_reason(error),
                )
                if is_instrument:
                    self._remember(key, error)
                    raise
                self._sleep(max(policy.waits[count - 1], _CODE_WAITS.get(error.code, 0)))
            else:
                self._counts.clear()
                self._has_success = True
                self._forget(key)
                stop = self._open_stop
                if (
                    stop is not None
                    and stop.kind != FailureKind.STORAGE
                    and (stop.day, stop.symbol) == (day, symbol)
                ):
                    self._resolve(stop)
                return result

    def storage[T](
        self,
        action: Callable[[], T],
        *,
        day: date | None = None,
        symbol: str | None = None,
        key: str | None = None,
        known: str | None = None,
    ) -> T:
        """저장소를 읽거나 쓴다. 실패하면 바로 멈춘다."""
        try:
            return action()
        except (StorageError, OSError, ValueError) as error:
            _LOG.error("%s storage failed: %s", self._collector, error)
            failure = storage_failure(error)
            self._remember(key, failure)
            raise self._stop(failure, day, symbol, known) from error

    def in_turn[T](self, items: Iterable[T], key: Callable[[T], str]) -> list[T]:
        """받을 것을 차례대로 늘어놓는다. 전에 실패한 것은 오래된 것부터 뒤에 둔다."""
        if self._failures is not None:
            log = self._failures
            self._failed = self.storage(lambda: log.read(_MARKET, self._collector))

        def failed_at(item: T) -> datetime | None:
            record = self._failed.get(key(item))
            return None if record is None else record.failed_at

        return in_turn(items, failed_at)

    def forget_except(self, keys: Iterable[str]) -> None:
        """in_turn() 뒤에 부른다. keys에 없는 실패 기록을 지운다.

        받을 것의 이름이 회차마다 다시 정해질 때, 더는 받을 것이 아닌 옛 이름의 기록이 남지 않게 한다.
        """
        keep = set(keys)
        for key in [key for key in self._failed if key not in keep]:
            self._forget(key)

    def in_turn_anyway[T](
        self, items: Iterable[T], key: Callable[[T], str]
    ) -> tuple[list[T], CollectionStopped | None]:
        """in_turn()과 같되, 실패 기록이 깨졌으면 비우고 원래 순서와 그 멈춤을 돌려준다."""
        items = list(items)
        try:
            return self.in_turn(items, key), None
        except CollectionStopped as stop:
            self._failed = {}
            log = self._failures
            try:
                log.clear(_MARKET, self._collector)
            except OSError as error:
                # 비우지도 못하면 이 수집기는 실패를 적지 않는다. 쓰려다 멈추면 나머지를 못 받는다.
                _LOG.error("cannot clear the failures of %s: %s", self._collector, error)
                self._failures = None
            return items, stop

    def finish(self) -> None:
        """할 일을 끝까지 마쳤다. 남은 멈춤을 푼다."""
        stop = self._open_stop
        if stop is not None and (self._has_success or stop.kind == FailureKind.STORAGE):
            self._resolve(stop)

    def _remember(self, key: str | None, error: MarketDataError) -> None:
        if key is not None and error.kind in _ITEM_KINDS:
            self._put(key, FailureRecord(failed_at=self._clock(), reason=failure_reason(error)))

    def _forget(self, key: str | None) -> None:
        if key is not None and key in self._failed:
            self._put(key, None)

    def _put(self, key: str, record: FailureRecord | None) -> None:
        if self._failures is None:
            return
        log = self._failures
        self.storage(lambda: log.put(_MARKET, self._collector, key, record))
        if record is None:
            del self._failed[key]
        else:
            self._failed[key] = record

    def _count(self, error: MarketDataError) -> int:
        reason = (error.kind, error.code)
        self._counts[reason] += 1
        return self._counts[reason]

    def _resolve(self, stop: StopRecord) -> None:
        resolved = replace(stop, resolved_at=self._clock())
        self.storage(lambda: self._stops.write(_MARKET, resolved))
        self._open_stop = None
        _LOG.info("%s resumed after %s", self._collector, stop.kind)

    def _stop(
        self,
        error: MarketDataError,
        day: date | None,
        symbol: str | None,
        known: str | None = None,
        *,
        rests: bool = False,
    ) -> CollectionStopped:
        self._counts.clear()
        policy = _POLICIES[error.kind]
        now = require_aware(self._clock(), "clock()")
        resume_at = None if policy.needs_user else now
        if rests or error.kind is FailureKind.DAILY_LIMIT:
            tomorrow = _local_date(now) + timedelta(days=1)
            resume_at = datetime.combine(tomorrow, clock_time(), _MARKET.timezone)
        record = StopRecord(
            collector=self._collector,
            kind=error.kind.value,
            code=error.code,
            day=day,
            symbol=symbol,
            action=_CODE_ACTIONS.get(error.code, policy.action),
            stopped_at=now,
            resume_at=resume_at,
        )
        _LOG.error(
            "%s stopped_at=%s resume_at=%s action=%s",
            CollectionStopped(record),
            record.stopped_at,
            record.resume_at,
            record.action,
        )
        is_repeated = failure_reason(error) == known or self._is_repeated_limit(record)
        self._open_stop = record
        try:
            self._stops.write(_MARKET, record)
        except (OSError, StorageError) as write_error:
            # 디스크가 가득 찬 멈춤은 기록도 쓰지 못한다. 알림과 예외는 그래도 나가야 한다.
            _LOG.error("cannot write the stop of %s: %s", self._collector, write_error)
        if self._on_stop is not None and not is_repeated:
            try:
                self._on_stop(record)
            except Exception as notify_error:
                # 알림 예외의 글에는 알림 서비스의 키가 있을 수 있다.
                _LOG.error("on_stop failed: %s", type(notify_error).__name__)
        return CollectionStopped(record)

    def _is_repeated_limit(self, record: StopRecord) -> bool:
        """그날 이미 알린 하루 한도나 거절이면 참."""
        if not _rests_until_resume(record):
            return False
        try:
            earlier = self._stops.read_all(_MARKET)
        except (OSError, StorageError):
            return False
        return any(
            item.kind == record.kind
            and _local_date(item.stopped_at) == _local_date(record.stopped_at)
            and (
                item.collector == record.collector
                or (item.code is not None and item.code == record.code)
            )
            for item in earlier
        )


def _rests_until_resume(record: StopRecord) -> bool:
    """resume_at까지 부르지 않는 멈춤인지. 다른 멈춤은 다음 실행이 바로 불러 본다."""
    return record.kind == FailureKind.DAILY_LIMIT or record.code == DART_ERROR_PAGE


def _reason_text(kind: str, code: str | None) -> str:
    return kind if code is None else f"{kind} {code}"


def _local_date(moment: datetime) -> date:
    return moment.astimezone(_MARKET.timezone).date()
