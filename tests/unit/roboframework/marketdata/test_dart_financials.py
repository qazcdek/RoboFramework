"""DART 다중회사 주요계정(get_multi_accounts, dart_financials)을 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import json
import logging
import urllib.parse
from datetime import date
from typing import Any

import pytest

from roboframework.marketdata.dart import (
    DartApiError,
    DartAuthError,
    DartDisclosureSource,
    DartLimitError,
    main,
)
from roboframework.marketdata.dart_financials import (
    DartReport,
    DartStatement,
    DartStatementBasis,
    parse_amount,
)
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError

KEY = "0123456789abcdef0123456789ABCDEF01234567"
SAMSUNG = "00126380"
OTHER = "00164779"


def _row(**changes: object) -> dict[str, Any]:
    row: dict[str, Any] = {
        "rcept_no": "20180814001113",
        "bsns_year": "2018",
        "corp_code": SAMSUNG,
        "stock_code": "005930",
        "reprt_code": "11012",
        "account_nm": "유동자산",
        "fs_div": "CFS",
        "fs_nm": "연결재무제표",
        "sj_div": "BS",
        "sj_nm": "재무상태표",
        "thstrm_nm": "제 50 기반기말",
        "thstrm_dt": "2018.06.30 현재",
        "thstrm_amount": "156,976,839,000,000",
        "frmtrm_nm": "제 49 기말",
        "frmtrm_dt": "2017.12.31 현재",
        "frmtrm_amount": "146,982,464,000,000",
        "ord": "1",
        "currency": "KRW",
    }
    row.update(changes)
    return row


def _answer(rows: list[dict[str, Any]], status: str = "000") -> HttpResponse:
    body = {"status": status, "message": "정상", "list": rows}
    return HttpResponse(status=200, body=json.dumps(body, ensure_ascii=False).encode())


def _status(code: str, message: str = "오류", status: int = 200) -> HttpResponse:
    body = {"status": code, "message": message}
    return HttpResponse(status=status, body=json.dumps(body, ensure_ascii=False).encode())


class FakeDart:
    """응답을 차례로 주는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, *responses: HttpResponse) -> None:
        self.responses = list(responses)
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        return self.responses.pop(0)

    def query(self, index: int = 0) -> dict[str, str]:
        url = urllib.parse.urlsplit(self.requests[index].url)
        assert url.path == "/api/fnlttMultiAcnt.json"
        return dict(urllib.parse.parse_qsl(url.query))


def _source(*responses: HttpResponse) -> tuple[DartDisclosureSource, FakeDart]:
    fake = FakeDart(*responses)
    source = DartDisclosureSource(api_key=KEY, http=fake, monotonic=lambda: 0.0, sleep=lambda _: None)
    return source, fake


