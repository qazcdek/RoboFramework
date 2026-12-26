"""DART 분기 재무의 판(접수번호)마다의 저장, 물은 기록, 정기보고서의 판 가리기, 기업개황.

같은 회사·사업연도·보고서라도 접수번호가 다르면 다른 판으로 따로 둔다. 덮어쓰지 않는다.

@doc: knowledge/semantic/design/Data.md#20-dart-분기-재무
"""

import dataclasses
import os
import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Market, require_aware
from roboframework.storage.disclosures import DisclosureRow, DisclosureStore
from roboframework.storage.files import (
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
    write_lock,
)
from roboframework.storage.tables import START_TYPE, read_table

# 보고서의 이름과 DART 보고서 코드.
# @doc: knowledge/semantic/design/Data.md#202-열
REPORT_CODES: Mapping[str, str] = {
    "Q1": "11013",
    "HALF": "11012",
    "Q3": "11014",
    "ANNUAL": "11011",
}

# 정기보고서를 공시 목록에서 고르는 보고서명의 정규식(먼저 거른 뒤 parse_report_name으로 읽는다).
# @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
PERIODIC_REPORT_PATTERN = "(사업|반기|분기)보고서"

# 정기보고서의 무리: (회사, 보고서 이름, 기간의 해, 달).
type ReportGroup = tuple[str, str, int, int]

_KIND = "dart_financial"
_VERSION = 1
_CORP = re.compile(r"[0-9]{8}")
_RECEIPT = re.compile(r"[0-9]{14}")
_STOCK = re.compile(r"[0-9A-Z]{6}")
_REPORT_NAME = re.compile(
    r"^((?:\[[^\]]*\]\s*)*)(사업보고서|반기보고서|분기보고서)\s*\(([0-9]{4})\.([0-9]{2})\)\s*$"
)
_PREFIX = re.compile(r"\[([^\]]*)\]")
_ATTACHMENT_PREFIXES = frozenset({"첨부추가", "첨부정정"})
_ROW_GROUP_SIZE = 50_000
_INT_LIMIT = 2**63
_KEY = ("corp_code", "business_year", "report")
_PERIOD_DAY = re.compile(r"([0-9]{4})\.(0[1-9]|1[0-2])\.[0-9]{2}")
# 보고서 코드마다 공시 목록의 보고서 이름과, 기간의 끝달이 결산월에서 몇 달 앞인지.
_REPORT_SHAPES: Mapping[str, tuple[str, int]] = {
    REPORT_CODES["Q1"]: ("분기보고서", 9),
    REPORT_CODES["HALF"]: ("반기보고서", 6),
    REPORT_CODES["Q3"]: ("분기보고서", 3),
    REPORT_CODES["ANNUAL"]: ("사업보고서", 0),
}

_EDITION_FIELDS = [
    pa.field("corp_code", pa.string(), nullable=False),
    pa.field("business_year", pa.int16(), nullable=False),
    pa.field("report", pa.string(), nullable=False),
    pa.field("receipt_no", pa.string(), nullable=False),
    pa.field("receipt_date", pa.date32(), nullable=True),
    pa.field("available_at", START_TYPE, nullable=False),
]
_ACCOUNT_SCHEMA = pa.schema(
    [
        *_EDITION_FIELDS,
        pa.field("stock_code", pa.string(), nullable=True),
        pa.field("basis", pa.string(), nullable=False),
        pa.field("statement", pa.string(), nullable=False),
        pa.field("account_name", pa.string(), nullable=False),
        pa.field("current_name", pa.string(), nullable=False),
        pa.field("current_period", pa.string(), nullable=False),
        pa.field("current_amount", pa.int64(), nullable=True),
        pa.field("current_cumulative_amount", pa.int64(), nullable=True),
        pa.field("prior_name", pa.string(), nullable=False),
        pa.field("prior_period", pa.string(), nullable=False),
        pa.field("prior_amount", pa.int64(), nullable=True),
        pa.field("prior_cumulative_amount", pa.int64(), nullable=True),
        pa.field("before_prior_name", pa.string(), nullable=False),
        pa.field("before_prior_period", pa.string(), nullable=False),
        pa.field("before_prior_amount", pa.int64(), nullable=True),
        pa.field("order", pa.int32(), nullable=True),
        pa.field("currency", pa.string(), nullable=False),
        pa.field("received_at", START_TYPE, nullable=False),
    ]
)
_XBRL_SCHEMA = pa.schema(
    [
        *_EDITION_FIELDS,
        pa.field("basis", pa.string(), nullable=False),
        pa.field("item", pa.string(), nullable=False),
        pa.field("period_end", pa.date32(), nullable=False),
        pa.field("current_amount", pa.int64(), nullable=True),
        pa.field("current_cumulative_amount", pa.int64(), nullable=True),
        pa.field("currency", pa.string(), nullable=True),
        pa.field("concept", pa.string(), nullable=True),
        pa.field("current_start", pa.date32(), nullable=True),
        pa.field("current_days", pa.int16(), nullable=True),
        pa.field("cumulative_start", pa.date32(), nullable=True),
        pa.field("cumulative_days", pa.int16(), nullable=True),
        pa.field("report_length_ok", pa.bool_(), nullable=False),
        pa.field("problem", pa.string(), nullable=True),
        pa.field("current_comparable", pa.bool_(), nullable=False),
        pa.field("cumulative_comparable", pa.bool_(), nullable=False),
        pa.field("received_at", START_TYPE, nullable=False),
    ]
)
# 견줄 수 있는 기간의 날 수(Connectors.md 6.7의 표준 범위).
_THREE_MONTHS = (80, 100)
_CUMULATIVE_DAYS: Mapping[str, tuple[int, int]] = {
    "11013": (80, 100),
    "11012": (170, 190),
    "11014": (260, 280),
}
_YEAR_DAYS = (350, 380)
_BALANCE_ITEMS = frozenset({"TOTAL_ASSETS", "TOTAL_LIABILITIES", "TOTAL_EQUITY"})
_OUTCOME_SCHEMA = pa.schema(
    [
        pa.field("receipt_no", pa.string(), nullable=False),
        pa.field("corp_code", pa.string(), nullable=False),
        pa.field("business_year", pa.int16(), nullable=False),
        pa.field("report", pa.string(), nullable=False),
        pa.field("status", pa.string(), nullable=False),
        pa.field("reason", pa.string(), nullable=True),
        pa.field("received_at", START_TYPE, nullable=False),
    ]
)
_COMPANY_SCHEMA = pa.schema(
    [
        pa.field("corp_code", pa.string(), nullable=False),
        pa.field("corp_name", pa.string(), nullable=False),
        pa.field("stock_code", pa.string(), nullable=True),
        pa.field("corp_class", pa.string(), nullable=False),
        pa.field("industry_code", pa.string(), nullable=True),
        pa.field("fiscal_month", pa.int8(), nullable=False),
        pa.field("established", pa.date32(), nullable=True),
        pa.field("received_at", START_TYPE, nullable=False),
        pa.field("confirmed_at", START_TYPE, nullable=False),
    ]
)
_ACCOUNT_VALUES = tuple(_ACCOUNT_SCHEMA.names[len(_EDITION_FIELDS) : -1])
_XBRL_VALUES = tuple(_XBRL_SCHEMA.names[len(_EDITION_FIELDS) : -1])
_COMPANY_VALUES = tuple(_COMPANY_SCHEMA.names[1:-2])
_OUTCOMES = frozenset({"found", "missing", "rejected"})


