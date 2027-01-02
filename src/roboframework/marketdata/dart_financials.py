"""DART 다중회사 주요계정(fnlttMultiAcnt)의 값과 엄격한 읽기. 부르기는 DartDisclosureSource가 한다.

@doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
"""

import enum
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

_LOG = logging.getLogger(__name__)

# 한 번에 물을 수 있는 회사 수와 정보를 주는 첫 사업연도(공식 가이드).
# @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
MAX_CORPS = 100
FIRST_YEAR = 2015
LAST_YEAR = 2100

_CORP_CODE = re.compile(r"[0-9]{8}")
_RECEIPT_NO = re.compile(r"[0-9]{14}")
_STOCK_CODE = re.compile(r"[0-9A-Z]{6}")
_YEAR = re.compile(r"[0-9]{4}")
_AMOUNT = re.compile(r"-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)")
_ORDER = re.compile(r"[0-9]{1,9}")


class DartReport(enum.StrEnum):
    """보고서 종류(reprt_code).

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """

    Q1 = "11013"
    HALF = "11012"
    Q3 = "11014"
    ANNUAL = "11011"


class DartStatementBasis(enum.StrEnum):
    """연결·별도(fs_div).

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """

    CONSOLIDATED = "CFS"
    SEPARATE = "OFS"


class DartStatement(enum.StrEnum):
    """재무제표 종류(sj_div).

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """

    BALANCE_SHEET = "BS"
    INCOME_STATEMENT = "IS"


@dataclass(frozen=True, slots=True, kw_only=True)
class DartAccount:
    """회사 하나, 보고서 하나의 계정 한 줄. 금액은 정수(빈 값은 None), 통화는 받은 글 그대로.

    값은 그 보고서의 접수일 다음 거래일부터 쓴다. 정정 뒤의 값일 수 있다(Connectors.md 6.6).

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """

    corp_code: str
    stock_code: str | None
    receipt_no: str
    receipt_no_date: date
    business_year: int
    report: DartReport
    basis: DartStatementBasis
    statement: DartStatement
    account_name: str
    current_name: str
    current_period: str
    current_amount: int | None
    current_cumulative_amount: int | None
    prior_name: str
    prior_period: str
    prior_amount: int | None
    prior_cumulative_amount: int | None
    before_prior_name: str
    before_prior_period: str
    before_prior_amount: int | None
    order: int | None
    currency: str


def check_request(corp_codes: Sequence[str], business_year: int, report: "DartReport") -> tuple[str, ...]:
    """부르기 전의 인자 검사. 고유번호의 튜플을 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    if isinstance(corp_codes, (str, bytes)) or not isinstance(corp_codes, Sequence):
        raise TypeError("corp_codes must be a sequence of 8-digit codes")
    codes = tuple(corp_codes)
    if not 1 <= len(codes) <= MAX_CORPS:
        raise ValueError(f"corp_codes must have 1 to {MAX_CORPS} codes, got {len(codes)}")
    for code in codes:
        if not isinstance(code, str) or _CORP_CODE.fullmatch(code) is None:
            raise ValueError("each corp code must be 8 digits")
    if len(set(codes)) != len(codes):
        raise ValueError("corp_codes must not repeat a code")
    if isinstance(business_year, bool) or not isinstance(business_year, int):
        raise TypeError(f"business_year must be int, got {type(business_year).__name__}")
    if not FIRST_YEAR <= business_year <= LAST_YEAR:
        raise ValueError(f"business_year must be {FIRST_YEAR} to {LAST_YEAR}")
    if not isinstance(report, DartReport):
        raise TypeError(f"report must be DartReport, got {type(report).__name__}")
    return codes


def parse_accounts(
    rows: object, corp_codes: Sequence[str], business_year: int, report: DartReport
) -> tuple[DartAccount, ...]:
    """응답의 list를 엄격히 읽는다. 틀리면 ValueError(부르는 쪽이 MALFORMED로 바꾼다).
    물은 해가 아닌 줄이 있는 (회사, 접수번호)는 어느 해의 값인지 믿을 수 없어 통째로 버리고 경고한다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    if not isinstance(rows, list):
        raise ValueError("list must be an array")
    asked = frozenset(corp_codes)
    accounts = tuple(_account(row, asked, report) for row in rows)
    years: dict[tuple[str, str], set[int]] = {}
    for account in accounts:
        years.setdefault((account.corp_code, account.receipt_no), set()).add(account.business_year)
    mixed = {key: found for key, found in years.items() if found != {business_year}}
    for (corp_code, receipt_no), found in mixed.items():
        _LOG.warning(
            "dropped fnlttMultiAcnt rows of another year: asked=%d report=%s corp=%s receipt=%s returned=%s",
            business_year,
            report.value,
            corp_code,
            receipt_no,
            ",".join(map(str, sorted(found))),
        )
    return tuple(account for account in accounts if (account.corp_code, account.receipt_no) not in mixed)


