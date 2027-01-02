"""DART 재무제표 원본(XBRL) 읽기를 지어낸 XBRL과 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import io
import json
import logging
import urllib.parse
import zipfile
from datetime import date

import pytest

from roboframework.marketdata.dart import DartApiError, DartDisclosureSource, DartLimitError, main
from roboframework.marketdata.dart_financials import DartReport, DartStatementBasis
from roboframework.marketdata.dart_xbrl import (
    MAX_FILE_BYTES,
    DartXbrlItem,
    parse_number,
    parse_xml,
)
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError

KEY = "0123456789abcdef0123456789ABCDEF01234567"
FIRST = "20230320001084"
FIXED = "20230525000309"
NEW_IFRS = "http://xbrl.ifrs.org/taxonomy/2021-03-24/ifrs-full"
OLD_IFRS = "http://xbrl.iasb.org/taxonomy/2010-04-30/ifrs"


def _context(
    cid: str,
    member: str,
    *,
    start: str | None = None,
    end: str,
    extra: str = "",
    prefix: str = "ifrs-full",
    holder: str = "segment",
) -> str:
    period = f"<xbrli:instant>{end}</xbrli:instant>" if start is None else (
        f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
    )
    dimensions = ""
    if member:
        dimensions = (
            f"<xbrli:{holder}>"
            f'<xbrldi:explicitMember dimension="{prefix}:ConsolidatedAndSeparateFinancialStatementsAxis">'
            f"{prefix}:{member}</xbrldi:explicitMember>{extra}</xbrli:{holder}>"
        )
    # 2024년 접수부터는 entity 안의 segment, 그 앞의 옛 파일은 period 뒤의 scenario에 차원을 둔다.
    segment, scenario = (dimensions, "") if holder == "segment" else ("", dimensions)
    return (
        f'<xbrli:context id="{cid}"><xbrli:entity>'
        f'<xbrli:identifier scheme="http://dart.fss.or.kr">00164742</xbrli:identifier>{segment}'
        f"</xbrli:entity><xbrli:period>{period}</xbrli:period>{scenario}</xbrli:context>"
    )


def _instance(facts: str, *, contexts: str | None = None, ifrs: str = NEW_IFRS, prefix: str = "ifrs-full") -> bytes:
    if contexts is None:
        contexts = "".join(
            [
                _context("CI", "ConsolidatedMember", end="2022-12-31", prefix=prefix),
                _context("CD", "ConsolidatedMember", start="2022-01-01", end="2022-12-31", prefix=prefix),
                _context("SI", "SeparateMember", end="2022-12-31", prefix=prefix),
                _context("SD", "SeparateMember", start="2022-01-01", end="2022-12-31", prefix=prefix),
                _context("PI", "ConsolidatedMember", end="2021-12-31", prefix=prefix),
                _context("PD", "ConsolidatedMember", start="2021-01-01", end="2021-12-31", prefix=prefix),
            ]
        )
    text = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xmlns:{prefix}="{ifrs}" xmlns:dart="http://dart.fss.or.kr/xbrl/dte/2022-12-31" '
        'xmlns:entity00164742="http://dart.fss.or.kr/entity/00164742">'
        f"{contexts}"
        '<xbrli:unit id="KRW"><xbrli:measure>iso4217:KRW</xbrli:measure></xbrli:unit>'
        '<xbrli:unit id="ratio"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:KRW</xbrli:measure>'
        "</xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure>"
        "</xbrli:unitDenominator></xbrli:divide></xbrli:unit>"
        f"{facts}</xbrli:xbrl>"
    )
    return text.encode()


def _fact(concept: str, context: str, value: str, unit: str = "KRW", nil: bool = False) -> str:
    if nil:
        return f'<{concept} contextRef="{context}" unitRef="{unit}" xsi:nil="true"/>'
    return f'<{concept} contextRef="{context}" unitRef="{unit}" decimals="-6">{value}</{concept}>'


ANNUAL_FACTS = "".join(
    [
        _fact("ifrs-full:Assets", "CI", "234000"),
        _fact("ifrs-full:Assets", "PI", "1"),
        _fact("ifrs-full:Liabilities", "CI", "192000"),
        _fact("ifrs-full:Equity", "CI", "42000"),
        _fact("ifrs-full:Revenue", "CD", "71257000"),
        _fact("ifrs-full:Revenue", "PD", "60674000"),
        _fact("dart:OperatingIncomeLoss", "CD", "-32655000"),
        _fact("ifrs-full:ProfitLossBeforeTax", "CD", "-33000000.00"),
        _fact("ifrs-full:ProfitLoss", "CD", "-24467000"),
        _fact("ifrs-full:Assets", "SI", "130000"),
        _fact("ifrs-full:ProfitLoss", "SD", "-17000000", nil=True),
        _fact("ifrs-full:BasicEarningsLossPerShare", "CD", "-37,526.5", unit="ratio"),
    ]
)


def _zip(instance: bytes, labels: bytes | None = None, extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("entity00164742_2022-12-31.xbrl", instance)
        archive.writestr("entity00164742_2022-12-31.xsd", b"<schema/>")
        if labels is not None:
            archive.writestr("entity00164742_2022-12-31_lab-ko.xml", labels)
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _labels(pairs: dict[str, str]) -> bytes:
    body = "".join(
        f'<link:loc xlink:type="locator" xlink:href="e.xsd#{fragment}" xlink:label="loc{i}"/>'
        f'<link:label xlink:type="resource" xlink:label="lab{i}" xlink:role="http://www.xbrl.org/2003/role/label" '
        f'xml:lang="ko">{text}</link:label>'
        f'<link:label xlink:type="resource" xlink:label="lab{i}" '
        f'xlink:role="http://www.xbrl.org/2003/role/totalLabel" xml:lang="ko">총계 {text}</link:label>'
        f'<link:labelArc xlink:type="arc" xlink:from="loc{i}" xlink:to="lab{i}"/>'
        for i, (fragment, text) in enumerate(pairs.items())
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink"><link:labelLink>{body}</link:labelLink></link:linkbase>'
    ).encode()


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
        assert url.path == "/api/fnlttXbrl.xml"
        return dict(urllib.parse.parse_qsl(url.query))


def _source(*responses: HttpResponse) -> tuple[DartDisclosureSource, FakeDart]:
    fake = FakeDart(*responses)
    return DartDisclosureSource(api_key=KEY, http=fake, monotonic=lambda: 0.0, sleep=lambda _: None), fake


def _ok(body: bytes) -> HttpResponse:
    return HttpResponse(status=200, body=body)


def _status(code: str, message: str = "오류") -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps({"status": code, "message": message}, ensure_ascii=False).encode())


def _table(rows: tuple) -> dict:
    return {(r.basis, r.item): r for r in rows}


def test_annual_request_and_values() -> None:
    """요청 인자, 연결·별도의 일곱 줄, 시점과 기간, 소수 0, nil, 다른 사실의 모양.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, fake = _source(_ok(_zip(_instance(ANNUAL_FACTS))))
    rows = source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    assert fake.query() == {"crtfc_key": KEY, "rcept_no": FIRST, "reprt_code": "11011"}
    assert len(rows) == 14
    assert [r.basis for r in rows[:7]] == [DartStatementBasis.CONSOLIDATED] * 7
    table = _table(rows)
    consolidated = DartStatementBasis.CONSOLIDATED
    assets = table[consolidated, DartXbrlItem.TOTAL_ASSETS]
    assert (assets.current_amount, assets.current_cumulative_amount) == (234000, None)
    assert assets.period_end == date(2022, 12, 31) and assets.currency == "KRW"
    assert assets.concept == "ifrs-full_Assets" and assets.receipt_no == FIRST
    revenue = table[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount) == (71257000, None)
    operating = table[consolidated, DartXbrlItem.OPERATING_INCOME]
    assert operating.current_amount == -32655000 and operating.concept == "dart_OperatingIncomeLoss"
    assert table[consolidated, DartXbrlItem.PRETAX_INCOME].current_amount == -33000000
    separate = DartStatementBasis.SEPARATE
    assert table[separate, DartXbrlItem.TOTAL_ASSETS].current_amount == 130000
    missing = table[separate, DartXbrlItem.NET_INCOME]
    assert (missing.current_amount, missing.currency, missing.concept) == (None, None, None)


