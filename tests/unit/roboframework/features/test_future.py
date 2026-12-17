"""미래 자료를 쓰는 예측 대상 테스트.

@doc: knowledge/semantic/design/Features.md#5-예측-대상
"""

from collections.abc import Callable
from datetime import date
from fractions import Fraction

import pytest

import roboframework.features
from roboframework.features import PREDICTION_NAME, DailySeries, compute_features
from roboframework.features.future import compute_future_excess_returns, compute_future_returns
from roboframework.market import Instrument

MakeStock = Callable[[int], Instrument]
MakeSeries = Callable[..., DailySeries]


class TestFutureExcessReturns:
    """compute_future_excess_returns: 앞으로 20거래일 수익률에서 종목군 평균을 뺀 값.

    @doc: knowledge/semantic/design/Features.md#5-예측-대상
    """

    def test_matches_hand_calculation(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        # 10일에서 30일까지 +30%, 0%, -60%이고 평균은 -10%다. 31일의 가격은 들어가지 않는다.
        series = {
            make_stock(1): make_series([100] * 30 + [130] + [999] * 10),
            make_stock(2): make_series([100] * 31 + [999] * 10),
            make_stock(3): make_series([100] * 30 + [40] + [999] * 10),
        }
        day = trading_days[10]
        result = compute_future_excess_returns(trading_days, series, {day: list(series)})
        assert PREDICTION_NAME == "forward_excess_return_20d"
        assert [result[day][make_stock(n)] for n in (1, 2, 3)] == pytest.approx([0.4, 0.1, -0.5])
        returns = compute_future_returns(trading_days, series, {day: list(series)})
        assert [returns[day][make_stock(n)] for n in (1, 2, 3)] == pytest.approx([0.3, 0, -0.6])

    def test_split_does_not_break_returns(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {
            make_stock(1): make_series([100] * 20 + [22] * 20, factors={20: Fraction(5)}),
            make_stock(2): make_series([100] * 40),
        }
        day = trading_days[10]
        result = compute_future_excess_returns(trading_days, series, {day: list(series)})
        assert result[day][make_stock(1)] == pytest.approx(0.05)

    def test_stock_that_stops_trading_is_kept_at_last_price(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {
            # 15일에 80% 내린 채 상장폐지, 10일을 끝으로 폐지, 정지 뒤 31일에 재개, 그대로.
            make_stock(1): make_series([100] * 15 + [20]),
            make_stock(2): make_series([100] * 11),
            make_stock(3): make_series([100] * 11 + [None] * 20 + [10] * 10),
            make_stock(4): make_series([100] * 30 + [140] * 11),
        }
        day = trading_days[10]
        result = compute_future_excess_returns(trading_days, series, {day: list(series)})
        # 수익률 -80%, 0%, 0%, +40%의 평균은 -10%다.
        assert [result[day][make_stock(n)] for n in (1, 2, 3, 4)] == pytest.approx(
            [-0.7, 0.1, 0.1, 0.5]
        )

    def test_accepts_compute_features_result(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {
            make_stock(n): make_series([100 + n * offset for offset in range(200)])
            for n in range(5)
        }
        universes = compute_features(trading_days, series, trading_days[:-20])
        result = compute_future_excess_returns(trading_days, series, universes)
        assert result.keys() == universes.keys()
        assert result[trading_days[0]] == {}
        assert set(result[trading_days[179]]) == set(series)
        assert sum(result[trading_days[179]].values()) == pytest.approx(0, abs=1e-12)

    def test_rejects_day_without_answer(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 200)}
        compute_future_excess_returns(trading_days, series, {trading_days[179]: list(series)})
        with pytest.raises(ValueError, match="fewer than 20"):
            compute_future_excess_returns(trading_days, series, {trading_days[180]: list(series)})

    def test_rejects_wrong_universe(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 10 + [None] + [100] * 30)}
        with pytest.raises(ValueError, match="no series"):
            compute_future_excess_returns(trading_days, series, {trading_days[5]: [make_stock(2)]})
        with pytest.raises(ValueError, match="did not trade"):
            compute_future_excess_returns(trading_days, series, {trading_days[10]: [make_stock(1)]})
        with pytest.raises(TypeError, match="mapping"):
            compute_future_excess_returns(trading_days, series, [])  # type: ignore[arg-type]

    def test_package_root_does_not_export(self) -> None:
        assert "compute_future_excess_returns" not in roboframework.features.__all__
        assert not hasattr(roboframework.features, "compute_future_excess_returns")
