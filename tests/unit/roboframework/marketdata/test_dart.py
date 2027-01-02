"""DART 공시 목록 연결 roboframework.marketdata.dart를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import io
import json
import logging
import urllib.parse
import zipfile
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.marketdata.dart_financials import DartReport
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.marketdata.dart import (
    DartApiError,
    DartAuthError,
    DartCorpClass,
    DartCorpCode,
    DartDisclosureSource,
    DartDisclosureType,
    DartLimitError,
    Disclosure,
    main,
    stock_code_map,
)

KEY = "0123456789abcdef0123456789ABCDEF01234567"
DAY = date(2026, 12, 23)
KST = Market.KR.timezone


def _row(number: int, corp_cls: str = "Y", **changes: object) -> dict[str, Any]:
    row: dict[str, Any] = {
        "corp_code": "00126380",
        "corp_name": "삼성전자",
        "stock_code": "005930",
        "corp_cls": corp_cls,
        "report_nm": "[기재정정]주요사항보고서(자기주식취득결정)",
        "rcept_no": f"20261223{number:06d}",
        "flr_nm": "삼성전자",
        "rcept_dt": "20261223",
        "rm": "유",
    }
    row.update(changes)
    return row


def _page(rows: list[dict[str, Any]], page: int, total: int, pages: int) -> HttpResponse:
    body = {
        "status": "000",
        "message": "정상",
        "page_no": page,
        "page_count": 100,
        "total_count": total,
        "total_page": pages,
        "list": rows,
    }
    return HttpResponse(status=200, body=json.dumps(body, ensure_ascii=False).encode())


def _status(code: str, message: str = "오류", status: int = 200) -> HttpResponse:
    body = {"status": code, "message": message}
    return HttpResponse(status=status, body=json.dumps(body, ensure_ascii=False).encode())


def _zip(xml: str, name: str = "CORPCODE.xml") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, xml)
    return buffer.getvalue()


_CORP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<result>
  <list>
    <corp_code>00126380</corp_code>
    <corp_name>삼성전자</corp_name>
    <corp_eng_name>SAMSUNG ELECTRONICS CO,.LTD</corp_eng_name>
    <stock_code>005930</stock_code>
    <modify_date>20251201</modify_date>
  </list>
  <list>
    <corp_code>00434003</corp_code>
    <corp_name>다코</corp_name>
    <corp_eng_name></corp_eng_name>
    <stock_code> </stock_code>
    <modify_date>20170630</modify_date>
  </list>
</result>
"""


class FakeDart:
    """DART 오픈API를 흉내 내는 가짜 HTTP. 응답을 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, *responses: HttpResponse | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def queries(self) -> list[dict[str, str]]:
        return [
            dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.url).query))
            for r in self.requests
        ]


@pytest.fixture
def make_source() -> Callable[..., tuple[DartDisclosureSource, FakeDart]]:
    """가짜 응답들로 연결을 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def make(*responses: HttpResponse | Exception) -> tuple[DartDisclosureSource, FakeDart]:
        fake = FakeDart(*responses)
        source = DartDisclosureSource(
            api_key=KEY, http=fake, monotonic=lambda: 0.0, sleep=lambda _: None
        )
        return source, fake

    return make


@pytest.mark.parametrize(
    ("key", "error"),
    [(KEY[:-1], ValueError), (KEY + "0", ValueError), (KEY[:-1] + "%", ValueError), (5, TypeError)],
)
def test_constructor_checks_key_without_showing_it(key: object, error: type) -> None:
    """키는 영문자·숫자 40자여야 하고 오류 글에 값이 없다.

    @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
    """
    with pytest.raises(error) as raised:
        DartDisclosureSource(api_key=key)  # type: ignore[arg-type]
    assert str(KEY[:20]) not in str(raised.value)


def test_from_env_reads_dart_api_key() -> None:
    """from_env는 DART_API_KEY를 읽고, 없거나 읽지 못하면 이름만 담은 AUTH 오류다.

    @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
    """
    asked: list[str] = []

    def lookup(name: str) -> str:
        asked.append(name)
        return KEY

    assert repr(DartDisclosureSource.from_env(lookup=lookup)) == "DartDisclosureSource()"
    assert asked == ["DART_API_KEY"]
    with pytest.raises(DartAuthError) as raised:
        DartDisclosureSource.from_env(lookup=lambda name: None)
    assert raised.value.kind is FailureKind.AUTH

    def broken(name: str) -> str:
        raise RuntimeError(f"secret {KEY} unreadable")

    with pytest.raises(DartAuthError) as raised:
        DartDisclosureSource.from_env(lookup=broken)
    assert KEY not in str(raised.value) and raised.value.__context__ is None