def test_quarter_and_cumulative() -> None:
    """반기는 석 달치와 누적, 1분기는 둘이 같다. 앞 해 같은 기간은 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    contexts = "".join(
        [
            _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30"),
            _context("H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30"),
            _context("PQ", "ConsolidatedMember", start="2022-04-01", end="2022-06-30"),
            _context("I", "ConsolidatedMember", end="2023-06-30"),
        ]
    )
    facts = _fact("ifrs-full:Revenue", "Q", "300") + _fact("ifrs-full:Revenue", "H", "500") + _fact(
        "ifrs-full:Revenue", "PQ", "999"
    )
    source, _ = _source(_ok(_zip(_instance(facts, contexts=contexts))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))
    revenue = rows[DartStatementBasis.CONSOLIDATED, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount) == (300, 500)
    assert revenue.period_end == date(2023, 6, 30)
    assert len(rows) == 7
    q1 = "".join(
        [
            _context("Q", "ConsolidatedMember", start="2023-01-01", end="2023-03-31"),
        ]
    )
    source, _ = _source(_ok(_zip(_instance(_fact("ifrs-full:Revenue", "Q", "70"), contexts=q1))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.Q1))
    revenue = rows[DartStatementBasis.CONSOLIDATED, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount) == (70, 70)


def _old_zip(instance: bytes, labels: bytes) -> bytes:
    """2023년 접수까지의 ZIP 모양: 폴더를 역슬래시로 나눈 이름과 labels\\lab_…-ko_….xml."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("00164742_2016-03-22.xbrl", instance)
        archive.writestr("00164742_entry_point_2016-03-22.xsd", b"<schema/>")
        archive.writestr("ifrs_for_00164742\\dimensions_ifrs_for_00164742\\pre_ifrs_for_00164742_2016-03-22.xml", b"<x/>")
        archive.writestr("labels\\lab_00164742-ko_2016-03-22.xml", labels)
        archive.writestr("labels\\lab_00164742-en_2016-03-22.xml", _labels({"entity00164742_Sales": "Revenue"}))
    return buffer.getvalue()


def test_old_files_with_scenario() -> None:
    """옛 파일: 차원이 scenario에, IFRS가 xbrl.iasb.org의 ifrs에, xbrli가 기본 이름 공간에, 이름표가 labels\\에 있다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    contexts = "".join(
        [
            _context("CQ", "ConsolidatedMember", start="2018-04-01", end="2018-06-30", prefix="ifrs", holder="scenario"),
            _context("CH", "ConsolidatedMember", start="2018-01-01", end="2018-06-30", prefix="ifrs", holder="scenario"),
            _context("CI", "ConsolidatedMember", end="2018-06-30", prefix="ifrs", holder="scenario"),
            _context(
                "CE",
                "ConsolidatedMember",
                end="2018-06-30",
                prefix="ifrs",
                holder="scenario",
                extra='<xbrldi:explicitMember dimension="ifrs:ComponentsOfEquityAxis">ifrs:IssuedCapitalMember</xbrldi:explicitMember>',
            ),
        ]
    )
    facts = (
        _fact("ifrs:Assets", "CI", "318688380000000")
        + _fact("ifrs:Equity", "CE", "1")
        + _fact("dart:OperatingIncomeLoss", "CQ", "14869")
        + _fact("dart:OperatingIncomeLoss", "CH", "30511")
        + _fact("entity00164742:Sales", "CQ", "58482")
        + _fact("entity00164742:Sales", "CH", "119046")
    )
    instance = _instance(facts, contexts=contexts, ifrs=OLD_IFRS, prefix="ifrs")
    # xbrli 접두어 없이 기본 이름 공간으로 쓴 옛 파일의 모양.
    instance = instance.replace(b"xbrli:", b"").replace(b"xmlns:xbrli=", b"xmlns=")
    source, _ = _source(_ok(_old_zip(instance, _labels({"entity00164742_Sales": "매출액"}))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))
    consolidated = DartStatementBasis.CONSOLIDATED
    assert len(rows) == 7
    assets = rows[consolidated, DartXbrlItem.TOTAL_ASSETS]
    assert assets.current_amount == 318688380000000 and assets.concept == "ifrs_Assets"
    assert assets.period_end == date(2018, 6, 30)
    operating = rows[consolidated, DartXbrlItem.OPERATING_INCOME]
    assert (operating.current_amount, operating.current_cumulative_amount) == (14869, 30511)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount, revenue.concept) == (
        58482,
        119046,
        "entity00164742_Sales",
    )
    assert rows[consolidated, DartXbrlItem.TOTAL_EQUITY].current_amount is None


def test_both_holders_count_as_one_dimension_set() -> None:
    """segment와 scenario에 차원이 하나씩 있으면 차원이 둘이라 읽지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    both = _context("CI", "ConsolidatedMember", end="2022-12-31").replace(
        "</xbrli:context>",
        '<xbrli:scenario><xbrldi:explicitMember dimension="ifrs-full:ComponentsOfEquityAxis">'
        "ifrs-full:IssuedCapitalMember</xbrldi:explicitMember></xbrli:scenario></xbrli:context>",
    )
    contexts = (
        both
        + _context("SI", "SeparateMember", end="2022-12-31")
        + _context("SD", "SeparateMember", start="2022-01-01", end="2022-12-31")
    )
    facts = _fact("ifrs-full:Assets", "CI", "5") + _fact("ifrs-full:Assets", "SI", "6")
    source, _ = _source(_ok(_zip(_instance(facts, contexts=contexts))))
    rows = source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    assert {r.basis for r in rows} == {DartStatementBasis.SEPARATE}


