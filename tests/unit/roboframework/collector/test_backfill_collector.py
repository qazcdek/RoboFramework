"""2016년부터 채우기 테스트. 공급원은 가짜이고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/Data.md#16-2016년부터-채우기
"""

import json
import shutil
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector import CollectionStopped, DailyBarCollector
from roboframework.collector.backfill import (
    Backfiller,
    BackfillWindow,
    _live_source,
    main,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import KisDailyRecord
from roboframework.secrets import SecretNotFoundError
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    daily_bars,
    files,
)
from roboframework.storage.backfill import (
    BACKFILL_FIRST_DAY,
    BackfillProgressLog,
    BackfillState,
    DelistedCoverage,
    DelistedList,
    merge_backfill,
    read_backfill_status,
)

KR = Market.KR
NEW = date(2020, 1, 2)
LAST = date(2019, 12, 31)
FIRST = date(2019, 10, 1)
SATURDAY = datetime(2026, 12, 26, 12, tzinfo=KR.timezone)
WEEKDAY_NOON = datetime(2026, 12, 28, 12, tzinfo=KR.timezone)


def stock(symbol: str) -> Instrument:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)


A, B, C = stock("000001"), stock("000002"), stock("051170")


def make_bar(instrument: Instrument, day: date, price: str) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    value = Decimal(price)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), KR.timezone),
        open=value,
        high=value,
        low=value,
        close=value,
        volume=Decimal(10),
    )


def weekdays(start: date, end: date) -> list[date]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [day for day in days if day.weekday() < 5]


class FakeHistory:
    """지수·금리와 종목 일봉을 주는 가짜 한국투자증권.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, date, date]] = []
        self.errors: dict[tuple[str, date], MarketDataError] = {}
        self.adjusted_price = {A: "100", B: "200", C: "5"}
        self.raw_price = {A: "300", B: "400", C: "6"}
        self.listed = {
            A: (date(2000, 1, 3), NEW),
            B: (date(2000, 1, 3), NEW),
            C: (date(2000, 1, 3), date(2019, 11, 15)),
        }
        self.group_calls: list[str] = []
        self.closed: set[tuple[str, date]] = set()
        self.on_call: dict[str, Callable[[], None]] = {}
        self.raw_is_adjusted = False

    def _closes(self, name: str, start: date, end: date) -> dict[date, Decimal]:
        self.calls.append((name, start, end))
        if (name, start) in self.errors:
            raise self.errors[(name, start)]
        values = {
            day: Decimal("2000")
            for day in weekdays(start, end)
            if (name, day) not in self.closed
        }
        # 기간 밖의 날을 주어도 버려야 한다.
        values[end + timedelta(days=3)] = Decimal("9999")
        return values

    def get_kospi_closes(self, start: date, end: date) -> dict[date, Decimal]:
        return self._closes("KOSPI", start, end)

    def get_kospi200_closes(self, start: date, end: date) -> dict[date, Decimal]:
        return self._closes("KOSPI200", start, end)

    def get_cd91_rates(self, start: date, end: date) -> dict[date, Decimal]:
        return self._closes("CD91", start, end)

    def _records(
        self,
        name: str,
        prices: dict[Instrument, str],
        instrument: Instrument,
        start: datetime,
        end: datetime,
    ) -> Sequence[KisDailyRecord]:
        first, last = start.date(), end.date() - timedelta(days=1)
        key = f"{name}:{instrument.symbol}"
        self.calls.append((key, first, last))
        if key in self.on_call:
            self.on_call.pop(key)()
        if (instrument.symbol, first) in self.errors:
            raise self.errors[(instrument.symbol, first)]
        listed_from, listed_until = self.listed[instrument]
        return tuple(
            KisDailyRecord(
                day=day,
                bar=make_bar(instrument, day, prices[instrument]),
                ex_code=None,
                split_rate=None,
                adjusted=name == "adjusted" or self.raw_is_adjusted,
            )
            for day in weekdays(max(first, listed_from), min(last, listed_until))
        )

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> Sequence[KisDailyRecord]:
        return self._records("adjusted", self.adjusted_price, instrument, start, end)

    def get_raw_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> Sequence[KisDailyRecord]:
        return self._records("raw", self.raw_price, instrument, start, end)

    def get_security_group(self, instrument: Instrument) -> str:
        self.group_calls.append(instrument.symbol)
        return "ST"

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


class IndexOnly:
    """원주가 조회가 없는 공급원(지금의 연결과 같은 모양).

    @doc: knowledge/semantic/design/Data.md#169-연결-쪽에-필요한-것
    """

    def __init__(self, history: FakeHistory) -> None:
        self.get_kospi_closes = history.get_kospi_closes
        self.get_kospi200_closes = history.get_kospi200_closes
        self.get_cd91_rates = history.get_cd91_rates


def seed_2020(tmp_path: Path) -> None:
    """2020-01-02부터의 자료가 이미 있는 데이터 폴더.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    raw = RawDailyBarStore(tmp_path)
    raw.replace_day(
        KR,
        NEW,
        [make_bar(A, NEW, "300"), make_bar(B, NEW, "400")],
        listed_shares={A: 1000, B: 2000},
    )
    AdjustedDailyBarStore(tmp_path).replace(
        KR,
        {
            A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "100"))],
            B: [AdjustedDay(day=NEW, bar=make_bar(B, NEW, "200"))],
        },
    )
    closes = IndexCloseStore(tmp_path)
    for name in ("KOSPI", "KOSPI200", "CD91"):
        closes.update(KR, name, {NEW: Decimal("2200")})
    SecurityGroupStore(tmp_path).update(KR, {"000001": "ST", "000002": "ST"})


