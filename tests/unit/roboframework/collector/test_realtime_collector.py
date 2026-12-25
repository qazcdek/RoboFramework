"""실시간 세션 나눠 쓰기, 종목 고르기, 장중 수집기 테스트. 세션과 웹소켓은 가짜다.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

from collections import deque
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from roboframework.collector import (
    IntradayWatcher,
    RealtimeQuoteCollector,
    RealtimeSessions,
    WatchEvent,
    WatchKind,
    choose_realtime,
    turnover_ranking,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis_realtime import (
    IndexTick,
    KisRealtimeClient,
    OrderBook,
    OrderBookLevel,
    RealtimeChannel,
    RealtimeLimitError,
    Trade,
)
from roboframework.storage import (
    IntradayAlertLog,
    RawDailyBarStore,
    RealtimeDayLog,
    RealtimeGap,
    RealtimeSelection,
    RealtimeStore,
)

KR = Market.KR
LIVE, PAPER = KisEnvironment.LIVE, KisEnvironment.PAPER
DAY = date(2026, 12, 24)
BOOK, TRADE, INDEX = RealtimeChannel.ORDER_BOOK, RealtimeChannel.TRADE, RealtimeChannel.INDEX


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour, minute, second), KR.timezone)


class Clock:
    """세션이 받을 때마다 앞으로 가는 시계.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


class FakeClient:
    """주어진 차례대로 사건, 끊김("drop"), 실패를 내는 세션. 받을 때마다 step만큼 시계를 민다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, environment: KisEnvironment, connect: Callable[[str], object], clock: Clock):
        self.environment = environment
        self.connect = connect
        self.clock = clock
        self.connected = False
        self.script: deque[object] = deque()
        self.step = timedelta(seconds=30)
        self.subscriptions: list[tuple[RealtimeChannel, object]] = []
        self.calls: list[tuple[str, RealtimeChannel, object]] = []
        self.limit = 41
        self.closed = 0

    def subscribe(self, channel: RealtimeChannel, key: object) -> None:
        if (channel, key) in self.subscriptions:
            return
        if len(self.subscriptions) >= self.limit:
            raise RealtimeLimitError("limit")
        self.subscriptions.append((channel, key))
        self.calls.append(("subscribe", channel, key))

    def unsubscribe(self, channel: RealtimeChannel, key: object) -> None:
        self.subscriptions.remove((channel, key))
        self.calls.append(("unsubscribe", channel, key))

    def receive(self, timeout: float = 1.0) -> tuple[object, ...]:
        self.clock.now += self.step
        if not self.connected:
            self.connect("ws://fake")
            self.connected = True
            return ()
        if not self.script:
            return ()
        item = self.script.popleft()
        if item == "drop":
            self.connect("ws://fake")
            return ()
        if isinstance(item, MarketDataError):
            if item.kind is FailureKind.TRANSIENT:
                self.connected = False
            raise item
        return item

    def close(self) -> None:
        self.closed += 1
        self.connected = False


class Setup:
    """두 세션과 수집기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(
        self, root: Path, now: datetime = at(8, 30), retrying: tuple[KisEnvironment, ...] = ()
    ) -> None:
        self.root = root
        self.retrying = retrying
        self.clock = Clock(now)
        self.clients: dict[KisEnvironment, FakeClient] = {}
        self.connects: list[str] = []
        self.sessions = RealtimeSessions(
            make_client=self.make,
            connect=self.connects.append,
            clock=self.clock,
            sleep=self.clock.sleep,
        )
        self.collector = RealtimeQuoteCollector(
            sessions=self.sessions, data_dir=root, clock=self.clock, sleep=self.clock.sleep
        )

    def make(self, *, environment: KisEnvironment, connect: Callable[[str], object]) -> FakeClient:
        kind = RetryingClient if environment in self.retrying else FakeClient
        client = kind(environment, connect, self.clock)
        self.clients[environment] = client
        return client


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Setup(tmp_path)


def order_book(symbol: str, moment: datetime) -> OrderBook:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return OrderBook(
        symbol=symbol,
        at=moment,
        asks=tuple(OrderBookLevel(price=Decimal(100 + n), quantity=Decimal(n)) for n in range(10)),
        bids=tuple(OrderBookLevel(price=Decimal(99 - n), quantity=Decimal(n)) for n in range(10)),
        total_ask_quantity=Decimal(45),
        total_bid_quantity=Decimal(45),
        hour_class="0",
    )