def test_old_ifrs_namespace() -> None:
    """옛 ifrs 이름 공간도 같은 계정으로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    facts = _fact("ifrs:Assets", "CI", "10") + _fact("ifrs:ProfitLossFromOperatingActivities", "CD", "4")
    source, _ = _source(_ok(_zip(_instance(facts, ifrs=OLD_IFRS, prefix="ifrs"))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    assert rows[DartStatementBasis.CONSOLIDATED, DartXbrlItem.TOTAL_ASSETS].concept == "ifrs_Assets"
    operating = rows[DartStatementBasis.CONSOLIDATED, DartXbrlItem.OPERATING_INCOME]
    assert operating.current_amount == 4 and operating.concept == "ifrs_ProfitLossFromOperatingActivities"


def test_company_accounts_by_label() -> None:
    """표준 개념이 없으면 회사 계정을 한국어 표준 이름표로 찾고, 둘이 다르면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    facts = (
        _fact("entity00164742:SalesOfPower", "CD", "800")
        + _fact("entity00164742:OpProfit", "CD", "50")
        + _fact("entity00164742:OpProfit2", "CD", "51")
        + _fact("ifrs-full:Equity", "CD", "7")
    )
    labels = _labels(
        {
            "entity00164742_SalesOfPower": "매 출 액",
            "entity00164742_OpProfit": "영업이익(손실)",
            "entity00164742_OpProfit2": "영업이익",
        }
    )
    source, _ = _source(_ok(_zip(_instance(facts), labels)))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    consolidated = DartStatementBasis.CONSOLIDATED
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert revenue.current_amount == 800 and revenue.concept == "entity00164742_SalesOfPower"
    assert rows[consolidated, DartXbrlItem.OPERATING_INCOME].current_amount is None
    # 재무상태표 계정의 기간 값은 쓰지 않는다.
    assert rows[consolidated, DartXbrlItem.TOTAL_EQUITY].current_amount is None


def test_other_dimensions_are_skipped() -> None:
    """다른 차원이 더 있거나 차원이 없는 문맥은 읽지 않는다. 읽을 문맥이나 계정이 없으면 MALFORMED.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    extra = (
        '<xbrldi:explicitMember dimension="ifrs-full:ComponentsOfEquityAxis">'
        "ifrs-full:RetainedEarningsMember</xbrldi:explicitMember>"
    )
    contexts = _context("CD", "ConsolidatedMember", start="2022-01-01", end="2022-12-31") + _context(
        "CI", "ConsolidatedMember", end="2022-12-31"
    ) + _context(
        "X", "ConsolidatedMember", end="2022-12-31", extra=extra
    ) + _context("N", "", end="2023-12-31")
    facts = _fact("ifrs-full:Equity", "X", "5") + _fact("ifrs-full:Equity", "N", "6")
    source, _ = _source(_ok(_zip(_instance(facts + _fact("ifrs-full:Assets", "CI", "9"), contexts=contexts))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    equity = rows[DartStatementBasis.CONSOLIDATED, DartXbrlItem.TOTAL_EQUITY]
    assert equity.current_amount is None and equity.period_end == date(2022, 12, 31)
    for body in (
        _zip(_instance(facts, contexts=contexts)),
        _zip(_instance(facts, contexts=_context("N", "", end="2023-12-31"))),
    ):
        source, _ = _source(_ok(body))
        with pytest.raises(MarketDataError) as caught:
            source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
        assert caught.value.kind is FailureKind.MALFORMED


def test_missing_file_is_empty() -> None:
    """014는 빈 결과이고 get_xbrl_file은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(_status("014", "파일이 존재하지 않습니다."), _status("014"))
    assert source.get_xbrl_accounts(FIRST, DartReport.Q3) == ()
    assert source.get_xbrl_file(FIRST, DartReport.Q3) is None
    xml = b"<result><status>014</status><message>no file</message></result>"
    source, _ = _source(_ok(xml))
    assert source.get_xbrl_accounts(FIRST, DartReport.Q3) == ()


@pytest.mark.parametrize(
    ("response", "error", "kind"),
    [
        (_status("020"), DartLimitError, FailureKind.DAILY_LIMIT),
        (_status("013"), DartApiError, FailureKind.UNKNOWN),
        (_status("800"), DartApiError, FailureKind.TRANSIENT),
        (_status("000"), MarketDataError, FailureKind.MALFORMED),
        (HttpResponse(status=200, body=b"hello"), MarketDataError, FailureKind.MALFORMED),
        (HttpResponse(status=503, body=b"busy"), DartApiError, FailureKind.TRANSIENT),
    ],
)
def test_errors(response: HttpResponse, error: type[Exception], kind: FailureKind) -> None:
    """오류 상태는 DART의 종류, 상태도 ZIP도 아니면 MALFORMED.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(response)
    with pytest.raises(error) as caught:
        source.get_xbrl_accounts(FIRST, DartReport.Q3)
    assert caught.value.kind is kind


def _bomb() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.xbrl", b"0" * (MAX_FILE_BYTES + 1))
    return buffer.getvalue()


def _many() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.xbrl", _instance(""))
        for n in range(501):
            archive.writestr(f"f{n}.txt", b"")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_zip(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'), id="external"),
        pytest.param(
            _zip(b'<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><x>&b;</x>'),
            id="laughs",
        ),
        pytest.param(_zip(b"<x><y></x>"), id="broken"),
        pytest.param(_zip(_instance(""), extra={"b.xbrl": b"<x/>"}), id="two-instances"),
        pytest.param(_zip(_instance(""), _labels({}), extra={"other_lab-ko.xml": b"<x/>"}), id="two-labels"),
        pytest.param(b"PK\x03\x04broken", id="bad-zip"),
        pytest.param(_bomb(), id="too-large"),
        pytest.param(_many(), id="too-many"),
        pytest.param(_zip(_instance(_fact("ifrs-full:Assets", "CI", "1.5"))), id="fraction"),
        pytest.param(_zip(_instance(_fact("ifrs-full:Assets", "CI", "1,000"))), id="comma"),
        pytest.param(_zip(_instance(_fact("ifrs-full:Assets", "CI", "7", unit="ratio"))), id="unit"),
        pytest.param(
            _zip(_instance("", contexts=_context("C", "ConsolidatedMember", end="2022-13-01"))), id="date"
        ),
    ],
)
def test_bad_files_are_malformed(body: bytes) -> None:
    """DOCTYPE·엔터티, 깨진 XML, 파일 수와 크기, 값의 충돌과 모양은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(_ok(body))
    with pytest.raises(MarketDataError) as caught:
        source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    assert caught.value.kind is FailureKind.MALFORMED
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert "root:" not in str(caught.value)