def snapshot(tmp_path: Path) -> dict[str, bytes]:
    """2020년 연도 파일의 바이트. 앞쪽 채우기가 건드리지 않아야 한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    folder = tmp_path / "marketdata"
    return {
        str(path): path.read_bytes()
        for path in sorted(folder.glob("daily_*/KR/2020.parquet"))
    }


def backfiller(tmp_path: Path, **options: object) -> Backfiller:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    values: dict[str, object] = {
        "data_dir": tmp_path,
        "clock": lambda: SATURDAY,
        "sleep": lambda _: None,
        "first_day": FIRST,
    }
    values.update(options)
    return Backfiller(**values)  # type: ignore[arg-type]


def test_indexes_only_fill_an_empty_folder_from_2016(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일"""
    history = FakeHistory()
    result = backfiller(tmp_path, first_day=BACKFILL_FIRST_DAY).backfill_indexes(
        IndexOnly(history)
    )
    assert result.finished
    expected = weekdays(BACKFILL_FIRST_DAY, LAST)
    closes = IndexCloseStore(tmp_path)
    for name in ("KOSPI", "KOSPI200", "CD91"):
        assert list(closes.read(KR, name, date(2015, 1, 1), date(2021, 1, 1))) == expected
        assert result.added[name] == tuple(expected)
    # 공급원과 같은 크기의 창: 지수 50일, 금리 60일.
    assert history.names().count("KOSPI") == 30
    assert history.names().count("CD91") == 25
    assert not (tmp_path / "marketdata" / "daily_raw").exists()
    assert read_backfill_status(tmp_path, KR) is None