# 접수일도 거래일도 모를 때 접수번호의 날에서 늦추는 날 수. 설과 추석의 연휴를 넘긴다.
# @doc: knowledge/semantic/design/Data.md#205-읽기
UNKNOWN_RECEIPT_DELAY_DAYS = 10


def available_at(
    receipt_date: date | None, receipt_no: str, assumed_receipt_date: date | None = None
) -> datetime:
    """판을 쓸 수 있다고 보는 첫 시각(한국 시각 0시, UTC로).

    접수일을 알면 그다음 날이다. 모르면 assumed_receipt_date(접수번호 날의 다음 거래일)의 다음 날,
    그것도 모르면 접수번호의 날에서 UNKNOWN_RECEIPT_DELAY_DAYS 뒤다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    _require(receipt_no, _RECEIPT, "receipt_no")
    if receipt_date is not None:
        require_day(receipt_date, "receipt_date")
        day = receipt_date + timedelta(days=1)
    elif assumed_receipt_date is not None:
        require_day(assumed_receipt_date, "assumed_receipt_date")
        day = assumed_receipt_date + timedelta(days=1)
    else:
        day = receipt_day(receipt_no) + timedelta(days=UNKNOWN_RECEIPT_DELAY_DAYS)
    return datetime.combine(day, time(), Market.KR.timezone).astimezone(UTC)


def receipt_day(receipt_no: str) -> date:
    """접수번호 앞 여덟 자리의 날.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    _require(receipt_no, _RECEIPT, "receipt_no")
    return datetime.strptime(receipt_no[:8], "%Y%m%d").date()


