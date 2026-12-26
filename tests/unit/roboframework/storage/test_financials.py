"""DART 분기 재무 저장소의 시험.

@doc: knowledge/semantic/design/Data.md#20-dart-분기-재무
"""

import dataclasses
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import DisclosureRow
from roboframework.storage.financials import (
    REPORT_CODES,
    AccountEdition,
    CompanyProfile,
    CompanyStore,
    FinancialAskLog,
    FinancialEdition,
    FinancialStateLog,
    FinancialStore,
    XbrlEdition,
    available_at,
    edition_groups,
    next_trading_day,
    parse_report_name,
    report_editions,
    report_kind,
    xbrl_comparable,
)

KR = Market.KR
CORP = "00126380"
Q1 = REPORT_CODES["Q1"]
HALF = REPORT_CODES["HALF"]
ANNUAL = REPORT_CODES["ANNUAL"]
FIRST = "20240515000001"
AMENDED = "20240620000002"
RECEIVED = datetime(2026, 12, 26, 3, tzinfo=UTC)


def _edition(
    receipt: str = FIRST,
    receipt_date: date | None = date(2024, 5, 15),
    *,
    report: str = Q1,
    corp: str = CORP,
    received_at: datetime = RECEIVED,
) -> FinancialEdition:
    return FinancialEdition(
        corp_code=corp,
        business_year=2024,
        report=report,
        receipt_no=receipt,
        receipt_date=receipt_date,
        received_at=received_at,
    )


def _row(amount: int | None = 100, *, name: str = "매출액") -> dict[str, object]:
    return {
        "stock_code": "005930",
        "basis": "CFS",
        "statement": "IS",
        "account_name": name,
        "current_name": "제 56 기 1분기",
        "current_period": "2024.01.01 ~ 2024.03.31",
        "current_amount": amount,
        "current_cumulative_amount": amount,
        "prior_name": "제 55 기 1분기",
        "prior_period": "2023.01.01 ~ 2023.03.31",
        "prior_amount": 90,
        "prior_cumulative_amount": 90,
        "before_prior_name": "",
        "before_prior_period": "",
        "before_prior_amount": None,
        "order": 1,
        "currency": "KRW",
    }


def _xbrl_row(amount: int | None = 80, *, days: int | None = 91) -> dict[str, object]:
    current, cumulative = xbrl_comparable(Q1, "REVENUE", days, days)
    return {
        "basis": "CFS",
        "item": "REVENUE",
        "period_end": date(2024, 3, 31),
        "current_amount": amount,
        "current_cumulative_amount": amount,
        "currency": "KRW",
        "concept": "dart_OperatingIncomeLoss+ifrs-full_ProfitLossFromOperatingActivities",
        "current_start": date(2024, 1, 1),
        "current_days": days,
        "cumulative_start": date(2024, 1, 1),
        "cumulative_days": days,
        "report_length_ok": True,
        "problem": None,
        "current_comparable": current,
        "cumulative_comparable": cumulative,
    }


def _disclosure(receipt: str, name: str, day: date, corp: str = CORP) -> DisclosureRow:
    return DisclosureRow(
        receipt_no=receipt,
        corp_code=corp,
        stock_code="005930",
        corp_name="삼성전자",
        report_name=name,
        filer_name="삼성전자",
        receipt_date=day,
        remarks="",
        market="KOSPI",
        available_at=datetime.combine(day + timedelta(days=1), datetime.min.time(), KR.timezone),
        received_at=RECEIVED,
    )


