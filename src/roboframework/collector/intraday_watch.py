"""장중에 보유 종목과 지수를 지켜보다가 급락, 하한가, 거래정지, 시세 끊김을 알릴 사건으로 만든다.

@doc: knowledge/semantic/design/Data.md#15-장중-감시
"""

import enum
import os
import threading
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from roboframework.market import Market, require_aware
from roboframework.marketdata.kis import KisEnvironment
from roboframework.marketdata.kis_realtime import IndexTick, RealtimeChannel, RealtimeEvent, Trade
from roboframework.storage import IndexCloseStore, IntradayAlertLog, RawDailyBarStore
from roboframework.storage.files import require_day

_MARKET = Market.KR
_KST = _MARKET.timezone
_FEED = "feed"
_INDEXES = ("KOSPI", "KOSPI200")
# 등록 거부를 모으는 묶음.
_REJECTED_INDEX = "index"
_REJECTED_HOLDINGS = "holdings"
_LOOKBACK = timedelta(days=14)
_RESEND_LOOKBACK = 7
_LIMIT_RATIO = Decimal("0.7")
# 2023-01-25부터의 주식 호가 단위: (이 가격 미만, 단위).
_TICKS = (
    (Decimal(2_000), Decimal(1)),
    (Decimal(5_000), Decimal(5)),
    (Decimal(20_000), Decimal(10)),
    (Decimal(50_000), Decimal(50)),
    (Decimal(200_000), Decimal(100)),
    (Decimal(500_000), Decimal(500)),
)
_TOP_TICK = Decimal(1_000)


class WatchKind(enum.StrEnum):
    """알릴 사건의 종류.

    @doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값
    @doc: knowledge/semantic/design/Data.md#153-사건-모양
    """

    STOCK_DAY_DROP = "stock_day_drop"
    STOCK_FAST_DROP = "stock_fast_drop"
    INDEX_DAY_DROP = "index_day_drop"
    LIMIT_DOWN = "limit_down"
    HALTED = "halted"
    FEED_STALE = "feed_stale"
    FEED_RESUMED = "feed_resumed"
    SESSION_STALE = "session_stale"
    SESSION_RESUMED = "session_resumed"
    SUBSCRIPTION_REJECTED = "subscription_rejected"
    SYMBOL_STALE = "symbol_stale"
    NO_REFERENCE = "no_reference"


def _steps(value: object, name: str) -> tuple[Decimal, ...]:
    if not isinstance(value, tuple) or not all(isinstance(step, Decimal) for step in value):
        raise TypeError(f"{name} must be a tuple of Decimal")
    if any(not step < 0 for step in value):
        raise ValueError(f"{name} must hold negative ratios")
    return tuple(sorted(set(value), reverse=True))


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchRules:
    """감시 규칙의 값. 비율은 음수다(-0.07이 -7%).

    @doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값
    """

    stock_day_steps: tuple[Decimal, ...] = (Decimal("-0.07"), Decimal("-0.15"))
    stock_fast_steps: tuple[Decimal, ...] = (Decimal("-0.03"),)
    fast_window: timedelta = timedelta(minutes=5)
    index_day_steps: tuple[Decimal, ...] = (Decimal("-0.02"), Decimal("-0.04"))
    limit_down: bool = True
    halted: bool = True
    feed_stale_after: timedelta = timedelta(minutes=2)
    symbol_stale_after: timedelta = timedelta(minutes=10)
    session_stale_after: timedelta = timedelta(minutes=10)
    session_open: time = time(9, 0)
    session_close: time = time(15, 30)
    start_grace: timedelta = timedelta(minutes=5)
    resend_after: timedelta = timedelta(minutes=1)

    def __post_init__(self) -> None:
        for name in ("stock_day_steps", "stock_fast_steps", "index_day_steps"):
            object.__setattr__(self, name, _steps(getattr(self, name), name))
        for name in (
            "fast_window",
            "feed_stale_after",
            "symbol_stale_after",
            "session_stale_after",
            "resend_after",
        ):
            value = getattr(self, name)
            if not isinstance(value, timedelta):
                raise TypeError(f"{name} must be timedelta")
            if value <= timedelta(0):
                raise ValueError(f"{name} must be positive")
        if not isinstance(self.start_grace, timedelta) or self.start_grace < timedelta(0):
            raise ValueError("start_grace must be a non-negative timedelta")
        if not self.session_open < self.session_close:
            raise ValueError("session_open must be before session_close")


