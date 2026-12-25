"""한국투자증권 실시간 세션 나눠 쓰기, 종목 고르기, 장중 호가·체결·지수 수집기.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

import logging
import os
import time as _time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol

from roboframework.collector.intraday_watch import IntradayWatcher, WatchEvent
from roboframework.market import Market, require_aware
from roboframework.marketdata import MarketDataError
from roboframework.marketdata.kis import KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis_realtime import (
    IndexTick,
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
# retry_at 속성이 없는 세션(옛 연결, 시험의 가짜)을 가린다.
_NO_RETRY_AT = object()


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
    from roboframework.marketdata.kis_realtime import KisRealtimeClient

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
        self._retry_at: dict[KisEnvironment, datetime] = {}
        self._alerted: set[KisEnvironment] = set()
        self._slots = slots
        make = make_client if make_client is not None else _default_client
        inner = connect if connect is not None else _default_connect
        self._clients: dict[KisEnvironment, RealtimeClient] = {}
        self._connects: Counter[KisEnvironment] = Counter()
        self._alive: dict[KisEnvironment, datetime] = {}
        self._open_gaps: dict[KisEnvironment, RealtimeGap] = {}
        self._gaps: list[RealtimeGap] = []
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
            try:
                events = client.receive(timeout)
            except MarketDataError as error:
                self._failed(environment, error)
                continue
            self._succeeded(environment)
            for event in events:
                received += 1
                for listener in list(self._listeners):
                    try:
                        listener(environment, event)
                    except Exception as error:  # 듣는 쪽 하나가 다른 쪽을 막지 않게 한다.
                        _LOG.error("realtime listener failed: %s", type(error).__name__)
        if not polled and waits:
            # 모두 쉬는 중이면 바쁘게 돌지 않되, 부르는 쪽의 감시 확인이 돌 만큼만 잔다.
            rest = (min(waits) - self._clock()).total_seconds()
            self._sleep(max(0.0, min(timeout, rest)))
        return received

    def gaps(self) -> tuple[RealtimeGap, ...]:
        """닫힌 빈 구간과 열린 빈 구간."""
        return (*self._gaps, *self._open_gaps.values())

    def errors(self) -> dict[str, int]:
        """실패의 종류별 횟수."""
        return dict(self._errors)

    def close(self) -> None:
        """세션을 모두 닫고 열린 빈 구간을 끝낸다."""
        now = self._clock()
        for environment, gap in list(self._open_gaps.items()):
            self._gaps.append(replace(gap, end=max(now, gap.start), reason=f"{gap.reason}, closed"))
            del self._open_gaps[environment]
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
        def connect(url: str) -> WebSocketConnection:
            connection = inner(url)
            now = self._clock()
            self._connects[environment] += 1
            gap = self._open_gaps.pop(environment, None)
            if gap is not None:
                self._gaps.append(replace(gap, end=max(now, gap.start)))
            elif self._connects[environment] > 1:
                start = self._alive.get(environment, now)
                self._gaps.append(
                    RealtimeGap(
                        session=environment.value,
                        start=min(start, now),
                        end=now,
                        reason="disconnected",
                    )
                )
            return connection

        return connect

    def _failed(self, environment: KisEnvironment, error: MarketDataError) -> None:
        """어떤 실패든 빈 구간을 열고 세며, 오래 이어지면 한 번 알린다."""
        now = self._clock()
        _LOG.warning("realtime %s failed: %s %s", environment, error.kind, error.code)
        self._errors[error.kind.value] += 1
        if environment not in self._open_gaps:
            # 그날 한 번도 받지 못했으면 처음 부른 때부터 빈 구간이다.
            start = self._alive.get(environment, self.started_at or now)
            self._open_gaps[environment] = RealtimeGap(
                session=environment.value, start=min(start, now), end=None, reason=error.kind.value
            )
        self._failures[environment] += 1
        since = self._failing_since.setdefault(environment, now)
        # 기다림은 연결이 정한다(retry_at). 내놓지 않는 연결에만 늘리지 않는 error_wait를 쓴다.
        self._retry_at[environment] = now + self._error_wait
        if now - since >= self._alert_after and environment not in self._alerted:
            self._alerted.add(environment)
            _LOG.error(
                "realtime %s has failed %d times since %s (last %s)",
                environment,
                self._failures[environment],
                since.isoformat(),
                error.kind,
            )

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
        gap = self._open_gaps.pop(environment, None)
        if gap is not None:
            self._gaps.append(replace(gap, end=max(now, gap.start)))
        self._failures.pop(environment, None)
        self._failing_since.pop(environment, None)
        self._retry_at.pop(environment, None)
        self._alerted.discard(environment)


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
                if self._now() - last_flush >= self._flush_every:
                    rows += self._flush(day)
                    last_flush = self._now()
                    self._log.write(_MARKET, self._record(base, rows, None))
                if self._now() - last_watch >= self._watch_every:
                    self._check_watch()
                    last_watch = self._now()
            rows += self._flush(day)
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
            self._watch(environment, event)
            return
        self._buffer.append(item)
        self._watch(environment, event)

    def _watch(self, environment: KisEnvironment, event: RealtimeEvent) -> None:
        """감시기에 넘긴다. 감시기의 실패는 받기와 저장을 멈추지 않는다."""
        if self._watcher is None:
            return
        try:
            self._watcher.listen(environment, event)
        except Exception as error:
            _LOG.error("intraday watcher failed on an event: %r", error)
            self._watch_errors += 1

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