def test_deep_xml_does_not_crash() -> None:
    """아주 깊은 XML도 재귀 없이 읽고, 읽을 문맥이 없으니 RecursionError가 아닌 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(_ok(_zip(b"<a>" * 100_000 + b"</a>" * 100_000)))
    with pytest.raises(MarketDataError) as caught:
        source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    assert caught.value.kind is FailureKind.MALFORMED and caught.value.__context__ is None


def test_parse_xml_rejects_doctype_directly() -> None:
    """parse_xml은 내부 DOCTYPE도 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    with pytest.raises(ValueError):
        parse_xml(b"<!DOCTYPE x><x/>")
    root, prefixes = parse_xml(b'<a:x xmlns:a="urn:a"><a:y>1</a:y></a:x>')
    assert root.tag == "{urn:a}x" and prefixes == {"a": "urn:a"}


@pytest.mark.parametrize(("text", "value"), [("0", 0), ("-12", -12), (" 5 ", 5), ("3.000", 3)])
def test_number_forms(text: str, value: int) -> None:
    """정수와 소수 부분이 모두 0인 글만 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    assert parse_number(text) == value


@pytest.mark.parametrize(
    ("receipt", "report", "error"),
    [(20230320001084, DartReport.Q1, TypeError), ("2023032000108", DartReport.Q1, ValueError), (FIRST, "11013", TypeError)],
)
def test_arguments_checked_before_calling(receipt: object, report: object, error: type[Exception]) -> None:
    """인자가 틀리면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, fake = _source()
    with pytest.raises(error):
        source.get_xbrl_accounts(receipt, report)  # type: ignore[arg-type]
    assert fake.requests == []


def test_key_hidden(caplog: pytest.LogCaptureFixture) -> None:
    """키가 로그, repr, 예외 글에 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    caplog.set_level(logging.DEBUG)
    source, fake = _source(_ok(_zip(_instance(ANNUAL_FACTS))), _status("020", f"한도 {KEY}"))
    rows = source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    with pytest.raises(DartLimitError) as caught:
        source.get_xbrl_accounts(FIXED, DartReport.ANNUAL)
    assert KEY not in str(caught.value) and KEY not in repr(rows[0])
    assert KEY not in repr(fake.requests[0]) and KEY not in caplog.text


def test_main_compares_two_filings(capsys: pytest.CaptureFixture[str]) -> None:
    """견주는 명령이 두 판의 지문과 값을 나란히 찍고 다른 값에 DIFF를 붙인다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    fixed = ANNUAL_FACTS.replace(">71257000<", ">71258000<")
    fake = FakeDart(_ok(_zip(_instance(ANNUAL_FACTS))), _ok(_zip(_instance(fixed))))
    argv = ["xbrl", "--receipt-no", FIRST, "--receipt-no", FIXED, "--report", "ANNUAL"]
    assert main(argv, lookup=lambda name: KEY, http=fake) == 0
    out = capsys.readouterr().out
    assert f"{FIRST} zip " in out and "sha256 " in out and "period_end 2022-12-31" in out
    assert "CONSOLIDATED REVENUE 71257000/None 71258000/None DIFF" in out
    assert "CONSOLIDATED TOTAL_ASSETS 234000/None 234000/None\n" in out
    assert KEY not in out


def _company(**changes: object) -> HttpResponse:
    body: dict[str, object] = {
        "status": "000",
        "message": "정상",
        "corp_code": "00126380",
        "corp_name": "삼성전자(주)",
        "corp_name_eng": "SAMSUNG ELECTRONICS CO,.LTD",
        "stock_name": "삼성전자",
        "stock_code": "005930",
        "ceo_nm": "대표",
        "corp_cls": "Y",
        "jurir_no": "1301110006246",
        "bizr_no": "1248100998",
        "adres": "주소",
        "induty_code": "264",
        "est_dt": "19690113",
        "acc_mt": "12",
    }
    body.update(changes)
    return HttpResponse(status=200, body=json.dumps(body, ensure_ascii=False).encode())


def test_company_fields() -> None:
    """기업개황의 업종 코드와 결산월을 읽고 개인정보 칸은 담지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    from roboframework.marketdata.dart import DartCorpClass

    source, fake = _source(_company(), _company(corp_code="00164779", stock_code=" ", stock_name="", induty_code="", est_dt="", acc_mt="03", corp_cls="E"))
    company = source.get_company("00126380")
    url = urllib.parse.urlsplit(fake.requests[0].url)
    assert url.path == "/api/company.json"
    assert dict(urllib.parse.parse_qsl(url.query)) == {"crtfc_key": KEY, "corp_code": "00126380"}
    assert company is not None
    assert (company.corp_name, company.stock_name, company.stock_code) == ("삼성전자(주)", "삼성전자", "005930")
    assert company.corp_class is DartCorpClass.KOSPI
    assert (company.industry_code, company.fiscal_month, company.established) == ("264", 12, date(1969, 1, 13))
    assert "1301110006246" not in repr(company) and "대표" not in repr(company)
    other = source.get_company("00164779")
    assert other is not None
    assert (other.stock_code, other.stock_name, other.industry_code, other.established, other.fiscal_month) == (
        None,
        None,
        None,
        None,
        3,
    )


def test_company_no_data_is_none() -> None:
    """013이면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    source, _ = _source(_status("013"))
    assert source.get_company("00126380") is None


