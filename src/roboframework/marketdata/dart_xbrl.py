"""DART 재무제표 원본 파일(fnlttXbrl, ZIP 안의 XBRL)에서 우리가 쓰는 일곱 계정만 엄격히 읽는다.

부르기는 DartDisclosureSource가 한다. 외부 엔터티와 DOCTYPE을 열지 않고, ZIP과 XML의 크기를 제한한다.

@doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
"""

import enum
import io
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple
from xml.etree.ElementTree import Element
from xml.parsers import expat

from roboframework.marketdata.dart_financials import DartReport, DartStatementBasis

# ZIP과 XML의 한도.
# @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
MAX_MEMBERS = 500
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024

_XBRLI = "http://www.xbrl.org/2003/instance"
_XBRLDI = "http://xbrl.org/2006/xbrldi"
_LINK = "http://www.xbrl.org/2003/linkbase"
_XLINK = "http://www.w3.org/1999/xlink"
_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_LABEL_ROLE = "http://www.xbrl.org/2003/role/label"
# 옛 파일은 xbrl.iasb.org/.../ifrs, 2019년 무렵부터는 xbrl.ifrs.org/.../ifrs-full이다.
_IFRS_NS = re.compile(r"https?://xbrl\.(?:ifrs|iasb)\.org/taxonomy/[^/]+/ifrs(?:-full)?")
# 한국어 이름표 파일: 새 파일 entity…_lab-ko.xml, 옛 파일 labels\lab_<고유번호>-ko_<날짜>.xml.
_KOREAN_LABELS = re.compile(r"(?:.*lab-ko\.xml|lab_.*-ko_.*\.xml)")
_AXIS = "ConsolidatedAndSeparateFinancialStatementsAxis"
_MEMBERS = {
    "ConsolidatedMember": DartStatementBasis.CONSOLIDATED,
    "SeparateMember": DartStatementBasis.SEPARATE,
}
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_RECEIPT_NO = re.compile(r"[0-9]{14}")
_NUMBER = re.compile(r"(-?[0-9]+)(?:\.0+)?")
_SPACE = re.compile(r"\s+")

_IFRS = "ifrs"
_DART = "dart"
_EXTENSION = "extension"


class DartXbrlItem(enum.Enum):
    """읽는 일곱 계정.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """

    TOTAL_ASSETS = "자산총계"
    TOTAL_LIABILITIES = "부채총계"
    TOTAL_EQUITY = "자본총계"
    REVENUE = "매출액"
    OPERATING_INCOME = "영업이익"
    PRETAX_INCOME = "법인세비용차감전순이익"
    NET_INCOME = "당기순이익"


_BALANCE = frozenset({DartXbrlItem.TOTAL_ASSETS, DartXbrlItem.TOTAL_LIABILITIES, DartXbrlItem.TOTAL_EQUITY})

# 차례대로 찾는 표준 개념(이름 공간 무리, 이름).
_STANDARD: Mapping[DartXbrlItem, tuple[tuple[str, str], ...]] = {
    DartXbrlItem.TOTAL_ASSETS: ((_IFRS, "Assets"),),
    DartXbrlItem.TOTAL_LIABILITIES: ((_IFRS, "Liabilities"),),
    DartXbrlItem.TOTAL_EQUITY: ((_IFRS, "Equity"),),
    DartXbrlItem.REVENUE: ((_IFRS, "Revenue"),),
    DartXbrlItem.OPERATING_INCOME: ((_DART, "OperatingIncomeLoss"), (_IFRS, "ProfitLossFromOperatingActivities")),
    DartXbrlItem.PRETAX_INCOME: ((_IFRS, "ProfitLossBeforeTax"),),
    DartXbrlItem.NET_INCOME: ((_IFRS, "ProfitLoss"),),
}