def next_trading_day(day: date, trading_days: Sequence[date]) -> date | None:
    """day 뒤의 첫 거래일. trading_days(날짜 차례)가 그날을 덮지 못하면 None이다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    position = bisect_right(trading_days, day)
    if position >= len(trading_days):
        return None
    found = trading_days[position]
    return found if (found - day).days <= UNKNOWN_RECEIPT_DELAY_DAYS else None


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialEdition:
    """판 하나의 열쇠와 쓸 수 있는 때. receipt_date는 공시 목록의 접수일(모르면 None).

    @doc: knowledge/semantic/design/Data.md#202-열
    """

    corp_code: str
    business_year: int
    report: str
    receipt_no: str
    receipt_date: date | None
    received_at: datetime
    assumed_receipt_date: date | None = None

    def __post_init__(self) -> None:
        _require(self.corp_code, _CORP, "corp_code")
        if isinstance(self.business_year, bool) or not isinstance(self.business_year, int):
            raise TypeError("business_year must be int")
        if not 2000 <= self.business_year <= 2100:
            raise ValueError(f"business_year out of range: {self.business_year}")
        if self.report not in REPORT_CODES.values():
            raise ValueError(f"report must be one of {sorted(REPORT_CODES.values())}")
        _require(self.receipt_no, _RECEIPT, "receipt_no")
        if self.receipt_date is not None:
            require_day(self.receipt_date, "receipt_date")
        require_aware(self.received_at, "received_at")

    @property
    def key(self) -> tuple[str, int, str]:
        """(회사, 사업연도, 보고서)."""
        return (self.corp_code, self.business_year, self.report)

    @property
    def available_at(self) -> datetime:
        """쓸 수 있다고 보는 첫 시각."""
        return available_at(self.receipt_date, self.receipt_no, self.assumed_receipt_date)


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountEdition:
    """다중회사 주요계정에서 받은 판 하나와 그 줄들. 줄은 값 열 이름의 사전이다.

    @doc: knowledge/semantic/design/Data.md#202-열
    """

    edition: FinancialEdition
    rows: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.edition, FinancialEdition):
            raise TypeError("edition must be FinancialEdition")
        for row in self.rows:
            _check_values(row, _ACCOUNT_SCHEMA, _ACCOUNT_VALUES)


@dataclass(frozen=True, slots=True, kw_only=True)
class XbrlEdition:
    """XBRL 원본에서 읽은 판 하나. status는 found, missing(파일 없음), rejected(읽기 거절).

    @doc: knowledge/semantic/design/Data.md#202-열
    """

    edition: FinancialEdition
    status: str
    reason: str | None
    rows: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.edition, FinancialEdition):
            raise TypeError("edition must be FinancialEdition")
        if self.status not in _OUTCOMES:
            raise ValueError(f"status must be one of {sorted(_OUTCOMES)}")
        if self.status != "found" and self.rows:
            raise ValueError("only a found edition has rows")
        for row in self.rows:
            _check_values(row, _XBRL_SCHEMA, _XBRL_VALUES)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompanyProfile:
    """기업개황 하나(받은 날의 값).

    @doc: knowledge/semantic/design/Data.md#206-기업개황
    """

    corp_code: str
    corp_name: str
    stock_code: str | None
    corp_class: str
    industry_code: str | None
    fiscal_month: int
    established: date | None

    def __post_init__(self) -> None:
        _require(self.corp_code, _CORP, "corp_code")
        if self.stock_code is not None:
            _require(self.stock_code, _STOCK, "stock_code")
        if not isinstance(self.fiscal_month, int) or not 1 <= self.fiscal_month <= 12:
            raise ValueError(f"fiscal_month must be 1 to 12, got {self.fiscal_month!r}")
        if self.established is not None:
            require_day(self.established, "established")

    def values(self) -> tuple[object, ...]:
        """견줄 값."""
        return tuple(getattr(self, name) for name in _COMPANY_VALUES)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedEditions:
    """적은 결과. same_receipt는 이미 있는 접수번호라 적지 않은 판, differed는 그 가운데 줄이 달랐던 판.

    @doc: knowledge/semantic/design/Data.md#203-저장
    """

    added: int = 0
    rows: int = 0
    same_receipt: int = 0
    differed: int = 0
    duplicates: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportEdition:
    """공시 목록의 정기보고서 하나와 그 무리(회사, 보고서 이름, 기간) 안의 자리.

    @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
    """

    receipt_no: str
    corp_code: str
    kind: str
    period_year: int
    period_month: int
    receipt_date: date
    amended: bool
    first_receipt_no: str
    sequence: int
    first_listed: bool = True
    attachment_only: bool = False

    @property
    def group(self) -> tuple[str, str, int, int]:
        """(회사, 보고서 이름, 기간의 해, 달)."""
        return (self.corp_code, self.kind, self.period_year, self.period_month)


def xbrl_comparable(
    report: str, item: str, current_days: int | None, cumulative_days: int | None
) -> tuple[bool, bool]:
    """XBRL 줄의 (당기, 누적) 칸을 다른 줄과 견주거나 분기 값의 셈에 써도 되는지.

    재무상태표 계정은 시점 값이라 당기가 늘 참, 누적이 늘 거짓이다. 손익 계정은 그 칸의 날 수가
    표준 범위(석 달 80~100, 누적 170~190과 260~280, 사업 350~380)에 들 때만 참이다.

    @doc: knowledge/semantic/design/Data.md#202-열
    """
    if item in _BALANCE_ITEMS:
        return True, False
    current = _YEAR_DAYS if report == REPORT_CODES["ANNUAL"] else _THREE_MONTHS
    cumulative = _CUMULATIVE_DAYS.get(report)
    return (
        current_days is not None and current[0] <= current_days <= current[1],
        cumulative is not None
        and cumulative_days is not None
        and cumulative[0] <= cumulative_days <= cumulative[1],
    )


def parse_report_name(name: str) -> tuple[str, int, int, bool] | None:
    """정기보고서 이름에서 (사업·반기·분기보고서, 기간의 해, 달, 정정 머리말이 있는지). 아니면 None.

    @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
    """
    found = _REPORT_NAME.match(name.strip())
    if found is None:
        return None
    prefix, kind, year, month = found.groups()
    if not 1 <= int(month) <= 12:
        return None
    return kind, int(year), int(month), bool(prefix.strip())


def report_kind(kind: str, period_month: int, fiscal_month: int = 12) -> str | None:
    """보고서 이름과 기간의 달, 결산월로 보고서 코드를 정한다. 맞지 않으면 None.

    @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
    """
    offset = (period_month - fiscal_month) % 12
    if kind == "사업보고서":
        return REPORT_CODES["ANNUAL"] if offset == 0 else None
    if kind == "반기보고서":
        return REPORT_CODES["HALF"] if offset == 6 else None
    if kind == "분기보고서":
        return {3: REPORT_CODES["Q1"], 9: REPORT_CODES["Q3"]}.get(offset)
    return None


def period_end_of(business_year: int, report: str, fiscal_month: int = 12) -> date:
    """사업연도와 보고서의 기간 끝날. 사업연도는 그 보고서의 기간이 끝나는 달력 해다.

    결산월(fiscal_month)은 끝달만 정한다.

    @doc: knowledge/semantic/design/Data.md#203-저장
    """
    month = (fiscal_month - _REPORT_SHAPES[report][1] - 1) % 12 + 1
    following = date(business_year + month // 12, month % 12 + 1, 1)
    return following - timedelta(days=1)


def period_fits(
    business_year: int, report: str, period: tuple[int, int], fiscal_month: int | None
) -> bool:
    """판의 기간(끝나는 해, 달)이 그 사업연도와 보고서의 것인지. 결산월을 모르면 해만 본다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    if fiscal_month is None:
        return period[0] == business_year
    end = period_end_of(business_year, report, fiscal_month)
    return period == (end.year, end.month)


def report_editions(rows: Iterable[DisclosureRow]) -> dict[str, ReportEdition]:
    """공시 목록에서 정기보고서만 골라 접수번호마다 무리 안의 자리를 정한다.

    무리 안에서 정정 머리말이 없는 가장 이른 것이 처음 판이다(없으면 가장 이른 것).

    @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
    """
    groups: dict[tuple[str, str, int, int], list[tuple[DisclosureRow, bool]]] = {}
    for row in rows:
        parsed = parse_report_name(row.report_name)
        if parsed is None:
            continue
        kind, year, month, amended = parsed
        groups.setdefault((row.corp_code, kind, year, month), []).append((row, amended))
    found: dict[str, ReportEdition] = {}
    for (corp, kind, year, month), items in groups.items():
        items.sort(key=lambda pair: (pair[0].receipt_date, pair[0].receipt_no))
        plain = next((row for row, amended in items if not amended), None)
        first = items[0][0] if plain is None else plain
        ordered = [first] + [row for row, _ in items if row is not first]
        for sequence, row in enumerate(ordered):
            found[row.receipt_no] = ReportEdition(
                receipt_no=row.receipt_no,
                corp_code=corp,
                kind=kind,
                period_year=year,
                period_month=month,
                receipt_date=row.receipt_date,
                amended=sequence > 0,
                first_receipt_no=first.receipt_no,
                sequence=sequence,
                # 앞말이 없는 판이 목록에 없으면 가장 이른 정정판을 처음 판으로 둔 것이다.
                first_listed=plain is not None,
                attachment_only=_is_attachment(row.report_name),
            )
    return found


