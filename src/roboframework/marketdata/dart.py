"""금융감독원 전자공시(DART) 오픈API로 공시 목록과 회사 고유번호 목록을 받는 연결과 확인 명령.

공시 조회만 한다. 주문·계좌와는 관계가 없다.

@doc: knowledge/semantic/design/Connectors.md#65-dart-공시-목록
"""

import argparse
import enum
import hashlib
import io
import json
import logging
import re
import sys
import urllib.parse
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from types import MappingProxyType
from xml.etree import ElementTree

from roboframework.market import Market
from roboframework.marketdata.dart_financials import (
    DartAccount,
    DartReport,
    check_request,
    parse_accounts,
)
from roboframework.marketdata.dart_xbrl import (
    DartXbrlAccount,
    check_receipt,
    parse_xbrl,
    parse_xbrl_zip,
    xbrl_files,
)
from roboframework.marketdata.http import (
    LARGE_TOTAL_SECONDS,
    TOTAL_SECONDS,
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    send_request,
    urllib_http,
)
from roboframework.marketdata.pacing import CallPacer
from roboframework.marketdata.source import FailureKind, MarketDataError, malformed_error

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_BASE_URL = "https://opendart.fss.or.kr/api"
_KEY_NAME = "DART_API_KEY"
_PAGE_COUNT = 100
_MAX_RANGE = timedelta(days=90)
_MAX_UNZIPPED = 200 * 1024 * 1024
_DEFAULT_CALL_INTERVAL = timedelta(seconds=1)
# DART가 요청을 거절할 때 302로 넘기는 쪽. 거절하는 규칙은 모른다.
# @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
_ERROR_PAGE = "error1.html"
# 답이 커서 더 오래 기다리는 기능.
# @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
_LARGE_ANSWERS = frozenset({"corpCode.xml", "fnlttXbrl.xml", "fnlttMultiAcnt.json"})
_HOST = "opendart.fss.or.kr"

_OK = "000"
_NO_DATA = "013"
_FILE_MISSING = "014"
_AUTH_CODES = frozenset({"010", "011", "012", "901"})
_LIMIT_CODES = frozenset({"020"})
_TRANSIENT_CODES = frozenset({"800"})

_KEY = re.compile(r"[0-9A-Za-z]{40}")
_CORP_CODE = re.compile(r"[0-9]{8}")
_RECEIPT_NO = re.compile(r"[0-9]{14}")
_STOCK_CODE = re.compile(r"[0-9A-Z]{6}")
_DAY = re.compile(r"[0-9]{8}")
_INDUSTRY = re.compile(r"[0-9]{1,6}")
_MONTH = re.compile(r"[0-9]{2}")
_ZIP_MAGIC = b"PK\x03\x04"


class DartCorpClass(enum.StrEnum):
    """DART의 법인구분. 값은 요청과 응답의 corp_cls다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """

    KOSPI = "Y"
    KOSDAQ = "K"
    KONEX = "N"
    OTHER = "E"


class DartDisclosureType(enum.StrEnum):
    """DART의 공시 유형. 값은 요청의 pblntf_ty다. 재무제표를 모을 때는 REGULAR(정기공시)만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """

    REGULAR = "A"
    MAJOR = "B"
    ISSUANCE = "C"
    OWNERSHIP = "D"
    OTHER = "E"
    AUDIT = "F"
    FUND = "G"
    SECURITIZATION = "H"
    EXCHANGE = "I"
    FAIR_TRADE = "J"