# 회사 계정에서 찾는 한국어 표준 이름표(공백을 뺀 글).
_LABELS: Mapping[DartXbrlItem, frozenset[str]] = {
    DartXbrlItem.TOTAL_ASSETS: frozenset({"자산총계"}),
    DartXbrlItem.TOTAL_LIABILITIES: frozenset({"부채총계"}),
    DartXbrlItem.TOTAL_EQUITY: frozenset({"자본총계"}),
    DartXbrlItem.REVENUE: frozenset({"매출액", "수익(매출액)", "영업수익"}),
    DartXbrlItem.OPERATING_INCOME: frozenset({"영업이익", "영업이익(손실)", "영업손실"}),
    DartXbrlItem.PRETAX_INCOME: frozenset(
        {
            "법인세비용차감전순이익",
            "법인세비용차감전순이익(손실)",
            "법인세차감전순이익",
            "법인세차감전순이익(손실)",
        }
    ),
    DartXbrlItem.NET_INCOME: frozenset(
        {
            "당기순이익",
            "당기순이익(손실)",
            "분기순이익",
            "분기순이익(손실)",
            "반기순이익",
            "반기순이익(손실)",
        }
    ),
}

# 손익 계정의 기간 길이(일, 양 끝 포함).
_QUARTER = (80, 100)
_YEAR = (350, 380)
# 이름표에서 모으는 글(위 표의 글만). 열쇠마다 모이는 글 수를 묶어 셈이 제곱이 되지 않게 한다.
_KNOWN_LABELS = frozenset(text for texts in _LABELS.values() for text in texts)
# 보고서마다 이번 끝날에 끝나는 가장 긴 손익 기간의 길이(일).
_REPORT_LENGTH: Mapping[DartReport, tuple[int, int]] = {
    DartReport.Q1: _QUARTER,
    DartReport.HALF: (170, 190),
    DartReport.Q3: (260, 280),
    DartReport.ANNUAL: _YEAR,
}
_GCD = "dart-gcd"
_CURRENT_PERIOD = "PeriodCoveredbytheReportofCurrentFiscalYearorQuarterorHalfYearMember"
# 이번 기간 문맥의 id 앞머리 CFY<연도>d<종류>의 종류(DART의 id 관례, 견본 15개 모두).
_DOCUMENT_KIND = re.compile(r"C?FY[0-9]{4}d([A-Z]+)")
_KIND_REPORT = {"FQA": DartReport.Q1, "HYA": DartReport.HALF, "TQA": DartReport.Q3, "FY": DartReport.ANNUAL}


@dataclass(frozen=True, slots=True, kw_only=True)
class DartXbrlAccount:
    """한 판(접수번호)의 계정 한 줄. 금액의 뜻은 DartAccount와 같다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """

    receipt_no: str
    report: DartReport
    basis: DartStatementBasis
    item: DartXbrlItem
    period_end: date
    current_amount: int | None
    current_cumulative_amount: int | None
    currency: str | None
    concept: str | None
    current_start: date | None = None
    current_days: int | None = None
    cumulative_start: date | None = None
    cumulative_days: int | None = None
    report_length_ok: bool = True
    problem: str | None = None


class XbrlFiles(NamedTuple):
    """ZIP에서 꺼낸 인스턴스와 한국어 이름표.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """

    instance_name: str
    instance: bytes
    labels: bytes | None


class _Context(NamedTuple):
    basis: DartStatementBasis
    start: date | None
    end: date


class _Periods(NamedTuple):
    """이번 끝날에 끝나는, 당기와 누적으로 고른 기간의 첫날(없으면 None)과 보고서 길이에 맞는지.

    quarters는 이번 끝날에 끝나는 석 달 길이 기간의 첫날 모두(이른 차례)다. 둘 이상이면 값이 같은지 본다.
    """

    end: date
    current: date | None
    cumulative: date | None
    report_length_ok: bool
    quarters: tuple[date, ...] = ()


class _Conflict(ValueError):
    """한 계정의 값이 어긋남. 파일이 아니라 그 계정만 모름으로 한다."""


class _Fact(NamedTuple):
    """읽을 문맥의 사실. 숫자와 단위는 쓰는 개념의 것만 읽는다(다른 사실의 모양으로 실패하지 않는다)."""

    context: _Context
    text: str | None  # xsi:nil이면 None
    unit: str | None  # 하나의 measure가 아니면 None
    concept: str