def test_indexes_leave_2020_values_and_resume_after_a_stop(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일"""
    seed_2020(tmp_path)
    history = FakeHistory()
    history.errors[("KOSPI200", date(2019, 11, 20))] = MarketDataError(
        "denied", kind=FailureKind.AUTH, code="EGW00103"
    )
    with pytest.raises(CollectionStopped):
        backfiller(tmp_path).backfill_indexes(history)
    closes = IndexCloseStore(tmp_path)
    assert closes.read(KR, "KOSPI", NEW, NEW) == {NEW: Decimal("2200")}
    assert max(closes.read(KR, "KOSPI200", FIRST, LAST)) == date(2019, 11, 19)

    history.errors.clear()
    history.calls.clear()
    result = backfiller(tmp_path).backfill_indexes(history)
    assert result.finished
    assert history.calls[0] == ("KOSPI200", date(2019, 11, 20), LAST)
    assert "KOSPI" not in history.names()
    for name in ("KOSPI", "KOSPI200", "CD91"):
        assert closes.read(KR, name, NEW, date(2020, 12, 31)) == {NEW: Decimal("2200")}
        assert list(closes.read(KR, name, FIRST, LAST)) == weekdays(FIRST, LAST)


def test_window_end_stops_and_the_next_run_resumes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#167-도는-때와-이어-받기"""
    history = FakeHistory()
    times = iter([SATURDAY, SATURDAY])
    late = backfiller(tmp_path, clock=lambda: next(times, WEEKDAY_NOON))
    result = late.backfill_indexes(history)
    assert not result.finished
    assert history.calls == [
        ("KOSPI", FIRST, date(2019, 11, 19)),
        ("KOSPI", date(2019, 11, 20), LAST),
    ]
    history.calls.clear()
    outside = backfiller(tmp_path, clock=lambda: WEEKDAY_NOON).backfill_indexes(history)
    assert not outside.finished
    assert history.calls == []
    assert backfiller(tmp_path).backfill_indexes(history).finished
    assert history.names() == ["KOSPI200", "KOSPI200", "CD91", "CD91"]


def test_window_rules() -> None:
    """@doc: knowledge/semantic/design/Data.md#167-도는-때와-이어-받기"""
    window = BackfillWindow()
    assert window.allows(datetime(2026, 12, 28, 23, 30, tzinfo=KR.timezone))
    assert window.allows(datetime(2026, 12, 29, 6, 59, tzinfo=KR.timezone))
    assert not window.allows(datetime(2026, 12, 29, 7, 0, tzinfo=KR.timezone))
    assert window.allows(SATURDAY)
    assert not BackfillWindow(weekends=False).allows(SATURDAY)
    assert BackfillWindow(start=time(9), end=time(10), weekends=False).allows(
        datetime(2026, 12, 28, 9, 30, tzinfo=KR.timezone)
    )
    with pytest.raises(ValueError):
        BackfillWindow(start=time(1), end=time(1))
    with pytest.raises(ValueError):
        Backfiller(data_dir=".", first_day=NEW)
    with pytest.raises(ValueError):
        Backfiller(data_dir=".", flush_every=0)


def test_stocks_fill_raw_and_adjusted_and_leave_2020_files(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가"""
    seed_2020(tmp_path)
    before = snapshot(tmp_path)
    history = FakeHistory()
    result = backfiller(tmp_path).backfill_stocks(history)

    assert result.finished and result.survivors_only
    assert result.done == (A, B)
    assert snapshot(tmp_path) == before
    raw = RawDailyBarStore(tmp_path)
    days = weekdays(FIRST, LAST)
    bars = raw.read_bars(KR, FIRST, NEW)
    assert [bar.close for bar in bars[A]] == [Decimal("300")] * (len(days) + 1)
    # 2020년 앞의 상장주식수는 비어 있다.
    assert raw.read_listed_shares(KR, FIRST, NEW) == {A: {NEW: 1000}, B: {NEW: 2000}}
    adjusted = AdjustedDailyBarStore(tmp_path).read_bars(KR, FIRST, NEW)
    assert [bar.start.date() for bar in adjusted[B]] == [*days, NEW]
    status = read_backfill_status(tmp_path, KR)
    assert status is not None and status.survivors_only and status.first_day == FIRST
    progress = BackfillProgressLog(tmp_path).read_symbols(KR)
    assert progress["000001"].state is BackfillState.DONE and progress["000001"].wrote_adjusted
    # 수정주가는 겹친 날(2020-01-02)까지 묻는다.
    assert ("adjusted:000001", FIRST, NEW) in history.calls
    assert ("raw:000001", FIRST, LAST) in history.calls
    assert history.group_calls == []

    history.calls.clear()
    again = backfiller(tmp_path).backfill_stocks(history)
    assert again.finished and history.calls == []


def test_mismatched_overlap_keeps_raw_but_not_adjusted(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가"""
    seed_2020(tmp_path)
    history = FakeHistory()
    history.adjusted_price[A] = "90"
    result = backfiller(tmp_path).backfill_stocks(history)
    assert result.unchecked == (A,) and result.done == (B,)
    adjusted = AdjustedDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST)
    assert A not in adjusted and B in adjusted
    assert A in RawDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST)
    # 확인하지 못한 종목은 다음 실행에서 다시 받는다.
    history.calls.clear()
    backfiller(tmp_path).backfill_stocks(history)
    assert {name for name in history.names()} == {"raw:000001", "adjusted:000001"}


