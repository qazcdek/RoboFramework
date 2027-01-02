"""저장한 분기 재무에서 열 입력 셈하기(Features.md 12.9): 손으로 셈한 예, 앞날을 바꿔도 같음, 12.2~12.4의 규칙.

@doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from roboframework.features.fundamental_fill import (
    CompanyFinancials,
    FinancialAmount,
    FinancialStatement,
    PeriodicReport,
    ReportVersion,
    fundamental_columns,
)

# 분기(석 달)의 손익과 분기 말의 재무상태. 2016년 4분기 손익은 사업보고서의 한 해 − 3분기 누적으로 나온다.
INCOME = {
    "OPERATING_INCOME": {(2016, 1): 10, (2016, 2): 20, (2016, 3): 30, (2016, 4): 40, (2017, 1): 50},
    "NET_INCOME": {(2016, 1): 5, (2016, 2): 6, (2016, 3): 7, (2016, 4): 12, (2017, 1): 9},
    "REVENUE": {(2016, 1): 100, (2016, 2): 110, (2016, 3): 120, (2016, 4): 125, (2017, 1): 130},
}
ASSETS = {(2015, 4): 900, (2016, 1): 1000, (2016, 2): 1100, (2016, 3): 1200, (2016, 4): 1300, (2017, 1): 1400}
EQUITY = {(2015, 4): 450, (2016, 1): 460, (2016, 2): 470, (2016, 3): 480, (2016, 4): 500, (2017, 1): 520}
# 2016년 보고서의 전기 금액(2015년): 분기 보고서는 석 달치와 누적, 사업보고서는 한 해.
PRIOR = {"NET_INCOME": {1: 3, 2: 4, 3: 5, 4: 20}, "REVENUE": {1: 90, 2: 95, 3: 100, 4: 400}}
ENDS = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
KINDS = {1: "Q1", 2: "HALF", 3: "Q3", 4: "ANNUAL"}
# 보고서마다 쓸 수 있게 되는 날(사업보고서는 다음 해).
FILED = {1: (5, 16), 2: (8, 16), 3: (11, 15), 4: (3, 20)}
# 기간 글의 날 수가 표준 범위에 든다는 두 표시(처음 값이 없다).
OK = {"current_ok": True, "cumulative_ok": True}
QUARTERS = [(2015, 4), (2016, 1), (2016, 2), (2016, 3), (2016, 4), (2017, 1)]


def _at(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def _d(value: int) -> Decimal:
    return Decimal(value)


def _amounts(year: int, quarter: int, currency: str) -> dict[str, FinancialAmount]:
    amounts = {
        "TOTAL_ASSETS": FinancialAmount(current=ASSETS[year, quarter], currency=currency, **OK),
        "TOTAL_EQUITY": FinancialAmount(current=EQUITY[year, quarter], currency=currency, **OK),
    }
    if year == 2015:
        return amounts
    for item, values in INCOME.items():
        cumulative = sum(values[year, k] for k in range(1, quarter + 1))
        if quarter == 4:
            amounts[item] = FinancialAmount(current=cumulative, currency=currency, **OK)
        else:
            amounts[item] = FinancialAmount(
                current=values[year, quarter], cumulative=cumulative, currency=currency, **OK
            )
    return amounts


def _prior(year: int, quarter: int, currency: str) -> dict[str, FinancialAmount]:
    if year != 2016:
        return {}
    prior = {}
    for item, values in PRIOR.items():
        if quarter == 4:
            prior[item] = FinancialAmount(current=values[4], currency=currency, **OK)
        else:
            cumulative = sum(values[k] for k in range(1, quarter + 1))
            prior[item] = FinancialAmount(current=values[quarter], cumulative=cumulative, currency=currency, **OK)
    return prior


def _statement(year: int, quarter: int, currency: str = "KRW", **changes: object) -> FinancialStatement:
    month, _ = ENDS[quarter]
    values: dict[str, object] = {
        "fiscal_start": date(year, 1, 1),
        "quarter_start": None if quarter == 4 else date(year, month - 2, 1),
        "amounts": _amounts(year, quarter, currency),
        "prior": _prior(year, quarter, currency),
    }
    values.update(changes)
    return FinancialStatement(**values)  # type: ignore[arg-type]


def _filed(year: int, quarter: int) -> datetime:
    month, day = FILED[quarter]
    return _at(year + 1 if quarter == 4 else year, month, day)


def _report(
    year: int,
    quarter: int,
    statements: dict[str, FinancialStatement] | None = None,
    versions: tuple[ReportVersion, ...] | None = None,
) -> PeriodicReport:
    month, day = ENDS[quarter]
    if versions is None:
        versions = (
            ReportVersion(
                receipt_no=f"{year}{quarter:02d}0000000001",
                available_at=_filed(year, quarter),
                statements={"CFS": _statement(year, quarter)} if statements is None else statements,
            ),
        )
    return PeriodicReport(report=KINDS[quarter], period_end=date(year, month, day), versions=versions)


def _company(
    changes: dict[tuple[int, int], PeriodicReport] | None = None, industry_code: str | None = "26110"
) -> CompanyFinancials:
    reports = {key: _report(*key) for key in QUARTERS}
    reports.update(changes or {})
    return CompanyFinancials(industry_code=industry_code, reports=tuple(reports.values()))


def _fill(company: CompanyFinancials, day: date):  # type: ignore[no-untyped-def]
    return fundamental_columns(company, day=day, known_at=_at(day.year, day.month, day.day))


def _values(company: CompanyFinancials, day: date) -> dict[str, Decimal | None]:
    return {name.removeprefix("fundamental_"): value for name, value in _fill(company, day).values.items()}


class TestHandExample:
    """손으로 셈한 값: 4분기 빼기, TTM, 한 해 전, 앞 분기, 2015년의 전기 금액.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    def test_first_quarter_of_2017(self) -> None:
        assert _values(_company(), date(2017, 6, 1)) == {
            "e1_denominator": _d(1400), "e1_numerator": _d(9 - 5),
            "e2_denominator": _d(1400), "e2_numerator": _d(130 - 100),
            "g1_denominator": _d(1000), "g1_numerator": _d(1400),
            "p1_denominator": _d(1400), "p1_numerator": _d(20 + 30 + 40 + 50),
            "p2_denominator": _d(500), "p2_numerator": _d(9),
        }

    def test_fourth_quarter_uses_prior_amounts_of_2015(self) -> None:
        fill = _fill(_company(), date(2017, 4, 1))
        assert fill.quarter_end == date(2016, 12, 31)
        # 4분기 = 한 해 30 − 3분기 누적 18. 2015년 4분기 = 2016년 사업보고서의 전기 20 − 3분기 보고서의 전기 누적 12.
        assert fill.values["fundamental_e1_numerator"] == _d(12 - (20 - 12))
        assert fill.values["fundamental_p1_numerator"] == _d(10 + 20 + 30 + 40)
        assert fill.values["fundamental_g1_denominator"] == _d(900)
        assert "prior_amounts" in fill.notes

    def test_first_quarter_of_2016(self) -> None:
        values = _values(_company(), date(2016, 6, 1))
        assert values["e1_numerator"] == _d(5 - 3)
        assert values["e2_numerator"] == _d(100 - 90)
        assert values["p2_numerator"] == _d(5) and values["p2_denominator"] == _d(450)
        # 2015년 분기 보고서가 없어 TTM과 한 해 전의 자산은 빈값이다.
        assert values["p1_numerator"] is None and values["g1_denominator"] is None

    def test_before_any_report(self) -> None:
        fill = _fill(_company(), date(2016, 1, 5))
        assert set(fill.values.values()) == {None} and "no_report" in fill.notes
        assert len(fill.values) == 10


