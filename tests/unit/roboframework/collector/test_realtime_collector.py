"""실시간 세션 나눠 쓰기, 종목 고르기, 장중 수집기 테스트. 세션과 웹소켓은 가짜다.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

from collections import deque
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.collector import (
    IntradayWatcher,
    WatchEvent,
    WatchKind,
    RealtimeQuoteCollector,
    RealtimeSessions,
    choose_realtime,
    turnover_ranking,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis_realtime import (
    IndexTick,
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

    def __init__(self, root: Path, now: datetime = at(8, 30)) -> None:
        self.root = root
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
        client = FakeClient(environment, connect, self.clock)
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
    sessions.poll()  # TRANSIENT로 빈 구간을 열고 기다린다.
    assert setup.clock.sleeps == [5.0]
    assert sessions.gaps()[-1] == RealtimeGap(
        session="LIVE", start=failed_from, end=None, reason="TRANSIENT"
    )
    sessions.poll()  # 다시 붙어 빈 구간을 닫는다.
    assert sessions.gaps()[-1].end == setup.clock.now
    sessions.poll()
    assert sessions.errors() == {"MALFORMED": 1}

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