def put_delisted(folder: Path, text: str, reasons: tuple[str, ...] = ()) -> None:
    """목록을 쓰고 덮은 기간을 적는다. reasons가 있으면 부분 목록이다.

    @doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록
    """
    listed = DelistedList(folder)
    path = listed.path(KR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    read = listed.read(KR)
    assert read is not None
    days = [entry.delisted_on for entry in read.entries]
    coverage = DelistedCoverage(
        first_delisted_on=min(days),
        last_delisted_on=max(days),
        partial=bool(reasons),
        reasons=reasons,
    )
    listed.write(KR, read.entries, coverage=coverage, replace=True, now=SATURDAY)


DELISTED_TEXT = (
    "symbol,delisted_on,name\n051170,2019-11-15,old\n000002,2019-12-01,reused\n"
    "000900,2015-06-01,too old\n"
)


def test_delisted_list_adds_instruments_and_clears_the_marker(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    seed_2020(tmp_path)
    put_delisted(tmp_path, DELISTED_TEXT)
    history = FakeHistory()
    result = backfiller(tmp_path).backfill_stocks(history)
    assert result.done == (A, B, C)
    assert not result.survivors_only
    status = read_backfill_status(tmp_path, KR)
    assert status is not None and not status.survivors_only and status.delisted_count == 3
    assert (status.first_delisted_on, status.last_delisted_on) == (
        date(2015, 6, 1),
        date(2019, 12, 1),
    )
    assert not status.delisted_partial
    bars = RawDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST)
    assert bars[C][-1].start.date() == date(2019, 11, 15)
    assert history.group_calls == ["051170"]
    assert SecurityGroupStore(tmp_path).read(KR)["051170"] == "ST"
    assert not any(name.endswith("000900") for name in history.names())


@pytest.mark.parametrize("reasons", [("no_delisting_in:2017",), None])
def test_partial_or_hand_written_list_keeps_the_marker(
    tmp_path: Path, reasons: tuple[str, ...] | None
) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    seed_2020(tmp_path)
    if reasons is None:
        # 손으로 쓴 목록에는 덮은 기간의 기록이 없다.
        path = DelistedList(tmp_path).path(KR)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DELISTED_TEXT, encoding="utf-8")
    else:
        put_delisted(tmp_path, DELISTED_TEXT, reasons)
    history = FakeHistory()
    result = backfiller(tmp_path).backfill_stocks(history)
    # 폐지 종목은 받지만 표시는 지우지 않는다.
    assert result.done == (A, B, C) and result.finished and result.survivors_only
    status = read_backfill_status(tmp_path, KR)
    assert status is not None and status.survivors_only and status.delisted_partial
    assert status.delisted_count == 3 and status.last_delisted_on == date(2019, 12, 1)