class TestFuture:
    """정한 시각 뒤에 쓸 수 있게 된 판과 보고서를 바꾸거나 더해도 값이 같다.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    @pytest.mark.parametrize("day", [date(2016, 6, 1), date(2016, 9, 1), date(2017, 4, 1), date(2017, 6, 1)])
    def test_later_versions_do_not_matter(self, day: date) -> None:
        base = _company()
        other = {
            name: FinancialAmount(current=7, cumulative=7, currency="KRW", **OK)
            for name in ("TOTAL_ASSETS", "TOTAL_EQUITY", "REVENUE", "OPERATING_INCOME", "NET_INCOME")
        }
        later = []
        for number, report in enumerate(base.reports):
            changed = FinancialStatement(fiscal_start=date(2000, 1, 1), amounts=other)
            amended = ReportVersion(
                receipt_no=f"9999000000000{number}", available_at=_at(2030, 1, 1),
                statements={"CFS": changed},
            )
            unknown = ReportVersion(receipt_no=f"9998000000000{number}", available_at=_at(2029, 1, 1), statements=None)
            later.append(
                PeriodicReport(
                    report=report.report, period_end=report.period_end,
                    versions=(*report.versions, unknown, amended),
                )
            )
        later.append(_report(2017, 2, versions=(ReportVersion(
            receipt_no="99990000000099", available_at=_at(2030, 1, 1), statements={"CFS": _statement(2016, 2)}
        ),)))
        future = CompanyFinancials(industry_code="26110", reports=tuple(later))
        assert _fill(base, day) == _fill(future, day)


class TestRules:
    """정정으로 모르는 분기, 200일, 연결·별도, 통화, 석 달이 아닌 분기, 누적의 견줌, 금융회사, 모양.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    def test_unknown_quarter_rolls_back(self) -> None:
        amended = _report(2017, 1, versions=(
            ReportVersion(receipt_no="20170516000001", available_at=_at(2017, 5, 16), statements=None),
            ReportVersion(
                receipt_no="20170610000001", available_at=_at(2017, 6, 10),
                statements={"CFS": _statement(2017, 1)},
            ),
        ))
        company = _company({(2017, 1): amended})
        fill = _fill(company, date(2017, 6, 1))
        assert fill.quarter_end == date(2016, 12, 31)
        assert "rolled_back:2017-03-31" in fill.notes
        assert fill.values["fundamental_p1_numerator"] == _d(100)
        assert _values(company, date(2017, 6, 15))["p1_numerator"] == _d(140)

    def test_unknown_third_quarter_empties_the_fourth(self) -> None:
        third = _report(2016, 3, versions=(
            ReportVersion(receipt_no="20161115000001", available_at=_at(2016, 11, 15), statements=None),
        ))
        values = _values(_company({(2016, 3): third}), date(2017, 4, 1))
        assert values["p1_numerator"] is None and values["e1_numerator"] is None
        assert values["p2_numerator"] is None
        assert values["g1_numerator"] == _d(1300)

    def test_report_without_rows_does_not_roll_back(self) -> None:
        fill = _fill(_company({(2017, 1): _report(2017, 1, {})}), date(2017, 6, 1))
        assert fill.quarter_end == date(2017, 3, 31) and set(fill.values.values()) == {None}

    def test_stale(self) -> None:
        fill = _fill(_company(), date(2017, 10, 18))
        assert set(fill.values.values()) == {None} and "stale" in fill.notes
        assert _values(_company(), date(2017, 10, 17))["g1_numerator"] == _d(1400)

    def test_basis(self) -> None:
        both = {"CFS": _statement(2017, 1), "OFS": _statement(2017, 1)}
        separate = {"OFS": _statement(2016, 1)}
        values = _values(
            _company({(2017, 1): _report(2017, 1, both), (2016, 1): _report(2016, 1, separate)}), date(2017, 6, 1)
        )
        assert values["e1_numerator"] == _d(4) and values["g1_denominator"] == _d(1000)
        values = _values(_company({(2016, 1): _report(2016, 1, separate)}), date(2017, 6, 1))
        assert values["e1_numerator"] is None and values["g1_numerator"] is None
        assert values["p2_numerator"] == _d(9)

    def test_currency(self) -> None:
        values = _values(
            _company({(2016, 1): _report(2016, 1, {"CFS": _statement(2016, 1, "USD")})}), date(2017, 6, 1)
        )
        assert values["e1_numerator"] is None and values["g1_numerator"] is None
        assert values["p1_numerator"] == _d(140)
        # 원화가 아니어도 같은 통화끼리면 셈한다.
        usd = {key: _report(*key, {"CFS": _statement(*key, "USD")}) for key in QUARTERS}
        assert _values(_company(usd), date(2017, 6, 1))["e1_numerator"] == _d(4)

    def test_not_three_months(self) -> None:
        long_quarter = _report(2017, 1, {"CFS": _statement(2017, 1, fiscal_start=date(2016, 12, 1))})
        values = _values(_company({(2017, 1): long_quarter}), date(2017, 6, 1))
        assert values["p1_numerator"] is None and values["e1_numerator"] is None
        assert values["g1_numerator"] == _d(1400)

    def test_short_first_quarter_counts_from_fiscal_start(self) -> None:
        # 2017-01-15에 세운 회사의 첫 1분기는 76일이다. 끝달로 셈한 석 달 기간의 첫날(1월 1일)로 세지 않는다.
        founded = _report(2017, 1, {"CFS": _statement(2017, 1, fiscal_start=date(2017, 1, 15))})
        values = _values(_company({(2017, 1): founded}), date(2017, 6, 1))
        assert values["p1_numerator"] is None and values["e1_numerator"] is None
        assert values["g1_numerator"] == _d(1400)

    def test_short_first_half_counts_from_fiscal_start(self) -> None:
        # 2016-06-01에 세운 회사의 첫 보고서가 반기면, 끝달로 셈한 4월 1일이 아니라 6월 1일부터 30일치다.
        founded = _report(2016, 2, {"CFS": _statement(2016, 2, fiscal_start=date(2016, 6, 1))})
        values = _values(_company({(2016, 2): founded}), date(2016, 9, 1))
        assert values["p2_numerator"] is None
        assert values["e1_numerator"] is None and values["e2_numerator"] is None
        assert _values(_company({(2016, 2): founded}), date(2017, 4, 1))["p1_numerator"] is None
        assert _values(_company(), date(2017, 4, 1))["p1_numerator"] == _d(100)

    def test_unknown_fiscal_start(self) -> None:
        # 회계연도의 첫날을 모르면 1분기와 4분기(한 해 − 3분기 누적)는 비고, 반기·3분기는 석 달 기간으로 셈한다.
        unknown = {key: _report(*key, {"CFS": _statement(*key, fiscal_start=None)}) for key in QUARTERS}
        assert _values(_company(unknown), date(2017, 6, 1))["p2_numerator"] is None
        assert _values(_company(unknown), date(2017, 4, 1))["p2_numerator"] is None
        assert _values(_company(unknown), date(2016, 12, 1))["p2_numerator"] == _d(7)

    def test_prior_amount_needs_its_own_period(self) -> None:
        # 전기의 글이 없거나 날 수가 맞지 않으면(전기의 `*_ok`가 거짓) 2015년의 예외로도 셈하지 않는다.
        assert _values(_company(), date(2016, 6, 1))["e1_numerator"] == _d(2)
        prior = {
            item: FinancialAmount(current=amount.current, cumulative=amount.cumulative, currency="KRW",
                                  current_ok=False, cumulative_ok=False)
            for item, amount in _prior(2016, 1, "KRW").items()
        }
        first = _report(2016, 1, {"CFS": _statement(2016, 1, prior=prior)})
        fill = _fill(_company({(2016, 1): first}), date(2016, 6, 1))
        assert fill.values["fundamental_e1_numerator"] is None and "prior_amounts" not in fill.notes
        assert fill.values["fundamental_g1_numerator"] is None

    def test_ok_flags_are_required(self) -> None:
        with pytest.raises(TypeError):
            FinancialAmount(current=1, currency="KRW")  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            FinancialAmount(current=1, currency="KRW", current_ok=1, cumulative_ok=True)  # type: ignore[arg-type]

    def test_cumulative_check_is_noted(self) -> None:
        amounts = _amounts(2016, 2, "KRW")
        amounts["NET_INCOME"] = FinancialAmount(current=6, cumulative=12, currency="KRW", **OK)
        half = _report(2016, 2, {"CFS": _statement(2016, 2, amounts=amounts)})
        fill = _fill(_company({(2016, 2): half}), date(2016, 9, 1))
        assert "quarter_check:2016-06-30:NET_INCOME" in fill.notes
        assert fill.values["fundamental_p2_numerator"] == _d(6)

    @pytest.mark.parametrize(
        ("code", "note"), [("64121", "financial"), ("66121", "financial"), (None, "unclassified")]
    )
    def test_financial_codes(self, code: str | None, note: str) -> None:
        fill = _fill(_company(industry_code=code), date(2017, 6, 1))
        assert set(fill.values.values()) == {None} and fill.notes == (note,)

    def test_holding_companies(self) -> None:
        assert _values(_company(industry_code="64992"), date(2017, 6, 1))["g1_numerator"] == _d(1400)
        empty = {key: _report(*key, {}) for key in QUARTERS}
        assert _fill(_company(empty, industry_code="64992"), date(2017, 6, 1)).notes == ("financial",)
        assert _fill(_company(industry_code="64992"), date(2016, 1, 5)).notes == ("unclassified",)

    def test_rejects_bad_shapes(self) -> None:
        with pytest.raises(ValueError):
            PeriodicReport(report="Q5", period_end=date(2016, 3, 31), versions=())
        with pytest.raises(ValueError):
            FinancialStatement(
                fiscal_start=date(2016, 1, 1), amounts={"CASH": FinancialAmount(current=1, currency="KRW", **OK)}
            )
        with pytest.raises(ValueError):
            ReportVersion(receipt_no="1", available_at=datetime(2016, 1, 1), statements=None)
        with pytest.raises(TypeError):
            FinancialAmount(current=1.5, currency="KRW", **OK)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            fundamental_columns(_company(), day=date(2016, 1, 1), known_at=datetime(2016, 1, 1))


