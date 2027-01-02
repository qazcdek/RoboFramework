"""지수에 대한 베타 부품 테스트.

@doc: knowledge/semantic/design/Features.md#105-지수에-대한-베타
"""

import random
import statistics
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import DailySeries, DataKind, PartKind, StockHistory, find_part
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar

DAYS = 80
WINDOW_DAYS = 30


def _walk(seed: int, start: float, sigma: float) -> list[float]:
    rng = random.Random(seed)
    level, values = start, []
    for _ in range(DAYS):
        level *= 1 + rng.gauss(0.0, sigma)
        values.append(round(level, 2))
    return values


INDEX = _walk(9, 300.0, 0.012)


def _stock_closes(beta: float, seed: int = 1) -> list[float | None]:
    """지수 수익률에 beta를 곱하고 잡음을 더한 종가."""
    rng = random.Random(seed)
    price, closes = 10_000.0, [10_000.0]
    for position in range(1, DAYS):
        market = INDEX[position] / INDEX[position - 1] - 1
        price *= 1 + beta * market + rng.gauss(0.0, 0.005)
        closes.append(round(price))
    return closes


def _track(closes: list[float | None], index: list[float | None] = INDEX) -> StockTrack:
    days = [date(2021, 1, 1) + timedelta(days=n) for n in range(DAYS)]
    calendar = Calendar(days)
    kept = [(day, value) for day, value in zip(days, closes, strict=True) if value is not None]
    series = DailySeries(
        days=[day for day, _ in kept],
        closes=[Decimal(value) for _, value in kept],
        volumes=[Decimal(1_000)] * len(kept),
        share_factors=[Fraction(1)] * len(kept),
    )
    track = StockTrack(AlignedSeries(calendar, series))
    MarketTrack([track], indexes={"KOSPI200": tuple(index)})
    return track


def _beta(closes: list[float | None], days: int = WINDOW_DAYS) -> float | None:
    part = find_part(PartKind.FEATURE, "beta")
    params = part.normalize({"days": days})
    history = StockHistory(_track(closes), DAYS - 1, part.window(params))  # type: ignore[attr-defined]
    return part.compute(history, params)  # type: ignore[attr-defined]


def _expected(closes: list[float | None], days: int = WINDOW_DAYS) -> float:
    pairs = []
    for position in range(DAYS - days, DAYS):
        before, now = closes[position - 1], closes[position]
        if before is None or now is None:
            continue
        pairs.append((now / before - 1, INDEX[position] / INDEX[position - 1] - 1))
    stock = [value for value, _ in pairs]
    market = [value for _, value in pairs]
    return statistics.covariance(stock, market) / statistics.variance(market)


class TestBetaPart:
    """값, 이름, 창, 빈 값, 앞날을 보지 않음.

    @doc: knowledge/semantic/design/Features.md#105-지수에-대한-베타
    """

    def test_shape(self) -> None:
        part = find_part(PartKind.FEATURE, "beta")
        params = part.normalize({})
        assert params == {"days": 252, "index": "KOSPI200"}
        assert part.column(params) == "beta_kospi200_252d"  # type: ignore[attr-defined]
        assert part.window(params) == 253  # type: ignore[attr-defined]
        assert part.indexes(params) == ("KOSPI200",)  # type: ignore[attr-defined]
        assert DataKind.INDEX_CLOSES in part.data
        with pytest.raises(ValueError):
            part.normalize({"days": 2})
        with pytest.raises(ValueError):
            part.normalize({"index": "kospi"})

    @pytest.mark.parametrize("beta", [-0.5, 0.4, 1.3])
    def test_matches_least_squares(self, beta: float) -> None:
        closes = _stock_closes(beta)
        assert _beta(closes) == pytest.approx(_expected(closes), rel=1e-9)
        assert _beta(closes, days=60) == pytest.approx(beta, abs=0.25)

    def test_suspension_resume_day_left_out(self) -> None:
        closes = _stock_closes(1.0)
        closes[DAYS - 10] = None
        closes[DAYS - 9] = None
        value = _beta(closes)
        # 정지한 이틀과 다시 시작한 날(앞 거래일 종가가 없음)이 짝에서 빠진다.
        assert value == pytest.approx(_expected(closes), rel=1e-9)

    def test_too_few_pairs_is_none(self) -> None:
        closes = _stock_closes(1.0)
        for position in range(DAYS - 11, DAYS - 1):
            closes[position] = None
        # 30일 가운데 짝이 19개(20개 미만)이다.
        assert _beta(closes) is None
        closes = _stock_closes(1.0)
        for position in range(DAYS - 10, DAYS - 1):
            closes[position] = None
        assert _beta(closes) is not None

    def test_flat_index_is_none(self) -> None:
        part = find_part(PartKind.FEATURE, "beta")
        params = part.normalize({"days": WINDOW_DAYS})
        history = StockHistory(_track(_stock_closes(1.0), [300.0] * DAYS), DAYS - 1, part.window(params))
        assert part.compute(history, params) is None  # type: ignore[attr-defined]

    def test_ignores_later_days(self) -> None:
        part = find_part(PartKind.FEATURE, "beta")
        params = part.normalize({"days": WINDOW_DAYS})
        closes = _stock_closes(0.8)
        position = DAYS - 11
        before = part.compute(StockHistory(_track(closes), position, part.window(params)), params)  # type: ignore[attr-defined]
        changed = closes[: position + 1] + [value * 3 for value in closes[position + 1 :]]  # type: ignore[operator]
        index = INDEX[: position + 1] + [value * 0.5 for value in INDEX[position + 1 :]]
        after = part.compute(StockHistory(_track(changed, index), position, part.window(params)), params)  # type: ignore[attr-defined]
        assert before == after

    def test_registered_last(self) -> None:
        # 베타는 features가 등록하는 통계량 부품의 마지막에 온다. 앞의 부품의 차례가 그대로다.
        import roboframework.features.regime_parts as regime
        from roboframework.features import parts

        keys = list(parts._PARTS)
        last_regime = keys.index((PartKind.FEATURE, regime._part.name))
        assert keys.index((PartKind.FEATURE, "beta")) == last_regime + 1