def test_failed_instrument_keeps_the_survivor_marker_and_resumes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    seed_2020(tmp_path)
    put_delisted(tmp_path, "symbol,delisted_on\n051170,2019-11-15\n")
    history = FakeHistory()
    history.errors[("051170", FIRST)] = MarketDataError(
        "no such", kind=FailureKind.INSTRUMENT, code="X"
    )
    result = backfiller(tmp_path, flush_every=1).backfill_stocks(history)
    assert result.failed == (C,) and result.done == (A, B)
    assert not result.finished and result.survivors_only
    assert read_backfill_status(tmp_path, KR).survivors_only  # type: ignore[union-attr]

    history.errors.clear()
    history.calls.clear()
    result = backfiller(tmp_path).backfill_stocks(history)
    assert result.done == (C,) and not result.survivors_only
    assert {name for name in history.names()} == {"raw:051170", "adjusted:051170"}


def test_window_end_between_instruments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#167-도는-때와-이어-받기"""
    seed_2020(tmp_path)
    history = FakeHistory()
    times = iter([SATURDAY, SATURDAY])
    result = backfiller(tmp_path, clock=lambda: next(times, WEEKDAY_NOON)).backfill_stocks(
        history
    )
    assert result.done == (A,) and not result.finished
    history.calls.clear()
    assert backfiller(tmp_path).backfill_stocks(history).done == (B,)
    assert not any(name.endswith("000001") for name in history.names())


def test_adjusted_wiped_by_the_daily_collector_is_fetched_again(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    seed_2020(tmp_path)
    history = FakeHistory()
    backfiller(tmp_path).backfill_stocks(history)
    # 일봉 수집기가 수정 기준이 바뀐 A의 전체 기간을 2020년부터 replace했다.
    AdjustedDailyBarStore(tmp_path).replace(
        KR, {A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "100"))]}
    )
    history.calls.clear()
    result = backfiller(tmp_path).backfill_stocks(history)
    assert result.done == (A,)
    assert A in AdjustedDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST)


def test_stocks_need_raw_prices_of_2020_01_02(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가"""
    with pytest.raises(ValueError):
        backfiller(tmp_path).backfill_stocks(FakeHistory())
    assert read_backfill_status(tmp_path, KR) is None


def test_command_exit_codes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1610-명령"""
    history = FakeHistory()
    base = ["--data-dir", str(tmp_path), "--token-path", str(tmp_path / "token.json")]
    base += ["--first-day", "2019-12-02", "--window", "00:00-23:59"]
    assert main(["indexes", *base], source_factory=lambda *_: IndexOnly(history)) == 0
    assert main(["stocks", *base], source_factory=lambda *_: IndexOnly(history)) == 2
    assert main(["stocks", *base], source_factory=lambda *_: history) == 2
    seed_2020(tmp_path)
    assert main(["stocks", *base], source_factory=lambda *_: history) == 0
    history.calls.clear()
    outside = ["indexes", *base[:4], "--first-day", "2019-01-02", "--window", "01:00-02:00"]
    assert main(outside, source_factory=lambda *_: history, clock=lambda: WEEKDAY_NOON) == 3
    assert history.calls == []


def test_daily_collector_does_not_see_backfilled_instruments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#161-흐름"""
    seed_2020(tmp_path)
    old = stock("000777")
    RawDailyBarStore(tmp_path).update_backfill(KR, {old: {LAST: make_bar(old, LAST, "1")}})
    history = FakeHistory()
    collector = DailyBarCollector(
        raw_source=history,  # type: ignore[arg-type]
        kis_source=history,  # type: ignore[arg-type]
        data_dir=tmp_path,
        clock=lambda: SATURDAY,
    )
    assert collector.collect_security_groups().collected == ()
    assert history.group_calls == []


def test_command_stops_with_2_when_a_key_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1610-명령"""

    def lookup(name: str) -> str:
        if name == "KIS_APP_SECRET":
            raise SecretNotFoundError(name)
        return "app-key-value"

    args = ["indexes", "--data-dir", str(tmp_path), "--token-path", str(tmp_path / "t.json")]
    code = main(args, source_factory=lambda path, gap: _live_source(path, gap, lookup))
    assert code == 2
    output = capsys.readouterr().out
    assert json.loads(output) == {"missing_key": "KIS_APP_SECRET"}
    assert "app-key-value" not in output


def test_empty_index_window_is_not_taken_as_received(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일"""
    history = FakeHistory()
    second = date(2019, 11, 20)
    history.closed |= {("KOSPI", day) for day in weekdays(second, LAST)}
    with pytest.raises(CollectionStopped) as caught:
        backfiller(tmp_path).backfill_indexes(history)
    assert caught.value.record.code == "EMPTY_WINDOW"
    progress = BackfillProgressLog(tmp_path).read_series(KR)
    assert progress["KOSPI"].through == date(2019, 11, 19)

    # 다음 실행은 빈 창부터 다시 묻는다.
    history.closed.clear()
    history.calls.clear()
    assert backfiller(tmp_path).backfill_indexes(history).finished
    assert history.calls[0] == ("KOSPI", second, LAST)


def test_short_closures_and_empty_rates_are_normal(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일"""
    history = FakeHistory()
    # 추석처럼 평일 며칠만 빈 날과, 값이 없는 금리 창은 멈추지 않는다.
    history.closed |= {("KOSPI200", day) for day in weekdays(date(2019, 12, 23), LAST)}
    history.closed |= {("CD91", day) for day in weekdays(date(2019, 11, 30), LAST)}
    result = backfiller(tmp_path, first_day=date(2019, 10, 1)).backfill_indexes(history)
    assert result.finished
    # 두 지수의 날이 다르면 알린다.
    assert result.mismatched_days == tuple(weekdays(date(2019, 12, 23), LAST))


def test_replace_during_the_fetch_is_seen_under_the_lock(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가"""
    seed_2020(tmp_path)
    history = FakeHistory()
    store = AdjustedDailyBarStore(tmp_path)
    # A를 받은 뒤, 쓰기 전에 매일 수집기가 A의 수정 기준을 바꿔 replace한다.
    history.on_call["raw:000002"] = lambda: store.replace(
        KR, {A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "110"))]}
    )
    result = backfiller(tmp_path).backfill_stocks(history)
    assert result.done == (B,) and result.unchecked == (A,)
    assert A not in store.read_bars(KR, FIRST, LAST)
    record = BackfillProgressLog(tmp_path).read_symbols(KR)["000001"]
    assert record.state is BackfillState.UNCHECKED and not record.wrote_adjusted