class DartApiError(MarketDataError):
    """DART가 실패를 알렸다. status는 HTTP 상태, code는 DART의 status 코드다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None,
        code: str | None = None,
        kind: FailureKind | None = None,
    ) -> None:
        super().__init__(message, kind=kind, code=code)
        self.status = status


class DartAuthError(DartApiError):
    """키가 없거나 거부되었거나 IP가 막혔다. 고치기 전에는 다시 불러도 소용없다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """


class DartLimitError(DartApiError):
    """요청 한도를 넘었다. 그날은 멈춘다.

    @doc: knowledge/semantic/design/Connectors.md#654-오류와-한도
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class Disclosure:
    """공시 하나. 접수번호로 원문을 찾을 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    """

    receipt_no: str
    corp_code: str
    corp_class: DartCorpClass
    corp_name: str
    stock_code: str | None
    report_name: str
    filer_name: str
    receipt_date: date
    remarks: str = ""

    def __post_init__(self) -> None:
        _require_pattern(self.receipt_no, _RECEIPT_NO, "receipt_no")
        _require_pattern(self.corp_code, _CORP_CODE, "corp_code")
        if not isinstance(self.corp_class, DartCorpClass):
            raise TypeError(f"corp_class must be DartCorpClass, got {type(self.corp_class).__name__}")
        if self.stock_code is not None:
            _require_pattern(self.stock_code, _STOCK_CODE, "stock_code")
        for name in ("corp_name", "report_name", "filer_name"):
            _require_text(getattr(self, name), name)
        _require_day(self.receipt_date, "receipt_date")
        if not isinstance(self.remarks, str):
            raise TypeError(f"remarks must be str, got {type(self.remarks).__name__}")

    @property
    def available_at(self) -> datetime:
        """쓸 수 있다고 보는 첫 시각. 시각을 모르므로 접수일 다음 날 0시(한국 시각)다."""
        return datetime.combine(self.receipt_date + timedelta(days=1), time(0), _KST)


@dataclass(frozen=True, slots=True, kw_only=True)
class DartCorpCode:
    """공시대상회사 하나의 고유번호와 종목코드.

    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    """

    corp_code: str
    corp_name: str
    english_name: str | None
    stock_code: str | None
    modify_date: date

    def __post_init__(self) -> None:
        _require_pattern(self.corp_code, _CORP_CODE, "corp_code")
        _require_text(self.corp_name, "corp_name")
        if self.english_name is not None:
            _require_text(self.english_name, "english_name")
        if self.stock_code is not None:
            _require_pattern(self.stock_code, _STOCK_CODE, "stock_code")
        _require_day(self.modify_date, "modify_date")


@dataclass(frozen=True, slots=True, kw_only=True)
class DartCompany:
    """기업개황의 업종 코드와 결산월. 부른 날의 값이고 지난 이력이 아니다.

    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """

    corp_code: str
    corp_name: str
    stock_name: str | None
    stock_code: str | None
    corp_class: DartCorpClass
    industry_code: str | None
    fiscal_month: int
    established: date | None

    def __post_init__(self) -> None:
        _require_pattern(self.corp_code, _CORP_CODE, "corp_code")
        _require_text(self.corp_name, "corp_name")
        if self.stock_name is not None:
            _require_text(self.stock_name, "stock_name")
        if self.stock_code is not None:
            _require_pattern(self.stock_code, _STOCK_CODE, "stock_code")
        if not isinstance(self.corp_class, DartCorpClass):
            raise TypeError("corp_class must be DartCorpClass")
        if self.industry_code is not None:
            _require_pattern(self.industry_code, _INDUSTRY, "industry_code")
        if isinstance(self.fiscal_month, bool) or not isinstance(self.fiscal_month, int):
            raise TypeError("fiscal_month must be int")
        if not 1 <= self.fiscal_month <= 12:
            raise ValueError(f"fiscal_month must be 1 to 12, got {self.fiscal_month}")
        if self.established is not None:
            _require_day(self.established, "established")


def stock_code_map(codes: Iterable[DartCorpCode]) -> Mapping[str, DartCorpCode]:
    """종목코드가 있는 회사를 종목코드로 찾는 표. 겹치면 최종변경일자가 늦은 쪽을 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    """
    table: dict[str, DartCorpCode] = {}
    for code in codes:
        if not isinstance(code, DartCorpCode):
            raise TypeError(f"codes must hold DartCorpCode, got {type(code).__name__}")
        if code.stock_code is None:
            continue
        kept = table.get(code.stock_code)
        if kept is None or (code.modify_date, code.corp_code) > (kept.modify_date, kept.corp_code):
            table[code.stock_code] = code
    return MappingProxyType(table)


@dataclass(frozen=True, slots=True, kw_only=True)
class _KeyedRequest(HttpRequest):
    """주소에 인증키가 있는 요청. 주소를 repr에서 뺀다."""

    url: str = field(repr=False)


