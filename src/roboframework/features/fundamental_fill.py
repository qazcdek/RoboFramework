"""저장한 분기 재무의 판들에서 자리 하나의 열 입력(Features.md 12.8)을 셈하는 순수 함수.

저장소를 부르지 않는다. 부르는 쪽(backtest)이 저장소에서 읽은 판을 아래 모양으로 바꿔 넘긴다. 12.2~12.4의
분기 맞추기, 4분기 빼기, TTM, 정정으로 모르는 분기, 200일, 연결·별도, 통화, 2015년 전기 금액의 예외, 금융회사
가르기를 모두 여기서 한다.

@doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType

from .fundamental_inputs import FUNDAMENTAL_STATISTICS

# @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
# 계정 일곱(Connectors.md 6.7의 이름). 앞의 셋은 재무상태(분기 말 값), 뒤의 넷은 손익이다.
FINANCIAL_ITEMS = (
    "TOTAL_ASSETS",
    "TOTAL_LIABILITIES",
    "TOTAL_EQUITY",
    "REVENUE",
    "OPERATING_INCOME",
    "PRETAX_INCOME",
    "NET_INCOME",
)
# @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
# 보고서(Data.md 20.1의 REPORT_CODES 이름), 연결·별도, 쓰는 날의 한도와 기간의 날 수, 금융회사를 가르는 날.
REPORTS = ("Q1", "HALF", "Q3", "ANNUAL")
BASES = ("CFS", "OFS")
STALE_DAYS = 200
QUARTER_DAYS = (80, 100)
YEAR_DAYS = (350, 380)
FINANCIAL_DATA_FROM = date(2023, 9, 30)
PRIOR_AMOUNTS_BEFORE = date(2016, 1, 1)

_HOLDING_CODE = "64992"


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialAmount:
    """계정 하나의 금액. 손익의 `current`는 1~3분기 보고서에서 석 달치, 사업보고서에서 한 해치다.

    `cumulative`는 반기·3분기 보고서의 누적(1분기는 `current`와 같다). `current_ok`, `cumulative_ok`는 그 칸의 기간
    글의 날 수가 표준 범위(Connectors.md 6.7)에 들어 셈에 써도 되는지다(Data.md 20.2의 `*_comparable`). 처음 값이 없어
    늘 준다. 전기 금액(`prior`)이면 전기의 글로 정하고, 글이 없거나 읽지 못하면 거짓이다. 고를 수 없거나 문제로 적힌
    계정은 금액을 None으로.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    current: int | None
    currency: str
    cumulative: int | None = None
    current_ok: bool
    cumulative_ok: bool

    def __post_init__(self) -> None:
        for name in ("current", "cumulative"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError(f"{name} must be int or None, got {type(value).__name__}")
        if not isinstance(self.currency, str) or not self.currency:
            raise ValueError("currency must be a non-empty str")
        for name in ("current_ok", "cumulative_ok"):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be bool")


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialStatement:
    """판 하나의 연결이나 별도 재무.

    `fiscal_start`는 회계연도의 첫날(누적 기간의 첫날)이고 모르면 None이다. `quarter_start`는 반기·3분기 손익 석 달
    기간의 첫날이다(1분기는 쓰지 않고 늘 `fiscal_start`로 센다, 사업보고서는 None). `fiscal_start`를 알면
    석 달 기간은 둘 가운데 늦은 날부터 센다. `prior`는 같은 보고서의 전기
    금액(`frmtrm`)이고 2015년의 예외에만 쓴다.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    fiscal_start: date | None
    amounts: Mapping[str, FinancialAmount]
    quarter_start: date | None = None
    prior: Mapping[str, FinancialAmount] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("amounts", "prior"):
            values = dict(getattr(self, name))
            unknown = sorted(set(values) - set(FINANCIAL_ITEMS))
            if unknown:
                raise ValueError(f"unknown items {unknown}")
            if not all(isinstance(value, FinancialAmount) for value in values.values()):
                raise TypeError(f"{name} values must be FinancialAmount")
            object.__setattr__(self, name, MappingProxyType(values))


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportVersion:
    """보고서의 판 하나(접수번호).

    `statements`는 연결(`CFS`)·별도(`OFS`) → 재무다. 받았는데 줄이 없으면 빈 사전, 판의 값을 모르면(정정 앞 판의
    XBRL이 없거나 거절됨) None이다. `available_at`은 그 판을 쓸 수 있는 첫 시각(Data.md 20.5)이다.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    receipt_no: str
    available_at: datetime
    statements: Mapping[str, FinancialStatement] | None

    def __post_init__(self) -> None:
        if self.available_at.tzinfo is None:
            raise ValueError("available_at must have a time zone")
        if self.statements is not None:
            values = dict(self.statements)
            unknown = sorted(set(values) - set(BASES))
            if unknown:
                raise ValueError(f"unknown bases {unknown}")
            object.__setattr__(self, "statements", MappingProxyType(values))


@dataclass(frozen=True, slots=True, kw_only=True)
class PeriodicReport:
    """정기보고서 하나(회사, 보고서 이름, 기간이 같은 판들의 무리)와 그 기간의 끝날.

    `period_end`는 당기 글의 끝날이다. `listed_month`는 공시 목록 보고서명의 `(YYYY.MM)`(해, 달)이고 공시 목록에
    없는 무리면 None이다. 주면 보고서를 그 달의 분기로 두고, `period_end`의 달이 그와 다르면 판을 모두 모름으로
    본다(글이 잘못 적힌 판의 값을 다른 분기의 값으로 쓰지 않는다).

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    report: str
    period_end: date
    versions: tuple[ReportVersion, ...]
    listed_month: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        if self.report not in REPORTS:
            raise ValueError(f"report must be one of {REPORTS}, got {self.report!r}")
        object.__setattr__(self, "versions", tuple(self.versions))
        if self.listed_month is not None:
            listed = tuple(self.listed_month)
            if len(listed) != 2 or not all(type(part) is int for part in listed) or not 1 <= listed[1] <= 12:
                raise ValueError(f"listed_month must be (year, month), got {self.listed_month!r}")
            object.__setattr__(self, "listed_month", listed)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompanyFinancials:
    """한 회사의 정기보고서들과, 정한 날에 굳힌 업종 코드(KSIC, 모르면 None).

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    industry_code: str | None
    reports: tuple[PeriodicReport, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "reports", tuple(self.reports))


@dataclass(frozen=True, slots=True, kw_only=True)
class FundamentalFill:
    """자리 하나의 열 입력 열 개(빈값은 None), 쓴 분기 `q`의 끝날, 결과에 적을 것.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    values: Mapping[str, Decimal | None]
    quarter_end: date | None
    notes: tuple[str, ...]


_EMPTY = MappingProxyType(
    {name: None for statistic in FUNDAMENTAL_STATISTICS.values() for name in statistic[:2]}
)


@dataclass(frozen=True, slots=True)
class _Value:
    amount: int
    currency: str
    start: date | None = None
    end: date | None = None


_Month = tuple[int, int]


def _month(day: date) -> _Month:
    return day.year, day.month


def _back(month: _Month, months: int) -> _Month:
    index = month[0] * 12 + month[1] - 1 - months
    return index // 12, index % 12 + 1


def _within(days: int, limits: tuple[int, int]) -> bool:
    return limits[0] <= days <= limits[1]


def _length(start: date, end: date) -> int:
    return (end - start).days + 1


class _Reader:
    """정한 시각까지 쓸 수 있던 판으로 본 회사의 보고서들.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    def __init__(self, company: CompanyFinancials, known_at: datetime) -> None:
        self.notes: list[str] = []
        # 끝달 → (보고서, 고른 판의 재무 또는 None). 같은 끝달이면 사업보고서가 이긴다.
        self.chosen: dict[_Month, tuple[PeriodicReport, Mapping[str, FinancialStatement] | None]] = {}
        self.filed: list[tuple[PeriodicReport, list[ReportVersion]]] = []
        found: dict[_Month, list[tuple[PeriodicReport, list[ReportVersion]]]] = {}
        for report in company.reports:
            versions = sorted(
                (item for item in report.versions if item.available_at <= known_at),
                key=lambda item: (item.available_at, item.receipt_no),
            )
            if not versions:
                continue
            key = _report_month(report)
            if key != _month(report.period_end):
                # 당기 글의 끝달이 보고서명과 다르다: 보고서명의 분기에 두고 판을 모두 모름으로 본다.
                self.notes.append(f"period_mismatch:{report.period_end.isoformat()}:{key[0]}-{key[1]:02d}")
                versions = [replace(item, statements=None) for item in versions]
                report = replace(report, period_end=_month_end(key), versions=tuple(versions))
            found.setdefault(key, []).append((report, versions))
            if key in self.chosen and self.chosen[key][0].report == "ANNUAL":
                continue
            self.chosen[key] = (report, versions[-1].statements)
        for key, items in sorted(found.items()):
            if _duplicated([report for report, _ in items]):
                # 어느 것이 맞는지 모르므로 그 끝달만 모름으로 둔다. 받은 차례에 기대지 않게 보고서 이름으로 고른다.
                self.notes.append(f"duplicate_reports:{key[0]}-{key[1]:02d}")
                items = [
                    (
                        replace(report, period_end=_month_end(key)),
                        [replace(item, statements=None) for item in versions],
                    )
                    for report, versions in items
                ]
                last = max((report for report, _ in items), key=lambda one: REPORTS.index(one.report))
                self.chosen[key] = (last, None)
            self.filed.extend(items)

    def report(self, month: _Month, kind: str | None = None) -> PeriodicReport | None:
        found = self.chosen.get(month)
        if found is None or (kind is not None and found[0].report != kind):
            return None
        return found[0]

    def statements(self, month: _Month) -> Mapping[str, FinancialStatement] | None:
        return self.chosen[month][1]


def _report_month(report: PeriodicReport) -> _Month:
    """보고서를 두는 끝달: 보고서명의 끝달을 주었으면 그 달, 아니면 당기 글의 끝달."""
    return report.listed_month or _month(report.period_end)


def _duplicated(reports: Sequence[PeriodicReport]) -> bool:
    """끝달이 같은 보고서들에 사업보고서가 둘 이상이거나 사업보고서가 아닌 보고서가 둘 이상인지.

    사업보고서 하나와 분기 보고서 하나는 겹침이 아니다(사업보고서가 이긴다).
    """
    annual = sum(report.report == "ANNUAL" for report in reports)
    return annual > 1 or len(reports) - annual > 1


@dataclass(frozen=True, slots=True)
class _Term:
    """통계량의 값 하나: 기대는 보고서의 끝달들과, 연결·별도를 정한 뒤 값을 내는 함수."""

    months: tuple[_Month, ...] | None
    value: Callable[[str], _Value | None]


_MISSING = _Term(None, lambda basis: None)


def fundamental_columns(company: CompanyFinancials, *, day: date, known_at: datetime) -> FundamentalFill:
    """자리 `day`(정한 시각 `known_at`까지 쓸 수 있던 판만 봄)의 열 입력 열 개를 셈한다.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """
    if not isinstance(company, CompanyFinancials):
        raise TypeError(f"company must be CompanyFinancials, got {type(company).__name__}")
    if known_at.tzinfo is None:
        raise ValueError("known_at must have a time zone")
    reader = _Reader(company, known_at)
    kind = _financial_kind(company.industry_code, reader)
    if kind is not None:
        return FundamentalFill(values=_EMPTY, quarter_end=None, notes=(kind,))
    quarter = _quarter(reader)
    if quarter is None:
        return FundamentalFill(values=_EMPTY, quarter_end=None, notes=(*reader.notes, "no_report"))
    if (day - quarter.period_end).days > STALE_DAYS:
        return FundamentalFill(
            values=_EMPTY, quarter_end=quarter.period_end, notes=(*reader.notes, "stale")
        )
    q = _month(quarter.period_end)
    terms = {
        "p1": (_ttm(reader, q, "OPERATING_INCOME"), _balance(reader, q, "TOTAL_ASSETS")),
        "p2": (_income(reader, q, "NET_INCOME"), _balance(reader, _back(q, 3), "TOTAL_EQUITY")),
        "e1": (_surprise(reader, q, "NET_INCOME"), _balance(reader, q, "TOTAL_ASSETS")),
        "e2": (_surprise(reader, q, "REVENUE"), _balance(reader, q, "TOTAL_ASSETS")),
        "g1": (_balance(reader, q, "TOTAL_ASSETS"), _balance(reader, _back(q, 12), "TOTAL_ASSETS")),
    }
    values: dict[str, Decimal | None] = {}
    for statistic, (numerator, denominator) in sorted(terms.items()):
        pair = _evaluate(reader, (numerator, denominator))
        names = FUNDAMENTAL_STATISTICS[statistic][:2]
        for name, value in zip(names, pair or (None, None), strict=True):
            values[name] = None if value is None else Decimal(value)
    notes = tuple(dict.fromkeys(reader.notes))
    return FundamentalFill(
        values=MappingProxyType(dict(sorted(values.items()))), quarter_end=quarter.period_end, notes=notes
    )


def _financial_kind(code: str | None, reader: _Reader) -> str | None:
    """금융회사면 "financial", 가르지 못하면 "unclassified", 아니면 None(12.2)."""
    if code is None:
        return "unclassified"
    if code[:2] in ("64", "65", "66") and code != _HOLDING_CODE:
        return "financial"
    if code != _HOLDING_CODE:
        return None
    seen = False
    for report, versions in reader.filed:
        if report.period_end >= FINANCIAL_DATA_FROM:
            continue
        known = [item.statements for item in versions if item.statements is not None]
        if not known:
            continue
        seen = True
        if any(_has_accounts(statements) for statements in known):
            return None
    return "financial" if seen else "unclassified"


def _has_accounts(statements: Mapping[str, FinancialStatement]) -> bool:
    return any(
        amount.current is not None or amount.cumulative is not None
        for statement in statements.values()
        for amount in statement.amounts.values()
    )


def _quarter(reader: _Reader) -> PeriodicReport | None:
    """`q`: 쓸 수 있던 가장 늦은 분기. 정정으로 값을 모르는 분기는 건너뛴다(12.3, 12.4)."""
    for month in sorted(reader.chosen, reverse=True):
        report, statements = reader.chosen[month]
        if statements is None:
            reader.notes.append(f"rolled_back:{report.period_end.isoformat()}")
            continue
        return report
    return None


def _income_months(reader: _Reader, month: _Month) -> tuple[_Month, ...] | None:
    report = reader.report(month)
    if report is None:
        return None
    if report.report == "ANNUAL":
        return (month, _back(month, 3)) if reader.report(_back(month, 3), "Q3") else None
    return (month,)


def _income(reader: _Reader, month: _Month, item: str) -> _Term:
    """분기 하나의 손익(석 달치). 4분기는 한 해 − 3분기 누적이다(12.2)."""
    months = _income_months(reader, month)
    if months is None:
        return _MISSING

    def value(basis: str) -> _Value | None:
        report = reader.chosen[month][0]
        statement = _statement(reader, month, basis)
        if statement is None:
            return None
        amount = statement.amounts.get(item)
        if amount is None or amount.current is None or not amount.current_ok:
            return None
        end = report.period_end
        if report.report != "ANNUAL":
            start = statement.fiscal_start if report.report == "Q1" else statement.quarter_start
            if start is not None and statement.fiscal_start is not None:
                # 회계연도가 석 달 기간의 중간에 시작했으면(새로 세운 회사의 첫 반기·3분기) 그날부터 센다.
                start = max(start, statement.fiscal_start)
            if start is None or not _within(_length(start, end), QUARTER_DAYS):
                return None
            if report.report != "Q1":
                _check_cumulative(reader, month, item, basis, amount)
            return _Value(amount.current, amount.currency, start, end)
        third = _statement(reader, _back(month, 3), basis)
        third_report = reader.chosen[_back(month, 3)][0]
        if third is None or statement.fiscal_start is None or third.fiscal_start != statement.fiscal_start:
            return None
        cumulative = third.amounts.get(item)
        if cumulative is None or cumulative.cumulative is None or not cumulative.cumulative_ok:
            return None
        start = third_report.period_end + timedelta(days=1)
        if (
            cumulative.currency != amount.currency
            or not _within(_length(statement.fiscal_start, end), YEAR_DAYS)
            or not _within(_length(start, end), QUARTER_DAYS)
        ):
            return None
        return _Value(amount.current - cumulative.cumulative, amount.currency, start, end)

    return _Term(months, value)


def _check_cumulative(
    reader: _Reader, month: _Month, item: str, basis: str, amount: FinancialAmount
) -> None:
    """반기·3분기의 석 달치를 누적의 차와 견줘 다르면 적는다(값은 석 달치를 쓴다, 12.2)."""
    before = _back(month, 3)
    if amount.cumulative is None or not amount.cumulative_ok or reader.report(before) is None:
        return
    statement = _statement(reader, month, basis)
    earlier = _statement(reader, before, basis)
    if (
        statement is None
        or earlier is None
        or statement.fiscal_start is None
        or earlier.fiscal_start != statement.fiscal_start
    ):
        return
    previous = earlier.amounts.get(item)
    if previous is None or previous.currency != amount.currency:
        return
    total = previous.cumulative if previous.cumulative is not None else previous.current
    if total is not None and amount.cumulative - total != amount.current:
        reader.notes.append(f"quarter_check:{reader.chosen[month][0].period_end.isoformat()}:{item}")


def _prior_income(reader: _Reader, month: _Month, item: str) -> _Term:
    """2015년의 분기 손익: 한 해 뒤 같은 분기 보고서(`month`)의 전기 금액으로 낸다(12.3의 예외)."""
    months = _income_months(reader, month)
    if months is None:
        return _MISSING

    def value(basis: str) -> _Value | None:
        report = reader.chosen[month][0]
        statement = _statement(reader, month, basis)
        if statement is None:
            return None
        amount = statement.prior.get(item)
        if amount is None or amount.current is None or not amount.current_ok:
            return None
        if report.report != "ANNUAL":
            return _Value(amount.current, amount.currency)
        third = _statement(reader, _back(month, 3), basis)
        cumulative = None if third is None else third.prior.get(item)
        if cumulative is None or cumulative.cumulative is None or not cumulative.cumulative_ok:
            return None
        if cumulative.currency != amount.currency:
            return None
        return _Value(amount.current - cumulative.cumulative, amount.currency)

    return _Term(months, value)


def _balance(reader: _Reader, month: _Month, item: str) -> _Term:
    if reader.report(month) is None:
        return _MISSING

    def value(basis: str) -> _Value | None:
        statement = _statement(reader, month, basis)
        amount = None if statement is None else statement.amounts.get(item)
        if amount is None or amount.current is None:
            return None
        return _Value(amount.current, amount.currency)

    return _Term((month,), value)


def _ttm(reader: _Reader, month: _Month, item: str) -> _Term:
    """`q`까지 연이은 석 달짜리 넉 분기의 합(12.1, 12.2)."""
    parts = [_income(reader, _back(month, 3 * back), item) for back in range(4)]
    if any(part.months is None for part in parts):
        return _MISSING
    months = tuple(month for part in parts for month in part.months or ())

    def value(basis: str) -> _Value | None:
        values = [part.value(basis) for part in parts]
        if any(item is None for item in values):
            return None
        found = [item for item in values if item is not None]
        for later, earlier in zip(found, found[1:]):
            if earlier.end is None or later.start != earlier.end + timedelta(days=1):
                return None
        if len({item.currency for item in found}) != 1:
            return None
        return _Value(sum(item.amount for item in found), found[0].currency)

    return _Term(months, value)


def _surprise(reader: _Reader, month: _Month, item: str) -> _Term:
    """분기 손익 − 한 해 전 같은 분기 손익. 한 해 전이 2015년이고 보고서가 없으면 전기 금액으로(12.3)."""
    now = _income(reader, month, item)
    year_ago = _back(month, 12)
    before = _income(reader, year_ago, item)
    prior = before.months is None and _month_end(year_ago) < PRIOR_AMOUNTS_BEFORE
    if prior:
        before = _prior_income(reader, month, item)
    if now.months is None or before.months is None:
        return _MISSING
    current, earlier = now, before

    def value(basis: str) -> _Value | None:
        one, other = current.value(basis), earlier.value(basis)
        if one is None or other is None or one.currency != other.currency:
            return None
        if prior:
            reader.notes.append("prior_amounts")
        return _Value(one.amount - other.amount, one.currency)

    return _Term(tuple(dict.fromkeys((*now.months, *before.months))), value)


def _month_end(month: _Month) -> date:
    following = _back(month, -1)
    return date(following[0], following[1], 1) - timedelta(days=1)


def _statement(reader: _Reader, month: _Month, basis: str) -> FinancialStatement | None:
    statements = reader.statements(month)
    return None if statements is None else statements.get(basis)


def _basis(reader: _Reader, months: Sequence[_Month]) -> str | None:
    """서로 빼거나 나누는 값들의 연결·별도: 보고서마다 연결이 있으면 연결인데, 다르면 모두 별도(12.2)."""
    found = [reader.statements(month) for month in months]
    if any(statements is None or not statements for statements in found):
        return None
    preferred = {"CFS" if "CFS" in statements else "OFS" for statements in found if statements}
    if len(preferred) == 1:
        return preferred.pop()
    if all("OFS" in statements for statements in found if statements is not None):
        return "OFS"
    return None


def _evaluate(reader: _Reader, terms: tuple[_Term, _Term]) -> tuple[int, int] | None:
    """분자와 분모를 같은 연결·별도와 같은 통화로 낸다. 하나라도 낼 수 없으면 None."""
    if any(term.months is None for term in terms):
        return None
    months = tuple(dict.fromkeys(month for term in terms for month in term.months or ()))
    basis = _basis(reader, months)
    if basis is None:
        return None
    numerator, denominator = (term.value(basis) for term in terms)
    if numerator is None or denominator is None or numerator.currency != denominator.currency:
        return None
    return numerator.amount, denominator.amount