def test_short_last_index_window_is_widened(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일"""
    history = FakeHistory()
    first = date(2019, 11, 7)
    # 마지막 창(12-27~12-31)은 평일 3일뿐이다. 넓힌 창이 통째로 비면 멈춘다.
    history.closed |= {("KOSPI", day) for day in weekdays(date(2019, 11, 12), LAST)}
    with pytest.raises(CollectionStopped) as caught:
        backfiller(tmp_path, first_day=first).backfill_indexes(history)
    assert caught.value.record.code == "EMPTY_WINDOW"
    assert history.calls[-1] == ("KOSPI", date(2019, 11, 12), LAST)
    history.closed.clear()
    history.calls.clear()
    result = backfiller(tmp_path, first_day=first).backfill_indexes(history)
    assert result.finished
    assert history.calls[0] == ("KOSPI", date(2019, 11, 12), LAST)
    assert result.added["KOSPI"] == tuple(weekdays(date(2019, 12, 27), LAST))


def test_wrong_price_kind_stops(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가"""
    seed_2020(tmp_path)
    history = FakeHistory()
    history.raw_is_adjusted = True
    with pytest.raises(CollectionStopped) as caught:
        backfiller(tmp_path).backfill_stocks(history)
    assert caught.value.record.code == "WRONG_PRICE_KIND"
    assert RawDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST) == {}


def files_under(folder: Path) -> dict[str, bytes]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != ".lock"
    }


