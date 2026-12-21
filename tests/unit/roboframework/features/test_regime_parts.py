"""장세 지표와 종목 지표와 곱한 네 쌍의 값 테스트.

@doc: knowledge/semantic/design/Features.md#10-장세-지표
"""

import math
import random
import statistics
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import DailySeries, PartKind, StockHistory, find_part
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar

DAYS = 120
STOCKS = 6


def _closes(seed: int) -> list[list[float]]:
    rng = random.Random(seed)
    rows = []
    for _ in range(STOCKS):
        price, row = 10_000.0, []
        for _ in range(DAYS):
            price *= 1 + rng.gauss(0.0, 0.02)
            row.append(round(price))
        rows.append(row)
    return rows


def _index_closes(seed: int = 9) -> list[float]:
    rng = random.Random(seed)
    level, closes = 300.0, []
    for _ in range(DAYS):
        level *= 1 + rng.gauss(0.0, 0.012)
        closes.append(round(level, 2))
    return closes


INDEX = _index_closes()


def _index_returns(days: int, closes: list[float] = INDEX) -> list[float]:
    return [closes[p] / closes[p - 1] - 1 for p in range(DAYS - days, DAYS)]


def _tracks(
    closes: list[list[float]],
    volumes: list[list[int]] | None = None,
    index: list[float] | None = INDEX,
) -> list[StockTrack]:
    days = [date(2021, 1, 1) + timedelta(days=n) for n in range(DAYS)]
    calendar = Calendar(days)
    tracks = []
    for number, row in enumerate(closes):
        volume = volumes[number] if volumes else [1_000 + 10 * number] * DAYS
        series = DailySeries(
            days=days,
            closes=[Decimal(value) for value in row],
            volumes=[Decimal(value) for value in volume],
            share_factors=[Fraction(1)] * DAYS,
        )
        tracks.append(StockTrack(AlignedSeries(calendar, series)))
    MarketTrack(tracks, indexes=None if index is None else {"KOSPI200": tuple(index)})
    return tracks


def _returns(closes: list[list[float]], position: int) -> list[float]:
    return [row[position] / row[position - 1] - 1 for row in closes]


def _history(track: StockTrack, window: int, position: int = DAYS - 1) -> StockHistory:
    return StockHistory(track, position, window)


def _market_value(name: str, params: dict, tracks: list[StockTrack]) -> float:
    part = find_part(PartKind.FEATURE, name)
    normalized = part.normalize(params)
    window = part.window(normalized)
    histories = [_history(track, window) for track in tracks]
    assert all(part.is_ready(history, normalized) for history in histories)
    return part.compute(histories, normalized)


