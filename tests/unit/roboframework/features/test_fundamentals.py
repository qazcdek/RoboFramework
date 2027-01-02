"""분기 재무 통계량의 부품 fundamental(Features.md 12.8): 막음, 받는 입력, 부품 쪽의 앞날 막기와 빈값.

@doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
"""

from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

import roboframework.features.fundamental_inputs as inputs
from roboframework.features import DailySeries, DataKind, FormulaError, StockHistory, find_part, parse_formula
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS, FUNDAMENTAL_STATISTICS
from roboframework.features.history import StockTrack
from roboframework.features.parts import PartKind
from roboframework.features.series import AlignedSeries, Calendar

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(6)]
PART = find_part(PartKind.FEATURE, "fundamental")


def _series(columns: dict[str, list[Decimal | None]]) -> DailySeries:
    count = len(DAYS)
    return DailySeries(
        days=DAYS,
        closes=[Decimal(10_000)] * count,
        volumes=[Decimal(1_000)] * count,
        share_factors=[Fraction(2) if day == 3 else Fraction(1) for day in range(count)],
        external=columns,
    )


def _value(name: str, columns: dict[str, list[Decimal | None]], position: int) -> float | None:
    series = _series(columns)
    track = StockTrack(AlignedSeries(Calendar(series.days), series))
    return PART.compute(StockHistory(track, position, 1), {"name": name})  # type: ignore[attr-defined]


def _pair(name: str, numerators: list[int | None], denominators: list[int | None]) -> dict[str, list[Decimal | None]]:
    numerator, denominator, _ = FUNDAMENTAL_STATISTICS[name]
    return {
        numerator: [None if value is None else Decimal(value) for value in numerators],
        denominator: [None if value is None else Decimal(value) for value in denominators],
    }


class TestBlocked:
    """자료가 채워지기 전에는 설정값 검사에서 거절한다.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """

    def test_rejected_with_reason(self) -> None:
        for name in FUNDAMENTAL_STATISTICS:
            with pytest.raises(ValueError, match="blocked until the data is filled"):
                PART.normalize({"name": name})

    def test_unblocked_checks_names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(inputs, "FUNDAMENTALS_BLOCKED", None)
        assert dict(PART.normalize({"name": "p1"})) == {"name": "p1"}
        with pytest.raises(ValueError):
            PART.normalize({"name": "q1"})


class TestInputs:
    """받는 입력의 이름, 열과 창, 식의 입력이 아님.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """

    def test_names(self) -> None:
        assert sorted(FUNDAMENTAL_STATISTICS) == ["e1", "e2", "g1", "p1", "p2"]
        assert len(FUNDAMENTAL_INPUTS) == 10
        params = {"name": "g1"}
        assert PART.column(params) == "fundamental_g1"  # type: ignore[attr-defined]
        assert PART.window(params) == 1  # type: ignore[attr-defined]
        assert PART.external_inputs(params) == (  # type: ignore[attr-defined]
            "fundamental_g1_denominator",
            "fundamental_g1_numerator",
        )
        assert PART.data_for(params) == {DataKind.DAILY_BARS, DataKind.QUARTERLY_FINANCIALS}  # type: ignore[attr-defined]

    def test_series_accepts_only_known_names(self) -> None:
        _series(_pair("p1", [1] * 6, [2] * 6))
        with pytest.raises(ValueError, match="unknown external input"):
            _series({"fundamental_p3_numerator": [Decimal(1)] * 6})

    def test_not_a_formula_input(self) -> None:
        with pytest.raises(FormulaError):
            parse_formula("fundamental_p1_numerator/fundamental_p1_denominator")


class TestCompute:
    """부품의 몫: 그날 값만 읽음, 빈값과 0 이하의 분모, 열이 없으면 오류.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """

    def test_ratios(self) -> None:
        assert _value("p1", _pair("p1", [10, 20, 30, 40, 50, 60], [100] * 6), 2) == pytest.approx(0.3)
        assert _value("e1", _pair("e1", [-5] * 6, [200] * 6), 5) == pytest.approx(-0.025)
        # G1은 자산총계의 비에서 1을 뺀다. 분할과 상관없이 배율로 나누지 않는다.
        assert _value("g1", _pair("g1", [120] * 6, [100] * 6), 4) == pytest.approx(0.2)

    def test_reads_only_that_day(self) -> None:
        base = _pair("p2", [1, 2, 3, 4, 5, 6], [10] * 6)
        changed = _pair("p2", [9, 9, 3, 7, 8, None], [1, 1, 10, -1, 0, 5])
        assert _value("p2", base, 2) == _value("p2", changed, 2) == pytest.approx(0.3)
        # 빈 날을 앞 값으로 채우지 않는다.
        assert _value("p2", _pair("p2", [1, None, 3, 4, 5, 6], [10] * 6), 1) is None

    @pytest.mark.parametrize(
        ("name", "numerator", "denominator"),
        [("p1", None, 100), ("p1", 5, None), ("p2", 5, 0), ("p2", 5, -10), ("g1", 0, 100), ("g1", -1, 100)],
    )
    def test_blank_not_zero(self, name: str, numerator: int | None, denominator: int | None) -> None:
        assert _value(name, _pair(name, [numerator] * 6, [denominator] * 6), 3) is None

    def test_missing_column_is_an_error(self) -> None:
        numerator, _, _ = FUNDAMENTAL_STATISTICS["e2"]
        with pytest.raises(ValueError, match="has no column"):
            _value("e2", {numerator: [Decimal(1)] * 6}, 3)
