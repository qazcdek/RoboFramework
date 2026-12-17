"""종목군과 통계량 테스트.

@doc: knowledge/semantic/design/Features.md#4-종목군과-통계량
"""

import math
import random
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import (
    FEATURE_NAMES,
    FEATURE_WINDOW,
    RISK_FREE_FEATURE,
    UNIVERSE_RETURN_FEATURE,
    DailySeries,
    compute_features,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import Observation

MakeStock = Callable[[int], Instrument]
MakeSeries = Callable[..., DailySeries]


def _random_closes(seed: int, count: int = 200) -> list[int | None]:
    generator = random.Random(seed)
    price = 10_000.0
    closes: list[int | None] = []
    for _ in range(count):
        price *= 1 + generator.gauss(0, 0.02)
        closes.append(None if generator.random() < 0.05 else max(round(price), 1))
    return closes


class TestFeatureValues:
    """compute_features: 통계량의 식.

    @doc: knowledge/semantic/design/Features.md#42-통계량
    """

    def test_names_and_window(self) -> None:
        assert FEATURE_NAMES == (
            "return_126d_skip_21d",
            "return_21d",
            "volatility_60d",
            "trading_value_60d",
        )
        assert FEATURE_WINDOW == 147

    def test_matches_hand_calculation(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        # 150일의 126거래일 전은 24일(가격 100), 21거래일 전은 129일(가격 150)이다.
        # 60일 창(91~150일)에서 움직인 날은 100일(+50%)과 140일(+20%) 둘뿐이다.
        closes = [100] * 100 + [150] * 40 + [180] * 60
        result = compute_features(
            trading_days, {make_stock(1): make_series(closes)}, [trading_days[150]]
        )
        row = result[trading_days[150]][make_stock(1)]
        assert tuple(row) == (*FEATURE_NAMES, UNIVERSE_RETURN_FEATURE)
        assert row["return_126d_skip_21d"] == pytest.approx(0.5)
        assert row["return_21d"] == pytest.approx(0.2)
        # 제곱합 0.25 + 0.04 = 0.29, 합 0.7이므로 분산은 (0.29 - 0.49 / 60) / 59다.
        assert row["volatility_60d"] == pytest.approx(math.sqrt((0.29 - 0.49 / 60) / 59))
        # 91~99일 9일은 100원, 100~139일 40일은 150원, 140~150일 11일은 180원, 거래량 1,000주.
        assert row["trading_value_60d"] == pytest.approx((900 + 6000 + 1980) * 1000 / 60)

    @pytest.mark.parametrize("split_day", [60, 129, 140, 150])
    def test_split_does_not_break_returns(
        self,
        trading_days: list[date],
        make_stock: MakeStock,
        make_series: MakeSeries,
        split_day: int,
    ) -> None:
        day = trading_days[150]
        closes = [1000 + 5 * offset for offset in range(200)]
        # 분할 앞 사흘은 거래가 멈춘다. 배율 5의 분할 뒤 가격은 5분의 1이다.
        halted = [
            None if split_day - 3 <= offset < split_day else close
            for offset, close in enumerate(closes)
        ]
        split = [
            close // 5 if close is not None and offset >= split_day else close
            for offset, close in enumerate(halted)
        ]
        plain = compute_features(trading_days, {make_stock(1): make_series(halted)}, [day])
        factored = compute_features(
            trading_days,
            {make_stock(1): make_series(split, factors={split_day: Fraction(5)})},
            [day],
        )
        for name in FEATURE_NAMES[:3]:
            assert factored[day][make_stock(1)][name] == pytest.approx(
                plain[day][make_stock(1)][name], abs=1e-12
            )

    def test_factor_on_day_without_trading_counts(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        closes = [1000] * 140 + [None] * 3 + [200] * 57
        series = make_series(closes, factors={141: Fraction(5)})
        row = compute_features(trading_days, {make_stock(1): series}, [trading_days[150]])[
            trading_days[150]
        ][make_stock(1)]
        assert row["return_21d"] == 0
        assert row["volatility_60d"] == 0

    def test_day_without_trading_is_skipped_in_volatility_and_zero_in_trading_value(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        # 창 91~150일에서 141~145일에 멈추고 146일에 10% 오른다. 일수익률은 55개다.
        closes = [100] * 141 + [None] * 5 + [110] * 54
        row = compute_features(
            trading_days, {make_stock(1): make_series(closes)}, [trading_days[150]]
        )[trading_days[150]][make_stock(1)]
        assert row["volatility_60d"] == pytest.approx(math.sqrt((0.01 - 0.01 / 55) / 54))
        assert row["trading_value_60d"] == pytest.approx((50 * 100 + 5 * 110) * 1000 / 60)


class TestSharedFeatures:
    """compute_features: 종목군의 모든 종목에 같은 값으로 들어가는 통계량.

    @doc: knowledge/semantic/design/Features.md#42-통계량
    """

    def test_universe_return_is_mean_over_universe(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[150]
        series = {
            # 24일의 100에서 150일까지 +80%와 -40%. 사흘 뒤 상장한 종목은 종목군에 없다.
            make_stock(1): make_series([100] * 100 + [150] * 40 + [180] * 60),
            make_stock(2): make_series([100] * 145 + [60] * 55),
            make_stock(3): make_series([100] * 100 + [900] * 73, first=27),
        }
        rows = compute_features(trading_days, series, [day])[day]
        assert set(rows) == {make_stock(1), make_stock(2)}
        assert [row["universe_return_126d"] for row in rows.values()] == pytest.approx([0.2, 0.2])
        assert all(RISK_FREE_FEATURE not in row for row in rows.values())

    def test_risk_free_return(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(n): make_series([100] * 200) for n in (1, 2)}
        days = trading_days[150:153]
        # 나머지 날의 금리는 없어도 된다.
        rates = dict(zip(days, (Decimal("3.65"), Decimal(0), Decimal("-0.365")), strict=True))
        result = compute_features(trading_days, series, days, rates=rates)
        values = [{row["risk_free_return_20d"] for row in result[day].values()} for day in days]
        assert values == [{0.0028}, {0.0}, {-0.00028}]

    def test_rejects_wrong_rates(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 200)}
        day = trading_days[150]
        with pytest.raises(ValueError, match="no risk-free rate"):
            compute_features(trading_days, series, [day], rates={trading_days[149]: Decimal(3)})
        with pytest.raises(TypeError):
            compute_features(trading_days, series, [day], rates={day: 3.5})  # type: ignore[dict-item]
        with pytest.raises(ValueError, match="finite"):
            compute_features(trading_days, series, [day], rates={day: Decimal("NaN")})
        with pytest.raises(TypeError, match="mapping"):
            compute_features(trading_days, series, [day], rates=Decimal(3))  # type: ignore[arg-type]


class TestNoLookAhead:
    """compute_features: 그날까지의 정해진 창에만 기댄다.

    @doc: knowledge/semantic/design/Features.md#41-compute_features
    """

    def test_changing_later_values_changes_nothing(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        days = trading_days[140:161]
        original = {make_stock(n): make_series(_random_closes(n), 1000 + n) for n in range(30)}
        changed = {}
        for number in range(30):
            past = _random_closes(number)[:161]
            # 홀수 종목은 160일 뒤에 상장폐지되고, 나머지는 분할과 다른 가격을 겪는다.
            later = [] if number % 2 else [7 + number] * 39
            changed[make_stock(number)] = make_series(
                past + later, 1000 + number, factors={161: Fraction(50)} if later else None
            )
        result = compute_features(trading_days, original, days)
        assert all(result.values())
        assert compute_features(trading_days, changed, days) == result
        assert list(compute_features(trading_days, changed, days)[days[-1]]) == list(
            result[days[-1]]
        )

    def test_last_window_gives_identical_values(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[180]
        first = 181 - FEATURE_WINDOW
        factors = {20: Fraction(3), 100: Fraction(1, 3), 170: Fraction(7, 5)}
        full, window = {}, {}
        for number in range(30):
            closes = _random_closes(number)
            closes[40:55] = [None] * 15
            full[make_stock(number)] = make_series(closes, factors=factors)
            window[make_stock(number)] = make_series(
                closes[first:181], factors=factors, first=first
            )
        expected = compute_features(trading_days, full, [day])
        assert expected[day]
        assert compute_features(trading_days[first:181], window, [day]) == expected


class TestUniverse:
    """compute_features: 종목군을 고르는 조건과 순서.

    @doc: knowledge/semantic/design/Features.md#43-종목군
    """

    def _is_member(
        self, trading_days: list[date], stock: Instrument, series: DailySeries, position: int
    ) -> bool:
        day = trading_days[position]
        return stock in compute_features(trading_days, {stock: series}, [day])[day]

    def test_takes_largest_200_in_order(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[150]
        series = {
            make_stock(number): make_series([100] * 200, volume=1000 + number)
            for number in range(205)
        }
        assert list(compute_features(trading_days, series, [day])[day]) == [
            make_stock(number) for number in range(204, 4, -1)
        ]

    def test_ties_follow_symbol(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[150]
        series = {make_stock(number): make_series([100] * 200) for number in (3, 1, 2)}
        assert list(compute_features(trading_days, series, [day])[day]) == [
            make_stock(number) for number in (1, 2, 3)
        ]

    def test_ineligible_stock_gives_its_place_to_the_next(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[150]
        series = {make_stock(number): make_series([100] * 200) for number in range(200)}
        series[make_stock(999)] = make_series([100] * 100, volume=10**6, first=100)
        assert set(compute_features(trading_days, series, [day])[day]) == {
            make_stock(number) for number in range(200)
        }

    def test_needs_history_back_to_the_momentum_start(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = make_series([100] * 170, first=30)
        assert not self._is_member(trading_days, make_stock(1), series, 155)
        assert self._is_member(trading_days, make_stock(1), series, 156)

    def test_excludes_day_without_trading(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = make_series([100] * 150 + [None] + [100] * 49)
        assert self._is_member(trading_days, make_stock(1), series, 149)
        assert not self._is_member(trading_days, make_stock(1), series, 150)
        assert self._is_member(trading_days, make_stock(1), series, 151)

    @pytest.mark.parametrize(("halted", "is_member"), [(20, True), (21, False)])
    def test_reference_price_may_be_20_days_old(
        self,
        trading_days: list[date],
        make_stock: MakeStock,
        make_series: MakeSeries,
        halted: int,
        is_member: bool,
    ) -> None:
        # 176일의 126거래일 전인 50일이 정지의 마지막 날이다.
        closes = [100] * (51 - halted) + [None] * halted + [100] * 149
        series = make_series(closes)
        assert self._is_member(trading_days, make_stock(1), series, 176) is is_member

    @pytest.mark.parametrize(("missing", "is_member"), [(20, True), (21, False)])
    def test_needs_40_daily_returns(
        self,
        trading_days: list[date],
        make_stock: MakeStock,
        make_series: MakeSeries,
        missing: int,
        is_member: bool,
    ) -> None:
        closes: list[int | None] = [100] * 200
        for offset in range(missing):
            closes[92 + 2 * offset] = None
        series = make_series(closes)
        assert self._is_member(trading_days, make_stock(1), series, 150) is is_member

    def test_later_delisted_stock_is_included(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = make_series([100] * 152)
        assert self._is_member(trading_days, make_stock(1), series, 151)
        assert not self._is_member(trading_days, make_stock(1), series, 152)

    def test_only_stocks(self, trading_days: list[date], make_series: MakeSeries) -> None:
        etf = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)
        assert not self._is_member(trading_days, etf, make_series([100] * 200), 150)


class TestInterface:
    """compute_features: 결과의 쓰임과 입력 검사.

    @doc: knowledge/semantic/design/Features.md#41-compute_features
    """

    def test_fits_observation(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        day = trading_days[150]
        result = compute_features(trading_days, {make_stock(1): make_series([100] * 200)}, [day])
        observation = Observation(
            as_of=datetime(2024, 5, 30, 9, tzinfo=UTC), features=result[day]
        )
        assert observation.features == result[day]

    def test_day_without_universe_is_empty(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 200)}
        assert compute_features(trading_days, series, [trading_days[0], trading_days[125]]) == {
            trading_days[0]: {},
            trading_days[125]: {},
        }

    def test_rejects_unknown_days(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 200)}
        with pytest.raises(ValueError, match="not a trading day"):
            compute_features(trading_days, series, [date(2030, 1, 1)])
        with pytest.raises(ValueError, match="not a trading day"):
            compute_features(trading_days[:199], series, [trading_days[150]])

    def test_rejects_mixed_markets(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        us_stock = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
        series = {make_stock(1): make_series([100]), us_stock: make_series([100])}
        with pytest.raises(ValueError, match="one market"):
            compute_features(trading_days, series, [trading_days[150]])

    def test_rejects_wrong_types(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100])}
        with pytest.raises(TypeError):
            compute_features(trading_days, [], [])  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            compute_features(trading_days, {"000001": make_series([100])}, [])  # type: ignore[dict-item]
        with pytest.raises(TypeError):
            compute_features(trading_days, {make_stock(1): [Decimal(1)]}, [])  # type: ignore[dict-item]
        with pytest.raises(TypeError):
            compute_features(trading_days, series, ["2024-01-01"])  # type: ignore[list-item]

    def test_does_not_import_storage_or_backtest(self) -> None:
        code = (
            "import sys, roboframework.features, roboframework.features.future\n"
            "bad = ('roboframework.storage', 'roboframework.backtest', 'pyarrow')\n"
            "sys.exit(any(name.startswith(bad) for name in sys.modules))"
        )
        assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