def _mislabelled(listed: bool) -> CompanyFinancials:
    """2017년 1분기 보고서의 당기 글이 한 해 앞(2016.01.01~2016.03.31)으로 적히고 금액도 다른 회사."""
    wrong = {
        name: FinancialAmount(current=777, cumulative=777, currency="KRW", **OK)
        for name in ("TOTAL_ASSETS", "TOTAL_EQUITY", "REVENUE", "OPERATING_INCOME", "NET_INCOME")
    }
    statement = FinancialStatement(fiscal_start=date(2016, 1, 1), amounts=wrong)
    version = ReportVersion(
        receipt_no="20170516000001", available_at=_filed(2017, 1), statements={"CFS": statement}
    )
    bad = PeriodicReport(
        report="Q1", period_end=date(2016, 3, 31), versions=(version,),
        listed_month=(2017, 3) if listed else None,
    )
    reports = {key: _report(*key) for key in QUARTERS if key != (2017, 1)}
    if listed:
        reports = {
            key: PeriodicReport(
                report=report.report, period_end=report.period_end, versions=report.versions,
                listed_month=(report.period_end.year, report.period_end.month),
            )
            for key, report in reports.items()
        }
    return CompanyFinancials(industry_code="26110", reports=(*reports.values(), bad))


class TestPeriodLabel:
    """당기 글의 끝달이 보고서명과 다른 판은 모름, 같은 끝달의 보고서 둘은 그 끝달만 모름.

    @doc: knowledge/semantic/design/Features.md#129-저장한-재무에서-열-입력-셈하기
    """

    DAYS = (date(2016, 6, 1), date(2016, 9, 1), date(2016, 12, 1), date(2017, 4, 1), date(2017, 6, 1), date(2017, 9, 1))

    def test_wrong_year_in_period_text_gives_no_wrong_value(self) -> None:
        # 평가자의 흉내: 글이 틀린 2017년 1분기 판이 2016년 1분기의 자리를 차지하면 틀린 값이 나온다.
        company = _mislabelled(listed=True)
        truth = _company({(2017, 1): _report(2017, 1, versions=(
            ReportVersion(receipt_no="20170516000001", available_at=_filed(2017, 1), statements=None),
        ))})
        wrong = 0
        for day in self.DAYS:
            fill, expected = _fill(company, day), _fill(truth, day)
            wrong += sum(fill.values[name] != expected.values[name] for name in expected.values)
            assert fill.quarter_end == expected.quarter_end
            assert Decimal(777) not in fill.values.values()
        assert wrong == 0
        fill = _fill(company, date(2017, 6, 1))
        assert fill.quarter_end == date(2016, 12, 31)
        assert "period_mismatch:2016-03-31:2017-03" in fill.notes and "rolled_back:2017-03-31" in fill.notes
        # 글이 틀린 판이 접수되기 앞에는 적지 않는다.
        assert not any(note.startswith("period_mismatch") for note in _fill(company, date(2017, 4, 1)).notes)

    def test_listed_month_that_agrees_changes_nothing(self) -> None:
        listed = {
            key: PeriodicReport(
                report=report.report, period_end=report.period_end, versions=report.versions,
                listed_month=(report.period_end.year, report.period_end.month),
            )
            for key, report in ((key, _report(*key)) for key in QUARTERS)
        }
        for day in self.DAYS:
            assert _fill(_company(listed), day) == _fill(_company(), day)

    @pytest.mark.parametrize(
        ("key", "kind"), [((2016, 1), "HALF"), ((2016, 3), "HALF"), ((2016, 4), "ANNUAL"), ((2017, 1), "Q1")]
    )
    def test_two_reports_in_one_month_make_only_that_month_unknown(self, key: tuple[int, int], kind: str) -> None:
        # 겹친 것은 어느 쪽도 고르지 않는다: 그 끝달의 판을 모름으로 둔 것과 값이 같고, 받은 차례에 기대지 않는다.
        report = _report(*key)
        month = f"{report.period_end.year}-{report.period_end.month:02d}"
        other = PeriodicReport(
            report=kind, period_end=report.period_end,
            versions=(ReportVersion(
                receipt_no="99", available_at=_filed(*key),
                statements={"CFS": _statement(*key, amounts=_amounts(2017, 1, "KRW"))},
            ),),
        )
        company = _company({(0, 0): other})
        backward = CompanyFinancials(industry_code="26110", reports=company.reports[::-1])
        unknown = _company({key: _report(*key, versions=(
            ReportVersion(receipt_no="1", available_at=_filed(*key), statements=None),
        ))})
        for day in self.DAYS:
            fill, expected = _fill(company, day), _fill(unknown, day)
            assert _fill(backward, day) == fill
            assert (fill.values, fill.quarter_end) == (expected.values, expected.quarter_end)
            known = _at(day.year, day.month, day.day) >= _filed(*key)
            assert fill.notes == ((f"duplicate_reports:{month}",) if known else ()) + expected.notes

    def test_duplicate_leaves_other_quarters(self) -> None:
        # 2016년 1분기의 겹침은 2017년 1분기의 P2(q와 q−1만 씀)를 바꾸지 않고, q−4와 TTM에 드는 E1만 비운다.
        other = PeriodicReport(report="HALF", period_end=date(2016, 3, 31), versions=_report(2016, 1).versions)
        values = _values(_company({(0, 0): other}), date(2017, 6, 1))
        assert values["p2_numerator"] == _d(9) and values["p2_denominator"] == _d(500)
        assert values["p1_numerator"] == _d(140)
        assert values["e1_numerator"] is None and values["g1_denominator"] is None

    def test_mislabelled_period_without_listed_month(self) -> None:
        # 보고서명의 끝달을 주지 않으면 글이 틀린 판이 2016년 1분기와 겹치지만, 접수되기 앞의 날은 그대로다.
        company = _mislabelled(listed=False)
        for day in self.DAYS:
            fill = _fill(company, day)
            assert Decimal(777) not in fill.values.values()
            if day < date(2017, 5, 16):
                assert fill == _fill(_company(), day)
            else:
                assert "duplicate_reports:2016-03" in fill.notes

    @pytest.mark.parametrize("industry_code", ["26110", "64992"])
    def test_later_filed_duplicates_do_not_change_past_days(self, industry_code: str) -> None:
        base = _company(industry_code=industry_code)
        later = [
            PeriodicReport(report=report.report, period_end=report.period_end, versions=(
                ReportVersion(receipt_no="98", available_at=_at(2021, 5, 1), statements={"CFS": _statement(2017, 1)}),
            ))
            for report in base.reports
        ]
        # 판이 없는 보고서도 겹침이 아니다.
        empty = [PeriodicReport(report="HALF", period_end=report.period_end, versions=()) for report in base.reports]
        company = CompanyFinancials(industry_code=industry_code, reports=(*later, *empty, *base.reports))
        for day in self.DAYS:
            assert _fill(company, day) == _fill(base, day)

    def test_reports_with_different_listed_months_are_not_duplicates(self) -> None:
        # 보고서명의 끝달이 다르면 겹침이 아니고, 글이 틀린 쪽이 모름이 된다.
        listed = PeriodicReport(
            report="ANNUAL", period_end=date(2016, 12, 31), versions=_report(2016, 4).versions, listed_month=(2017, 12)
        )
        fill = _fill(_company({(0, 0): listed}), date(2017, 6, 1))
        assert fill.values == _fill(_company(), date(2017, 6, 1)).values

    def test_amended_versions_and_annual_are_not_duplicates(self) -> None:
        amended = _report(2017, 1, versions=(
            ReportVersion(receipt_no="20170516000001", available_at=_at(2017, 5, 16), statements=None),
            ReportVersion(
                receipt_no="20170610000001", available_at=_at(2017, 6, 10), statements={"CFS": _statement(2017, 1)}
            ),
        ))
        assert _values(_company({(2017, 1): amended}), date(2017, 6, 15))["p1_numerator"] == _d(140)
        # 같은 끝달의 사업보고서와 분기 보고서는 앞과 같이 사업보고서가 이긴다.
        quarterly = PeriodicReport(report="Q3", period_end=date(2016, 12, 31), versions=_report(2016, 3).versions)
        company = _company({(0, 0): quarterly})
        assert _fill(company, date(2017, 4, 1)).values == _fill(_company(), date(2017, 4, 1)).values

    def test_rejects_bad_listed_month(self) -> None:
        for bad in ((2017, 13), (2017,), ("2017", 3)):
            with pytest.raises(ValueError):
                PeriodicReport(report="Q1", period_end=date(2017, 3, 31), versions=(), listed_month=bad)  # type: ignore[arg-type]