def parse_amount(text: str) -> int | None:
    """금액 글을 정수로. 빈 글과 '-'는 None. 세 자리마다의 쉼표와 앞의 '-'만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#66-dart-분기-재무
    """
    value = text.strip()
    if value in ("", "-"):
        return None
    if _AMOUNT.fullmatch(value) is None:
        raise ValueError(f"amount is not a whole number: {value!r}")
    return int(value.replace(",", ""))


def _field(row: Mapping[str, object], name: str, *, required: bool) -> str | None:
    if name not in row:
        if required:
            raise ValueError(f"row has no {name} field")
        return None
    value = row[name]
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string, got {type(value).__name__}")
    return value


def _account(row: object, asked: frozenset[str], report: DartReport) -> DartAccount:
    if not isinstance(row, dict):
        raise ValueError(f"row must be an object, got {type(row).__name__}")

    def need(name: str) -> str:
        value = _field(row, name, required=True)
        assert value is not None
        return value

    def maybe(name: str) -> str:
        return _field(row, name, required=False) or ""

    def amount(name: str, *, required: bool = False) -> int | None:
        value = _field(row, name, required=required)
        return None if value is None else parse_amount(value)

    corp_code = need("corp_code").strip()
    if corp_code not in asked:
        raise ValueError(f"returned corp code {corp_code!r} that was not asked for")
    stock = need("stock_code").strip()
    if stock and _STOCK_CODE.fullmatch(stock) is None:
        raise ValueError(f"stock_code is not 6 letters or digits: {stock!r}")
    receipt_no = need("rcept_no").strip()
    if _RECEIPT_NO.fullmatch(receipt_no) is None:
        raise ValueError(f"rcept_no is not 14 digits: {receipt_no!r}")
    try:
        receipt_no_date = datetime.strptime(receipt_no[:8], "%Y%m%d").date()
    except ValueError:
        raise ValueError(f"rcept_no does not start with a date: {receipt_no!r}") from None
    year = need("bsns_year").strip()
    if _YEAR.fullmatch(year) is None:
        raise ValueError(f"bsns_year is not 4 digits: {year!r}")
    if need("reprt_code").strip() != report.value:
        raise ValueError(f"reprt_code is not the asked {report.value}")
    try:
        basis = DartStatementBasis(need("fs_div").strip())
        statement = DartStatement(need("sj_div").strip())
    except ValueError:
        raise ValueError(f"unknown fs_div {row.get('fs_div')!r} or sj_div {row.get('sj_div')!r}") from None
    order_text = maybe("ord").strip()
    if order_text and _ORDER.fullmatch(order_text) is None:
        raise ValueError(f"ord is not a number: {order_text!r}")
    return DartAccount(
        corp_code=corp_code,
        stock_code=stock or None,
        receipt_no=receipt_no,
        receipt_no_date=receipt_no_date,
        business_year=int(year),
        report=report,
        basis=basis,
        statement=statement,
        account_name=need("account_nm"),
        current_name=need("thstrm_nm"),
        current_period=need("thstrm_dt"),
        current_amount=amount("thstrm_amount", required=True),
        current_cumulative_amount=amount("thstrm_add_amount"),
        prior_name=maybe("frmtrm_nm"),
        prior_period=maybe("frmtrm_dt"),
        prior_amount=amount("frmtrm_amount"),
        prior_cumulative_amount=amount("frmtrm_add_amount"),
        before_prior_name=maybe("bfefrmtrm_nm"),
        before_prior_period=maybe("bfefrmtrm_dt"),
        before_prior_amount=amount("bfefrmtrm_amount"),
        order=int(order_text) if order_text else None,
        currency=need("currency"),
    )