class DartDisclosureSource:
    """DART 오픈API 연결 하나. 공시 목록과 회사 고유번호 목록을 받는다.

    @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
    @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
    @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """

    def __init__(
        self,
        *,
        api_key: str,
        call_interval: timedelta = _DEFAULT_CALL_INTERVAL,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if not isinstance(api_key, str):
            raise TypeError(f"api_key must be str, got {type(api_key).__name__}")
        if _KEY.fullmatch(api_key) is None:
            raise ValueError("api_key must be 40 letters or digits")
        self._api_key = api_key
        self._pacer = CallPacer(call_interval, monotonic=monotonic, sleep=sleep)
        self._http = require_callable(http, "http") or urllib_http
        self._calls = 0

    @classmethod
    def from_env(
        cls,
        *,
        lookup: Callable[[str], str | None] | None = None,
        **options: object,
    ) -> "DartDisclosureSource":
        """키를 get_secret("DART_API_KEY")로 읽어 만든다.

        @doc: knowledge/semantic/design/Connectors.md#651-만들기와-키
        """
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        failure = None
        try:
            key = lookup(_KEY_NAME)
        except Exception as error:
            failure = type(error).__name__
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣고, except 밖에서 내 잇지 않는다.
        if failure is not None:
            raise DartAuthError(
                f"cannot read {_KEY_NAME}: {failure}", status=None, kind=FailureKind.AUTH
            )
        if not isinstance(key, str) or not key.strip():
            raise DartAuthError(f"{_KEY_NAME} is not set", status=None, kind=FailureKind.AUTH)
        return cls(api_key=key.strip(), **options)  # type: ignore[arg-type]

    def __repr__(self) -> str:
        return "DartDisclosureSource()"

    @property
    def calls(self) -> int:
        """지금까지 보낸 HTTP 요청 수."""
        return self._calls

    def list_disclosures(
        self,
        start: date,
        end: date,
        corp_class: DartCorpClass | None = None,
        disclosure_type: DartDisclosureType | None = None,
    ) -> tuple[Disclosure, ...]:
        """접수일자가 start~end(둘 다 포함)인 공시를 페이지를 넘기며 모두 받는다. disclosure_type을 주면 그 유형만
        받는다(pblntf_ty). 주지 않으면 요청이 앞과 같다. 정정 보고서는 유형을 골라도 함께 온다(last_reprt_at=N).

        @doc: knowledge/semantic/design/Connectors.md#652-공시-목록
        """
        _require_day(start, "start")
        _require_day(end, "end")
        if start > end:
            raise ValueError(f"start {start} is after end {end}")
        if end - start > _MAX_RANGE:
            raise ValueError(f"range must be at most {_MAX_RANGE.days} days")
        if corp_class is not None and not isinstance(corp_class, DartCorpClass):
            raise TypeError(f"corp_class must be DartCorpClass, got {type(corp_class).__name__}")
        if disclosure_type is not None and not isinstance(disclosure_type, DartDisclosureType):
            raise TypeError(f"disclosure_type must be DartDisclosureType, got {type(disclosure_type).__name__}")
        query: dict[str, object] = {
            "bgn_de": start.strftime("%Y%m%d"),
            "end_de": end.strftime("%Y%m%d"),
            "last_reprt_at": "N",
            "sort": "date",
            "sort_mth": "asc",
            "page_count": _PAGE_COUNT,
        }
        if corp_class is not None:
            query["corp_cls"] = corp_class.value
        if disclosure_type is not None:
            query["pblntf_ty"] = disclosure_type.value
        disclosures: list[Disclosure] = []
        seen: set[str] = set()
        expected: int | None = None
        page = 1
        while True:
            payload = self._list_page(query, page, start, end)
            if payload is None:
                if page == 1:
                    return ()
                raise malformed_error(f"list.json page {page} of {start}~{end} has no data")
            problem = None
            try:
                total = _int_field(payload, "total_count")
                total_pages = _int_field(payload, "total_page")
                if _int_field(payload, "page_no") != page:
                    raise ValueError(f"asked for page {page}, got {payload.get('page_no')!r}")
                rows = payload.get("list")
                if not isinstance(rows, list):
                    raise ValueError("list must be an array")
                if expected is not None and total != expected:
                    changed = (expected, total)
                else:
                    changed = None
                    parsed = [_disclosure(row, start, end, corp_class) for row in rows]
            except ValueError as error:
                problem = self._hide(str(error))
            # except 안에서 내면 원인 예외가 __context__로 남는다.
            if problem is not None:
                raise malformed_error(f"list.json page {page} of {start}~{end}: {problem}")
            if changed is not None:
                raise MarketDataError(
                    f"disclosures of {start}~{end} changed from {changed[0]} to {changed[1]} "
                    "while paging",
                    kind=FailureKind.NOT_READY,
                )
            for disclosure in parsed:
                if disclosure.receipt_no in seen:
                    raise malformed_error(f"receipt {disclosure.receipt_no} appears twice")
                seen.add(disclosure.receipt_no)
            disclosures += parsed
            expected = total
            if page >= total_pages:
                break
            if not rows:
                raise malformed_error(f"list.json page {page} of {start}~{end} is empty")
            page += 1
        if len(disclosures) != expected:
            raise malformed_error(
                f"received {len(disclosures)} disclosures of {start}~{end}, expected {expected}"
            )
        return tuple(disclosures)

    def get_corp_codes(self) -> tuple[DartCorpCode, ...]:
        """공시대상회사 전체의 고유번호 목록(ZIP 안의 XML)을 받는다.

        @doc: knowledge/semantic/design/Connectors.md#653-고유번호-목록
        """
        response = self._get("corpCode.xml", {})
        if not response.body.startswith(_ZIP_MAGIC):
            code, message = _error_status(response.body)
            if code is None:
                if response.status != 200:
                    raise self._api_error("corpCode.xml", response.status, None, None)
                raise malformed_error("corpCode.xml returned neither a zip file nor a status")
            raise self._api_error("corpCode.xml", response.status, code, message)
        problem = None
        try:
            codes = _corp_codes(response.body)
        except (ValueError, zipfile.BadZipFile, ElementTree.ParseError, EOFError) as error:
            problem = self._hide(f"{type(error).__name__}: {error}")
        if problem is not None:
            raise malformed_error(f"corpCode.xml: {problem}")
        return codes

    def get_multi_accounts(
        self, corp_codes: Sequence[str], business_year: int, report: DartReport
    ) -> tuple[DartAccount, ...]:
        """회사 1~100곳의 한 사업연도, 한 보고서의 주요 계정(fnlttMultiAcnt)을 한 번에 받는다.

        @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
        """
        codes = check_request(corp_codes, business_year, report)
        name = "fnlttMultiAcnt.json"
        _LOG.debug("%s year=%d report=%s corps=%d", name, business_year, report.value, len(codes))
        response = self._get(
            name,
            {"corp_code": ",".join(codes), "bsns_year": str(business_year), "reprt_code": report.value},
        )
        payload = _json(response.body)
        code = _text(payload.get("status")) if isinstance(payload, dict) else None
        if code == _NO_DATA and response.status == 200:
            return ()
        if code != _OK or response.status != 200 or not isinstance(payload, dict):
            message = _text(payload.get("message")) if isinstance(payload, dict) else None
            raise self._api_error(name, response.status, code, message)
        problem = None
        try:
            accounts = parse_accounts(payload.get("list"), codes, business_year, report)
        except ValueError as error:
            problem = self._hide(str(error))
        # except 안에서 내면 원인 예외가 __context__로 남는다.
        if problem is not None:
            raise malformed_error(f"{name} {business_year} {report.value}: {problem}")
        return accounts

    def get_xbrl_file(self, receipt_no: str, report: DartReport) -> bytes | None:
        """접수번호 하나의 재무제표 원본 ZIP(fnlttXbrl). 파일이 없으면(014) None.

        @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
        """
        check_receipt(receipt_no, report)
        name = "fnlttXbrl.xml"
        _LOG.debug("%s receipt=%s report=%s", name, receipt_no, report.value)
        response = self._get(name, {"rcept_no": receipt_no, "reprt_code": report.value})
        if response.status == 200 and response.body.startswith(_ZIP_MAGIC):
            return response.body
        code, message = _error_status(response.body)
        if code == _FILE_MISSING:
            return None
        if (code is None or code == _OK) and response.status == 200:
            raise malformed_error(f"{name} returned neither a zip file nor an error status")
        raise self._api_error(name, response.status, code, message)

    def get_xbrl_accounts(self, receipt_no: str, report: DartReport) -> tuple[DartXbrlAccount, ...]:
        """접수번호 하나의 XBRL에서 일곱 계정을 연결·별도마다 읽는다. 파일이 없으면 빈 튜플.

        @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
        """
        body = self.get_xbrl_file(receipt_no, report)
        if body is None:
            return ()
        problem = None
        try:
            accounts = parse_xbrl_zip(body, receipt_no, report)
        except (ValueError, RecursionError) as error:
            problem = self._hide(f"{type(error).__name__}: {error}")
        # except 안에서 내면 원인 예외가 __context__로 남는다.
        if problem is not None:
            raise malformed_error(f"fnlttXbrl.xml {receipt_no} {report.value}: {problem}")
        return accounts

    def get_company(self, corp_code: str) -> DartCompany | None:
        """회사 하나의 기업개황(업종 코드, 결산월). 013이면 None. 지금의 값이다.

        @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
        """
        if not isinstance(corp_code, str):
            raise TypeError(f"corp_code must be str, got {type(corp_code).__name__}")
        if _CORP_CODE.fullmatch(corp_code) is None:
            raise ValueError("corp_code must be 8 digits")
        name = "company.json"
        _LOG.debug("%s corp=%s", name, corp_code)
        response = self._get(name, {"corp_code": corp_code})
        payload = _json(response.body)
        code = _text(payload.get("status")) if isinstance(payload, dict) else None
        if code == _NO_DATA and response.status == 200:
            return None
        if code != _OK or response.status != 200 or not isinstance(payload, dict):
            message = _text(payload.get("message")) if isinstance(payload, dict) else None
            raise self._api_error(name, response.status, code, message)
        problem = None
        try:
            company = _company(payload, corp_code)
        except (TypeError, ValueError) as error:
            problem = self._hide(str(error))
        # except 안에서 내면 원인 예외가 __context__로 남는다.
        if problem is not None:
            raise malformed_error(f"{name} {corp_code}: {problem}")
        return company

    def _list_page(
        self, query: Mapping[str, object], page: int, start: date, end: date
    ) -> dict[str, object] | None:
        """한 쪽의 응답. 013(자료 없음)이면 None."""
        _LOG.debug("list.json %s~%s page=%d", start, end, page)
        response = self._get("list.json", {**query, "page_no": page})
        payload = _json(response.body)
        code = _text(payload.get("status")) if isinstance(payload, dict) else None
        if code == _NO_DATA:
            return None
        if code != _OK or response.status != 200 or not isinstance(payload, dict):
            message = _text(payload.get("message")) if isinstance(payload, dict) else None
            raise self._api_error("list.json", response.status, code, message)
        return payload

    def _get(self, name: str, query: Mapping[str, object]) -> HttpResponse:
        # 고유번호 사이의 쉼표를 %2C로 바꾸면 DART가 어떤 묶음을 302로 거절한다. 다른 값은 보통대로 바꾼다.
        encoded = "&".join(
            urllib.parse.urlencode({field: value}, safe="," if field == "corp_code" else "")
            for field, value in {"crtfc_key": self._api_key, **query}.items()
        )
        request = _KeyedRequest(
            method="GET",
            url=f"{_BASE_URL}/{name}?{encoded}",
            total_seconds=LARGE_TOTAL_SECONDS if name in _LARGE_ANSWERS else TOTAL_SECONDS,
        )
        self._pacer.wait()
        self._calls += 1
        return send_request(self._send, request, label=name, hide=self._hide)

    def _send(self, request: HttpRequest) -> HttpResponse:
        """HTTP를 부르고 오류 쪽으로의 302에 코드를 붙여 가린다. 주소는 글에 넣지 않는다(키가 있을 수 있다)."""
        response = self._http(request)
        if isinstance(response, HttpResponse) and response.status == 302 and _is_error_page(response):
            raise MarketDataError(
                f"HTTP 302 to {_ERROR_PAGE}; DART refused this request, maybe for its form; others may still work",
                kind=FailureKind.UNKNOWN,
                code=_ERROR_PAGE,
            )
        return response

    def _api_error(
        self, name: str, status: int, code: str | None, message: str | None
    ) -> DartApiError:
        if code in _AUTH_CODES or (code is None and status in (401, 403)):
            error_type: type[DartApiError] = DartAuthError
        elif code in _LIMIT_CODES:
            error_type = DartLimitError
        else:
            error_type = DartApiError
        if code is None:
            kind = http_failure_kind(status)
        elif code in _AUTH_CODES:
            kind = FailureKind.AUTH
        elif code in _LIMIT_CODES:
            kind = FailureKind.DAILY_LIMIT
        elif code in _TRANSIENT_CODES:
            kind = FailureKind.TRANSIENT
        else:
            kind = FailureKind.UNKNOWN
        details = " ".join(self._hide(text) for text in (code, message) if text)
        return error_type(
            f"{name} failed: HTTP {status} {details}".rstrip(),
            status=status,
            code=None if code is None else self._hide(code),
            kind=kind,
        )

    def _hide(self, text: str) -> str:
        return text.replace(self._api_key, "***")


def _is_error_page(response: HttpResponse) -> bool:
    try:
        target = urllib.parse.urlsplit(response.headers.get("location", ""))
        return target.hostname in (None, _HOST) and target.path.lstrip("/") == _ERROR_PAGE
    except ValueError:
        return False


def _disclosure(
    row: object, start: date, end: date, corp_class: DartCorpClass | None
) -> Disclosure:
    if not isinstance(row, dict):
        raise ValueError(f"row must be an object, got {type(row).__name__}")
    receipt_no = _text(row.get("rcept_no"))
    try:
        found_class = DartCorpClass(_text(row.get("corp_cls")))
    except ValueError:
        raise ValueError(f"{receipt_no}: unknown corp_cls {row.get('corp_cls')!r}") from None
    if corp_class is not None and found_class is not corp_class:
        raise ValueError(f"{receipt_no}: corp_cls {found_class.value} is not {corp_class.value}")
    receipt_date = _day_field(row, "rcept_dt")
    if not start <= receipt_date <= end:
        raise ValueError(f"{receipt_no}: rcept_dt {receipt_date} is outside the range")
    try:
        return Disclosure(
            receipt_no=receipt_no or "",
            corp_code=_text(row.get("corp_code")) or "",
            corp_class=found_class,
            corp_name=_text(row.get("corp_name")) or "",
            stock_code=_text(row.get("stock_code")),
            report_name=_text(row.get("report_nm")) or "",
            filer_name=_text(row.get("flr_nm")) or "",
            receipt_date=receipt_date,
            remarks=_text(row.get("rm")) or "",
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"{receipt_no}: {error}") from None


def _company(payload: Mapping[str, object], corp_code: str) -> DartCompany:
    for key in ("corp_code", "corp_name", "stock_name", "stock_code", "corp_cls", "induty_code", "acc_mt", "est_dt"):
        value = payload.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{key} must be a string, got {type(value).__name__}")
    found = _text(payload.get("corp_code"))
    if found != corp_code:
        raise ValueError(f"returned corp code {found!r}, asked {corp_code}")
    month = _text(payload.get("acc_mt")) or ""
    if _MONTH.fullmatch(month) is None:
        raise ValueError(f"acc_mt is not MM: {month!r}")
    established = _text(payload.get("est_dt"))
    try:
        corp_class = DartCorpClass(_text(payload.get("corp_cls")))
    except ValueError:
        raise ValueError(f"unknown corp_cls {payload.get('corp_cls')!r}") from None
    return DartCompany(
        corp_code=corp_code,
        corp_name=_text(payload.get("corp_name")) or "",
        stock_name=_text(payload.get("stock_name")),
        stock_code=_text(payload.get("stock_code")),
        corp_class=corp_class,
        industry_code=_text(payload.get("induty_code")),
        fiscal_month=int(month),
        established=None if established is None else _parse_day(established, "est_dt"),
    )


def _corp_codes(body: bytes) -> tuple[DartCorpCode, ...]:
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        if len(members) != 1:
            raise ValueError(f"zip must hold one file, got {len(members)}")
        (member,) = members
        if member.file_size > _MAX_UNZIPPED:
            raise ValueError(f"{member.filename} is larger than {_MAX_UNZIPPED} bytes")
        with archive.open(member) as handle:
            # 적힌 크기를 믿지 않고 한도보다 1바이트 더 읽어 본다.
            data = handle.read(_MAX_UNZIPPED + 1)
    if len(data) > _MAX_UNZIPPED:
        raise ValueError(f"{member.filename} is larger than {_MAX_UNZIPPED} bytes")
    root = ElementTree.fromstring(data)
    codes: list[DartCorpCode] = []
    seen: set[str] = set()
    for item in root.iter("list"):
        fields = {child.tag: (child.text or "").strip() for child in item}
        corp_code = fields.get("corp_code", "")
        try:
            code = DartCorpCode(
                corp_code=corp_code,
                corp_name=fields.get("corp_name", ""),
                english_name=fields.get("corp_eng_name") or None,
                stock_code=fields.get("stock_code") or None,
                modify_date=_parse_day(fields.get("modify_date", ""), "modify_date"),
            )
        except (TypeError, ValueError) as error:
            raise ValueError(f"corp {corp_code!r}: {error}") from None
        if code.corp_code in seen:
            raise ValueError(f"corp {code.corp_code} appears twice")
        seen.add(code.corp_code)
        codes.append(code)
    if not codes:
        raise ValueError("no companies in the list")
    return tuple(codes)


def _error_status(body: bytes) -> tuple[str | None, str | None]:
    """ZIP이 아닌 본문에서 status와 message를 찾는다."""
    payload = _json(body)
    if isinstance(payload, dict):
        return _text(payload.get("status")), _text(payload.get("message"))
    text = body.decode("utf-8", errors="replace")
    status = re.search(r"<status>\s*([0-9]+)\s*</status>", text)
    if status is None:
        return None, None
    message = re.search(r"<message>([^<]*)</message>", text)
    return status[1], message[1].strip() if message else None


def _json(body: bytes) -> object:
    """본문의 JSON. JSON이 아니면 None이고, 너무 깊어 읽을 수 없으면 MALFORMED다."""
    too_deep = False
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    except RecursionError:
        too_deep = True
    # except 밖에서 내 원인 예외를 잇지 않는다.
    if too_deep:
        raise malformed_error("response JSON is nested too deeply")
    return None


def _text(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str | int):
        return str(value).strip() or None
    return None


def _int_field(fields: Mapping[str, object], name: str) -> int:
    text = _text(fields.get(name))
    if text is None or not text.isdigit():
        raise ValueError(f"{name} is not an integer: {fields.get(name)!r}")
    return int(text)


def _day_field(fields: Mapping[str, object], name: str) -> date:
    return _parse_day(_text(fields.get(name)) or "", name)


def _parse_day(text: str, name: str) -> date:
    if _DAY.fullmatch(text) is None:
        raise ValueError(f"{name} is not YYYYMMDD: {text!r}")
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        raise ValueError(f"{name} is not a date: {text!r}") from None


def _require_pattern(value: object, pattern: re.Pattern[str], name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if pattern.fullmatch(value) is None:
        raise ValueError(f"{name} has a wrong shape: {value!r}")


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not value.strip():
        raise ValueError(f"{name} must not be empty")


def _require_day(value: object, name: str) -> None:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{name} must be date, got {type(value).__name__}")


def main(
    argv: Sequence[str] | None = None,
    *,
    lookup: Callable[[str], str | None] | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
) -> int:
    """확인 명령. list는 하루치 공시를, corp-codes는 고유번호 목록을, accounts는 주요 계정을 받아 건수와 모양을 찍는다.

    company는 기업개황을 찍는다. xbrl은 접수번호마다 XBRL 파일의 크기와 지문, 일곱 계정을 나란히 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#656-확인-명령
    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    @doc: knowledge/semantic/design/Connectors.md#67-dart-xbrl-원본-재무
    @doc: knowledge/semantic/design/Connectors.md#68-dart-기업개황
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.marketdata.dart")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="list the disclosures of one day")
    listing.add_argument("--date", required=True, type=date.fromisoformat)
    listing.add_argument("--corp-class", choices=[c.value for c in DartCorpClass])
    commands.add_parser("corp-codes", help="download the company code list")
    accounts = commands.add_parser("accounts", help="download the main accounts of companies")
    accounts.add_argument("--corp-code", required=True, action="append")
    accounts.add_argument("--year", required=True, type=int)
    accounts.add_argument("--report", required=True, choices=[r.name for r in DartReport])
    company = commands.add_parser("company", help="show the industry code and fiscal month of a company")
    company.add_argument("--corp-code", required=True)
    xbrl = commands.add_parser("xbrl", help="compare the XBRL accounts of filings side by side")
    xbrl.add_argument("--receipt-no", required=True, action="append")
    xbrl.add_argument("--report", required=True, choices=[r.name for r in DartReport])
    arguments = parser.parse_args(argv)
    try:
        source = DartDisclosureSource.from_env(lookup=lookup, http=http)
        if arguments.command == "list":
            corp_class = None if arguments.corp_class is None else DartCorpClass(arguments.corp_class)
            found = source.list_disclosures(arguments.date, arguments.date, corp_class)
            print(f"disclosures {len(found)} on {arguments.date} calls {source.calls}")
            classes = Counter(d.corp_class.name for d in found)
            print("by class " + " ".join(f"{k}={v}" for k, v in sorted(classes.items())))
            remarks = Counter(letter for d in found for letter in d.remarks)
            print("by remark " + " ".join(f"{k}={v}" for k, v in sorted(remarks.items())))
            if found:
                print(f"first {found[0]!r} available_at={found[0].available_at.isoformat()}")
        elif arguments.command == "accounts":
            rows = source.get_multi_accounts(
                arguments.corp_code, arguments.year, DartReport[arguments.report]
            )
            print(f"accounts {len(rows)} calls {source.calls}")
            per_corp = Counter(a.corp_code for a in rows)
            print("by corp " + " ".join(f"{k}={v}" for k, v in sorted(per_corp.items())))
            receipts = sorted({(a.corp_code, a.receipt_no) for a in rows})
            print("receipts " + " ".join(f"{c}:{r}" for c, r in receipts))
            print("currencies " + " ".join(sorted({a.currency for a in rows})))
            for account in rows[:3]:
                print(f"row {account!r}")
        elif arguments.command == "company":
            found_company = source.get_company(arguments.corp_code)
            print(f"company {found_company!r} calls {source.calls}")
        elif arguments.command == "xbrl":
            _print_xbrl(source, arguments.receipt_no, DartReport[arguments.report])
        else:
            codes = source.get_corp_codes()
            listed = [c for c in codes if c.stock_code is not None]
            table = stock_code_map(codes)
            print(
                f"companies {len(codes)} listed {len(listed)} stock codes {len(table)} "
                f"calls {source.calls}"
            )
            if listed:
                print(f"sample {listed[0]!r}")
    except (MarketDataError, ValueError) as error:
        kind = getattr(error, "kind", None)
        label = type(error).__name__ if kind is None else f"{type(error).__name__} {kind}"
        print(f"error: {label}: {error}", file=sys.stderr)
        return 1
    return 0


def _print_xbrl(source: DartDisclosureSource, receipts: Sequence[str], report: DartReport) -> None:
    """접수번호마다 파일의 크기와 SHA-256, 계정 값을 나란히 찍는다(다르면 DIFF)."""
    tables: list[dict[tuple[str, str], tuple[int | None, int | None]]] = []
    for receipt_no in receipts:
        body = source.get_xbrl_file(receipt_no, report)
        if body is None:
            print(f"{receipt_no} no file (014)")
            tables.append({})
            continue
        problem = None
        try:
            files = xbrl_files(body)
            rows = parse_xbrl(files, receipt_no, report)
        except (ValueError, RecursionError, zipfile.BadZipFile) as error:
            problem = source._hide(f"{type(error).__name__}: {error}")
        if problem is not None:
            raise malformed_error(f"fnlttXbrl.xml {receipt_no}: {problem}")
        digest = hashlib.sha256(files.instance).hexdigest()[:16]
        period = rows[0].period_end.isoformat() if rows else "-"
        print(
            f"{receipt_no} zip {len(body)} instance {files.instance_name} {len(files.instance)} "
            f"sha256 {digest} period_end {period} report_length_ok {rows[0].report_length_ok if rows else '-'}"
        )
        tables.append({(r.basis.name, r.item.name): (r.current_amount, r.current_cumulative_amount) for r in rows})
        for row in rows:
            if row.problem is not None:
                print(f"{receipt_no} {row.basis.name} {row.item.name} unknown: {source._hide(row.problem)}")
    keys = sorted({key for table in tables for key in table})
    print("basis item " + " ".join(receipts))
    for key in keys:
        values = [table.get(key) for table in tables]
        mark = " DIFF" if len(set(values)) > 1 else ""
        shown = " ".join("-" if v is None else f"{v[0]}/{v[1]}" for v in values)
        print(f"{key[0]} {key[1]} {shown}{mark}")


if __name__ == "__main__":
    raise SystemExit(main())