def _is_attachment(name: str) -> bool:
    """앞말이 있고 모두 첨부추가나 첨부정정인지(본문의 숫자는 대개 그대로다)."""
    prefixes = {text.strip() for text in _PREFIX.findall(name)}
    return bool(prefixes) and prefixes <= _ATTACHMENT_PREFIXES


def edition_groups(
    rows: Iterable[DisclosureRow],
) -> dict[ReportGroup, tuple[tuple[str, datetime], ...]]:
    """정기보고서의 무리마다 모든 판(접수번호, 쓸 수 있는 때).

    current_editions가 그때 이미 접수된 더 늦은 판을 알아보는 데 쓴다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    members: dict[ReportGroup, list[tuple[str, datetime]]] = {}
    for item in report_editions(rows).values():
        members.setdefault(item.group, []).append(
            (item.receipt_no, available_at(item.receipt_date, item.receipt_no))
        )
    return {group: tuple(sorted(items)) for group, items in members.items()}


def financial_groups(
    data_dir: str | os.PathLike[str], market: Market = Market.KR, *, as_of: datetime | None = None
) -> dict[ReportGroup, tuple[tuple[str, datetime], ...]]:
    """저장된 공시 목록의 정기보고서로 만든 edition_groups. as_of면 그 시각까지 받은 공시만 본다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    rows = DisclosureStore(data_dir).read(
        market, date.min, date.max, name_pattern=PERIODIC_REPORT_PATTERN
    )
    if as_of is not None:
        moment = require_aware(as_of, "as_of")
        rows = tuple(row for row in rows if row.received_at <= moment)
    return edition_groups(rows)


