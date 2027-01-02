"""DART 공시 목록 수집기 테스트. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#145-수집기
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from roboframework.collector import (
    DISCLOSURE_FIRST_DAY,
    CollectionStopped,
    DisclosureCollector,
    collect_disclosures,
)
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.dart import (
    DartAuthError,
    DartCorpClass,
    DartCorpCode,
    DartLimitError,
    Disclosure,
)
from roboframework.storage import (
    CallCountLog,
    CorpCodeStore,
    DisclosureDayLog,
    DisclosureStore,
    StopLog,
    StopRecord,
)

KR = Market.KR
TODAY = date(2026, 12, 24)


def moment(day: date, hour: int = 6) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour), KR.timezone)


class FakeSource:
    """날짜마다 정해 둔 건수의 공시를 주는 가짜 DART.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, per_day: Callable[[date], int] = lambda day: 2) -> None:
        self.per_day = per_day
        self.asked: list[tuple[date, date]] = []
        self.errors: list[MarketDataError] = []
        self.corp_asked = 0
        self._calls = 0

    @property
    def calls(self) -> int:
        return self._calls

    def list_disclosures(self, start: date, end: date) -> tuple[Disclosure, ...]:
        self.asked.append((start, end))
        self._calls += 1
        if self.errors:
            raise self.errors.pop(0)
        result = []
        day = start
        while day <= end:
            for number in range(self.per_day(day)):
                result.append(item(day, number))
            day += timedelta(days=1)
        return tuple(result)

    def get_corp_codes(self) -> tuple[DartCorpCode, ...]:
        self.corp_asked += 1
        self._calls += 1
        return (
            DartCorpCode(
                corp_code="00126380",
                corp_name="삼성전자",
                english_name=None,
                stock_code="005930",
                modify_date=date(2026, 1, 2),
            ),
        )


def item(day: date, number: int) -> Disclosure:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Disclosure(
        receipt_no=f"{day:%Y%m%d}{number:06d}",
        corp_code="00126380",
        corp_class=DartCorpClass.KOSPI,
        corp_name="삼성전자",
        stock_code="005930",
        report_name="주요사항보고서",
        filer_name="삼성전자",
        receipt_date=day,
        remarks="유",
    )