@pytest.mark.parametrize(
    "changes",
    [
        {"corp_code": "00164779"},
        {"acc_mt": "13"},
        {"acc_mt": "3"},
        {"induty_code": "26A"},
        {"est_dt": "19691313"},
        {"corp_cls": "Z"},
        {"corp_name": ""},
        {"acc_mt": 12},
    ],
)
def test_company_bad_fields_are_malformed(changes: dict[str, object]) -> None:
    """틀린 칸은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    source, _ = _source(_company(**changes))
    with pytest.raises(MarketDataError) as caught:
        source.get_company("00126380")
    assert caught.value.kind is FailureKind.MALFORMED
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_company_errors_and_arguments() -> None:
    """오류 종류는 DART의 것이고, 틀린 인자는 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    source, fake = _source(_status("020", f"한도 {KEY}"))
    with pytest.raises(DartLimitError) as caught:
        source.get_company("00126380")
    assert KEY not in str(caught.value)
    with pytest.raises(ValueError):
        source.get_company("1234")
    with pytest.raises(TypeError):
        source.get_company(126380)  # type: ignore[arg-type]
    assert len(fake.requests) == 1


def test_main_company(capsys: pytest.CaptureFixture[str]) -> None:
    """확인 명령 company가 칸을 찍고 키는 찍지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    fake = FakeDart(_company())
    assert main(["company", "--corp-code", "00126380"], lookup=lambda name: KEY, http=fake) == 0
    out = capsys.readouterr().out
    assert "industry_code='264'" in out and "fiscal_month=12" in out and KEY not in out


GCD = "http://dart.fss.or.kr/taxonomy/2019-10-01/ifrs/dart-gcd"
CURRENT = "PeriodCoveredbytheReportofCurrentFiscalYearorQuarterorHalfYearMember"


def _with_gcd(instance: bytes, end: str, member: str = CURRENT, context_id: str = "G") -> bytes:
    """옛 파일처럼 dart-gcd 이름 공간, PeriodAxis 문맥(scenario), DocumentPeriodEndDate를 더한다."""
    context = (
        f'<xbrli:context id="{context_id}"><xbrli:entity><xbrli:identifier scheme="http://dart.fss.or.kr">00164742</xbrli:identifier>'
        "</xbrli:entity><xbrli:period><xbrli:startDate>2022-01-01</xbrli:startDate><xbrli:endDate>2022-12-31"
        "</xbrli:endDate></xbrli:period><xbrli:scenario>"
        f'<xbrldi:explicitMember dimension="dart-gcd:PeriodAxis">dart-gcd:{member}</xbrldi:explicitMember>'
        "</xbrli:scenario></xbrli:context>"
    )
    fact = f'<dart-gcd:DocumentPeriodEndDate contextRef="{context_id}">{end}</dart-gcd:DocumentPeriodEndDate>'
    instance = instance.replace(b"<xbrli:unit ", (context + fact).encode() + b"<xbrli:unit ", 1)
    return instance.replace(b"xmlns:xbrli=", f'xmlns:dart-gcd="{GCD}" xmlns:xbrli='.encode(), 1)


def _malformed(body: bytes, report: DartReport, match: str) -> None:
    source, _ = _source(_ok(body))
    with pytest.raises(MarketDataError) as caught:
        source.get_xbrl_accounts(FIRST, report)
    assert caught.value.kind is FailureKind.MALFORMED and match in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_many_character_references_finish_quickly() -> None:
    """5MB의 문자 참조 되풀이도 몇 초 안에 읽는다(글 조각을 한 번에 잇는다).

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    import time

    note = '<dart:Note contextRef="CD">' + "&#65;" * 1_000_000 + "</dart:Note>"
    body = _zip(_instance(ANNUAL_FACTS + note))
    assert len(body) < 200_000
    root, _ = parse_xml(b"<x>" + b"&#65;" * 1_000_000 + b"</x>")
    assert root.text == "A" * 1_000_000
    started = time.monotonic()
    source, _ = _source(_ok(body))
    rows = source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)
    assert len(rows) == 14 and time.monotonic() - started < 10


