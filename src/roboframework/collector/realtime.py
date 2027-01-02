"""한국투자증권 실시간 세션 나눠 쓰기, 종목 고르기, 장중 호가·체결·지수 수집기.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

import json
import logging
import os
import time as _time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic as _monotonic
from typing import Protocol

from roboframework.collector.intraday_watch import IntradayWatcher, WatchEvent
from roboframework.market import Market, require_aware
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis_realtime import (
    IndexTick,
    KisRealtimeClient,
    OrderBook,
    RealtimeChannel,
    RealtimeEvent,
    Trade,
    WebSocketConnection,
)
from roboframework.storage import (
    BookSnapshot,
    IndexValue,
    RawDailyBarStore,
    RealtimeDayLog,
    RealtimeDayRecord,
    RealtimeGap,
    RealtimeItem,
    RealtimeSelection,
    RealtimeStore,
    TradeTick,
)

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
_SLOTS = 41
# on_alerts가 이보다 오래 걸리면 로그에 남긴다.
_SLOW_ALERTS = timedelta(seconds=1)
# 동시호가가 시작하는 때에 붙고, 장이 끝나고 10분 뒤에 끊는다.
_CONNECT_AT = time(8, 30)
_DISCONNECT_AT = time(15, 40)
_CHANNEL_NAMES = {
    RealtimeChannel.ORDER_BOOK: "order_book",
    RealtimeChannel.TRADE: "trade",
    RealtimeChannel.INDEX: "index",
}
_CHANNELS_BY_NAME = {name: channel for channel, name in _CHANNEL_NAMES.items()}
_INDEXES = (KisIndexSeries.KOSPI, KisIndexSeries.KOSPI200)

Entry = tuple[RealtimeChannel, str]
# 빈 구간의 종류: None은 세션 전체(연결이 닫힘), 그 밖은 "MALFORMED", "MALFORMED <채널>",
# "REJECTED <채널> <키>"다.
Scope = str | None
Rejection = tuple[KisEnvironment, RealtimeChannel, str, datetime]
# retry_at 속성이 없는 세션(옛 연결, 시험의 가짜)을 가린다.
_NO_RETRY_AT = object()
# 마지막 정상 시세 뒤로 형식 오류만 이만큼 이어지면 받지 못한 때로 보고 빈 구간을 연다.
_GAP_AFTER = timedelta(seconds=5)
# 형식 오류 사이가 이만큼 비면 이어짐을 새로 잰다.
_BAD_RUN_BREAK = timedelta(minutes=1)
# 형식 오류의 수를 모아 로그에 남기는 간격.
_BAD_REPORT_EVERY = timedelta(minutes=1)
# 같은 종류의 앞 구간이 끝난 뒤 이 안에 시작한 구간은 하나로 합친다(다시 붙는 데 드는 틈).
_MERGE_WITHIN = timedelta(seconds=3)
# 무사히 받은 뒤 이만큼 실패 없이 지나야 이어진 실패가 끝난다(연결의 _ALIVE_RESET과 같다).
_STREAK_RESET = timedelta(minutes=1)
# 다른 세션의 다음 시세를 받도록, 시세가 오는 동안은 빈 연결을 짧게 기다린다.
_ACTIVE_READ_WAIT = 0.01
_RECENT_DATA = timedelta(seconds=1)


@dataclass(slots=True)
class _Timing:
    count: int = 0
    total: float = 0.0
    maximum: float | None = None

    def add(self, seconds: float) -> None:
        self.count += 1
        self.total += seconds
        if self.maximum is None or seconds > self.maximum:
            self.maximum = seconds

    def as_ms(self) -> dict[str, int | float | None]:
        return {
            "count": self.count,
            "mean_ms": round(self.total * 1000 / self.count, 1) if self.count else None,
            "max_ms": round(self.maximum * 1000, 1) if self.maximum is not None else None,
        }


@dataclass(slots=True)
class _SessionTiming:
    receive: _Timing = field(default_factory=_Timing)
    receive_errors: int = 0
    socket_read: _Timing = field(default_factory=_Timing)
    text_messages: int = 0
    event_age: defaultdict[str, _Timing] = field(default_factory=lambda: defaultdict(_Timing))

    def as_dict(self) -> dict[str, object]:
        return {
            "receive": self.receive.as_ms(),
            "receive_errors": self.receive_errors,
            "socket_read": self.socket_read.as_ms(),
            "text_messages": self.text_messages,
            "empty_reads": self.socket_read.count - self.text_messages,
            "event_age": {channel: timing.as_ms() for channel, timing in self.event_age.items()},
        }


class RealtimeClient(Protocol):
    """실시간 세션 하나. KisRealtimeClient가 이 모양이다.

    다음 시도 때를 정하는 세션은 retry_at 속성(datetime | None)도 내놓는다(13.4).

    @doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기
    """

    def subscribe(self, channel: RealtimeChannel, key: str | KisIndexSeries) -> None:
        """등록한다."""

    def unsubscribe(self, channel: RealtimeChannel, key: str | KisIndexSeries) -> None:
        """해제한다."""

    def receive(self, timeout: float = 1.0) -> tuple[RealtimeEvent, ...]:
        """메시지 하나를 기다려 사건으로 바꾼다."""

    def close(self) -> None:
        """연결을 닫는다."""


Listener = Callable[[KisEnvironment, RealtimeEvent], None]


def _default_client(
    *, environment: KisEnvironment, connect: Callable[[str], WebSocketConnection]
) -> RealtimeClient:
    return KisRealtimeClient.from_env(environment=environment, connect=connect)


def _default_connect(url: str) -> WebSocketConnection:
    from roboframework.marketdata.kis_realtime import open_websocket

    return open_websocket(url)


class RealtimeSessions:
    """앱키별 세션을 맡아 여러 쓰는 쪽에게 등록을 나눠 주고, 받은 사건을 나눠 준다.

    @doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기
    """

    def __init__(
        self,
        *,
        environments: Sequence[KisEnvironment] = (KisEnvironment.LIVE, KisEnvironment.PAPER),
        make_client: Callable[..., RealtimeClient] | None = None,
        connect: Callable[[str], WebSocketConnection] | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        error_wait: timedelta = timedelta(seconds=5),
        alert_after: timedelta = timedelta(minutes=10),
        slots: int = _SLOTS,
    ) -> None:
        environments = tuple(environments)
        if not environments or len(set(environments)) != len(environments):
            raise ValueError("environments must be distinct and not empty")
        for environment in environments:
            if not isinstance(environment, KisEnvironment):
                raise TypeError(f"environment must be KisEnvironment, got {environment!r}")
        if not isinstance(error_wait, timedelta) or error_wait < timedelta(0):
            raise ValueError("error_wait must be a non-negative timedelta")
        if not isinstance(alert_after, timedelta) or alert_after <= timedelta(0):
            raise ValueError("alert_after must be a positive timedelta")
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._sleep = sleep if sleep is not None else _time.sleep
        self._error_wait = error_wait
        self._alert_after = alert_after
        # 세션마다 이어진 실패 수, 이어짐이 시작된 때, 알렸는지와
        # 연결이 retry_at을 내놓지 않을 때 다시 부를 때.
        self._failures: Counter[KisEnvironment] = Counter()
        self._failing_since: dict[KisEnvironment, datetime] = {}
        # 마지막 실패 뒤 처음 무사히 받은 때.
        self._ok_since: dict[KisEnvironment, datetime] = {}
        self._retry_at: dict[KisEnvironment, datetime] = {}
        self._alerted: set[KisEnvironment] = set()
        self._slots = slots
        make = make_client if make_client is not None else _default_client
        inner = connect if connect is not None else _default_connect
        self._clients: dict[KisEnvironment, RealtimeClient] = {}
        self._timing: defaultdict[KisEnvironment, _SessionTiming] = defaultdict(_SessionTiming)
        self._connects: Counter[KisEnvironment] = Counter()
        self._alive: dict[KisEnvironment, datetime] = {}
        self._open_gaps: dict[tuple[KisEnvironment, Scope], RealtimeGap] = {}
        self._gaps: list[tuple[Scope, RealtimeGap]] = []
        # 연결이 마지막으로 받은 글의 채널(시세 글이 아니면 None).
        self._last_text: dict[KisEnvironment, RealtimeChannel | None] = {}
        # (세션, 채널 또는 None=어느 채널이든)마다 마지막 정상 시세와 그 뒤 형식 오류의 이어짐.
        self._last_data: dict[tuple[KisEnvironment, RealtimeChannel | None], datetime] = {}
        self._bad_since: dict[tuple[KisEnvironment, RealtimeChannel | None], datetime] = {}
        self._bad_last: dict[tuple[KisEnvironment, RealtimeChannel | None], datetime] = {}
        self._bad_counts: dict[KisEnvironment, Counter[str]] = {}
        self._bad_reported: dict[KisEnvironment, datetime] = {}
        self._rejected: dict[KisEnvironment, set[Entry]] = {}
        self._rejections: list[Rejection] = []
        self._errors: Counter[str] = Counter()
        self._owners: dict[tuple[str, KisEnvironment], tuple[Entry, ...]] = {}
        self._listeners: list[Listener] = []
        self.started_at: datetime | None = None
        for environment in environments:
            self._clients[environment] = make(
                environment=environment, connect=self._watch(environment, inner)
            )

    @property
    def environments(self) -> tuple[KisEnvironment, ...]:
        """맡은 세션의 환경."""
        return tuple(self._clients)

    def assign(
        self,
        owner: str,
        environment: KisEnvironment,
        entries: Iterable[tuple[RealtimeChannel, str | KisIndexSeries]],
    ) -> None:
        """owner의 그 세션 등록을 entries로 바꾼다. 한도를 넘으면 되돌리고 그 예외를 낸다."""
        client = self._client(environment)
        wanted = tuple(dict.fromkeys(_entry(channel, key) for channel, key in entries))
        before = self._active(environment)
        previous = self._owners.get((owner, environment), ())
        self._owners[(owner, environment)] = wanted
        after = self._active(environment)
        removed = [item for item in before if item not in after]
        added = [item for item in after if item not in before]
        done: list[Entry] = []
        try:
            for item in removed:
                client.unsubscribe(*_key(item))
            for item in added:
                client.subscribe(*_key(item))
                done.append(item)
        except MarketDataError:
            self._owners[(owner, environment)] = previous
            for item in done:
                client.unsubscribe(*_key(item))
            for item in removed:
                client.subscribe(*_key(item))
            raise

    def capacity(self, environment: KisEnvironment) -> int:
        """그 세션에 더 등록할 수 있는 건수."""
        self._client(environment)
        return self._slots - len(self._active(environment))

    def add_listener(self, listener: Listener) -> None:
        """받은 사건을 줄 쪽을 더한다."""
        if not callable(listener):
            raise TypeError("listener must be callable")
        self._listeners.append(listener)

    def remove_listener(self, listener: Listener) -> None:
        """사건을 줄 쪽에서 뺀다."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def poll(self, timeout: float = 0.5) -> int:
        """등록이 있는 세션마다 사건을 받아 나눠 주고 받은 수를 돌려준다."""
        received = 0
        polled = False
        waits: list[datetime] = []
        active = {environment for (_, environment), entries in self._owners.items() if entries}
        short_wait = (
            _ACTIVE_READ_WAIT
            if len(active) > 1
            and all(isinstance(self._clients[environment], KisRealtimeClient) for environment in active)
            and isinstance(timeout, int | float) and not isinstance(timeout, bool)
            and timeout > _ACTIVE_READ_WAIT
            else None
        )
        recently_received = False
        if short_wait is not None:
            now = self._clock()
            recently_received = any(
                timedelta(0) <= now - last < _RECENT_DATA
                for (environment, scope), last in self._last_data.items()
                if environment in active and scope is None
            )
        for environment, client in self._clients.items():
            if not self._active(environment):
                continue
            if self.started_at is None:
                self.started_at = self._clock()
            retry_at = self._next_try(environment, client)
            if retry_at is not None and self._clock() < retry_at:
                # 실패가 이어진 세션만 쉰다. 다른 세션은 그대로 받는다.
                waits.append(retry_at)
                continue
            polled = True
            timing = self._timing[environment]
            read_wait = short_wait if short_wait is not None and (received or recently_received) else timeout
            try:
                started = _monotonic()
                try:
                    events = client.receive(read_wait)
                finally:
                    timing.receive.add(_monotonic() - started)
            except MarketDataError as error:
                timing.receive_errors += 1
                self._failed(environment, client, error)
                continue
            self._succeeded(environment)
            for event in events:
                received += 1
                self._data(environment, event)
                for listener in list(self._listeners):
                    try:
                        listener(environment, event)
                    except Exception as error:  # 듣는 쪽 하나가 다른 쪽을 막지 않게 한다.
                        _LOG.error("realtime listener failed: %s", type(error).__name__)
        if not polled and waits:
            # 모두 쉬는 중이면 바쁘게 돌지 않되, 부르는 쪽의 감시 확인이 돌 만큼만 잔다.
            rest = (min(waits) - self._clock()).total_seconds()
            self._sleep(max(0.0, min(timeout, rest)))
        if self._bad_counts:
            self._report_malformed(force=False)
        return received

    def gaps(self) -> tuple[RealtimeGap, ...]:
        """닫힌 빈 구간과 열린 빈 구간."""
        return (*(gap for _, gap in self._gaps), *self._open_gaps.values())

    def rejections(self) -> tuple[Rejection, ...]:
        """거부된 등록(환경, 채널, 종목 코드나 지수 이름, 안 때). 등록마다 한 번."""
        return tuple(self._rejections)

    def errors(self) -> dict[str, int]:
        """실패의 종류별 횟수."""
        return dict(self._errors)

    def _take_timing(self) -> dict[str, dict[str, object]]:
        values = {environment.value: timing.as_dict() for environment, timing in self._timing.items()}
        self._timing.clear()
        return values

    def close(self) -> None:
        """세션을 모두 닫고 열린 빈 구간을 끝낸다."""
        now = self._clock()
        self._report_malformed(force=True)
        for (environment, scope), gap in list(self._open_gaps.items()):
            closed = replace(gap, end=max(now, gap.start), reason=f"{gap.reason}, closed")
            self._gaps.append((scope, closed))
            del self._open_gaps[(environment, scope)]
        for client in self._clients.values():
            try:
                client.close()
            except MarketDataError as error:
                _LOG.warning("closing a realtime session failed: %s", error.kind)

    def _client(self, environment: KisEnvironment) -> RealtimeClient:
        if environment not in self._clients:
            raise ValueError(f"no realtime session for {environment}")
        return self._clients[environment]

    def _active(self, environment: KisEnvironment) -> tuple[Entry, ...]:
        entries: dict[Entry, None] = {}
        for (_, env), wanted in self._owners.items():
            if env is environment:
                entries.update(dict.fromkeys(wanted))
        return tuple(entries)

    def _watch(
        self, environment: KisEnvironment, inner: Callable[[str], WebSocketConnection]
    ) -> Callable[[str], WebSocketConnection]:
        def remember(text: str | None, elapsed: float) -> None:
            self._last_text[environment] = _text_channel(text)
            timing = self._timing[environment]
            timing.socket_read.add(elapsed)
            if text is not None:
                timing.text_messages += 1

        def connect(url: str) -> WebSocketConnection:
            connection = inner(url)
            now = self._clock()
            self._connects[environment] += 1
            if not self._close_gap(environment, None, now) and self._connects[environment] > 1:
                start = self._alive.get(environment, now)
                self._add_gap(
                    None,
                    RealtimeGap(
                        session=environment.value,
                        start=min(start, now),
                        end=now,
                        reason="disconnected",
                    ),
                )
                self._streak(environment, now, "disconnected")
            # 틀린 메시지의 채널을 알려고 받은 글을 엿본다.
            return connection if connection is None else _TappedConnection(connection, remember)

        return connect

    def _failed(
        self, environment: KisEnvironment, client: RealtimeClient, error: MarketDataError
    ) -> None:
        """실패를 세고 닫힘, 형식 오류, 등록 거부로 나눠 다룬다(13.4)."""
        now = self._clock()
        self._errors[error.kind.value] += 1
        # 기다림은 연결이 정한다(retry_at). 내놓지 않는 연결에만 늘리지 않는 error_wait를 쓴다.
        self._retry_at[environment] = now + self._error_wait
        retry_at = getattr(client, "retry_at", _NO_RETRY_AT)
        if retry_at is _NO_RETRY_AT:
            closed = error.kind is not FailureKind.MALFORMED
        else:
            # 연결이 다음 시도를 기다리면 닫힌 것이다. None이면 연결은 살아 있다.
            closed = retry_at is not None
        if closed:
            _LOG.warning("realtime %s failed: %s %s", environment, error.kind, error.code)
            if (environment, None) not in self._open_gaps:
                # 그날 한 번도 받지 못했으면 처음 부른 때부터다.
                start = min(self._alive.get(environment, self.started_at or now), now)
                self._open_gap(
                    None,
                    RealtimeGap(
                        session=environment.value, start=start, end=None, reason=error.kind.value
                    ),
                )
            self._streak(environment, now, error.kind.value)
        elif error.kind is FailureKind.MALFORMED:
            self._malformed(environment, now, error)
        elif not self._reject(environment, client, now, error):
            _LOG.warning("realtime %s failed: %s %s", environment, error.kind, error.code)

    def _malformed(
        self, environment: KisEnvironment, now: datetime, error: MarketDataError
    ) -> None:
        """형식 오류를 모아 로그에 남기고, 정상 시세 없이 5초 넘게 이어지면 빈 구간을 연다."""
        channel = self._last_text.get(environment)
        name = "unknown" if channel is None else _CHANNEL_NAMES[channel]
        counts = self._bad_counts.setdefault(environment, Counter())
        if environment not in self._bad_reported:
            self._bad_reported[environment] = now
            _LOG.warning("realtime %s malformed %s message: %s", environment, name, error)
        else:
            counts[name] += 1
        key = (environment, channel)
        last_bad = self._bad_last.get(key)
        if last_bad is None or now - last_bad > _BAD_RUN_BREAK:
            self._bad_since[key] = now
        self._bad_last[key] = now
        since = self._bad_since.setdefault(key, now)
        if now - since < _GAP_AFTER:
            return
        scope = "MALFORMED" if channel is None else f"MALFORMED {name}"
        if (environment, scope) not in self._open_gaps:
            start = min(self._last_data.get(key, self.started_at or now), now)
            _LOG.warning(
                "realtime %s received only malformed %s messages since %s",
                environment,
                name,
                start.isoformat(),
            )
            self._open_gap(
                scope, RealtimeGap(session=environment.value, start=start, end=None, reason=scope)
            )
        self._streak(environment, now, scope)

    def _report_malformed(self, *, force: bool) -> None:
        """그동안 모은 형식 오류의 수를 세션마다 한 줄로 남긴다."""
        now = self._clock()
        for environment, counts in self._bad_counts.items():
            reported = self._bad_reported.get(environment, now)
            if not counts or (not force and now - reported < _BAD_REPORT_EVERY):
                continue
            _LOG.warning(
                "realtime %s had %d malformed messages in the last %.0f s (%s)",
                environment,
                sum(counts.values()),
                (now - reported).total_seconds(),
                ", ".join(f"{name}={count}" for name, count in sorted(counts.items())),
            )
            counts.clear()
            self._bad_reported[environment] = now

    def _reject(
        self,
        environment: KisEnvironment,
        client: RealtimeClient,
        now: datetime,
        error: MarketDataError,
    ) -> bool:
        """세션의 등록 목록에서 빠진 등록을 거부된 것으로 적는다. 없으면 False다."""
        subscriptions = getattr(client, "subscriptions", None)
        if subscriptions is None:
            return False
        have = {_normal(channel, key) for channel, key in subscriptions}
        rejected = self._rejected.setdefault(environment, set())
        missing = [
            entry
            for entry in self._active(environment)
            if entry not in rejected and _normal(*entry) not in have
        ]
        for entry in missing:
            channel, key = entry
            name = _CHANNEL_NAMES[channel]
            rejected.add(entry)
            self._rejections.append((environment, channel, key, now))
            _LOG.warning(
                "realtime %s registration rejected: %s %s (%s %s)",
                environment,
                name,
                key,
                error.kind,
                error.code,
            )
            scope = f"REJECTED {name} {key}"
            if (environment, scope) not in self._open_gaps:
                self._open_gap(
                    scope, RealtimeGap(session=environment.value, start=now, end=None, reason=scope)
                )
        return bool(missing)

    def _data(self, environment: KisEnvironment, event: RealtimeEvent) -> None:
        """정상 시세 하나. 형식 오류의 이어짐을 끊고 그 채널의 구간을 닫는다."""
        channel = _event_channel(event)
        if channel is None:
            return
        now = self._alive[environment]
        name = _CHANNEL_NAMES[channel]
        try:
            age = (now - require_aware(event.at, "at")).total_seconds()
        except (TypeError, ValueError):
            pass  # 잘못된 시각의 시세도 듣는 쪽에 그대로 넘긴다.
        else:
            self._timing[environment].event_age[name].add(age)
        for key in ((environment, channel), (environment, None)):
            self._last_data[key] = now
            self._bad_since.pop(key, None)
            self._bad_last.pop(key, None)
        if self._open_gaps:
            self._close_gap(environment, "MALFORMED", now)
            self._close_gap(environment, f"MALFORMED {name}", now)
            if self._rejected.get(environment):
                entry = _event_entry(event, channel)
                if entry in self._rejected[environment]:
                    self._close_gap(environment, f"REJECTED {name} {entry[1]}", now)

    def _streak(self, environment: KisEnvironment, now: datetime, reason: str) -> None:
        """이어진 실패를 센다. 붙었다 곧 끊겨도 이어지며, alert_after를 넘으면 한 번 알린다."""
        ok_since = self._ok_since.pop(environment, None)
        if ok_since is not None and now - ok_since >= _STREAK_RESET:
            # 실패 없이 오래 받았다. 앞의 이어짐은 끝났다.
            self._failures.pop(environment, None)
            self._failing_since.pop(environment, None)
            self._alerted.discard(environment)
        self._failures[environment] += 1
        since = self._failing_since.setdefault(environment, now)
        if now - since >= self._alert_after and environment not in self._alerted:
            self._alerted.add(environment)
            _LOG.error(
                "realtime %s has failed %d times since %s (last %s)",
                environment,
                self._failures[environment],
                since.isoformat(),
                reason,
            )

    def _open_gap(self, scope: Scope, gap: RealtimeGap) -> None:
        """빈 구간을 연다. 같은 종류의 앞 구간이 끝난 뒤 곧 시작하면 그 구간을 다시 연다."""
        environment = KisEnvironment(gap.session)
        index = self._previous(scope, gap)
        if index is not None:
            _, previous = self._gaps.pop(index)
            gap = replace(
                gap,
                start=min(previous.start, gap.start),
                reason=_join_reasons(previous.reason, gap.reason),
            )
        self._open_gaps[(environment, scope)] = gap

    def _close_gap(self, environment: KisEnvironment, scope: Scope, now: datetime) -> bool:
        gap = self._open_gaps.pop((environment, scope), None)
        if gap is None:
            return False
        self._add_gap(scope, replace(gap, end=max(now, gap.start)))
        return True

    def _add_gap(self, scope: Scope, gap: RealtimeGap) -> None:
        """닫힌 빈 구간을 적는다. 같은 종류의 앞 구간이 끝난 뒤 곧 시작했으면 하나로 합친다."""
        index = self._previous(scope, gap)
        if index is not None and gap.end is not None:
            _, previous = self._gaps[index]
            assert previous.end is not None
            self._gaps[index] = (
                scope,
                replace(
                    previous,
                    start=min(previous.start, gap.start),
                    end=max(previous.end, gap.end),
                    reason=_join_reasons(previous.reason, gap.reason),
                ),
            )
            return
        self._gaps.append((scope, gap))

    def _previous(self, scope: Scope, gap: RealtimeGap) -> int | None:
        """gap에 이어 붙일 같은 세션, 같은 종류의 마지막 닫힌 구간의 자리."""
        for index in range(len(self._gaps) - 1, -1, -1):
            kind, previous = self._gaps[index]
            if previous.session != gap.session or kind != scope:
                continue
            if previous.end is not None and gap.start - previous.end <= _MERGE_WITHIN:
                return index
            return None
        return None

    def _next_try(self, environment: KisEnvironment, client: RealtimeClient) -> datetime | None:
        """그 세션을 다시 부를 수 있는 때. 연결이 retry_at을 내놓으면 그것만 쓴다."""
        retry_at = getattr(client, "retry_at", _NO_RETRY_AT)
        if retry_at is _NO_RETRY_AT:
            return self._retry_at.get(environment)
        if retry_at is None:
            return None
        return require_aware(retry_at, "retry_at")

    def _succeeded(self, environment: KisEnvironment) -> None:
        """무사히 받았다. 열린 빈 구간을 닫고 쉬기를 처음으로 돌린다."""
        now = self._clock()
        self._alive[environment] = now
        if self._open_gaps:
            self._close_gap(environment, None, now)
        # 이어진 실패는 여기서 끝내지 않는다. 붙자마자 끊기는 되풀이도 이어짐으로 센다(_streak).
        self._ok_since.setdefault(environment, now)
        self._retry_at.pop(environment, None)


