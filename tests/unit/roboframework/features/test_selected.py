"""고른 부품으로 계산한 종목군과 통계량 테스트.

@doc: knowledge/semantic/design/Features.md#82-종목군
"""

import math
import random
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import (
    DailySeries,
    PartChoice,
    compute_features,
    compute_selected_features,
)
from roboframework.features.future import compute_future_returns
from roboframework.market import Instrument

type Series = dict[Instrument, DailySeries]

UNIVERSE = PartChoice("top_trading_value", {"days": 60, "size": 200})
FEATURES = (
    PartChoice("momentum", {"days": 126, "skip_days": 21}),
    PartChoice("momentum", {"days": 21, "skip_days": 0}),
    PartChoice("volatility", {"days": 60}),
    PartChoice("trading_value", {"days": 60}),
    PartChoice("universe_return", {"days": 126}),
)


@pytest.fixture
def market(
    make_stock: Callable[[int], Instrument], make_series: Callable[..., DailySeries]
) -> Series:
    """분할, 거래정지, 늦은 상장, 상장폐지가 섞인 종목 230개.

    @doc: knowledge/semantic/design/Features.md#7-테스트
    """
    rng = random.Random(3)
    series = {}
    for number in range(230):
        first = rng.choice((0, 0, 0, 0, 30, 60))
        length = rng.choice((200, 200, 200, 190)) - first
        closes: list[int | None] = []
        price = 1_000_000.0
        halted = rng.randrange(length) if number % 5 == 0 else length
        for offset in range(length):
            price *= 1 + rng.gauss(0, 0.02)
            stopped = halted <= offset < halted + rng.randrange(1, 30)
            closes.append(None if stopped else round(price))
        factors = {first + length // 2: Fraction(2)} if number % 7 == 0 else None
        series[make_stock(number)] = make_series(
            closes, volume=rng.randrange(1_000, 9_000), factors=factors, first=first
        )
    return series


class TestComputeSelectedFeatures:
    """compute_selected_features: 고른 부품의 계산.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """

    def test_matches_fixed_features(self, trading_days: list[date], market: Series) -> None:
        days = trading_days[120:200:4]
        rates = {day: Decimal("3.5") for day in days}
        old = compute_features(trading_days, market, days, rates=rates)
        new = compute_selected_features(
            trading_days,
            market,
            days,
            universe=UNIVERSE,
            features=FEATURES,
            horizon_days=20,
            rates=rates,
        )
        # 종목군이 빈 날, 모자란 날, 200개에서 잘린 날이 모두 있어야 견주는 뜻이 있다.
        assert {0, 200} <= {len(rows) for rows in new.values()}
        for day in days:
            assert list(new[day]) == list(old[day])
            for stock, row in old[day].items():
                assert set(new[day][stock]) == set(row)
                for name, value in row.items():
                    assert math.isclose(new[day][stock][name], value, rel_tol=1e-9, abs_tol=1e-12)

    def test_last_window_gives_identical_values(
        self, trading_days: list[date], market: Series
    ) -> None:
        day = trading_days[170]
        options = {"universe": UNIVERSE, "features": FEATURES, "horizon_days": 20}
        whole = compute_selected_features(trading_days, market, [day], **options)
        window = trading_days[170 - 146 : 171]
        cut = {
            stock: DailySeries(
                days=[item.days[i] for i in keep],
                closes=[_decimal(item.closes[i]) for i in keep],
                volumes=[_decimal(item.volumes[i]) for i in keep],
                share_factors=[item.share_factors[i] for i in keep],
            )
            for stock, item in market.items()
            for keep in [[i for i, d in enumerate(item.days) if window[0] <= d <= window[-1]]]
        }
        assert compute_selected_features(window, cut, [day], **options) == whole

    def test_stock_without_universe_feature_is_left_out(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        series = {
            make_stock(1): make_series([100] * 100),
            make_stock(2): make_series([100] * 50, first=50),
        }
        rows = compute_selected_features(
            trading_days,
            series,
            [trading_days[99]],
            universe=PartChoice("top_trading_value", {"days": 5, "size": 10}),
            features=(
                PartChoice("trading_value", {"days": 5}),
                PartChoice("universe_return", {"days": 60}),
            ),
            horizon_days=5,
        )
        assert list(rows[trading_days[99]]) == [make_stock(1)]

    def test_held_stocks_extend_the_top_cap_for_the_requested_day(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        first, second, third, fourth, suspended, short_history = map(make_stock, range(6))
        day = trading_days[9]
        series = {
            fourth: make_series([100] * 10, volume=1000),
            third: make_series([100] * 10, volume=2000),
            second: make_series([100] * 10, volume=3000),
            first: make_series([100] * 10, volume=4000),
            suspended: make_series([100] * 9 + [None], volume=500),
            short_history: make_series([100], volume=500, first=9),
        }
        args = (trading_days, series, (trading_days[8], day))
        options = {
            "universe": PartChoice("top_trading_value", {"days": 5, "size": 2}),
            "features": (PartChoice("momentum", {"days": 5, "skip_days": 0}),),
            "horizon_days": 5,
        }
        default = compute_selected_features(*args, **options)
        expanded = compute_selected_features(
            *args,
            **options,
            held_by_day={day: (fourth, second, third, fourth, suspended, short_history, make_stock(99))},
        )
        assert expanded[trading_days[8]] == default[trading_days[8]]
        assert list(default[day]) == [first, second]
        assert list(expanded[day]) == [first, second, third, fourth]

    def test_risk_free_return_follows_horizon(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        day = trading_days[50]
        options = {
            "universe": PartChoice("top_trading_value", {"days": 5, "size": 10}),
            "features": (PartChoice("trading_value", {"days": 5}),),
            "horizon_days": 5,
        }
        series = {make_stock(1): make_series([100] * 60)}
        rows = compute_selected_features(
            trading_days, series, [day], rates={day: Decimal(365)}, **options
        )
        assert rows[day][make_stock(1)]["risk_free_return_5d"] == pytest.approx(0.07)
        # 하루는 달력으로 1.4일이다. 정수로 내리면 0.01이 된다.
        rows = compute_selected_features(
            trading_days, series, [day], rates={day: Decimal(365)}, **options | {"horizon_days": 1}
        )
        assert rows[day][make_stock(1)]["risk_free_return_1d"] == pytest.approx(0.014)
        with pytest.raises(ValueError, match="risk-free"):
            compute_selected_features(trading_days, series, [day], rates={}, **options)


class TestHorizon:
    """compute_future_returns: 예측 기간.

    @doc: knowledge/semantic/design/Features.md#85-필요한-변경
    """

    def test_uses_horizon(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        stock, day = make_stock(1), trading_days[10]
        series = {stock: make_series(list(range(100, 300)))}
        returns = compute_future_returns(trading_days, series, {day: [stock]}, horizon_days=5)
        assert returns[day][stock] == pytest.approx(115 / 110 - 1)
        with pytest.raises(ValueError, match="fewer than 5"):
            compute_future_returns(
                trading_days, series, {trading_days[195]: [stock]}, horizon_days=5
            )
        with pytest.raises(ValueError, match="horizon_days"):
            compute_future_returns(trading_days, series, {}, horizon_days=0)


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(int(value))