def test_report_must_match_the_periods() -> None:
    """기간이 보고서보다 길면 MALFORMED(반기 파일을 Q1로, 사업보고서를 반기로), 문서 종류가 다르면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    contexts = _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30") + _context(
        "H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30"
    )
    half = _zip(_instance(_fact("ifrs-full:Revenue", "Q", "3") + _fact("ifrs-full:Revenue", "H", "5"), contexts=contexts))
    _malformed(half, DartReport.Q1, "181 days, longer than a Q1 report")
    _malformed(_zip(_instance(ANNUAL_FACTS)), DartReport.HALF, "365 days, longer than a HALF report")
    # 짧으면 거절하지 않고 표시한다: 반기 파일을 3분기로 읽으면 누적이 181일이고 보고서 길이에 맞지 않는다.
    source, _ = _source(_ok(half))
    revenue = _table(source.get_xbrl_accounts(FIRST, DartReport.Q3))[DartStatementBasis.CONSOLIDATED, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_days, revenue.current_cumulative_amount, revenue.cumulative_days) == (3, 91, 5, 181)
    assert revenue.report_length_ok is False
    # 문서 종류의 표시(id 앞머리)가 있으면 그것으로 막는다: 반기(HYA) 파일을 3분기로.
    marked = _with_gcd(
        _instance(_fact("ifrs-full:Revenue", "Q", "3") + _fact("ifrs-full:Revenue", "H", "5"), contexts=contexts),
        "2023-06-30",
        context_id=f"CFY2023dHYA_dart-gcd_PeriodAxis_dart-gcd_{CURRENT}",
    ).replace(b"2022-01-01</xbrli:startDate><xbrli:endDate>2022-12-31", b"2023-01-01</xbrli:startDate><xbrli:endDate>2023-06-30")
    _malformed(_zip(marked), DartReport.Q3, "the document is a HYA report, not Q3")
    source, _ = _source(_ok(_zip(marked)))
    revenue = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))[DartStatementBasis.CONSOLIDATED, DartXbrlItem.REVENUE]
    assert revenue.report_length_ok is True and revenue.cumulative_start == date(2023, 1, 1)


def _short(periods: list[tuple[str, str, str]], instant: str, report: DartReport) -> dict:
    """짧은 기간의 파일: (id, 첫날, 끝날)의 연결 기간 문맥마다 매출을, 끝날에 자산을 둔다."""
    contexts = _context("I", "ConsolidatedMember", end=instant) + "".join(
        _context(cid, "ConsolidatedMember", start=start, end=end) for cid, start, end in periods
    )
    facts = _fact("ifrs-full:Assets", "I", "77") + "".join(
        _fact("ifrs-full:Revenue", cid, str(100 + n)) for n, (cid, _, _) in enumerate(periods)
    )
    source, _ = _source(_ok(_zip(_instance(facts, contexts=contexts))))
    return _table(source.get_xbrl_accounts(FIRST, report))


def test_short_first_periods_are_kept_with_their_days() -> None:
    """신설·분할·SPAC의 짧은 첫 기간, 여섯 달·석 달 결산, 석 달치만 있는 반기 파일은 거절하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    consolidated = DartStatementBasis.CONSOLIDATED
    # 신설 회사의 첫 사업보고서: 4월 1일부터 12월 31일까지 275일.
    rows = _short([("Y", "2015-04-01", "2015-12-31")], "2015-12-31", DartReport.ANNUAL)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_start, revenue.current_days) == (100, date(2015, 4, 1), 275)
    assert revenue.current_cumulative_amount is None and revenue.report_length_ok is False
    assets = rows[consolidated, DartXbrlItem.TOTAL_ASSETS]
    assert (assets.current_amount, assets.current_days, assets.report_length_ok) == (77, None, False)
    # 여섯 달 결산의 사업보고서(182일)와 석 달 결산(92일).
    rows = _short([("Y", "2023-01-01", "2023-07-01")], "2023-07-01", DartReport.ANNUAL)
    assert rows[consolidated, DartXbrlItem.REVENUE].current_days == 182
    rows = _short([("Y", "2024-07-01", "2024-09-30")], "2024-09-30", DartReport.ANNUAL)
    assert rows[consolidated, DartXbrlItem.REVENUE].current_days == 92
    # 석 달치 문맥만 있는 반기 파일: 당기만 있고 누적은 모른다.
    rows = _short([("Q", "2023-04-01", "2023-06-30")], "2023-06-30", DartReport.HALF)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_days, revenue.current_cumulative_amount, revenue.cumulative_days) == (
        100,
        91,
        None,
        None,
    )
    # 분할로 3월 1일에 생긴 회사의 반기: 석 달치와 넉 달 누적(122일).
    rows = _short([("Q", "2023-04-01", "2023-06-30"), ("H", "2023-03-01", "2023-06-30")], "2023-06-30", DartReport.HALF)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount, revenue.cumulative_days) == (100, 101, 122)
    # SPAC의 짧은 첫 분기(50일): 당기이자 누적이다.
    rows = _short([("Q", "2023-02-10", "2023-03-31")], "2023-03-31", DartReport.Q1)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount, revenue.current_days, revenue.cumulative_days) == (
        100,
        100,
        50,
        50,
    )
    # 보통의 파일은 보고서 길이에 맞고 날 수가 함께 온다.
    rows = _short([("Y", "2022-01-01", "2022-12-31")], "2022-12-31", DartReport.ANNUAL)
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_days, revenue.report_length_ok, revenue.problem) == (365, True, None)


def test_conflicts_make_only_that_account_unknown() -> None:
    """같은 기간의 두 값과 통화의 어긋남은 그 계정만 모름으로 하고 까닭을 담는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(_ok(_zip(_instance(ANNUAL_FACTS + _fact("ifrs-full:Assets", "CI", "9")))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    consolidated = DartStatementBasis.CONSOLIDATED
    assets = rows[consolidated, DartXbrlItem.TOTAL_ASSETS]
    assert assets.current_amount is None and assets.problem is not None and "different values" in assets.problem
    assert rows[consolidated, DartXbrlItem.REVENUE].current_amount == 71257000
    assert rows[DartStatementBasis.SEPARATE, DartXbrlItem.TOTAL_ASSETS].current_amount == 130000
    # 모든 계정이 어긋나 값이 없어도 까닭이 있으므로 파일을 거절하지 않는다.
    lone = _fact("ifrs-full:Assets", "CI", "1") + _fact("ifrs-full:Assets", "CI", "2")
    source, _ = _source(_ok(_zip(_instance(lone))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    assert rows[consolidated, DartXbrlItem.TOTAL_ASSETS].problem is not None


def test_period_end_must_match_the_document() -> None:
    """가장 늦은 문맥의 끝날은 문서 정보의 끝날과 같아야 하고, 그 날에 끝나는 손익 기간이 있어야 한다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    source, _ = _source(_ok(_zip(_with_gcd(_instance(ANNUAL_FACTS), "2022-12-31"))))
    assert len(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)) == 14
    _malformed(_zip(_with_gcd(_instance(ANNUAL_FACTS), "2023-03-31")), DartReport.ANNUAL, "document period ends 2023-03-31")
    # 지난 기간의 차원에 붙은 끝날은 보지 않는다.
    other = _with_gcd(_instance(ANNUAL_FACTS), "2021-12-31", member="PeriodCoveredbyLastFiscalYearMember")
    source, _ = _source(_ok(_zip(other)))
    assert len(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)) == 14
    # 늦은 날의 엉뚱한 시점 문맥이 끝날이 되면 그날에 끝나는 손익 기간이 없다.
    contexts = (
        _context("CI", "ConsolidatedMember", end="2022-12-31")
        + _context("CD", "ConsolidatedMember", start="2022-01-01", end="2022-12-31")
        + _context("LATE", "ConsolidatedMember", end="2023-03-31")
    )
    _malformed(_zip(_instance(ANNUAL_FACTS, contexts=contexts)), DartReport.ANNUAL, "no duration context ends on 2023-03-31")