def test_merge_copy_into_operating_folder(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    copy, operating = tmp_path / "copy", tmp_path / "operating"
    seed_2020(copy)
    seed_2020(operating)
    path = DelistedList(copy).path(KR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("symbol,delisted_on\n051170,2019-11-15\n", encoding="utf-8")
    history = FakeHistory()
    backfiller(copy).backfill_stocks(history)
    backfiller(copy).backfill_indexes(history)
    # 운영 폴더의 A는 그사이 수정 기준이 바뀌었고, 지수 하루가 이미 있다.
    AdjustedDailyBarStore(operating).replace(
        KR, {A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "110"))]}
    )
    IndexCloseStore(operating).update(KR, "KOSPI", {LAST: Decimal("1999")})
    before = snapshot(operating)

    with pytest.raises(SystemExit):
        main(["merge", "--data-dir", str(operating)])
    code = main(["merge", "--source-dir", str(copy), "--data-dir", str(operating)])
    assert code == 0
    assert snapshot(operating) == before
    raw = RawDailyBarStore(operating).read_bars(KR, FIRST, LAST)
    assert set(raw) == {A, B, C}
    adjusted = AdjustedDailyBarStore(operating).read_bars(KR, FIRST, LAST)
    assert set(adjusted) == {B, C}
    closes = IndexCloseStore(operating).read(KR, "KOSPI", FIRST, LAST)
    assert closes[LAST] == Decimal("1999") and len(closes) == len(weekdays(FIRST, LAST))
    assert SecurityGroupStore(operating).read(KR)["051170"] == "ST"
    assert read_backfill_status(operating, KR) == read_backfill_status(copy, KR)
    records = BackfillProgressLog(operating).read_symbols(KR)
    assert records["000001"].state is BackfillState.UNCHECKED
    assert records["000002"].state is BackfillState.DONE

    files = files_under(operating)
    again = merge_backfill(copy, operating)
    assert files_under(operating) == files
    assert again.mismatched_symbols == ("000001",)
    assert again.index_added == {"KOSPI": 0, "KOSPI200": 0, "CD91": 0}


def test_merge_checks_the_basis_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    copy, operating = tmp_path / "copy", tmp_path / "operating"
    seed_2020(copy)
    seed_2020(operating)
    backfiller(copy).backfill_stocks(FakeHistory())
    # 견준 뒤 쓰기 전의 틈: 운영 폴더의 수정주가 잠금을 잡기 바로 앞에 저녁 수집이 B를 바꾼다.
    original = daily_bars.write_lock
    adjusted_folder = operating / "marketdata" / "daily_adjusted"
    fired: list[Path] = []

    @contextmanager
    def racing_lock(folder: Path, timeout: float | None = None) -> Iterator[None]:
        if not fired and Path(folder).is_relative_to(adjusted_folder):
            fired.append(folder)
            AdjustedDailyBarStore(operating).replace(
                KR, {B: [AdjustedDay(day=NEW, bar=make_bar(B, NEW, "120"))]}
            )
        with original(folder, timeout):
            yield

    monkeypatch.setattr(daily_bars, "write_lock", racing_lock)
    result = merge_backfill(copy, operating)
    assert fired
    assert result.mismatched_symbols == ("000002",)
    assert result.adjusted_symbols == ("000001",)
    adjusted = AdjustedDailyBarStore(operating).read_bars(KR, FIRST, LAST)
    assert set(adjusted) == {A}
    records = BackfillProgressLog(operating).read_symbols(KR)
    assert records["000002"].state is BackfillState.UNCHECKED
    assert records["000001"].state is BackfillState.DONE