def test_request_and_fields() -> None:
    """요청 인자와 줄의 칸 대응. 전기 누적과 전전기가 없으면 빈 값이다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, fake = _source(
        _answer(
            [
                _row(),
                _row(
                    corp_code=OTHER,
                    stock_code=" ",
                    rcept_no="20180813000999",
                    fs_div="OFS",
                    sj_div="IS",
                    account_nm=" 매출액 ",
                    thstrm_amount="-1,234",
                    thstrm_add_amount="5678",
                    frmtrm_amount="-",
                    frmtrm_add_amount="",
                    ord="",
                    currency="USD",
                ),
            ]
        )
    )
    rows = source.get_multi_accounts([SAMSUNG, OTHER], 2018, DartReport.HALF)
    assert fake.query() == {
        "crtfc_key": KEY,
        "corp_code": f"{SAMSUNG},{OTHER}",
        "bsns_year": "2018",
        "reprt_code": "11012",
    }
    assert source.calls == 1
    first, second = rows
    assert first.corp_code == SAMSUNG and first.stock_code == "005930"
    assert first.receipt_no == "20180814001113"
    assert first.receipt_no_date == date(2018, 8, 14)
    assert first.business_year == 2018 and first.report is DartReport.HALF
    assert first.basis is DartStatementBasis.CONSOLIDATED
    assert first.statement is DartStatement.BALANCE_SHEET
    assert first.account_name == "유동자산"
    assert (first.current_name, first.current_period) == ("제 50 기반기말", "2018.06.30 현재")
    assert first.current_amount == 156_976_839_000_000
    assert first.current_cumulative_amount is None
    assert first.prior_amount == 146_982_464_000_000
    assert first.prior_cumulative_amount is None
    assert (first.before_prior_name, first.before_prior_period, first.before_prior_amount) == ("", "", None)
    assert first.order == 1 and first.currency == "KRW"
    assert second.stock_code is None
    assert second.basis is DartStatementBasis.SEPARATE
    assert second.statement is DartStatement.INCOME_STATEMENT
    assert second.account_name == " 매출액 "
    assert second.current_amount == -1234 and second.current_cumulative_amount == 5678
    assert second.prior_amount is None and second.prior_cumulative_amount is None
    assert second.order is None and second.currency == "USD"


def test_annual_report_has_before_prior() -> None:
    """사업보고서의 전전기 칸을 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    row = _row(
        reprt_code="11011",
        bfefrmtrm_nm="제 48 기말",
        bfefrmtrm_dt="2016.12.31 현재",
        bfefrmtrm_amount="141,429,704,000,000",
    )
    source, _ = _source(_answer([row]))
    (account,) = source.get_multi_accounts([SAMSUNG], 2018, DartReport.ANNUAL)
    assert account.before_prior_name == "제 48 기말"
    assert account.before_prior_amount == 141_429_704_000_000


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("0", 0),
        ("1,000", 1000),
        ("-12,345,678", -12_345_678),
        (" 42 ", 42),
        ("", None),
        ("  ", None),
        ("-", None),
    ],
)
def test_amount_forms(text: str, value: int | None) -> None:
    """쉼표, 음수, 빈 값과 '-'를 바르게 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    assert parse_amount(text) == value


@pytest.mark.parametrize("text", ["1,00", "12,3456", "1.5", "(1,000)", "1e5", "--1", "1,000원", ",100", "+5"])
def test_unknown_amount_forms_fail(text: str) -> None:
    """모르는 금액 모양은 버리지 않고 오류다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    with pytest.raises(ValueError):
        parse_amount(text)
    source, _ = _source(_answer([_row(thstrm_amount=text)]))
    with pytest.raises(MarketDataError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert caught.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    "changes",
    [
        {"corp_code": OTHER},
        {"bsns_year": "18"},
        {"bsns_year": ""},
        {"bsns_year": "2017", "thstrm_amount": "1.5"},
        {"bsns_year": "2017", "corp_code": OTHER},
        {"reprt_code": "11013"},
        {"fs_div": "XFS"},
        {"sj_div": "CF"},
        {"rcept_no": "2018081400111"},
        {"rcept_no": "20181314001113"},
        {"stock_code": "5930"},
        {"ord": "a"},
        {"account_nm": 3},
        {"frmtrm_amount": 100},
        {"thstrm_add_amount": "1.0"},
    ],
)
def test_bad_rows_are_malformed(changes: dict[str, object]) -> None:
    """물은 것과 다르거나 모양이 틀린 줄은 답 전체를 MALFORMED로 만든다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, _ = _source(_answer([_row(), _row(**changes)]))
    with pytest.raises(MarketDataError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert caught.value.kind is FailureKind.MALFORMED
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_rows_of_another_year_drop_only_that_receipt(caplog: pytest.LogCaptureFixture) -> None:
    """물은 해가 아닌 줄이 있는 (회사, 접수번호)만 통째로 버리고 경고한다. 다른 줄은 차례대로 남는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    mixed = "20260324000091"
    rows = [
        _row(corp_code=OTHER, rcept_no=mixed, bsns_year="2018"),
        _row(account_nm="유동자산"),
        _row(corp_code=OTHER, rcept_no=mixed, bsns_year="2019"),
        _row(corp_code=OTHER, rcept_no="20180813000999", account_nm="부채총계"),
        _row(account_nm="자본총계"),
    ]
    caplog.set_level(logging.WARNING)
    source, _ = _source(_answer(rows), _answer([rows[2]]))
    accounts = source.get_multi_accounts([SAMSUNG, OTHER], 2018, DartReport.HALF)
    assert [(item.corp_code, item.account_name) for item in accounts] == [
        (SAMSUNG, "유동자산"),
        (OTHER, "부채총계"),
        (SAMSUNG, "자본총계"),
    ]
    assert {item.business_year for item in accounts} == {2018}
    (record,) = caplog.records
    for part in ("asked=2018", "report=11012", f"corp={OTHER}", f"receipt={mixed}", "returned=2018,2019"):
        assert part in record.getMessage()
    assert KEY not in caplog.text
    # 온 줄이 모두 다른 해면 빈 결과다.
    assert source.get_multi_accounts([OTHER], 2018, DartReport.HALF) == ()
    assert len(caplog.records) == 2