class FinancialStore:
    """판들을 사업연도와 보고서마다 Parquet 파일에 둔다. 같은 접수번호는 처음 받은 것만 둔다.

    @doc: knowledge/semantic/design/Data.md#203-저장
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def record_accounts(
        self, market: Market, editions: Iterable[AccountEdition]
    ) -> RecordedEditions:
        """다중회사 주요계정의 판들을 적는다."""
        items = list(editions)
        for item in items:
            if not isinstance(item, AccountEdition):
                raise TypeError(f"editions must hold AccountEdition, got {type(item).__name__}")
        return self._record(market, "accounts", _ACCOUNT_SCHEMA, _ACCOUNT_VALUES, items)

    def record_xbrl(
        self, market: Market, editions: Iterable[XbrlEdition], *, retry: bool = False
    ) -> RecordedEditions:
        """XBRL 원본의 판들과 그 결과(찾음, 파일 없음, 거절)를 적는다.

        retry면 이미 적힌 결과(파일 없음, 거절)를 새로 물은 결과로 바꾼다. 찾은 판의 줄은 덮지 않는다.
        """
        items = list(editions)
        for item in items:
            if not isinstance(item, XbrlEdition):
                raise TypeError(f"editions must hold XbrlEdition, got {type(item).__name__}")
        found = [item for item in items if item.status == "found"]
        result = self._record(market, "xbrl", _XBRL_SCHEMA, _XBRL_VALUES, found)
        folder = self._folder(market, "xbrl")
        with write_lock(folder):
            path = folder / "outcomes.parquet"
            old = (
                read_table(path, _OUTCOME_SCHEMA)
                if path.exists()
                else _OUTCOME_SCHEMA.empty_table()
            )
            known = set(old["receipt_no"].to_pylist())
            if retry:
                replaced = {item.edition.receipt_no for item in items}
                old = old.filter(
                    pc.invert(pc.is_in(old["receipt_no"], pa.array(sorted(replaced), pa.string())))
                )
                known -= replaced
            new = [item for item in items if item.edition.receipt_no not in known]
            unique = {item.edition.receipt_no: item for item in new}
            if unique:
                rows = pa.table(
                    {
                        "receipt_no": [item.edition.receipt_no for item in unique.values()],
                        "corp_code": [item.edition.corp_code for item in unique.values()],
                        "business_year": [item.edition.business_year for item in unique.values()],
                        "report": [item.edition.report for item in unique.values()],
                        "status": [item.status for item in unique.values()],
                        "reason": [item.reason for item in unique.values()],
                        "received_at": [
                            item.edition.received_at.astimezone(UTC) for item in unique.values()
                        ],
                    },
                    schema=_OUTCOME_SCHEMA,
                )
                _write(path, pa.concat_tables([old, rows]).sort_by("receipt_no"))
        empty = sum(item.status != "found" for item in unique.values())
        return dataclasses.replace(result, added=result.added + empty)

    def fill_receipt_dates(self, market: Market, dates: Mapping[str, date]) -> int:
        """접수일이 빈 판에 나중에 공시 목록으로 안 접수일을 채우고 available_at을 그 다음 날로 고친다.

        빈 칸만 채우고 이미 있는 접수일과 줄의 값은 바꾸지 않는다. 채운 판의 수를 돌려준다.
        """
        filled: set[str] = set()
        for part, schema in (("accounts", _ACCOUNT_SCHEMA), ("xbrl", _XBRL_SCHEMA)):
            folder = self._folder(market, part)
            with write_lock(folder):
                for path in self._paths(market, part, None, None):
                    table = read_table(path, schema)
                    receipts = table["receipt_no"].to_pylist()
                    known = table["receipt_date"].to_pylist()
                    moments = table["available_at"].to_pylist()
                    changed = False
                    for index, receipt in enumerate(receipts):
                        if known[index] is None and receipt in dates:
                            known[index] = dates[receipt]
                            moments[index] = available_at(dates[receipt], receipt)
                            filled.add(receipt)
                            changed = True
                    if changed:
                        table = table.set_column(
                            table.schema.get_field_index("receipt_date"),
                            schema.field("receipt_date"),
                            pa.array(known, pa.date32()),
                        ).set_column(
                            table.schema.get_field_index("available_at"),
                            schema.field("available_at"),
                            pa.array(moments, START_TYPE),
                        )
                        _write(path, table)
        return len(filled)

    def xbrl_outcomes(self, market: Market) -> dict[str, tuple[str, str | None]]:
        """XBRL을 물은 접수번호마다 (결과, 까닭)."""
        path = self._folder(market, "xbrl") / "outcomes.parquet"
        if not path.exists():
            return {}
        table = read_table(path, _OUTCOME_SCHEMA)
        return {
            receipt: (status, reason)
            for receipt, status, reason in zip(
                table["receipt_no"].to_pylist(),
                table["status"].to_pylist(),
                table["reason"].to_pylist(),
                strict=True,
            )
        }

    def receipts(self, market: Market, part: str = "accounts") -> dict[str, tuple[str, int, str]]:
        """저장된 접수번호마다 (회사, 사업연도, 보고서). part는 accounts나 xbrl."""
        schema = _ACCOUNT_SCHEMA if part == "accounts" else _XBRL_SCHEMA
        found: dict[str, tuple[str, int, str]] = {}
        for path in self._paths(market, part, None, None):
            table = read_table(path, schema, columns=["receipt_no", *_KEY])
            for receipt, corp, year, report in zip(
                table["receipt_no"].to_pylist(),
                table["corp_code"].to_pylist(),
                table["business_year"].to_pylist(),
                table["report"].to_pylist(),
                strict=True,
            ):
                found[receipt] = (corp, year, report)
        return found

    def report_groups(
        self,
        market: Market,
        listed: Mapping[str, ReportGroup],
        fiscal_months: Mapping[str, int],
    ) -> dict[str, ReportGroup]:
        """저장된 접수번호마다 정기보고서의 무리.

        공시 목록에 있으면(listed) 그 무리, 없으면 저장된 줄의 기간, 그것도 없으면 결산월로 셈한 기간이다.
        """
        found: dict[str, ReportGroup] = {}
        for part, schema in (("accounts", _ACCOUNT_SCHEMA), ("xbrl", _XBRL_SCHEMA)):
            columns = ["receipt_no", *_KEY, _PERIOD_COLUMN[part]]
            for path in self._paths(market, part, None, None):
                table = read_table(path, schema, columns=columns)
                found |= _groups_in(table, part, listed, fiscal_months)
        return found

    def read_accounts(
        self,
        market: Market,
        *,
        available_by: datetime | None = None,
        as_of: datetime | None = None,
        years: Iterable[int] | None = None,
        reports: Iterable[str] | None = None,
        corp_codes: Iterable[str] | None = None,
        all_editions: bool = False,
    ) -> pa.Table:
        """(회사, 사업연도, 보고서)마다 그때 쓸 수 있던 마지막 판의 줄들."""
        return self._read(
            market,
            "accounts",
            _ACCOUNT_SCHEMA,
            available_by,
            as_of,
            years,
            reports,
            corp_codes,
            all_editions,
        )

    def read_xbrl(
        self,
        market: Market,
        *,
        available_by: datetime | None = None,
        as_of: datetime | None = None,
        years: Iterable[int] | None = None,
        reports: Iterable[str] | None = None,
        corp_codes: Iterable[str] | None = None,
        all_editions: bool = False,
    ) -> pa.Table:
        """XBRL 원본의 판을 read_accounts와 같은 규칙으로 읽는다."""
        return self._read(
            market,
            "xbrl",
            _XBRL_SCHEMA,
            available_by,
            as_of,
            years,
            reports,
            corp_codes,
            all_editions,
        )

    def current_editions(
        self,
        market: Market,
        *,
        available_by: datetime | None = None,
        as_of: datetime | None = None,
        groups: Mapping[ReportGroup, Sequence[tuple[str, datetime]]] | None = None,
        allow_outdated: bool = False,
    ) -> dict[tuple[str, int, str], tuple[str, str] | None]:
        """(회사, 사업연도, 보고서)마다 그때 쓸 수 있던 마지막 판의 (접수번호, accounts 또는 xbrl).

        두 곳을 함께 보고 쓸 수 있게 된 때가 가장 늦은 판을 고른다. 정정판이 아직 접수되지 않은 때에는
        XBRL로 받은 처음 판이 나온다. 그때 이미 접수된 더 늦은 판이 저장되어 있지 않은(읽지 못했거나
        아직 묻지 않은) 열쇠는 앞 판 대신 None(모름)이다. 기간이 사업연도, 보고서, 결산월과 맞지 않는
        판이 있는 열쇠도 None이다.

        groups(financial_groups)를 주지 않으면 저장된 공시 목록으로 만든다. allow_outdated면 더 늦은
        판이 있는지 보지 않고 저장된 마지막 판을 준다.
        """
        latest: dict[tuple[str, int, str], tuple[datetime, str, str]] = {}
        tables: list[tuple[str, pa.Table]] = []
        for part in ("accounts", "xbrl"):
            schema = _ACCOUNT_SCHEMA if part == "accounts" else _XBRL_SCHEMA
            table = self._read(market, part, schema, available_by, as_of, None, None, None, True)
            tables.append((part, table))
            for corp, year, report, moment, receipt in zip(
                table["corp_code"].to_pylist(),
                table["business_year"].to_pylist(),
                table["report"].to_pylist(),
                table["available_at"].to_pylist(),
                table["receipt_no"].to_pylist(),
                strict=True,
            ):
                key = (corp, year, report)
                if key not in latest or (moment, receipt) > latest[key][:2]:
                    latest[key] = (moment, receipt, part)
        found: dict[tuple[str, int, str], tuple[str, str] | None] = {
            key: (receipt, part) for key, (_, receipt, part) in latest.items()
        }
        if not found:
            return found
        if groups is None:
            groups = {} if allow_outdated else financial_groups(self._data_dir, market, as_of=as_of)
        listed = {receipt: group for group, items in groups.items() for receipt, _ in items}
        profiles = CompanyStore(self._data_dir).read(market, as_of=as_of)
        fiscal = {corp: profile.fiscal_month for corp, profile in profiles.items()}
        limit = None if available_by is None else available_by.astimezone(UTC)
        readable: dict[tuple[tuple[str, int, str], ReportGroup], set[str]] = {}
        periods: dict[tuple[str, int, str], set[tuple[int, int]]] = {}
        for part, table in tables:
            stored = _groups_in(table, part, listed, fiscal)
            for receipt, key in _keys_in(table).items():
                readable.setdefault((key, stored[receipt]), set()).add(receipt)
                periods.setdefault(key, set()).add(stored[receipt][2:])
        for (key, group), receipts in readable.items():
            corp, year, report = key
            fits = period_fits(year, report, group[2:], fiscal.get(corp))
            if not fits or len(periods[key]) > 1:
                found[key] = None
                continue
            if allow_outdated:
                continue
            filed = [
                (moment, receipt)
                for receipt, moment in groups.get(group, ())
                if limit is None or moment <= limit
            ]
            if filed and newest_is_missing(max(filed)[1], receipts, listed):
                found[key] = None
        return found

    def _record(
        self,
        market: Market,
        part: str,
        schema: pa.Schema,
        values: Sequence[str],
        items: Sequence[AccountEdition | XbrlEdition],
    ) -> RecordedEditions:
        by_file: dict[tuple[int, str], list[AccountEdition | XbrlEdition]] = {}
        for item in items:
            key = (item.edition.business_year, item.edition.report)
            by_file.setdefault(key, []).append(item)
        folder = self._folder(market, part)
        totals = {"added": 0, "rows": 0, "same_receipt": 0, "differed": 0, "duplicates": 0}
        with write_lock(folder):
            for (year, report), group in sorted(by_file.items()):
                path = folder / f"{year:04d}" / f"{report}.parquet"
                old = read_table(path, schema) if path.exists() else schema.empty_table()
                stored = _rows_by_receipt(old, values)
                tables: list[pa.Table] = []
                for item in group:
                    receipt = item.edition.receipt_no
                    unique = list(dict.fromkeys(_row_tuple(row, values) for row in item.rows))
                    totals["duplicates"] += len(item.rows) - len(unique)
                    if receipt in stored:
                        totals["same_receipt"] += 1
                        if sorted(stored[receipt], key=repr) != sorted(unique, key=repr):
                            totals["differed"] += 1
                        continue
                    stored[receipt] = unique
                    totals["added"] += 1
                    totals["rows"] += len(unique)
                    if unique:
                        tables.append(_edition_table(schema, values, item.edition, unique))
                if tables:
                    table = pa.concat_tables([old, *tables]).sort_by(
                        [("corp_code", "ascending"), ("receipt_no", "ascending")]
                    )
                    _write(path, table)
        return RecordedEditions(**totals)

    def _read(
        self,
        market: Market,
        part: str,
        schema: pa.Schema,
        available_by: datetime | None,
        as_of: datetime | None,
        years: Iterable[int] | None,
        reports: Iterable[str] | None,
        corp_codes: Iterable[str] | None,
        all_editions: bool,
    ) -> pa.Table:
        chosen_years = None if years is None else set(years)
        chosen_reports = None if reports is None else set(reports)
        condition = pc.scalar(True)
        if corp_codes is not None:
            condition &= pc.field("corp_code").isin(sorted(set(corp_codes)))
        if available_by is not None:
            moment = require_aware(available_by, "available_by").astimezone(UTC)
            condition &= pc.field("available_at") <= pa.scalar(moment, START_TYPE)
        if as_of is not None:
            moment = require_aware(as_of, "as_of").astimezone(UTC)
            condition &= pc.field("received_at") <= pa.scalar(moment, START_TYPE)
        tables = [
            read_table(path, schema, filters=condition)
            for path in self._paths(market, part, chosen_years, chosen_reports)
        ]
        table = pa.concat_tables([schema.empty_table(), *tables])
        if all_editions or table.num_rows == 0:
            return table.sort_by([(name, "ascending") for name in (*_KEY, "receipt_no")])
        # 열쇠마다 쓸 수 있게 된 때가 가장 늦은 판(같으면 접수번호가 큰 판)만 둔다.
        latest: dict[tuple[str, int, str], tuple[datetime, str]] = {}
        for corp, year, report, moment, receipt in zip(
            table["corp_code"].to_pylist(),
            table["business_year"].to_pylist(),
            table["report"].to_pylist(),
            table["available_at"].to_pylist(),
            table["receipt_no"].to_pylist(),
            strict=True,
        ):
            key = (corp, year, report)
            if key not in latest or (moment, receipt) > latest[key]:
                latest[key] = (moment, receipt)
        keep = sorted({receipt for _, receipt in latest.values()})
        chosen = table.filter(pc.is_in(table["receipt_no"], pa.array(keep, pa.string())))
        return chosen.sort_by([(name, "ascending") for name in _KEY])

    def _paths(
        self, market: Market, part: str, years: set[int] | None, reports: set[str] | None
    ) -> list[Path]:
        folder = self._folder(market, part)
        if not folder.is_dir():
            return []
        found = []
        for year_folder in sorted(folder.iterdir()):
            if not year_folder.is_dir() or not year_folder.name.isdigit():
                continue
            if years is not None and int(year_folder.name) not in years:
                continue
            for path in sorted(year_folder.glob("*.parquet")):
                if reports is None or path.stem in reports:
                    found.append(path)
        return found

    def _folder(self, market: Market, part: str) -> Path:
        return market_folder(self._data_dir, _KIND, market) / part


class FinancialAskLog:
    """사업연도·보고서마다 물은 회사, 마지막으로 물은 시각, 줄이 왔는지를 JSON 파일 하나씩에 둔다.

    @doc: knowledge/semantic/design/Data.md#203-저장
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, year: int, report: str) -> dict[str, tuple[datetime, bool]]:
        """회사 → (마지막으로 물은 시각, 줄이 온 적이 있는지)."""
        return read_json(self._path(market, year, report), _VERSION, _parse_asks, {})

    def put(
        self,
        market: Market,
        year: int,
        report: str,
        asked: Mapping[str, bool],
        asked_at: datetime,
    ) -> None:
        """한 번 물은 결과를 더한다. 줄이 온 적이 있는 회사는 없음으로 되돌리지 않는다."""
        moment = require_aware(asked_at, "asked_at").astimezone(UTC)
        if report not in REPORT_CODES.values():
            raise ValueError(f"report must be one of {sorted(REPORT_CODES.values())}")
        for corp in asked:
            _require(corp, _CORP, "corp_code")
        path = self._path(market, year, report)
        with write_lock(path.parent):
            entry = self.read(market, year, report)
            for corp, found in asked.items():
                before = entry.get(corp)
                entry[corp] = (moment, found or (before is not None and before[1]))
            write_json(
                path,
                _VERSION,
                {
                    "asks": {
                        corp: {"asked_at": when.isoformat(), "found": found}
                        for corp, (when, found) in sorted(entry.items())
                    }
                },
            )

    def _path(self, market: Market, year: int, report: str) -> Path:
        folder = market_folder(self._data_dir, _KIND, market) / "asks"
        return folder / f"{year:04d}-{report}.json"