class _TappedConnection:
    """웹소켓에서 받은 글과 읽기에 걸린 시간을 세션에 알린다."""

    def __init__(self, inner: WebSocketConnection, on_text: Callable[[str | None, float], None]) -> None:
        self._inner = inner
        self._on_text = on_text

    def send_text(self, text: str) -> None:
        self._inner.send_text(text)

    def receive_text(self, timeout: float) -> str | None:
        started = _monotonic()
        text = self._inner.receive_text(timeout)
        self._on_text(text, _monotonic() - started)
        return text

    def close(self) -> None:
        self._inner.close()


def _text_channel(text: str | None) -> RealtimeChannel | None:
    """시세 글(0|H0STASP0|…)의 채널. 시세 글이 아니면 None."""
    if text is None or text[:1] not in ("0", "1"):
        return None
    parts = text.split("|", 2)
    if len(parts) < 3 or parts[1] not in RealtimeChannel._value2member_map_:
        return None
    return RealtimeChannel(parts[1])


def _event_channel(event: RealtimeEvent) -> RealtimeChannel | None:
    if isinstance(event, OrderBook):
        return RealtimeChannel.ORDER_BOOK
    if isinstance(event, Trade):
        return RealtimeChannel.TRADE
    if isinstance(event, IndexTick):
        return RealtimeChannel.INDEX
    return None


