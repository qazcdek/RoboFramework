"""일봉 수집기 테스트. 두 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#9-일봉-수집기
"""

import contextlib
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector import (
    AdjustedResult,
    CollectionStopped,
    DailyBarCollector,
    ProvisionalResult,
    RawResult,
    is_raw_day_published,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.datagokr import DataGoKrDailyPrices
from roboframework.marketdata.kis import KisDailyRecord
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedProgressLog,
    CallCountLog,
    FailureLog,
    IndexCloseStore,
    RawDailyBarStore,
    RawDiffLog,
    RawValueDiff,
    SecurityGroupStore,
    StopLog,
    StopRecord,
)

KR = Market.KR
# 2020-01-02(목)부터 시작한다. 1월 6일(월)은 휴장일로 꾸민다.
THU, FRI = date(2020, 1, 2), date(2020, 1, 3)
HOLIDAY = date(2020, 1, 6)
TUE, WED, NEXT_THU = date(2020, 1, 7), date(2020, 1, 8), date(2020, 1, 9)
ALL = (THU, FRI, TUE, WED, NEXT_THU)


def weekdays_until(end: date) -> list[date]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    days = (THU + timedelta(days=offset) for offset in range((end - THU).days + 1))
    return [day for day in days if day.weekday() < 5]


def stock(symbol: str, asset_class: AssetClass = AssetClass.STOCK) -> Instrument:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Instrument(market=KR, symbol=symbol, asset_class=asset_class)


A, B = stock("000001"), stock("000002")
ETF = stock("0000D0", AssetClass.ETF)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour, minute), KR.timezone)


def make_bar(instrument: Instrument, day: date, price: str) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    value = Decimal(price)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=at(day, 0),
        open=value,
        high=value,
        low=value,
        close=value,
        volume=Decimal(10),
    )


class FakeMarket:
    """두 공급원이 함께 보는 시장. 종목마다 있던 날, 멈춘 날, 주식 수, 수정 비율을 정한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self) -> None:
        self.now = at(WED, 21)
        self.trading_days = list(ALL)
        self.listed = {A: list(ALL), B: list(ALL)}
        self.halted: set[tuple[str, date]] = set()
        self.shares: dict[tuple[str, date], int] = {}
        self.events: dict[tuple[str, date], tuple[str | None, Decimal | None]] = {}
        self.price = {A: "100", B: "200"}
        self.kis_missing: set[str] = set()
        self.late: set[date] = set()
        self.errors: dict[object, Exception] = {}
        # 한 번 낸 뒤 지운다.
        self.errors_once: dict[object, Exception] = {}
        self.raw_calls: list[date] = []
        self.record_calls: list[tuple[str, date, date]] = []
        self.group_calls: list[str] = []
        self.index_calls: list[tuple[date, date]] = []
        self.kospi200_calls: list[tuple[date, date]] = []
        self.rate_calls: list[tuple[date, date]] = []
        self.no_rates: set[date] = set()
        self.rate = Decimal("3.42")

    def check(self, key: object) -> None:
        if key in self.errors:
            raise self.errors[key]
        if key in self.errors_once:
            raise self.errors_once.pop(key)

    def get_daily_prices(self, day: date) -> DataGoKrDailyPrices:
        self.raw_calls.append(day)
        self.check(day)
        if day not in self.trading_days or day in self.late:
            return DataGoKrDailyPrices(day=day, bars=(), untraded=(), listed_shares={})
        present = [item for item, days in self.listed.items() if day in days]
        halted = tuple(item for item in present if (item.symbol, day) in self.halted)
        bars = tuple(make_bar(item, day, "100") for item in present if item not in halted)
        shares = {item: self.shares.get((item.symbol, day), 1000) for item in present}
        return DataGoKrDailyPrices(day=day, bars=bars, untraded=halted, listed_shares=shares)

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[KisDailyRecord, ...]:
        symbol = instrument.symbol
        last = (end - timedelta(days=1)).date()
        self.record_calls.append((symbol, start.date(), last))
        self.check(symbol)
        self.check((symbol, start.date()))
        if symbol in self.kis_missing:
            return ()
        records = []
        for day in self.listed[instrument]:
            if not start.date() <= day <= last or day in self.late:
                continue
            ex_code, rate = self.events.get((symbol, day), (None, None))
            is_halted = (symbol, day) in self.halted
            bar = None if is_halted else make_bar(instrument, day, self.price[instrument])
            records.append(KisDailyRecord(day=day, bar=bar, ex_code=ex_code, split_rate=rate))
        return tuple(records)

    def get_security_group(self, instrument: Instrument) -> str:
        self.group_calls.append(instrument.symbol)
        self.check(("group", instrument.symbol))
        return "EF" if instrument.asset_class is AssetClass.ETF else "ST"

    def get_kospi_closes(self, start: date, end: date) -> dict[date, Decimal]:
        self.index_calls.append((start, end))
        self.check("index")
        self.check(("index", start))
        return {day: Decimal("2175.17") for day in self.trading_days if start <= day <= end}

    def get_kospi200_closes(self, start: date, end: date) -> dict[date, Decimal]:
        self.kospi200_calls.append((start, end))
        self.check("kospi200")
        self.check(("kospi200", start))
        return {day: Decimal("290.35") for day in self.trading_days if start <= day <= end}

    def get_cd91_rates(self, start: date, end: date) -> dict[date, Decimal]:
        self.rate_calls.append((start, end))
        self.check("rate")
        days = [day for day in self.trading_days if start <= day <= end]
        return {day: self.rate for day in days if day not in self.no_rates}


class Setup:
    """수집기와 그 주변.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.market = FakeMarket()
        self.waits: list[float] = []
        self.notified: list[StopRecord] = []
        self.raw = RawDailyBarStore(root)
        self.adjusted = AdjustedDailyBarStore(root)
        self.progress = AdjustedProgressLog(root)
        self.collector = self.build()

    def build(self, **options: object) -> DailyBarCollector:
        arguments = {
            "raw_source": self.market,
            "kis_source": self.market,
            "data_dir": self.root,
            "clock": lambda: self.market.now,
            "sleep": self.waits.append,
            "on_stop": self.notified.append,
            **options,
        }
        return DailyBarCollector(**arguments)

    def collect_adjusted(self) -> AdjustedResult:
        """앞 단계를 한 뒤 수정주가만 부른 횟수를 새로 센다."""
        self.collector.collect_raw()
        self.collector.collect_index_closes()
        self.market.record_calls.clear()
        return self.collector.collect_adjusted()

    def closes(self, instrument: Instrument) -> dict[date, Decimal]:
        bars = self.adjusted.read_bars(KR, THU, NEXT_THU, [instrument.symbol])
        return {bar.start.date(): bar.close for bar in bars.get(instrument, ())}


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Setup(tmp_path)