def test_merge_refuses_a_copy_without_backfilled_data(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    copy, operating = tmp_path / "copy", tmp_path / "operating"
    seed_2020(copy)
    seed_2020(operating)
    files = files_under(operating)
    code = main(["merge", "--source-dir", str(copy), "--data-dir", str(operating)])
    assert code == 1
    assert files_under(operating) == files
    code = main(["merge", "--source-dir", str(tmp_path / "typo"), "--data-dir", str(operating)])
    assert code == 1
    assert files_under(operating) == files


class Stopped(Exception):
    """파일을 바꿔 넣는 자리에서 일부러 멈춘다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """


def stop_at(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """count번째 바꿔치기 쓰기에서 멈추게 한다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    original = files.write_atomically
    calls = [0]

    def write(path: Path, writer: Callable[[Path], None]) -> None:
        calls[0] += 1
        if calls[0] == count:
            raise Stopped(str(path))
        original(path, writer)

    for name, module in list(sys.modules.items()):
        if name.startswith("roboframework.") and getattr(module, "write_atomically", None) is original:
            monkeypatch.setattr(module, "write_atomically", write)


def claims_all_without_delisted(folder: Path) -> bool:
    """표시가 "다 있음"인데 폐지 종목의 자료나 목록이 없거나 일부이면 참이다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    status = read_backfill_status(folder, KR)
    if status is None or status.survivors_only:
        return False
    listed = DelistedList(folder).read(KR)
    if listed is None or listed.coverage.partial:
        return True
    raw = RawDailyBarStore(folder).read_bars(KR, FIRST, LAST)
    adjusted = AdjustedDailyBarStore(folder).read_bars(KR, FIRST, LAST)
    records = BackfillProgressLog(folder).read_symbols(KR)
    return not (C in raw and C in adjusted and C.symbol in records)


@pytest.mark.parametrize("again", [False, True], ids=["first", "again"])
def test_merge_stopped_anywhere_never_claims_all_delisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    copy, operating = tmp_path / "copy", tmp_path / "operating"
    seed_2020(copy)
    seed_2020(operating)
    put_delisted(copy, DELISTED_TEXT)
    history = FakeHistory()
    backfiller(copy).backfill_stocks(history)
    backfiller(copy).backfill_indexes(history)
    assert not read_backfill_status(copy, KR).survivors_only  # type: ignore[union-attr]
    if again:
        # 이미 "다 있음"인 폴더에 다시 합친다.
        merge_backfill(copy, operating, now=SATURDAY)
    count = 0
    while True:
        count += 1
        folder = tmp_path / f"run{count}"
        shutil.copytree(operating, folder)
        with monkeypatch.context() as patch:
            stop_at(patch, count)
            try:
                merge_backfill(copy, folder, now=SATURDAY)
            except Stopped:
                assert not claims_all_without_delisted(folder), count
                status = read_backfill_status(folder, KR)
                assert again or status is None or status.survivors_only, count
                continue
        break
    assert count > (5 if again else 10)
    assert read_backfill_status(folder, KR) == read_backfill_status(copy, KR)
    assert not claims_all_without_delisted(folder)


def test_merge_moves_the_delisted_list_so_stocks_keep_the_marker(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    copy, operating = tmp_path / "copy", tmp_path / "operating"
    seed_2020(copy)
    seed_2020(operating)
    put_delisted(copy, DELISTED_TEXT)
    history = FakeHistory()
    backfiller(copy).backfill_stocks(history)
    backfiller(copy).backfill_indexes(history)
    result = merge_backfill(copy, operating, now=SATURDAY)
    assert result.delisted_copied
    ours, theirs = DelistedList(operating).read(KR), DelistedList(copy).read(KR)
    assert ours == theirs and ours is not None and not ours.coverage.partial
    # 진짜 폴더에서 종목 채우기를 돌려도 표시가 되돌아가지 않는다.
    again = backfiller(operating).backfill_stocks(FakeHistory())
    assert again.finished and not again.survivors_only
    assert not read_backfill_status(operating, KR).survivors_only  # type: ignore[union-attr]
    # 운영 폴더의 목록이 다르면 앞의 것을 남기고 바꾼다.
    put_delisted(operating, "symbol,delisted_on\n051170,2019-11-15\n")
    assert merge_backfill(copy, operating, now=WEEKDAY_NOON).delisted_copied
    assert DelistedList(operating).read(KR) == theirs
    assert DelistedList(operating).path(KR).with_name("delisted.20261228T120000.csv").exists()
    assert not merge_backfill(copy, operating, now=WEEKDAY_NOON).delisted_copied
