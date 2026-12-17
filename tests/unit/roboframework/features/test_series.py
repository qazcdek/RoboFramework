"""일별 자료의 검사와 변환 테스트.

@doc: knowledge/semantic/design/Features.md#3-입력과-가격
"""

from dataclasses import FrozenInstanceError
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from roboframework.features import DailySeries


def _fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "days": [date(2024, 1, 2), date(2024, 1, 3)],
        "closes": [Decimal(100), None],
        "volumes": [Decimal(10), None],
        "share_factors": [Fraction(1), Fraction(5)],
    }
    return fields | overrides


class TestDailySeries:
    """DailySeries: 값을 검사하고 float로 바꿔 담는다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    def test_copies_and_converts_to_float(self) -> None:
        fields = _fields()
        series = DailySeries(**fields)
        fields["days"].clear()
        assert series.days == (date(2024, 1, 2), date(2024, 1, 3))
        assert series.closes == (100.0, None)
        assert isinstance(series.closes[0], float)
        assert series.volumes == (10.0, None)
        with pytest.raises(FrozenInstanceError):
            series.closes = ()  # type: ignore[misc]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"closes": [100.0, None]},
            {"volumes": [10, None]},
            {"share_factors": [Fraction(1), 5]},
            {"days": [datetime(2024, 1, 2), date(2024, 1, 3)]},
        ],
    )
    def test_rejects_wrong_types(self, overrides: dict[str, Any]) -> None:
        with pytest.raises(TypeError):
            DailySeries(**_fields(**overrides))

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"closes": [Decimal(100)]}, "same length"),
            ({"days": [date(2024, 1, 3), date(2024, 1, 3)]}, "increasing"),
            ({"volumes": [Decimal(10), Decimal(10)]}, "both"),
            ({"closes": [Decimal(0), None]}, "positive"),
            ({"volumes": [Decimal(0), None]}, "positive"),
            ({"closes": [Decimal("NaN"), None]}, "finite"),
            ({"share_factors": [Fraction(1), Fraction(0)]}, "positive"),
        ],
    )
    def test_rejects_wrong_values(self, overrides: dict[str, Any], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            DailySeries(**_fields(**overrides))


class TestFullBars:
    """DailySeries: 시가·고가·저가는 모두 주거나 모두 주지 않는다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    def test_optional_prices(self) -> None:
        plain = DailySeries(**_fields())
        assert plain.opens is plain.highs is plain.lows is None
        full = DailySeries(
            **_fields(
                opens=[Decimal(99), None], highs=[Decimal(101), None], lows=[Decimal(98), None]
            )
        )
        assert (full.opens, full.highs, full.lows) == ((99.0, None), (101.0, None), (98.0, None))

    @pytest.mark.parametrize(
        ("prices", "message"),
        [
            ({"opens": [Decimal(99), None]}, "all given or all None"),
            (
                {"opens": [Decimal(99)], "highs": [Decimal(101)], "lows": [Decimal(98)]},
                "same length",
            ),
            (
                {
                    "opens": [Decimal(99), Decimal(99)],
                    "highs": [Decimal(101), None],
                    "lows": [Decimal(98), None],
                },
                "2024-01-03",
            ),
            (
                {"opens": [Decimal(99), None], "highs": [None, None], "lows": [Decimal(98), None]},
                "2024-01-02",
            ),
            (
                {
                    "opens": [Decimal(99), None],
                    "highs": [Decimal("99.5"), None],
                    "lows": [Decimal(98), None],
                },
                "between low and high",
            ),
            (
                {
                    "opens": [Decimal(99), None],
                    "highs": [Decimal(101), None],
                    "lows": [Decimal("99.5"), None],
                },
                "between low and high",
            ),
        ],
    )
    def test_rejects_wrong_prices(self, prices: dict[str, Any], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            DailySeries(**_fields(**prices))