def trade(symbol: str, moment: datetime, volume: str = "3") -> Trade:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Trade(
        symbol=symbol,
        at=moment,
        price=Decimal(100),
        change=Decimal(-1),
        volume=Decimal(volume),
        cumulative_volume=Decimal(1000),
        best_ask=Decimal(101),
        best_bid=Decimal(100),
        side="1",
    )


def index_tick(moment: datetime) -> IndexTick:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return IndexTick(
        index=KisIndexSeries.KOSPI200,
        at=moment,
        value=Decimal("808.41"),
        change=Decimal("1.2"),
        cumulative_volume=Decimal(10),
        cumulative_amount=Decimal(20),
    )


def put_raw(root: Path, day: date, closes: dict[str, tuple[str, int]]) -> None:
    """그날 원주가를 종목 코드별 (종가, 거래량)으로 쓴다. 거래량 0은 거래가 없던 종목이다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    bars, untraded, shares = [], [], {}
    for symbol, (close, volume) in closes.items():
        instrument = Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)
        shares[instrument] = 1000
        if volume == 0:
            untraded.append(instrument)
            continue
        price = Decimal(close)
        bars.append(
            Bar(
                instrument=instrument,
                interval=BarInterval.DAY,
                start=datetime.combine(day, time(), KR.timezone),
                open=price,
                high=price,
                low=price,
                close=price,
                volume=Decimal(volume),
            )
        )
    RawDailyBarStore(root).replace_day(KR, day, bars, untraded, listed_shares=shares)


def test_choose_fills_live_first_with_indexes_holdings_targets_then_turnover() -> None:
    """@doc: knowledge/semantic/design/Data.md#135-종목-고르기"""
    chosen = choose_realtime(
        holdings=["000001"],
        targets=["000002", "000001"],
        turnover=["000003", "000002", "000004", "000005"],
        live_slots=7,
        paper_slots=5,
        live_reserved=1,
    )
    assert [(item.session, item.channel, item.key, item.reason) for item in chosen] == [
        ("LIVE", "index", "KOSPI", "index"),
        ("LIVE", "index", "KOSPI200", "index"),
        ("LIVE", "order_book", "000001", "holding"),
        ("LIVE", "trade", "000001", "holding"),
        ("LIVE", "order_book", "000002", "target"),
        ("LIVE", "trade", "000002", "target"),
        ("PAPER", "order_book", "000003", "turnover"),
        ("PAPER", "trade", "000003", "turnover"),
        ("PAPER", "order_book", "000004", "turnover"),
        ("PAPER", "trade", "000004", "turnover"),
    ]
    full = choose_realtime(turnover=[f"{n:06d}" for n in range(100)])
    assert sum(item.session == "LIVE" for item in full) == 40
    assert sum(item.session == "PAPER" for item in full) == 40
    with pytest.raises(ValueError):
        choose_realtime(live_slots=-1)