def check_receipt(receipt_no: str, report: DartReport) -> None:
    """부르기 전의 인자 검사.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    if not isinstance(receipt_no, str):
        raise TypeError(f"receipt_no must be str, got {type(receipt_no).__name__}")
    if _RECEIPT_NO.fullmatch(receipt_no) is None:
        raise ValueError("receipt_no must be 14 digits")
    if not isinstance(report, DartReport):
        raise TypeError(f"report must be DartReport, got {type(report).__name__}")


def xbrl_files(body: bytes) -> XbrlFiles:
    """ZIP에서 인스턴스(.xbrl) 하나와 한국어 이름표(lab-ko.xml) 하나까지를 크기를 지키며 꺼낸다.

    틀리면 ValueError 또는 zipfile.BadZipFile.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        if len(members) > MAX_MEMBERS:
            raise ValueError(f"zip holds more than {MAX_MEMBERS} files")
        if sum(info.file_size for info in members) > MAX_TOTAL_BYTES:
            raise ValueError(f"zip unpacks to more than {MAX_TOTAL_BYTES} bytes")
        instances = [info for info in members if info.filename.lower().endswith(".xbrl")]
        labels = [info for info in members if _KOREAN_LABELS.fullmatch(_base_name(info.filename))]
        if len(instances) != 1:
            raise ValueError(f"zip must hold one .xbrl instance, got {len(instances)}")
        if len(labels) > 1:
            raise ValueError(f"zip holds {len(labels)} Korean label files")
        instance = _read_member(archive, instances[0])
        label = _read_member(archive, labels[0]) if labels else None
    if len(instance) + len(label or b"") > MAX_TOTAL_BYTES:
        raise ValueError(f"zip unpacks to more than {MAX_TOTAL_BYTES} bytes")
    return XbrlFiles(instances[0].filename, instance, label)


def parse_xbrl_zip(body: bytes, receipt_no: str, report: DartReport) -> tuple[DartXbrlAccount, ...]:
    """ZIP을 읽어 연결·별도마다 일곱 계정의 줄을 만든다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    try:
        files = xbrl_files(body)
    except zipfile.BadZipFile as error:
        raise ValueError(f"bad zip: {error}") from None
    return parse_xbrl(files, receipt_no, report)


def parse_xbrl(files: XbrlFiles, receipt_no: str, report: DartReport) -> tuple[DartXbrlAccount, ...]:
    """꺼낸 인스턴스와 이름표를 읽는다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    root, prefixes = parse_xml(files.instance)
    names = {uri: prefix for prefix, uri in prefixes.items()}
    labels = _labels(files.labels) if files.labels is not None else {}
    contexts = _contexts(root, prefixes)
    if not contexts:
        # 파일은 있는데 아는 문맥이 없으면 조용히 비우지 않는다.
        raise ValueError("XBRL has no context with only the consolidated/separate dimension")
    period_end = max(context.end for context in contexts.values())
    periods = _check_period(root, prefixes, names, contexts, period_end, report)
    units = _units(root)
    facts = _facts(root, names, contexts, units)
    rows: list[DartXbrlAccount] = []
    for basis in DartStatementBasis:
        if not any(context.basis is basis for context in contexts.values()):
            continue
        for item in DartXbrlItem:
            current, cumulative, currency, concept, problem = _pick(item, basis, periods, facts, labels)
            income = item not in _BALANCE
            current_start = periods.current if income and current is not None else None
            cumulative_start = periods.cumulative if income and cumulative is not None else None
            rows.append(
                DartXbrlAccount(
                    receipt_no=receipt_no,
                    report=report,
                    basis=basis,
                    item=item,
                    period_end=period_end,
                    current_amount=current,
                    current_cumulative_amount=cumulative,
                    currency=currency,
                    concept=concept,
                    current_start=current_start,
                    current_days=None if current_start is None else (period_end - current_start).days + 1,
                    cumulative_start=cumulative_start,
                    cumulative_days=None if cumulative_start is None else (period_end - cumulative_start).days + 1,
                    report_length_ok=periods.report_length_ok,
                    problem=problem,
                )
            )
    if all(row.current_amount is None and row.current_cumulative_amount is None and row.problem is None for row in rows):
        raise ValueError("XBRL has none of the seven accounts in the current period")
    return tuple(rows)


