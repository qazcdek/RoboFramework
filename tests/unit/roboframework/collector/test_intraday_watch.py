"""장중 감시 규칙과 감시기 테스트. 증권사를 부르지 않고 관측을 직접 넣는다.

@doc: knowledge/semantic/design/Data.md#15-장중-감시
"""

import random
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector import (
    IntradayWatcher,
    WatchEvent,
    WatchKind,
    WatchRules,
    estimate_limit_down,
    previous_closes,
    previous_index_closes,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata.kis import KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis_realtime import (
    IndexTick,
    OrderBook,
    OrderBookLevel,
    RealtimeChannel,
    Trade,
)
from roboframework.storage import IndexCloseStore, IntradayAlertLog, RawDailyBarStore

KR = Market.KR
DAY = date(2026, 12, 24)
D = Decimal


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour, minute, second), KR.timezone)


def kinds(events: tuple[WatchEvent, ...]) -> list[tuple[WatchKind, str]]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return [(event.kind, event.key) for event in events]


class Moving:
    """옮길 수 있는 시계. 감시기의 날은 이 시계로만 정해진다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def watcher(
    root: Path, clock: Callable[[], datetime] | None = None, **rules: object
) -> IntradayWatcher:
    """보유 종목 000001(전날 종가 10,000)과 KOSPI(전날 2,500)를 지켜보는 감시기.

    clock을 주지 않으면 DAY 08:00에 멈춘 시계다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    # 다시 내기는 따로 시험한다. 다른 시험에서는 확인하지 않은 사건이 다시 나오지 않게 한다.
    rules.setdefault("resend_after", timedelta(days=30))
    made = IntradayWatcher(
        data_dir=root,
        rules=WatchRules(**rules),  # type: ignore[arg-type]
        clock=clock if clock is not None else lambda: at(8, 0),
    )
    made.set_holdings(["000001"], previous_closes={"000001": D(10_000)})
    made.set_index_closes({"KOSPI": D(2_500)})
    return made