def test_turnover_ranking_uses_the_last_stored_day_before(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#135-종목-고르기"""
    raw = RawDailyBarStore(tmp_path)
    assert turnover_ranking(raw, KR, DAY) == ()
    put_raw(tmp_path, date(2026, 12, 22), {"000001": ("1000", 1)})
    put_raw(
        tmp_path,
        date(2026, 12, 23),
        {"000001": ("100", 10), "000002": ("50", 100), "000003": ("10", 0), "000004": ("10", 100)},
    )
    put_raw(tmp_path, DAY, {"000004": ("1000000", 100)})
    assert turnover_ranking(raw, KR, DAY) == ("000002", "000001", "000004")


def test_sessions_share_entries_between_owners_and_keep_the_limit(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions, live = setup.sessions, setup.clients[LIVE]
    sessions.assign("quotes", LIVE, [(TRADE, "005930"), (INDEX, KisIndexSeries.KOSPI)])
    sessions.assign("monitor", LIVE, [(TRADE, "005930"), (TRADE, "000660")])
    assert live.subscriptions == [
        (TRADE, "005930"),
        (INDEX, KisIndexSeries.KOSPI),
        (TRADE, "000660"),
    ]
    assert sessions.capacity(LIVE) == 38
    sessions.assign("quotes", LIVE, ())
    assert live.subscriptions == [(TRADE, "005930"), (TRADE, "000660")]

    live.limit = 3
    with pytest.raises(RealtimeLimitError):
        sessions.assign("quotes", LIVE, [(BOOK, "000001"), (BOOK, "000002")])
    assert live.subscriptions == [(TRADE, "005930"), (TRADE, "000660")]
    assert sessions.capacity(LIVE) == 39


def test_sessions_hand_events_to_listeners_and_record_gaps(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions, live = setup.sessions, setup.clients[LIVE]
    got: list[tuple[KisEnvironment, object]] = []
    sessions.add_listener(lambda environment, event: got.append((environment, event)))
    sessions.add_listener(lambda environment, event: 1 / 0)
    sessions.assign("quotes", LIVE, [(TRADE, "005930")])
    event = trade("005930", at(9))
    live.script.extend(
        [
            (event,),
            "drop",
            MarketDataError("down", kind=FailureKind.TRANSIENT),
            MarketDataError("bad", kind=FailureKind.MALFORMED),
        ]
    )
    assert sessions.poll() == 0  # 처음 붙는다. 모의 세션은 등록이 없어 부르지 않는다.
    assert setup.clients[PAPER].connected is False
    assert sessions.poll() == 1
    assert got == [(LIVE, event)]
    alive = setup.clock.now
    sessions.poll()  # 다시 붙었다.
    assert sessions.gaps() == (
        RealtimeGap(session="LIVE", start=alive, end=setup.clock.now, reason="disconnected"),
    )
    failed_from = setup.clock.now
    sessions.poll()  # TRANSIENT로 빈 구간을 열고 그 세션은 5초 쉰다.
    assert setup.clock.sleeps == []
    assert sessions.gaps()[-1] == RealtimeGap(
        session="LIVE", start=failed_from, end=None, reason="TRANSIENT"
    )
    for _ in range(10):
        sessions.poll()  # 쉬는 동안은 부르지 않고 조금씩 잔다.
    assert setup.clock.sleeps == [0.5] * 10 and len(setup.connects) == 2
    sessions.poll()  # 다시 붙어 빈 구간을 닫는다.
    assert sessions.gaps()[-1].end == setup.clock.now
    alive = setup.clock.now
    sessions.poll()  # 형식 오류도 빈 구간을 연다.
    assert sessions.gaps()[-1] == RealtimeGap(
        session="LIVE", start=alive, end=None, reason="MALFORMED"
    )
    assert sessions.errors() == {"TRANSIENT": 1, "MALFORMED": 1}
    for _ in range(11):
        sessions.poll()
    assert sessions.gaps()[-1].end == setup.clock.now  # 다음에 무사히 받아 닫았다.

    live.script.append(MarketDataError("down", kind=FailureKind.TRANSIENT))
    sessions.poll()
    sessions.close()
    assert sessions.gaps()[-1].reason == "TRANSIENT, closed"
    assert sessions.gaps()[-1].end is not None
    assert live.closed == 1
    assert len(setup.connects) == 3


def test_collector_waits_for_the_open_flushes_and_merges_at_1540(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    put_raw(setup.root, date(2026, 12, 23), {"000003": ("10", 10), "000004": ("100", 10)})
    setup.clock.now = at(7, 0)
    live, paper = setup.clients[LIVE], setup.clients[PAPER]
    live.step = paper.step = timedelta(minutes=10)
    other_day = trade("000003", at(8, 50, day=date(2026, 12, 23)))
    live.script.extend(
        [
            (order_book("000001", at(8, 50)), trade("000001", at(8, 50))),
            (index_tick(at(9, 0)),),
            (trade("000003", at(9, 10)), other_day),
        ]
    )
    record = setup.collector.collect_day(holdings=["000001"], targets=["000002"])

    assert setup.clock.sleeps[0] == 90 * 60  # 8:30까지 기다렸다.
    assert setup.clock.now >= at(15, 40)
    store = RealtimeStore(setup.root)
    assert [item.symbol for item in store.read_order_books(KR, DAY)] == ["000001"]
    assert [item.symbol for item in store.read_trades(KR, DAY)] == ["000001", "000003"]
    assert [item.index for item in store.read_index_values(KR, DAY)] == ["KOSPI200"]
    folder = setup.root / "marketdata" / "realtime" / "KR" / "2026" / "2026-12-24"
    assert not list((folder / "parts").iterdir())
    assert record.rows == {"order_book": 1, "trade": 2, "index": 1}
    assert record.errors == {"other_day": 1}
    assert record.started_at is not None and record.finished_at is not None
    reasons = {(item.session, item.key, item.reason) for item in record.selections}
    assert ("LIVE", "KOSPI", "index") in reasons
    assert ("LIVE", "000001", "holding") in reasons
    assert ("LIVE", "000002", "target") in reasons
    assert ("LIVE", "000004", "turnover") in reasons
    assert RealtimeDayLog(setup.root).read(KR, DAY) == record
    # 끊을 때 등록을 거둔다. 세션은 닫지 않는다.
    assert live.subscriptions == [] and paper.subscriptions == []
    assert live.closed == 0


def test_collector_after_1540_does_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    setup.clock.now = at(15, 41)
    record = setup.collector.collect_day()
    assert record.day == DAY and record.selections == ()
    assert setup.clients[LIVE].calls == []


def test_collector_takes_a_later_end_time(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    setup.clock.now = at(15, 41)
    setup.clients[LIVE].step = setup.clients[PAPER].step = timedelta(minutes=10)
    record = setup.collector.collect_day(end_at=time(16, 40))
    assert setup.clock.now >= at(16, 40)
    assert record.finished_at is not None and record.finished_at >= at(16, 40)
    for bad, error in ((time(8, 0), ValueError), ("16:40", TypeError)):
        with pytest.raises(error):
            setup.collector.collect_day(end_at=bad)  # type: ignore[arg-type]


def test_restarted_collector_continues_the_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    log = RealtimeDayLog(setup.root)
    earlier = setup.collector
    setup.clock.now = at(9)
    setup.clients[LIVE].step = timedelta(hours=1)
    setup.clients[LIVE].script.append((trade("000001", at(9, 30)),))
    # 앞 실행이 10시 반에 죽은 것처럼 기록을 남긴다.
    first = earlier.collect_day(holdings=["000001"])
    crashed = type(first)(
        day=DAY,
        selections=first.selections,
        started_at=first.started_at,
        saved_at=at(10, 30),
        rows=first.rows,
    )
    log.write(KR, crashed)

    again = Setup(setup.root, now=at(11))
    again.clients[LIVE].step = timedelta(hours=1)
    again.clients[LIVE].script.append((trade("000001", at(12)),))
    record = again.collector.collect_day(holdings=["000001"])
    assert record.started_at == first.started_at
    assert RealtimeGap(session="LIVE", start=at(10, 30), end=at(11), reason="restart") in record.gaps
    assert record.rows == {"trade": 2}
    assert [item.at for item in RealtimeStore(setup.root).read_trades(KR, DAY)] == [
        at(9, 30),
        at(12),
    ]


def test_wrong_arguments_are_rejected(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9))

    def make(*, environment: KisEnvironment, connect: Callable[[str], object]) -> FakeClient:
        return FakeClient(environment, connect, clock)

    with pytest.raises(ValueError):
        RealtimeSessions(environments=(), make_client=make)
    with pytest.raises(ValueError):
        RealtimeSessions(environments=(LIVE, LIVE), make_client=make)
    sessions = RealtimeSessions(environments=(PAPER,), make_client=make)
    with pytest.raises(ValueError):
        sessions.assign("quotes", LIVE, ())
    with pytest.raises(ValueError):
        RealtimeQuoteCollector(sessions=sessions, data_dir=tmp_path, flush_every=timedelta(0))
    with pytest.raises(TypeError):
        RealtimeQuoteCollector(sessions="sessions", data_dir=tmp_path)  # type: ignore[arg-type]
    assert [item.session for item in choose_realtime(live_slots=0, turnover=["000001"])] == [
        "PAPER",
        "PAPER",
    ]
    assert RealtimeSelection(session="PAPER", channel="trade", key="000001", reason="turnover")


def falling_trade(symbol: str, moment: datetime) -> Trade:
    """기준가 110 대비 -9.1%인 체결.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return Trade(
        symbol=symbol,
        at=moment,
        price=Decimal(100),
        change=Decimal(-10),
        volume=Decimal(1),
        cumulative_volume=Decimal(10),
        best_ask=Decimal(101),
        best_bid=Decimal(100),
        side="5",
    )


def watching(setup: Setup, watcher: object, alerts: list[Any], **options: object) -> None:
    """감시기를 붙인 수집기로 바꾼다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    setup.collector = RealtimeQuoteCollector(
        sessions=setup.sessions,
        data_dir=setup.root,
        clock=setup.clock,
        sleep=setup.clock.sleep,
        watcher=watcher,  # type: ignore[arg-type]
        on_alerts=alerts.append,
        **options,  # type: ignore[arg-type]
    )


def test_collector_feeds_the_watcher_and_acknowledges(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법"""
    watcher = IntradayWatcher(data_dir=setup.root, clock=setup.clock)
    watcher.set_holdings(["000001"])
    alerts: list[tuple[WatchEvent, ...]] = []
    watching(setup, watcher, alerts)
    setup.clock.now = at(15, 0)
    live, paper = setup.clients[LIVE], setup.clients[PAPER]
    live.step = paper.step = timedelta(minutes=5)
    live.script.extend([(falling_trade("000001", at(15, 10)),)])
    record = setup.collector.collect_day(holdings=["000001"])
    found = {(event.kind, event.key) for batch in alerts for event in batch}
    assert (WatchKind.STOCK_DAY_DROP, "000001") in found
    assert IntradayAlertLog(setup.root).unsent(KR, DAY) == ()  # 넘긴 뒤 확인했다.
    assert record.rows["trade"] == 1  # 저장도 그대로다.
    assert "watch" not in record.errors


class BrokenWatcher(IntradayWatcher):
    """듣기와 확인에서 늘 실패하는 감시기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def listen(self, environment: KisEnvironment, event: object) -> None:  # type: ignore[override]
        raise RuntimeError("broken listen")

    def check(self, now: datetime) -> tuple[WatchEvent, ...]:
        raise RuntimeError("broken check")


def test_watcher_failure_does_not_stop_collection(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법"""
    alerts: list[tuple[WatchEvent, ...]] = []
    watching(setup, BrokenWatcher(data_dir=setup.root, clock=setup.clock), alerts)
    setup.clock.now = at(15, 0)
    live, paper = setup.clients[LIVE], setup.clients[PAPER]
    live.step = paper.step = timedelta(minutes=5)
    live.script.extend([(trade("000001", at(15, 10)),), (index_tick(at(15, 15)),)])
    record = setup.collector.collect_day(holdings=["000001"])
    assert record.rows == {"trade": 1, "index": 1}
    assert record.errors["watch"] >= 3
    assert record.finished_at is not None and alerts == []


def test_failed_hand_over_is_not_acknowledged(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법"""
    watcher = IntradayWatcher(data_dir=setup.root, clock=setup.clock)
    watcher.set_holdings(["000001"])

    def refuse(events: tuple[WatchEvent, ...]) -> None:
        raise RuntimeError("telegram queue is down")

    setup.collector = RealtimeQuoteCollector(
        sessions=setup.sessions,
        data_dir=setup.root,
        clock=setup.clock,
        sleep=setup.clock.sleep,
        watcher=watcher,
        on_alerts=refuse,
    )
    setup.clock.now = at(15, 0)
    live, paper = setup.clients[LIVE], setup.clients[PAPER]
    live.step = paper.step = timedelta(minutes=5)
    live.script.extend([(falling_trade("000001", at(15, 10)),)])
    record = setup.collector.collect_day(holdings=["000001"])
    assert record.rows["trade"] == 1
    unsent = IntradayAlertLog(setup.root).unsent(KR, DAY)
    assert "stock_day_drop" in [item.content["kind"] for item in unsent]
    assert record.errors["watch"] >= 1


def test_on_alerts_needs_a_watcher(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법"""
    sessions = RealtimeSessions(make_client=lambda **kwargs: None)  # type: ignore[arg-type,return-value]
    with pytest.raises(ValueError):
        RealtimeQuoteCollector(sessions=sessions, data_dir=tmp_path, on_alerts=print)


def test_slow_on_alerts_is_logged(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    """@doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법"""
    watcher = IntradayWatcher(data_dir=setup.root, clock=setup.clock)
    watcher.set_holdings(["000001"])
    calls: list[int] = []

    def slow(events: tuple[WatchEvent, ...]) -> None:
        calls.append(len(events))
        setup.clock.now += timedelta(seconds=2 if len(calls) == 1 else 0)

    setup.collector = RealtimeQuoteCollector(
        sessions=setup.sessions,
        data_dir=setup.root,
        clock=setup.clock,
        sleep=setup.clock.sleep,
        watcher=watcher,
        on_alerts=slow,
    )
    setup.clock.now = at(15, 0)
    live, paper = setup.clients[LIVE], setup.clients[PAPER]
    live.step = paper.step = timedelta(minutes=5)
    live.script.extend([(falling_trade("000001", at(15, 10)),)])
    with caplog.at_level("WARNING", logger="roboframework.collector.realtime"):
        record = setup.collector.collect_day(holdings=["000001"])
    slow_logs = [r for r in caplog.records if "on_alerts took" in r.getMessage()]
    assert len(slow_logs) == 1 and "2.0s" in slow_logs[0].getMessage()
    assert len(calls) >= 2
    assert IntradayAlertLog(setup.root).unsent(KR, DAY) == ()  # 늦어도 확인은 한다.
    assert record.rows["trade"] == 1



class RetryingClient(FakeClient):
    """I76의 계약대로 다음 시도 때를 정해 retry_at으로 내놓는 세션. rejecting이면 붙기를 거부한다.

    @doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기
    """

    WAITS = (5, 10, 20, 40, 60)

    def __init__(self, environment: KisEnvironment, connect: Callable[[str], object], clock: Clock):
        super().__init__(environment, connect, clock)
        self.retry_at: datetime | None = None
        self.rejecting = False
        self.attempts = 0  # 바깥을 부른 수
        self.received = 0  # receive를 부른 수
        self._failures = 0
        self._last: MarketDataError | None = None

    def receive(self, timeout: float = 1.0) -> tuple[object, ...]:
        self.received += 1
        now = self.clock.now
        if self.retry_at is not None and now < self.retry_at and self._last is not None:
            self.clock.sleep(min(timeout, (self.retry_at - now).total_seconds()))
            raise self._last
        if self.rejecting:
            self.attempts += 1
            wait = self.WAITS[min(self._failures, len(self.WAITS) - 1)]
            self._failures += 1
            self.retry_at = now + timedelta(seconds=wait)
            self._last = MarketDataError("rejected", kind=FailureKind.UNKNOWN)
            raise self._last
        self.retry_at, self._failures, self._last = None, 0, None
        return super().receive(timeout)


def failing(setup: Setup, kind: FailureKind, count: int) -> FakeClient:
    """처음 접속부터 count번 kind로 실패하는, retry_at이 없는 실전 세션.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    live = setup.clients[LIVE]
    live.connected = True  # 접속키 요청에서 바로 실패하는 것처럼 붙기 전에 실패한다.
    live.step = timedelta(0)
    live.script.extend(MarketDataError("no", kind=kind) for _ in range(count))
    return live


@pytest.mark.parametrize(
    "kind", [FailureKind.UNKNOWN, FailureKind.MALFORMED, FailureKind.AUTH, FailureKind.INSTRUMENT]
)
def test_any_failure_from_the_first_call_leaves_a_gap(setup: Setup, kind: FailureKind) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions = setup.sessions
    live = failing(setup, kind, 100)
    sessions.assign("quotes", LIVE, [(TRADE, "005930")])
    start = setup.clock.now
    while setup.clock.now < start + timedelta(minutes=3):
        sessions.poll()
    # retry_at이 없는 세션은 늘리지 않는 error_wait(5초)마다 한 번만 부른다.
    assert 100 - len(live.script) == 36
    assert sessions.errors() == {kind.value: 36}
    assert sessions.gaps() == (
        RealtimeGap(session="LIVE", start=start, end=None, reason=kind.value),
    )
    assert max(setup.clock.sleeps) <= 0.5
    live.script.clear()
    recovered = setup.clock.now
    while sessions.gaps()[-1].end is None:
        sessions.poll()
    assert setup.clock.now - recovered <= timedelta(seconds=5)


@pytest.fixture
def retrying(tmp_path: Path) -> Setup:
    """모의 세션이 계약대로 기다림을 정하는 두 세션.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return Setup(tmp_path, retrying=(PAPER,))


def test_sessions_follow_the_connection_retry_time(retrying: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions, paper = retrying.sessions, retrying.clients[PAPER]
    assert isinstance(paper, RetryingClient)
    paper.rejecting = True
    sessions.assign("quotes", PAPER, [(TRADE, "000660")])
    start = retrying.clock.now
    while retrying.clock.now < start + timedelta(minutes=3):
        sessions.poll()
    # 연결이 정한 5, 10, 20, 40, 60초만 따르고 수집기는 따로 늘리지 않는다.
    assert paper.attempts == 6
    # retry_at 앞에는 부르지도 않는다.
    assert paper.received == paper.attempts
    assert sessions.gaps() == (
        RealtimeGap(session="PAPER", start=start, end=None, reason="UNKNOWN"),
    )
    assert max(retrying.clock.sleeps) <= 0.5
    paper.rejecting = False
    recovered = retrying.clock.now
    while sessions.gaps()[-1].end is None:
        sessions.poll()
    assert retrying.clock.now - recovered <= timedelta(seconds=60)


def test_rejected_paper_does_not_slow_live_watch_or_saving(retrying: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    put_raw(retrying.root, date(2026, 12, 23), {"000003": ("10", 10), "000004": ("100", 10)})
    watcher = IntradayWatcher(data_dir=retrying.root, clock=retrying.clock)
    watcher.set_holdings(["000001"])
    alerts: list[tuple[WatchEvent, ...]] = []
    watching(retrying, watcher, alerts, flush_every=timedelta(seconds=30))
    saved: list[datetime] = []
    store = retrying.collector._store
    append = store.append

    def counting(market: Market, day: date, items: object) -> None:
        saved.append(retrying.clock.now)
        append(market, day, items)  # type: ignore[arg-type]

    store.append = counting  # type: ignore[method-assign]
    retrying.clock.now = at(15, 0)
    live, paper = retrying.clients[LIVE], retrying.clients[PAPER]
    assert isinstance(paper, RetryingClient)
    paper.rejecting = True
    live.step = timedelta(seconds=1)
    live.script.extend((trade("000001", at(15, 0, n)),) for n in range(1, 50))
    live.script.append((falling_trade("000001", at(15, 1)),))
    live.script.extend((trade("000001", at(15, 1, n)),) for n in range(1, 59))
    # 실전에는 지수와 보유만, 거래대금 상위는 모의 세션에 간다.
    record = retrying.collector.collect_day(
        holdings=["000001"], live_reserved=37, end_at=time(15, 3)
    )
    assert any(item.session == "PAPER" for item in record.selections)
    # 실전은 쉬지 않고 받았다: 받기마다 1초씩만 흘렀고 잠든 적이 없다.
    assert retrying.clock.sleeps == []
    assert record.rows["trade"] == 1 + 49 + 58
    found = {(event.kind, event.key) for batch in alerts for event in batch}
    assert (WatchKind.STOCK_DAY_DROP, "000001") in found
    # 30초마다 저장했다.
    gaps_between = [later - earlier for earlier, later in pairwise(saved)]
    assert gaps_between and max(gaps_between) <= timedelta(seconds=32)
    assert {gap.session for gap in record.gaps} == {"PAPER"}
    assert paper.attempts <= 6


def test_resting_sessions_end_on_time(retrying: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    retrying.clock.now = at(15, 38)
    paper = retrying.clients[PAPER]
    assert isinstance(paper, RetryingClient)
    paper.rejecting = True
    failing(retrying, FailureKind.UNKNOWN, 100000)
    record = retrying.collector.collect_day()
    # 모두 쉬는 중에도 0.5초씩만 자서 15:40에 곧 끝난다.
    assert max(retrying.clock.sleeps) <= 0.5
    assert record.finished_at is not None
    assert record.finished_at - at(15, 40) <= timedelta(seconds=2)


def test_long_failure_is_logged_once(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions = setup.sessions
    failing(setup, FailureKind.UNKNOWN, 1000)
    sessions.assign("quotes", LIVE, [(TRADE, "005930")])
    with caplog.at_level("ERROR"):
        while setup.clock.now < at(8, 50):
            sessions.poll()
    errors = [item for item in caplog.records if item.levelname == "ERROR"]
    assert len(errors) == 1 and "has failed" in errors[0].getMessage()


def test_day_without_any_connection_records_the_gap(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#136-수집기"""
    failing(setup, FailureKind.UNKNOWN, 100000)
    record = setup.collector.collect_day(end_at=time(8, 45))
    # 거래대금 순위가 없어 지수만 실전 세션에 등록한다.
    assert {gap.session for gap in record.gaps} == {"LIVE"}
    assert all(gap.start == at(8, 30) for gap in record.gaps)
    assert record.errors["UNKNOWN"] > 0


def test_repeated_drop_right_after_connecting_leaves_gaps(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    sessions, live = setup.sessions, setup.clients[LIVE]
    sessions.assign("quotes", LIVE, [(TRADE, "005930")])
    sessions.poll()  # 처음 붙는다.
    live.script.extend(["drop", "drop", "drop"])
    marks = [setup.clock.now]
    for _ in range(3):
        sessions.poll()
        marks.append(setup.clock.now)
    # 붙자마자 끊기는 동안이 빈틈 없이 빈 구간으로 이어진다.
    spans = list(pairwise(marks))
    assert [(gap.start, gap.end) for gap in sessions.gaps()] == spans
    assert {gap.reason for gap in sessions.gaps()} == {"disconnected"}


class FakeSocket:
    """실전 웹소켓. 받을 때마다 1초가 흐르고 체결을 하나씩 준다. fail_at에 끊긴다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.sent: list[str] = []
        self.fail_at: datetime | None = None
        self.closed = False

    def send_text(self, text: str) -> None:
        self.sent.append(text)

    def receive_text(self, timeout: float) -> str | None:
        self.clock.now += timedelta(seconds=1)
        if self.fail_at is not None and self.clock.now >= self.fail_at:
            self.fail_at = None
            raise MarketDataError("socket closed", kind=FailureKind.TRANSIENT)
        local = self.clock.now.astimezone(KR.timezone)
        values = ["0"] * 34
        values[0], values[1], values[2], values[3] = "000001", f"{local:%H%M%S}", "100", "2"
        values[21], values[33] = "1", f"{local:%Y%m%d}"
        return "0|H0STCNT0|001|" + "^".join(values)

    def close(self) -> None:
        self.closed = True


def real_sessions(clock: Clock, paper_status: int) -> tuple[RealtimeSessions, list[str], FakeSocket]:
    """진짜 KisRealtimeClient 둘(가짜 HTTP와 웹소켓). 모의의 접속키 요청은 paper_status로 거부한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    calls: list[str] = []
    socket = FakeSocket(clock)

    def http_for(environment: KisEnvironment) -> Callable[[HttpRequest], HttpResponse]:
        def http(request: HttpRequest) -> HttpResponse:
            calls.append(environment.value)
            if environment is PAPER:
                return HttpResponse(
                    status=paper_status, body=b"", headers={"Location": "https://elsewhere"}
                )
            return HttpResponse(status=200, body=b'{"approval_key": "approval-1234"}')

        return http

    def make(*, environment: KisEnvironment, connect: Callable[[str], Any]) -> KisRealtimeClient:
        return KisRealtimeClient(
            app_key="app-key-1234",
            app_secret="app-secret-1234",
            environment=environment,
            http=http_for(environment),
            connect=connect,
            clock=clock,
            monotonic=lambda: clock.now.timestamp(),
            sleep=clock.sleep,
        )

    sessions = RealtimeSessions(
        make_client=make, connect=lambda url: socket, clock=clock, sleep=clock.sleep
    )
    return sessions, calls, socket


@pytest.mark.parametrize("status", [302, 403, 500])
def test_real_clients_live_keeps_receiving_while_paper_is_refused(status: int) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, calls, socket = real_sessions(clock, status)
    got: list[object] = []
    sessions.add_listener(lambda environment, event: got.append(event))
    sessions.assign("quotes", LIVE, [(TRADE, "000001")])
    sessions.assign("quotes", PAPER, [(TRADE, "000660")])
    start = clock.now
    while clock.now < start + timedelta(minutes=3):
        sessions.poll()
    # 모의는 연결이 정한 5, 10, 20, 40, 60초를 따라 3분에 여섯 번만 접속키를 청한다.
    assert calls.count("PAPER") == 6
    assert calls.count("LIVE") == 1
    # 실전은 잠들지 않고 1초마다 체결을 받았다.
    assert clock.sleeps == []
    assert len(got) >= 175
    assert [gap.session for gap in sessions.gaps()] == ["PAPER"]
    assert sessions.gaps()[0].start <= start + timedelta(seconds=1)
    assert sessions.gaps()[0].end is None

    # 실전이 끊기면 끊긴 receive가 실패를 내고, 그 앞에 받은 때부터 빈 구간이 열린다.
    socket.fail_at = clock.now + timedelta(seconds=1)
    alive = clock.now
    while not any(gap.session == "LIVE" for gap in sessions.gaps()):
        sessions.poll()
    live_gap = next(gap for gap in sessions.gaps() if gap.session == "LIVE")
    assert live_gap.start == alive and live_gap.reason == "TRANSIENT"
    lost = clock.now
    while next(gap for gap in sessions.gaps() if gap.session == "LIVE").end is None:
        sessions.poll()
    # 둘 다 쉬는 동안은 0.5초씩만 자고, 연결이 정한 5초 뒤에 다시 붙어 구간을 닫는다.
    assert max(clock.sleeps) <= 0.5
    reopened = next(gap for gap in sessions.gaps() if gap.session == "LIVE").end
    assert reopened is not None
    assert timedelta(seconds=5) <= reopened - lost <= timedelta(seconds=7)
    assert calls.count("LIVE") == 1  # 접속키는 다시 청하지 않았다.
