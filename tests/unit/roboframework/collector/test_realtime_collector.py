"""실시간 세션 나눠 쓰기, 종목 고르기, 장중 수집기 테스트. 세션과 웹소켓은 가짜다.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

import json
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

import roboframework.collector.realtime as realtime_collector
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
from roboframework.storage.realtime_summary import summarize_realtime_day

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
    sessions.poll()  # TRANSIENT로 빈 구간을 열고 그 세션은 5초 쉰다.
    assert setup.clock.sleeps == []
    # 끊김 구간의 끝에 곧바로 이어져 하나로 합쳤다.
    assert sessions.gaps() == (
        RealtimeGap(session="LIVE", start=alive, end=None, reason="disconnected, TRANSIENT"),
    )
    for _ in range(10):
        sessions.poll()  # 쉬는 동안은 부르지 않고 조금씩 잔다.
    assert setup.clock.sleeps == [0.5] * 10 and len(setup.connects) == 2
    sessions.poll()  # 다시 붙어 빈 구간을 닫는다.
    assert sessions.gaps()[-1].end == setup.clock.now
    closed = sessions.gaps()
    live.step = timedelta(seconds=1)
    sessions.poll()  # 형식 오류 하나는 세기만 하고 빈 구간을 열지 않는다.
    assert sessions.gaps() == closed and len(closed) == 1
    assert sessions.errors() == {"TRANSIENT": 1, "MALFORMED": 1}
    for _ in range(11):
        sessions.poll()
    assert sessions.gaps() == closed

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


@pytest.mark.parametrize(("busy", "quiet"), [(LIVE, None), (LIVE, PAPER), (PAPER, LIVE)])
def test_receive_window_captures_asymmetric_traffic_without_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    busy: KisEnvironment, quiet: KisEnvironment | None,
) -> None:
    """어느 쪽이 한가해도 상대 시세를 밀어내지 않고, 둘 다 조용해지면 예전 대기로 돌아간다.

    @doc: knowledge/semantic/design/Data.md#136-수집기
    """
    start = at(15, 39, 27)
    stop_sending = start + timedelta(seconds=30)
    clock = Clock(start)
    write_time = 0.0
    waits: dict[KisEnvironment, list[tuple[datetime, float]]] = {LIVE: [], PAPER: []}
    symbols = {LIVE: "000001", PAPER: "000002"}
    monkeypatch.setattr(
        realtime_collector, "_monotonic", lambda: (clock.now - start).total_seconds() + write_time
    )

    class PacedSocket:
        def __init__(self, environment: KisEnvironment) -> None:
            self.environment = environment
            self.interval = timedelta(seconds=0.25 if environment is busy else 5)
            self.next_at = start

        def send_text(self, text: str) -> None:
            pass

        def receive_text(self, timeout: float) -> str | None:
            waits[self.environment].append((clock.now, timeout))
            deadline = clock.now + timedelta(seconds=timeout)
            if self.next_at >= stop_sending or self.next_at > deadline:
                clock.now = deadline
                return None
            event_at = self.next_at
            clock.now = max(clock.now, event_at)
            self.next_at += self.interval
            values = ["0"] * 34
            values[:4] = [symbols[self.environment], f"{event_at:%H%M%S}", "100", "2"]
            values[13] = str((event_at - start) // self.interval + 1)
            values[21], values[33] = "1", f"{event_at:%Y%m%d}"
            return "0|H0STCNT0|001|" + "^".join(values)

        def close(self) -> None:
            pass

    def make(*, environment: KisEnvironment, connect: Callable[..., Any]) -> KisRealtimeClient:
        return KisRealtimeClient(
            app_key="fake-app-key",
            app_secret="fake-app-secret",
            environment=environment,
            http=lambda _: HttpResponse(status=200, body=b'{"approval_key":"fake-approval-key"}'),
            connect=connect,
            clock=clock,
            monotonic=lambda: (clock.now - start).total_seconds(),
            sleep=clock.sleep,
        )

    sessions = RealtimeSessions(
        make_client=make,
        connect=lambda url: PacedSocket(PAPER if "31000" in url else LIVE),
        clock=clock,
        sleep=clock.sleep,
    )
    collector = RealtimeQuoteCollector(
        sessions=sessions, data_dir=tmp_path, clock=clock, flush_every=timedelta(seconds=12)
    )
    append = collector._store.append
    write = collector._log.write

    def append_with_time(*args: Any) -> int:
        nonlocal write_time
        write_time += 0.03
        return append(*args)

    def write_with_time(*args: Any) -> None:
        nonlocal write_time
        write_time += 0.02
        write(*args)

    monkeypatch.setattr(collector._store, "append", append_with_time)
    monkeypatch.setattr(collector._log, "write", write_with_time)
    with caplog.at_level("INFO", logger=realtime_collector.__name__):
        holdings = [symbols[LIVE]] if quiet is None else list(symbols.values())
        record = collector.collect_day(holdings=holdings, live_reserved=37)

    prefix = "realtime receive window "
    messages = [message for message in caplog.messages if message.startswith(prefix)]
    assert len(messages) == 3
    assert not any(word in message for message in messages for word in ("000001", "000002", "fake-", "H0STCNT0"))
    windows = [json.loads(message.removeprefix(prefix)) for message in messages]
    assert sum(window["stored_rows"] for window in windows) == record.rows["trade"]
    assert [window["storage_ms"] for window in windows] == [50.0, 50.0, 30.0]
    assert [window["started_at"] for window in windows[1:]] == [window["ended_at"] for window in windows[:-1]]
    trades = RealtimeStore(tmp_path).read_trades(KR, DAY)
    expected = {busy: 120} if quiet is None else {busy: 120, quiet: 6}
    for environment, count in expected.items():
        metrics = [window["sessions"][environment.value] for window in windows]
        assert sum(item["text_messages"] for item in metrics) == count, environment
        assert sum(item["event_age"]["trade"]["count"] for item in metrics) == count
        assert max(item["event_age"]["trade"]["max_ms"] for item in metrics) <= (1_000 if environment is busy else 100)
        assert [row.cumulative_volume for row in trades if row.symbol == symbols[environment]] == list(range(1, count + 1))
    if quiet is None:
        assert not waits[PAPER] and all(wait == 0.5 for _, wait in waits[LIVE])
    else:
        for environment, reads in waits.items():
            assert all(0 < wait <= 0.5 for _, wait in reads)
            assert any(wait == 0.01 for moment, wait in reads if start < moment < stop_sending), environment
            assert any(wait == 0.5 for moment, wait in reads if moment >= stop_sending + timedelta(seconds=1)), environment


def test_legacy_clients_keep_the_callers_wait_during_shared_traffic(
    setup: Setup, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """한국투자증권 이외의 세션에는 시세가 들어와도 지정한 대기를 준다.

    @doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기
    """
    waits: list[float] = []

    def record(client: FakeClient) -> None:
        receive = client.receive

        def take(timeout: float) -> tuple[object, ...]:
            waits.append(timeout)
            return receive(timeout)

        monkeypatch.setattr(client, "receive", take)

    setup.clock.now = at(9)
    for environment, client in setup.clients.items():
        client.step = timedelta(milliseconds=10)
        setup.sessions.assign("quotes", environment, [(TRADE, "000001")])
        client.script.extend([(trade("000001", at(9)),)] * 2)
        record(client)
    results = [setup.sessions.poll(timeout=0.4) for _ in range(3)]
    assert results == [0, 2, 2] and waits == [0.4] * 6


@pytest.mark.parametrize("bad_at", [None, at(15, 39).replace(tzinfo=None)])
def test_a_bad_event_time_does_not_stop_receiving_or_count_as_lag(
    setup: Setup, caplog: pytest.LogCaptureFixture, bad_at: object
) -> None:
    """시각이 잘못된 시세는 이전과 같이 무효로 세고 다음 체결을 저장한다.

    @doc: knowledge/semantic/design/Data.md#136-수집기
    """
    setup.clock.now = at(15, 39, 56)
    live = setup.clients[LIVE]
    live.step = timedelta(seconds=1)
    valid = trade("000001", at(15, 39, 59))
    live.script.extend([(replace(valid, at=bad_at),), (valid,)])
    with caplog.at_level("INFO", logger=realtime_collector.__name__):
        record = setup.collector.collect_day(holdings=["000001"])
    assert record.errors == {"invalid": 1}
    assert record.rows == {"trade": 1}
    assert [item.at for item in RealtimeStore(setup.root).read_trades(KR, DAY)] == [valid.at]
    prefix = "realtime receive window "
    (message,) = (item for item in caplog.messages if item.startswith(prefix))
    age = json.loads(message.removeprefix(prefix))["sessions"]["LIVE"]["event_age"]["trade"]
    assert age == {"count": 1, "mean_ms": 0.0, "max_ms": 0.0}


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
    assert (
        RealtimeGap(session="LIVE", start=at(10, 30), end=at(11), reason="restart") in record.gaps
    )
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


def test_collector_passes_the_receipt_time_without_dropping_old_trades(setup: Setup) -> None:
    """늦게 받은 급락 체결은 저장하고 알리되, 최근 체결이 도착할 때 복구를 알린다.

    @doc: knowledge/semantic/design/Data.md#159-수집-서비스가-쓰는-법
    """
    watcher = IntradayWatcher(data_dir=setup.root, clock=lambda: at(15))
    watcher.set_holdings(["000001"])
    alerts: list[tuple[WatchEvent, ...]] = []
    watching(setup, watcher, alerts)
    setup.clock.now = at(15)
    live = setup.clients[LIVE]
    live.step = timedelta(minutes=1)
    live.script.extend([
        (trade("000001", at(15, 2)),),
        (),
        (),
        (falling_trade("000001", at(15, 3)),),
        (trade("000001", at(15, 6)),),
    ])

    record = setup.collector.collect_day(holdings=["000001"], end_at=time(15, 7))

    trades = RealtimeStore(setup.root).read_trades(KR, DAY)
    assert record.rows == {"trade": 3}
    assert [(row.at, row.received_at) for row in trades] == [
        (at(15, 2), at(15, 2)),
        (at(15, 3), at(15, 5)),
        (at(15, 6), at(15, 6)),
    ]
    assert [(event.kind, event.at) for batch in alerts for event in batch] == [
        (WatchKind.FEED_STALE, at(15, 4)),
        (WatchKind.STOCK_DAY_DROP, at(15, 3)),
        (WatchKind.FEED_RESUMED, at(15, 6)),
    ]


class BrokenWatcher(IntradayWatcher):
    """듣기와 확인에서 늘 실패하는 감시기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def listen(
        self, environment: KisEnvironment, event: object, *, received_at: datetime | None = None
    ) -> None:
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
    # 형식 오류의 구간은 정상 시세가 와야 닫힌다.
    live.script.append((trade("005930", at(9)),))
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