def test_list_pages_until_the_last_page_and_maps_fields(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """공시 목록은 요청 인자대로 부르고 total_page까지 넘기며 필드를 담는다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    first = [_row(i) for i in range(100)]
    last = [_row(100, stock_code=" ", rm="")]
    source, fake = make_source(_page(first, 1, 101, 2), _page(last, 2, 101, 2))
    found = source.list_disclosures(DAY, DAY, DartCorpClass.KOSPI)
    assert len(found) == 101 and source.calls == 2
    assert [q["page_no"] for q in fake.queries()] == ["1", "2"]
    assert fake.queries()[0] == {
        "crtfc_key": KEY,
        "bgn_de": "20261223",
        "end_de": "20261223",
        "last_reprt_at": "N",
        "sort": "date",
        "sort_mth": "asc",
        "page_count": "100",
        "corp_cls": "Y",
        "page_no": "1",
    }
    assert fake.requests[0].url.startswith("https://opendart.fss.or.kr/api/list.json?")
    assert found[0] == Disclosure(
        receipt_no="20261223000000",
        corp_code="00126380",
        corp_class=DartCorpClass.KOSPI,
        corp_name="삼성전자",
        stock_code="005930",
        report_name="[기재정정]주요사항보고서(자기주식취득결정)",
        filer_name="삼성전자",
        receipt_date=DAY,
        remarks="유",
    )
    assert (found[-1].stock_code, found[-1].remarks) == (None, "")
    assert KEY not in repr(fake.requests[0])


def test_available_at_is_the_next_midnight_in_seoul(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """시각을 모르므로 접수일 다음 날 0시(한국 시각)에 공개된 것으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#655-공개-시각
    """
    source, _ = make_source(_page([_row(1)], 1, 1, 1))
    (found,) = source.list_disclosures(DAY, DAY)
    assert found.available_at == datetime.combine(date(2026, 12, 24), time(0), KST)


def test_no_data_on_the_first_page_is_an_empty_result(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """1쪽의 013은 빈 결과이고, 뒤쪽의 013은 형식 오류다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    source, _ = make_source(_status("013", "조회된 데이타가 없습니다."))
    assert source.list_disclosures(DAY, DAY) == ()
    source, _ = make_source(_page([_row(i) for i in range(100)], 1, 150, 2), _status("013"))
    with pytest.raises(MarketDataError) as raised:
        source.list_disclosures(DAY, DAY)
    assert raised.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    ("response", "error_type", "kind"),
    [
        (_status("020", "요청 제한을 초과하였습니다."), DartLimitError, FailureKind.DAILY_LIMIT),
        (_status("010", "등록되지 않은 키입니다."), DartAuthError, FailureKind.AUTH),
        (_status("011"), DartAuthError, FailureKind.AUTH),
        (_status("012"), DartAuthError, FailureKind.AUTH),
        (_status("901"), DartAuthError, FailureKind.AUTH),
        (_status("800"), DartApiError, FailureKind.TRANSIENT),
        (_status("100"), DartApiError, FailureKind.UNKNOWN),
        (_status("999"), DartApiError, FailureKind.UNKNOWN),
        (HttpResponse(status=503, body=b"busy"), DartApiError, FailureKind.TRANSIENT),
        (HttpResponse(status=403, body=b"no"), DartAuthError, FailureKind.AUTH),
    ],
)
def test_failures_have_types_and_kinds(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    response: HttpResponse,
    error_type: type,
    kind: FailureKind,
) -> None:
    """한도 초과는 DAILY_LIMIT, 키 오류는 AUTH, 점검은 TRANSIENT이고 그 밖은 UNKNOWN이다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """
    source, _ = make_source(response)
    with pytest.raises(error_type) as raised:
        source.list_disclosures(DAY, DAY)
    assert type(raised.value) is error_type
    assert raised.value.kind is kind
    assert raised.value.status == response.status