def test_day_drop_fires_at_each_deeper_step_once(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    w = watcher(tmp_path)
    w.observe_trade("000001", at(9, 1), D(9_400))
    assert w.check(at(9, 1)) == ()
    w.observe_trade("000001", at(9, 2), D(9_280))
    (event,) = w.check(at(9, 2))
    assert (event.kind, event.level, event.reference) == (
        WatchKind.STOCK_DAY_DROP,
        D("-0.07"),
        D(10_000),
    )
    assert event.change == D("-0.072") and "-7.2%" in event.text
    w.observe_trade("000001", at(9, 30), D(9_500))
    w.observe_trade("000001", at(9, 40), D(9_200))
    assert WatchKind.STOCK_DAY_DROP not in [e.kind for e in w.check(at(9, 40))]
    w.observe_trade("000001", at(10, 0), D(8_400))
    day_drops = [e for e in w.check(at(10, 0)) if e.kind is WatchKind.STOCK_DAY_DROP]
    assert [e.level for e in day_drops] == [D("-0.15")]


def test_change_in_trade_sets_the_reference(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = watcher(tmp_path)
    # 권리락으로 기준가가 9,000이면 8,500은 -5.6%라 걸리지 않는다.
    w.observe_trade("000001", at(9, 1), D(8_500), change=D(-500))
    assert WatchKind.STOCK_DAY_DROP not in [e.kind for e in w.check(at(9, 1))]


def test_no_previous_close_is_reported_once_and_other_rules_still_run(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = IntradayWatcher(
        data_dir=tmp_path,
        rules=WatchRules(resend_after=timedelta(days=30)),
        clock=lambda: at(8, 0),
    )
    w.set_holdings(["000002"], limit_downs={"000002": D(700)})
    w.observe_trade("000002", at(9, 1), D(1_000))
    w.observe_trade("000002", at(9, 2), D(960))
    w.observe_trade("000002", at(9, 3), D(700))
    assert kinds(w.check(at(9, 3))) == [
        (WatchKind.NO_REFERENCE, "000002"),
        (WatchKind.STOCK_FAST_DROP, "000002"),
        (WatchKind.LIMIT_DOWN, "000002"),
    ]
    w.observe_index("KOSPI", at(9, 4), D(2_400))
    assert kinds(w.check(at(9, 4))) == [(WatchKind.NO_REFERENCE, "KOSPI")]


def test_fast_drop_uses_the_high_inside_the_window(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = watcher(tmp_path)
    w.observe_trade("000001", at(9, 0), D(10_500))
    w.observe_trade("000001", at(9, 6), D(10_200))  # 9:00의 값은 창 밖이다.
    assert w.check(at(9, 6)) == ()
    w.observe_trade("000001", at(9, 8), D(9_890))
    (event,) = w.check(at(9, 8))
    assert event.kind is WatchKind.STOCK_FAST_DROP and event.reference == D(10_200)
    w.observe_trade("000001", at(9, 20), D(9_950))
    w.observe_trade("000001", at(9, 22), D(9_600))
    assert w.check(at(9, 22)) == ()  # 같은 단계는 하루 한 번이다.


def test_index_drop(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = watcher(tmp_path)
    w.observe_index("KOSPI", at(9, 1), D(2_460))
    assert w.check(at(9, 1)) == ()
    w.observe_index("KOSPI", at(9, 2), D(2_449))
    w.observe_index("KOSPI", at(9, 3), D(2_390))
    events = w.check(at(9, 3))
    assert [(e.kind, e.level) for e in events] == [
        (WatchKind.INDEX_DAY_DROP, D("-0.02")),
        (WatchKind.INDEX_DAY_DROP, D("-0.04")),
    ]


def test_limit_down_from_the_estimate(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    assert estimate_limit_down(D(70_000)) == D(49_000)
    assert estimate_limit_down(D(10_010)) == D(7_010)
    assert estimate_limit_down(D(2_850)) == D(1_995)
    assert estimate_limit_down(D(1_000_000)) == D(700_000)
    w = watcher(tmp_path, stock_day_steps=(), stock_fast_steps=())
    w.observe_trade("000001", at(9, 1), D(7_010))
    assert w.check(at(9, 1)) == ()
    w.observe_trade("000001", at(9, 2), D(7_000))
    (event,) = w.check(at(9, 2))
    assert (event.kind, event.reference) == (WatchKind.LIMIT_DOWN, D(7_000))
    off = watcher(tmp_path / "off", limit_down=False, stock_day_steps=(), stock_fast_steps=())
    off.observe_trade("000001", at(9, 2), D(7_000))
    assert off.check(at(9, 2)) == ()


def test_halted_symbol(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#156-거래정지와-지수를-아는-방법"""
    w = watcher(tmp_path, feed_stale_after=timedelta(hours=5))
    w.observe_halt("000001", at(9, 10), False)
    w.observe_halt("999999", at(9, 10), True)  # 보유하지 않은 종목
    assert w.check(at(9, 10)) == ()
    w.observe_halt("000001", at(9, 11), True)
    w.observe_halt("000001", at(9, 12), True)
    assert kinds(w.check(at(9, 12))) == [(WatchKind.HALTED, "000001")]


def test_restart_does_not_repeat_alerts(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    clock = Moving(at(8, 0))
    first = watcher(tmp_path, clock, stock_fast_steps=())
    first.observe_trade("000001", at(9, 1), D(9_200))
    sent = first.check(at(9, 1))
    assert len(sent) == 1
    first.acknowledge(sent)
    again = watcher(tmp_path, clock, stock_fast_steps=())
    again.observe_trade("000001", at(9, 30), D(9_250))
    assert again.check(at(9, 30)) == ()
    again.observe_trade("000001", at(9, 31), D(8_400))
    assert [e.level for e in again.check(at(9, 31))] == [D("-0.15")]
    assert IntradayAlertLog(tmp_path).read(KR, DAY) == {"stock_day_drop|000001": 2}
    # 다음 날은 그날의 전날 종가를 받아 새로 알린다.
    nxt = DAY + timedelta(days=1)
    again.set_holdings(["000001"], previous_closes={"000001": D(9_000)}, day=nxt)
    clock.now = at(9, 1, day=nxt)
    again.observe_trade("000001", at(9, 1, day=nxt), D(8_300))
    assert kinds(again.check(at(9, 1, day=nxt))) == [(WatchKind.STOCK_DAY_DROP, "000001")]


def test_written_but_not_returned_is_sent_after_restart(tmp_path: Path) -> None:
    """적은 뒤 죽음: 돌려주기 전에 꺼져도 다시 켜면 낸다.

    @doc: knowledge/semantic/design/Data.md#154-중복-막기
    """
    first = watcher(tmp_path, stock_fast_steps=(), feed_stale_after=timedelta(hours=9))
    first.observe_trade("000001", at(9, 1), D(9_200))  # check 전에 꺼진다.
    again = watcher(tmp_path, stock_fast_steps=(), feed_stale_after=timedelta(hours=9))
    (event,) = again.check(at(9, 2))
    assert (event.kind, event.key, event.value, event.level) == (
        WatchKind.STOCK_DAY_DROP,
        "000001",
        D(9_200),
        D("-0.07"),
    )
    assert event.at == at(9, 1) and event.event_id == "2026-12-24|stock_day_drop|000001|1"
    # 같은 사건을 규칙이 다시 내지 않는다.
    again.observe_trade("000001", at(9, 3), D(9_150))
    assert again.check(at(9, 3)) == ()


def test_returned_but_not_acknowledged_is_sent_again(tmp_path: Path) -> None:
    """돌려준 뒤 죽음: 확인하지 않은 사건은 다시 켜면 또 낸다. 확인한 것은 내지 않는다.

    @doc: knowledge/semantic/design/Data.md#154-중복-막기
    """
    rules = {"stock_fast_steps": (), "feed_stale_after": timedelta(hours=9)}
    first = watcher(tmp_path, **rules)
    first.observe_trade("000001", at(9, 1), D(9_200))
    first.observe_index("KOSPI", at(9, 1), D(2_440))
    day_drop, index_drop = first.check(at(9, 1))
    first.acknowledge([index_drop])
    again = watcher(tmp_path, **rules)
    assert again.check(at(9, 2)) == (day_drop,)
    again.acknowledge([day_drop.event_id])
    third = watcher(tmp_path, **rules)
    assert third.check(at(9, 3)) == ()
    assert IntradayAlertLog(tmp_path).unsent(KR, DAY) == ()


def test_unsent_from_the_day_before_is_sent_after_restart(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    rules = {"stock_fast_steps": (), "feed_stale_after": timedelta(hours=9)}
    first = watcher(tmp_path, **rules)
    first.observe_trade("000001", at(15, 0), D(9_200))
    nxt = DAY + timedelta(days=1)
    again = watcher(tmp_path, **rules)
    events = again.check(at(8, 0, day=nxt))
    assert kinds(events) == [(WatchKind.STOCK_DAY_DROP, "000001")]
    again.acknowledge(events)
    assert IntradayAlertLog(tmp_path).unsent(KR, DAY) == ()
    with pytest.raises(ValueError):
        again.acknowledge(["nonsense"])


def test_holdings_change(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    w = watcher(tmp_path)
    w.observe_trade("000003", at(9, 1), D(1))  # 보유하지 않은 종목은 보지 않는다.
    assert w.check(at(9, 1)) == ()
    w.observe_trade("000001", at(9, 2), D(9_200))
    assert len(w.check(at(9, 2))) == 1
    w.set_holdings(["000003"], previous_closes={"000003": D(100)})
    w.observe_trade("000001", at(9, 3), D(8_000))
    w.observe_trade("000003", at(9, 3), D(92))
    assert kinds(w.check(at(9, 3))) == [(WatchKind.STOCK_DAY_DROP, "000003")]
    w.set_holdings(["000001", "000003"])
    w.observe_trade("000001", at(9, 4), D(9_250))
    assert w.check(at(9, 4)) == ()  # 같은 날 이미 알렸다.


def test_feed_stale_and_resumed(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때"""
    w = watcher(tmp_path, symbol_stale_after=timedelta(hours=3))
    assert w.check(at(8, 50)) == ()  # 정규장 앞에는 보지 않는다.
    assert w.check(at(9, 6)) == ()  # 9:05부터 잰다.
    (stale,) = w.check(at(9, 7))
    assert stale.kind is WatchKind.FEED_STALE and stale.since is None
    assert w.check(at(9, 20)) == ()  # 끊긴 구간마다 한 번이다.
    w.observe_index("KOSPI", at(9, 21), D(2_500))
    resumed = w.check(at(9, 21))
    assert kinds(resumed) == [(WatchKind.FEED_RESUMED, "feed")]
    w.acknowledge(resumed)
    assert w.check(at(9, 22)) == ()
    (again,) = w.check(at(9, 23))
    assert again.kind is WatchKind.FEED_STALE and again.since == at(9, 21)
    assert "09:21:00" in again.text
    assert w.check(at(15, 45)) == ()  # 장 뒤에는 보지 않는다.
    # 확인한 뒤 다시 켜면 열린 구간을 또 알리지 않고, 다시 오면 알린다.
    w.acknowledge([stale, again])
    w.acknowledge([event.event_id for event in w.check(at(15, 46))])
    restarted = watcher(tmp_path, symbol_stale_after=timedelta(hours=3))
    assert restarted.check(at(10, 0)) == ()
    restarted.observe_index("KOSPI", at(10, 1), D(2_500))
    assert kinds(restarted.check(at(10, 1))) == [(WatchKind.FEED_RESUMED, "feed")]


@pytest.mark.parametrize("session_outage", [False, True], ids=["feed", "session"])
def test_only_a_fresh_in_order_frame_recovers_an_outage(tmp_path: Path, session_outage: bool) -> None:
    """지연·역순·다른 날짜의 관측은 끊김을 풀지 않는다. 급락 시각은 시세의 시각이다.

    @doc: knowledge/semantic/design/Data.md#154-중복-막기
    """
    start = at(10)
    clock = Moving(start)
    w = watcher(tmp_path, clock, symbol_stale_after=timedelta(hours=3))
    live, paper = KisEnvironment.LIVE, KisEnvironment.PAPER
    w.set_sessions([live, paper] if session_outage else [live])
    tick = IndexTick(
        index=KisIndexSeries.KOSPI,
        at=start,
        value=D(2_500),
        change=D(0),
        cumulative_volume=D(1),
        cumulative_amount=D(1),
    )
    threshold = w.rules.session_stale_after if session_outage else w.rules.feed_stale_after
    expected_stale = (WatchKind.SESSION_STALE, "LIVE") if session_outage else (WatchKind.FEED_STALE, "feed")
    expected_resumed = (
        (WatchKind.SESSION_RESUMED, "LIVE") if session_outage else (WatchKind.FEED_RESUMED, "feed")
    )

    def check() -> tuple[WatchEvent, ...]:
        events = w.check(clock.now)
        w.acknowledge(events)
        return events

    w.listen(live, tick)
    assert check() == ()
    clock.now = start + threshold
    if session_outage:
        w.listen(paper, replace(tick, at=clock.now))
    assert kinds(check()) == [expected_stale]

    delayed = start + timedelta(minutes=1)
    clock.now = delayed + threshold
    if session_outage:
        w.listen(paper, replace(tick, at=clock.now))
    w.listen(live, replace(tick, at=delayed, value=D(2_425)))
    (drop,) = check()
    assert (drop.kind, drop.at) == (WatchKind.INDEX_DAY_DROP, delayed)

    # 수신 시계가 뒤로 가도 이미 본 시세와 그보다 앞선 시세로는 복구하지 않는다.
    clock.now = delayed
    w.listen(live, replace(tick, at=delayed))
    w.listen(live, replace(tick, at=delayed - timedelta(seconds=1)))
    assert check() == ()

    clock.now = delayed + threshold + timedelta(minutes=1)
    if session_outage:
        w.listen(paper, replace(tick, at=clock.now))
    w.listen(live, replace(tick, at=clock.now - timedelta(days=1), value=D(1_000)))
    w.listen(live, replace(tick, at=clock.now + timedelta(days=1), value=D(1_000)))
    assert check() == ()
    assert w.other_day == 2

    w.listen(live, replace(tick, at=clock.now))
    assert kinds(check()) == [expected_resumed]
    assert check() == ()


def test_one_quiet_session_is_alerted_once_and_not_with_feed_stale(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = watcher(tmp_path, symbol_stale_after=timedelta(hours=5))
    live, paper = KisEnvironment.LIVE, KisEnvironment.PAPER
    w.set_sessions([live, paper])
    sent: list[WatchEvent] = []

    def run(start: datetime, end: datetime, *, live_on: bool) -> None:
        moment = start
        while moment < end:
            if live_on:
                w.listen(
                    live,
                    IndexTick(
                        index=KisIndexSeries.KOSPI,
                        at=moment,
                        value=D(2_500),
                        change=D(0),
                        cumulative_volume=D(1),
                        cumulative_amount=D(1),
                    ),
                )
            events = w.check(moment)
            w.acknowledge(events)
            sent.extend(events)
            moment += timedelta(seconds=30)

    run(at(9, 0), at(9, 15), live_on=True)
    assert sent == []  # 9:05부터 10분이 되기 전이다.
    run(at(9, 15), at(9, 26), live_on=True)
    assert kinds(tuple(sent)) == [(WatchKind.SESSION_STALE, "PAPER")]
    assert sent[0].at == at(9, 15) and sent[0].since is None
    assert "PAPER" in sent[0].text and "받지 못함" in sent[0].text
    w.listen(
        paper,
        Trade(
            symbol="000009",
            at=at(9, 26),
            price=D(100),
            change=D(0),
            volume=D(1),
            cumulative_volume=D(1),
            best_ask=D(101),
            best_bid=D(100),
            side="1",
        ),
    )
    run(at(9, 26), at(9, 30), live_on=True)
    assert kinds(tuple(sent[1:])) == [(WatchKind.SESSION_RESUMED, "PAPER")]
    # 둘 다 조용하면 FEED_STALE 하나만 내고 세션 끊김은 겹쳐 내지 않는다.
    run(at(9, 30), at(9, 50), live_on=False)
    assert kinds(tuple(sent[2:])) == [(WatchKind.FEED_STALE, "feed")]
    # 실전만 돌아오면 모의가 아직 조용한 것을 다시 알린다.
    run(at(9, 50), at(9, 51), live_on=True)
    assert kinds(tuple(sent[3:])) == [
        (WatchKind.FEED_RESUMED, "feed"),
        (WatchKind.SESSION_STALE, "PAPER"),
    ]
    assert sent[4].since == at(9, 26)


def test_single_session_is_left_to_feed_stale(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    w = watcher(tmp_path, symbol_stale_after=timedelta(hours=5))
    w.set_sessions([KisEnvironment.LIVE])
    w.check(at(9, 0))
    for minute in range(5, 40):
        w.observe_index("KOSPI", at(9, minute), D(2_500))
        assert w.check(at(9, minute)) == ()
    with pytest.raises(TypeError):
        w.set_sessions(["LIVE"])  # type: ignore[list-item]


def test_rejected_registrations_are_grouped_and_late_names_alerted_alone(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    rules = {"feed_stale_after": timedelta(hours=9), "symbol_stale_after": timedelta(hours=9)}
    w = watcher(tmp_path, **rules)
    live = KisEnvironment.LIVE
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI200", at(8, 30, 2))
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(8, 30, 1))
    w.observe_rejection(live, RealtimeChannel.TRADE, "000001", at(8, 30, 3))
    w.observe_rejection(live, RealtimeChannel.TRADE, "000777", at(8, 30, 3))  # 보유가 아님
    w.observe_rejection(live, RealtimeChannel.ORDER_BOOK, "000001", at(8, 30, 3))
    assert w.check(at(8, 59, 59)) == ()  # 정규장 앞에는 모아 둔다.
    events = w.check(at(9, 0))
    assert [(e.kind, e.key, e.symbols, e.since) for e in events] == [
        (WatchKind.SUBSCRIPTION_REJECTED, "index", ("KOSPI", "KOSPI200"), at(8, 30, 1)),
        (WatchKind.SUBSCRIPTION_REJECTED, "holdings", ("000001",), at(8, 30, 3)),
    ]
    assert "KOSPI, KOSPI200" in events[0].text and "보유 종목" in events[1].text
    # 이미 알린 이름의 거부는 다시 알리지 않는다.
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(10, 0))
    assert w.check(at(10, 0)) == ()
    # 확인하지 않고 다시 켜면 같은 사건(종목들 포함)을 다시 낸다.
    restarted = watcher(tmp_path, **rules)
    again = restarted.check(at(10, 1))
    assert [(e.event_id, e.symbols) for e in again] == [(e.event_id, e.symbols) for e in events]
    restarted.acknowledge(again)
    # 다시 켠 뒤 같은 이름이 또 거부되어도 알리지 않고, 뒤늦게 새로 거부된 이름만 담아 알린다.
    restarted.set_holdings(["000001", "000002"])
    restarted.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(10, 2))
    restarted.observe_rejection(live, RealtimeChannel.TRADE, "000001", at(10, 2))
    assert restarted.check(at(10, 2)) == ()
    restarted.observe_rejection(live, RealtimeChannel.TRADE, "000002", at(10, 3))
    (late,) = restarted.check(at(10, 3))
    assert (late.key, late.symbols, late.since) == ("holdings", ("000002",), at(10, 3))
    assert late.event_id.endswith("|subscription_rejected|holdings|2")
    with pytest.raises(TypeError):
        w.observe_rejection(live, "H0UPCNT0", "KOSPI", at(9))  # type: ignore[arg-type]


def index_tick(moment: datetime, index: KisIndexSeries = KisIndexSeries.KOSPI) -> IndexTick:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return IndexTick(
        index=index,
        at=moment,
        value=D(2_500),
        change=D(0),
        cumulative_volume=D(1),
        cumulative_amount=D(1),
    )


def trade_at(symbol: str, moment: datetime, price: str = "10000") -> Trade:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Trade(
        symbol=symbol,
        at=moment,
        price=D(price),
        change=None,
        volume=D(1),
        cumulative_volume=D(1),
        best_ask=D(price),
        best_bid=D(price),
        side="1",
    )


def drive(
    w: IntradayWatcher, start: datetime, end: datetime, feed: list[tuple[KisEnvironment, object]]
) -> list[WatchEvent]:
    """start부터 end까지 30초마다 feed의 사건을 그 시각으로 넣고 check한 사건을 모은다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    sent: list[WatchEvent] = []
    moment = start
    while moment < end:
        for environment, make in feed:
            w.listen(environment, make(moment))  # type: ignore[operator]
        events = w.check(moment)
        w.acknowledge(events)
        sent.extend(events)
        moment += timedelta(seconds=30)
    return sent


def test_earlier_day_events_do_not_reset_the_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    w = watcher(tmp_path, symbol_stale_after=timedelta(hours=9))
    live = KisEnvironment.LIVE
    w.set_sessions([live])
    yesterday = DAY - timedelta(days=1)
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(8, 30))
    w.listen(live, index_tick(at(8, 31)))
    # 앞선 날짜의 체결, 지수, 거래정지, 거부, check가 섞여도 그날의 상태는 그대로다.
    w.listen(live, trade_at("000001", at(15, 0, day=yesterday), "5000"))
    w.listen(live, index_tick(at(15, 0, day=yesterday)))
    w.observe_halt("000001", at(15, 0, day=yesterday), True)
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI200", at(15, 0, day=yesterday))
    assert w.check(at(15, 1, day=yesterday)) == ()
    events = w.check(at(9, 0))
    assert [(e.kind, e.key, e.symbols) for e in events] == [
        (WatchKind.SUBSCRIPTION_REJECTED, "index", ("KOSPI",)),
    ]
    w.acknowledge(events)
    # 급락 알림은 그대로 나고, 앞선 날짜가 섞인 뒤에도 같은 단계를 다시 내지 않는다.
    w.listen(live, trade_at("000001", at(9, 1), "9200"))
    assert kinds(w.check(at(9, 1))) == [(WatchKind.STOCK_DAY_DROP, "000001")]
    w.listen(live, trade_at("000001", at(9, 2, day=yesterday), "9000"))
    w.listen(live, trade_at("000001", at(9, 3), "9200"))
    assert w.check(at(9, 3)) == ()


def test_symbol_stale_is_not_repeated_for_a_rejected_holding(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때"""
    w = watcher(tmp_path)
    live = KisEnvironment.LIVE
    w.set_sessions([live], symbols={"000001": live})
    w.observe_rejection(live, RealtimeChannel.TRADE, "000001", at(8, 30))
    sent = drive(w, at(9, 0), at(9, 20), [(live, index_tick)])
    assert kinds(tuple(sent)) == [(WatchKind.SUBSCRIPTION_REJECTED, "holdings")]
    # 거부 뒤 체결이 다시 오면 그 체결부터 재어 조용함을 알린다.
    w.listen(live, trade_at("000001", at(9, 20)))
    later = drive(w, at(9, 20), at(9, 31), [(live, index_tick)])
    assert [(e.kind, e.key, e.since) for e in later] == [
        (WatchKind.SYMBOL_STALE, "000001", at(9, 20)),
    ]
    assert later[0].at == at(9, 30)


def test_symbol_stale_is_left_to_session_and_feed_alerts(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때"""
    w = watcher(tmp_path)
    live, paper = KisEnvironment.LIVE, KisEnvironment.PAPER
    w.set_holdings(["000001", "000002"], previous_closes={"000001": D(10_000)})
    w.set_sessions([live, paper], symbols={"000001": live, "000002": paper})

    def live_trade(moment: datetime) -> Trade:
        return trade_at("000001", moment)

    def paper_book(moment: datetime) -> OrderBook:
        return OrderBook(
            symbol="000009",
            at=moment,
            asks=tuple(OrderBookLevel(price=D(10), quantity=D(1)) for _ in range(10)),
            bids=tuple(OrderBookLevel(price=D(9), quantity=D(1)) for _ in range(10)),
            total_ask_quantity=D(10),
            total_bid_quantity=D(10),
            hour_class="0",
        )

    # 모의가 조용한 동안 그 세션의 보유 000002는 SESSION_STALE 하나로만 알린다.
    sent = drive(w, at(9, 0), at(9, 40), [(live, live_trade), (live, index_tick)])
    assert kinds(tuple(sent)) == [(WatchKind.SESSION_STALE, "PAPER")]
    # 모의가 다시 오고 그 뒤에도 000002의 체결만 없으면 다시 온 때부터 10분 뒤 알린다.
    feed = [(live, live_trade), (live, index_tick), (paper, paper_book)]
    back = drive(w, at(9, 40), at(9, 51), feed)
    assert [(e.kind, e.key, e.at) for e in back] == [
        (WatchKind.SESSION_RESUMED, "PAPER", at(9, 40)),
        (WatchKind.SYMBOL_STALE, "000002", at(9, 50)),
    ]
    # 모두 조용하면 FEED_STALE 하나뿐이고 보유마다 내지 않는다.
    quiet = drive(w, at(9, 51), at(10, 30), [])
    assert kinds(tuple(quiet)) == [(WatchKind.FEED_STALE, "feed")]


def test_day_comes_only_from_the_clock(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    clock = Moving(at(9, 0))
    w = watcher(tmp_path, clock, stock_fast_steps=(), feed_stale_after=timedelta(hours=9))
    live = KisEnvironment.LIVE
    w.set_sessions([live])
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(8, 59))
    # 09:10에 다음 날 날짜의 체결 하나가 섞여도 날은 넘어가지 않는다.
    clock.now = at(9, 10)
    w.listen(live, trade_at("000001", at(9, 10, day=DAY + timedelta(days=1)), "5000"))
    assert w.other_day == 1
    w.listen(live, trade_at("000001", at(9, 11), "9200"))  # 8% 떨어짐
    first = w.check(at(9, 11))
    assert kinds(first) == [
        (WatchKind.STOCK_DAY_DROP, "000001"),
        (WatchKind.SUBSCRIPTION_REJECTED, "index"),
    ]
    w.acknowledge(first)
    # 시계가 다음 날로 갔다가 돌아오면 그날의 감시가 이어진다(모아 둔 것과 알린 것).
    clock.now = at(9, 12, day=DAY + timedelta(days=1))
    assert w.check(clock.now) == ()
    clock.now = at(9, 13)
    w.observe_rejection(live, RealtimeChannel.INDEX, "KOSPI", at(9, 13))
    w.listen(live, trade_at("000001", at(9, 13), "9200"))
    assert w.check(at(9, 13)) == ()  # 같은 단계와 같은 거부 이름은 다시 내지 않는다.
    w.listen(live, trade_at("000001", at(9, 14), "8400"))
    assert [e.level for e in w.check(at(9, 14))] == [D("-0.15")]


def test_symbol_stale_when_its_session_is_sparse_but_alive(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때"""
    w = watcher(tmp_path)
    live, paper = KisEnvironment.LIVE, KisEnvironment.PAPER
    w.set_holdings(["000002"])
    w.set_sessions([live, paper], symbols={"000002": paper})
    # 모의의 사건이 2~9분마다만 오고 보유 000002의 체결은 없다.
    paper_at = {at(9, m) for m in (2, 9, 13, 20, 24, 33, 35, 44)}
    sent: list[WatchEvent] = []
    moment = at(9, 0)
    while moment < at(9, 50):
        w.listen(live, index_tick(moment))
        if moment in paper_at:
            w.listen(paper, trade_at("000009", moment))
        events = w.check(moment)
        w.acknowledge(events)
        sent.extend(events)
        moment += timedelta(seconds=30)
    assert [(e.kind, e.key, e.at) for e in sent] == [
        (WatchKind.SYMBOL_STALE, "000002", at(9, 15)),
    ]


def test_symbol_stale(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#155-자료가-끊겼을-때"""
    w = watcher(tmp_path, feed_stale_after=timedelta(hours=5))
    w.check(at(9, 0))
    w.observe_trade("000001", at(9, 10), D(10_000))
    assert w.check(at(9, 19)) == ()
    (event,) = w.check(at(9, 20))
    assert (event.kind, event.key, event.since) == (WatchKind.SYMBOL_STALE, "000001", at(9, 10))
    assert w.check(at(11, 0)) == ()


def test_listen_takes_realtime_events(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    w = watcher(tmp_path, feed_stale_after=timedelta(minutes=2))
    w.set_index_closes({"KOSPI200": D(400)})
    live = KisEnvironment.LIVE
    trade = Trade(
        symbol="000001",
        at=at(9, 10),
        price=D(9_000),
        change=D(-1_000),
        volume=D(1),
        cumulative_volume=D(10),
        best_ask=D(9_010),
        best_bid=D(9_000),
        side="5",
    )
    tick = IndexTick(
        index=KisIndexSeries.KOSPI200,
        at=at(9, 10),
        value=D(390),
        change=D(-10),
        cumulative_volume=D(1),
        cumulative_amount=D(1),
    )
    book = OrderBook(
        symbol="000009",
        at=at(9, 12),
        asks=tuple(OrderBookLevel(price=D(10), quantity=D(1)) for _ in range(10)),
        bids=tuple(OrderBookLevel(price=D(9), quantity=D(1)) for _ in range(10)),
        total_ask_quantity=D(10),
        total_bid_quantity=D(10),
        hour_class="0",
    )
    w.listen(live, trade)
    w.listen(live, tick)
    w.listen(live, book)
    assert kinds(w.check(at(9, 13))) == [
        (WatchKind.STOCK_DAY_DROP, "000001"),
        (WatchKind.INDEX_DAY_DROP, "KOSPI200"),
    ]
    assert w.check(at(9, 13, 59)) == ()  # 호가도 시세가 오는 표시다.


def test_previous_day_values_are_dropped_when_the_day_changes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    clock = Moving(at(8, 0))
    w = watcher(tmp_path, clock, stock_fast_steps=(), feed_stale_after=timedelta(hours=9))
    closes, limits = {"000001": D(10_000)}, {"000001": D(7_000)}
    w.set_holdings(["000001"], previous_closes=closes, limit_downs=limits)
    w.observe_trade("000001", at(9, 1), D(9_500))
    w.observe_index("KOSPI", at(9, 1), D(2_500))
    assert w.check(at(9, 1)) == ()
    nxt = DAY + timedelta(days=1)
    clock.now = at(9, 1, day=nxt)
    # 다음 날 그날 값을 받기 전에는 어제의 전날 종가·하한가·지수 종가로 판정하지 않는다.
    w.observe_trade("000001", at(9, 1, day=nxt), D(6_900))
    w.observe_index("KOSPI", at(9, 1, day=nxt), D(2_000))
    assert kinds(w.check(at(9, 1, day=nxt))) == [
        (WatchKind.NO_REFERENCE, "000001"),
        (WatchKind.NO_REFERENCE, "KOSPI"),
    ]
    # 그날 값을 받으면 다시 판정한다. 미리 받은 다음 날 값은 그날까지 쓰지 않는다.
    later = nxt + timedelta(days=1)
    w.set_holdings(["000001"], previous_closes={"000001": D(7_000)}, day=later)
    w.set_index_closes({"KOSPI": D(2_000)}, day=later)
    w.observe_trade("000001", at(9, 2, day=nxt), D(6_000))
    assert w.check(at(9, 2, day=nxt)) == ()
    clock.now = at(9, 1, day=later)
    w.observe_trade("000001", at(9, 1, day=later), D(6_500))
    w.observe_index("KOSPI", at(9, 1, day=later), D(1_950))
    assert kinds(w.check(at(9, 1, day=later))) == [
        (WatchKind.STOCK_DAY_DROP, "000001"),
        (WatchKind.INDEX_DAY_DROP, "KOSPI"),
    ]


def test_fast_window_high_with_many_trades(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    rules = {"stock_day_steps": (), "limit_down": False, "feed_stale_after": timedelta(hours=9)}
    w = watcher(tmp_path, stock_fast_steps=(D("-0.5"),), **rules)
    generator = random.Random(7)
    start = at(9, 0)
    prices: list[tuple[datetime, Decimal]] = []
    for n in range(50_000):
        moment = start + timedelta(milliseconds=200 * n)
        price = D(10_000 + generator.randint(-300, 300))
        prices.append((moment, price))
        w.observe_trade("000001", moment, price)
    stock = w._stocks["000001"]
    last = prices[-1][0]
    expected = max(p for t, p in prices if t >= last - timedelta(minutes=5))
    assert stock.highs[0][1] == expected
    assert len(stock.highs) < 200  # 줄어드는 차례만 남아 창의 체결 수(1,500)보다 훨씬 적다.
    w.observe_trade("000001", last + timedelta(seconds=1), expected / 2)
    events = w.check(last + timedelta(seconds=1))
    assert [(e.kind, e.reference) for e in events] == [(WatchKind.STOCK_FAST_DROP, expected)]


def test_previous_closes_from_stores(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#151-들어오는-것"""
    instrument = Instrument(market=KR, symbol="000001", asset_class=AssetClass.STOCK)
    for day, close in ((date(2026, 12, 22), "9000"), (date(2026, 12, 23), "9100")):
        bar = Bar(
            instrument=instrument,
            interval=BarInterval.DAY,
            start=datetime.combine(day, time(), KR.timezone),
            open=D(close),
            high=D(close),
            low=D(close),
            close=D(close),
            volume=D(1),
        )
        RawDailyBarStore(tmp_path).replace_day(KR, day, [bar], [], listed_shares={instrument: 1})
    assert previous_closes(tmp_path, ["000001", "000002"], DAY) == {"000001": D(9_100)}
    assert previous_closes(tmp_path, ["000001"], date(2026, 12, 23)) == {"000001": D(9_000)}
    assert previous_closes(tmp_path, [], DAY) == {}
    IndexCloseStore(tmp_path).update(KR, "KOSPI", {date(2026, 12, 23): D("2500.5")})
    assert previous_index_closes(tmp_path, DAY) == {"KOSPI": D("2500.5")}


def test_rules_are_checked(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#152-규칙과-처음-값"""
    assert WatchRules(stock_day_steps=(D("-0.15"), D("-0.07"))).stock_day_steps == (
        D("-0.07"),
        D("-0.15"),
    )
    with pytest.raises(ValueError):
        WatchRules(stock_day_steps=(D("0.07"),))
    with pytest.raises(TypeError):
        WatchRules(index_day_steps=(-0.02,))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        WatchRules(feed_stale_after=timedelta(0))
    with pytest.raises(ValueError):
        WatchRules(session_open=time(16), session_close=time(15))
    w = watcher(tmp_path)
    with pytest.raises(ValueError):
        w.observe_trade("000001", datetime(2026, 12, 24, 9), D(1))
    with pytest.raises(TypeError):
        w.observe_trade("000001", at(9), 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        w.set_holdings(["000001"], previous_closes={"000001": D(0)})


def test_unacknowledged_event_is_returned_again_while_alive(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    rules = {
        "stock_fast_steps": (),
        "feed_stale_after": timedelta(hours=9),
        "resend_after": timedelta(minutes=1),
    }
    w = watcher(tmp_path, **rules)
    w.observe_trade("000001", at(9, 1), D(9_200))
    (event,) = w.check(at(9, 1))
    assert w.check(at(9, 1, 59)) == ()
    assert w.check(at(9, 2)) == (event,)  # 1분이 지나 같은 번호로 다시 낸다.
    assert w.check(at(9, 2, 30)) == ()
    assert w.check(at(9, 3)) == (event,)
    w.acknowledge([event])
    assert w.check(at(9, 10)) == ()  # 확인하면 멈춘다.


def test_unacknowledged_event_survives_the_day_change(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    rules = {
        "stock_fast_steps": (),
        "feed_stale_after": timedelta(hours=9),
        "resend_after": timedelta(minutes=1),
    }
    w = watcher(tmp_path, **rules)
    w.observe_trade("000001", at(15, 20), D(9_200))
    (event,) = w.check(at(15, 20))
    nxt = DAY + timedelta(days=1)
    assert w.check(at(8, 0, day=nxt)) == (event,)
    w.acknowledge([event.event_id])
    assert w.check(at(8, 5, day=nxt)) == ()
    assert IntradayAlertLog(tmp_path).unsent(KR, DAY) == ()


def test_trade_halted_flag(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#156-거래정지와-지수를-아는-방법"""
    w = watcher(tmp_path, feed_stale_after=timedelta(hours=9), stock_fast_steps=())

    def trade(minute: int, halted: bool | None) -> Trade:
        return Trade(
            symbol="000001",
            at=at(9, minute),
            price=D(10_000),
            change=D(0),
            volume=D(1),
            cumulative_volume=D(1),
            best_ask=D(10_010),
            best_bid=D(10_000),
            side="1",
            halted=halted,
        )

    w.listen(KisEnvironment.LIVE, trade(1, None))
    w.listen(KisEnvironment.LIVE, trade(2, False))
    assert w.check(at(9, 2)) == ()  # 모름(None)은 알리지 않는다.
    w.listen(KisEnvironment.LIVE, trade(3, True))
    w.listen(KisEnvironment.LIVE, trade(4, True))
    assert kinds(w.check(at(9, 4))) == [(WatchKind.HALTED, "000001")]
