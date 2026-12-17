"""미래 자료를 쓰는 예측 대상 테스트.

@doc: knowledge/semantic/design/Features.md#5-예측-대상
"""

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

import roboframework.features
from roboframework.features import PREDICTION_NAME, DailySeries, compute_features
from roboframework.features.future import (
    compute_future_excess_returns,
    compute_future_open_returns,
    compute_future_returns,
)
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


type Bar = tuple[int, int, int, int] | None


class TestFutureOpenReturns:
    """compute_future_open_returns: 다음 날 시가에 사서 예측 기간 뒤의 시가에 판 수익률.

    @doc: knowledge/semantic/design/Features.md#51-다음-날-시가에서-재는-예측-대상
    """

    @staticmethod
    def _return(
        days: list[date],
        stock: Instrument,
        bars: list[Bar],
        horizon: int,
        factors: dict[int, Fraction] | None = None,
    ) -> float:
        """첫날에 예측했을 때의 정답. 봉은 시가, 고가, 저가, 종가의 순서다."""
        columns = [
            [None if bar is None else Decimal(bar[place]) for bar in bars] for place in range(4)
        ]
        series = DailySeries(
            days=days[: len(bars)],
            opens=columns[0],
            highs=columns[1],
            lows=columns[2],
            closes=columns[3],
            volumes=[None if bar is None else Decimal(10) for bar in bars],
            share_factors=[(factors or {}).get(n, Fraction(1)) for n in range(len(bars))],
        )
        result = compute_future_open_returns(
            days, {stock: series}, {days[0]: [stock]}, horizon_days=horizon
        )
        return result[days[0]][stock]

    @pytest.mark.parametrize(("horizon", "expected"), [(1, 120 / 110 - 1), (2, 99 / 110 - 1)])
    def test_from_next_open_to_open(
        self, trading_days: list[date], make_stock: MakeStock, horizon: int, expected: float
    ) -> None:
        bars: list[Bar] = [
            (90, 105, 85, 100),
            (110, 130, 100, 125),
            (120, 121, 90, 95),
            (99, 200, 50, 180),
        ]
        result = self._return(trading_days, make_stock(1), bars, horizon)
        assert result == pytest.approx(expected)

    def test_split_on_the_buying_day_and_later(
        self, trading_days: list[date], make_stock: MakeStock
    ) -> None:
        # 사는 날 2대 1, 파는 날 5대 1로 나뉜다. 산 뒤의 것만 이어 붙인다.
        bars: list[Bar] = [(100, 100, 100, 100), (50, 52, 49, 50), (11, 12, 10, 11)]
        factors = {1: Fraction(2), 2: Fraction(5)}
        result = self._return(trading_days, make_stock(1), bars, 1, factors)
        assert result == pytest.approx(11 * 5 / 50 - 1)

    def test_stock_that_cannot_be_bought_gives_nothing(
        self, trading_days: list[date], make_stock: MakeStock
    ) -> None:
        first, later = (1000, 1000, 1000, 1000), (1600, 1600, 1600, 1600)
        stock = make_stock(1)
        assert self._return(trading_days, stock, [first, None, later], 1) == 0
        locked = (1298, 1298, 1298, 1298)
        assert self._return(trading_days, stock, [first, locked, later], 1) == 0
        # 장중에 풀렸거나, 한 가격이어도 상한가가 아니면 산 것으로 본다.
        opened = (1298, 1298, 1200, 1250)
        assert self._return(trading_days, stock, [first, opened, later], 1) > 0.2
        quiet = (1100, 1100, 1100, 1100)
        assert self._return(trading_days, stock, [first, quiet, later], 1) > 0.4
        # 5대 1로 나뉜 날의 상한가는 전날 종가의 5분의 1에서 잰다.
        split = (259, 259, 259, 259)
        after = (300, 300, 300, 300)
        factors = {1: Fraction(5)}
        assert self._return(trading_days, stock, [first, split, after], 1, factors) == 0

    def test_stock_that_stops_trading_is_kept_at_last_close(
        self, trading_days: list[date], make_stock: MakeStock
    ) -> None:
        first, bought, last = (100, 100, 100, 100), (100, 100, 90, 95), (80, 80, 15, 20)
        stock = make_stock(1)
        # 둘째 날 폐지, 파는 날 정지, 산 날을 끝으로 폐지. 파는 날 뒤의 값은 보지 않는다.
        assert self._return(trading_days, stock, [first, bought, last], 5) == pytest.approx(-0.8)
        halted: list[Bar] = [first, bought, last, None, (1, 1, 1, 1)]
        assert self._return(trading_days, stock, halted, 2) == pytest.approx(-0.8)
        assert self._return(trading_days, stock, [first, bought], 3) == pytest.approx(-0.05)

    def test_needs_one_more_day_and_open_prices(
        self, trading_days: list[date], make_stock: MakeStock, make_series: MakeSeries
    ) -> None:
        series = {make_stock(1): make_series([100] * 200)}
        with pytest.raises(ValueError, match="need opens"):
            compute_future_open_returns(
                trading_days, series, {trading_days[193]: list(series)}, horizon_days=5
            )
        with pytest.raises(ValueError, match="fewer than 6"):
            compute_future_open_returns(
                trading_days, series, {trading_days[194]: list(series)}, horizon_days=5
            )
        assert not hasattr(roboframework.features, "compute_future_open_returns")