def test_editions_are_kept_once_and_duplicates_fold(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#203-저장"""
    store = FinancialStore(tmp_path)
    first = AccountEdition(edition=_edition(), rows=(_row(), _row(), _row(5, name="영업이익")))
    result = store.record_accounts(KR, [first])
    assert (result.added, result.rows, result.duplicates) == (1, 2, 1)
    # 같은 접수번호는 다시 적지 않고 처음 받은 줄과 시각을 둔다. 달랐으면 센다.
    later = _edition(received_at=RECEIVED + timedelta(days=1))
    again = store.record_accounts(KR, [AccountEdition(edition=later, rows=(_row(999),))])
    assert (again.added, again.same_receipt, again.differed) == (0, 1, 1)
    table = store.read_accounts(KR)
    assert sorted(table.column("current_amount").to_pylist()) == [5, 100]
    assert set(table.column("received_at").to_pylist()) == {RECEIVED}
    path = tmp_path / "marketdata/dart_financial/KR/accounts/2024" / f"{Q1}.parquet"
    assert path.exists()
    assert store.receipts(KR) == {FIRST: (CORP, 2024, Q1)}


def test_reading_gives_only_editions_filed_by_then(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#205-읽기"""
    store = FinancialStore(tmp_path)
    store.record_accounts(
        KR,
        [
            AccountEdition(edition=_edition(), rows=(_row(100),)),
            AccountEdition(edition=_edition(AMENDED, date(2024, 6, 20)), rows=(_row(120),)),
        ],
    )

    def amounts(moment: datetime) -> list[object]:
        return store.read_accounts(KR, available_by=moment).column("current_amount").to_pylist()

    # 접수일의 다음 날 0시부터 쓴다.
    assert amounts(datetime(2024, 5, 15, 23, tzinfo=KR.timezone)) == []
    assert amounts(datetime(2024, 5, 16, tzinfo=KR.timezone)) == [100]
    assert amounts(datetime(2024, 6, 20, 18, tzinfo=KR.timezone)) == [100]
    assert amounts(datetime(2024, 6, 21, tzinfo=KR.timezone)) == [120]
    assert store.read_accounts(KR, all_editions=True).num_rows == 2
    assert store.read_accounts(KR, as_of=RECEIVED - timedelta(seconds=1)).num_rows == 0
    assert store.read_accounts(KR, years=[2023]).num_rows == 0
    assert store.read_accounts(KR, corp_codes=["00000001"]).num_rows == 0


def test_unknown_receipt_dates_wait_for_the_next_trading_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#205-읽기"""
    assert available_at(date(2024, 5, 15), FIRST) == datetime(2024, 5, 16, tzinfo=KR.timezone)
    # 접수번호 날의 다음 거래일을 접수일로 보고 그다음 날부터.
    assert available_at(None, FIRST, date(2024, 5, 16)) == datetime(2024, 5, 17, tzinfo=KR.timezone)
    # 거래일도 모르면 연휴를 넘기게 늦춘다.
    assert available_at(None, FIRST) == datetime(2024, 5, 25, tzinfo=KR.timezone)
    days = [date(2024, 5, 14), date(2024, 5, 16), date(2024, 5, 20)]
    assert next_trading_day(date(2024, 5, 15), days) == date(2024, 5, 16)
    assert next_trading_day(date(2024, 5, 16), days) == date(2024, 5, 20)
    assert next_trading_day(date(2024, 5, 20), days) is None
    store = FinancialStore(tmp_path)
    edition = dataclasses.replace(
        _edition(receipt_date=None), assumed_receipt_date=date(2024, 5, 16)
    )
    store.record_accounts(KR, [AccountEdition(edition=edition, rows=(_row(),))])
    table = store.read_accounts(KR)
    assert table.column("receipt_date").to_pylist() == [None]
    assert table.column("available_at").to_pylist() == [
        datetime(2024, 5, 17, tzinfo=KR.timezone).astimezone(UTC)
    ]
    # 나중에 공시 목록으로 안 접수일은 빈 칸만 채운다.
    assert store.fill_receipt_dates(KR, {FIRST: date(2024, 5, 15), AMENDED: date(2024, 6, 1)}) == 1
    table = store.read_accounts(KR)
    assert table.column("receipt_date").to_pylist() == [date(2024, 5, 15)]
    assert table.column("available_at").to_pylist() == [
        datetime(2024, 5, 16, tzinfo=KR.timezone).astimezone(UTC)
    ]
    assert table.column("current_amount").to_pylist() == [100]
    assert store.fill_receipt_dates(KR, {FIRST: date(2024, 5, 14)}) == 0


def test_a_later_filed_edition_that_is_not_stored_is_unknown(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#205-읽기"""
    store = FinancialStore(tmp_path)
    store.record_accounts(KR, [AccountEdition(edition=_edition(), rows=(_row(100),))])
    groups = edition_groups(
        [
            _disclosure(FIRST, "분기보고서 (2024.03)", date(2024, 5, 15)),
            _disclosure(AMENDED, "[기재정정]분기보고서 (2024.03)", date(2024, 6, 20)),
        ]
    )
    key = (CORP, 2024, Q1)
    before = datetime(2024, 6, 1, tzinfo=KR.timezone)
    after = datetime(2024, 7, 1, tzinfo=KR.timezone)
    assert store.current_editions(KR, available_by=before, groups=groups) == {
        key: (FIRST, "accounts")
    }
    # 정정판이 접수되었는데 저장되지 않았으면 앞 판이 아니라 모름이다.
    assert store.current_editions(KR, available_by=after, groups=groups) == {key: None}
    assert store.current_editions(KR, available_by=after) == {key: (FIRST, "accounts")}
    store.record_accounts(
        KR, [AccountEdition(edition=_edition(AMENDED, date(2024, 6, 20)), rows=(_row(120),))]
    )
    assert store.current_editions(KR, available_by=after, groups=groups) == {
        key: (AMENDED, "accounts")
    }


def test_xbrl_first_edition_is_current_before_the_amendment(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#205-읽기"""
    store = FinancialStore(tmp_path)
    store.record_accounts(
        KR, [AccountEdition(edition=_edition(AMENDED, date(2024, 6, 20)), rows=(_row(120),))]
    )
    found = XbrlEdition(edition=_edition(), status="found", reason=None, rows=(_xbrl_row(),))
    result = store.record_xbrl(KR, [found])
    assert result.added == 1
    before = datetime(2024, 6, 1, tzinfo=KR.timezone)
    after = datetime(2024, 7, 1, tzinfo=KR.timezone)
    assert store.current_editions(KR, available_by=before) == {(CORP, 2024, Q1): (FIRST, "xbrl")}
    assert store.current_editions(KR, available_by=after) == {
        (CORP, 2024, Q1): (AMENDED, "accounts")
    }
    table = store.read_xbrl(KR, available_by=before)
    assert table.column("concept").to_pylist() == [
        "dart_OperatingIncomeLoss+ifrs-full_ProfitLossFromOperatingActivities"
    ]
    assert table.column("current_comparable").to_pylist() == [True]


def test_xbrl_files_that_are_missing_or_rejected_keep_the_reason(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#203-저장"""
    store = FinancialStore(tmp_path)
    missing = XbrlEdition(edition=_edition(), status="missing", reason="014", rows=())
    rejected = XbrlEdition(
        edition=_edition(AMENDED), status="rejected", reason="MALFORMED x", rows=()
    )
    result = store.record_xbrl(KR, [missing, rejected])
    assert result.added == 2 and result.rows == 0
    assert store.xbrl_outcomes(KR) == {
        FIRST: ("missing", "014"),
        AMENDED: ("rejected", "MALFORMED x"),
    }
    # 한 접수번호는 한 번만 적는다.
    store.record_xbrl(
        KR, [XbrlEdition(edition=_edition(), status="missing", reason="again", rows=())]
    )
    assert store.xbrl_outcomes(KR)[FIRST] == ("missing", "014")
    assert store.read_xbrl(KR).num_rows == 0
    with pytest.raises(ValueError):
        XbrlEdition(edition=_edition(), status="missing", reason=None, rows=(_xbrl_row(),))
    with pytest.raises(ValueError):
        XbrlEdition(edition=_edition(), status="lost", reason=None, rows=())


def test_short_periods_are_marked_not_comparable() -> None:
    """@doc: knowledge/semantic/design/Data.md#202-열"""
    assert xbrl_comparable(Q1, "REVENUE", 91, 91) == (True, True)
    assert xbrl_comparable(HALF, "REVENUE", 91, 182) == (True, True)
    assert xbrl_comparable(HALF, "REVENUE", 91, None) == (True, False)
    assert xbrl_comparable(HALF, "REVENUE", 91, 140) == (True, False)
    assert xbrl_comparable(ANNUAL, "NET_INCOME", 275, None) == (False, False)
    assert xbrl_comparable(ANNUAL, "NET_INCOME", 365, None) == (True, False)
    assert xbrl_comparable(Q1, "REVENUE", 40, 40) == (False, False)
    assert xbrl_comparable(Q1, "TOTAL_ASSETS", None, None) == (True, False)


def test_rows_are_checked() -> None:
    """@doc: knowledge/semantic/design/Data.md#202-열"""
    with pytest.raises(ValueError):
        AccountEdition(edition=_edition(), rows=({"stock_code": "005930"},))
    bad = _row()
    bad["current_amount"] = "100"
    with pytest.raises(TypeError):
        AccountEdition(edition=_edition(), rows=(bad,))
    wrong = _xbrl_row()
    wrong["report_length_ok"] = 1
    with pytest.raises(TypeError):
        XbrlEdition(edition=_edition(), status="found", reason=None, rows=(wrong,))
    with pytest.raises(ValueError):
        _edition("123")
    with pytest.raises(ValueError):
        _edition(report="99999")
    with pytest.raises(ValueError):
        FinancialEdition(
            corp_code=CORP,
            business_year=2024,
            report=Q1,
            receipt_no=FIRST,
            receipt_date=None,
            received_at=datetime(2026, 1, 1),
        )


def test_asked_companies_record_absence_until_found(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#203-저장"""
    log = FinancialAskLog(tmp_path)
    assert log.read(KR, 2024, Q1) == {}
    log.put(KR, 2024, Q1, {CORP: True, "00000002": False}, RECEIVED)
    later = RECEIVED + timedelta(days=40)
    log.put(KR, 2024, Q1, {CORP: False, "00000002": True}, later)
    assert log.read(KR, 2024, Q1) == {CORP: (later, True), "00000002": (later, True)}
    assert log.read(KR, 2024, HALF) == {}
    assert (tmp_path / f"marketdata/dart_financial/KR/asks/2024-{Q1}.json").exists()
    state = FinancialStateLog(tmp_path)
    state.put(KR, "daily_through", date(2026, 12, 24))
    assert state.read(KR) == {"daily_through": date(2026, 12, 24)}


def test_report_names_tell_first_and_amended_editions() -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    assert parse_report_name("분기보고서 (2024.03)") == ("분기보고서", 2024, 3, False)
    assert parse_report_name("[기재정정]사업보고서 (2023.12)") == ("사업보고서", 2023, 12, True)
    assert parse_report_name("[첨부추가][기재정정]반기보고서 (2024.06)") == (
        "반기보고서",
        2024,
        6,
        True,
    )
    assert parse_report_name("주요사항보고서(자기주식취득결정)") is None
    assert parse_report_name("분기보고서 (2024.13)") is None
    assert report_kind("분기보고서", 3) == Q1
    assert report_kind("분기보고서", 9) == REPORT_CODES["Q3"]
    assert report_kind("반기보고서", 6) == HALF
    assert report_kind("사업보고서", 12) == ANNUAL
    assert report_kind("사업보고서", 3) is None
    # 6월 결산 회사의 9월 분기보고서는 1분기다.
    assert report_kind("분기보고서", 9, fiscal_month=6) == Q1
    rows = [
        _disclosure("20240620000002", "[기재정정]분기보고서 (2024.03)", date(2024, 6, 20)),
        _disclosure("20240515000001", "분기보고서 (2024.03)", date(2024, 5, 15)),
        _disclosure("20240701000003", "[기재정정]분기보고서 (2024.03)", date(2024, 7, 1)),
        _disclosure("20240516000004", "주요사항보고서", date(2024, 5, 16)),
    ]
    editions = report_editions(rows)
    assert set(editions) == {"20240515000001", "20240620000002", "20240701000003"}
    assert [editions[key].sequence for key in sorted(editions)] == [0, 1, 2]
    assert not editions["20240515000001"].amended
    assert editions["20240701000003"].first_receipt_no == "20240515000001"


def test_company_profiles_keep_changes_with_the_time_received(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#206-기업개황"""
    store = CompanyStore(tmp_path)
    profile = CompanyProfile(
        corp_code=CORP,
        corp_name="삼성전자",
        stock_code="005930",
        corp_class="KOSPI",
        industry_code="264",
        fiscal_month=12,
        established=date(1969, 1, 13),
    )
    assert store.record(KR, [profile], RECEIVED) == 1
    later = RECEIVED + timedelta(days=100)
    assert store.record(KR, [profile], later) == 0
    assert store.confirmed(KR) == {CORP: later}
    changed = CompanyProfile(
        corp_code=CORP,
        corp_name="삼성전자",
        stock_code="005930",
        corp_class="KOSPI",
        industry_code="265",
        fiscal_month=12,
        established=date(1969, 1, 13),
    )
    final = later + timedelta(days=1)
    assert store.record(KR, [changed], final) == 1
    assert store.read(KR)[CORP].industry_code == "265"
    assert store.read(KR, as_of=later)[CORP].industry_code == "264"
    assert store.read(KR, as_of=RECEIVED - timedelta(days=1)) == {}
    with pytest.raises(ValueError):
        CompanyProfile(
            corp_code=CORP,
            corp_name="x",
            stock_code=None,
            corp_class="OTHER",
            industry_code=None,
            fiscal_month=13,
            established=None,
        )


def test_all_three_prefixes_follow_the_first_edition() -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    for prefix in ("[기재정정]", "[첨부정정]", "[첨부추가]"):
        rows = [
            _disclosure("20160330000001", "사업보고서 (2015.12)", date(2016, 3, 30)),
            _disclosure("20160405000002", f"{prefix}사업보고서 (2015.12)", date(2016, 4, 5)),
        ]
        editions = report_editions(rows)
        assert editions["20160330000001"].sequence == 0, prefix
        assert editions["20160405000002"].amended, prefix
        assert editions["20160405000002"].first_receipt_no == "20160330000001", prefix
    # 같은 날 앞말이 있는 판이 먼저 접수되어도 앞말이 없는 판이 처음 판이다.
    same_day = report_editions(
        [
            _disclosure("20160330000009", "사업보고서 (2015.12)", date(2016, 3, 30)),
            _disclosure("20160330000003", "[첨부추가]사업보고서 (2015.12)", date(2016, 3, 30)),
        ]
    )
    assert same_day["20160330000009"].sequence == 0
    # 정기보고서가 아닌 것은 뺀다.
    assert parse_report_name("소액공모법인결산서류 (2015.12)") is None
    assert parse_report_name("[첨부정정]소액공모법인결산서류 (2015.12)") is None


def test_retry_replaces_only_the_outcome(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#203-저장"""
    store = FinancialStore(tmp_path)
    store.record_xbrl(
        KR, [XbrlEdition(edition=_edition(), status="rejected", reason="MALFORMED", rows=())]
    )
    found = XbrlEdition(edition=_edition(), status="found", reason=None, rows=(_xbrl_row(),))
    result = store.record_xbrl(KR, [found], retry=True)
    assert result.added == 1
    assert store.xbrl_outcomes(KR) == {FIRST: ("found", None)}
    assert store.read_xbrl(KR).num_rows == 1


def test_first_edition_missing_from_the_list_is_marked() -> None:
    """@doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판"""
    editions = report_editions(
        [
            _disclosure(AMENDED, "[기재정정]분기보고서 (2024.03)", date(2024, 6, 20)),
            _disclosure("20240701000003", "[첨부추가]분기보고서 (2024.03)", date(2024, 7, 1)),
        ]
    )
    assert editions[AMENDED].sequence == 0 and not editions[AMENDED].first_listed
    assert not editions["20240701000003"].first_listed
