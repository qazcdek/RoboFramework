"""1분봉 수집기 테스트. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#5-1분봉-수집기
"""

import contextlib
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector import (
    CollectionStopped,
    MinuteBarCollector,
    MissingDay,
    SessionNotSettledError,
    is_session_settled,
)
from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    InstrumentInfo,
    Market,
)
from roboframework.marketdata import FailureKind, MarketDataError, MarketDataSource
from roboframework.storage import (
    CollectionLog,
    CollectionStatus,
    MinuteBarStore,
    StopLog,
    StopRecord,
)

KST = Market.KR.timezone
FRIDAY = date(2026, 12, 11)
SATURDAY = date(2026, 12, 12)
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
TUESDAY_EVENING = datetime(2026, 12, 15, 20, 30, tzinfo=KST)


def stock(symbol: str) -> Instrument:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


REF, A, B, C = stock("005930"), stock("000001"), stock("000002"), stock("000003")
D, E = stock("000004"), stock("000005")


def failure(kind: FailureKind, code: str | None = None) -> MarketDataError:
    """글에 키가 든 공급원 예외.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return MarketDataError("appkey=SECRET", kind=kind, code=code)


def make_bar(instrument: Instrument, interval: BarInterval, start: datetime, price: str) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    value = Decimal(price)
    return Bar(
        instrument=instrument,
        interval=interval,
        start=start,
        open=value,
        high=value,
        low=value,
        close=value,
        volume=Decimal(1),
    )


class FakeSource(MarketDataSource):
    """거래일마다 종목당 1분봉 하나를 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    markets = frozenset({Market.KR})
    intervals = frozenset({BarInterval.MINUTE_1, BarInterval.DAY})

    def __init__(self) -> None:
        self.trading_days = [FRIDAY, MONDAY, TUESDAY]
        self.no_trades: set[tuple[str, date]] = set()
        self.expired: set[date] = set()
        self.errors: dict[tuple[str, date], BaseException] = {}
        self.prices: dict[str, str] = {}
        self.minute_calls: list[tuple[str, date]] = []

    def _list_instruments(self, market: Market) -> Iterable[InstrumentInfo]:
        raise NotImplementedError

    def _get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        raise NotImplementedError

    def _get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> Iterable[Bar]:
        if interval is BarInterval.DAY:
            starts = [datetime.combine(day, time(), KST) for day in self.trading_days]
            return [make_bar(instrument, interval, s, "100") for s in starts if start <= s < end]
        day = start.astimezone(KST).date()
        key = (instrument.symbol, day)
        self.minute_calls.append(key)
        if key in self.errors:
            raise self.errors[key]
        if day not in self.trading_days or day in self.expired or key in self.no_trades:
            return []
        price = self.prices.get(instrument.symbol, "100")
        return [make_bar(instrument, interval, datetime.combine(day, time(9), KST), price)]


class Setup:
    """수집기와 그 주변.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.source = FakeSource()
        self.bars = MinuteBarStore(root)
        self.log = CollectionLog(root)
        self.now = TUESDAY_EVENING
        self.stops = StopLog(root)
        self.waits: list[float] = []
        self.notified: list[StopRecord] = []
        self.collector = self.build()

    def build(self, **options: object) -> MinuteBarCollector:
        arguments = {
            "source": self.source,
            "bars": self.bars,
            "log": self.log,
            "stops": self.stops,
            "sleep": self.waits.append,
            "on_stop": self.notified.append,
            "calendar_instruments": [REF],
            "clock": lambda: self.now,
            **options,
        }
        return MinuteBarCollector(**arguments)

    def statuses(self, day: date) -> dict[str, CollectionStatus]:
        return {symbol: record.status for symbol, record in self.log.read(Market.KR, day).items()}


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """임시 데이터 폴더에 쓰는 수집기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return Setup(tmp_path)