class FinancialStateLog:
    """채우기와 날마다의 수집이 어디까지 했는지(이름마다 날짜 하나)를 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market) -> dict[str, date]:
        """이름마다의 날짜."""
        return read_json(self._path(market), _VERSION, _parse_state, {})

    def put(self, market: Market, name: str, day: date) -> None:
        """이름 하나의 날짜를 적는다."""
        require_day(day, "day")
        folder = market_folder(self._data_dir, _KIND, market)
        with write_lock(folder):
            content = self.read(market) | {name: day}
            write_json(
                self._path(market),
                _VERSION,
                {"marks": {key: value.isoformat() for key, value in sorted(content.items())}},
            )

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _KIND, market) / "state.json"


class CompanyStore:
    """기업개황을 받은 날과 함께 둔다. 값이 바뀌면 앞의 것을 남기고 새 줄을 더한다.

    @doc: knowledge/semantic/design/Data.md#206-기업개황
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def record(
        self, market: Market, profiles: Iterable[CompanyProfile], received_at: datetime
    ) -> int:
        """받은 기업개황을 적고 새로 더한 줄 수를 돌려준다. 같은 값이면 confirmed_at만 늦춘다."""
        moment = require_aware(received_at, "received_at").astimezone(UTC)
        items = list(profiles)
        for item in items:
            if not isinstance(item, CompanyProfile):
                raise TypeError(f"profiles must hold CompanyProfile, got {type(item).__name__}")
        folder = market_folder(self._data_dir, _KIND, market)
        path = folder / "companies.parquet"
        added = 0
        with write_lock(folder):
            rows = (
                read_table(path, _COMPANY_SCHEMA)
                if path.exists()
                else _COMPANY_SCHEMA.empty_table()
            ).to_pylist()
            last: dict[str, dict[str, object]] = {}
            for row in rows:
                last[str(row["corp_code"])] = row
            for item in items:
                current = last.get(item.corp_code)
                values = item.values()
                if (
                    current is not None
                    and tuple(current[name] for name in _COMPANY_VALUES) == values
                ):
                    current["confirmed_at"] = max(current["confirmed_at"], moment)
                    continue
                row = {
                    "corp_code": item.corp_code,
                    **dict(zip(_COMPANY_VALUES, values, strict=True)),
                }
                row |= {"received_at": moment, "confirmed_at": moment}
                rows.append(row)
                last[item.corp_code] = row
                added += 1
            table = pa.Table.from_pylist(rows, schema=_COMPANY_SCHEMA).sort_by(
                [("corp_code", "ascending"), ("received_at", "ascending")]
            )
            _write(path, table)
        return added

    def confirmed(self, market: Market) -> dict[str, datetime]:
        """회사마다 기업개황을 마지막으로 받은 시각(값이 같아 늦춘 시각 포함)."""
        path = market_folder(self._data_dir, _KIND, market) / "companies.parquet"
        if not path.exists():
            return {}
        table = read_table(path, _COMPANY_SCHEMA, columns=["corp_code", "confirmed_at"])
        found: dict[str, datetime] = {}
        for corp, moment in zip(
            table["corp_code"].to_pylist(), table["confirmed_at"].to_pylist(), strict=True
        ):
            found[corp] = max(moment, found.get(corp, moment))
        return found

    def fiscal_month_changes(self, market: Market) -> dict[str, datetime]:
        """지금 결산월이 그 앞에 쓰던 값(앞의 줄, 처음이면 12월로 본 것)과 달라진 회사와 그것을 안 시각."""
        path = market_folder(self._data_dir, _KIND, market) / "companies.parquet"
        if not path.exists():
            return {}
        table = read_table(
            path, _COMPANY_SCHEMA, columns=["corp_code", "fiscal_month", "received_at"]
        )
        months: dict[str, int] = {}
        found: dict[str, datetime] = {}
        # 파일은 회사, 받은 시각 차례다.
        for row in table.to_pylist():
            corp, month = row["corp_code"], row["fiscal_month"]
            if month != months.get(corp, 12):
                found[corp] = row["received_at"]
            months[corp] = month
        return found

    def read(self, market: Market, *, as_of: datetime | None = None) -> dict[str, CompanyProfile]:
        """회사마다 그 시각까지 받은 마지막 기업개황."""
        path = market_folder(self._data_dir, _KIND, market) / "companies.parquet"
        if not path.exists():
            return {}
        moment = None if as_of is None else require_aware(as_of, "as_of").astimezone(UTC)
        found: dict[str, CompanyProfile] = {}
        for row in read_table(path, _COMPANY_SCHEMA).to_pylist():
            if moment is not None and row["received_at"] > moment:
                continue
            found[row["corp_code"]] = CompanyProfile(
                corp_code=row["corp_code"], **{name: row[name] for name in _COMPANY_VALUES}
            )
        return found


