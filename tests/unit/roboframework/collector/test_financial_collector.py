"""DART 분기 재무의 채우기와 날마다의 수집 시험. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#20-dart-분기-재무
"""

import dataclasses
import json
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector.failures import CollectionStopped
from roboframework.collector.financials import (
    FINANCIAL_SETTING,
    REGULAR_DISCLOSURES_MARK,
    FinancialCollector,
    financial_check,
    financial_universe,
    financials_setting,
    main,
    run_daily_financials,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.dart import (
    DartCompany,
    DartCorpClass,
    DartDisclosureType,
    Disclosure,
)
from roboframework.marketdata.dart_financials import (
    DartAccount,
    DartReport,
    DartStatement,
    DartStatementBasis,
)
from roboframework.marketdata.dart_xbrl import DartXbrlAccount, DartXbrlItem
from roboframework.storage import (
    CorpCodeRow,
    CorpCodeStore,
    DisclosureDay,
    DisclosureDayLog,
    DisclosureStore,
    RawDailyBarStore,
)
from roboframework.storage.financials import (
    CompanyProfile,
    CompanyStore,
    FinancialAskLog,
    FinancialStateLog,
    FinancialStore,
)

KR = Market.KR
NOW = datetime(2026, 12, 26, 10, tzinfo=KR.timezone)
LISTED = "00000001"
QUIET = "00000002"
GONE = "00000004"
FIRST = "20250515000001"
AMENDED = "20250620000002"
GONE_RECEIPT = "20250814000003"


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _disclosure(receipt: str, corp: str, name: str, day: date) -> Disclosure:
    return Disclosure(
        receipt_no=receipt,
        corp_code=corp,
        corp_class=DartCorpClass.KOSPI,
        corp_name=f"회사{corp[-1]}",
        stock_code=f"0000{corp[-2:]}",
        report_name=name,
        filer_name=f"회사{corp[-1]}",
        receipt_date=day,
    )


def _account(corp: str, receipt: str, year: int, report: DartReport, amount: int) -> DartAccount:
    return DartAccount(
        corp_code=corp,
        stock_code=f"0000{corp[-2:]}",
        receipt_no=receipt,
        receipt_no_date=date(int(receipt[:4]), int(receipt[4:6]), int(receipt[6:8])),
        business_year=year,
        report=report,
        basis=DartStatementBasis.CONSOLIDATED,
        statement=DartStatement.INCOME_STATEMENT,
        account_name="매출액",
        current_name="당기",
        current_period="",
        current_amount=amount,
        current_cumulative_amount=amount,
        prior_name="전기",
        prior_period="",
        prior_amount=None,
        prior_cumulative_amount=None,
        before_prior_name="",
        before_prior_period="",
        before_prior_amount=None,
        order=1,
        currency="KRW",
    )


def _xbrl(receipt: str, amount: int, days: int = 90) -> DartXbrlAccount:
    return DartXbrlAccount(
        receipt_no=receipt,
        report=DartReport.Q1,
        basis=DartStatementBasis.CONSOLIDATED,
        item=DartXbrlItem.REVENUE,
        period_end=date(2025, 3, 31),
        current_amount=amount,
        current_cumulative_amount=amount,
        currency="KRW",
        concept="ifrs-full_Revenue",
        current_start=date(2025, 1, 1),
        current_days=days,
        cumulative_start=date(2025, 1, 1),
        cumulative_days=days,
        report_length_ok=days >= 80,
        problem=None,
    )


class _Source:
    """주요계정, XBRL, 기업개황, 공시 목록을 주는 가짜 공급원. 부른 것을 적는다."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, object]] = []
        self.accounts: dict[tuple[int, DartReport], list[DartAccount]] = {
            (2025, DartReport.Q1): [
                _account(LISTED, AMENDED, 2025, DartReport.Q1, 120),
                _account(LISTED, AMENDED, 2025, DartReport.Q1, 120),
            ],
            (2025, DartReport.HALF): [_account(GONE, GONE_RECEIPT, 2025, DartReport.HALF, 7)],
        }
        self.xbrl: dict[str, Sequence[DartXbrlAccount] | MarketDataError] = {
            FIRST: (_xbrl(FIRST, 100),)
        }
        self.disclosures: list[Disclosure] = []
        self.fail_after: int | None = None

    @property
    def calls(self) -> int:
        return len(self.asked)

    def _ask(self, name: str, value: object) -> None:
        if self.fail_after is not None and len(self.asked) >= self.fail_after:
            raise MarketDataError("limit", kind=FailureKind.DAILY_LIMIT, code="020")
        self.asked.append((name, value))

    def list_disclosures(
        self, start: date, end: date, *, disclosure_type: DartDisclosureType | None = None
    ) -> tuple[Disclosure, ...]:
        self._ask("list", (start, end, disclosure_type))
        return tuple(
            item
            for item in self.disclosures
            if start <= item.receipt_date <= end
            and (disclosure_type is None or "보고서 (" in item.report_name)
        )

    def get_multi_accounts(
        self, corp_codes: Sequence[str], business_year: int, report: DartReport
    ) -> tuple[DartAccount, ...]:
        self._ask("accounts", (tuple(corp_codes), business_year, report))
        rows = self.accounts.get((business_year, report), [])
        return tuple(row for row in rows if row.corp_code in corp_codes)

    def get_xbrl_accounts(self, receipt_no: str, report: DartReport) -> Sequence[DartXbrlAccount]:
        self._ask("xbrl", receipt_no)
        found = self.xbrl.get(receipt_no, ())
        if isinstance(found, MarketDataError):
            raise found
        return found

    def get_company(self, corp_code: str) -> DartCompany | None:
        self._ask("company", corp_code)
        if corp_code == GONE:
            return None
        return DartCompany(
            corp_code=corp_code,
            corp_name="회사",
            stock_name="회사",
            stock_code=f"0000{corp_code[-2:]}",
            corp_class=DartCorpClass.KOSPI,
            industry_code="264",
            fiscal_month=12,
            established=None,
        )

    def names(self) -> list[str]:
        return [name for name, _ in self.asked]


def _world(root: Path) -> None:
    """고유번호 목록(종목코드가 있는 둘, 없는 하나)과 2025년의 정기보고서 공시 목록."""
    CorpCodeStore(root).write(
        KR,
        date(2026, 12, 20),
        [
            CorpCodeRow(
                corp_code=LISTED,
                corp_name="회사1",
                english_name=None,
                stock_code="000001",
                modify_date=date(2026, 1, 1),
            ),
            CorpCodeRow(
                corp_code=QUIET,
                corp_name="회사2",
                english_name=None,
                stock_code="000002",
                modify_date=date(2026, 1, 1),
            ),
            CorpCodeRow(
                corp_code="00000003",
                corp_name="비상장",
                english_name=None,
                stock_code=None,
                modify_date=date(2026, 1, 1),
            ),
        ],
    )
    received = NOW - timedelta(days=1)
    rows = [
        _disclosure(FIRST, LISTED, "분기보고서 (2025.03)", date(2025, 5, 15)),
        _disclosure(AMENDED, LISTED, "[기재정정]분기보고서 (2025.03)", date(2025, 6, 20)),
        _disclosure(GONE_RECEIPT, GONE, "반기보고서 (2025.06)", date(2025, 8, 14)),
    ]
    from roboframework.collector.disclosures import disclosure_row

    DisclosureStore(root).add(KR, [disclosure_row(item, received) for item in rows])
    DisclosureDayLog(root).put(
        KR,
        [
            DisclosureDay(
                day=date(2020, 1, 2) + timedelta(days=n), received=0, added=0, received_at=received
            )
            for n in range((date(2026, 12, 25) - date(2020, 1, 2)).days + 1)
        ],
    )


def _collector(root: Path, source: _Source, clock: _Clock, **kwargs: int) -> FinancialCollector:
    return FinancialCollector(
        source=source, data_dir=root, clock=clock, sleep=lambda _: None, first_year=2025, **kwargs
    )


def test_universe_adds_delisted_companies_from_periodic_reports(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    with pytest.raises(ValueError):
        financial_universe(tmp_path)
    _world(tmp_path)
    assert financial_universe(tmp_path) == (LISTED, QUIET, GONE)


def test_backfill_asks_each_report_once_and_records_absence(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#203-저장"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    result = _collector(tmp_path, source, clock).backfill_accounts()
    # 2025년 넷과 2026년 셋(사업보고서는 기간이 아직 끝나지 않음), 100곳씩 한 번.
    assert result.finished and result.calls == 7 and result.asked == 7
    assert result.added == 2 and result.duplicates == 1
    assert result.absent == 7 * 3 - 2
    asks = FinancialAskLog(tmp_path).read(KR, 2025, DartReport.Q1.value)
    assert {corp: found for corp, (_, found) in asks.items()} == {
        LISTED: True,
        QUIET: False,
        GONE: False,
    }
    store = FinancialStore(tmp_path)
    table = store.read_accounts(KR)
    assert table.column("receipt_no").to_pylist() == [AMENDED, GONE_RECEIPT]
    # 공시 목록의 접수일로 쓸 수 있는 때를 정한다.
    assert table.column("receipt_date").to_pylist() == [date(2025, 6, 20), date(2025, 8, 14)]
    # 물은 것은 다시 묻지 않는다.
    again = _collector(tmp_path, source, clock).backfill_accounts()
    assert again.calls == 0
    # 30일 뒤에는 아직 굳지 않은 기간의 없음과 새로 끝난 기간만 묻는다.
    clock.now = NOW + timedelta(days=31)
    source.asked.clear()
    later = _collector(tmp_path, source, clock).backfill_accounts()
    asked = sorted((year, report.value) for _, (_, year, report) in source.asked)
    assert asked == [(2026, DartReport.ANNUAL.value), (2026, DartReport.Q3.value)]
    assert later.calls == 2


def test_amended_reports_fetch_the_first_edition_from_xbrl(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    collector = _collector(tmp_path, source, clock)
    collector.backfill_accounts()
    source.asked.clear()
    result = collector.backfill_xbrl()
    assert source.asked == [("xbrl", FIRST)]
    assert result.added == 1 and result.rows == 1
    store = FinancialStore(tmp_path)
    before = datetime(2025, 6, 1, tzinfo=KR.timezone)
    assert store.current_editions(KR, available_by=before) == {
        (LISTED, 2025, DartReport.Q1.value): (FIRST, "xbrl")
    }
    xbrl = store.read_xbrl(KR, available_by=before)
    assert xbrl.column("current_amount").to_pylist() == [100]
    assert xbrl.column("current_comparable").to_pylist() == [True]
    after = datetime(2025, 9, 1, tzinfo=KR.timezone)
    assert store.current_editions(KR, available_by=after)[(LISTED, 2025, "11013")] == (
        AMENDED,
        "accounts",
    )
    source.asked.clear()
    assert _collector(tmp_path, source, clock).backfill_xbrl().calls == 0


def test_missing_and_rejected_xbrl_files_keep_the_reason(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    _world(tmp_path)
    source = _Source()
    source.xbrl = {FIRST: MarketDataError("bad zip", kind=FailureKind.MALFORMED)}
    collector = _collector(tmp_path, source, _Clock(NOW))
    collector.backfill_accounts()
    result = collector.backfill_xbrl()
    assert result.rejected == 1 and result.finished
    status, reason = FinancialStore(tmp_path).xbrl_outcomes(KR)[FIRST]
    assert status == "rejected" and reason is not None and "MALFORMED" in reason


def test_daily_limit_stops_and_the_next_day_resumes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.fail_after = 2
    clock = _Clock(NOW)
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).backfill_accounts()
    assert source.calls == 2
    # 같은 날에는 부르지 않는다.
    source.fail_after = None
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).backfill_accounts()
    assert source.calls == 2
    clock.now = NOW + timedelta(days=1)
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert result.finished and result.calls == 5


def test_call_budget_ends_the_run_and_the_next_run_continues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    argv = ["accounts", "--data-dir", str(tmp_path), "--max-calls", "3", "--first-year", "2025"]
    assert main(argv, source_factory=lambda: source, clock=clock, sleep=lambda _: None) == 3
    summary = json.loads(capsys.readouterr().out)
    assert summary["accounts"]["finished"] is False and summary["calls"] == 3
    argv[4] = "100"
    assert main(argv, source_factory=lambda: source, clock=clock, sleep=lambda _: None) == 0
    assert source.calls == 7
    empty = tmp_path / "empty"
    code = main(["accounts", "--data-dir", str(empty)], source_factory=lambda: source, clock=clock)
    assert code == 2


def test_daily_asks_only_companies_with_new_periodic_reports(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    from roboframework.collector.disclosures import disclosure_row

    receipt = "20261224000009"
    new = _disclosure(receipt, QUIET, "분기보고서 (2026.09)", date(2026, 12, 24))
    other = _disclosure("20261224000010", LISTED, "주요사항보고서", date(2026, 12, 24))
    DisclosureStore(tmp_path).add(KR, [disclosure_row(item, NOW) for item in (new, other)])
    source = _Source()
    source.accounts[(2026, DartReport.Q3)] = [_account(QUIET, receipt, 2026, DartReport.Q3, 5)]
    clock = _Clock(NOW)
    result = _collector(tmp_path, source, clock).daily()
    assert source.asked == [("accounts", ((QUIET,), 2026, DartReport.Q3))]
    assert result.added == 1 and result.days == 7
    assert FinancialStateLog(tmp_path).read(KR) == {"daily_through": date(2026, 12, 25)}
    source.asked.clear()
    assert _collector(tmp_path, source, clock).daily().calls == 0


def test_daily_financials_are_off_by_default(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    source = _Source()
    assert run_daily_financials(data_dir=tmp_path, enabled=False, source=source) == {
        "enabled": False
    }
    assert source.calls == 0
    assert financials_setting(None) is False
    assert financials_setting(" off ") is False
    assert financials_setting("on") is True
    with pytest.raises(ValueError):
        financials_setting("maybe")
    assert FINANCIAL_SETTING == "ROBOFRAMEWORK_DAILY_FINANCIALS"
    # 켜져 있어도 실패를 밖으로 내지 않는다(고유번호 목록이 없는 폴더).
    report = run_daily_financials(data_dir=tmp_path, enabled=True, source=source, clock=_Clock(NOW))
    assert report["enabled"] is True


def test_disclosure_backfill_fills_regular_reports_before_the_first_record(
    tmp_path: Path,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    _world(tmp_path)
    source = _Source()
    old = _disclosure("20191210000001", LISTED, "분기보고서 (2019.09)", date(2019, 12, 10))
    other = _disclosure("20191211000002", LISTED, "주요사항보고서", date(2019, 12, 11))
    source.disclosures = [old, other]
    collector = _collector(tmp_path, source, _Clock(NOW))
    result = collector.backfill_disclosures(first_day=date(2019, 9, 1))
    # 정기공시만 90일씩 묻는다.
    assert source.asked == [
        ("list", (date(2019, 9, 1), date(2019, 11, 29), DartDisclosureType.REGULAR)),
        ("list", (date(2019, 11, 30), date(2020, 1, 1), DartDisclosureType.REGULAR)),
    ]
    assert result.days == 123 and result.added == 1 and result.finished
    stored = DisclosureStore(tmp_path).read(KR, date(2019, 9, 1), date(2019, 12, 31))
    assert [item.receipt_no for item in stored] == [old.receipt_no]
    # 거른 목록이라 모든 공시를 받은 날로 적지 않는다.
    log = DisclosureDayLog(tmp_path).read(KR)
    assert min(log) == date(2020, 1, 2)
    assert FinancialStateLog(tmp_path).read(KR)[REGULAR_DISCLOSURES_MARK] == date(2020, 1, 1)
    source.asked.clear()
    assert collector.backfill_disclosures(first_day=date(2019, 9, 1)).calls == 0


def test_disclosure_backfill_resumes_after_the_budget(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    first = _collector(tmp_path, source, _Clock(NOW), max_calls=1)
    assert not first.backfill_disclosures(first_day=date(2019, 9, 1)).finished
    source.asked.clear()
    _collector(tmp_path, source, _Clock(NOW)).backfill_disclosures(first_day=date(2019, 9, 1))
    assert source.asked == [
        ("list", (date(2019, 11, 30), date(2020, 1, 1), DartDisclosureType.REGULAR))
    ]


def test_company_profiles_are_fetched_once_per_refresh(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    result = _collector(tmp_path, source, clock).collect_companies()
    assert result.asked == 3 and result.absent == 1 and result.added == 2
    source.asked.clear()
    assert _collector(tmp_path, source, clock).collect_companies().calls == 1  # 없던 회사만
    clock.now = NOW + timedelta(days=91)
    source.asked.clear()
    assert _collector(tmp_path, source, clock).collect_companies().calls == 3


def test_check_reports_counts_and_problems_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    source.accounts[(2025, DartReport.Q1)].append(
        _account(QUIET, "20250515000011", 2025, DartReport.Q1, 10)
    )
    source.accounts[(2025, DartReport.HALF)].append(
        _account(QUIET, "20250814000012", 2025, DartReport.HALF, 10)
    )
    source.accounts[(2025, DartReport.Q3)] = [
        dataclasses.replace(
            _account(QUIET, "20251114000013", 2025, DartReport.Q3, 10),
            current_cumulative_amount=31,
        )
    ]
    source.xbrl = {FIRST: (dataclasses.replace(_xbrl(FIRST, 100), concept="a+b"),)}
    clock = _Clock(NOW)
    collector = _collector(tmp_path, source, clock)
    collector.backfill_accounts()
    before = financial_check(tmp_path, first_year=2025)
    assert before.amended_without_first == (AMENDED,)
    collector.backfill_xbrl()
    files = sorted(path.stat().st_mtime_ns for path in tmp_path.rglob("*") if path.is_file())
    check = financial_check(tmp_path, first_year=2025)
    assert (
        sorted(path.stat().st_mtime_ns for path in tmp_path.rglob("*") if path.is_file()) == files
    )
    assert check.periods[(2025, DartReport.Q1.value)] == {
        "asked": 3,
        "found": 2,
        "none": 1,
        "companies": 2,
        "editions": 3,
    }
    assert check.amended_without_first == () and check.first_unavailable == ()
    assert check.several_editions == 1 and check.in_both == ()
    # 공시 목록에 없는 QUIET의 판 셋은 접수일을 모른다.
    assert check.unknown_receipt_date == 3
    assert check.joined_concepts == 1 and check.two_three_month_periods == 0
    assert check.quarters_checked == 1
    assert check.quarters_mismatched == ((QUIET, 2025, "CFS", "매출액"),)
    assert main(["check", "--data-dir", str(tmp_path), "--first-year", "2025"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["periods"]["2025-11013"]["editions"] == 3


def test_check_tells_rejected_first_editions_apart(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    source.xbrl = {FIRST: ()}
    collector = _collector(tmp_path, source, _Clock(NOW))
    collector.backfill_accounts()
    collector.backfill_xbrl()
    check = financial_check(tmp_path, first_year=2025)
    assert check.first_unavailable == (AMENDED,) and check.amended_without_first == ()


def _bar(symbol: str, day: date) -> Bar:
    return Bar(
        instrument=Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK),
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), KR.timezone),
        open=Decimal(100),
        high=Decimal(110),
        low=Decimal(90),
        close=Decimal(100),
        volume=Decimal(10),
    )


def test_disclosure_backfill_resumes_after_any_stop(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    _world(tmp_path)
    first_day = date(2019, 6, 1)
    every = [
        (date(2019, 6, 1), date(2019, 8, 29)),
        (date(2019, 8, 30), date(2019, 11, 27)),
        (date(2019, 11, 28), date(2020, 1, 1)),
    ]
    # 하루 한도로 멈추면 그날은 부르지 않고 다음 날 나머지를 받는다.
    source = _Source()
    source.fail_after = 1
    clock = _Clock(NOW)
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).backfill_disclosures(first_day=first_day)
    source.fail_after = None
    clock.now = NOW + timedelta(days=1)
    source.asked.clear()
    result = _collector(tmp_path, source, clock).backfill_disclosures(first_day=first_day)
    assert result.finished and [value[:2] for _, value in source.asked] == every[1:]

    # 강제 종료(어떤 예외든)로 멈춰도 다음 실행이 채운 날의 다음 날부터 끝날까지 받는다.
    other = tmp_path / "other"
    _world(other)
    crash = _Source()
    original = crash.list_disclosures

    def dying(start: date, end: date, **kwargs: object) -> tuple[Disclosure, ...]:
        if crash.calls >= 2:
            raise KeyboardInterrupt
        return original(start, end, **kwargs)  # type: ignore[arg-type]

    crash.list_disclosures = dying  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        _collector(other, crash, _Clock(NOW)).backfill_disclosures(first_day=first_day)
    resumed = _Source()
    again = _collector(other, resumed, _Clock(NOW)).backfill_disclosures(first_day=first_day)
    assert again.finished and [value[:2] for _, value in resumed.asked] == every[2:]
    # 끝날은 공시 목록의 받은 기록과 상관없이 고정이다.
    assert FinancialStateLog(other).read(KR)[REGULAR_DISCLOSURES_MARK] == date(2020, 1, 1)


def test_unknown_receipt_dates_use_the_next_trading_day_and_fill_later(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#205-읽기"""
    _world(tmp_path)
    raw = RawDailyBarStore(tmp_path)
    for day in (date(2025, 11, 13), date(2025, 11, 17), date(2025, 11, 18)):
        raw.replace_day(
            KR,
            day,
            [_bar("000002", day)],
            listed_shares={_bar("000002", day).instrument: 1_000},
        )
    receipt = "20251114000013"  # 금요일 접수번호, 다음 거래일은 월요일
    source = _Source()
    source.accounts[(2025, DartReport.Q3)] = [_account(QUIET, receipt, 2025, DartReport.Q3, 10)]
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    store = FinancialStore(tmp_path)
    row = store.read_accounts(KR, corp_codes=[QUIET], reports=["11014"])
    assert row.column("receipt_date").to_pylist() == [None]
    assert row.column("available_at").to_pylist()[0] == datetime(2025, 11, 18, tzinfo=KR.timezone)
    # 공시 목록에 나중에 들어오면 빈 접수일을 채운다.
    from roboframework.collector.disclosures import disclosure_row

    listed = _disclosure(receipt, QUIET, "분기보고서 (2025.09)", date(2025, 11, 14))
    DisclosureStore(tmp_path).add(KR, [disclosure_row(listed, NOW)])
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert result.dates_filled == 1
    row = store.read_accounts(KR, corp_codes=[QUIET], reports=["11014"])
    assert row.column("receipt_date").to_pylist() == [date(2025, 11, 14)]


def test_reports_behind_the_disclosure_list_are_asked_again(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    from roboframework.collector.disclosures import disclosure_row

    late = "20261227000099"
    filing = _disclosure(late, LISTED, "[기재정정]분기보고서 (2025.03)", date(2026, 12, 27))
    DisclosureStore(tmp_path).add(KR, [disclosure_row(filing, NOW)])
    key = (LISTED, 2025, DartReport.Q1.value)
    clock.now = NOW + timedelta(days=2)
    # 접수된 더 늦은 판을 아직 못 받았으면 모름이다.
    store = FinancialStore(tmp_path)
    current = store.current_editions(KR, available_by=clock.now)
    assert current[key] is None
    source.asked.clear()
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert source.asked == [("accounts", ((LISTED,), 2025, DartReport.Q1))]
    assert result.behind == 1
    # 공급원이 아직 앞 판을 주면 그날은 다시 묻지 않고, 다음 날부터 접수일 뒤 14일까지 하루에 한 번.
    source.asked.clear()
    _collector(tmp_path, source, clock).backfill_accounts()
    assert source.asked == []
    clock.now = NOW + timedelta(days=3)
    _collector(tmp_path, source, clock).backfill_accounts()
    assert source.asked == [("accounts", ((LISTED,), 2025, DartReport.Q1))]
    clock.now = NOW + timedelta(days=30)
    source.asked.clear()
    _collector(tmp_path, source, clock).backfill_accounts()
    assert ("accounts", ((LISTED,), 2025, DartReport.Q1)) not in source.asked
    # 창 안에서 공급원이 새 판을 주면 받는다.
    source.accounts[(2025, DartReport.Q1)] = [_account(LISTED, late, 2025, DartReport.Q1, 130)]
    clock.now = NOW + timedelta(days=4)
    _collector(tmp_path, source, clock).backfill_accounts()
    current = store.current_editions(KR, available_by=clock.now)
    assert current[key] == (late, "accounts")


def _fiscal(root: Path, corp: str, month: int) -> None:
    profile = CompanyProfile(
        corp_code=corp,
        corp_name="회사",
        stock_code=None,
        corp_class="KOSPI",
        industry_code=None,
        fiscal_month=month,
        established=None,
    )
    CompanyStore(root).record(KR, [profile], NOW)


def test_an_amendment_is_asked_when_the_stored_edition_is_not_listed(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    from roboframework.collector.disclosures import disclosure_row

    source = _Source()
    stored, amended = "20250515000011", "20250620000012"
    rows = source.accounts[(2025, DartReport.Q1)]
    rows.append(_account(QUIET, stored, 2025, DartReport.Q1, 10))
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    filing = _disclosure(amended, QUIET, "[기재정정]분기보고서 (2025.03)", date(2025, 6, 20))
    DisclosureStore(tmp_path).add(KR, [disclosure_row(filing, NOW)])
    clock.now = NOW + timedelta(days=1)
    store = FinancialStore(tmp_path)
    assert store.current_editions(KR, available_by=clock.now)[(QUIET, 2025, "11013")] is None
    rows[-1] = _account(QUIET, amended, 2025, DartReport.Q1, 12)
    # 정정이 접수되기 앞에 물은 것으로 둔다.
    before = datetime(2025, 6, 1, tzinfo=KR.timezone)
    FinancialAskLog(tmp_path).put(KR, 2025, "11013", {QUIET: True}, before)
    source.asked.clear()
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert source.asked == [("accounts", ((QUIET,), 2025, DartReport.Q1))] and result.behind == 1
    assert store.current_editions(KR, available_by=clock.now)[(QUIET, 2025, "11013")] == (
        amended,
        "accounts",
    )


def test_daily_asks_the_year_the_period_ends(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    from roboframework.collector.disclosures import disclosure_row

    _fiscal(tmp_path, LISTED, 6)
    _fiscal(tmp_path, QUIET, 12)
    day = date(2026, 12, 24)
    filings = [
        _disclosure("20261224000001", LISTED, "분기보고서 (2026.09)", day),
        # 결산월이 12월인데 6월에 끝난 사업보고서는 어느 보고서인지 모른다.
        _disclosure("20261224000002", QUIET, "사업보고서 (2026.06)", day),
    ]
    DisclosureStore(tmp_path).add(KR, [disclosure_row(item, NOW) for item in filings])
    source = _Source()
    result = _collector(tmp_path, source, _Clock(NOW)).daily()
    assert source.asked == [("accounts", ((LISTED,), 2026, DartReport.Q1))]
    assert result.odd_periods == 1


def test_check_gathers_the_quarters_of_a_fiscal_year(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    _fiscal(tmp_path, QUIET, 6)
    _fiscal(tmp_path, GONE, 6)
    source = _Source()
    # 6월 결산: 1분기 2025.09, 반기 2025.12, 3분기 2026.03이 한 회계연도다.
    source.accounts = {
        (2025, DartReport.Q1): [_account(QUIET, "20251114000011", 2025, DartReport.Q1, 10)],
        (2025, DartReport.HALF): [
            _account(QUIET, "20260214000012", 2025, DartReport.HALF, 10),
            _account(GONE, GONE_RECEIPT, 2025, DartReport.HALF, 7),
        ],
        (2026, DartReport.Q3): [
            dataclasses.replace(
                _account(QUIET, "20260515000013", 2026, DartReport.Q3, 10),
                current_cumulative_amount=30,
            )
        ],
    }
    _collector(tmp_path, source, _Clock(NOW)).backfill_accounts()
    check = financial_check(tmp_path, first_year=2025, today=NOW.date())
    assert check.quarters_checked == 1 and check.quarters_mismatched == ()
    # 목록의 반기보고서는 2025.06에 끝나 6월 결산의 반기(12월)와 맞지 않는다.
    assert check.odd_periods == ((GONE, 2025, "11012"),)


def test_check_looks_up_to_the_year_of_today(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    _collector(tmp_path, _Source(), _Clock(NOW)).backfill_accounts()
    check = financial_check(tmp_path, first_year=2025, today=NOW.date())
    assert (2026, "11013") in check.periods
    early = financial_check(tmp_path, first_year=2025, today=date(2025, 12, 31))
    assert (2026, "11013") not in early.periods
    argv = ["check", "--data-dir", str(tmp_path), "--first-year", "2025"]
    assert main(argv, clock=_Clock(datetime(2025, 12, 31, tzinfo=KR.timezone))) == 0
    assert "2026-11013" not in json.loads(capsys.readouterr().out)["periods"]


def test_rejected_xbrl_can_be_asked_again(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    source.xbrl = {FIRST: MarketDataError("bad", kind=FailureKind.MALFORMED)}
    collector = _collector(tmp_path, source, _Clock(NOW))
    collector.backfill_accounts()
    collector.backfill_xbrl()
    source.xbrl = {FIRST: (_xbrl(FIRST, 100),)}
    source.asked.clear()
    result = _collector(tmp_path, source, _Clock(NOW)).retry_xbrl()
    assert source.asked == [("xbrl", FIRST)] and result.rows == 1
    assert FinancialStore(tmp_path).xbrl_outcomes(KR)[FIRST] == ("found", None)
    check = financial_check(tmp_path, first_year=2025)
    assert check.unknown_fiscal_month == (LISTED, GONE)
    assert check.first_not_listed == ()