def test_session_settles_after_the_after_market() -> None:
    """@doc: knowledge/semantic/design/Data.md#51-장이-끝난-날"""
    assert is_session_settled(TUESDAY, datetime(2026, 12, 15, 11, 30, tzinfo=UTC))
    assert not is_session_settled(TUESDAY, datetime(2026, 12, 15, 11, 29, tzinfo=UTC))
    assert not is_session_settled(TUESDAY, datetime(2026, 12, 14, 23, 0, tzinfo=KST))
    with pytest.raises(ValueError):
        is_session_settled(TUESDAY, datetime(2026, 12, 15, 21, 0))


def test_collect_day_stores_bars_and_records(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert (result.received, result.empty, result.failed) == ((A, B), (), ())
    assert set(setup.bars.read_day(Market.KR, TUESDAY)) == {A, B}
    record = setup.log.read(Market.KR, TUESDAY)["000001"]
    assert (record.status, record.bar_count) == (CollectionStatus.RECEIVED, 1)


def test_collect_day_skips_finished_instruments(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.collector.collect_day([A], TUESDAY)
    setup.source.minute_calls.clear()
    assert setup.collector.collect_day([A, B], TUESDAY).received == (B,)
    assert setup.source.minute_calls == [("000002", TUESDAY)]
    assert set(setup.bars.read_day(Market.KR, TUESDAY)) == {A, B}


def test_failure_does_not_stop_others_and_is_retried(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.errors[("000001", TUESDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert (result.received, result.failed) == ((B,), (A,))
    assert setup.log.read(Market.KR, TUESDAY)["000001"].error == "INSTRUMENT E1"
    missing = setup.collector.find_missing([A, B], TUESDAY, TUESDAY)
    assert missing == (MissingDay(day=TUESDAY, instruments=(A,)),)

    setup.source.errors.clear()
    assert setup.collector.collect_day([A, B], TUESDAY).received == (A,)
    assert setup.collector.find_missing([A, B], TUESDAY, TUESDAY) == ()


def test_unstorable_bars_fail_only_that_instrument(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.prices["000001"] = "1.00001"
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert (result.received, result.failed) == ((B,), (A,))


def test_no_trades_is_empty_and_not_retried(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.no_trades.add(("000001", TUESDAY))
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert (result.received, result.empty, result.failed) == ((B,), (A,), ())
    assert setup.statuses(TUESDAY)["000001"] is CollectionStatus.EMPTY
    assert setup.collector.find_missing([A, B], TUESDAY, TUESDAY) == ()


@pytest.mark.parametrize("day", [SATURDAY, FRIDAY])
def test_day_the_source_cannot_give_is_not_recorded_as_empty(setup: Setup, day: date) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.expired.add(FRIDAY)
    result = setup.collector.collect_day([A, B], day)
    assert result.unavailable
    assert (result.received, result.empty, result.failed) == ((), (), ())
    assert setup.log.read(Market.KR, day) == {}
    assert setup.source.minute_calls == [("000001", day), ("005930", day)]


def test_failed_instrument_stays_failed_after_the_day_expires(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.errors[("000001", TUESDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    setup.collector.collect_day([A, B], TUESDAY)
    before = setup.log.read(Market.KR, TUESDAY)

    setup.source.errors.clear()
    setup.source.expired.add(TUESDAY)
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert result.unavailable
    assert (result.received, result.empty, result.failed) == ((), (), ())
    assert setup.log.read(Market.KR, TUESDAY) == before
    assert before["000001"].status is CollectionStatus.FAILED


def test_interrupted_day_is_not_finished_as_empty_after_it_expires(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    collector = setup.build(flush_every=1)
    setup.source.errors[("000002", TUESDAY)] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        collector.collect_days([A, B, C], TUESDAY, TUESDAY)

    setup.source.errors.clear()
    setup.source.expired.add(TUESDAY)
    (result,) = collector.collect_days([A, B, C], TUESDAY, TUESDAY)
    assert result.unavailable
    assert setup.statuses(TUESDAY) == {"000001": CollectionStatus.RECEIVED}
    assert set(setup.bars.read_day(Market.KR, TUESDAY)) == {A}


def test_no_trades_is_confirmed_once_when_resuming_a_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.collector.collect_day([A], TUESDAY)
    setup.source.no_trades |= {("000002", TUESDAY), ("000003", TUESDAY)}
    setup.source.minute_calls.clear()
    assert setup.collector.collect_day([A, B, C], TUESDAY).empty == (B, C)
    assert [symbol for symbol, _ in setup.source.minute_calls] == ["000002", "005930", "000003"]


def test_failed_check_of_an_empty_result_is_a_failure(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.no_trades.add(("000001", TUESDAY))
    setup.source.errors[("005930", TUESDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    result = setup.collector.collect_day([A, B], TUESDAY)
    assert (result.received, result.empty, result.failed) == ((B,), (), (A,))


@pytest.mark.parametrize("clock_time", [time(18), time(19, 59), time(20), time(20, 29)])
def test_unsettled_day_is_neither_collected_nor_recorded(setup: Setup, clock_time: time) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.now = datetime.combine(TUESDAY, clock_time, KST)
    with pytest.raises(SessionNotSettledError):
        setup.collector.collect_day([A], TUESDAY)
    results = setup.collector.collect_days([A], MONDAY, TUESDAY)
    assert [result.day for result in results] == [MONDAY]
    assert setup.log.read(Market.KR, TUESDAY) == {}
    assert setup.collector.find_missing([A], TUESDAY, TUESDAY) == ()


def test_find_missing_lists_trading_days_from_the_oldest(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#53-빠진-날-찾기"""
    setup.collector.collect_day([A], MONDAY)
    assert setup.collector.find_missing([A, B], FRIDAY, TUESDAY) == (
        MissingDay(day=FRIDAY, instruments=(A, B)),
        MissingDay(day=MONDAY, instruments=(B,)),
        MissingDay(day=TUESDAY, instruments=(A, B)),
    )
    with pytest.raises(ValueError):
        setup.collector.find_missing([A], TUESDAY, MONDAY)


def test_deleted_file_is_collected_again(setup: Setup, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#53-빠진-날-찾기"""
    setup.collector.collect_day([A, B], TUESDAY)
    (tmp_path / "marketdata/minute/KR/2026/2026-12-15.parquet").unlink()
    # 일부만 다시 저장된 뒤에도 나머지를 끝난 것으로 보지 않는다.
    setup.collector.collect_day([A], TUESDAY)
    assert setup.collector.find_missing([A, B], TUESDAY, TUESDAY) == (
        MissingDay(day=TUESDAY, instruments=(B,)),
    )


def test_collect_days_resumes_after_an_interruption(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#55-여러-날-받기"""
    collector = setup.build(flush_every=1)
    setup.source.errors[("000002", MONDAY)] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        collector.collect_days([A, B, C], FRIDAY, TUESDAY)
    assert setup.statuses(MONDAY) == {"000001": CollectionStatus.RECEIVED}

    setup.source.errors.clear()
    setup.source.minute_calls.clear()
    results = collector.collect_days([A, B, C], FRIDAY, TUESDAY)
    assert [(result.day, result.received) for result in results] == [
        (MONDAY, (B, C)),
        (TUESDAY, (A, B, C)),
    ]
    assert len(setup.source.minute_calls) == 5
    for day in (FRIDAY, MONDAY, TUESDAY):
        assert set(setup.bars.read_day(Market.KR, day)) == {A, B, C}


def test_interruption_between_bars_and_log_leaves_no_duplicates(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    with monkeypatch.context() as patch:
        patch.setattr(setup.log, "update", lambda *_: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(CollectionStopped) as caught:
            setup.collector.collect_day([A], TUESDAY)
    assert caught.value.record.kind == "STORAGE"
    assert setup.log.read(Market.KR, TUESDAY) == {}
    assert setup.collector.collect_day([A], TUESDAY).received == (A,)
    assert len(setup.bars.read_day(Market.KR, TUESDAY)[A]) == 1


def test_calendar_failure_is_retried_and_stops(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#53-빠진-날-찾기"""

    def fail(*_: object) -> Iterable[Bar]:
        raise failure(FailureKind.TRANSIENT)

    with monkeypatch.context() as patch:
        patch.setattr(setup.source, "_get_bars", fail)
        with pytest.raises(CollectionStopped) as caught:
            setup.collector.collect_days([A], MONDAY, TUESDAY)
    assert (caught.value.record.kind, caught.value.record.symbol) == ("TRANSIENT", "005930")
    assert setup.waits == [5, 30]
    setup.collector.collect_days([A], MONDAY, TUESDAY)
    assert not setup.stops.read(Market.KR, "minute_bars").is_open


def test_stop_keeps_what_was_received_and_resumes_there(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    setup.source.errors[("000002", TUESDAY)] = failure(FailureKind.AUTH, "EGW00103")
    with pytest.raises(CollectionStopped):
        setup.collector.collect_day([A, B, C], TUESDAY)
    assert set(setup.bars.read_day(Market.KR, TUESDAY)) == {A}
    assert setup.statuses(TUESDAY) == {"000001": CollectionStatus.RECEIVED}
    (stop,) = setup.notified
    assert (stop.collector, stop.code, stop.day, stop.symbol) == (
        "minute_bars",
        "EGW00103",
        TUESDAY,
        "000002",
    )

    setup.source.errors.clear()
    setup.source.minute_calls.clear()
    assert setup.collector.collect_day([A, B, C], TUESDAY).received == (B, C)
    assert setup.source.minute_calls == [("000002", TUESDAY), ("000003", TUESDAY)]
    assert not setup.stops.read(Market.KR, "minute_bars").is_open


def test_three_instruments_failing_alike_stop_the_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#54-하루-받기"""
    for symbol in ("000001", "000002", "000003"):
        setup.source.errors[(symbol, TUESDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    with pytest.raises(CollectionStopped):
        setup.collector.collect_day([A, B, C, D], TUESDAY)
    # 사이에 성공한 종목이 있으면 이어진 실패가 아니다.
    result = setup.collector.collect_day([D], TUESDAY)
    assert result.received == (D,)
    assert setup.collector.collect_day([A, B], TUESDAY).failed == (A, B)
    assert setup.waits == []


def test_failed_instruments_wait_until_other_days_are_collected(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#55-여러-날-받기"""
    for instrument in (A, B, C):
        setup.source.errors[(instrument.symbol, MONDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    with pytest.raises(CollectionStopped):
        setup.collector.collect_days([A, B, C], MONDAY, TUESDAY)
    assert set(setup.statuses(MONDAY).values()) == {CollectionStatus.FAILED}
    assert setup.statuses(TUESDAY) == {}
    with pytest.raises(CollectionStopped):
        setup.collector.collect_days([A, B, C], MONDAY, TUESDAY)
    assert set(setup.statuses(TUESDAY)) == {"000001", "000002", "000003"}


@pytest.mark.parametrize(
    "kind", [FailureKind.INSTRUMENT, FailureKind.UNKNOWN, FailureKind.MALFORMED]
)
def test_always_failing_instruments_do_not_block_other_failures(
    setup: Setup, kind: FailureKind
) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    for instrument in (A, B, C):
        setup.source.errors[(instrument.symbol, MONDAY)] = failure(kind, "E1")
    setup.source.errors[(D.symbol, TUESDAY)] = failure(FailureKind.INSTRUMENT, "E2")

    def run(times: int) -> None:
        for _ in range(times):
            setup.now += timedelta(minutes=10)
            with contextlib.suppress(CollectionStopped):
                setup.build().collect_days([A, B, C, D], MONDAY, TUESDAY)

    # 한 번에 멈추는 종류는 실행마다 하나씩만 앞으로 간다.
    run(6)
    assert setup.statuses(TUESDAY) == {
        "000001": CollectionStatus.RECEIVED,
        "000002": CollectionStatus.RECEIVED,
        "000003": CollectionStatus.RECEIVED,
        "000004": CollectionStatus.FAILED,
    }
    del setup.source.errors[(D.symbol, TUESDAY)]
    run(4)
    assert setup.statuses(TUESDAY)["000004"] is CollectionStatus.RECEIVED
    setup.source.minute_calls.clear()
    run(3)
    assert set(setup.source.minute_calls) == {(item.symbol, MONDAY) for item in (A, B, C)}


def run_daily(setup: Setup, days: list[date], lookback: int, learned: int) -> None:
    """거래일마다 저녁에 한 번씩, 최근 lookback일을 받는다. 멈춰도 다음 날 다시 한다.

    늘 실패하는 종목이 모두 적히는 learned번 뒤부터는 건강한 종목을 그날 받아야 한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    for day in days:
        setup.now = datetime.combine(day, time(21), KST)
        if day == days[4]:
            setup.source.errors.pop((D.symbol, days[1]), None)
        with contextlib.suppress(CollectionStopped):
            setup.build().collect_days([A, B, C, D, E], day - timedelta(days=lookback), day)
        if day >= days[learned]:
            assert setup.statuses(day)[E.symbol] is CollectionStatus.RECEIVED


@pytest.mark.parametrize(
    "kind", [FailureKind.INSTRUMENT, FailureKind.UNKNOWN, FailureKind.MALFORMED]
)
def test_daily_runs_reach_old_failures_past_always_failing_ones(
    setup: Setup, kind: FailureKind
) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    days = [MONDAY + timedelta(days=offset) for offset in range(21)]
    days = [day for day in days if day.weekday() < 5]
    assert len(days) == 15
    setup.source.trading_days = days
    for day in days:
        for instrument in (A, B, C):
            setup.source.errors[(instrument.symbol, day)] = failure(kind, "E1")
    setup.source.errors[(D.symbol, days[1])] = failure(FailureKind.INSTRUMENT, "E2")
    learned = 1 if kind is FailureKind.INSTRUMENT else 3
    run_daily(setup, days, lookback=30, learned=learned)
    assert setup.statuses(days[1])[D.symbol] is CollectionStatus.RECEIVED
    assert all(setup.statuses(day)[E.symbol] is CollectionStatus.RECEIVED for day in days)
    # 늘 실패하는 종목도 새 날까지 계속 차례가 온다.
    for instrument in (A, B, C):
        asked = {day for symbol, day in setup.source.minute_calls if symbol == instrument.symbol}
        assert len(asked) > 1


def test_healthy_instruments_come_first_even_when_only_today_is_asked(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    days = [MONDAY + timedelta(days=offset) for offset in range(5)]
    setup.source.trading_days = days
    for day in days:
        for instrument in (A, B, C):
            setup.source.errors[(instrument.symbol, day)] = failure(FailureKind.INSTRUMENT, "E1")
    run_daily(setup, days, lookback=0, learned=1)


def test_recovered_instrument_is_healthy_again(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    setup.source.errors[(A.symbol, FRIDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    setup.now = datetime.combine(FRIDAY, time(21), KST)
    setup.collector.collect_days([A, B], FRIDAY, FRIDAY)
    setup.now = datetime.combine(MONDAY, time(21), KST)
    setup.collector.collect_day([A, B], MONDAY)
    setup.now = datetime.combine(TUESDAY, time(21), KST)
    setup.source.minute_calls.clear()
    setup.collector.collect_days([A, B], FRIDAY, TUESDAY)
    assert setup.source.minute_calls == [
        (A.symbol, TUESDAY),
        (B.symbol, TUESDAY),
        (A.symbol, FRIDAY),
    ]


def test_source_message_is_not_written_anywhere(
    setup: Setup, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    caplog.set_level("DEBUG")
    setup.source.errors[("000001", TUESDAY)] = failure(FailureKind.INSTRUMENT, "E1")
    setup.source.errors[("000002", TUESDAY)] = failure(FailureKind.MALFORMED)
    with pytest.raises(CollectionStopped):
        setup.collector.collect_day([A, B], TUESDAY)
    written = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
    assert len(written) == 2
    assert not any(b"SECRET" in content for content in written)
    assert "SECRET" not in caplog.text


def test_wrong_arguments_are_rejected(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#52-만들기"""
    for options in ({"calendar_instruments": []}, {"flush_every": 0}):
        with pytest.raises(ValueError):
            setup.build(**options)
    setup.source.intervals = frozenset({BarInterval.DAY})
    with pytest.raises(ValueError, match="1m"):
        setup.build()
    foreign = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    for instruments in ([A, A], [foreign]):
        with pytest.raises(ValueError):
            setup.collector.collect_day(instruments, TUESDAY)
