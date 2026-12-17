"""여러 날의 흐름을 담는 값과 흐름 통계량 테스트.

@doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
"""

from collections.abc import Callable
from datetime import date
from fractions import Fraction

import pytest

from roboframework.features import (
    DailySeries,
    FloatSequence,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockHistory,
    compute_selected_features,
    find_part,
)
from roboframework.features.history import StockTrack
from roboframework.features.series import AlignedSeries, Calendar
from roboframework.market import Instrument

type Compute = Callable[[str, DailySeries, int], list[float] | None]


class TestFloatSequence:
    """FloatSequence: 바꿀 수 없는 단정밀도 묶음.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    def test_reads_like_a_tuple(self) -> None:
        values = FloatSequence([0.5, 1, -2.25])
        assert list(values) == [0.5, 1.0, -2.25]
        assert (len(values), values[-1], values[:2]) == (3, -2.25, (0.5, 1.0))
        assert values == FloatSequence((0.5, 1.0, -2.25))
        assert hash(values) == hash(FloatSequence((0.5, 1.0, -2.25)))
        assert values != FloatSequence([0.5, 1.0])
        assert len(values.to_bytes()) == 12
        with pytest.raises(TypeError):
            values[0] = 1.0  # type: ignore[index]

    @pytest.mark.parametrize("values", [[], [1.0, float("nan")], [float("inf")], [1e300]])
    def test_rejects_values_that_cannot_be_used(self, values: list[float]) -> None:
        with pytest.raises((ValueError, OverflowError)):
            FloatSequence(values)


class TestPaths:
    """price_path, trading_value_path: 기간의 최저와 최고에 맞춘 흐름.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    @pytest.fixture
    def compute(self, trading_days: list[date]) -> Compute:
        """마지막 날의 흐름을 계산하는 함수.

        @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
        """

        def run(name: str, series: DailySeries, days: int) -> list[float] | None:
            part = find_part(PartKind.FEATURE, name)
            assert isinstance(part, SequenceFeature)
            params = part.normalize({"days": days})
            count = len(series.days)
            track = StockTrack(AlignedSeries(Calendar(trading_days[:count]), series))
            values = part.compute(StockHistory(track, count - 1, part.window(params)), params)
            return None if values is None else list(values)

        return run

    def test_price(self, compute: Compute, make_series: Callable[..., DailySeries]) -> None:
        assert compute("price_path", make_series([900, 100, 300, 200]), 3) == [0, 1, 0.5]
        # 거래가 없던 날은 앞 가격이고, 첫날이면 기간 앞에서 찾는다.
        values = compute("price_path", make_series([200, None, 100, 300]), 3)
        assert values == pytest.approx([0.5, 0, 1])
        assert compute("price_path", make_series([100, None, None, 300]), 3) is None
        assert compute("price_path", make_series([None, None, 100, 300]), 3) is None
        assert compute("price_path", make_series([100, 100, 100]), 3) == [0.5] * 3
        # 2대 1로 나뉘어 100원이 된 날은 값이 그대로다.
        split = make_series([100, 200, 100, 150], factors={2: Fraction(2)})
        assert compute("price_path", split, 4) == pytest.approx([0, 0.5, 0.5, 1])

    def test_trading_value(self, compute: Compute, make_series: Callable[..., DailySeries]) -> None:
        series = make_series([900, 100, None, 200])
        assert compute("trading_value_path", series, 3) == [0.5, 0, 1]
        assert compute("trading_value_path", make_series([100, None, None, 200]), 3) is None

    def test_universe_rows_hold_sequences(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        series = {
            make_stock(1): make_series([100, 300, 200]),
            make_stock(2): make_series([None, None, 900]),
            make_stock(3): make_series([100, 200, 400]),
        }
        rows = compute_selected_features(
            trading_days[:3],
            series,
            [trading_days[2]],
            universe=PartChoice("top_trading_value", {"days": 1, "size": 2}),
            features=[
                PartChoice("price_path", {"days": 3}),
                PartChoice("trading_value", {"days": 1}),
            ],
            horizon_days=1,
        )[trading_days[2]]
        # 거래대금이 가장 큰 2번은 흐름을 만들 수 없어 빠진다.
        assert rows == {
            make_stock(3): {
                "price_path_3d": FloatSequence([0, 1 / 3, 1]),
                "trading_value_1d": 400_000.0,
            },
            make_stock(1): {
                "price_path_3d": FloatSequence([0, 1, 0.5]),
                "trading_value_1d": 200_000.0,
            },
        }