# 줄에서 기간의 끝을 읽는 열.
_PERIOD_COLUMN = {"accounts": "current_period", "xbrl": "period_end"}


def newest_is_missing(newest: str, stored: Iterable[str], listed: Mapping[str, object]) -> bool:
    """무리에서 가장 늦은 판(newest)이 저장되지 않아 저장된 판들이 뒤처졌는지.

    공시 목록에 아직 없는 저장된 판이 접수번호로 newest보다 늦으면 뒤처진 것이 아니다.

    @doc: knowledge/semantic/design/Data.md#205-읽기
    """
    return all(receipt != newest and (receipt in listed or receipt < newest) for receipt in stored)


def _keys_in(table: pa.Table) -> dict[str, tuple[str, int, str]]:
    return {
        receipt: (corp, year, report)
        for receipt, corp, year, report in zip(
            table["receipt_no"].to_pylist(),
            *(table[name].to_pylist() for name in _KEY),
            strict=True,
        )
    }


def _groups_in(
    table: pa.Table,
    part: str,
    listed: Mapping[str, ReportGroup],
    fiscal_months: Mapping[str, int],
) -> dict[str, ReportGroup]:
    ends: dict[str, tuple[int, int]] = {}
    for receipt, value in zip(
        table["receipt_no"].to_pylist(), table[_PERIOD_COLUMN[part]].to_pylist(), strict=True
    ):
        if isinstance(value, date):
            days = [(value.year, value.month)]
        else:
            days = [(int(year), int(month)) for year, month in _PERIOD_DAY.findall(value)]
        if days:
            ends[receipt] = max(*days, ends.get(receipt, days[0]))
    found: dict[str, ReportGroup] = {}
    for receipt, (corp, year, report) in _keys_in(table).items():
        if receipt in listed:
            found[receipt] = listed[receipt]
            continue
        end = period_end_of(year, report, fiscal_months.get(corp, 12))
        period = ends.get(receipt, (end.year, end.month))
        found[receipt] = (corp, _REPORT_SHAPES[report][0], *period)
    return found