def test_paper_refused_all_morning_is_alerted_without_delaying_drops(retrying: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    put_raw(retrying.root, date(2026, 12, 23), {"000003": ("10", 10), "000004": ("100", 10)})
    watcher = IntradayWatcher(data_dir=retrying.root, clock=retrying.clock)
    watcher.set_holdings(["000001"])
    alerts: list[tuple[datetime, WatchEvent]] = []
    retrying.collector = RealtimeQuoteCollector(
        sessions=retrying.sessions,
        data_dir=retrying.root,
        clock=retrying.clock,
        sleep=retrying.clock.sleep,
        watcher=watcher,
        on_alerts=lambda events: alerts.extend((retrying.clock.now, e) for e in events),
    )
    retrying.clock.now = at(9, 0)
    live, paper = retrying.clients[LIVE], retrying.clients[PAPER]
    assert isinstance(paper, RetryingClient)
    paper.rejecting = True
    live.step = timedelta(seconds=1)
    start = at(9, 0, 1)
    moments = [start + timedelta(seconds=n) for n in range(25 * 60)]
    drop_at = at(9, 16)
    live.script.extend(
        (falling_trade("000001", m) if m == drop_at else trade("000001", m),) for m in moments
    )
    retrying.collector.collect_day(holdings=["000001"], live_reserved=37, end_at=time(9, 25))
    assert retrying.clock.sleeps == []
    sent = [(moment, event.kind, event.key) for moment, event in alerts]
    # 모의만 받지 못하면 정규장(9:05부터)에 10분 뒤 한 번 알리고, 시세 전체 끊김은 내지 않는다.
    stale = [(moment, kind) for moment, kind, key in sent if kind is WatchKind.SESSION_STALE]
    assert [key for _, kind, key in sent if kind is WatchKind.SESSION_STALE] == ["PAPER"]
    assert at(9, 15) <= stale[0][0] <= at(9, 15, 6)
    assert not [kind for _, kind, _ in sent if kind is WatchKind.FEED_STALE]
    # 급락 알림은 감시 간격(5초) 안에 나갔다.
    (drop,) = [moment for moment, kind, _ in sent if kind is WatchKind.STOCK_DAY_DROP]
    assert drop - drop_at <= timedelta(seconds=6)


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
    # 붙자마자 끊기는 동안이 빈틈 없이 빈 구간 하나로 이어진다.
    assert [(gap.start, gap.end) for gap in sessions.gaps()] == [(marks[0], marks[-1])]
    assert {gap.reason for gap in sessions.gaps()} == {"disconnected"}


class FakeSocket:
    """실전 웹소켓. 받을 때마다 step(1초)이 흐르고 체결을 하나씩 준다. fail_at에 끊긴다.

    malformed_every번째 메시지마다 형식이 틀린 글을 주고, flapping이면 붙자마자 끊긴다.
    bad_trades면 체결이 모두 틀리고, bad_books면 체결 사이마다 틀린 호가를 준다.
    pingpong_every마다 PINGPONG을, reject에 든 키의 등록에는 거부 답을 준다.
    send_step은 보낼 때마다 흐르는 시간이다(접속과 등록 사이).

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.sent: list[str] = []
        self.fail_at: datetime | None = None
        self.closed = False
        self.step = timedelta(seconds=1)
        self.malformed_every = 0
        self.flapping = False
        self.count = 0
        self.bad_trades = False
        self.bad_books = False
        self.pingpong_every: timedelta | None = None
        self.next_ping = clock.now
        self.reject: set[str] = set()
        self.replies: deque[str] = deque()
        self.send_step = timedelta(0)
        self.silent = False

    def send_text(self, text: str) -> None:
        self.sent.append(text)
        self.clock.now += self.send_step
        message = json.loads(text)
        body = message.get("body") if isinstance(message, dict) else None
        wanted = body.get("input") if isinstance(body, dict) else None
        if isinstance(wanted, dict) and wanted.get("tr_key") in self.reject:
            header = {"tr_id": wanted["tr_id"], "tr_key": wanted["tr_key"]}
            reply = {"rt_cd": "1", "msg_cd": "OPSP9999", "msg1": "NOT ALLOWED"}
            self.replies.append(json.dumps({"header": header, "body": reply}))

    def receive_text(self, timeout: float) -> str | None:
        self.clock.now += self.step
        if self.flapping or (self.fail_at is not None and self.clock.now >= self.fail_at):
            self.fail_at = None
            raise MarketDataError("socket closed", kind=FailureKind.TRANSIENT)
        if self.replies:
            return self.replies.popleft()
        if self.silent:
            return None
        if self.pingpong_every is not None and self.clock.now >= self.next_ping:
            self.next_ping = self.clock.now + self.pingpong_every
            return json.dumps({"header": {"tr_id": "PINGPONG", "datetime": "20261224090000"}})
        self.count += 1
        if self.bad_books and self.count % 2 == 0:
            return "0|H0STASP0|001|000001^bad"
        if self.malformed_every and self.count % self.malformed_every == 0:
            return "not a feed"
        if self.bad_trades:
            return "0|H0STCNT0|001|000001^bad"
        local = self.clock.now.astimezone(KR.timezone)
        values = ["0"] * 34
        values[0], values[1], values[2], values[3] = ("000001", f"{local:%H%M%S}", "100", "2")
        values[21], values[33] = "1", f"{local:%Y%m%d}"
        return "0|H0STCNT0|001|" + "^".join(values)

    def close(self) -> None:
        self.closed = True


def real_sessions(
    clock: Clock, paper_status: int
) -> tuple[RealtimeSessions, list[str], FakeSocket]:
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


def test_malformed_messages_on_a_live_connection_do_not_open_gaps(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, _, socket = real_sessions(clock, 200)
    got: list[object] = []
    sessions.add_listener(lambda environment, event: got.append(event))
    sessions.assign("quotes", LIVE, [(TRADE, "000001")])
    socket.step = timedelta(seconds=0.05)
    socket.malformed_every = 3
    start = clock.now
    with caplog.at_level("ERROR"):
        while clock.now < start + timedelta(minutes=1):
            sessions.poll()
    # 1초 20건 가운데 3분의 1이 틀려도 세기만 하고 기록이 부풀지 않는다.
    assert sessions.gaps() == ()
    assert sessions.errors() == {"MALFORMED": socket.count // 3}
    assert len(got) == socket.count - socket.count // 3 >= 790
    assert not [item for item in caplog.records if item.levelname == "ERROR"]

    # 모든 메시지가 틀리면 받지 못한 때로 보고 5초 뒤에 연다.
    socket.malformed_every = 1
    alive = clock.now
    while not sessions.gaps():
        sessions.poll()
    assert alive - timedelta(seconds=0.1) <= sessions.gaps()[0].start <= alive
    assert clock.now - alive <= timedelta(seconds=5.1)


def test_flapping_connection_logs_once_and_leaves_one_gap(caplog: pytest.LogCaptureFixture) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, _, socket = real_sessions(clock, 200)
    sessions.assign("quotes", LIVE, [(TRADE, "000001")])
    for _ in range(10):
        sessions.poll()
    alive = clock.now
    socket.flapping = True
    with caplog.at_level("ERROR"):
        while clock.now < alive + timedelta(minutes=12):
            sessions.poll()
    # 붙었다 곧 끊기기를 되풀이해도 이어진 실패로 세어 10분 뒤에 한 번 알린다.
    errors = [item for item in caplog.records if item.levelname == "ERROR"]
    assert len(errors) == 1 and "has failed" in errors[0].getMessage()
    assert len(socket.sent) > 10  # 그동안 여러 번 다시 붙었다.
    # 그동안이 받지 못한 시간 하나로 남는다.
    gaps = sessions.gaps()
    assert len(gaps) == 1 and gaps[0].start == alive and gaps[0].reason == "TRANSIENT"
    socket.flapping = False
    while sessions.gaps()[-1].end is None:
        sessions.poll()
    assert len(sessions.gaps()) == 1


def test_rejected_index_and_holding_registrations_are_logged_and_alerted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(8, 30))
    sessions, _, socket = real_sessions(clock, 200)
    socket.reject = {"0001", "2001", "000002"}  # KOSPI, KOSPI200, 보유 000002
    watcher = IntradayWatcher(data_dir=tmp_path, clock=clock)
    watcher.set_holdings(["000001", "000002"])
    alerts: list[tuple[datetime, WatchEvent]] = []
    collector = RealtimeQuoteCollector(
        sessions=sessions,
        data_dir=tmp_path,
        clock=clock,
        sleep=clock.sleep,
        watcher=watcher,
        on_alerts=lambda events: alerts.extend((clock.now, e) for e in events),
    )
    with caplog.at_level("WARNING", logger="roboframework.collector.realtime"):
        record = collector.collect_day(holdings=["000001", "000002"], end_at=time(9, 10))
    rejected = [r.getMessage() for r in caplog.records if "registration rejected" in r.getMessage()]
    # 보유 000002는 체결과 호가가 같은 키라 둘 다 거부된다.
    assert len(rejected) == 4 and any("index KOSPI200" in m for m in rejected)
    assert not any("app-key" in m or "approval-1234" in m for m in rejected)
    assert {(env, channel, key) for env, channel, key, _ in sessions.rejections()} == {
        (LIVE, INDEX, "KOSPI"),
        (LIVE, INDEX, "KOSPI200"),
        (LIVE, TRADE, "000002"),
        (LIVE, BOOK, "000002"),
    }
    reasons = {gap.reason for gap in record.gaps}
    assert {"REJECTED index KOSPI", "REJECTED trade 000002"} <= reasons
    assert record.errors["UNKNOWN"] == 4
    # 08:30의 거부를 정규장이 시작되면 묶음마다 한 번 알린다.
    events = [(moment, e) for moment, e in alerts if e.kind is WatchKind.SUBSCRIPTION_REJECTED]
    assert [(e.key, e.symbols) for _, e in events] == [
        ("index", ("KOSPI", "KOSPI200")),
        ("holdings", ("000002",)),
    ]
    assert all(at(9, 0) <= moment <= at(9, 0, 6) for moment, _ in events)
    assert events[0][1].since is not None and events[0][1].since < at(8, 31)
    assert "KOSPI, KOSPI200" in events[0][1].text
    assert record.rows["trade"] > 2000  # 거부되지 않은 체결은 그대로 받았다.


def test_one_channel_all_malformed_opens_its_gap_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, _, socket = real_sessions(clock, 200)
    sessions.assign("quotes", LIVE, [(TRADE, "000001"), (BOOK, "000001")])
    for _ in range(5):
        sessions.poll()
    socket.step = timedelta(seconds=0.05)
    socket.bad_books = True
    socket.pingpong_every = timedelta(seconds=3)
    start = clock.now
    with caplog.at_level("WARNING", logger="roboframework.collector.realtime"):
        while clock.now < start + timedelta(minutes=20):
            sessions.poll()
    # 체결은 받는데 호가만 모두 틀린 것이 호가의 빈 구간으로 드러난다.
    gaps = sessions.gaps()
    assert [(gap.reason, gap.end) for gap in gaps] == [("MALFORMED order_book", None)]
    # 그날 정상 호가가 없었으므로 처음 부른 때부터다.
    assert gaps[0].start == sessions.started_at
    assert sessions.errors()["MALFORMED"] > 10_000
    messages = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert sum("malformed order_book message:" in m for m in messages) == 1  # 처음 한 건
    summaries = [m for m in messages if "malformed messages in the last" in m]
    assert 19 <= len(summaries) <= 21 and all("order_book=" in m for m in summaries)
    assert any("only malformed order_book" in m for m in messages)
    # 호가가 다시 오면 닫힌다.
    socket.bad_books = False
    socket.count = 0
    socket.malformed_every = 0
    books = order_book_text(clock)
    socket.replies.extend([books])
    sessions.poll()
    assert sessions.gaps()[0].end is not None


def order_book_text(clock: Clock) -> str:
    """000001의 정상 호가 글.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    local = clock.now.astimezone(KR.timezone)
    values = ["1"] * 45
    values[0], values[1], values[2] = "000001", f"{local:%H%M%S}", "0"
    return "0|H0STASP0|001|" + "^".join(values)


def test_all_malformed_with_pingpong_opens_a_gap_but_a_quiet_session_does_not() -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, _, socket = real_sessions(clock, 200)
    sessions.assign("quotes", LIVE, [(TRADE, "000001")])
    for _ in range(5):
        sessions.poll()
    # 아무것도 오지 않는 조용한 세션은 열지 않는다.
    socket.silent = True
    quiet = clock.now
    while clock.now < quiet + timedelta(minutes=2):
        sessions.poll()
    assert sessions.gaps() == ()
    # 1초 20건이 모두 틀리고 3초마다 PINGPONG이 와도 5초 뒤에 연다.
    socket.silent = False
    socket.step = timedelta(seconds=0.05)
    socket.bad_trades = True
    socket.pingpong_every = timedelta(seconds=3)
    socket.next_ping = clock.now
    bad_from = clock.now
    while not sessions.gaps():
        sessions.poll()
    assert clock.now - bad_from <= timedelta(seconds=5.1)
    (gap,) = sessions.gaps()
    assert gap.reason == "MALFORMED trade" and gap.start <= quiet
    assert any("PINGPONG" in text for text in socket.sent)  # PINGPONG을 받아 돌려줬다.


def test_flapping_with_time_passing_while_registering_leaves_one_gap() -> None:
    """@doc: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기"""
    clock = Clock(at(9, 0))
    sessions, _, socket = real_sessions(clock, 200)
    sessions.assign("quotes", LIVE, [(TRADE, "000001"), (BOOK, "000001")])
    socket.send_step = timedelta(milliseconds=1)
    for _ in range(10):
        sessions.poll()
    alive = clock.now
    socket.flapping = True
    while clock.now < alive + timedelta(hours=2):
        sessions.poll()
    socket.flapping = False
    while sessions.gaps()[-1].end is None:
        sessions.poll()
    # 접속과 등록 사이에 시계가 흘러도 두 시간이 구간 하나로 남는다.
    assert len(socket.sent) > 100
    (gap,) = sessions.gaps()
    assert gap.start == alive and gap.end is not None
    assert gap.end - alive >= timedelta(hours=2)


class OldRealtimeClient(KisRealtimeClient):
    """접속 키 거절을 가리지 못하던 옛 연결(2026-12-26 앞의 판). 거절을 등록 거부(UNKNOWN)로 낸다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def _key_refused(self) -> None:  # type: ignore[override]
        return


FIVE = timedelta(minutes=5)


class DaySocket:
    """하루의 장을 흉내 내는 웹소켓. 등록한 것마다 5분에 하나씩, 마감(15:30)의 종가 체결까지 준다.

    체결은 9시부터 오고 동시호가(15:20~15:30)에는 없다. mute(채널, 키, 때)가 참이면 그 줄은 오지 않는다.
    down(때)이 참이면 끊기고, refused(때)가 참이면 접속 키를, reject의 키는 등록을 거절한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, clock: Clock, plan: dict[str, Any]) -> None:
        self.clock = clock
        self.plan = plan
        self.keys: list[tuple[str, str]] = []
        self.queue: deque[str] = deque()
        self.next = self.after(clock.now)

    def after(self, moment: datetime) -> datetime:
        start = at(8, 30)
        return start + ((moment - start) // FIVE + 1) * FIVE

    def send_text(self, text: str) -> None:
        wanted = json.loads(text)["body"]["input"]
        entry = (wanted["tr_id"], wanted["tr_key"])
        reply = {"rt_cd": "0", "msg1": "SUBSCRIBE SUCCESS"}
        if self.plan.get("refused", lambda _: False)(self.clock.now):
            reply = {"rt_cd": "1", "msg_cd": "OPSP0011", "msg1": "invalid approval : NOT FOUND"}
        elif entry[1] in self.plan.get("reject", ()):
            reply = {"rt_cd": "1", "msg_cd": "OPSP9999", "msg1": "NOT ALLOWED"}
        else:
            self.keys.append(entry)
        self.queue.append(json.dumps({"header": wanted, "body": reply}))

    def receive_text(self, timeout: float) -> str | None:
        if self.plan.get("down", lambda _: False)(self.clock.now):
            raise MarketDataError("socket closed", kind=FailureKind.TRANSIENT)
        if not self.queue and self.clock.now >= self.next:
            for channel, key in self.keys:
                self.offer(channel, key, self.next)
            self.next = self.after(self.next)
        if self.queue:
            self.clock.now += timedelta(milliseconds=1)
            return self.queue.popleft()
        # 한 세션이 쉬는 동안 다른 세션의 밀린 글이 늦어지므로 짧게 민다.
        self.clock.now += timedelta(seconds=3)
        return None

    def offer(self, channel: str, key: str, moment: datetime) -> None:
        closing = at(15, 20) <= moment < at(15, 30)
        if moment > at(15, 30) or self.plan.get("mute", lambda *_: False)(channel, key, moment):
            return
        local = f"{self.clock.now:%H%M%S}"
        if channel == BOOK.value:
            values = ["1"] * 45
            values[0], values[1], values[2] = key, local, "0"
        elif moment < at(9) or (channel == TRADE.value and closing):
            return
        elif channel == TRADE.value:
            values = ["0"] * 34
            values[0], values[1], values[2], values[3] = key, local, "100", "2"
            values[21], values[33] = "1", f"{self.clock.now:%Y%m%d}"
        else:
            values = [key, local, "100", "2", "1", "1", "1"]
        self.queue.append(f"0|{channel}|001|" + "^".join(values))

    def close(self) -> None:
        self.queue.clear()


def since(hour: int, minute: int) -> Callable[..., bool]:
    """마지막 인자의 때가 그때부터면 참.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return lambda *values: values[-1] >= at(hour, minute)


DROP = {"down": since(9, 5)}
BOTH = {"down": since(14, 0)}
QUIET = {"mute": since(11, 0)}
MINUTE = {"down": lambda moment: at(11) <= moment < at(11, 1)}
NO_TRADES = {"mute": lambda c, _, moment: c == TRADE.value and moment >= at(11)}
NO_INDEX = {"mute": lambda c, *_: c == INDEX.value}
LATE = {"down": since(15, 26)}
ONE_REFUSED = {"reject": {"000003"}}
HEALED = {"refused": lambda moment: moment < at(8, 55)}
REFUSED = {"refused": lambda _: True}
MIDDAY = {"down": MINUTE["down"], "refused": since(11, 0)}


@pytest.mark.parametrize("client", [KisRealtimeClient, OldRealtimeClient])
@pytest.mark.parametrize(
    ("live", "paper", "blocking"),
    [
        ({}, {}, []),
        (MINUTE, {}, []),
        (ONE_REFUSED, {}, []),
        (DROP, {}, ["stopped=3"]),
        ({}, DROP, ["stopped=2"]),
        (BOTH, BOTH, ["stopped=5"]),
        ({}, QUIET, ["stopped=2"]),
        (QUIET, QUIET, ["stopped=5"]),
        (NO_TRADES, {}, ["stopped=1"]),
        (NO_INDEX, {}, ["no_rows"]),
        ({}, LATE, ["stopped=1"]),
        (LATE, LATE, ["stopped=2"]),
        (HEALED, {}, None),
        (REFUSED, {}, None),
        ({}, MIDDAY, None),
    ],
)
def test_the_summary_judges_whole_days_of_both_clients(
    tmp_path: Path,
    client: type[KisRealtimeClient],
    live: dict[str, Any],
    paper: dict[str, Any],
    blocking: list[str] | None,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    clock = Clock(at(8, 30))
    plans = {LIVE: live, PAPER: paper}

    def make(*, environment: KisEnvironment, connect: Callable[[str], Any]) -> KisRealtimeClient:
        return client(
            app_key="app-key-1234",
            app_secret="app-secret-1234",
            environment=environment,
            http=lambda _: HttpResponse(status=200, body=b'{"approval_key": "approval-1234"}'),
            connect=connect,
            clock=clock,
            monotonic=lambda: clock.now.timestamp(),
            sleep=clock.sleep,
        )

    def connect(url: str) -> DaySocket:
        plan = plans[PAPER if "31000" in url else LIVE]
        if plan.get("down", lambda _: False)(clock.now):
            raise MarketDataError("connection refused", kind=FailureKind.TRANSIENT)
        return DaySocket(clock, plan)

    sessions = RealtimeSessions(make_client=make, connect=connect, clock=clock, sleep=clock.sleep)
    collector = RealtimeQuoteCollector(
        sessions=sessions,
        data_dir=tmp_path,
        clock=clock,
        sleep=clock.sleep,
        poll_timeout=5,
        flush_every=timedelta(hours=1),
    )
    # 실전 19종목(지수 둘을 더해 40건), 모의 2종목이다.
    record = collector.collect_day(holdings=[f"{n:06d}" for n in range(1, 22)])
    summary = summarize_realtime_day(tmp_path, KR, DAY)

    old = client is OldRealtimeClient
    if blocking is not None:
        assert list(summary.blocking) == blocking
    elif live is HEALED and not old:
        assert record.errors["AUTH"] >= 3 and summary.blocking == ()
        assert any(note.startswith("AUTH") and "recovered" in note for note in summary.notes)
    else:
        name = "UNKNOWN" if old else "AUTH"
        ending = "stopped=2" if paper is MIDDAY else "no_rows"
        assert summary.blocking == (f"{name}={record.errors[name]}", ending)