def test_key_never_reaches_logs_or_errors(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """키가 로그, 예외 글, repr에 나오지 않는다. 서버나 HTTP 함수가 키를 되돌려도 가린다.

    @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
    """
    source, _ = make_source(
        _page([_row(1)], 1, 1, 1),
        _status("010", f"key {KEY} rejected"),
        OSError(f"cannot reach https://opendart.fss.or.kr/api/list.json?crtfc_key={KEY}"),
    )
    with caplog.at_level(logging.DEBUG, logger="roboframework.marketdata.dart"):
        source.list_disclosures(DAY, DAY)
        with pytest.raises(DartAuthError) as auth:
            source.list_disclosures(DAY, DAY)
        with pytest.raises(MarketDataError) as network:
            source.list_disclosures(DAY, DAY)
    assert "list.json" in caplog.text
    assert KEY not in caplog.text
    assert KEY not in str(auth.value) and "***" in str(auth.value)
    assert KEY not in str(network.value) and network.value.kind is FailureKind.TRANSIENT
    assert network.value.__cause__ is None and network.value.__context__ is None
    assert KEY not in repr(source)


@pytest.mark.parametrize(
    "rows",
    [
        [_row(1, corp_cls="K")],
        [_row(1, rcept_dt="20261222")],
        [_row(1, rcept_no="123")],
        [_row(1, corp_code="1")],
        [_row(1, stock_code="5930")],
        [_row(1, corp_cls="Z")],
        [_row(1, report_nm="")],
        [_row(1), _row(1)],
    ],
)
def test_bad_rows_are_malformed(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    rows: list[dict[str, Any]],
) -> None:
    """다른 시장, 구간 밖 날짜, 모양이 틀린 번호, 빈 글, 같은 접수번호는 목록 전체의 형식 오류다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    source, _ = make_source(_page(rows, 1, len(rows), 1))
    with pytest.raises(MarketDataError) as raised:
        source.list_disclosures(DAY, DAY, DartCorpClass.KOSPI)
    assert raised.value.kind is FailureKind.MALFORMED


def test_page_problems(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """쪽 번호가 다르거나 건수가 맞지 않으면 형식 오류, 받는 동안 건수가 바뀌면 NOT_READY다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    full = [_row(i) for i in range(100)]
    cases = [
        ((_page([_row(1)], 2, 1, 1),), FailureKind.MALFORMED),
        ((_page([_row(1)], 1, 2, 1),), FailureKind.MALFORMED),
        ((_page([], 1, 5, 2),), FailureKind.MALFORMED),
        ((_page(full, 1, 101, 2), _page([_row(100)], 2, 102, 2)), FailureKind.NOT_READY),
        ((HttpResponse(status=200, body=b"<html>"),), FailureKind.MALFORMED),
    ]
    for responses, kind in cases:
        source, _ = make_source(*responses)
        with pytest.raises(MarketDataError) as raised:
            source.list_disclosures(DAY, DAY)
        assert raised.value.kind is kind


def test_list_checks_arguments_before_calling(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """날짜 타입, 순서, 90일 구간, 법인구분을 부르기 전에 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    source, fake = make_source()
    with pytest.raises(TypeError):
        source.list_disclosures(datetime(2026, 12, 23), DAY)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        source.list_disclosures(DAY, DAY - timedelta(days=1))
    with pytest.raises(ValueError):
        source.list_disclosures(DAY - timedelta(days=91), DAY)
    with pytest.raises(TypeError):
        source.list_disclosures(DAY, DAY, "Y")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        source.list_disclosures(DAY, DAY, None, "A")  # type: ignore[arg-type]
    assert fake.requests == []


def test_list_can_ask_only_regular_reports_and_keeps_corrections(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """공시 유형을 주면 pblntf_ty만 더해 부르고, 정정 보고서와 정정 전 보고서도 그대로 받는다. 주지 않으면 앞과 같다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """
    rows = [
        _row(1, report_nm="분기보고서 (2026.09)", rm="정"),
        _row(2, report_nm="[기재정정]분기보고서 (2026.09)"),
    ]
    source, fake = make_source(_page(rows, 1, 2, 1), _page(rows, 1, 2, 1))
    found = source.list_disclosures(DAY, DAY + timedelta(days=30), disclosure_type=DartDisclosureType.REGULAR)
    assert [d.report_name for d in found] == ["분기보고서 (2026.09)", "[기재정정]분기보고서 (2026.09)"]
    asked = fake.queries()[0]
    assert asked["pblntf_ty"] == "A" and asked["last_reprt_at"] == "N"
    assert (asked["bgn_de"], asked["end_de"]) == ("20261223", "20270122")
    source.list_disclosures(DAY, DAY + timedelta(days=30))
    plain = fake.queries()[1]
    assert "pblntf_ty" not in plain
    assert {k: v for k, v in asked.items() if k != "pblntf_ty"} == plain
    assert [t.value for t in DartDisclosureType] == list("ABCDEFGHIJ")


def test_corp_codes_unzip_and_map_stock_codes(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """고유번호 목록은 ZIP 안의 XML을 읽고, 종목코드 표는 상장회사만 담는다.

    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    """
    source, fake = make_source(HttpResponse(status=200, body=_zip(_CORP_XML)))
    codes = source.get_corp_codes()
    assert fake.queries() == [{"crtfc_key": KEY}]
    assert fake.requests[0].url.startswith("https://opendart.fss.or.kr/api/corpCode.xml?")
    assert codes == (
        DartCorpCode(
            corp_code="00126380",
            corp_name="삼성전자",
            english_name="SAMSUNG ELECTRONICS CO,.LTD",
            stock_code="005930",
            modify_date=date(2025, 12, 1),
        ),
        DartCorpCode(
            corp_code="00434003",
            corp_name="다코",
            english_name=None,
            stock_code=None,
            modify_date=date(2017, 6, 30),
        ),
    )
    table = stock_code_map(codes)
    assert dict(table) == {"005930": codes[0]}
    newer = DartCorpCode(
        corp_code="00999999",
        corp_name="새 회사",
        english_name=None,
        stock_code="005930",
        modify_date=date(2026, 1, 1),
    )
    assert stock_code_map([*codes, newer])["005930"] is newer
    with pytest.raises(TypeError):
        table["000000"] = newer  # type: ignore[index]


@pytest.mark.parametrize(
    ("body", "error_type", "kind"),
    [
        (json.dumps({"status": "020", "message": "한도"}).encode(), DartLimitError, FailureKind.DAILY_LIMIT),
        (
            "<result><status>010</status><message>등록되지 않은 키</message></result>".encode(),
            DartAuthError,
            FailureKind.AUTH,
        ),
        (b"nothing", MarketDataError, FailureKind.MALFORMED),
        (_zip("<result></result>"), MarketDataError, FailureKind.MALFORMED),
        (_zip("<result><list>"), MarketDataError, FailureKind.MALFORMED),
        (_zip(_CORP_XML.replace("00434003", "00126380")), MarketDataError, FailureKind.MALFORMED),
        (_zip(_CORP_XML.replace("20170630", "2017")), MarketDataError, FailureKind.MALFORMED),
        (b"PK\x03\x04broken", MarketDataError, FailureKind.MALFORMED),
    ],
)
def test_corp_code_failures(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    body: bytes,
    error_type: type,
    kind: FailureKind,
) -> None:
    """ZIP이 아니면 status를 찾아 오류로, 깨진 ZIP·XML, 빈 목록, 겹친 번호는 형식 오류다.

    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """
    source, _ = make_source(HttpResponse(status=200, body=body))
    with pytest.raises(error_type) as raised:
        source.get_corp_codes()
    assert raised.value.kind is kind


def test_corp_code_zip_limits(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ZIP 안의 파일이 하나가 아니거나 풀린 크기가 한도를 넘으면 형식 오류다.

    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    """
    import roboframework.marketdata.dart as dart

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.xml", _CORP_XML)
        archive.writestr("b.xml", _CORP_XML)
    source, _ = make_source(HttpResponse(status=200, body=buffer.getvalue()))
    with pytest.raises(MarketDataError) as raised:
        source.get_corp_codes()
    assert raised.value.kind is FailureKind.MALFORMED
    monkeypatch.setattr(dart, "_MAX_UNZIPPED", 100)
    source, _ = make_source(HttpResponse(status=200, body=_zip(_CORP_XML)))
    with pytest.raises(MarketDataError) as raised:
        source.get_corp_codes()
    assert "larger" in str(raised.value)


def test_value_types_check_fields() -> None:
    """값 타입은 만들 때 모양을 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    """
    good = {
        "receipt_no": "20261223000001",
        "corp_code": "00126380",
        "corp_class": DartCorpClass.KOSDAQ,
        "corp_name": "회사",
        "stock_code": None,
        "report_name": "보고서",
        "filer_name": "제출인",
        "receipt_date": DAY,
    }
    assert Disclosure(**good).remarks == ""  # type: ignore[arg-type]
    for name, value, error in [
        ("corp_class", "K", TypeError),
        ("receipt_date", datetime(2026, 12, 23), TypeError),
        ("filer_name", " ", ValueError),
    ]:
        with pytest.raises(error):
            Disclosure(**{**good, name: value})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DartCorpCode(
            corp_code="0012638", corp_name="x", english_name=None, stock_code=None, modify_date=DAY
        )


def test_check_command_prints_counts_without_the_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """확인 명령은 건수와 모양을 찍고 키는 찍지 않는다. 실패하면 1이다.

    @doc: knowledge/semantic/design/Connectors.md#656-확인-명령
    """
    fake = FakeDart(
        _page([_row(1), _row(2, corp_cls="K", rm="코정")], 1, 2, 1),
        HttpResponse(status=200, body=_zip(_CORP_XML)),
        _status("020"),
    )
    lookup = lambda name: KEY  # noqa: E731
    assert main(["list", "--date", "2026-12-23"], lookup=lookup, http=fake) == 0
    assert main(["corp-codes"], lookup=lookup, http=fake) == 0
    out = capsys.readouterr().out
    assert "disclosures 2 on 2026-12-23 calls 1" in out
    assert "by class KOSDAQ=1 KOSPI=1" in out
    assert "companies 2 listed 1 stock codes 1 calls 1" in out
    assert KEY not in out
    assert main(["list", "--date", "2026-12-23"], lookup=lookup, http=fake) == 1
    err = capsys.readouterr().err
    assert "DartLimitError DAILY_LIMIT" in err and KEY not in err


def test_redirect_to_error_page_is_a_clear_failure(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """DART가 302(error1.html)로 답하면 빈 날이나 성공이 아니라 UNKNOWN이다. 다시 부르지 않는다.

    그 요청 하나를 거절한 것이라 하루 한도로 보지 않고, 다음 요청은 그대로 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """
    caplog.set_level(logging.DEBUG)
    redirect = HttpResponse(
        status=302,
        body=b"",
        headers={"location": f"https://opendart.fss.or.kr/error1.html?crtfc_key={KEY}"},
    )
    source, fake = make_source(redirect, HttpResponse(status=200, body=b'{"status": "013", "message": "x"}'))
    with pytest.raises(MarketDataError) as raised:
        source.list_disclosures(DAY, DAY)
    assert raised.value.kind is FailureKind.UNKNOWN and raised.value.code == "error1.html"
    assert "302" in str(raised.value) and "opendart" not in str(raised.value)
    assert KEY not in str(raised.value) and KEY not in caplog.text and "error1" not in caplog.text
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert len(fake.requests) == 1
    assert source.list_disclosures(DAY, DAY) == ()


@pytest.mark.parametrize(
    ("status", "location", "code"),
    [
        (302, "/error1.html", "error1.html"),
        (302, "https://opendart.fss.or.kr/error2.html", None),
        (302, "https://example.com/error1.html", None),
        (301, "https://opendart.fss.or.kr/error1.html", None),
        (302, "https://[broken/error1.html", None),
        (302, None, None),
    ],
)
def test_only_the_error_page_redirect_has_a_code(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
    status: int,
    location: str | None,
    code: str | None,
) -> None:
    """3xx는 모두 UNKNOWN이고, DART의 오류 쪽으로의 302만 code로 가려진다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """
    headers = {} if location is None else {"location": location}
    source, _ = make_source(HttpResponse(status=status, body=b"", headers=headers))
    with pytest.raises(MarketDataError) as raised:
        source.get_corp_codes()
    assert raised.value.kind is FailureKind.UNKNOWN and raised.value.code == code


def test_default_interval_is_one_second() -> None:
    """간격을 주지 않으면 호출 사이를 1초 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
    """
    slept: list[float] = []
    empty = HttpResponse(status=200, body=b'{"status": "013", "message": "x"}')
    source = DartDisclosureSource(
        api_key=KEY, http=FakeDart(empty, empty), monotonic=lambda: 0.0, sleep=slept.append
    )
    source.list_disclosures(DAY, DAY)
    source.list_disclosures(DAY, DAY)
    assert slept == [1.0]


def test_large_answers_get_the_longer_total_limit(
    make_source: Callable[..., tuple[DartDisclosureSource, FakeDart]],
) -> None:
    """고유번호, XBRL, 다중회사 주요계정은 답이 커서 전체 한도가 길고, 공시 목록과 기업개황은 처음 값이다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    empty = HttpResponse(status=200, body=b'{"status": "013", "message": "x"}')
    missing = HttpResponse(status=200, body=b'{"status": "014", "message": "x"}')
    source, fake = make_source(empty, empty, empty, missing, empty)
    source.list_disclosures(DAY, DAY)
    source.get_company("00126380")
    source.get_multi_accounts(["00126380"], 2025, DartReport.ANNUAL)
    source.get_xbrl_file("20260310002820", DartReport.ANNUAL)
    with pytest.raises(MarketDataError):
        source.get_corp_codes()
    assert [request.total_seconds for request in fake.requests] == [60.0, 60.0, 300.0, 300.0, 300.0]