def failure(kind: FailureKind, code: str | None = None) -> MarketDataError:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return MarketDataError("appkey=SECRET", kind=kind, code=code)


def test_raw_day_is_published_at_13_on_the_next_weekday() -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    assert not is_raw_day_published(THU, at(FRI, 12, 59))
    assert is_raw_day_published(THU, at(FRI, 13))
    assert not is_raw_day_published(FRI, at(date(2020, 1, 5), 23))
    assert is_raw_day_published(FRI, at(HOLIDAY, 13))
    with pytest.raises(ValueError):
        is_raw_day_published(THU, datetime(2020, 1, 3, 13))


def test_raw_collects_missing_days_and_asks_empty_days_again(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    assert setup.collector.collect_raw() == RawResult(collected=(THU, FRI, TUE), empty=(HOLIDAY,))
    assert setup.market.raw_calls == [THU, FRI, HOLIDAY, TUE]
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, FRI, TUE}

    setup.market.raw_calls.clear()
    setup.market.now = at(NEXT_THU, 13)
    assert setup.collector.collect_raw().collected == (WED,)
    assert setup.market.raw_calls == [HOLIDAY, WED]


def test_partly_published_day_does_not_stop_the_others(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    setup.market.errors[FRI] = failure(FailureKind.NOT_READY)
    result = setup.collector.collect_raw()
    assert (result.collected, result.empty) == ((THU, TUE), (FRI, HOLIDAY))
    assert (setup.waits, setup.notified) == ([], [])
    setup.market.errors.clear()
    assert setup.collector.collect_raw().collected == (FRI,)


def test_raw_stores_untraded_instruments_and_shares(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    setup.market.halted.add(("000002", FRI))
    setup.collector.collect_raw()
    assert setup.raw.read_untraded(KR, THU, TUE) == {B: (FRI,)}
    assert setup.raw.read_listed_shares(KR, FRI, FRI) == {A: {FRI: 1000}, B: {FRI: 1000}}


def test_raw_before_the_first_day_asks_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    setup.market.now = at(date(2019, 12, 31), 21)
    setup.collector.collect_raw()
    assert setup.collector.collect_index_closes() == ()
    assert setup.collector.collect_adjusted() == AdjustedResult()
    assert (setup.market.raw_calls, setup.market.index_calls) == ([], [])


def test_raw_call_budget_survives_a_restart_and_resets_the_next_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    calls = CallCountLog(setup.root)
    with pytest.raises(CollectionStopped) as caught:
        setup.build(raw_call_limit=5).collect_raw()
    record = caught.value.record
    assert (record.kind, record.code, record.day) == ("DAILY_LIMIT", "CALL_BUDGET", HOLIDAY)
    assert setup.market.raw_calls == [THU, FRI]
    assert calls.read(KR, "data_go_kr", WED) == 4

    with pytest.raises(CollectionStopped):
        setup.build(raw_call_limit=5).collect_raw()
    assert setup.market.raw_calls == [THU, FRI]
    assert len(setup.notified) == 1

    setup.market.now = at(NEXT_THU, 0)
    assert setup.build(raw_call_limit=5).collect_raw().collected == (TUE,)
    assert calls.read(KR, "data_go_kr", NEXT_THU) == 4


def test_raw_retries_are_counted_and_finished_days_are_kept(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    setup.market.errors[FRI] = failure(FailureKind.TRANSIENT)
    with pytest.raises(CollectionStopped):
        setup.collector.collect_raw()
    assert setup.waits == [5, 30]
    assert CallCountLog(setup.root).read(KR, "data_go_kr", WED) == 8
    setup.market.errors.clear()
    setup.market.raw_calls.clear()
    setup.collector.collect_raw()
    assert setup.market.raw_calls == [HOLIDAY, TUE, FRI]
    assert not StopLog(setup.root).read(KR, "daily_raw").is_open


def test_broken_call_count_stops_without_calling(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    path = setup.root / "marketdata/api_calls/KR/data_go_kr.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect_raw()
    assert caught.value.record.kind == "STORAGE"
    assert setup.market.raw_calls == []


def test_index_closes_ask_only_for_missing_days(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    assert setup.collector.collect_index_closes() == (THU, FRI, TUE, WED)
    assert setup.market.index_calls == [(THU, WED)]
    assert setup.collector.collect_index_closes() == ()
    assert len(setup.market.index_calls) == 1

    # 장이 끝나기 전에는 그날을 묻지 않는다.
    setup.market.now = at(NEXT_THU, 20, 29)
    assert setup.collector.collect_index_closes() == ()
    setup.market.now = at(NEXT_THU, 20, 30)
    assert setup.collector.collect_index_closes() == (NEXT_THU,)
    assert setup.market.index_calls[1:] == [(NEXT_THU, NEXT_THU)]


def kospi200(setup: Setup) -> dict[date, Decimal]:
    """저장된 코스피200 종가.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    return IndexCloseStore(setup.root).read(KR, "KOSPI200", THU, NEXT_THU)


def test_kospi200_closes_fill_from_the_first_day_and_then_only_missing_days(
    setup: Setup,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    # KOSPI 종가가 이미 쌓여 있어도 코스피200은 처음부터 채운다.
    setup.collector.collect_index_closes()
    kospi = IndexCloseStore(setup.root).read(KR, "KOSPI", THU, NEXT_THU)
    assert setup.collector.collect_kospi200_closes() == (THU, FRI, TUE, WED)
    assert setup.market.kospi200_calls == [(THU, WED)]
    assert kospi200(setup) == dict.fromkeys((THU, FRI, TUE, WED), Decimal("290.35"))
    assert IndexCloseStore(setup.root).read(KR, "KOSPI", THU, NEXT_THU) == kospi
    assert setup.collector.collect_kospi200_closes() == ()
    assert len(setup.market.kospi200_calls) == 1

    # 장이 끝나기 전에는 그날을 묻지 않는다.
    setup.market.now = at(NEXT_THU, 20, 29)
    assert setup.collector.collect_kospi200_closes() == ()
    setup.market.now = at(NEXT_THU, 20, 30)
    assert setup.collector.collect_kospi200_closes() == (NEXT_THU,)
    assert setup.market.kospi200_calls[1:] == [(NEXT_THU, NEXT_THU)]


def test_kospi200_gap_on_a_trading_day_is_asked_again(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    setup.collector.collect_raw()
    setup.market.trading_days.remove(FRI)
    setup.collector.collect_kospi200_closes()
    setup.market.trading_days.append(FRI)
    assert setup.collector.collect_kospi200_closes() == (FRI,)
    assert setup.market.kospi200_calls[-1] == (FRI, FRI)


def test_kospi200_failure_has_its_own_step(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    setup.market.errors["kospi200"] = failure(FailureKind.RATE_LIMIT, "EGW00201")
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect_kospi200_closes()
    assert caught.value.record.collector == "kospi200_close"
    assert setup.waits == [2, 10]
    assert StopLog(setup.root).read(KR, "index_close") is None
    assert kospi200(setup) == {}
    # KOSPI 종가는 그대로 받는다.
    assert setup.collector.collect_index_closes() == (THU, FRI, TUE, WED)

    setup.market.errors = {("kospi200", THU): failure(FailureKind.UNKNOWN, "X1")}
    with pytest.raises(CollectionStopped):
        setup.build().collect_kospi200_closes()
    failures = FailureLog(setup.root)
    assert failures.read(KR, "kospi200_close")["2020-01-02"].reason == "UNKNOWN X1"
    assert failures.read(KR, "index_close") == {}
    setup.market.errors.clear()
    assert setup.build().collect_kospi200_closes() == (THU, FRI, TUE, WED)
    assert failures.read(KR, "kospi200_close") == {}


def test_kospi200_stop_keeps_later_kis_steps_from_calling(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#91-만들기"""
    setup.market.errors = {"kospi200": failure(FailureKind.AUTH)}
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect()
    assert caught.value.record.collector == "kospi200_close"
    assert IndexCloseStore(setup.root).read(KR, "KOSPI", THU, NEXT_THU)
    assert setup.market.record_calls + setup.market.group_calls == []
    assert setup.market.rate_calls == []


def test_index_gap_on_a_trading_day_is_asked_again(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    setup.collector.collect_raw()
    setup.market.trading_days.remove(FRI)
    setup.collector.collect_index_closes()
    assert "no close on trading days" in caplog.text
    setup.market.trading_days.append(FRI)
    assert setup.collector.collect_index_closes() == (FRI,)
    assert setup.market.index_calls[-1] == (FRI, FRI)
    assert len(IndexCloseStore(setup.root).read(KR, "KOSPI", THU, WED)) == 4


def test_rates_ask_only_for_missing_days(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    assert setup.collector.collect_interest_rates() == (THU, FRI, TUE, WED)
    assert setup.market.rate_calls == [(THU, WED)]
    store = IndexCloseStore(setup.root)
    assert store.read(KR, "CD91", THU, NEXT_THU)[WED] == Decimal("3.42")
    assert store.read(KR, "KOSPI", THU, NEXT_THU) == {}

    setup.market.now = at(NEXT_THU, 20, 29)
    assert setup.collector.collect_interest_rates() == ()
    assert len(setup.market.rate_calls) == 1
    setup.market.now = at(NEXT_THU, 20, 30)
    assert setup.collector.collect_interest_rates() == (NEXT_THU,)
    assert setup.market.rate_calls[1:] == [(NEXT_THU, NEXT_THU)]


def test_trading_day_without_a_rate_is_not_a_failure(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.market.no_rates.add(FRI)
    setup.collector.collect_index_closes()
    assert setup.collector.collect_interest_rates() == (THU, TUE, WED)
    assert setup.collector.collect_interest_rates() == ()
    # 전체가 아니라 빠진 날만 다시 묻고, 실패로 적지 않는다.
    assert setup.market.rate_calls == [(THU, WED), (FRI, FRI)]
    assert FailureLog(setup.root).read(KR, "interest_rate") == {}
    assert (setup.waits, setup.notified) == ([], [])

    late = date(2020, 1, 23)
    setup.market.trading_days += [day for day in weekdays_until(late) if day > NEXT_THU]
    setup.market.now = at(late, 21)
    setup.collector.collect_index_closes()
    setup.collector.collect_interest_rates()
    setup.market.rate_calls.clear()
    assert setup.collector.collect_interest_rates() == ()
    assert setup.market.rate_calls == []


def test_late_rate_is_filled(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.market.no_rates.add(TUE)
    setup.collector.collect_index_closes()
    setup.collector.collect_interest_rates()
    setup.market.no_rates.clear()
    assert setup.collector.collect_interest_rates() == (TUE,)


def test_rates_that_stopped_coming_are_logged(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.collector.collect_interest_rates()
    assert "no rate after" not in caplog.text
    setup.market.now = at(WED + timedelta(days=15), 21)
    setup.market.trading_days = []
    assert setup.collector.collect_interest_rates() == ()
    assert "no rate after 2020-01-08" in caplog.text


@pytest.mark.parametrize("rate", ["0", "-0.1"])
def test_rate_that_cannot_be_stored_stops_only_that_step(setup: Setup, rate: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.collector.collect_interest_rates()
    setup.market.now = at(NEXT_THU, 21)
    setup.market.rate = Decimal(rate)
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect()
    record = caught.value.record
    assert (record.collector, record.kind, record.day) == ("interest_rate", "MALFORMED", NEXT_THU)
    assert list(IndexCloseStore(setup.root).read(KR, "CD91", THU, NEXT_THU)) == [
        THU,
        FRI,
        TUE,
        WED,
    ]
    assert NEXT_THU in setup.closes(A)


def test_rate_failure_follows_the_common_table(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.market.errors["rate"] = failure(FailureKind.TRANSIENT)
    with pytest.raises(CollectionStopped):
        setup.collector.collect_interest_rates()
    assert setup.waits == [5, 30]
    assert StopLog(setup.root).read(KR, "interest_rate").is_open
    setup.market.errors.clear()
    assert setup.collector.collect_interest_rates() == (THU, FRI, TUE, WED)
    assert not StopLog(setup.root).read(KR, "interest_rate").is_open


@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.AUTH, FailureKind.UNKNOWN])
def test_rate_that_always_fails_does_not_block_the_other_steps(
    setup: Setup, kind: FailureKind
) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.market.errors["rate"] = failure(kind)
    for day in (WED, NEXT_THU):
        setup.market.now = at(day, 21)
        with pytest.raises(CollectionStopped) as caught:
            setup.build().collect()
        assert caught.value.record.collector == "interest_rate"
        assert day in IndexCloseStore(setup.root).read(KR, "KOSPI", THU, NEXT_THU)
        assert day in setup.closes(A)
        assert day in setup.closes(B)
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, FRI, TUE, WED}
    assert SecurityGroupStore(setup.root).read(KR) == {"000001": "ST", "000002": "ST"}


def test_existing_folder_gets_only_the_rates(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#95-cd-91일-금리"""
    setup.collector.collect()
    (setup.root / "marketdata/index_daily/KR/CD91.parquet").unlink()
    for calls in (
        setup.market.record_calls,
        setup.market.index_calls,
        setup.market.kospi200_calls,
        setup.market.group_calls,
        setup.market.raw_calls,
    ):
        calls.clear()
    result = setup.build().collect()
    assert result.rate_days == (THU, FRI, TUE, WED)
    assert setup.market.record_calls + setup.market.index_calls + setup.market.group_calls == []
    assert setup.market.kospi200_calls == []
    # 평일 휴장일은 원주가가 늘 다시 묻는다.
    assert setup.market.raw_calls == [HOLIDAY]


def test_groups_are_asked_once_per_instrument(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    setup.market.listed = {A: list(ALL), B: [THU], ETF: [TUE]}
    setup.market.errors[("group", "000002")] = failure(FailureKind.INSTRUMENT, "E1")
    setup.collector.collect_raw()
    result = setup.collector.collect_security_groups()
    assert (result.collected, result.failed) == ((A, ETF), (B,))
    setup.market.errors.clear()
    setup.market.group_calls.clear()
    assert setup.collector.collect_security_groups().collected == (B,)
    assert setup.market.group_calls == ["000002"]
    assert SecurityGroupStore(setup.root).read(KR) == {
        "000001": "ST",
        "000002": "ST",
        "0000D0": "EF",
    }


def test_groups_received_before_a_stop_are_kept(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    setup.collector.collect_raw()
    setup.market.errors[("group", "000002")] = failure(FailureKind.AUTH)
    with pytest.raises(CollectionStopped):
        setup.collector.collect_security_groups()
    assert SecurityGroupStore(setup.root).read(KR) == {"000001": "ST"}


def test_adjusted_takes_the_whole_period_then_only_the_overlap(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    result = setup.collect_adjusted()
    assert result == AdjustedResult(replaced=(A, B))
    # 원주가는 화요일까지지만 지수 종가가 있는 수요일까지 받는다.
    assert setup.market.record_calls == [("000001", THU, WED), ("000002", THU, WED)]
    assert list(setup.closes(A)) == [THU, FRI, TUE, WED]
    assert setup.collect_adjusted() == AdjustedResult()
    assert setup.market.record_calls == []

    setup.market.now = at(NEXT_THU, 21)
    assert setup.collect_adjusted() == AdjustedResult(updated=(A, B))
    assert setup.market.record_calls == [("000001", WED, NEXT_THU), ("000002", WED, NEXT_THU)]
    assert list(setup.closes(A)) == [THU, FRI, TUE, WED, NEXT_THU]


def long_listing(setup: Setup, last: date) -> list[date]:
    """A만 last까지 거래한 시장으로 바꾸고 그 거래일을 돌려준다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    days = weekdays_until(last)
    setup.market.trading_days = days
    setup.market.listed = {A: days}
    setup.market.now = at(last, 21)
    return days


def test_adjusted_is_asked_in_100_day_windows(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    last = date(2020, 7, 31)
    days = long_listing(setup, last)
    assert setup.collect_adjusted() == AdjustedResult(replaced=(A,))
    second, third = date(2020, 4, 11), date(2020, 7, 20)
    assert setup.market.record_calls == [
        ("000001", THU, second - timedelta(days=1)),
        ("000001", second, third - timedelta(days=1)),
        ("000001", third, last),
    ]
    stored = setup.adjusted.read_bars(KR, THU, last, ["000001"])[A]
    assert [bar.start.date() for bar in stored] == days


def test_rate_limit_asks_again_only_the_failed_window(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    last = date(2020, 7, 31)
    days = long_listing(setup, last)
    second = date(2020, 4, 11)
    setup.market.errors_once[("000001", second)] = failure(FailureKind.RATE_LIMIT, "EGW00201")
    assert setup.collect_adjusted() == AdjustedResult(replaced=(A,))
    starts = [start for _, start, _ in setup.market.record_calls]
    # 받은 첫 창은 다시 부르지 않는다.
    assert starts == [THU, second, second, date(2020, 7, 20)]
    assert setup.waits == [2]
    assert setup.notified == []
    stored = setup.adjusted.read_bars(KR, THU, last, ["000001"])[A]
    assert [bar.start.date() for bar in stored] == days


def test_instrument_failure_in_a_later_window_stores_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    long_listing(setup, date(2020, 7, 31))
    setup.market.errors[("000001", date(2020, 7, 20))] = failure(FailureKind.INSTRUMENT, "E1")
    assert setup.collect_adjusted() == AdjustedResult(failed=(A,))
    assert setup.closes(A) == {}
    assert "000001" not in setup.progress.read(KR)
    failures = FailureLog(setup.root)
    assert failures.read(KR, "daily_adjusted")["000001"].reason == "INSTRUMENT E1"


def test_adjusted_does_not_call_on_a_holiday(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.now = at(FRI, 21)
    setup.collect_adjusted()
    setup.market.now = at(HOLIDAY, 21)
    assert setup.collect_adjusted() == AdjustedResult()
    assert setup.market.record_calls == []


def test_overlap_reaches_the_last_traded_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.halted |= {("000001", TUE), ("000001", WED)}
    setup.collect_adjusted()
    setup.market.now = at(NEXT_THU, 21)
    # 거래가 멈춘 동안 분할되어 지난 값이 모두 바뀌었다.
    setup.market.price[A] = "20"
    result = setup.collect_adjusted()
    assert (result.replaced, result.updated) == ((A,), (B,))
    assert setup.market.record_calls[:2] == [
        ("000001", FRI, NEXT_THU),
        ("000001", THU, NEXT_THU),
    ]
    assert set(setup.closes(A).values()) == {Decimal(20)}


@pytest.mark.parametrize("event", [("02", None), (None, Decimal("0.5"))])
def test_ex_code_or_split_rate_replaces_the_whole_period_once(
    setup: Setup, event: tuple[str | None, Decimal | None]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.now = at(TUE, 21)
    setup.collect_adjusted()
    setup.market.events[("000001", WED)] = event
    setup.market.now = at(WED, 21)
    assert setup.collect_adjusted() == AdjustedResult(replaced=(A,), updated=(B,))
    # 다음 날 겹쳐 받은 날의 락 구분 때문에 다시 바꾸지 않는다.
    setup.market.now = at(NEXT_THU, 21)
    assert setup.collect_adjusted() == AdjustedResult(updated=(A, B))


def test_changed_listed_shares_replace_the_whole_period_once(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    for day in (WED, NEXT_THU):
        setup.market.shares[("000001", day)] = 5000
    setup.collect_adjusted()
    # 수요일의 주식 수는 목요일 13시 뒤에 온다. 더 받을 날이 없어도 다시 받는다.
    setup.market.now = at(NEXT_THU, 14)
    assert setup.collect_adjusted() == AdjustedResult(replaced=(A,))
    assert setup.market.record_calls == [("000001", THU, WED)]
    assert setup.collect_adjusted() == AdjustedResult()
    assert {item.shares_through for item in setup.progress.read(KR).values()} == {WED}


def list_etf(setup: Setup) -> None:
    """주식 하나와, 날마다 상장주식수가 바뀌는 ETF 하나만 둔다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    setup.market.listed = {A: list(ALL), ETF: list(ALL)}
    setup.market.price[ETF] = "300"
    for count, day in enumerate(ALL, start=1):
        setup.market.shares[(ETF.symbol, day)] = 1000 * count


def test_changed_listed_shares_of_an_etf_are_ignored(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#66-수정주가를-다시-받을-종목-찾기"""
    list_etf(setup)
    setup.collect_adjusted()
    setup.market.now = at(NEXT_THU, 14)
    assert setup.collect_adjusted() == AdjustedResult()
    assert setup.market.record_calls == []
    setup.market.now = at(NEXT_THU, 21)
    assert setup.collect_adjusted() == AdjustedResult(updated=(A, ETF))


@pytest.mark.parametrize("signal", ["ex_code", "split_rate", "price"])
def test_other_signals_still_replace_an_etf(setup: Setup, signal: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#66-수정주가를-다시-받을-종목-찾기"""
    list_etf(setup)
    setup.collect_adjusted()
    setup.market.now = at(NEXT_THU, 21)
    if signal == "price":
        setup.market.price[ETF] = "60"
    else:
        event = ("03", None) if signal == "ex_code" else (None, Decimal("0.9983"))
        setup.market.events[(ETF.symbol, NEXT_THU)] = event
    assert setup.collect_adjusted() == AdjustedResult(replaced=(ETF,), updated=(A,))
    assert (ETF.symbol, THU, NEXT_THU) in setup.market.record_calls


def test_delisted_instrument_is_taken_once(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.listed[B] = [THU, FRI]
    assert setup.collect_adjusted().replaced == (A, B)
    assert ("000002", THU, FRI) in setup.market.record_calls
    setup.market.now = at(NEXT_THU, 21)
    assert setup.collect_adjusted() == AdjustedResult(updated=(A,))
    assert [symbol for symbol, _, _ in setup.market.record_calls] == ["000001"]


def test_delisted_instrument_without_prices_is_asked_once(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.listed[B] = [THU, FRI]
    setup.market.kis_missing = {"000001", "000002"}
    assert setup.collect_adjusted().empty == (A, B)
    assert setup.progress.read(KR)["000002"].is_empty
    # 상장 중인 종목의 빈 결과는 굳히지 않는다.
    assert setup.collect_adjusted().empty == (A,)
    assert "000001" not in setup.progress.read(KR)


def test_day_the_source_has_not_given_yet_is_asked_again(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.late.add(WED)
    setup.collect_adjusted()
    assert setup.progress.read(KR)["000001"].through == TUE
    setup.market.late.clear()
    assert setup.collect_adjusted() == AdjustedResult(updated=(A, B))
    assert WED in setup.closes(A)


def test_adjusted_resumes_after_a_stop(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.errors["000002"] = failure(FailureKind.AUTH)
    with pytest.raises(CollectionStopped):
        setup.collect_adjusted()
    assert list(setup.closes(A)) == [THU, FRI, TUE, WED]
    setup.market.errors.clear()
    assert setup.collect_adjusted() == AdjustedResult(replaced=(B,))


def test_failed_instrument_is_recorded_and_taken_last(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.collect_adjusted()
    setup.market.errors["000001"] = failure(FailureKind.INSTRUMENT, "E1")
    setup.market.now = at(NEXT_THU, 21)
    assert setup.collect_adjusted() == AdjustedResult(updated=(B,), failed=(A,))
    assert setup.progress.read(KR)["000001"].through == WED
    failures = FailureLog(setup.root)
    assert failures.read(KR, "daily_adjusted")["000001"].reason == "INSTRUMENT E1"
    setup.market.errors.clear()
    assert setup.collect_adjusted() == AdjustedResult(updated=(A,))
    assert failures.read(KR, "daily_adjusted") == {}


def run_repeatedly(setup: Setup, step: str, times: int) -> None:
    """10분마다 다시 실행한다. 멈춰도 다음 실행을 한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    for _ in range(times):
        setup.market.now += timedelta(minutes=10)
        with contextlib.suppress(CollectionStopped):
            getattr(setup.build(), step)()


def test_failed_groups_do_not_block_the_rest(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    stocks = [stock(f"{number:06d}") for number in range(1, 21)]
    setup.market.listed = {item: list(ALL) for item in stocks}
    for number in (2, 5, 8):
        setup.market.errors[("group", f"{number:06d}")] = failure(FailureKind.INSTRUMENT, "E1")
    setup.market.errors[("group", "000012")] = failure(FailureKind.TRANSIENT)
    setup.collector.collect_raw()
    run_repeatedly(setup, "collect_security_groups", 1)
    del setup.market.errors[("group", "000012")]
    groups = SecurityGroupStore(setup.root)
    always = {"000002", "000005", "000008"}
    # 실패한 적이 없는 13번부터 20번까지를 먼저 받고, 12번은 세 종목 뒤의 차례다.
    run_repeatedly(setup, "collect_security_groups", 1)
    assert {item.symbol for item in stocks} - groups.read(KR).keys() == always | {"000012"}
    run_repeatedly(setup, "collect_security_groups", 1)
    assert {item.symbol for item in stocks} - groups.read(KR).keys() == always


@pytest.mark.parametrize("step", ["collect_security_groups", "collect_adjusted"])
@pytest.mark.parametrize(
    "kind", [FailureKind.INSTRUMENT, FailureKind.UNKNOWN, FailureKind.MALFORMED]
)
def test_every_failed_instrument_gets_its_turn(setup: Setup, step: str, kind: FailureKind) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    stocks = [stock(f"{number:06d}") for number in range(1, 11)]
    setup.market.listed = {item: list(ALL) for item in stocks}
    setup.market.price = dict.fromkeys(stocks, "100")
    for item in stocks:
        setup.market.errors[item.symbol] = failure(kind, "E1")
        setup.market.errors[("group", item.symbol)] = failure(kind, "E1")
    setup.collector.collect_raw()
    run_repeatedly(setup, step, 10)
    setup.market.group_calls.clear()
    setup.market.record_calls.clear()
    run_repeatedly(setup, step, 10)
    asked = {*setup.market.group_calls, *(call[0] for call in setup.market.record_calls)}
    assert asked == {item.symbol for item in stocks}


def test_broken_raw_day_does_not_block_later_days(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    setup.market.errors[FRI] = failure(FailureKind.MALFORMED)
    run_repeatedly(setup, "collect_raw", 2)
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, TUE}
    setup.market.errors.clear()
    run_repeatedly(setup, "collect_raw", 1)
    assert FRI in setup.raw.stored_days(KR, THU, NEXT_THU)


def test_broken_index_gap_does_not_block_later_days(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    setup.collector.collect_raw()
    setup.market.trading_days.remove(FRI)
    setup.collector.collect_index_closes()
    setup.market.now = at(NEXT_THU, 21)
    setup.market.errors[("index", FRI)] = failure(FailureKind.MALFORMED)
    run_repeatedly(setup, "collect_index_closes", 2)
    assert NEXT_THU in IndexCloseStore(setup.root).read(KR, "KOSPI", THU, NEXT_THU)


def test_unstorable_price_fails_only_that_instrument(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.price[A] = "1.00001"
    assert setup.collect_adjusted() == AdjustedResult(replaced=(B,), failed=(A,))
    (record,) = FailureLog(setup.root).read(KR, "daily_adjusted").values()
    assert record.reason == "INSTRUMENT DailyBarError"


def test_interrupted_replace_is_taken_again(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.collect_adjusted()
    days = setup.adjusted.read_days(KR, THU, WED, ["000001"])
    with monkeypatch.context() as patch:
        patch.setattr(
            AdjustedDailyBarStore, "_rewrite_year", lambda *_: (_ for _ in ()).throw(OSError("x"))
        )
        with pytest.raises(OSError):
            setup.adjusted.replace(KR, days)
    assert setup.adjusted.incomplete_symbols(KR) == {"000001"}
    assert setup.collect_adjusted() == AdjustedResult(replaced=(A,))
    assert setup.adjusted.incomplete_symbols(KR) == frozenset()


def test_update_written_without_progress_is_repeated(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.collect_adjusted()
    setup.market.now = at(NEXT_THU, 21)

    def fail(_: object, market: Market, records: dict[str, object]) -> None:
        if records:
            raise OSError("full")

    with monkeypatch.context() as patch:
        patch.setattr(AdjustedProgressLog, "update", fail)
        with pytest.raises(CollectionStopped) as caught:
            setup.collect_adjusted()
    assert caught.value.record.kind == "STORAGE"
    assert NEXT_THU in setup.closes(A)
    setup.collect_adjusted()
    assert list(setup.closes(A)) == [THU, FRI, TUE, WED, NEXT_THU]
    assert {item.through for item in setup.progress.read(KR).values()} == {NEXT_THU}


def test_collect_runs_every_step(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#91-만들기"""
    result = setup.collector.collect()
    assert result.raw.collected == (THU, FRI, TUE)
    assert result.index_days == (THU, FRI, TUE, WED)
    assert result.kospi200_days == (THU, FRI, TUE, WED)
    assert result.rate_days == (THU, FRI, TUE, WED)
    assert result.groups.collected == (A, B)
    assert result.adjusted.replaced == (A, B)


def test_collect_goes_on_past_a_stop_of_another_source(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#91-만들기"""
    setup.market.errors[TUE] = failure(FailureKind.AUTH, "30")
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect()
    assert caught.value.record.collector == "daily_raw"
    assert WED in setup.closes(A)

    # 한국투자증권의 키가 막히면 나머지 단계도 부르지 않는다.
    setup.market.errors = {"index": failure(FailureKind.AUTH)}
    setup.market.now = at(NEXT_THU, 21)
    setup.market.record_calls.clear()
    setup.market.kospi200_calls.clear()
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect()
    assert caught.value.record.collector == "index_close"
    assert setup.market.record_calls == []
    assert setup.market.kospi200_calls == []


def test_wrong_arguments_are_rejected(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#91-만들기"""
    for options in ({"flush_every": 0}, {"raw_call_limit": 1}):
        with pytest.raises(ValueError):
            setup.build(**options)


def provisional_evening(setup: Setup) -> None:
    """화요일까지의 확정 원주가를 받고 수요일 저녁이 된다. B는 한국투자증권 값이 다르다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    setup.market.now = at(WED, 21)
    setup.collector.collect_raw()
    setup.market.record_calls.clear()


def test_evening_stores_the_settled_day_provisionally(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    setup.market.halted.add(("000002", WED))
    setup.market.shares[("000001", WED)] = 9999
    provisional_evening(setup)
    result = setup.collector.collect_provisional_raw()
    assert result == ProvisionalResult(day=WED, collected=(A, B))
    assert setup.market.record_calls == [("000001", WED, WED), ("000002", WED, WED)]
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {WED: "kis"}
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, FRI, TUE, WED}
    # 읽는 쪽은 출처를 모르고 그날을 읽는다. 상장주식수는 앞 저장일의 것이다.
    assert setup.raw.read_bars(KR, WED, WED) == {A: (make_bar(A, WED, "100"),)}
    assert setup.raw.read_untraded(KR, WED, WED) == {B: (WED,)}
    assert setup.raw.read_listed_shares(KR, WED, WED) == {A: {WED: 1000}, B: {WED: 1000}}

    # 같은 저녁에 다시 불러도 부르지 않는다.
    setup.market.record_calls.clear()
    assert setup.collector.collect_provisional_raw() == ProvisionalResult()
    assert setup.market.record_calls == []


def test_evening_waits_for_the_session_to_settle(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    provisional_evening(setup)
    setup.market.now = at(WED, 20, 29)
    assert setup.collector.collect_provisional_raw() == ProvisionalResult()
    assert setup.market.record_calls == []
    # 다음 날 아침 장 시작 전에도 어제를 받는다.
    setup.market.now = at(NEXT_THU, 8)
    assert setup.collector.collect_provisional_raw().day == WED


def test_evening_with_nothing_stored_asks_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    assert setup.collector.collect_provisional_raw() == ProvisionalResult()
    assert setup.market.record_calls == []


def test_evening_keeps_only_the_latest_trading_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    setup.market.now = at(FRI, 13)
    setup.collector.collect_raw()
    setup.market.now = at(TUE, 21)
    result = setup.collector.collect_provisional_raw()
    assert result.day == TUE
    assert setup.market.record_calls == [("000001", FRI, TUE), ("000002", FRI, TUE)]
    # 금요일은 그 뒤에 락이 있으면 수정주가가 원주가와 달라 쓰지 않는다.
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, TUE}
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {TUE: "kis"}


def test_evening_of_a_holiday_stores_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    setup.market.now = at(HOLIDAY, 21)
    setup.collector.collect_raw()
    setup.market.record_calls.clear()
    assert setup.collector.collect_provisional_raw() == ProvisionalResult()
    # 저장된 마지막 날(금요일)의 다음 날부터 묻는다.
    saturday = date(2020, 1, 4)
    assert setup.market.record_calls == [("000001", saturday, HOLIDAY), ("000002", saturday, HOLIDAY)]
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {}


def test_evening_leaves_out_absent_and_failed_instruments(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    c = stock("000003")
    setup.market.listed = {A: list(ALL), B: [THU, FRI, TUE], c: list(ALL)}
    setup.market.price[c] = "300"
    setup.market.errors["000003"] = failure(FailureKind.INSTRUMENT, "X")
    provisional_evening(setup)
    result = setup.collector.collect_provisional_raw()
    assert result == ProvisionalResult(day=WED, collected=(A,), absent=(B,), failed=(c,))
    assert set(setup.raw.read_bars(KR, WED, WED)) == {A}
    assert "000003" in FailureLog(setup.root).read(KR, "daily_raw_kis")


def test_evening_stop_writes_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가"""
    provisional_evening(setup)
    setup.market.errors["000002"] = failure(FailureKind.AUTH)
    with pytest.raises(CollectionStopped) as caught:
        setup.collector.collect_provisional_raw()
    assert caught.value.record.collector == "daily_raw_kis"
    assert setup.raw.stored_days(KR, THU, NEXT_THU) == {THU, FRI, TUE}
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {}

    setup.market.errors.clear()
    assert setup.collector.collect_provisional_raw().collected == (A, B)
    assert not StopLog(setup.root).read(KR, "daily_raw_kis").is_open


def test_final_values_overwrite_the_provisional_day_and_keep_the_difference(
    setup: Setup,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    c = stock("000003")
    setup.market.listed = {A: list(ALL), B: list(ALL), c: [THU, FRI, TUE]}
    setup.market.price.update({B: "200", c: "300"})
    setup.market.shares[("000001", WED)] = 2000
    setup.market.halted.add(("000003", TUE))
    provisional_evening(setup)
    setup.collector.collect_provisional_raw()
    d = stock("000004")
    setup.market.listed[d] = [WED]

    setup.market.now = at(NEXT_THU, 13)
    result = setup.collector.collect_raw()
    assert (result.collected, result.overwritten) == ((WED,), (WED,))
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {}
    assert setup.raw.read_bars(KR, WED, WED)[B] == (make_bar(B, WED, "100"),)
    diff = RawDiffLog(setup.root).read(KR, WED)
    assert (diff.provisional_source, diff.final_source) == ("kis", "data_go_kr")
    assert (diff.compared, diff.only_provisional, diff.only_final) == (2, (), ("000004",))
    assert diff.differences == (
        RawValueDiff(symbol="000001", field="listed_shares", provisional="1000", final="2000"),
        *(
            RawValueDiff(symbol="000002", field=name, provisional="200.0000", final="100")
            for name in ("open", "high", "low", "close")
        ),
    )
    # 덮은 날은 다시 받지 않는다.
    setup.market.raw_calls.clear()
    assert setup.collector.collect_raw().collected == ()
    assert WED not in setup.market.raw_calls


def test_provisional_day_waits_when_the_final_values_are_late(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    provisional_evening(setup)
    setup.collector.collect_provisional_raw()
    setup.market.late.add(WED)
    setup.market.now = at(NEXT_THU, 13)
    result = setup.collector.collect_raw()
    assert (result.empty, result.overwritten) == ((HOLIDAY, WED), ())
    assert setup.raw.provisional_days(KR, THU, NEXT_THU) == {WED: "kis"}
    assert RawDiffLog(setup.root).read(KR, WED) is None


def test_provisional_shares_are_not_a_signal_until_final(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    setup.market.shares[("000001", WED)] = 5000
    provisional_evening(setup)
    setup.collector.collect_provisional_raw()
    setup.collector.collect_index_closes()
    assert setup.collector.collect_adjusted() == AdjustedResult(replaced=(A, B))
    assert {item.shares_through for item in setup.progress.read(KR).values()} == {TUE}

    # 목요일 13시 뒤 확정 값에서 수요일의 주식 수가 바뀐 것이 보인다.
    setup.market.now = at(NEXT_THU, 14)
    setup.collector.collect_raw()
    setup.market.record_calls.clear()
    assert setup.collector.collect_adjusted() == AdjustedResult(replaced=(A,))
    assert {item.shares_through for item in setup.progress.read(KR).values()} == {WED}


# 50일 창 셋: 01-02~02-20, 02-21~04-10, 04-11~05-29.
WINDOW_2, WINDOW_3, LAST_SETTLED = date(2020, 2, 21), date(2020, 4, 11), date(2020, 5, 29)
INDEX_WINDOWS = [
    (THU, WINDOW_2 - timedelta(days=1)),
    (WINDOW_2, WINDOW_3 - timedelta(days=1)),
    (WINDOW_3, LAST_SETTLED),
]


def long_index(setup: Setup) -> list[date]:
    """원주가와 지수가 2020-05-29까지 있는 시장. 저장할 날을 돌려준다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    days = weekdays_until(LAST_SETTLED)
    setup.market.trading_days = days
    setup.market.listed = {A: days}
    setup.market.now = at(LAST_SETTLED, 21)
    setup.collector.collect_raw()
    return days


def stored_kospi(setup: Setup) -> list[date]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return list(IndexCloseStore(setup.root).read(KR, "KOSPI", THU, LAST_SETTLED))


def test_index_closes_are_asked_in_50_day_windows(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    days = long_index(setup)
    assert setup.collector.collect_index_closes() == tuple(days)
    # 공급원도 50일씩 부르므로 실제 호출 수는 전과 같다.
    assert setup.market.index_calls == INDEX_WINDOWS
    assert stored_kospi(setup) == days
    assert setup.waits == []
    # 창마다 저장해도 파일은 한 번에 쓴 것과 같다.
    once = setup.root / "once"
    IndexCloseStore(once).update(KR, "KOSPI", {day: Decimal("2175.17") for day in days})
    name = Path("marketdata/index_daily/KR/KOSPI.parquet")
    assert (setup.root / name).read_bytes() == (once / name).read_bytes()


def test_rejected_middle_window_is_asked_again_alone(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기"""
    days = long_index(setup)
    setup.market.errors_once[("index", WINDOW_2)] = failure(FailureKind.RATE_LIMIT, "EGW00201")
    assert setup.collector.collect_index_closes() == tuple(days)
    starts = [start for start, _ in setup.market.index_calls]
    assert starts == [THU, WINDOW_2, WINDOW_2, WINDOW_3]
    assert setup.waits == [2]
    assert stored_kospi(setup) == days


def test_window_failing_three_times_keeps_the_others_and_resumes(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#87-창마다-다시-부르기"""
    days = long_index(setup)
    setup.market.errors[("index", WINDOW_2)] = failure(FailureKind.TRANSIENT, "500")
    with pytest.raises(CollectionStopped):
        setup.collector.collect_index_closes()
    assert [start for start, _ in setup.market.index_calls] == [THU, WINDOW_2, WINDOW_2, WINDOW_2]
    assert stored_kospi(setup) == [day for day in days if day < WINDOW_2]
    failures = FailureLog(setup.root).read(KR, "index_close")
    assert list(failures) == [WINDOW_2.isoformat()]

    # 다음 회차: 실패한 창을 뒤로 미뤄 뒤 창을 먼저 저장하고, 그 창만 남긴다.
    setup.market.index_calls.clear()
    with pytest.raises(CollectionStopped):
        setup.build().collect_index_closes()
    assert [start for start, _ in setup.market.index_calls] == [WINDOW_3, *[WINDOW_2] * 3]
    assert stored_kospi(setup) == [day for day in days if not WINDOW_2 <= day < WINDOW_3]

    # 그다음 회차가 남은 창만 이어 받는다.
    setup.market.errors.clear()
    setup.market.index_calls.clear()
    added = setup.build().collect_index_closes()
    assert setup.market.index_calls == [INDEX_WINDOWS[1]]
    assert added == tuple(day for day in days if WINDOW_2 <= day < WINDOW_3)
    assert stored_kospi(setup) == days
    assert FailureLog(setup.root).read(KR, "index_close") == {}


def test_failed_window_is_named_by_its_first_missing_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    days = long_index(setup)
    # 셋째 창은 토요일(04-11)에 시작한다. 이름은 첫 빠진 날인 월요일이다.
    setup.market.errors[("index", WINDOW_3)] = failure(FailureKind.TRANSIENT, "500")
    with pytest.raises(CollectionStopped):
        setup.collector.collect_index_closes()
    monday = date(2020, 4, 13)
    assert list(FailureLog(setup.root).read(KR, "index_close")) == [monday.isoformat()]

    # 다음 회차는 그 창을 월요일부터 다시 나누고, 같은 이름의 기록을 지운다.
    setup.market.errors.clear()
    setup.market.index_calls.clear()
    setup.build().collect_index_closes()
    assert setup.market.index_calls == [(monday, LAST_SETTLED)]
    assert FailureLog(setup.root).read(KR, "index_close") == {}
    assert stored_kospi(setup) == days


def test_old_failure_named_by_a_weekday_holiday_is_cleared(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹"""
    holiday = WINDOW_2
    days = [day for day in weekdays_until(LAST_SETTLED) if day != holiday]
    setup.market.trading_days = days
    setup.market.listed = {A: days}
    setup.market.now = at(LAST_SETTLED, 21)
    setup.collector.collect_raw()
    # 둘째 창의 첫 빠진 날은 평일 휴장일(02-21)이다. 두 회차 내리 실패한다.
    setup.market.errors[("index", WINDOW_2)] = failure(FailureKind.TRANSIENT, "500")
    for _ in range(2):
        with pytest.raises(CollectionStopped):
            setup.build().collect_index_closes()
    assert list(FailureLog(setup.root).read(KR, "index_close")) == [holiday.isoformat()]

    # 셋째 창이 저장되어 휴장일은 더는 빠진 날이 아니다. 창은 다음 거래일부터고 이름도 바뀐다.
    setup.market.errors.clear()
    setup.market.index_calls.clear()
    setup.build().collect_index_closes()
    assert setup.market.index_calls == [(date(2020, 2, 24), WINDOW_3 - timedelta(days=1))]
    assert FailureLog(setup.root).read(KR, "index_close") == {}
    assert stored_kospi(setup) == days
