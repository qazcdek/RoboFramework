"""시세 밖의 입력(Features.md 11.1)을 식에서 쓰는 테스트: 허락 목록, 단위, 분할, 빈값, 열이 없을 때.

@doc: knowledge/semantic/design/Features.md#111-식에-들어가는-새-입력
"""

import math
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import DailySeries, DataKind, FormulaError, StockHistory, find_part, parse_formula
from roboframework.features.formula_text import EXTERNAL_INPUTS
from roboframework.features.history import StockTrack
from roboframework.features.parts import PartKind
from roboframework.features.series import AlignedSeries, Calendar

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(160)]
SPLIT = 40


def _series(count: int = 160, *, split: int | None = SPLIT, first: int = 0, **external: list) -> DailySeries:
    """거래량 1,000주와, 날마다 늘어나는 대차 잔고. 분할한 날부터 둘 다 그날의 주식 수로 두 배다."""
    scale = [2 if split is not None and day >= split else 1 for day in range(count)]
    columns = {
        "lending_balance": [Decimal(5_000 + 10 * day) * scale[day] for day in range(count)],
        "credit_ratio": [Decimal("0.0125")] * count,
        **external,
    }
    return DailySeries(
        days=DAYS[first:count],
        closes=[Decimal(10_000 // scale[day]) for day in range(first, count)],
        volumes=[Decimal(1_000 * scale[day]) for day in range(first, count)],
        share_factors=[Fraction(2) if day == split else Fraction(1) for day in range(first, count)],
        external={name: values[first:count] for name, values in columns.items()},
    )


def _value(text: str, series: DailySeries, position: int | None = None) -> float | None:
    count = len(series.days)
    track = StockTrack(AlignedSeries(Calendar(series.days), series))
    formula = parse_formula(text)
    last = count - 1 if position is None else position
    return StockHistory(track, last, formula.window).evaluate(formula)


class TestExternalInputs:
    """허락 목록, 단위 검사, 열 이름과 창, 쓰지 않는 식은 지금과 같음.

    @doc: knowledge/semantic/design/Features.md#111-식에-들어가는-새-입력
    """

    def test_allowed_list(self) -> None:
        assert set(EXTERNAL_INPUTS) == {
            "foreign_net",
            "individual_net",
            "institution_net",
            "pension_net",
            "short_volume",
            "credit_balance",
            "credit_ratio",
            "lending_balance",
        }
        with pytest.raises(FormulaError):
            parse_formula("sum(securities_net,20)/sum(volume,20)")
        with pytest.raises(FormulaError):
            parse_formula("foreign_value/volume")

    def test_units(self) -> None:
        # 수량은 거래량과 같은 단위라 거래량으로 나누어야 한다.
        with pytest.raises(FormulaError):
            parse_formula("sum(foreign_net,20)")
        with pytest.raises(FormulaError):
            parse_formula("lending_balance + returns")
        with pytest.raises(FormulaError):
            parse_formula("credit_ratio * volume")
        assert parse_formula("credit_ratio").window == 1
        assert parse_formula("lending_balance/mean(delay(volume,3),60)").window == 83
        assert parse_formula("rank(lending_balance)").external_inputs == ("lending_balance",)

    def test_names_and_windows(self) -> None:
        formula = parse_formula("correlation(individual_net/delay(volume,1), delay(returns,1), 20)")
        assert formula.window == 62
        assert formula.external_inputs == ("individual_net",)
        assert not formula.uses_full_bars
        assert parse_formula("-ts_max(returns, 20)").external_inputs == ()

    def test_part_declares_data(self) -> None:
        part = find_part(PartKind.FEATURE, "formula")
        old = {"text": "-ts_max(returns, 20)"}
        assert part.data_for(old) == part.data == frozenset({DataKind.DAILY_BARS})
        assert part.external_inputs(old) == ()
        mixed = {"text": parse_formula("foreign_net/volume + credit_ratio").text}
        assert part.data_for(mixed) == {DataKind.DAILY_BARS, DataKind.INVESTOR_FLOWS, DataKind.CREDIT}
        assert part.external_inputs(mixed) == ("credit_ratio", "foreign_net")
        path = find_part(PartKind.FEATURE, "formula_path")
        assert path.external_inputs({"text": "lending_balance/volume", "days": 5}) == ("lending_balance",)

    def test_series_without_external_is_unchanged(self) -> None:
        plain = DailySeries(
            days=DAYS[:2], closes=[Decimal(1), None], volumes=[Decimal(1), None], share_factors=[Fraction(1)] * 2
        )
        assert plain.external == ()
        assert "external" not in repr(plain)
        given = plain.with_external({"foreign_net": [Decimal(-3), None]})
        assert given.external == (("foreign_net", (-3.0, None)),)
        assert given != plain and given.closes == plain.closes
        with pytest.raises(ValueError):
            plain.with_external({"foreign_value": [Decimal(1), None]})
        with pytest.raises(ValueError):
            plain.with_external({"foreign_net": [Decimal(1)]})
        with pytest.raises(TypeError):
            plain.with_external({"foreign_net": [1.0, None]})


class TestExternalValues:
    """계산기: volume과 똑같이 한 번 나눔, 창보다 앞선 분할, count를 바꿔도 같음, 빈값, 열이 없을 때.

    @doc: knowledge/semantic/design/Features.md#118-dailyseries의-새-열
    """

    def test_split_does_not_jump(self) -> None:
        series = _series()
        text = "lending_balance/delay(volume,3)"
        values = [_value(text, series, position) for position in range(SPLIT - 5, SPLIT + 5)]
        # 3일 앞 거래량 1,000주(분할 앞) 대비 잔고: 분할한 날에도 이어진다(두 번 나뉘지 않는다).
        expected = [(5_000 + 10 * day) / 1_000 for day in range(SPLIT - 5, SPLIT + 5)]
        assert values == pytest.approx(expected)

    def test_split_before_the_window_and_count(self) -> None:
        text = "lending_balance/mean(delay(volume,3),60)"
        full = _value(text, _series())
        # 분할이 창보다 앞이고 자료가 분할 뒤에 시작해도, 자료를 얼마나 주었는지에 따라 값이 같다.
        for first in (SPLIT + 1, 60, 160 - 83):
            assert _value(text, _series(first=first)) == pytest.approx(full)
        assert full == pytest.approx((5_000 + 10 * 159) / 1_000)

    def test_ratio_is_not_divided(self) -> None:
        assert _value("credit_ratio", _series()) == 0.0125
        assert _value("credit_ratio", _series(), SPLIT - 1) == 0.0125

    def test_blank_is_not_zero(self) -> None:
        nets = [Decimal(100)] * 160
        blank = [None] * 160
        assert _value("sum(foreign_net,20)/sum(volume,20)", _series(split=None, foreign_net=blank)) is None
        some = [None if day % 2 else value for day, value in enumerate(nets)]
        # 20일 가운데 10일만 있으면 3분의 2에 모자라 빈값이다.
        assert _value("sum(foreign_net,20)/sum(volume,20)", _series(split=None, foreign_net=some)) is None
        mostly = [None if day % 5 == 0 else value for day, value in enumerate(nets)]
        value = _value("sum(foreign_net,20)/sum(volume,20)", _series(split=None, foreign_net=mostly))
        assert value is not None and math.isclose(value, 16 * 100 / (20 * 1_000))
        zero = _value("foreign_net/volume", _series(split=None, foreign_net=[Decimal(0)] * 160))
        assert zero == 0.0
        assert _value("foreign_net/volume", _series(split=None, foreign_net=[Decimal(-500)] * 160)) == -0.5

    def test_missing_column_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="foreign_net"):
            _value("foreign_net/volume", _series())
