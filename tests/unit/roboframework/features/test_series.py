"""일별 자료의 검사와 변환 테스트.

@doc: knowledge/semantic/design/Features.md#3-입력과-가격
"""

from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta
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


class TestFromWindow:
    """DailySeries._from_window: QuoteColumns.window의 한 열로 같은 객체를 만든다.

    @doc: knowledge/semantic/design/Features.md#31-dailyseries
    """

    DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(8)]

    def _columns(self):  # type: ignore[no-untyped-def]
        from roboframework._native_fallback import QuoteColumns

        columns = QuoteColumns(len(self.DAYS))
        first, second = columns.add_column(), columns.add_column()
        for position, (close, volume) in enumerate(
            [(100.5, 10.0), (101.0, 12.0), (0, 0), (99.25, 7.0), (98.0, 3.0), (97.5, 1.0),
             (0, 0), (96.0, 5.0)]
        ):
            if close:
                columns.put(first, position, close, volume)
                columns.put_bars(first, position, close, close + 1, close - 1)
        # 거래가 없던 날의 배율 표시도 행이 된다.
        columns.mark_factor(first, 2)
        columns.put(second, 5, 50.0, 2.0)
        columns.put_bars(second, 5, 50.0, 51.0, 49.0)
        return columns

    @pytest.mark.parametrize("full_bars", [False, True])
    def test_same_as_constructor(self, full_bars: bool) -> None:
        columns = self._columns()
        factors = {2: Fraction(2)}
        for window in columns.window(1, 8, full_bars=full_bars):
            index, rows, closes, volumes, opens, highs, lows = window
            made = DailySeries._from_window(
                window,
                trading_days=self.DAYS,
                share_factors=factors if index == 0 else None,
            )

            def decimals(values):  # type: ignore[no-untyped-def]
                return None if values is None else [
                    None if value is None else Decimal(repr(value)) for value in values
                ]

            expected = DailySeries(
                days=[self.DAYS[row] for row in rows],
                closes=decimals(closes),
                volumes=decimals(volumes),
                share_factors=[
                    factors.get(row, Fraction(1)) if index == 0 else Fraction(1) for row in rows
                ],
                opens=decimals(opens),
                highs=decimals(highs),
                lows=decimals(lows),
            )
            assert made == expected
            assert type(made) is DailySeries

    def test_first_column_rows(self) -> None:
        window = self._columns().window(0, 8)[0]
        made = DailySeries._from_window(window, trading_days=self.DAYS)
        assert made.days == tuple(self.DAYS[row] for row in (0, 1, 2, 3, 4, 5, 7))
        assert made.closes[2] is None and made.volumes[2] is None
        assert made.opens is None
        assert set(made.share_factors) == {Fraction(1)}

    def test_rejects_bad_share_factor(self) -> None:
        window = self._columns().window(0, 8)[0]
        with pytest.raises(TypeError):
            DailySeries._from_window(window, trading_days=self.DAYS, share_factors={2: 2})
        with pytest.raises(ValueError):
            DailySeries._from_window(
                window, trading_days=self.DAYS, share_factors={2: Fraction(-1)}
            )