def _edition_table(
    schema: pa.Schema,
    values: Sequence[str],
    edition: FinancialEdition,
    rows: list[tuple[object, ...]],
) -> pa.Table:
    count = len(rows)
    columns: dict[str, list[object]] = {
        "corp_code": [edition.corp_code] * count,
        "business_year": [edition.business_year] * count,
        "report": [edition.report] * count,
        "receipt_no": [edition.receipt_no] * count,
        "receipt_date": [edition.receipt_date] * count,
        "available_at": [edition.available_at] * count,
        "received_at": [edition.received_at.astimezone(UTC)] * count,
    }
    for index, name in enumerate(values):
        columns[name] = [row[index] for row in rows]
    return pa.table(columns, schema=schema)


def _rows_by_receipt(table: pa.Table, values: Sequence[str]) -> dict[str, list[tuple[object, ...]]]:
    found: dict[str, list[tuple[object, ...]]] = {}
    if table.num_rows == 0:
        return found
    lists = [table[name].to_pylist() for name in values]
    for index, receipt in enumerate(table["receipt_no"].to_pylist()):
        found.setdefault(receipt, []).append(tuple(column[index] for column in lists))
    return found


def _row_tuple(row: Mapping[str, object], values: Sequence[str]) -> tuple[object, ...]:
    return tuple(row[name] for name in values)


def _check_values(row: Mapping[str, object], schema: pa.Schema, values: Sequence[str]) -> None:
    if not isinstance(row, Mapping):
        raise TypeError("rows must be mappings")
    if set(row) != set(values):
        raise ValueError(
            f"row fields differ: missing {sorted(set(values) - set(row))}, unknown {sorted(set(row) - set(values))}"
        )
    for name in values:
        value = row[name]
        field = schema.field(name)
        if value is None:
            if not field.nullable:
                raise ValueError(f"{name} must not be empty")
            continue
        if pa.types.is_integer(field.type):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int, got {type(value).__name__}")
            if not -_INT_LIMIT <= value < _INT_LIMIT:
                raise ValueError(f"{name} does not fit int64")
        elif pa.types.is_date(field.type):
            require_day(value, name)
        elif pa.types.is_boolean(field.type):
            if not isinstance(value, bool):
                raise TypeError(f"{name} must be bool, got {type(value).__name__}")
        elif not isinstance(value, str):
            raise TypeError(f"{name} must be str, got {type(value).__name__}")


def _write(path: Path, table: pa.Table) -> None:
    write_atomically(
        path,
        lambda temporary: pq.write_table(
            table, temporary, compression="zstd", row_group_size=_ROW_GROUP_SIZE
        ),
    )


def _parse_asks(content: dict[str, object]) -> dict[str, tuple[datetime, bool]]:
    asks = content["asks"]
    if not isinstance(asks, dict):
        raise TypeError("asks must be an object")
    return {
        corp: (datetime.fromisoformat(value["asked_at"]), bool(value["found"]))
        for corp, value in asks.items()
    }


def _parse_state(content: dict[str, object]) -> dict[str, date]:
    marks = content["marks"]
    if not isinstance(marks, dict):
        raise TypeError("marks must be an object")
    return {name: date.fromisoformat(value) for name, value in marks.items()}


def _require(value: object, pattern: re.Pattern[str], name: str) -> None:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError(f"{name} has a wrong shape: {value!r}")
