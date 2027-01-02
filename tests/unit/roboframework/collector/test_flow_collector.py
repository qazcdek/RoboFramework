"""시세 밖의 자료 넷의 채우기, 날마다의 수집, 명령 시험. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#19-시세-밖의-자료-넷
"""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import pytest

from roboframework.collector.flows import (
    DAILY_SINCE_FAILURE_SHARE,
    FLOW_ORDER,
    FLOW_SETTING,
    FLOW_WINDOW_DAYS,
    RECHECK_DAYS,
    FlowCollector,
    FlowWindow,
    flow_datasets_setting,
    flow_gaps,
    flow_row,
    flow_targets,
    main,
    run_daily_flows,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis_flows import (
    KisCreditBalance,
    KisCreditSide,
    KisInvestor,
    KisInvestorFlow,
    KisInvestorTrades,
    KisLoanTrade,
    KisShortSale,
)
from roboframework.storage import RawDailyBarStore
from roboframework.storage.flows import FlowDataset, FlowProgressLog, FlowStore

KR = Market.KR
FIRST = date(2019, 1, 1)
LISTED, DELISTED, NEW = "005930", "000020", "373220"
LAST_DAY = date(2020, 2, 28)
GONE_DAY = date(2020, 1, 6)
NEW_DAY = date(2020, 2, 24)
NIGHT = datetime(2020, 2, 29, 0, 30, tzinfo=KR.timezone)
SETTLED = LAST_DAY - timedelta(days=RECHECK_DAYS)


def _stock(symbol: str) -> Instrument:
    return Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)


def _bar(symbol: str, day: date) -> Bar:
    return Bar(
        instrument=_stock(symbol),
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), KR.timezone),
        open=Decimal(100),
        high=Decimal(110),
        low=Decimal(90),
        close=Decimal(100),
        volume=Decimal(10),
    )


def _weekdays(first: date, last: date) -> list[date]:
    return [
        first + timedelta(days=n)
        for n in range((last - first).days + 1)
        if (first + timedelta(days=n)).weekday() < 5
    ]


def _make_raw(root: Path) -> None:
    """005930은 내내, 000020은 2020-01-06에 끝남, 373220은 2020-02-24에 새로 상장."""
    store = RawDailyBarStore(root)
    for day in _weekdays(date(2020, 1, 2), LAST_DAY):
        symbols = [LISTED]
        if day <= GONE_DAY:
            symbols.append(DELISTED)
        if day >= NEW_DAY:
            symbols.append(NEW)
        store.replace_day(
            KR,
            day,
            [_bar(symbol, day) for symbol in symbols],
            listed_shares={_stock(symbol): 1_000 for symbol in symbols},
        )


def _quantity(symbol: str, day: date, version: int) -> int:
    return int(symbol) % 1000 + day.toordinal() % 97 + version * 1_000_000


class _Source:
    """날마다 줄을 주는 가짜 공급원. honest가 거짓이면 마지막 거래일 뒤의 가짜 줄도 준다."""

    def __init__(self, *, honest: bool = True) -> None:
        self.calls: list[tuple[str, str, date, date, date | None]] = []
        self.honest = honest
        self.version = 0
        self.late_from: date | None = None
        self.skip: set[date] = set()
        self.fail: Callable[[str, str], MarketDataError | Exception | None] = lambda *_: None

    def _days(self, symbol: str, start: date, end: date, last: date | None) -> list[date]:
        days = _weekdays(start, min(end, date(2020, 3, 31)))
        if self.late_from is not None:
            days = [day for day in days if day < self.late_from]
        days = [day for day in days if day not in self.skip]
        if self.honest and last is not None:
            days = [day for day in days if day <= last]
        return days

    def _ask(self, name: str, instrument: Instrument, start: date, end: date, last: date | None):
        self.calls.append((name, instrument.symbol, start, end, last))
        error = self.fail(name, instrument.symbol)
        if error is not None:
            raise error
        return self._days(instrument.symbol, start, end, last)

    def get_investor_trades(self, instrument, start, end, *, last_trading_day):  # type: ignore[no-untyped-def]
        days = self._ask("investor", instrument, start, end, last_trading_day)
        flow = KisInvestorFlow(
            buy_qty=1, sell_qty=2, net_qty=-1, buy_value_mil=0, sell_value_mil=None, net_value_mil=0
        )
        return tuple(
            KisInvestorTrades(
                symbol=instrument.symbol,
                date=day,
                groups=MappingProxyType(dict.fromkeys(KisInvestor, flow)),
            )
            for day in days
        )

    def get_short_sales(self, instrument, start, end, *, last_trading_day):  # type: ignore[no-untyped-def]
        days = self._ask("short", instrument, start, end, last_trading_day)
        return tuple(
            KisShortSale(
                symbol=instrument.symbol,
                date=day,
                quantity=_quantity(instrument.symbol, day, self.version),
                value_krw=None,
            )
            for day in days
        )

    def get_credit_balances(self, instrument, start, end, *, last_trading_day):  # type: ignore[no-untyped-def]
        days = self._ask("credit", instrument, start, end, last_trading_day)
        side = KisCreditSide(
            new_qty=self.version,
            repaid_qty=0,
            balance_qty=10,
            new_amount_10k=1,
            repaid_amount_10k=0,
            balance_amount_10k=5,
            balance_rate_percent=Decimal("0.12"),
        )
        return tuple(
            KisCreditBalance(
                symbol=instrument.symbol,
                deal_date=day,
                settle_date=day + timedelta(days=2),
                loan=side,
                lending=side,
            )
            for day in days
        )

    def get_loan_trades(self, instrument, start, end, *, last_trading_day):  # type: ignore[no-untyped-def]
        days = self._ask("loan", instrument, start, end, last_trading_day)
        return tuple(
            KisLoanTrade(
                symbol=instrument.symbol,
                date=day,
                new_qty=1,
                repaid_qty=0,
                balance_qty=3,
                balance_value_mil=4,
            )
            for day in days
        )