class TestMarketIndicators:
    """장세 지표 여덟의 값을 손으로 계산한 값과 견준다.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    CLOSES = _closes(1)

    def _index(self, days: int) -> list[float]:
        return _index_returns(days)

    def _equal(self, days: int) -> list[float]:
        return [statistics.fmean(_returns(self.CLOSES, p)) for p in range(DAYS - days, DAYS)]

    def test_market_volatility(self) -> None:
        returns = self._index(20)
        expected = math.log(math.sqrt(252 / 20 * sum(r * r for r in returns)))
        value = _market_value("market_volatility", {"days": 20}, _tracks(self.CLOSES))
        assert value == pytest.approx(expected, rel=1e-12)

    def test_volatility_trend(self) -> None:
        def realized(days: int) -> float:
            returns = self._index(days)
            return math.sqrt(252 / days * sum(r * r for r in returns))

        value = _market_value(
            "volatility_trend", {"short_days": 10, "long_days": 40}, _tracks(self.CLOSES)
        )
        assert value == pytest.approx(math.log(realized(10) / realized(40)), rel=1e-12)

    def test_market_trend(self) -> None:
        returns = self._index(40)
        levels = [1.0]
        for value in reversed(returns[-29:]):
            levels.append(levels[-1] / (1 + value))
        expected = math.log(1 / statistics.fmean(levels)) / (
            statistics.stdev(returns[-20:]) * math.sqrt(30)
        )
        value = _market_value(
            "market_trend", {"days": 30, "volatility_days": 20}, _tracks(self.CLOSES)
        )
        assert value == pytest.approx(expected, rel=1e-9)

    def test_concentration(self) -> None:
        expected = math.fsum(a - b for a, b in zip(self._index(20), self._equal(20), strict=True))
        value = _market_value("concentration", {"days": 20}, _tracks(self.CLOSES))
        assert value == pytest.approx(expected, rel=1e-12)

    def test_index_name_is_a_setting(self) -> None:
        part = find_part(PartKind.FEATURE, "market_volatility")
        assert part.normalize({"days": 20})["index"] == "KOSPI200"
        assert part.indexes(part.normalize({"days": 20, "index": "KOSPI"})) == ("KOSPI",)
        assert part.column(part.normalize({"days": 20})) == "market_volatility_kospi200_20d"
        with pytest.raises(ValueError):
            part.normalize({"days": 20, "index": "kospi"})

    def test_missing_index_closes(self) -> None:
        part = find_part(PartKind.FEATURE, "market_volatility")
        params = part.normalize({"days": 20})
        track = _tracks(self.CLOSES, index=None)[0]
        with pytest.raises(ValueError, match="no closes"):
            part.is_ready(_history(track, part.window(params)), params)

    def test_cross_dispersion(self) -> None:
        values = []
        for position in range(DAYS - 10, DAYS):
            returns = _returns(self.CLOSES, position)
            mean = statistics.fmean(returns)
            values.append(statistics.fmean(abs(r - mean) for r in returns))
        value = _market_value("cross_dispersion", {"days": 10}, _tracks(self.CLOSES))
        assert value == pytest.approx(math.log(statistics.fmean(values)), rel=1e-12)

    def test_breadth_above_average(self) -> None:
        above = sum(row[-1] > statistics.fmean(row[-60:]) for row in self.CLOSES)
        value = _market_value("breadth_above_average", {"days": 60}, _tracks(self.CLOSES))
        assert value == pytest.approx(above / STOCKS)

    def test_average_correlation_of_identical_stocks_is_one(self) -> None:
        same = [self.CLOSES[0]] * STOCKS
        value = _market_value("average_correlation", {"days": 20}, _tracks(same))
        assert value == pytest.approx(1.0)

    def test_limit_balance(self) -> None:
        closes = [list(row) for row in self.CLOSES]
        # 마지막 날 한 종목이 30% 오르고 두 종목이 30% 내린다.
        closes[0][-1] = closes[0][-2] * 1.3
        closes[1][-1] = closes[1][-2] * 0.7
        closes[2][-1] = closes[2][-2] * 0.7
        value = _market_value("limit_balance", {"days": 5}, _tracks(closes))
        assert value == pytest.approx((1 - 2) / STOCKS / 5, abs=1e-12)

    def test_turnover_heat(self) -> None:
        volumes = [[1_000] * (DAYS - 10) + [2_000] * 10 for _ in range(STOCKS)]
        flat = [[10_000] * DAYS for _ in range(STOCKS)]
        value = _market_value(
            "turnover_heat", {"short_days": 10, "long_days": 60}, _tracks(flat, volumes)
        )
        # 짧은 기간은 모두 ln 2만큼, 긴 기간은 그 6분의 1만큼 크다.
        assert value == pytest.approx(math.log(2) * (1 - 10 / 60))

    def test_needs_the_whole_market_and_window(self) -> None:
        days = [date(2021, 1, 1) + timedelta(days=n) for n in range(DAYS)]
        series = DailySeries(
            days=days, closes=[Decimal(100)] * DAYS, volumes=[Decimal(1)] * DAYS,
            share_factors=[Fraction(1)] * DAYS,
        )
        lonely = StockTrack(AlignedSeries(Calendar(days), series))
        with pytest.raises(ValueError, match="all stocks"):
            _history(lonely, 80).market
        track = _tracks(self.CLOSES)[0]
        with pytest.raises(ValueError, match="too short"):
            _history(track, 30).market.equal_weight_returns(20)
        with pytest.raises(ValueError, match="too short"):
            _history(track, 20).market.index_returns("KOSPI200", 20)

    @pytest.mark.parametrize(
        ("name", "params"),
        [
            ("volatility_trend", {"short_days": 20, "long_days": 20}),
            ("turnover_heat", {"short_days": 30, "long_days": 20}),
            ("market_volatility", {"days": 1}),
        ],
    )
    def test_rejects_bad_params(self, name: str, params: dict) -> None:
        with pytest.raises(ValueError):
            find_part(PartKind.FEATURE, name).normalize(params)


class TestPairs:
    """장세 지표와 종목 지표를 곱한 네 쌍.

    @doc: knowledge/semantic/design/Features.md#103-종목-지표와-곱한-네-쌍
    """

    CLOSES = _closes(2)

    def _value(self, name: str, params: dict, tracks: list[StockTrack], stock: int = 0):  # type: ignore[no-untyped-def]
        part = find_part(PartKind.FEATURE, name)
        normalized = part.normalize(params)
        return part.compute(_history(tracks[stock], part.window(normalized)), normalized)

    def test_volatility_x_return(self) -> None:
        tracks = _tracks(self.CLOSES)
        index = _index_returns(20)
        realized = math.sqrt(252 / 20 * sum(r * r for r in index))
        stock = self.CLOSES[0][-1] / self.CLOSES[0][-6] - 1
        value = self._value("volatility_x_return", {"market_days": 20, "days": 5}, tracks)
        assert value == pytest.approx(realized * stock, rel=1e-9)

    def test_bear_variance_x_momentum(self) -> None:
        params = {"market_days": 40, "days": 30, "skip_days": 5}
        falling = [round(300 * (0.99**n) * (1 + 0.002 * (n % 3)), 2) for n in range(DAYS)]
        value = self._value(
            "bear_variance_x_momentum", params, _tracks(self.CLOSES, index=falling), 1
        )
        returns = _index_returns(40, falling)
        momentum = self.CLOSES[1][-6] / self.CLOSES[1][-31] - 1
        assert value == pytest.approx(statistics.variance(returns) * momentum, rel=1e-9)
        rising = [round(300 * (1.01**n), 2) for n in range(DAYS)]
        assert self._value("bear_variance_x_momentum", params, _tracks(self.CLOSES, index=rising)) == 0

    def test_dispersion_x_momentum(self) -> None:
        tracks = _tracks(self.CLOSES)
        values = []
        for position in range(DAYS - 10, DAYS):
            returns = _returns(self.CLOSES, position)
            mean = statistics.fmean(returns)
            values.append(statistics.fmean(abs(r - mean) for r in returns))
        momentum = self.CLOSES[0][-6] / self.CLOSES[0][-31] - 1
        value = self._value(
            "dispersion_x_momentum", {"market_days": 10, "days": 30, "skip_days": 5}, tracks
        )
        assert value == pytest.approx(statistics.fmean(values) * momentum, rel=1e-9)

    def test_turnover_heat_x_volatility(self) -> None:
        volumes = [[1_000] * (DAYS - 10) + [2_000] * 10 for _ in range(STOCKS)]
        tracks = _tracks(self.CLOSES, volumes)
        value = self._value(
            "turnover_heat_x_volatility", {"short_days": 10, "long_days": 60, "days": 20}, tracks
        )
        returns = [self.CLOSES[0][p] / self.CLOSES[0][p - 1] - 1 for p in range(DAYS - 20, DAYS)]
        heat = find_part(PartKind.FEATURE, "turnover_heat")
        params = heat.normalize({"short_days": 10, "long_days": 60})
        market = heat.compute([_history(tracks[0], heat.window(params))], params)
        assert value == pytest.approx(market * statistics.stdev(returns), rel=1e-9)


class TestSelectedFeatures:
    """compute_selected_features가 지수 종가를 받아 부품에 넘긴다.

    @doc: knowledge/semantic/design/Features.md#101-시장의-요약-값
    """

    def _series(self) -> tuple[list[date], dict]:
        from roboframework.market import AssetClass, Instrument, Market

        days = [date(2021, 1, 1) + timedelta(days=n) for n in range(DAYS)]
        series = {}
        for number, row in enumerate(_closes(3)):
            stock = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
            series[stock] = DailySeries(
                days=days,
                closes=[Decimal(value) for value in row],
                volumes=[Decimal(1_000 + number)] * DAYS,
                share_factors=[Fraction(1)] * DAYS,
            )
        return days, series

    def test_index_closes_reach_the_part(self) -> None:
        from roboframework.features import PartChoice, compute_selected_features

        days, series = self._series()
        closes = {day: Decimal(str(value)) for day, value in zip(days, INDEX, strict=True)}
        rows = compute_selected_features(
            days,
            series,
            [days[-1]],
            universe=PartChoice("top_trading_value", {"days": 20, "size": 3}),
            features=[
                PartChoice("market_volatility", {"days": 20, "index": "KOSPI200"}),
                PartChoice("momentum", {"days": 21, "skip_days": 0}),
            ],
            horizon_days=5,
            indexes={"KOSPI200": closes},
        )[days[-1]]
        expected = math.log(math.sqrt(252 / 20 * sum(r * r for r in _index_returns(20))))
        assert len(rows) == 3
        values = [row["market_volatility_kospi200_20d"] for row in rows.values()]
        assert values == pytest.approx([expected] * 3, rel=1e-12)

    def test_missing_index_is_rejected_before_computing(self) -> None:
        from roboframework.features import PartChoice, compute_selected_features

        days, series = self._series()
        with pytest.raises(ValueError, match="KOSPI200"):
            compute_selected_features(
                days,
                series,
                [days[-1]],
                universe=PartChoice("top_trading_value", {"days": 20, "size": 3}),
                features=[PartChoice("market_volatility", {"days": 20, "index": "KOSPI200"})],
                horizon_days=5,
            )