def _event_entry(event: RealtimeEvent, channel: RealtimeChannel) -> Entry:
    if isinstance(event, IndexTick):
        return channel, event.index.value
    return channel, str(getattr(event, "symbol", ""))


def _normal(channel: RealtimeChannel, key: object) -> tuple[RealtimeChannel, str]:
    """등록을 세션의 등록 목록 모양(지수는 업종 코드)으로 맞춘다."""
    if channel is RealtimeChannel.INDEX:
        if isinstance(key, KisIndexSeries):
            return channel, key.code
        if isinstance(key, str) and key in KisIndexSeries._value2member_map_:
            return channel, KisIndexSeries(key).code
    return channel, str(key)


def _join_reasons(first: str, second: str) -> str:
    parts = first.split(", ")
    return first if second in parts else f"{first}, {second}"


def choose_realtime(
    *,
    holdings: Iterable[str] = (),
    targets: Iterable[str] = (),
    turnover: Iterable[str] = (),
    live_slots: int = _SLOTS,
    paper_slots: int = _SLOTS,
    live_reserved: int = 0,
) -> tuple[RealtimeSelection, ...]:
    """지수, 보유, 목표, 전날 거래대금 상위 차례로 실전 세션부터 채운다(R59 잠정안).

    @doc: knowledge/semantic/design/Data.md#135-종목-고르기
    """
    for name, value in (
        ("live_slots", live_slots),
        ("paper_slots", paper_slots),
        ("live_reserved", live_reserved),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative int")
    live = KisEnvironment.LIVE.value
    paper = KisEnvironment.PAPER.value
    room = {live: max(live_slots - live_reserved, 0), paper: paper_slots}
    chosen: list[RealtimeSelection] = []
    for index in _INDEXES:
        if room[live] >= 1:
            chosen.append(
                RealtimeSelection(session=live, channel="index", key=index.value, reason="index")
            )
            room[live] -= 1
    seen: set[str] = set()
    for reason, symbols in (("holding", holdings), ("target", targets), ("turnover", turnover)):
        for symbol in symbols:
            if symbol in seen:
                continue
            session = next((name for name in (live, paper) if room[name] >= 2), None)
            if session is None:
                return tuple(chosen)
            seen.add(symbol)
            room[session] -= 2
            for channel in ("order_book", "trade"):
                chosen.append(
                    RealtimeSelection(session=session, channel=channel, key=symbol, reason=reason)
                )
    return tuple(chosen)


def turnover_ranking(raw: RawDailyBarStore, market: Market, before: date) -> tuple[str, ...]:
    """before보다 이른 마지막 저장일의 종가 × 거래량이 큰 종목 코드 순서.

    @doc: knowledge/semantic/design/Data.md#135-종목-고르기
    """
    stored = raw.stored_days(market, before - timedelta(days=30), before - timedelta(days=1))
    if not stored:
        return ()
    day = max(stored)
    bars = raw.read_bars(market, day, day)
    amounts = [
        (found[0].close * found[0].volume, instrument.symbol)
        for instrument, found in bars.items()
        if found and found[0].volume > 0
    ]
    amounts.sort(key=lambda item: (-item[0], item[1]))
    return tuple(symbol for _, symbol in amounts)


class RealtimeQuoteCollector:
    """장중에 고른 종목의 호가·체결과 지수를 받아 조각 파일로 쌓고 장 뒤에 합친다.

    @doc: knowledge/semantic/design/Data.md#136-수집기
    """

    def __init__(
        self,
        *,
        sessions: RealtimeSessions,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        flush_every: timedelta = timedelta(seconds=60),
        owner: str = "quotes",
        poll_timeout: float = 0.5,
        watcher: IntradayWatcher | None = None,
        on_alerts: Callable[[tuple[WatchEvent, ...]], None] | None = None,
        watch_every: timedelta = timedelta(seconds=5),
    ) -> None:
        if not isinstance(sessions, RealtimeSessions):
            raise TypeError("sessions must be RealtimeSessions")
        if watcher is not None and not isinstance(watcher, IntradayWatcher):
            raise TypeError("watcher must be IntradayWatcher")
        if on_alerts is not None and watcher is None:
            raise ValueError("on_alerts needs a watcher")
        if not isinstance(watch_every, timedelta) or watch_every <= timedelta(0):
            raise ValueError("watch_every must be a positive timedelta")
        if not isinstance(flush_every, timedelta) or flush_every <= timedelta(0):
            raise ValueError("flush_every must be a positive timedelta")
        self._sessions = sessions
        self._store = RealtimeStore(data_dir)
        self._log = RealtimeDayLog(data_dir)
        self._raw = RawDailyBarStore(data_dir)
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._sleep = sleep if sleep is not None else _time.sleep
        self._flush_every = flush_every
        self._owner = owner
        self._poll_timeout = poll_timeout
        self._buffer: list[RealtimeItem] = []
        self._day: date | None = None
        self._dropped = 0
        self._invalid = 0
        self._watcher = watcher
        self._on_alerts = on_alerts
        self._watch_every = watch_every
        self._watch_errors = 0
        self._rejections_seen = 0

    def collect_day(
        self,
        *,
        holdings: Iterable[str] = (),
        targets: Iterable[str] = (),
        live_reserved: int = 0,
        end_at: time = _DISCONNECT_AT,
    ) -> RealtimeDayRecord:
        """그날 8:30부터 end_at(기본 15:40)까지 받아 쌓고 그날 기록을 돌려준다."""
        if not isinstance(end_at, time):
            raise TypeError(f"end_at must be time, got {type(end_at).__name__}")
        if end_at.tzinfo is not None or end_at <= _CONNECT_AT:
            raise ValueError(f"end_at must be a local time after {_CONNECT_AT}, got {end_at}")
        now = self._now()
        day = now.date()
        connect_at = datetime.combine(day, _CONNECT_AT, _MARKET.timezone)
        disconnect_at = datetime.combine(day, end_at, _MARKET.timezone)
        earlier = self._log.read(_MARKET, day)
        if now >= disconnect_at:
            return earlier if earlier is not None else RealtimeDayRecord(day=day)
        if now < connect_at:
            self._sleep((connect_at - now).total_seconds())
        holdings = tuple(holdings)
        selections = choose_realtime(
            holdings=holdings,
            targets=targets,
            turnover=turnover_ranking(self._raw, _MARKET, day),
            live_slots=_SLOTS if KisEnvironment.LIVE in self._sessions.environments else 0,
            paper_slots=_SLOTS if KisEnvironment.PAPER in self._sessions.environments else 0,
            live_reserved=live_reserved,
        )
        if self._watcher is not None:
            # 한 세션만 오래 조용하면 감시기가 SESSION_STALE로 알린다.
            self._watcher.set_sessions(
                (KisEnvironment(item.session) for item in selections),
                symbols={
                    item.key: KisEnvironment(item.session)
                    for item in selections
                    if item.channel == "trade"
                },
            )
            traded = {item.key for item in selections if item.channel == "trade"}
            unwatched = [symbol for symbol in holdings if symbol not in traded]
            if unwatched:
                # 구독 한도를 넘은 보유 종목은 체결이 오지 않아 감시기가 SYMBOL_STALE로 알린다.
                _LOG.warning("holdings without a trade subscription: %s", ", ".join(unwatched))
        started = self._now()
        base = self._base_record(day, earlier, started)
        base = replace(base, selections=selections, saved_at=started)
        self._log.write(_MARKET, base)
        self._day, self._buffer, self._dropped, self._invalid = day, [], 0, 0
        self._sessions._take_timing()
        self._sessions.add_listener(self._listen)
        rows: Counter[str] = Counter(base.rows)
        try:
            for environment in self._sessions.environments:
                entries = [
                    (_CHANNELS_BY_NAME[item.channel], _registration_key(item))
                    for item in selections
                    if item.session == environment.value
                ]
                self._sessions.assign(self._owner, environment, entries)
            last_flush = last_watch = self._now()
            while self._now() < disconnect_at:
                self._sessions.poll(self._poll_timeout)
                self._forward_rejections()
                if self._now() - last_flush >= self._flush_every:
                    last_flush = self._checkpoint(base, rows, last_flush)
                if self._now() - last_watch >= self._watch_every:
                    self._check_watch()
                    last_watch = self._now()
            self._checkpoint(base, rows, last_flush, final=True)
            self._check_watch()
        finally:
            self._sessions.remove_listener(self._listen)
            for environment in self._sessions.environments:
                self._sessions.assign(self._owner, environment, ())
        self._store.merge_day(_MARKET, day)
        record = self._record(base, rows, self._now())
        self._log.write(_MARKET, record)
        _LOG.info("realtime %s rows=%s gaps=%d", day, dict(rows), len(record.gaps))
        return record

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()").astimezone(_MARKET.timezone)

    def _base_record(
        self, day: date, earlier: RealtimeDayRecord | None, started: datetime
    ) -> RealtimeDayRecord:
        if earlier is None:
            return RealtimeDayRecord(day=day, started_at=started)
        gaps = list(earlier.gaps)
        if earlier.finished_at is None and earlier.saved_at is not None:
            for session in {item.session for item in earlier.selections}:
                gaps.append(
                    RealtimeGap(
                        session=session,
                        start=min(earlier.saved_at, started),
                        end=started,
                        reason="restart",
                    )
                )
        return replace(
            earlier,
            gaps=tuple(gaps),
            started_at=earlier.started_at or started,
            finished_at=None,
        )

    def _record(
        self, base: RealtimeDayRecord, rows: Counter[str], finished: datetime | None
    ) -> RealtimeDayRecord:
        errors = Counter(base.errors)
        errors.update(self._sessions.errors())
        if self._dropped:
            errors["other_day"] += self._dropped
        if self._invalid:
            errors["invalid"] += self._invalid
        if self._watch_errors:
            errors["watch"] += self._watch_errors
        return replace(
            base,
            gaps=(*base.gaps, *self._sessions.gaps()),
            finished_at=finished,
            saved_at=self._now(),
            rows=dict(rows),
            errors=dict(errors),
        )

    def _listen(self, environment: KisEnvironment, event: RealtimeEvent) -> None:
        received = self._now()
        try:
            item = _to_item(event, received)
        except (TypeError, ValueError) as error:
            _LOG.warning("realtime value cannot be stored: %s", error)
            self._invalid += 1
            return
        if self._day is None or item.at.astimezone(_MARKET.timezone).date() != self._day:
            self._dropped += 1
            self._watch(environment, event, received)
            return
        self._buffer.append(item)
        self._watch(environment, event, received)

    def _watch(self, environment: KisEnvironment, event: RealtimeEvent, received_at: datetime) -> None:
        """감시기에 넘긴다. 감시기의 실패는 받기와 저장을 멈추지 않는다."""
        if self._watcher is None:
            return
        try:
            self._watcher.listen(environment, event, received_at=received_at)
        except Exception as error:
            _LOG.error("intraday watcher failed on an event: %r", error)
            self._watch_errors += 1

    def _forward_rejections(self) -> None:
        """세션이 새로 안 등록 거부를 감시기에 넘긴다. 감시기의 실패는 받기를 멈추지 않는다."""
        found = self._sessions.rejections()
        if self._watcher is None or len(found) <= self._rejections_seen:
            self._rejections_seen = len(found)
            return
        for environment, channel, key, at in found[self._rejections_seen :]:
            try:
                self._watcher.observe_rejection(environment, channel, key, at)
            except Exception as error:
                _LOG.error("intraday watcher failed on a rejection: %r", error)
                self._watch_errors += 1
        self._rejections_seen = len(found)

    def _check_watch(self) -> None:
        """감시기의 사건을 넘기고 확인한다. 넘기다 실패하면 확인하지 않아 감시기가 다시 낸다."""
        if self._watcher is None or self._on_alerts is None:
            return
        try:
            events = self._watcher.check(self._now())
            if events:
                started = self._now()
                self._on_alerts(events)
                spent = self._now() - started
                if spent > _SLOW_ALERTS:
                    # 받기와 같은 스레드라 그동안 받기와 저장이 멈춘다.
                    _LOG.warning(
                        "on_alerts took %.1fs; it runs on the receiving thread and must be quick",
                        spent.total_seconds(),
                    )
                self._watcher.acknowledge(events)
        except Exception as error:
            _LOG.error("intraday watcher check failed: %r", error)
            self._watch_errors += 1

    def _flush(self, day: date) -> Counter[str]:
        items, self._buffer = self._buffer, []
        counts: Counter[str] = Counter()
        if not items:
            return counts
        self._store.append(_MARKET, day, items)
        for item in items:
            counts[_item_kind(item)] += 1
        return counts

    def _checkpoint(
        self, base: RealtimeDayRecord, rows: Counter[str], since: datetime, *, final: bool = False
    ) -> datetime:
        started = _monotonic()
        added = self._flush(base.day)
        end = self._now()
        rows += added
        if not final:
            self._log.write(_MARKET, self._record(base, rows, None))
        storage_ms = round((_monotonic() - started) * 1000, 1)
        sessions = self._sessions._take_timing()
        if not final or sessions or added:
            info = {
                "started_at": since.isoformat(),
                "ended_at": end.isoformat(),
                "stored_rows": added.total(),
                "storage_ms": storage_ms,
                "sessions": sessions,
            }
            _LOG.info("realtime receive window %s", json.dumps(info, separators=(",", ":")))
        return end


def _entry(channel: RealtimeChannel, key: str | KisIndexSeries) -> Entry:
    if not isinstance(channel, RealtimeChannel):
        raise TypeError(f"channel must be RealtimeChannel, got {type(channel).__name__}")
    if isinstance(key, KisIndexSeries):
        return channel, key.value
    if not isinstance(key, str):
        raise TypeError(f"key must be str or KisIndexSeries, got {type(key).__name__}")
    return channel, key


def _key(entry: Entry) -> tuple[RealtimeChannel, str | KisIndexSeries]:
    channel, key = entry
    if channel is RealtimeChannel.INDEX:
        return channel, KisIndexSeries(key)
    return channel, key


def _registration_key(selection: RealtimeSelection) -> str | KisIndexSeries:
    if selection.channel == "index":
        return KisIndexSeries(selection.key)
    return selection.key


def _to_item(event: RealtimeEvent, received: datetime) -> RealtimeItem:
    if isinstance(event, OrderBook):
        return BookSnapshot(
            symbol=event.symbol,
            at=event.at,
            received_at=received,
            hour_class=event.hour_class,
            asks=tuple((level.price, level.quantity) for level in event.asks),
            bids=tuple((level.price, level.quantity) for level in event.bids),
            total_ask_quantity=event.total_ask_quantity,
            total_bid_quantity=event.total_bid_quantity,
        )
    if isinstance(event, Trade):
        return TradeTick(
            symbol=event.symbol,
            at=event.at,
            received_at=received,
            price=event.price,
            change=event.change,
            volume=event.volume,
            cumulative_volume=event.cumulative_volume,
            best_ask=event.best_ask,
            best_bid=event.best_bid,
            side=event.side,
        )
    if isinstance(event, IndexTick):
        return IndexValue(
            index=event.index.value,
            at=event.at,
            received_at=received,
            value=event.value,
            change=event.change,
            cumulative_volume=event.cumulative_volume,
            cumulative_amount=event.cumulative_amount,
        )
    raise TypeError(f"unknown realtime event {type(event).__name__}")


def _item_kind(item: RealtimeItem) -> str:
    if isinstance(item, BookSnapshot):
        return "order_book"
    if isinstance(item, TradeTick):
        return "trade"
    return "index"