class _Clock:
    def __init__(self, start: datetime, step: timedelta = timedelta(0)) -> None:
        self.now = start
        self.step = step

    def __call__(self) -> datetime:
        moment = self.now
        self.now += self.step
        return moment


def _collector(root: Path, clock: Callable[[], datetime], **kwargs: object) -> FlowCollector:
    return FlowCollector(data_dir=root, clock=clock, sleep=lambda _: None, **kwargs)  # type: ignore[arg-type]


def test_targets_know_the_last_trading_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    targets, latest, partial = flow_targets(tmp_path, KR, FIRST)
    assert latest == LAST_DAY
    assert partial
    found = {item.instrument.symbol: (item.first_day, item.last_trading_day) for item in targets}
    assert found == {
        DELISTED: (FIRST, GONE_DAY),
        LISTED: (FIRST, None),
        NEW: (NEW_DAY, None),
    }


def test_backfill_stores_every_day_once_and_by_windows(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    source = _Source()
    collector = _collector(tmp_path, _Clock(NIGHT))
    first = date(2017, 6, 1)
    result = collector.backfill(source, FlowDataset.SHORT_SALE, first_day=first)
    assert result.finished and not result.failed
    asked = [(symbol, start, end) for _, symbol, start, end, _ in source.calls]
    first_end = first + timedelta(days=FLOW_WINDOW_DAYS - 1)
    assert (LISTED, first, first_end) in asked
    assert (LISTED, first_end + timedelta(days=1), LAST_DAY) in asked
    assert (NEW, NEW_DAY, LAST_DAY) in asked
    table = FlowStore(tmp_path).read_table(KR, FlowDataset.SHORT_SALE, symbols=[LISTED])
    assert table.column("day").to_pylist() == _weekdays(first, LAST_DAY)
    progress = FlowProgressLog(tmp_path).read(KR, FlowDataset.SHORT_SALE)
    coverage = progress.coverage(LISTED)
    # 마지막 RECHECK_DAYS는 받았다고 적지 않는다. 오래전에 끝난 폐지 종목은 끝까지 적는다.
    assert coverage is not None and coverage.ranges == ((first, SETTLED),)
    assert progress.coverage(NEW) is None
    # 다시 돌리면 받은 기간은 묻지 않고 마지막 며칠만 다시 묻는다.
    source.calls.clear()
    again = collector.backfill(source, FlowDataset.SHORT_SALE, first_day=first)
    asked = [(symbol, start, end) for _, symbol, start, end, _ in source.calls]
    assert sorted(asked) == [
        (LISTED, SETTLED + timedelta(days=1), LAST_DAY),
        (NEW, NEW_DAY, LAST_DAY),
    ]
    assert again.windows == 2 and again.added == 0


def test_late_rows_of_the_last_days_are_asked_again(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#195-없음과-0"""
    _make_raw(tmp_path)
    source = _Source()
    source.late_from = LAST_DAY - timedelta(days=3)
    collector = _collector(tmp_path, _Clock(NIGHT))
    collector.backfill(source, FlowDataset.SHORT_SALE, first_day=FIRST)
    store = FlowStore(tmp_path)
    days = store.read_table(KR, FlowDataset.SHORT_SALE, symbols=[LISTED]).column("day")
    assert max(days.to_pylist()) < source.late_from
    # 늦게 온 줄은 다음 채우기나 하루 갱신에서 받는다.
    source.late_from = None
    collector.backfill(source, FlowDataset.SHORT_SALE, first_day=FIRST)
    days = store.read_table(KR, FlowDataset.SHORT_SALE, symbols=[LISTED]).column("day")
    assert max(days.to_pylist()) == LAST_DAY
    source.late_from = LAST_DAY
    collector.update(source, [FlowDataset.CREDIT])
    source.late_from = None
    collector.update(source, [FlowDataset.CREDIT])
    days = store.read_table(KR, FlowDataset.CREDIT, symbols=[LISTED]).column("day")
    assert max(days.to_pylist()) == LAST_DAY
    coverage = FlowProgressLog(tmp_path).read(KR, FlowDataset.CREDIT).coverage(LISTED)
    assert coverage is not None and coverage.ranges[-1][1] == SETTLED


def test_rows_after_the_last_trading_day_are_not_stored(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#195-없음과-0"""
    _make_raw(tmp_path)
    source = _Source(honest=False)
    result = _collector(tmp_path, _Clock(NIGHT)).backfill(
        source, FlowDataset.INVESTOR, first_day=date(2020, 1, 1)
    )
    assert {last for _, symbol, _, _, last in source.calls if symbol == DELISTED} == {GONE_DAY}
    assert {last for _, symbol, _, _, last in source.calls if symbol == LISTED} == {None}
    table = FlowStore(tmp_path).read_table(KR, FlowDataset.INVESTOR, symbols=[DELISTED])
    assert max(table.column("day").to_pylist()) == GONE_DAY
    assert result.dropped == 0  # 묻는 끝이 마지막 거래일이라 그 뒤의 줄은 오지 않는다.
    assert table.column("foreign_sell_value_mil").null_count == table.num_rows
    assert set(table.column("foreign_net_qty").to_pylist()) == {-1}


def test_outside_the_window_nothing_is_asked(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    source = _Source()
    noon = datetime(2020, 1, 13, 12, tzinfo=KR.timezone)  # 월요일 낮
    result = _collector(tmp_path, _Clock(noon)).backfill(
        source, FlowDataset.SHORT_SALE, window=FlowWindow(), first_day=FIRST
    )
    assert not result.finished
    assert source.calls == []
    holiday = FlowWindow(holidays=frozenset({noon.date()}))
    # 휴장일(평일)에도 그날의 수집(11:50~15:00, 20:20~23:00)은 비켜 간다.
    assert holiday.allows(noon.replace(hour=10))
    assert not holiday.allows(noon)
    assert not holiday.allows(noon.replace(hour=21))
    assert holiday.allows(noon.replace(hour=16))
    saturday = datetime(2020, 1, 11, 10, tzinfo=KR.timezone)
    assert FlowWindow().allows(saturday)
    assert not FlowWindow().allows(saturday.replace(hour=12))
    assert FlowWindow().allows(saturday.replace(hour=21))
    assert not FlowWindow(weekends=False).allows(saturday)
    # 평일 밤의 창은 06:30에 끝난다.
    assert FlowWindow().allows(noon.replace(hour=6, minute=29))
    assert not FlowWindow().allows(noon.replace(hour=6, minute=30))
    with pytest.raises(ValueError):
        FlowWindow(day_off_breaks=((time(15), time(11)),))


def test_the_window_ends_and_the_next_run_resumes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    source = _Source()
    near_end = datetime(2020, 3, 3, 6, 29, 57, tzinfo=KR.timezone)
    clock = _Clock(near_end, timedelta(seconds=1))
    collector = _collector(tmp_path, clock, flush_every=1)
    first = collector.backfill(source, FlowDataset.SHORT_SALE, window=FlowWindow(), first_day=FIRST)
    assert not first.finished
    asked_first = list(source.calls)
    assert 0 < len(asked_first) < 5
    clock.now = datetime(2020, 3, 3, 23, 30, tzinfo=KR.timezone)
    clock.step = timedelta(0)
    second = collector.backfill(
        source, FlowDataset.SHORT_SALE, window=FlowWindow(), first_day=FIRST
    )
    assert second.finished
    every = source.calls
    windows = [(symbol, start, end) for _, symbol, start, end, _ in every]
    stored = [(symbol, start, end) for _, symbol, start, end, _ in asked_first[:-1]]
    # 받아 적은 창은 다시 묻지 않는다(창이 끝나 멈춘 마지막 종목만 그 창부터 다시 묻는다).
    assert all(windows.count(window) == 1 for window in stored)
    table = FlowStore(tmp_path).read_table(KR, FlowDataset.SHORT_SALE, symbols=[LISTED])
    assert table.column("day").to_pylist() == _weekdays(FIRST, LAST_DAY)


def test_a_crash_keeps_what_was_written_and_resumes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    source = _Source()
    source.fail = lambda _, symbol: RuntimeError("killed") if symbol == LISTED else None
    collector = _collector(tmp_path, _Clock(NIGHT), flush_every=1)
    with pytest.raises(RuntimeError):
        collector.backfill(source, FlowDataset.SHORT_SALE, first_day=FIRST)
    progress = FlowProgressLog(tmp_path).read(KR, FlowDataset.SHORT_SALE)
    assert progress.coverage(DELISTED) is not None
    assert progress.coverage(LISTED) is None
    source.fail = lambda *_: None
    source.calls.clear()
    collector.backfill(source, FlowDataset.SHORT_SALE, first_day=FIRST)
    assert {symbol for _, symbol, *_ in source.calls} == {LISTED, NEW}


def test_one_symbol_failing_does_not_stop_the_rest(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#196-채우기"""
    _make_raw(tmp_path)
    source = _Source()
    source.fail = lambda _, symbol: (
        MarketDataError("no", kind=FailureKind.INSTRUMENT, code="X") if symbol == DELISTED else None
    )
    collector = _collector(tmp_path, _Clock(NIGHT))
    result = collector.backfill(source, FlowDataset.LOAN, first_day=FIRST)
    assert result.failed == (DELISTED,)
    assert collector.failed_so_far == (DELISTED,)
    assert FlowStore(tmp_path).read_table(KR, FlowDataset.LOAN, symbols=[LISTED]).num_rows > 0
    source.fail = lambda *_: None
    source.calls.clear()
    collector.backfill(source, FlowDataset.LOAN, first_day=FIRST)
    # 받은 기간은 다시 묻지 않는다(마지막 며칠은 늘 다시 묻는다).
    assert {symbol for _, symbol, start, *_ in source.calls if start <= SETTLED} == {DELISTED}


def test_daily_update_rechecks_recent_days_and_keeps_old_values(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#197-날마다의-수집"""
    _make_raw(tmp_path)
    source = _Source()
    clock = _Clock(datetime(2020, 2, 28, 20, tzinfo=KR.timezone))
    collector = _collector(tmp_path, clock)
    [first] = collector.update(source, [FlowDataset.CREDIT])
    assert first.finished
    since = LAST_DAY - timedelta(days=RECHECK_DAYS)
    asked = {symbol: (start, end, last) for _, symbol, start, end, last in source.calls}
    assert asked == {
        LISTED: (since, LAST_DAY, None),
        NEW: (NEW_DAY, LAST_DAY, None),
    }
    log = FlowProgressLog(tmp_path)
    assert log.read(KR, FlowDataset.CREDIT).daily_since == LAST_DAY
    # 늦게 정해진 값이 바뀌어 오면 앞 값을 남기고 새 판을 더한다.
    source.version = 1
    clock.now = datetime(2020, 3, 2, 20, tzinfo=KR.timezone)
    [second] = collector.update(source, [FlowDataset.CREDIT])
    assert second.added > 0
    history = FlowStore(tmp_path).history(KR, FlowDataset.CREDIT, LISTED)
    first_day = history.column("day")[0].as_py()
    assert history.column("day").to_pylist().count(first_day) == 2
    assert history.column("known_on")[0].as_py() == history.column("day")[0].as_py() + timedelta(2)
    assert log.read(KR, FlowDataset.CREDIT).daily_since == LAST_DAY


def test_daily_flows_are_off_without_the_setting(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#197-날마다의-수집"""
    _make_raw(tmp_path)
    source = _Source()
    assert run_daily_flows(data_dir=tmp_path, source=source, datasets=()) == {"enabled": []}
    assert source.calls == []
    assert flow_datasets_setting(None) == ()
    assert flow_datasets_setting(" off ") == ()
    assert flow_datasets_setting("all") == FLOW_ORDER
    assert flow_datasets_setting("loan,investor") == (FlowDataset.INVESTOR, FlowDataset.LOAN)
    with pytest.raises(ValueError):
        flow_datasets_setting("volume")
    assert FLOW_SETTING == "ROBOFRAMEWORK_DAILY_FLOWS"


def test_daily_flows_never_raise(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#197-날마다의-수집"""
    _make_raw(tmp_path)
    source = _Source()
    source.fail = lambda name, _: (
        MarketDataError("bad", kind=FailureKind.AUTH, code="EGW00103")
        if name == "investor"
        else RuntimeError("boom")
        if name == "loan"
        else None
    )
    clock = _Clock(datetime(2020, 1, 10, 20, tzinfo=KR.timezone))
    report = run_daily_flows(
        data_dir=tmp_path, source=source, datasets=FLOW_ORDER, clock=clock, sleep=lambda _: None
    )
    assert report["enabled"] == [item.value for item in FLOW_ORDER]
    assert report["error"] == "RuntimeError"
    no_methods = run_daily_flows(data_dir=tmp_path, source=object(), datasets=FLOW_ORDER)
    assert "cannot fetch" in str(no_methods["error"])
    source.fail = lambda name, _: (
        MarketDataError("bad", kind=FailureKind.AUTH, code="EGW00103")
        if name == "investor"
        else None
    )
    report = run_daily_flows(
        data_dir=tmp_path, source=source, datasets=FLOW_ORDER, clock=clock, sleep=lambda _: None
    )
    results = report["results"]
    assert isinstance(results, dict)
    assert results["investor"]["stopped"] is not None
    assert results["short_sale"]["finished"] is True


def test_rows_convert_from_the_connector() -> None:
    """@doc: knowledge/semantic/design/Data.md#192-열"""
    source = _Source()
    day = date(2020, 1, 2)
    [investor] = source.get_investor_trades(_stock(LISTED), day, day, last_trading_day=None)
    row = flow_row(FlowDataset.INVESTOR, investor)
    assert row.values["pension_net_qty"] == -1
    assert row.values["other_organization_sell_value_mil"] is None
    assert {member.value for member in KisInvestor} == {
        name[: -len("_buy_qty")] for name in row.values if name.endswith("_buy_qty")
    }
    [credit] = source.get_credit_balances(_stock(LISTED), day, day, last_trading_day=None)
    credit_row = flow_row(FlowDataset.CREDIT, credit)
    assert (credit_row.day, credit_row.known_on) == (day, date(2020, 1, 4))
    assert credit_row.values["lending_balance_rate_percent"] == Decimal("0.12")


def test_command_runs_investor_first_and_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#198-명령"""
    _make_raw(tmp_path)
    source = _Source()
    argv = [
        "backfill",
        "--dataset",
        "loan",
        "--dataset",
        "investor",
        "--data-dir",
        str(tmp_path),
        "--token-path",
        str(tmp_path / "token.json"),
        "--first-day",
        "2020-01-01",
    ]
    code = main(argv, source_factory=lambda *_: source, clock=_Clock(NIGHT), sleep=lambda _: None)
    assert code == 0
    names = [name for name, *_ in source.calls]
    assert names.index("loan") > max(i for i, name in enumerate(names) if name == "investor")
    summary = json.loads(capsys.readouterr().out)
    assert set(summary) == {"investor", "loan"}
    noon = _Clock(datetime(2020, 1, 13, 12, tzinfo=KR.timezone))
    assert (
        main(
            argv[:-2] + ["--first-day", "2019-06-01"], source_factory=lambda *_: source, clock=noon
        )
        == 3
    )
    capsys.readouterr()
    assert main(argv, source_factory=lambda *_: object(), clock=noon) == 2
    assert "cannot fetch" in capsys.readouterr().out
    update = ["update", "--data-dir", str(tmp_path), "--token-path", str(tmp_path / "t.json")]
    evening = _Clock(datetime(2020, 1, 10, 20, tzinfo=KR.timezone))
    assert main(update, source_factory=lambda *_: source, clock=evening, sleep=lambda _: None) == 0
    assert set(json.loads(capsys.readouterr().out)) == {item.value for item in FLOW_ORDER}


def test_receipt_times_are_utc_aware(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    _make_raw(tmp_path)
    moment = datetime(2020, 1, 11, 0, 30, tzinfo=KR.timezone)
    _collector(tmp_path, _Clock(moment)).backfill(
        _Source(), FlowDataset.SHORT_SALE, first_day=date(2020, 1, 1)
    )
    table = FlowStore(tmp_path).read_table(KR, FlowDataset.SHORT_SALE)
    assert set(table.column("received_at").to_pylist()) == {moment.astimezone(UTC)}


def test_a_day_of_many_failures_does_not_start_daily(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#197-날마다의-수집"""
    _make_raw(tmp_path)
    source = _Source()
    source.fail = lambda _, symbol: (
        MarketDataError("late", kind=FailureKind.NOT_READY, code="N") if symbol == NEW else None
    )
    collector = _collector(tmp_path, _Clock(datetime(2020, 2, 28, 20, tzinfo=KR.timezone)))
    [result] = collector.update(source, [FlowDataset.CREDIT])
    # NOT_READY는 실패한 종목이 아니지만 세어 결과에 낸다.
    assert result.finished and result.failed == () and result.not_ready == 1
    assert result.summary()["not_ready"] == 1
    log = FlowProgressLog(tmp_path)
    assert 1 > DAILY_SINCE_FAILURE_SHARE * 2
    assert log.read(KR, FlowDataset.CREDIT).daily_since is None
    source.fail = lambda *_: None
    [again] = collector.update(source, [FlowDataset.CREDIT])
    assert again.not_ready == 0
    assert log.read(KR, FlowDataset.CREDIT).daily_since == LAST_DAY


def test_points_read_the_version_known_at_each_moment(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    _make_raw(tmp_path)
    source = _Source()
    early = datetime(2020, 2, 28, 20, tzinfo=KR.timezone)
    clock = _Clock(early)
    collector = _collector(tmp_path, clock)
    collector.update(source, [FlowDataset.CREDIT])
    source.version = 1
    late = datetime(2020, 3, 2, 20, tzinfo=KR.timezone)
    clock.now = late
    collector.update(source, [FlowDataset.CREDIT])
    day = LAST_DAY - timedelta(days=1)
    store = FlowStore(tmp_path)
    table = store.read_points(
        KR,
        FlowDataset.CREDIT,
        [
            (LISTED, day, late + timedelta(hours=1)),
            (LISTED, day, early + timedelta(hours=1)),
            (LISTED, day, early - timedelta(days=1)),  # 그때는 판이 없다.
            (NEW, LAST_DAY, late + timedelta(hours=1)),
        ],
        columns=["loan_new_qty"],
    )
    rows = list(
        zip(
            table.column("symbol").to_pylist(),
            table.column("as_of").to_pylist(),
            table.column("loan_new_qty").to_pylist(),
            strict=True,
        )
    )
    assert [(symbol, qty) for symbol, _, qty in rows] == [(LISTED, 0), (LISTED, 1), (NEW, 1)]
    assert rows[0][1] < rows[1][1]
    assert store.read_points(KR, FlowDataset.CREDIT, []).num_rows == 0


def test_gaps_count_missing_days_against_raw_prices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#198-명령"""
    _make_raw(tmp_path)
    # 2020년 앞의 원주가를 옮긴 것은 005930뿐이다.
    RawDailyBarStore(tmp_path).replace_day(
        KR,
        date(2019, 12, 30),
        [_bar(LISTED, date(2019, 12, 30))],
        listed_shares={_stock(LISTED): 1_000},
    )
    source = _Source()
    hole = date(2020, 1, 15)
    source.skip = {hole, LAST_DAY}
    _collector(tmp_path, _Clock(NIGHT)).backfill(
        source, FlowDataset.INVESTOR, first_day=date(2019, 12, 1)
    )
    gaps = flow_gaps(tmp_path, KR, first_day=date(2019, 12, 1))
    # 마지막 14일은 받은 기간 밖이라 세지 않는다.
    assert gaps.missing == {LISTED: 1}
    assert gaps.unmigrated == (DELISTED,)
    assert gaps.checked > 0
    code = main(["check", "--data-dir", str(tmp_path), "--first-day", "2019-12-01"])
    assert code == 0
    [report] = json.loads(capsys.readouterr().out)
    assert report["dataset"] == "investor" and report["missing_days"] == 1
    assert report["missing_symbols"] == {LISTED: 1} and report["unmigrated"] == [DELISTED]
    with pytest.raises(SystemExit):
        main(["update", "--data-dir", str(tmp_path)])