def test_standard_concepts_must_agree() -> None:
    """같은 뜻의 표준 개념이 같은 기간에 다른 값이면 그 계정만 모름, 같으면 앞의 개념을 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    consolidated = DartStatementBasis.CONSOLIDATED
    same = ANNUAL_FACTS + _fact("ifrs-full:ProfitLossFromOperatingActivities", "CD", "-32655000")
    source, _ = _source(_ok(_zip(_instance(same))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    assert rows[consolidated, DartXbrlItem.OPERATING_INCOME].concept == "dart_OperatingIncomeLoss"
    differ = ANNUAL_FACTS + _fact("ifrs-full:ProfitLossFromOperatingActivities", "CD", "-1")
    source, _ = _source(_ok(_zip(_instance(differ))))
    rows = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))
    operating = rows[consolidated, DartXbrlItem.OPERATING_INCOME]
    assert (operating.current_amount, operating.concept) == (None, None)
    assert operating.problem == "dart_OperatingIncomeLoss and ifrs-full_ProfitLossFromOperatingActivities disagree"
    assert rows[consolidated, DartXbrlItem.REVENUE].current_amount == 71257000
    # 한 파일에 옛 ifrs와 새 ifrs-full이 함께 있고 값이 다름.
    both = _instance(ANNUAL_FACTS + _fact("ifrs:Assets", "CI", "1")).replace(
        b"xmlns:xbrli=", f'xmlns:ifrs="{OLD_IFRS}" xmlns:xbrli='.encode(), 1
    )
    source, _ = _source(_ok(_zip(both)))
    assets = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))[consolidated, DartXbrlItem.TOTAL_ASSETS]
    assert assets.current_amount is None and "disagree" in (assets.problem or "")
    # 이름표가 같은 회사 계정 둘이 다르면 그것도 까닭을 담는다.
    facts = ANNUAL_FACTS.replace("ifrs-full:Revenue", "entity00164742:SalesA") + _fact("entity00164742:SalesB", "CD", "5")
    labels = _labels({"entity00164742_SalesA": "매출액", "entity00164742_SalesB": "매출액"})
    source, _ = _source(_ok(_zip(_instance(facts), labels)))
    revenue = _table(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL))[consolidated, DartXbrlItem.REVENUE]
    assert revenue.current_amount is None and revenue.problem == "company accounts entity00164742_SalesA and entity00164742_SalesB disagree"


def test_many_labels_with_one_name_finish_quickly() -> None:
    """같은 xlink:label의 이름표와 호가 아주 많아도(2MB 넘음) 몇 초 안에 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    import time

    count = 24_000
    body = "".join(
        f'<link:loc xlink:type="locator" xlink:href="e.xsd#entity00164742_X{n}" xlink:label="loc{n}"/>'
        '<link:label xlink:type="resource" xlink:label="same" xlink:role="http://www.xbrl.org/2003/role/label">매출액</link:label>'
        f'<link:labelArc xlink:type="arc" xlink:from="loc{n}" xlink:to="same"/>'
        for n in range(count)
    )
    labels = (
        '<?xml version="1.0" encoding="UTF-8"?><link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink"><link:labelLink>{body}</link:labelLink></link:linkbase>'
    ).encode()
    assert len(labels) > 2_000_000
    started = time.monotonic()
    source, _ = _source(_ok(_zip(_instance(ANNUAL_FACTS), labels)))
    assert len(source.get_xbrl_accounts(FIRST, DartReport.ANNUAL)) == 14
    assert time.monotonic() - started < 10


def test_compare_command_hides_the_key(capsys: pytest.CaptureFixture[str]) -> None:
    """견주는 명령의 오류 글에도 키가 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    fake = FakeDart(_ok(_zip(_instance(ANNUAL_FACTS + _fact("ifrs-full:Liabilities", "SI", KEY)))))
    argv = ["xbrl", "--receipt-no", FIRST, "--report", "ANNUAL"]
    assert main(argv, lookup=lambda name: KEY, http=fake) == 1
    captured = capsys.readouterr()
    assert "not a whole number" in captured.err and "***" in captured.err
    assert KEY not in captured.err and KEY not in captured.out


def _two_quarters(q: str, q2: str, half: str | None = "500") -> dict:
    """반기 파일: 끝날이 같은 석 달 기간 둘(91일 Q와 92일 Q2)과 누적."""
    contexts = (
        _context("I", "ConsolidatedMember", end="2023-06-30")
        + _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30")
        + _context("Q2", "ConsolidatedMember", start="2023-03-31", end="2023-06-30")
        + _context("H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30")
    )
    facts = _fact("ifrs-full:Assets", "I", "77")
    if q:
        facts += _fact("ifrs-full:Revenue", "Q", q)
    if q2:
        facts += _fact("ifrs-full:Revenue", "Q2", q2)
    if half is not None:
        facts += _fact("ifrs-full:Revenue", "H", half)
    source, _ = _source(_ok(_zip(_instance(facts, contexts=contexts))))
    return _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))


def test_two_three_month_periods_must_agree() -> None:
    """이번 끝날에 끝나는 석 달 기간이 둘이고 값이 다르면 그 계정만 모름, 같거나 한쪽만 있으면 이른 시작의 기간을 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    consolidated = DartStatementBasis.CONSOLIDATED
    revenue = _two_quarters("300", "301")[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount) == (None, None)
    assert revenue.problem == "ifrs-full_Revenue has different values for two three-month periods ending 2023-06-30"
    rows = _two_quarters("300", "300")
    revenue = rows[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount, revenue.problem) == (300, 500, None)
    # 가장 이른 시작(3월 31일, 92일)의 기간이 당기다.
    assert (revenue.current_start, revenue.current_days) == (date(2023, 3, 31), 92)
    assert rows[consolidated, DartXbrlItem.TOTAL_ASSETS].problem is None
    # 이른 시작(92일)의 기간에만 값이 있으면 견줄 것이 없다.
    revenue = _two_quarters("", "300")[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.problem) == (300, None)
    # 당기가 다른(91일) 석 달 기간에만 있어 비면 조용히 비우지 않고 까닭을 적는다(누적이 있어도 모름).
    revenue = _two_quarters("300", "")[consolidated, DartXbrlItem.REVENUE]
    assert (revenue.current_amount, revenue.current_cumulative_amount, revenue.current_days) == (None, None, None)
    assert revenue.problem == "ifrs-full_Revenue has the current value only for another three-month period ending 2023-06-30"