@dataclass(frozen=True, slots=True, kw_only=True)
class WatchEvent:
    """알릴 사건 하나.

    @doc: knowledge/semantic/design/Data.md#153-사건-모양
    """

    kind: WatchKind
    key: str
    at: datetime
    value: Decimal | None = None
    reference: Decimal | None = None
    change: Decimal | None = None
    level: Decimal | None = None
    since: datetime | None = None
    symbols: tuple[str, ...] = ()
    event_id: str = ""

    @property
    def text(self) -> str:
        """사람이 읽는 한 줄."""
        return _describe(self)


@dataclass(slots=True)
class _Stock:
    previous_close: Decimal | None = None
    limit_down: Decimal | None = None
    values_day: date | None = None
    reference: Decimal | None = None
    # 창 안에서 값이 줄어드는 차례의 (시각, 값). 맨 앞이 창의 가장 높은 값이다.
    highs: deque[tuple[datetime, Decimal]] = field(default_factory=deque)
    last_trade: datetime | None = None


class IntradayWatcher:
    """넘겨받은 관측으로 규칙을 보고, 그날 처음이거나 더 깊어진 것만 사건으로 낸다.

    @doc: knowledge/semantic/design/Data.md#151-들어오는-것
    @doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때
    """

    def __init__(
        self,
        *,
        data_dir: str | os.PathLike[str],
        rules: WatchRules | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._rules = rules if rules is not None else WatchRules()
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._log = IntradayAlertLog(data_dir)
        self._lock = threading.Lock()
        self._stocks: dict[str, _Stock] = {}
        self._holdings: dict[str, _Stock] = {}
        self._index_closes: dict[str, Decimal] = {}
        self._index_day: date | None = None
        self._day: date | None = None
        self._alerted: dict[str, int] = {}
        self._pending: list[WatchEvent] = []
        # 돌려줬지만 아직 확인되지 않은 사건과 마지막으로 돌려준 때.
        self._outstanding: dict[str, tuple[WatchEvent, datetime]] = {}
        self._last_event: datetime | None = None
        self._watch_start: datetime | None = None
        # 사건이 와야 할 세션과 세션마다 그날 마지막으로 받은 사건의 때.
        self._sessions: tuple[KisEnvironment, ...] = ()
        self._session_last: dict[KisEnvironment, datetime] = {}
        # 묶음(index, holdings)마다 거부된 지수 이름이나 종목 코드와 처음 거부된 때.
        self._rejected: dict[str, dict[str, datetime]] = {}

    @property
    def rules(self) -> WatchRules:
        """쓰는 규칙."""
        return self._rules

    def set_holdings(
        self,
        symbols: Iterable[str],
        *,
        previous_closes: Mapping[str, Decimal] | None = None,
        limit_downs: Mapping[str, Decimal] | None = None,
        day: date | None = None,
    ) -> None:
        """지켜볼 보유 종목과 그 전날 종가, 하한가(day의 값, 기본은 오늘)를 바꾼다."""
        target = self._target_day(day)
        closes = dict(previous_closes or {})
        limits = dict(limit_downs or {})
        for value in (*closes.values(), *limits.values()):
            if not isinstance(value, Decimal) or not value > 0:
                raise ValueError("prices must be positive Decimal")
        with self._lock:
            # 빠진 종목의 값도 남겨, 다시 들어오면 그대로 쓴다.
            self._holdings = {}
            for symbol in symbols:
                stock = self._stocks.setdefault(symbol, _Stock())
                if symbol in closes or symbol in limits:
                    if stock.values_day != target:
                        stock.previous_close = stock.limit_down = None
                    stock.previous_close = closes.get(symbol, stock.previous_close)
                    stock.limit_down = limits.get(symbol, stock.limit_down)
                    stock.values_day = target
                self._holdings[symbol] = stock
            self._drop_stale_values()

    def set_sessions(self, environments: Iterable[KisEnvironment]) -> None:
        """사건이 와야 할 실시간 세션. 둘 이상이면 한 세션만 조용할 때 SESSION_STALE을 낸다."""
        sessions = tuple(dict.fromkeys(environments))
        for environment in sessions:
            if not isinstance(environment, KisEnvironment):
                raise TypeError(f"environment must be KisEnvironment, got {environment!r}")
        with self._lock:
            self._sessions = sessions

    def observe_rejection(
        self, environment: KisEnvironment, channel: RealtimeChannel, key: str, at: datetime
    ) -> None:
        """실시간 등록이 거부되었다. 지수와 보유 종목의 체결만 모아 check()가 알린다."""
        at = require_aware(at, "at")
        if not isinstance(environment, KisEnvironment):
            raise TypeError(f"environment must be KisEnvironment, got {environment!r}")
        if not isinstance(channel, RealtimeChannel):
            raise TypeError(f"channel must be RealtimeChannel, got {channel!r}")
        with self._lock:
            self._switch_day(at)
            if channel is RealtimeChannel.INDEX:
                group = _REJECTED_INDEX
            elif channel is RealtimeChannel.TRADE and key in self._holdings:
                group = _REJECTED_HOLDINGS
            else:
                return
            self._rejected.setdefault(group, {}).setdefault(key, at)

    def set_index_closes(self, closes: Mapping[str, Decimal], *, day: date | None = None) -> None:
        """지수별 전날 종가(day의 값, 기본은 오늘)."""
        target = self._target_day(day)
        for value in closes.values():
            if not isinstance(value, Decimal) or not value > 0:
                raise ValueError("index closes must be positive Decimal")
        with self._lock:
            self._index_closes = dict(closes)
            self._index_day = target
            self._drop_stale_values()

    def _target_day(self, day: date | None) -> date:
        if day is None:
            now = require_aware(self._clock(), "clock()")
            return now.astimezone(_KST).date()
        return require_day(day, "day")

    def _drop_stale_values(self) -> None:
        """지금 날보다 이른 날의 전날 종가와 하한가를 비운다. 지난 날의 값으로 판정하지 않는다."""
        day = self._day
        if day is None:
            return
        for stock in self._stocks.values():
            if stock.values_day is not None and stock.values_day < day:
                stock.previous_close = stock.limit_down = stock.values_day = None
        if self._index_day is not None and self._index_day < day:
            self._index_closes, self._index_day = {}, None

    def listen(self, environment: KisEnvironment, event: RealtimeEvent) -> None:
        """RealtimeSessions의 듣는 쪽. 사건은 check()가 돌려준다."""
        with self._lock:
            self._session_seen(environment, require_aware(event.at, "at"))
        if isinstance(event, Trade):
            self.observe_trade(event.symbol, event.at, event.price, event.change)
            # None(모름)은 정상으로 보지 않지만 알리지도 않는다. 체결이 끊기면 SYMBOL_STALE이 알린다.
            if event.halted is True:
                self.observe_halt(event.symbol, event.at, True)
        elif isinstance(event, IndexTick):
            self.observe_index(event.index.value, event.at, event.value)
        else:
            with self._lock:
                self._seen(require_aware(event.at, "at"))

    def observe_trade(
        self, symbol: str, at: datetime, price: Decimal, change: Decimal | None = None
    ) -> None:
        """종목의 체결 하나를 본다."""
        at = require_aware(at, "at")
        _require_price(price, "price")
        with self._lock:
            self._seen(at)
            stock = self._holdings.get(symbol)
            if stock is None:
                return
            stock.last_trade = at
            if change is not None:
                stock.reference = price - change
            current = stock.values_day == self._day
            previous = stock.previous_close if current else None
            reference = stock.reference or previous
            rules = self._rules
            if reference is None or not reference > 0:
                self._once(WatchKind.NO_REFERENCE, symbol, at, value=price)
            else:
                ratio = price / reference - 1
                self._stepped(
                    WatchKind.STOCK_DAY_DROP,
                    symbol,
                    at,
                    rules.stock_day_steps,
                    ratio,
                    value=price,
                    reference=reference,
                )
            highs = stock.highs
            # 단조 deque: 새 값보다 낮거나 같은 뒤쪽 값은 다시 창의 최고가 될 수 없다.
            while highs and highs[-1][1] <= price:
                highs.pop()
            highs.append((at, price))
            while highs[0][0] < at - rules.fast_window:
                highs.popleft()
            high = highs[0][1]
            self._stepped(
                WatchKind.STOCK_FAST_DROP,
                symbol,
                at,
                rules.stock_fast_steps,
                price / high - 1,
                value=price,
                reference=high,
            )
            limit = stock.limit_down if current else None
            if limit is None and reference is not None and reference > 0:
                limit = estimate_limit_down(reference)
            if rules.limit_down and limit is not None and price <= limit:
                self._once(WatchKind.LIMIT_DOWN, symbol, at, value=price, reference=limit)

    def observe_index(self, index: str, at: datetime, value: Decimal) -> None:
        """지수 값 하나를 본다."""
        at = require_aware(at, "at")
        _require_price(value, "value")
        with self._lock:
            self._seen(at)
            close = self._index_closes.get(index) if self._index_day == self._day else None
            if close is None:
                self._once(WatchKind.NO_REFERENCE, index, at, value=value)
                return
            self._stepped(
                WatchKind.INDEX_DAY_DROP,
                index,
                at,
                self._rules.index_day_steps,
                value / close - 1,
                value=value,
                reference=close,
            )

    def observe_halt(self, symbol: str, at: datetime, halted: bool) -> None:
        """부르는 쪽이 안 거래정지 상태를 본다."""
        at = require_aware(at, "at")
        if not isinstance(halted, bool):
            raise TypeError("halted must be bool")
        with self._lock:
            self._switch_day(at)
            if halted and self._rules.halted and symbol in self._holdings:
                self._once(WatchKind.HALTED, symbol, at)

    def check(self, now: datetime) -> tuple[WatchEvent, ...]:
        """시세 끊김을 보고, 그때까지 생긴 사건을 모두 돌려준다."""
        now = require_aware(now, "now")
        with self._lock:
            self._switch_day(now)
            if self._watch_start is None:
                self._watch_start = now
            self._check_stale(now)
            self._check_rejected(now)
            fresh, self._pending = self._pending, []
            events: dict[str, WatchEvent] = {}
            for event in fresh:
                events[event.event_id] = event
            # 살아 있는 동안에도 확인이 오지 않은 사건은 resend_after마다 같은 번호로 다시 낸다.
            for event_id, (event, returned_at) in self._outstanding.items():
                if event_id not in events and now - returned_at >= self._rules.resend_after:
                    events[event_id] = event
            for event_id, event in events.items():
                self._outstanding[event_id] = (event, now)
            return tuple(events.values())

    def _check_stale(self, now: datetime) -> None:
        rules = self._rules
        local = now.astimezone(_KST)
        day = local.date()
        opened = datetime.combine(day, rules.session_open, _KST) + rules.start_grace
        closed = datetime.combine(day, rules.session_close, _KST)
        if not opened <= local <= closed:
            return
        start = self._watch_start
        baseline = opened if start is None or start < opened else start
        last = self._last_event if self._last_event is not None else baseline
        last = max(last, baseline)
        stale_key = _key(WatchKind.FEED_STALE, _FEED)
        resumed_key = _key(WatchKind.FEED_RESUMED, _FEED)
        stale_count = self._alerted.get(stale_key, 0)
        is_open = stale_count > self._alerted.get(resumed_key, 0)
        if not is_open and now - last >= rules.feed_stale_after:
            self._emit(
                stale_key,
                stale_count + 1,
                WatchEvent(kind=WatchKind.FEED_STALE, key=_FEED, at=now, since=self._last_event),
            )
            is_open = True
        if not is_open and len(self._sessions) > 1:
            self._check_sessions(now, baseline)
        for symbol, stock in self._holdings.items():
            seen = max(stock.last_trade or baseline, baseline)
            if now - seen >= rules.symbol_stale_after:
                self._once(WatchKind.SYMBOL_STALE, symbol, now, since=stock.last_trade)

    def _check_rejected(self, now: datetime) -> None:
        """정규장이 시작된 뒤 묶음마다 하루에 한 번, 그때까지 거부된 것을 모아 알린다."""
        if not self._rejected:
            return
        local = now.astimezone(_KST)
        if local < datetime.combine(local.date(), self._rules.session_open, _KST):
            return
        for group, found in self._rejected.items():
            if not found:
                continue
            name = _key(WatchKind.SUBSCRIPTION_REJECTED, group)
            if self._alerted.get(name, 0) >= 1:
                continue
            event = WatchEvent(
                kind=WatchKind.SUBSCRIPTION_REJECTED,
                key=group,
                at=now,
                since=min(found.values()),
                symbols=tuple(sorted(found)),
            )
            self._emit(name, 1, event)

    def _check_sessions(self, now: datetime, baseline: datetime) -> None:
        """다른 세션은 받는데 한 세션만 오래 조용하면 그 끊김마다 한 번 알린다.

        모든 세션이 조용하면 FEED_STALE이 알리므로 부르지 않는다.
        """
        for environment in self._sessions:
            seen = self._session_last.get(environment)
            last = max(seen or baseline, baseline)
            if now - last < self._rules.session_stale_after:
                continue
            stale_key = _key(WatchKind.SESSION_STALE, environment.value)
            stale_count = self._alerted.get(stale_key, 0)
            if stale_count > self._alerted.get(
                _key(WatchKind.SESSION_RESUMED, environment.value), 0
            ):
                continue
            event = WatchEvent(
                kind=WatchKind.SESSION_STALE, key=environment.value, at=now, since=seen
            )
            self._emit(stale_key, stale_count + 1, event)

    def _session_seen(self, environment: KisEnvironment, at: datetime) -> None:
        self._switch_day(at)
        last = self._session_last.get(environment)
        if last is None or at > last:
            self._session_last[environment] = at
        key = environment.value
        stale_count = self._alerted.get(_key(WatchKind.SESSION_STALE, key), 0)
        resumed_key = _key(WatchKind.SESSION_RESUMED, key)
        resumed = self._alerted.get(resumed_key, 0)
        if stale_count > resumed:
            event = WatchEvent(kind=WatchKind.SESSION_RESUMED, key=key, at=at)
            self._emit(resumed_key, resumed + 1, event)

    def _seen(self, at: datetime) -> None:
        self._switch_day(at)
        if self._last_event is None or at > self._last_event:
            self._last_event = at
        stale_key = _key(WatchKind.FEED_STALE, _FEED)
        resumed_key = _key(WatchKind.FEED_RESUMED, _FEED)
        stale_count = self._alerted.get(stale_key, 0)
        resumed = self._alerted.get(resumed_key, 0)
        if stale_count > resumed:
            resumed_event = WatchEvent(kind=WatchKind.FEED_RESUMED, key=_FEED, at=at)
            self._emit(resumed_key, resumed + 1, resumed_event)

    def _switch_day(self, at: datetime) -> None:
        day = at.astimezone(_KST).date()
        if day == self._day:
            return
        self._resend_unsent(day)
        self._day = day
        self._alerted = self._log.read(_MARKET, day)
        self._last_event = None
        self._watch_start = None
        self._session_last = {}
        self._rejected = {}
        for stock in self._stocks.values():
            stock.highs.clear()
            stock.reference = None
            stock.last_trade = None
        self._drop_stale_values()

    def _stepped(
        self,
        kind: WatchKind,
        key: str,
        at: datetime,
        steps: tuple[Decimal, ...],
        ratio: Decimal,
        *,
        value: Decimal,
        reference: Decimal,
    ) -> None:
        crossed = sum(1 for step in steps if ratio <= step)
        name = _key(kind, key)
        if crossed == 0 or crossed <= self._alerted.get(name, 0):
            return
        self._emit(
            name,
            crossed,
            WatchEvent(
                kind=kind,
                key=key,
                at=at,
                value=value,
                reference=reference,
                change=ratio,
                level=steps[crossed - 1],
            ),
        )

    def _once(
        self,
        kind: WatchKind,
        key: str,
        at: datetime,
        *,
        value: Decimal | None = None,
        reference: Decimal | None = None,
        since: datetime | None = None,
    ) -> None:
        name = _key(kind, key)
        if self._alerted.get(name, 0) >= 1:
            return
        event = WatchEvent(
            kind=kind, key=key, at=at, value=value, reference=reference, since=since
        )
        self._emit(name, 1, event)

    def _emit(self, name: str, count: int, event: WatchEvent) -> None:
        day = self._day
        if day is None:
            raise RuntimeError("no day")
        # 돌려주기 전에 '아직 보내지 않음'으로 적는다. 확인 전에 꺼지면 다시 켜질 때 또 낸다.
        event = replace(event, event_id=f"{day.isoformat()}|{name}|{count}")
        self._log.record(_MARKET, day, name, count, event.event_id, _to_content(event))
        self._alerted[name] = count
        self._pending.append(event)

    def acknowledge(self, events: Iterable[WatchEvent | str]) -> None:
        """보낼 함에 넣은 사건을 보냄으로 적는다. 확인하지 않은 사건은 check가 다시 낸다."""
        by_day: dict[date, list[str]] = {}
        for item in events:
            event_id = item.event_id if isinstance(item, WatchEvent) else item
            if not isinstance(event_id, str) or "|" not in event_id:
                raise ValueError(f"unknown event id {event_id!r}")
            by_day.setdefault(date.fromisoformat(event_id.split("|", 1)[0]), []).append(event_id)
        with self._lock:
            for day, ids in by_day.items():
                self._log.acknowledge(_MARKET, day, ids)
                for event_id in ids:
                    self._outstanding.pop(event_id, None)

    def _resend_unsent(self, day: date) -> None:
        """앞 실행이 확인받지 못한 사건을 다시 낸다. 처음 날을 정할 때 지난 며칠도 본다."""
        first = self._day is None
        days = [day - timedelta(days=n) for n in range(_RESEND_LOOKBACK, 0, -1)] if first else []
        for past in [*days, day]:
            for record in self._log.unsent(_MARKET, past):
                if record.event_id not in self._outstanding:
                    self._pending.append(_from_content(record.event_id, record.content))


def estimate_limit_down(reference: Decimal) -> Decimal:
    """기준가로 어림한 하한가. 기준가 × 0.7을 그 가격대의 주식 호가 단위로 올림한다.

    @doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값
    """
    _require_price(reference, "reference")
    raw = reference * _LIMIT_RATIO
    unit = next((tick for below, tick in _TICKS if raw < below), _TOP_TICK)
    return (raw / unit).to_integral_value(rounding=ROUND_CEILING) * unit


def previous_closes(
    data_dir: str | os.PathLike[str], symbols: Iterable[str], day: date
) -> dict[str, Decimal]:
    """원주가 저장소(임시 포함)에서 day보다 이른 마지막 날의 종가를 종목별로 읽는다.

    @doc: knowledge/semantic/design/Data.md#151-들어오는-것
    """
    require_day(day, "day")
    wanted = list(symbols)
    if not wanted:
        return {}
    bars = RawDailyBarStore(Path(data_dir)).read_bars(
        _MARKET, day - _LOOKBACK, day - timedelta(days=1), wanted
    )
    return {
        instrument.symbol: found[-1].close for instrument, found in bars.items() if found
    }


def previous_index_closes(data_dir: str | os.PathLike[str], day: date) -> dict[str, Decimal]:
    """지수 종가 저장소에서 day보다 이른 마지막 날의 KOSPI, KOSPI200 종가를 읽는다.

    @doc: knowledge/semantic/design/Data.md#151-들어오는-것
    """
    require_day(day, "day")
    store = IndexCloseStore(Path(data_dir))
    result: dict[str, Decimal] = {}
    for index in _INDEXES:
        closes = store.read(_MARKET, index, day - _LOOKBACK, day - timedelta(days=1))
        if closes:
            result[index] = closes[max(closes)]
    return result


def _to_content(event: WatchEvent) -> dict[str, object]:
    def text(value: object) -> str | None:
        if value is None:
            return None
        return value.isoformat() if isinstance(value, datetime) else str(value)

    content: dict[str, object] = {
        "kind": event.kind.value,
        "key": event.key,
        "at": text(event.at),
        "value": text(event.value),
        "reference": text(event.reference),
        "change": text(event.change),
        "level": text(event.level),
        "since": text(event.since),
    }
    if event.symbols:
        content["symbols"] = list(event.symbols)
    return content


def _from_content(event_id: str, content: Mapping[str, object]) -> WatchEvent:
    def number(name: str) -> Decimal | None:
        value = content.get(name)
        return None if value is None else Decimal(str(value))

    def moment(name: str) -> datetime | None:
        value = content.get(name)
        return None if value is None else datetime.fromisoformat(str(value))

    at = moment("at")
    if at is None:
        raise ValueError(f"event {event_id} has no time")
    return WatchEvent(
        kind=WatchKind(str(content["kind"])),
        key=str(content["key"]),
        at=at,
        value=number("value"),
        reference=number("reference"),
        change=number("change"),
        level=number("level"),
        since=moment("since"),
        symbols=_symbols(content.get("symbols")),
        event_id=event_id,
    )


def _symbols(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("symbols must be a list of str")
    return tuple(value)


def _key(kind: WatchKind, key: str) -> str:
    return f"{kind.value}|{key}"


def _require_price(value: object, name: str) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value > 0:
        raise ValueError(f"{name} must be positive")


def _percent(ratio: Decimal | None) -> str:
    return "?" if ratio is None else f"{ratio * 100:+.1f}%"


def _number(value: Decimal | None) -> str:
    return "?" if value is None else f"{value:,.2f}".rstrip("0").rstrip(".")


def _describe(event: WatchEvent) -> str:
    kind, key = event.kind, event.key
    if kind in (WatchKind.STOCK_DAY_DROP, WatchKind.INDEX_DAY_DROP, WatchKind.STOCK_FAST_DROP):
        what = "최근 급락" if kind is WatchKind.STOCK_FAST_DROP else "하루"
        base = "창 최고" if kind is WatchKind.STOCK_FAST_DROP else "기준"
        return (
            f"{key} {what} {_percent(event.change)} (단계 {_percent(event.level)}, "
            f"{base} {_number(event.reference)} → {_number(event.value)})"
        )
    if kind is WatchKind.LIMIT_DOWN:
        return f"{key} 하한가 도달 {_number(event.value)} (하한가 {_number(event.reference)})"
    if kind is WatchKind.HALTED:
        return f"{key} 거래정지"
    if kind is WatchKind.FEED_STALE:
        since = "받은 적 없음" if event.since is None else f"{event.since.astimezone(_KST):%H:%M:%S}"
        return f"실시간 시세 끊김 (마지막 수신 {since})"
    if kind is WatchKind.FEED_RESUMED:
        return "실시간 시세 다시 받음"
    if kind is WatchKind.SESSION_STALE:
        since = "받은 적 없음" if event.since is None else f"{event.since.astimezone(_KST):%H:%M:%S}"
        return f"실시간 {key} 세션만 받지 못함 (마지막 수신 {since})"
    if kind is WatchKind.SESSION_RESUMED:
        return f"실시간 {key} 세션 다시 받음"
    if kind is WatchKind.SUBSCRIPTION_REJECTED:
        what = "지수" if key == _REJECTED_INDEX else "보유 종목"
        return f"실시간 {what} 등록 거부: {', '.join(event.symbols)}"
    if kind is WatchKind.SYMBOL_STALE:
        return f"{key} 체결 없음, 상태를 확인할 수 없음 (거래정지일 수 있음)"
    return f"{key} 기준가를 몰라 하루 대비를 볼 수 없음"
