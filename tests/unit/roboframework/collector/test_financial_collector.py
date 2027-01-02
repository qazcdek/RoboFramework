"""DART 분기 재무의 채우기와 날마다의 수집 시험. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#20-dart-분기-재무
"""

import dataclasses
import json
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector.failures import CollectionStopped
from roboframework.collector.financials import (
    FINANCIAL_SETTING,
    REFUSED_RETRY_LIMIT,
    REGULAR_DISCLOSURES_MARK,
    FinancialCollector,
    FinancialResult,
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
    FailureLog,
    FailureRecord,
    RawDailyBarStore,
    StopLog,
    StopRecord,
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


def _refusal() -> MarketDataError:
    return MarketDataError("refused", kind=FailureKind.UNKNOWN, code="error1.html")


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
        self.fiscal_months: dict[str, int] = {}
        self.bad_companies: set[str] = set()
        self.refused_companies: set[str] = set()
        self.refused_days: set[date] = set()
        self.refuses: Callable[[int, DartReport], bool] = lambda *_: False
        self.no_profile: set[str] = {GONE}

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
        if start in self.refused_days:
            raise _refusal()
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
        if self.refuses(business_year, report):
            raise _refusal()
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
        if corp_code in self.refused_companies:
            raise _refusal()
        if corp_code in self.bad_companies:
            raise MarketDataError("bad", kind=FailureKind.MALFORMED)
        if corp_code in self.no_profile:
            return None
        return DartCompany(
            corp_code=corp_code,
            corp_name="회사",
            stock_name="회사",
            stock_code=f"0000{corp_code[-2:]}",
            corp_class=DartCorpClass.KOSPI,
            industry_code="264",
            fiscal_month=self.fiscal_months.get(corp_code, 12),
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
    # 개황을 모르는 회사는 결산월을 정하기 전에 개황부터 받는다.
    assert source.asked[:2] == [("company", QUIET), ("accounts", ((QUIET,), 2026, DartReport.Q3))]
    # 끝에 개황이 없는 나머지 회사의 것을 받는다.
    assert source.asked[2:] == [("company", LISTED), ("company", GONE)]
    assert result.added == 1 and result.asked == 1 and result.days == 7
    assert result.companies == 3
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
    clock.now = NOW + timedelta(days=30)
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
    _fiscal(tmp_path, GONE, 12)
    result = _collector(tmp_path, source, _Clock(NOW)).daily()
    assert source.asked == [("accounts", ((LISTED,), 2026, DartReport.Q1))]
    assert result.odd_periods == 1


def _file(root: Path, *items: Disclosure) -> None:
    """공시를 저장하고 접수일까지 목록을 받은 것으로 적는다."""
    from roboframework.collector.disclosures import disclosure_row

    DisclosureStore(root).add(KR, [disclosure_row(item, NOW) for item in items])
    last = max(item.receipt_date for item in items)
    log = DisclosureDayLog(root)
    known = log.last_day(KR)
    assert known is not None
    days = [known + timedelta(days=n + 1) for n in range((last - known).days)]
    log.put(KR, [DisclosureDay(day=day, received=0, added=0, received_at=NOW) for day in days])


def test_daily_learns_the_fiscal_month_before_choosing_the_report(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    _file(
        tmp_path,
        _disclosure("20261224000001", QUIET, "분기보고서 (2026.09)", date(2026, 12, 24)),
    )
    source = _Source()
    source.fiscal_months[QUIET] = 6
    for corp in (LISTED, GONE):
        _fiscal(tmp_path, corp, 12)
    result = _collector(tmp_path, source, _Clock(NOW)).daily()
    # 12월 결산으로 보면 3분기지만 6월 결산이라 1분기다.
    assert source.asked == [("company", QUIET), ("accounts", ((QUIET,), 2026, DartReport.Q1))]
    assert result.companies == 1 and result.relabelled == 0


def test_all_learns_the_companies_before_asking_accounts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    argv = ["all", "--data-dir", str(tmp_path), "--first-year", "2025"]
    assert main(argv, source_factory=lambda: source, clock=_Clock(NOW), sleep=lambda _: None) == 0
    summary = json.loads(capsys.readouterr().out)
    assert list(summary) == ["disclosures", "companies", "accounts", "xbrl", "calls"]
    assert list(dict.fromkeys(source.names())) == ["list", "company", "accounts", "xbrl"]


def test_daily_refreshes_old_profiles_a_few_a_day_oldest_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    monkeypatch.setattr("roboframework.collector.financials.COMPANY_DAILY_REFRESH", 1)
    source = _Source()
    clock = _Clock(NOW)
    for corp in (QUIET, LISTED):
        _fiscal(tmp_path, corp, 12)
    asked = []
    for days in (29, 30, 31, 32):
        clock.now = NOW + timedelta(days=days)
        day = clock.now.date() - timedelta(days=1)
        _file(tmp_path, _disclosure(f"{day:%Y%m%d}000001", LISTED, "주요사항보고서", day))
        source.asked.clear()
        result = _collector(tmp_path, source, clock).daily()
        assert result.finished and result.companies == len(source.asked)
        asked.append(source.asked[:])
    # 개황이 없는 회사가 먼저고, 없다고 온 뒤에는 30일 동안 다시 묻지 않는다.
    assert asked == [[("company", GONE)], [("company", LISTED)], [("company", QUIET)], []]


def test_a_changed_fiscal_month_asks_the_skipped_reports_once(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    collector = _collector(tmp_path, source, clock)
    collector.collect_companies()
    collector.backfill_accounts()
    # 12월에서 9월로 결산월을 바꾼 회사의 사업보고서. 개황은 아직 앞의 값이다.
    receipt = "20261228000001"
    _file(tmp_path, _disclosure(receipt, QUIET, "사업보고서 (2026.09)", date(2026, 12, 28)))
    source.accounts[(2026, DartReport.ANNUAL)] = [
        _account(QUIET, receipt, 2026, DartReport.ANNUAL, 9)
    ]
    source.fiscal_months[QUIET] = 9
    clock.now = NOW + timedelta(days=3)
    source.asked.clear()
    skipped = _collector(tmp_path, source, clock).daily()
    assert skipped.odd_periods == 1 and set(source.names()) == {"xbrl"}

    clock.now = NOW + timedelta(days=31)
    _file(tmp_path, _disclosure("20270125000001", LISTED, "주요사항보고서", date(2027, 1, 25)))
    result = _collector(tmp_path, source, clock).daily()
    assert ("company", QUIET) in source.asked
    assert ("accounts", ((QUIET,), 2026, DartReport.ANNUAL)) in source.asked
    assert result.relabelled >= 1 and result.added == 1
    stored = FinancialStore(tmp_path).receipts(KR)
    assert stored[receipt] == (QUIET, 2026, DartReport.ANNUAL.value)

    # 다음 날에는 되풀이하지 않는다.
    clock.now = NOW + timedelta(days=32)
    _file(tmp_path, _disclosure("20270126000001", LISTED, "주요사항보고서", date(2027, 1, 26)))
    source.asked.clear()
    assert _collector(tmp_path, source, clock).daily().relabelled == 0
    assert source.asked == []


def test_a_fiscal_month_learned_after_the_backfill_is_asked_by_the_next_backfill(
    tmp_path: Path,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    receipt = "20260214000001"
    # 9월 결산의 1분기(2025.12). 결산월을 모를 때 이미 물었지만 없었다.
    _file(tmp_path, _disclosure(receipt, QUIET, "분기보고서 (2025.12)", date(2026, 2, 14)))
    _collector(tmp_path, source, clock).backfill_accounts()
    source.accounts[(2025, DartReport.Q1)] = [_account(QUIET, receipt, 2025, DartReport.Q1, 3)]
    source.fiscal_months[QUIET] = 9
    clock.now = NOW + timedelta(days=1)
    _collector(tmp_path, source, clock).collect_companies()
    clock.now = NOW + timedelta(days=2)
    source.asked.clear()
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert ("accounts", ((QUIET,), 2025, DartReport.Q1)) in source.asked
    assert result.relabelled == 1 and receipt in FinancialStore(tmp_path).receipts(KR)
    source.asked.clear()
    assert _collector(tmp_path, source, clock).backfill_accounts().calls == 0


def _later(root: Path, clock: _Clock, days: int, *more: Disclosure) -> None:
    """시계를 NOW의 days일 뒤로 옮기고 그 앞날까지 공시 목록을 받은 것으로 한다."""
    clock.now = NOW + timedelta(days=days)
    day = clock.now.date() - timedelta(days=1)
    _file(root, _disclosure(f"{day:%Y%m%d}000001", LISTED, "주요사항보고서", day), *more)


def test_a_reporter_whose_profile_always_fails_does_not_stop_the_days(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    source = _Source()
    source.bad_companies = {QUIET}
    clock = _Clock(NOW)
    for days in range(1, 6):
        day = NOW.date() + timedelta(days=days - 1)
        receipt = f"{day:%Y%m%d}000077"
        filing = _disclosure(receipt, QUIET, "분기보고서 (2026.09)", day)
        _later(tmp_path, clock, days, filing)
        source.accounts[(2026, DartReport.Q3)] = [
            _account(QUIET, receipt, 2026, DartReport.Q3, days)
        ]
        source.asked.clear()
        result = _collector(tmp_path, source, clock).daily()
        # 결산월을 끝내 모르면 12월로 보고 재무를 묻는다.
        assert result.finished and result.companies_failed == 1 and result.added == 1
        assert ("accounts", ((QUIET,), 2026, DartReport.Q3)) in source.asked
        assert FinancialStateLog(tmp_path).read(KR)["daily_through"] == day


def _many(root: Path, count: int) -> list[str]:
    """10일 앞부터 하루씩 뒤에 개황을 받은 회사들. 앞의 것이 오래되었다."""
    corps = [f"{n:08d}" for n in range(11, 11 + count)]
    for order, corp in enumerate(corps):
        profile = CompanyProfile(
            corp_code=corp,
            corp_name="회사",
            stock_code=f"0000{corp[-2:]}",
            corp_class="KOSPI",
            industry_code="264",
            fiscal_month=12,
            established=None,
        )
        CompanyStore(root).record(KR, [profile], NOW - timedelta(days=60 - order))
    return corps


@pytest.mark.parametrize("bad", ["malformed", "none"])
def test_failing_or_missing_profiles_do_not_take_the_daily_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    monkeypatch.setattr("roboframework.collector.financials.COMPANY_DAILY_REFRESH", 2)
    corps = _many(tmp_path, 6)
    for corp in (LISTED, QUIET, GONE):
        _fiscal(tmp_path, corp, 12)
    source = _Source()
    clock = _Clock(NOW)
    if bad == "malformed":
        source.bad_companies = {corps[0]}
        failing = corps[:1]
    else:
        # 하루 몫(2)만큼이 모두 없다고 온다.
        source.no_profile = set(corps[:2])
        failing = corps[:2]
    for days in range(1, 5):
        _later(tmp_path, clock, days)
        assert _collector(tmp_path, source, clock).daily().finished
    confirmed = CompanyStore(tmp_path).confirmed(KR)
    healthy = [corp for corp in corps if corp not in failing]
    assert all(confirmed[corp] >= NOW for corp in healthy)
    assert all(confirmed[corp] < NOW for corp in failing)


def test_all_goes_on_to_accounts_past_a_company_that_always_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    source = _Source()
    source.bad_companies = {LISTED}
    argv = ["all", "--data-dir", str(tmp_path), "--first-year", "2025"]
    options = {"source_factory": lambda: source, "clock": _Clock(NOW), "sleep": lambda _: None}
    assert main(argv, **options) == 0  # type: ignore[arg-type]
    summary = json.loads(capsys.readouterr().out)
    assert summary["companies"]["companies_failed"] == 1 and summary["accounts"]["added"] == 2

    # 셋이 처음으로 잇따라 실패하면 공급원의 문제로 보고 멈춘다. 다음 실행은 이들을 뒤로 돌리고 나아간다.
    other = tmp_path / "other"
    _world(other)
    source.bad_companies = {LISTED, QUIET, GONE}
    argv[2] = str(other)
    assert main(argv, **options) == 1  # type: ignore[arg-type]
    assert "accounts" not in json.loads(capsys.readouterr().out)
    assert main(argv, **options) == 0  # type: ignore[arg-type]
    assert json.loads(capsys.readouterr().out)["accounts"]["added"] == 2


@pytest.mark.parametrize(
    ("kind", "code"),
    [
        (FailureKind.TRANSIENT, "500"),
        (FailureKind.UNKNOWN, None),
    ],
)
@pytest.mark.parametrize("both", [False, True])
def test_a_receipt_that_always_fails_stops_two_days_and_is_then_passed(
    tmp_path: Path, kind: FailureKind, code: str | None, both: bool
) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    other, amended = "20250814000011", "20250920000012"
    _file(
        tmp_path,
        _disclosure(other, QUIET, "반기보고서 (2025.06)", date(2025, 8, 14)),
        _disclosure(amended, QUIET, "[기재정정]반기보고서 (2025.06)", date(2025, 9, 20)),
    )
    source.accounts[(2025, DartReport.HALF)].append(
        _account(QUIET, amended, 2025, DartReport.HALF, 9)
    )
    _collector(tmp_path, source, clock).collect_companies()
    _collector(tmp_path, source, clock).backfill_accounts()
    error = MarketDataError("down", kind=kind, code=code)
    source.xbrl[FIRST] = error
    if both:
        source.xbrl[other] = error
    alerts: list[StopRecord] = []

    def run() -> FinancialResult:
        source.asked.clear()
        return FinancialCollector(
            source=source,
            data_dir=tmp_path,
            clock=clock,
            sleep=lambda _: None,
            on_stop=alerts.append,
            first_year=2025,
        ).daily()

    stopped = 4 if both else 2
    for days in range(1, stopped + 5):
        _later(tmp_path, clock, days)
        alerts.clear()
        if days <= stopped:
            # 멈춘 날은 모두 알린다.
            with pytest.raises(CollectionStopped):
                run()
            assert len(alerts) == 1 and alerts[0].symbol in (FIRST, other)
            assert "daily_through" not in FinancialStateLog(tmp_path).read(KR)
        else:
            result = run()
            assert result.finished and result.deferred == 1 and alerts == []
            through = FinancialStateLog(tmp_path).read(KR)["daily_through"]
            assert through == clock.now.date() - timedelta(days=1)
        if days == 2 and not both:
            # 이튿날부터 다른 것을 먼저 묻는다.
            assert [value for name, value in source.asked if name == "xbrl"][:2] == [other, FIRST]
    # 풀리면 받고 기록을 지운다.
    source.xbrl[FIRST] = (_xbrl(FIRST, 100),)
    source.xbrl[other] = ()
    _later(tmp_path, clock, stopped + 5)
    assert run().deferred == 0
    assert FinancialStore(tmp_path).xbrl_outcomes(KR)[FIRST][0] == "found"
    assert FailureLog(tmp_path).read(KR, "dart_xbrl") == {}


def test_daily_asks_companies_that_were_never_reached(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    source = _Source()
    source.no_profile = set()
    corps = ["00000021", "00000022", "00000023"]
    new = "00000099"
    source.bad_companies = set(corps)
    clock = _Clock(NOW)
    day = date(2026, 12, 26)
    # 앞의 셋이 잇따라 실패해 네 번째 회사(6월 결산)는 묻지 못한다.
    filings = [
        _disclosure(f"202612260000{corp[-2:]}", corp, "분기보고서 (2026.09)", day)
        for corp in (*corps, new)
    ]
    source.fiscal_months[new] = 6
    _collector(tmp_path, source, clock).backfill_accounts()
    _later(tmp_path, clock, 1, *filings)
    receipt = f"202612260000{new[-2:]}"
    source.accounts[(2026, DartReport.Q1)] = [_account(new, receipt, 2026, DartReport.Q1, 5)]
    first = _collector(tmp_path, source, clock).daily()
    assert first.companies_failed >= 3
    _later(tmp_path, clock, 2)
    _collector(tmp_path, source, clock).daily()
    # 새 공시가 없어도 개황을 다시 묻고, 결산월을 알아 그 보고서를 받는다.
    assert CompanyStore(tmp_path).read(KR)[new].fiscal_month == 6
    assert receipt in FinancialStore(tmp_path).receipts(KR)


def test_a_known_company_failure_is_alerted_once(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#84-알림"""
    _world(tmp_path)
    source = _Source()
    source.bad_companies = {QUIET}
    clock = _Clock(NOW)
    stops: list[StopRecord] = []
    for days in range(1, 5):
        _later(tmp_path, clock, days)
        source.asked.clear()
        FinancialCollector(
            source=source,
            data_dir=tmp_path,
            clock=clock,
            sleep=lambda _: None,
            on_stop=stops.append,
            first_year=2025,
        ).daily()
        # 개황이 없다고 온 회사는 날마다 다시 묻지 않는다.
        assert (("company", GONE) in source.asked) == (days == 1)
    assert [stop.kind for stop in stops] == ["MALFORMED"]


def test_the_daily_limit_on_a_profile_still_stops(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    day = date(2026, 12, 26)
    _later(tmp_path, clock, 1, _disclosure("20261226000077", QUIET, "분기보고서 (2026.09)", day))
    source.fail_after = 0
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).daily()
    assert "daily_through" not in FinancialStateLog(tmp_path).read(KR)


def test_check_counts_reports_whose_last_edition_only_changes_attachments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#208-명령"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    none = financial_check(tmp_path, 2025, today=NOW.date())
    assert (none.attachment_latest, none.attachment_unasked, none.attachment_unknown) == (0, 0, ())

    # 물은 것보다 앞에 접수되었는데 앞 판이 왔다 / 물은 뒤에 접수되었다.
    old, late = "20250901000001", "20261227000001"
    _file(
        tmp_path,
        _disclosure(old, LISTED, "[첨부추가]분기보고서 (2025.03)", date(2025, 9, 1)),
        _disclosure(late, GONE, "[첨부정정]반기보고서 (2025.06)", date(2026, 12, 27)),
    )
    found = financial_check(tmp_path, 2025, today=NOW.date())
    assert (found.attachment_latest, found.attachment_unasked) == (2, 1)
    assert found.attachment_unknown == (old,)
    assert found.summary()["attachment_unknown"] == [old]

    # 공급원이 첨부정정의 접수번호를 주면 모름이 아니다.
    source.accounts[(2025, DartReport.HALF)] = [_account(GONE, late, 2025, DartReport.HALF, 7)]
    clock.now = NOW + timedelta(days=3)
    _collector(tmp_path, source, clock).backfill_accounts()
    again = financial_check(tmp_path, 2025, today=NOW.date())
    assert (again.attachment_latest, again.attachment_unasked) == (2, 0)
    assert again.attachment_unknown == (old,)

    # 본문까지 고친 판이 마지막이면 세지 않는다.
    _file(
        tmp_path,
        _disclosure(
            "20261228000001",
            LISTED,
            "[기재정정][첨부추가]분기보고서 (2025.03)",
            date(2026, 12, 28),
        ),
    )
    assert financial_check(tmp_path, 2025, today=NOW.date()).attachment_latest == 1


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


def test_a_refused_batch_is_left_for_the_next_run_and_the_rest_goes_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.refuses = lambda year, report: (year, report) == (2025, DartReport.Q1)
    waits: list[float] = []
    argv = ["all", "--data-dir", str(tmp_path), "--first-year", "2025"]

    def run() -> tuple[int, dict[str, dict[str, object]]]:
        source.asked.clear()
        code = main(argv, source_factory=lambda: source, clock=_Clock(NOW), sleep=waits.append)
        return code, json.loads(capsys.readouterr().out)

    code, summary = run()
    accounts = summary["accounts"]
    request = f"accounts 2025-11013 {LISTED}~{GONE} (3)"
    assert code == 4 and accounts["finished"] is False and accounts["refused"] == 1
    assert accounts["refused_requests"] == [request] and request in caplog.text
    # 나머지 여섯 보고서와 다음 단계는 그대로 돌고, 거절된 요청은 한 번만 보냈다.
    asked = [value for name, value in source.asked if name == "accounts"]
    assert len(asked) == len(set(asked)) == 7 and accounts["added"] == 1
    assert "xbrl" in summary and waits == []
    # 없음으로 적지 않았다.
    assert FinancialAskLog(tmp_path).read(KR, 2025, DartReport.Q1.value) == {}
    assert StopLog(tmp_path).read(KR, "dart_financial") is None

    # 다음 실행은 그 묶음만 다시 묻고 마친다.
    source.refuses = lambda *_: False
    code, summary = run()
    asked = [value for name, value in source.asked if name == "accounts"]
    assert code == 0 and summary["accounts"]["finished"] is True
    assert asked == [((LISTED, QUIET, GONE), 2025, DartReport.Q1)]
    assert AMENDED in FinancialStore(tmp_path).receipts(KR)
    assert FailureLog(tmp_path).read(KR, "dart_financial") == {}


def test_three_refused_batches_in_a_row_stop_the_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    # 사이에 성공이 끼면 셋이 거절되어도 이어 간다.
    refused = {(2025, DartReport.Q1), (2025, DartReport.Q3), (2026, DartReport.Q1)}
    source.refuses = lambda year, report: (year, report) in refused
    result = _collector(tmp_path, source, clock).backfill_accounts()
    assert result.refused == 3 and result.calls == 7 and not result.finished

    other = tmp_path / "other"
    _world(other)
    source.refuses = lambda *_: True
    source.asked.clear()
    alerts: list[StopRecord] = []

    def run() -> FinancialResult:
        return FinancialCollector(
            source=source,
            data_dir=other,
            clock=clock,
            sleep=lambda _: None,
            on_stop=alerts.append,
            first_year=2025,
        ).backfill_accounts()

    with pytest.raises(CollectionStopped) as stopped:
        run()
    assert stopped.value.reason == "UNKNOWN error1.html" and len(source.asked) == 3
    assert [alert.collector for alert in alerts] == ["dart_financial"]
    assert "거절" in alerts[0].action
    # 그날은 더 부르지 않고, 다음 날 다시 묻는다.
    clock.now = NOW + timedelta(hours=5)
    with pytest.raises(CollectionStopped):
        run()
    assert len(source.asked) == 3 and len(alerts) == 1
    clock.now = NOW + timedelta(days=1)
    source.refuses = lambda *_: False
    assert run().finished
    assert AMENDED in FinancialStore(other).receipts(KR)


def test_daily_looks_again_at_the_days_of_a_refused_batch(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.no_profile = set()
    clock = _Clock(NOW)
    receipt = "20261226000077"
    _later(
        tmp_path,
        clock,
        1,
        _disclosure(receipt, QUIET, "분기보고서 (2026.09)", date(2026, 12, 26)),
    )
    source.accounts[(2026, DartReport.Q3)] = [_account(QUIET, receipt, 2026, DartReport.Q3, 5)]
    source.refuses = lambda *_: True
    report = run_daily_financials(
        data_dir=tmp_path, enabled=True, source=source, clock=clock, sleep=lambda _: None
    )
    # 부르는 서비스가 결과로 안다.
    assert "stopped" not in report and report["result"]["finished"] is False
    assert report["result"]["refused"] == 1 and "out_of_budget" not in report["result"]
    assert "daily_through" not in FinancialStateLog(tmp_path).read(KR)
    _later(tmp_path, clock, 2)
    source.refuses = lambda *_: False
    assert _collector(tmp_path, source, clock).daily().finished
    assert receipt in FinancialStore(tmp_path).receipts(KR)
    assert FinancialStateLog(tmp_path).read(KR)["daily_through"] == date(2026, 12, 27)


def test_refused_receipts_and_companies_are_passed_every_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.xbrl[FIRST] = _refusal()
    source.refused_companies = {QUIET}
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    for days in range(1, 5):
        _later(tmp_path, clock, days)
        source.asked.clear()
        result = _collector(tmp_path, source, clock).daily()
        assert result.refused_requests == (f"xbrl {FIRST}", f"company {QUIET}")
        assert source.asked.count(("xbrl", FIRST)) == source.asked.count(("company", QUIET)) == 1
        through = FinancialStateLog(tmp_path).read(KR)["daily_through"]
        assert through == clock.now.date() - timedelta(days=1)
    # 결과로 적지 않아 풀리면 받는다.
    assert FIRST not in FinancialStore(tmp_path).xbrl_outcomes(KR)
    source.xbrl[FIRST] = (_xbrl(FIRST, 100),)
    source.refused_companies = set()
    _later(tmp_path, clock, 5)
    assert _collector(tmp_path, source, clock).daily().finished
    assert FIRST in FinancialStore(tmp_path).xbrl_outcomes(KR)


def test_three_companies_refused_for_the_first_time_stop_once(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.refused_companies = {LISTED, QUIET, GONE}
    clock = _Clock(NOW)
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).collect_companies()
    # 이미 거절된 것으로 아는 회사만 남으면 멈추지 않는다.
    clock.now = NOW + timedelta(days=1)
    result = _collector(tmp_path, source, clock).collect_companies()
    assert result.refused == result.companies_failed == 3 and not result.finished


def test_a_refused_disclosure_span_is_filled_by_the_next_run(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    _world(tmp_path)
    source = _Source()
    first = date(2019, 1, 1)
    second = first + timedelta(days=90)
    source.disclosures = [
        _disclosure("20190515000001", LISTED, "분기보고서 (2019.03)", date(2019, 5, 15)),
        _disclosure("20191114000001", LISTED, "분기보고서 (2019.09)", date(2019, 11, 14)),
    ]
    source.refused_days = {second}
    result = _collector(tmp_path, source, _Clock(NOW)).backfill_disclosures(first)
    assert not result.finished and result.refused == 1 and result.added == 1
    state = FinancialStateLog(tmp_path)
    assert state.read(KR)[REGULAR_DISCLOSURES_MARK] == second - timedelta(days=1)
    source.refused_days = set()
    again = _collector(tmp_path, source, _Clock(NOW)).backfill_disclosures(first)
    assert again.finished and again.added == 1
    assert state.read(KR)[REGULAR_DISCLOSURES_MARK] == date(2020, 1, 1)


def test_three_always_refused_batches_do_not_block_the_later_steps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.no_profile = set()
    clock = _Clock(NOW)
    bad = {(2025, DartReport.HALF), (2025, DartReport.Q3), (2025, DartReport.ANNUAL)}
    source.refuses = lambda year, report: (year, report) in bad
    argv = ["all", "--data-dir", str(tmp_path), "--first-year", "2025"]

    def run() -> tuple[int, dict[str, dict[str, object]]]:
        code = main(argv, source_factory=lambda: source, clock=clock, sleep=lambda _: None)
        return code, json.loads(capsys.readouterr().out)

    # 처음 거절되는 셋이 잇따르면 멈춘다.
    code, summary = run()
    assert code == 1 and "xbrl" not in summary
    for days in (1, 2):
        clock.now = NOW + timedelta(days=days)
        code, summary = run()
        assert code == 4 and summary["accounts"]["refused"] == 3
        assert summary["xbrl"]["finished"] is True
    assert FIRST in FinancialStore(tmp_path).xbrl_outcomes(KR)


def test_daily_passes_three_always_refused_batches(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    source.no_profile = set()
    clock = _Clock(NOW)
    _collector(tmp_path, source, clock).backfill_accounts()
    day = date(2026, 12, 26)
    names = ("분기보고서 (2026.03)", "반기보고서 (2026.06)", "분기보고서 (2026.09)")
    filings = [_disclosure(f"2026122600007{n}", QUIET, name, day) for n, name in enumerate(names)]
    _later(tmp_path, clock, 1, *filings)
    source.refuses = lambda *_: True
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, source, clock).daily()
    assert FIRST not in FinancialStore(tmp_path).xbrl_outcomes(KR)
    _later(tmp_path, clock, 2)
    result = _collector(tmp_path, source, clock).daily()
    # XBRL과 개황까지 돌았고, 못 받은 날은 다음에 다시 본다.
    assert result.refused == 3 and result.companies > 0
    assert FIRST in FinancialStore(tmp_path).xbrl_outcomes(KR)
    assert "daily_through" not in FinancialStateLog(tmp_path).read(KR)


@pytest.mark.parametrize("step", ["dart_financial", "dart_xbrl", "dart_company"])
def test_known_refusals_are_asked_again_up_to_a_daily_limit(tmp_path: Path, step: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집"""
    _world(tmp_path)
    source = _Source()
    clock = _Clock(NOW)
    corps = [f"000001{n:02d}" for n in range(REFUSED_RETRY_LIMIT + 5)]
    if step == "dart_company":
        # 종목코드를 달고 정기보고서를 낸 회사를 늘린다.
        filings = [
            _disclosure(f"202508140001{corp[-2:]}", corp, "반기보고서 (2025.06)", date(2025, 8, 14))
            for corp in corps
        ]
        _file(tmp_path, *filings)
        keys = corps
        source.refused_companies = set(corps)
    elif step == "dart_xbrl":
        rows = []
        for n, corp in enumerate(corps):
            first, amended = f"202508140001{n:02d}", f"202509200001{n:02d}"
            rows += [
                _disclosure(first, corp, "반기보고서 (2025.06)", date(2025, 8, 14)),
                _disclosure(amended, corp, "[기재정정]반기보고서 (2025.06)", date(2025, 9, 20)),
            ]
            source.accounts[(2025, DartReport.HALF)].append(
                _account(corp, amended, 2025, DartReport.HALF, 9)
            )
            source.xbrl[first] = _refusal()
        _file(tmp_path, *rows)
        _collector(tmp_path, source, clock).backfill_accounts()
        keys = [f"202508140001{n:02d}" for n in range(len(corps))]
    else:
        reports = (DartReport.Q1, DartReport.HALF, DartReport.Q3, DartReport.ANNUAL)
        keys = [f"{year}-{item.value}-{LISTED}" for year in range(2018, 2026) for item in reports]
        source.refuses = lambda year, _: year < 2026
    log = FailureLog(tmp_path)
    for n, key in enumerate(keys):
        moment = NOW - timedelta(days=2) + timedelta(minutes=n)
        log.put(KR, step, key, FailureRecord(failed_at=moment, reason="UNKNOWN error1.html"))

    def run() -> tuple[FinancialResult, int]:
        source.asked.clear()
        collector = FinancialCollector(
            source=source, data_dir=tmp_path, clock=clock, sleep=lambda _: None, first_year=2018
        )
        work = {
            "dart_financial": collector.backfill_accounts,
            "dart_xbrl": collector.backfill_xbrl,
            "dart_company": collector.collect_companies,
        }[step]
        result = work()
        return result, len(source.asked) - result.asked

    # 부른 것은 위 끝까지이고, 못 받은 것은 모두 결과에 남는다.
    result, refused = run()
    assert refused == REFUSED_RETRY_LIMIT and result.refused == len(keys)
    assert not result.finished
    # 같은 날의 다음 실행은 더 묻지 않고, 다음 날은 묻지 못한 것부터 묻는다.
    assert run()[1] == 0
    clock.now = NOW + timedelta(days=1)
    assert run()[1] == REFUSED_RETRY_LIMIT
    assert all(item.failed_at >= NOW for item in log.read(KR, step).values())
    # 풀리면 위 끝과 상관없이 모두 받는다.
    clock.now = NOW + timedelta(days=2)
    source.refuses = lambda *_: False
    source.refused_companies = set()
    source.xbrl = {}
    result, refused = run()
    assert result.finished and refused == 0