@pytest.mark.parametrize("name", ["corp_code", "stock_code", "rcept_no", "account_nm", "thstrm_amount", "currency"])
def test_missing_required_field_is_malformed(name: str) -> None:
    """필수 칸이 없으면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    row = _row()
    del row[name]
    source, _ = _source(_answer([row]))
    with pytest.raises(MarketDataError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert caught.value.kind is FailureKind.MALFORMED


def test_list_not_array_is_malformed() -> None:
    """list가 배열이 아니면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    body = json.dumps({"status": "000", "message": "정상", "list": {}}).encode()
    source, _ = _source(HttpResponse(status=200, body=body))
    with pytest.raises(MarketDataError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert caught.value.kind is FailureKind.MALFORMED


def test_no_data_is_empty() -> None:
    """013은 빈 결과다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, _ = _source(_status("013", "조회된 데이타가 없습니다."))
    assert source.get_multi_accounts([SAMSUNG], 2015, DartReport.Q1) == ()


@pytest.mark.parametrize(
    ("code", "error", "kind"),
    [
        ("020", DartLimitError, FailureKind.DAILY_LIMIT),
        ("010", DartAuthError, FailureKind.AUTH),
        ("800", DartApiError, FailureKind.TRANSIENT),
        ("021", DartApiError, FailureKind.UNKNOWN),
        ("100", DartApiError, FailureKind.UNKNOWN),
    ],
)
def test_errors_use_dart_kinds(code: str, error: type[DartApiError], kind: FailureKind) -> None:
    """한도와 다른 오류는 기존 DART의 오류 종류다. 키는 글에 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, _ = _source(_status(code, f"오류 {KEY}"))
    with pytest.raises(error) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.Q3)
    assert caught.value.kind is kind and caught.value.code == code
    assert KEY not in str(caught.value)


def test_http_error_without_status_uses_http_kind() -> None:
    """코드가 없는 HTTP 오류는 HTTP 상태로 종류를 정한다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, _ = _source(HttpResponse(status=503, body=b"busy"))
    with pytest.raises(DartApiError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.Q3)
    assert caught.value.kind is FailureKind.TRANSIENT


@pytest.mark.parametrize(
    ("codes", "year", "report", "error"),
    [
        ("00126380", 2018, DartReport.Q1, TypeError),
        ([], 2018, DartReport.Q1, ValueError),
        ([f"{n:08d}" for n in range(101)], 2018, DartReport.Q1, ValueError),
        (["1263800"], 2018, DartReport.Q1, ValueError),
        ([SAMSUNG, SAMSUNG], 2018, DartReport.Q1, ValueError),
        ([SAMSUNG], 2014, DartReport.Q1, ValueError),
        ([SAMSUNG], True, DartReport.Q1, TypeError),
        ([SAMSUNG], "2018", DartReport.Q1, TypeError),
        ([SAMSUNG], 2018, "11013", TypeError),
    ],
)
def test_arguments_checked_before_calling(codes: Any, year: Any, report: Any, error: type[Exception]) -> None:
    """인자가 틀리면 HTTP를 부르지 않고 오류다. 100곳은 받는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, fake = _source()
    with pytest.raises(error):
        source.get_multi_accounts(codes, year, report)
    assert fake.requests == []
    full, fake = _source(_answer([]))
    assert full.get_multi_accounts([f"{n:08d}" for n in range(100)], 2015, DartReport.Q1) == ()
    assert len(fake.query()["corp_code"].split(",")) == 100


def test_commas_between_companies_are_sent_as_they_are() -> None:
    """고유번호 사이의 쉼표가 보낸 주소에 그대로 있고(`%2C`가 아님), 다른 값의 글자는 보통대로 바뀐다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    source, fake = _source(_answer([]), _answer([]))
    source.get_multi_accounts([SAMSUNG, OTHER], 2026, DartReport.Q1)
    assert fake.requests[0].url == (
        f"https://opendart.fss.or.kr/api/fnlttMultiAcnt.json?crtfc_key={KEY}"
        f"&corp_code={SAMSUNG},{OTHER}&bsns_year=2026&reprt_code=11013"
    )
    source._get("list.json", {"corp_code": "1,2&3", "other": "가,나&다 라"})
    assert fake.requests[1].url.endswith("&corp_code=1,2%263&other=%EA%B0%80%2C%EB%82%98%26%EB%8B%A4+%EB%9D%BC")


def test_key_not_in_repr_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    """키가 repr과 로그, 줄의 repr에 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    caplog.set_level(logging.DEBUG)
    source, fake = _source(_answer([_row()]))
    (account,) = source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert KEY not in repr(source) and KEY not in repr(account)
    assert KEY not in repr(fake.requests[0])
    assert KEY not in caplog.text


def test_main_accounts(capsys: pytest.CaptureFixture[str]) -> None:
    """확인 명령 accounts가 건수와 접수번호를 찍고 키는 찍지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    fake = FakeDart(_answer([_row(), _row(account_nm="자본총계")]))
    argv = ["accounts", "--corp-code", SAMSUNG, "--year", "2018", "--report", "HALF"]
    assert main(argv, lookup=lambda name: KEY, http=fake) == 0
    out = capsys.readouterr().out
    assert "accounts 2 calls 1" in out
    assert f"{SAMSUNG}:20180814001113" in out
    assert KEY not in out


def test_deep_json_is_malformed() -> None:
    """아주 깊은 JSON은 RecursionError가 아니라 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    body = b"[" * 200_000 + b"]" * 200_000
    source, _ = _source(HttpResponse(status=200, body=body))
    with pytest.raises(MarketDataError) as caught:
        source.get_multi_accounts([SAMSUNG], 2018, DartReport.HALF)
    assert caught.value.kind is FailureKind.MALFORMED
    assert caught.value.__cause__ is None and caught.value.__context__ is None