def parse_xml(data: bytes) -> tuple[Element, dict[str, str]]:
    """DOCTYPE과 엔터티 선언을 거부하며 XML을 읽는다. (뿌리, 접두어→이름 공간)을 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    prefixes: dict[str, str] = {}
    stack: list[Element] = []
    # 글 조각은 목록에 모았다가 요소가 끝날 때 한 번에 잇는다(이어 붙이기의 제곱 시간을 막음).
    chunks: list[list[str]] = []
    roots: list[Element] = []

    def name(raw: str) -> str:
        return "{" + raw if "}" in raw else raw

    def start(tag: str, attributes: dict[str, str]) -> None:
        element = Element(name(tag), {name(k): v for k, v in attributes.items()})
        if stack:
            stack[-1].append(element)
        else:
            roots.append(element)
        stack.append(element)
        chunks.append([])

    def end(_tag: str) -> None:
        element = stack.pop()
        pieces = chunks.pop()
        if pieces and len(element) == 0:
            element.text = "".join(pieces)

    def text(data: str) -> None:
        if stack and len(stack[-1]) == 0:
            chunks[-1].append(data)

    def namespace(prefix: str | None, uri: str) -> None:
        key = prefix or ""
        if prefixes.setdefault(key, uri) != uri:
            raise ValueError(f"prefix {key!r} is bound to two namespaces")

    def forbid(*_: object) -> None:
        raise ValueError("XML must not declare a DOCTYPE or entities")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.StartNamespaceDeclHandler = namespace
    parser.StartDoctypeDeclHandler = forbid
    parser.EntityDeclHandler = forbid
    parser.UnparsedEntityDeclHandler = forbid
    parser.ExternalEntityRefHandler = forbid
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise ValueError(f"broken XML: {error}") from None
    if len(roots) != 1:
        raise ValueError("XML has no root element")
    return roots[0], prefixes


def parse_number(text: str) -> int:
    """사실의 숫자 글을 정수로. 소수 부분은 모두 0이어야 한다.

    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    """
    match = _NUMBER.fullmatch(text.strip())
    if match is None:
        raise ValueError(f"fact is not a whole number: {text.strip()!r}")
    return int(match[1])


def _base_name(name: str) -> str:
    """ZIP 안 이름의 마지막 조각. 옛 파일은 폴더를 역슬래시로 나눈다."""
    return re.split(r"[\\/]", name)[-1].lower()


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > MAX_FILE_BYTES:
        raise ValueError(f"{info.filename} is larger than {MAX_FILE_BYTES} bytes")
    with archive.open(info) as handle:
        # 적힌 크기를 믿지 않고 한도보다 1바이트 더 읽어 본다.
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"{info.filename} is larger than {MAX_FILE_BYTES} bytes")
    return data


def _family(uri: str, prefix: str) -> str:
    if _IFRS_NS.fullmatch(uri):
        return _IFRS
    if prefix == _DART:
        return _DART
    return _EXTENSION


def _qname(text: str, prefixes: Mapping[str, str]) -> tuple[str, str] | None:
    """'접두어:이름'을 (이름 공간, 이름)으로. 모르는 접두어면 None."""
    prefix, _, local = text.strip().rpartition(":")
    uri = prefixes.get(prefix)
    return None if uri is None else (uri, local)


def _day(element: Element | None, what: str) -> date:
    text = "" if element is None else (element.text or "").strip()
    if _DAY.fullmatch(text) is None:
        raise ValueError(f"{what} is not a YYYY-MM-DD date: {text!r}")
    return date.fromisoformat(text)


def _contexts(root: Element, prefixes: Mapping[str, str]) -> dict[str, _Context]:
    """연결·별도 차원 하나만 있는 문맥만 돌려준다."""
    found: dict[str, _Context] = {}
    seen: set[str] = set()
    for context in root.iter(f"{{{_XBRLI}}}context"):
        context_id = context.get("id") or ""
        if not context_id or context_id in seen:
            raise ValueError(f"context id {context_id!r} is empty or repeated")
        seen.add(context_id)
        period = context.find(f"{{{_XBRLI}}}period")
        if period is None:
            raise ValueError(f"context {context_id!r} has no period")
        instant = period.find(f"{{{_XBRLI}}}instant")
        if instant is not None:
            start, end = None, _day(instant, "instant")
        elif period.find(f"{{{_XBRLI}}}forever") is not None:
            continue
        else:
            start = _day(period.find(f"{{{_XBRLI}}}startDate"), "startDate")
            end = _day(period.find(f"{{{_XBRLI}}}endDate"), "endDate")
            if start > end:
                raise ValueError(f"context {context_id!r} starts after it ends")
        # 옛 파일(2023년 접수까지)은 차원을 scenario에, 2024년 접수부터는 segment에 둔다. 둘을 합쳐 본다.
        dimensions = [
            child
            for holder in (
                context.find(f"{{{_XBRLI}}}entity/{{{_XBRLI}}}segment"),
                context.find(f"{{{_XBRLI}}}scenario"),
            )
            if holder is not None
            for child in holder
        ]
        if len(dimensions) != 1:
            continue
        (member,) = dimensions
        if member.tag != f"{{{_XBRLDI}}}explicitMember":
            continue
        axis = _qname(member.get("dimension") or "", prefixes)
        value = _qname(member.text or "", prefixes)
        if axis is None or value is None:
            continue
        if not (_IFRS_NS.fullmatch(axis[0]) and axis[1] == _AXIS and _IFRS_NS.fullmatch(value[0])):
            continue
        basis = _MEMBERS.get(value[1])
        if basis is not None:
            found[context_id] = _Context(basis, start, end)
    return found


def _check_period(
    root: Element,
    prefixes: Mapping[str, str],
    names: Mapping[str, str],
    contexts: Mapping[str, _Context],
    period_end: date,
    report: DartReport,
) -> _Periods:
    """끝날을 문서 정보와, 보고서를 문서 종류·가장 긴 손익 기간과 맞춰 보고 당기·누적의 기간을 고른다.

    기간이 보고서보다 길거나 표시와 어긋나면 ValueError. 짧으면 거절하지 않고 있는 기간을 고른다.
    """
    stated, kinds = _document_period_end(root, prefixes, names)
    if stated is not None and stated != period_end:
        raise ValueError(f"latest context ends {period_end} but the document period ends {stated}")
    wrong = {kind for kind in kinds if _KIND_REPORT.get(kind, report) is not report}
    if wrong:
        raise ValueError(f"the document is a {'/'.join(sorted(wrong))} report, not {report.name}")
    starts = sorted({c.start for c in contexts.values() if c.start is not None and c.end == period_end})
    if not starts:
        raise ValueError(f"no duration context ends on {period_end}")

    def days(start: date) -> int:
        return (period_end - start).days + 1

    longest = starts[0]
    low, high = _REPORT_LENGTH[report]
    if days(longest) > high:
        raise ValueError(
            f"longest period ending {period_end} is {days(longest)} days, longer than a {report.name} report ({low}~{high})"
        )
    fits = low <= days(longest)
    quarters = tuple(start for start in starts if _QUARTER[0] <= days(start) <= _QUARTER[1])
    quarter = quarters[0] if quarters else None
    if report is DartReport.ANNUAL:
        # 사업보고서: 한 해(또는 그보다 짧은 회계연도 전체)가 당기이고 누적은 없다.
        return _Periods(period_end, longest, None, fits, quarters)
    if report is DartReport.Q1:
        current = quarter if quarter is not None else (longest if days(longest) < _QUARTER[0] else None)
        return _Periods(period_end, current, current, fits, quarters)
    # 반기·3분기: 석 달치가 당기, 회계연도의 처음부터가 누적(짧은 회계연도면 그보다 짧은 기간).
    cumulative = longest if days(longest) > _QUARTER[1] else None
    return _Periods(period_end, quarter, cumulative, fits, quarters)


def _document_period_end(
    root: Element, prefixes: Mapping[str, str], names: Mapping[str, str]
) -> tuple[date | None, set[str]]:
    """이번 보고서 기간 차원의 dart-gcd:DocumentPeriodEndDate(없으면 None)와 그 문맥 id의 문서 종류들."""
    current: set[str] = set()
    for context in root.iter(f"{{{_XBRLI}}}context"):
        dimensions = [
            child
            for holder in (
                context.find(f"{{{_XBRLI}}}entity/{{{_XBRLI}}}segment"),
                context.find(f"{{{_XBRLI}}}scenario"),
            )
            if holder is not None
            for child in holder
        ]
        if len(dimensions) != 1 or dimensions[0].tag != f"{{{_XBRLDI}}}explicitMember":
            continue
        axis = _qname(dimensions[0].get("dimension") or "", prefixes)
        member = _qname(dimensions[0].text or "", prefixes)
        if axis is None or member is None:
            continue
        if names.get(axis[0]) == _GCD and axis[1] == "PeriodAxis" and member[1] == _CURRENT_PERIOD:
            current.add(context.get("id") or "")
    found: set[date] = set()
    for element in root:
        if not element.tag.startswith("{"):
            continue
        uri, _, local = element.tag[1:].partition("}")
        if names.get(uri) == _GCD and local == "DocumentPeriodEndDate" and element.get("contextRef") in current:
            found.add(_day(element, "DocumentPeriodEndDate"))
    if len(found) > 1:
        raise ValueError(f"the document states {len(found)} different period end dates")
    kinds = {match[1] for match in (_DOCUMENT_KIND.match(context_id) for context_id in current) if match}
    return next(iter(found), None), kinds


def _units(root: Element) -> dict[str, str]:
    units: dict[str, str] = {}
    for unit in root.iter(f"{{{_XBRLI}}}unit"):
        unit_id = unit.get("id") or ""
        measures = unit.findall(f"{{{_XBRLI}}}measure")
        if len(measures) == 1 and len(unit) == 1:
            units[unit_id] = (measures[0].text or "").strip().rpartition(":")[2]
    return units


def _facts(
    root: Element,
    names: Mapping[str, str],
    contexts: Mapping[str, _Context],
    units: Mapping[str, str],
) -> dict[tuple[str, str, str], list[_Fact]]:
    """(무리, 접두어, 이름)마다 읽을 문맥의 사실들."""
    facts: dict[tuple[str, str, str], list[_Fact]] = {}
    for element in root:
        if not element.tag.startswith("{"):
            continue
        uri, _, local = element.tag[1:].partition("}")
        if uri in (_XBRLI, _LINK) or "contextRef" not in element.attrib:
            continue
        context = contexts.get(element.attrib["contextRef"])
        if context is None:
            continue
        prefix = names.get(uri, "")
        family = _family(uri, prefix)
        unit_ref = element.get("unitRef")
        if unit_ref is None:
            continue
        text = None if element.get(_NIL) == "true" else (element.text or "")
        fact = _Fact(context, text, units.get(unit_ref), f"{prefix}_{local}")
        facts.setdefault((family, prefix, local), []).append(fact)
    return facts


def _labels(data: bytes) -> dict[str, frozenset[str]]:
    """이름표 링크베이스에서 요소 조각(#뒤)마다 공백을 뺀 한국어 표준 이름표."""
    root, _ = parse_xml(data)
    found: dict[str, set[str]] = {}
    for link in root.iter(f"{{{_LINK}}}labelLink"):
        locations: dict[str, str] = {}
        texts: dict[str, set[str]] = {}
        for child in link:
            label = child.get(f"{{{_XLINK}}}label") or ""
            if child.tag == f"{{{_LINK}}}loc":
                locations[label] = (child.get(f"{{{_XLINK}}}href") or "").rpartition("#")[2]
            elif child.tag == f"{{{_LINK}}}label":
                role = child.get(f"{{{_XLINK}}}role") or _LABEL_ROLE
                text = _SPACE.sub("", child.text or "")
                if role == _LABEL_ROLE and text in _KNOWN_LABELS:
                    texts.setdefault(label, set()).add(text)
        for arc in link.iter(f"{{{_LINK}}}labelArc"):
            fragment = locations.get(arc.get(f"{{{_XLINK}}}from") or "")
            wanted = texts.get(arc.get(f"{{{_XLINK}}}to") or "")
            if fragment and wanted:
                found.setdefault(fragment, set()).update(wanted)
    return {fragment: frozenset(values) for fragment, values in found.items()}


def _length(context: _Context) -> int:
    assert context.start is not None
    return (context.end - context.start).days + 1


def _one(facts: list[_Fact], what: str) -> tuple[int | None, str | None]:
    values: set[tuple[int, str]] = set()
    for fact in facts:
        if fact.text is None:
            continue
        if fact.unit is None:
            raise ValueError(f"{fact.concept} uses a unit that is not one measure")
        values.add((parse_number(fact.text), fact.unit))
    if len(values) > 1:
        raise _Conflict(f"{what} has different values for the same period")
    if not values:
        return None, None
    ((value, currency),) = values
    return value, currency


def _amounts(
    item: DartXbrlItem,
    basis: DartStatementBasis,
    periods: _Periods,
    facts: list[_Fact],
    what: str,
) -> tuple[int | None, int | None, str | None]:
    mine = [f for f in facts if f.context.basis is basis and f.context.end == periods.end]
    if item in _BALANCE:
        current, currency = _one([f for f in mine if f.context.start is None], what)
        return current, None, currency

    def during(start: date | None) -> tuple[int | None, str | None]:
        if start is None:
            return None, None
        value, currency = _one([f for f in mine if f.context.start == start], what)
        if value is not None and start in periods.quarters:
            # 이번 끝날에 끝나는 다른 석 달 기간에 다른 값이 있으면 어느 것이 석 달치인지 모른다.
            for other in periods.quarters:
                if other == start:
                    continue
                theirs = _one([f for f in mine if f.context.start == other], what)
                if theirs[0] is not None and theirs != (value, currency):
                    raise _Conflict(f"{what} has different values for two three-month periods ending {periods.end}")
        return value, currency

    current, currency = during(periods.current)
    cumulative, cumulative_currency = during(periods.cumulative)
    if currency is not None and cumulative_currency is not None and currency != cumulative_currency:
        raise _Conflict(f"{what} has different currencies for the current and the cumulative period")
    return current, cumulative, currency or cumulative_currency


def _pick(
    item: DartXbrlItem,
    basis: DartStatementBasis,
    periods: _Periods,
    facts: Mapping[tuple[str, str, str], list[_Fact]],
    labels: Mapping[str, frozenset[str]],
) -> tuple[int | None, int | None, str | None, str | None, str | None]:
    """(당기, 누적, 통화, 개념, 문제). 표준 개념을 먼저, 없으면 이름표가 맞는 회사 계정.

    값이 어긋나면 그 계정만 모름으로 하고 까닭을 문제에 담는다.
    """
    unknown = (None, None, None, None)
    standard: list[tuple[tuple[int | None, int | None, str | None], str]] = []
    standard_others: list[tuple[tuple[int, str], str]] = []
    try:
        for family, local in _STANDARD[item]:
            for (found_family, prefix, found_local), found in sorted(facts.items()):
                if (found_family, found_local) != (family, local):
                    continue
                concept = f"{prefix}_{local}"
                amounts = _amounts(item, basis, periods, found, concept)
                if amounts[0] is not None or amounts[1] is not None:
                    standard.append((amounts, concept))
                standard_others.extend((value, concept) for value in _other_quarters(item, basis, periods, found, concept))
    except _Conflict as conflict:
        return (*unknown, str(conflict))
    if standard or standard_others:
        return _finish(standard, standard_others, periods, "")
    wanted = _LABELS[item]
    picked: list[tuple[tuple[int | None, int | None, str | None], str]] = []
    picked_others: list[tuple[tuple[int, str], str]] = []
    try:
        for (family, prefix, local), found in sorted(facts.items()):
            concept = f"{prefix}_{local}"
            if family != _EXTENSION or not labels.get(concept, frozenset()) & wanted:
                continue
            amounts = _amounts(item, basis, periods, found, concept)
            if amounts[0] is not None or amounts[1] is not None:
                picked.append((amounts, concept))
            picked_others.extend((value, concept) for value in _other_quarters(item, basis, periods, found, concept))
    except _Conflict as conflict:
        return (*unknown, str(conflict))
    if not picked and not picked_others:
        return (*unknown, None)
    return _finish(picked, picked_others, periods, "company accounts ")


def _other_quarters(
    item: DartXbrlItem,
    basis: DartStatementBasis,
    periods: _Periods,
    facts: list[_Fact],
    what: str,
) -> set[tuple[int, str]]:
    """당기로 고른 석 달 기간 말고, 이번 끝날에 끝나는 다른 석 달 기간들에 있는 (값, 통화)."""
    if item in _BALANCE or periods.current is None or periods.current not in periods.quarters:
        return set()
    mine = [f for f in facts if f.context.basis is basis and f.context.end == periods.end]
    found: set[tuple[int, str]] = set()
    for other in periods.quarters:
        if other == periods.current:
            continue
        value, currency = _one([f for f in mine if f.context.start == other], what)
        if value is not None and currency is not None:
            found.add((value, currency))
    return found


def _finish(
    candidates: list[tuple[tuple[int | None, int | None, str | None], str]],
    others: list[tuple[tuple[int, str], str]],
    periods: _Periods,
    kind: str,
) -> tuple[int | None, int | None, str | None, str | None, str | None]:
    """같은 뜻의 개념들을 합치고, 다른 석 달 기간의 값과 견준다(개념이 달라도). 어긋나거나 당기가 다른 석 달
    기간에만 있어 비었으면 그 계정만 모름이다."""
    unknown = (None, None, None, None)
    merged: tuple[int | None, int | None, str | None, str] | None = None
    if candidates:
        merged, disagree = _merge(candidates)
        if disagree is not None:
            return (*unknown, f"{kind}{disagree[0]} and {disagree[1]} disagree")
    if merged is not None and merged[0] is not None:
        for value, concept in sorted(others):
            if value != (merged[0], merged[2]):
                return (
                    *unknown,
                    f"{kind}{merged[3]} and {concept} have different values for two three-month periods ending {periods.end}",
                )
        return (*merged, None)
    if others:
        names = "+".join(sorted({concept for _, concept in others}))
        return (*unknown, f"{kind}{names} has the current value only for another three-month period ending {periods.end}")
    assert merged is not None
    return (*merged, None)


def _merge(
    candidates: list[tuple[tuple[int | None, int | None, str | None], str]],
) -> tuple[tuple[int | None, int | None, str | None, str] | None, tuple[str, str] | None]:
    """같은 뜻의 개념들을 차례로 합친다: 겹치는 칸(당기, 누적, 통화)이 다르면 (None, (앞, 뒤)), 아니면 앞의 값에
    빈 칸만 뒤의 값으로 채워 ((당기, 누적, 통화, 개념), None). 빈 칸을 채운 개념은 `+`로 잇는다."""
    (first, concept), *others = candidates
    values = list(first)
    used = [concept]
    for amounts, other in others:
        for mine, theirs in zip(values[:2], amounts[:2], strict=True):
            if mine is not None and theirs is not None and mine != theirs:
                return None, (concept, other)
        if values[2] is not None and amounts[2] is not None and values[2] != amounts[2]:
            return None, ("+".join(used), other)
        filled = False
        for index in (0, 1):
            if values[index] is None and amounts[index] is not None:
                values[index] = amounts[index]
                filled = True
        if filled:
            values[2] = values[2] or amounts[2]
            used.append(other)
    return (values[0], values[1], values[2], "+".join(used)), None