def test_two_three_month_periods_across_concepts() -> None:
    """석 달 기간이 둘이면 같은 뜻의 개념 사이에서도 견준다. 석 달 기간이 하나인 보통 파일의 답은 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    consolidated = DartStatementBasis.CONSOLIDATED
    contexts = (
        _context("I", "ConsolidatedMember", end="2023-06-30")
        + _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30")
        + _context("Q2", "ConsolidatedMember", start="2023-03-31", end="2023-06-30")
        + _context("H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30")
    )

    def operating(facts: str, labels: bytes | None = None):
        facts = _fact("ifrs-full:Assets", "I", "77") + facts
        source, _ = _source(_ok(_zip(_instance(facts, contexts=contexts), labels)))
        rows = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))
        return rows[consolidated, DartXbrlItem.OPERATING_INCOME], rows[consolidated, DartXbrlItem.REVENUE]

    # 앞 개념이 92일 기간에만 40, 뒤 개념이 91일 기간에만 41이면 모름.
    differ, _ = operating(_fact("dart:OperatingIncomeLoss", "Q2", "40") + _fact("ifrs-full:ProfitLossFromOperatingActivities", "Q", "41"))
    assert (differ.current_amount, differ.current_cumulative_amount, differ.concept) == (None, None, None)
    assert differ.problem == (
        "dart_OperatingIncomeLoss and ifrs-full_ProfitLossFromOperatingActivities "
        "have different values for two three-month periods ending 2023-06-30"
    )
    # 같으면 앞 개념의 92일 값을 쓰고 개념을 잇지 않는다(빈 칸을 채우지 않았다).
    same, _ = operating(_fact("dart:OperatingIncomeLoss", "Q2", "40") + _fact("ifrs-full:ProfitLossFromOperatingActivities", "Q", "40"))
    assert (same.current_amount, same.current_days, same.concept, same.problem) == (40, 92, "dart_OperatingIncomeLoss", None)
    # 뒤 개념이 누적만 채우고 91일 값이 다르면 모름.
    mixed, _ = operating(
        _fact("dart:OperatingIncomeLoss", "Q2", "40")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "Q", "41")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90")
    )
    assert mixed.current_amount is None and "two three-month periods" in (mixed.problem or "")
    # 두 개념 모두 91일 기간에만 있으면 당기가 비었다는 까닭.
    only, _ = operating(_fact("dart:OperatingIncomeLoss", "Q", "40") + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90"))
    assert (only.current_amount, only.current_cumulative_amount) == (None, None)
    assert only.problem == (
        "dart_OperatingIncomeLoss has the current value only for another three-month period ending 2023-06-30"
    )
    # 이름표로 찾은 회사 계정 둘도 같다.
    labels = _labels({"entity00164742_SalesA": "매출액", "entity00164742_SalesB": "매출액"})
    _, revenue = operating(_fact("entity00164742:SalesA", "Q2", "300") + _fact("entity00164742:SalesB", "Q", "301"), labels)
    assert revenue.current_amount is None
    assert revenue.problem == (
        "company accounts entity00164742_SalesA and entity00164742_SalesB "
        "have different values for two three-month periods ending 2023-06-30"
    )
    # 석 달 기간이 하나인 보통 파일: 나눠 가진 개념의 채움과 답이 앞과 같다.
    normal = (
        _context("I", "ConsolidatedMember", end="2023-06-30")
        + _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30")
        + _context("H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30")
    )
    facts = _fact("ifrs-full:Assets", "I", "77") + _fact("dart:OperatingIncomeLoss", "Q", "40") + _fact(
        "ifrs-full:ProfitLossFromOperatingActivities", "H", "90"
    )
    source, _ = _source(_ok(_zip(_instance(facts, contexts=normal))))
    row = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))[consolidated, DartXbrlItem.OPERATING_INCOME]
    assert (row.current_amount, row.current_cumulative_amount, row.problem) == (40, 90, None)


def test_split_concepts_fill_each_others_empty_column() -> None:
    """같은 뜻의 두 개념이 당기와 누적을 나눠 가지면 빈 칸을 채우고 개념을 +로 잇는다. 겹치는 칸이 다르면 모름.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    consolidated = DartStatementBasis.CONSOLIDATED
    contexts = (
        _context("I", "ConsolidatedMember", end="2023-06-30")
        + _context("Q", "ConsolidatedMember", start="2023-04-01", end="2023-06-30")
        + _context("H", "ConsolidatedMember", start="2023-01-01", end="2023-06-30")
    )

    def operating(facts: str, labels: bytes | None = None):
        facts = _fact("ifrs-full:Assets", "I", "77") + facts
        instance = _instance(facts, contexts=contexts).replace(
            b'<xbrli:unit id="KRW">', b'<xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit><xbrli:unit id="KRW">', 1
        )
        source, _ = _source(_ok(_zip(instance, labels)))
        rows = _table(source.get_xbrl_accounts(FIRST, DartReport.HALF))
        return rows[consolidated, DartXbrlItem.OPERATING_INCOME], rows[consolidated, DartXbrlItem.REVENUE]

    split, _ = operating(_fact("dart:OperatingIncomeLoss", "Q", "40") + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90"))
    assert (split.current_amount, split.current_cumulative_amount, split.currency) == (40, 90, "KRW")
    assert split.concept == "dart_OperatingIncomeLoss+ifrs-full_ProfitLossFromOperatingActivities"
    assert (split.current_days, split.cumulative_days, split.problem) == (91, 181, None)
    # 뒤의 개념이 빈 칸만 채우고 겹치는 칸은 같으면 앞의 값.
    same, _ = operating(
        _fact("dart:OperatingIncomeLoss", "Q", "40")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "Q", "40")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90")
    )
    assert (same.current_amount, same.current_cumulative_amount) == (40, 90)
    assert same.concept == "dart_OperatingIncomeLoss+ifrs-full_ProfitLossFromOperatingActivities"
    # 겹치는 칸이 다르면 나눠 가진 칸이 있어도 모름.
    differ, _ = operating(
        _fact("dart:OperatingIncomeLoss", "Q", "40")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "Q", "41")
        + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90")
    )
    assert (differ.current_amount, differ.concept) == (None, None)
    assert differ.problem == "dart_OperatingIncomeLoss and ifrs-full_ProfitLossFromOperatingActivities disagree"
    # 통화가 다르면 모름.
    money, _ = operating(_fact("dart:OperatingIncomeLoss", "Q", "40") + _fact("ifrs-full:ProfitLossFromOperatingActivities", "H", "90", unit="USD"))
    assert money.current_amount is None and "disagree" in (money.problem or "")
    # 이름표로 찾은 회사 계정 둘도 같다.
    labels = _labels({"entity00164742_SalesA": "매출액", "entity00164742_SalesB": "매출액"})
    _, revenue = operating(_fact("entity00164742:SalesA", "Q", "300") + _fact("entity00164742:SalesB", "H", "500"), labels)
    assert (revenue.current_amount, revenue.current_cumulative_amount) == (300, 500)
    assert revenue.concept == "entity00164742_SalesA+entity00164742_SalesB"