class Setup:
    """가짜 시계와 공급원 위의 수집기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path, source: FakeSource | None = None) -> None:
        self.root = root
        self.source = source or FakeSource()
        self.now = moment(TODAY)
        self.notified: list[StopRecord] = []
        self.waits: list[float] = []

    def build(self, **options: object) -> DisclosureCollector:
        options.setdefault("first_day", TODAY - timedelta(days=7))
        return DisclosureCollector(
            source=self.source,
            data_dir=self.root,
            clock=lambda: self.now,
            sleep=self.waits.append,
            on_stop=self.notified.append,
            **options,  # type: ignore[arg-type]
        )


def test_first_run_takes_start_and_logs_every_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    weekday = FakeSource(lambda day: 0 if day.weekday() >= 5 else 3)
    setup = Setup(tmp_path, weekday)
    result = setup.build().collect(TODAY)
    start, end = TODAY - timedelta(days=7), TODAY - timedelta(days=1)
    assert setup.source.asked == [(start, end)]
    assert (result.start, result.end) == (start, end)
    assert len(result.days) == 7
    assert result.received == result.added == 15
    assert result.requests == 2 and result.corp_codes == 1
    log = DisclosureDayLog(tmp_path).read(KR)
    assert sorted(log) == [start + timedelta(days=n) for n in range(7)]
    saturday = date(2026, 12, 19)
    assert log[saturday].received == 0
    assert saturday not in DisclosureStore(tmp_path).days(KR)
    assert len(DisclosureStore(tmp_path).read(KR, start, end)) == 15
    assert CallCountLog(tmp_path).read(KR, "dart", TODAY) == 2


def test_resume_from_the_day_after_the_last_logged_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    setup.build(corp_code_every=None).collect(TODAY)
    setup.source.asked.clear()
    later = TODAY + timedelta(days=3)
    setup.now = moment(later)
    result = setup.build(first_day=date(2020, 1, 2), corp_code_every=None).collect(later)
    assert setup.source.asked == [(TODAY, later - timedelta(days=1))]
    assert result.added == 6
    setup.source.asked.clear()
    again = setup.build(corp_code_every=None).collect(later)
    assert setup.source.asked == [] and again.start is None and again.days == ()


def test_refetching_adds_no_duplicates(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    setup.build(corp_code_every=None).collect(TODAY)
    (tmp_path / "marketdata/disclosure_log/KR/days.json").unlink()
    result = setup.build(corp_code_every=None).collect(TODAY)
    assert result.received == 14 and result.added == 0
    start = TODAY - timedelta(days=7)
    assert len(DisclosureStore(tmp_path).read(KR, start, TODAY)) == 14


def test_long_range_is_split_into_spans_of_at_most_90_days(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path, FakeSource(lambda day: 1 if day.day == 1 else 0))
    first = date(2026, 1, 1)
    setup.build(first_day=first, corp_code_every=None).collect(TODAY)
    spans = setup.source.asked
    assert spans[0][0] == first and spans[-1][1] == TODAY - timedelta(days=1)
    assert all((end - start).days + 1 <= 90 for start, end in spans)
    assert all(b[0] == a[1] + timedelta(days=1) for a, b in zip(spans, spans[1:], strict=False))
    assert len(spans) == 4
    smaller = Setup(tmp_path / "small")
    smaller.build(first_day=TODAY - timedelta(days=10), max_days=3, corp_code_every=None).collect(
        TODAY
    )
    assert [(e - s).days + 1 for s, e in smaller.source.asked] == [3, 3, 3, 1]


def test_daily_limit_stops_and_resumes_next_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    first = TODAY - timedelta(days=10)
    collector = setup.build(first_day=first, max_days=4)
    calls = {"n": 0}
    original = setup.source.list_disclosures

    def limited(start: date, end: date) -> tuple[Disclosure, ...]:
        calls["n"] += 1
        if calls["n"] == 2:
            setup.source._calls += 1
            raise DartLimitError("limit", status=200, code="020", kind=FailureKind.DAILY_LIMIT)
        return original(start, end)

    setup.source.list_disclosures = limited  # type: ignore[method-assign]
    with pytest.raises(CollectionStopped) as stopped:
        collector.collect(TODAY)
    assert stopped.value.record.kind == FailureKind.DAILY_LIMIT
    assert len(setup.notified) == 1
    assert DisclosureDayLog(tmp_path).last_day(KR) == first + timedelta(days=3)
    assert setup.source.corp_asked == 0
    assert CallCountLog(tmp_path).read(KR, "dart", TODAY) == 2
    # 같은 날 다시 부르면 부르지 않고 멈춘다.
    with pytest.raises(CollectionStopped):
        setup.build(first_day=first, max_days=4).collect(TODAY)
    assert calls["n"] == 2
    # 다음 날 멈춘 구간부터 이어 받는다.
    setup.source.list_disclosures = original  # type: ignore[method-assign]
    setup.source.asked.clear()
    tomorrow = TODAY + timedelta(days=1)
    setup.now = moment(tomorrow, 0) + timedelta(minutes=5)
    result = setup.build(first_day=first, max_days=4, corp_code_every=None).collect(tomorrow)
    assert setup.source.asked[0][0] == first + timedelta(days=4)
    assert result.end == TODAY
    assert StopLog(tmp_path).read(KR, "dart_disclosure").is_open is False


def test_auth_error_stops_and_keeps_logged_spans(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    first = TODAY - timedelta(days=6)
    collector = setup.build(first_day=first, max_days=3)
    original = setup.source.list_disclosures
    count = {"n": 0}

    def failing(start: date, end: date) -> tuple[Disclosure, ...]:
        count["n"] += 1
        if count["n"] == 2:
            raise DartAuthError("auth", status=200, code="010", kind=FailureKind.AUTH)
        return original(start, end)

    setup.source.list_disclosures = failing  # type: ignore[method-assign]
    with pytest.raises(CollectionStopped):
        collector.collect(TODAY)
    assert DisclosureDayLog(tmp_path).last_day(KR) == first + timedelta(days=2)


def test_not_ready_retries_once_then_ends_the_run(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    changing = MarketDataError("changed", kind=FailureKind.NOT_READY)
    setup.source.errors = [changing]
    result = setup.build().collect(TODAY)
    assert len(setup.source.asked) == 2 and not result.not_ready and result.added == 14
    other = Setup(tmp_path / "other")
    other.source.errors = [changing, changing]
    result = other.build().collect(TODAY)
    assert result.not_ready and result.days == () and result.corp_codes is None
    assert DisclosureDayLog(tmp_path / "other").last_day(KR) is None
    assert other.notified == []


def test_transient_errors_are_retried(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    setup.source.errors = [MarketDataError("down", kind=FailureKind.TRANSIENT)]
    result = setup.build(corp_code_every=None).collect(TODAY)
    assert result.added == 14 and setup.waits == [5]


def test_corp_codes_are_taken_when_older_than_the_interval(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    setup.build().collect(TODAY)
    assert setup.source.corp_asked == 1
    assert CorpCodeStore(tmp_path).days(KR) == (TODAY,)
    for offset, expected in ((6, 1), (7, 2)):
        day = TODAY + timedelta(days=offset)
        setup.now = moment(day)
        setup.build().collect(day)
        assert setup.source.corp_asked == expected
    assert CorpCodeStore(tmp_path).days(KR) == (TODAY, TODAY + timedelta(days=7))


def test_nothing_to_take_when_start_is_today(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    result = setup.build(first_day=TODAY, corp_code_every=None).collect(TODAY)
    assert setup.source.asked == [] and result.start is None and result.requests == 0
    assert CallCountLog(tmp_path).read(KR, "dart", TODAY) == 0


def test_arguments_are_checked(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    setup = Setup(tmp_path)
    for bad in (0, 91):
        with pytest.raises(ValueError):
            setup.build(max_days=bad)
    with pytest.raises(TypeError):
        setup.build().collect(datetime(2026, 12, 24))  # type: ignore[arg-type]


def test_collect_disclosures_entry(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#145-수집기"""
    source = FakeSource()
    result = collect_disclosures(
        tmp_path, TODAY, source=source, start=TODAY - timedelta(days=2), corp_code_every=None
    )
    assert source.asked == [(TODAY - timedelta(days=2), TODAY - timedelta(days=1))]
    assert result.added == 4
    assert DISCLOSURE_FIRST_DAY == date(2020, 1, 2)


def test_a_refused_request_is_sent_once_and_stops(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    setup = Setup(tmp_path)
    refusal = MarketDataError("refused", kind=FailureKind.UNKNOWN, code="error1.html")
    setup.source.errors = [refusal, refusal]
    for count in (1, 2):
        with pytest.raises(CollectionStopped) as stopped:
            setup.build().collect(TODAY)
        # 실행마다 한 번만 부르고, 알림은 그날 한 번이다.
        assert len(setup.source.asked) == count and setup.waits == []
        assert len(setup.notified) == 1 and setup.source.corp_asked == 0
    assert stopped.value.reason == "UNKNOWN error1.html"
    assert DisclosureDayLog(tmp_path).last_day(KR) is None
    # 같은 날이라도 풀렸으면 다음 실행이 받는다.
    assert len(setup.build().collect(TODAY).days) == 7
    assert StopLog(tmp_path).read(KR, "dart_disclosure").is_open is False
