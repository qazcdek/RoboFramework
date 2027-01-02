"""C(느린 옮김)를 실제 실행기(run_tranches)로 돌린다. 한 주 값이 몫의 0.5%를 넘어 가장 작은 걸음이
긴 소수가 되는 계좌에서도 멈추지 않는다.

@doc: knowledge/semantic/design/Portfolio.md#131-c-느린-옮김
"""

import random
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    DailyMarketData,
    DailyQuote,
    PortfolioModelStrategy,
    PredictionTable,
    run_tranches,
)
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import SlowTradeStrategy, TradeCosts

H = 5
DAYS = 260
STOCKS = 30


def _days() -> list[date]:
    days, day = [], date(2024, 1, 2)
    while len(days) < DAYS:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


class _Market(DailyMarketData):
    """무작위 걸음 시세. 주가가 3만~20만 원이라 작은 계좌에서는 한 주가 몫의 0.5%를 넘는다."""

    def __init__(self, seed: int) -> None:
        rng = random.Random(seed)
        self._days = _days()
        self._quotes: dict[date, dict[Instrument, DailyQuote]] = {day: {} for day in self._days}
        for number in range(STOCKS):
            instrument = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
            price = rng.uniform(30_000, 200_000)
            for day in self._days:
                open_ = price * (1 + rng.gauss(0, 0.005))
                price *= 1 + rng.gauss(0.0003, 0.02)
                low, high = min(open_, price) * 0.99, max(open_, price) * 1.01
                start = datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone)
                bar = Bar(
                    instrument=instrument,
                    interval=BarInterval.DAY,
                    start=start,
                    open=Decimal(round(open_)),
                    high=Decimal(round(high) + 1),
                    low=Decimal(round(low)),
                    close=Decimal(round(price)),
                    volume=Decimal(rng.randint(50_000, 500_000)),
                )
                self._quotes[day][instrument] = DailyQuote(bar=bar, share_factor=Fraction(1))

    def trading_days(self) -> Sequence[date]:
        return self._days

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        return self._quotes[day]

    def index_close(self, day: date) -> Decimal:
        return Decimal(300)

    def risk_free_rate(self, day: date) -> Decimal:
        return Decimal("3.0")


def test_slow_trade_runs_through_tranches() -> None:
    """몫 하나, 날마다 고르기로 돈 C가 28자리 걸음에도 멈추지 않는다.

    @doc: knowledge/semantic/design/Portfolio.md#136-테스트
    """
    market = _Market(seed=4)
    rng = random.Random(5)
    days = market.trading_days()
    instruments = sorted(market.quotes(days[0]), key=lambda item: item.symbol)
    predictions = PredictionTable(
        prediction_name=risk_premium_name(H),
        days={day: {item: rng.uniform(-0.01, 0.02) for item in instruments} for day in days[-41:]},
    )
    strategy = PortfolioModelStrategy(
        predictions=predictions,
        strategy=SlowTradeStrategy(slots=10, horizon_days=H),
        costs=TradeCosts(buy=0.00015, sell=0.00215),
        is_calibrated=True,
        horizon_days=H,
        rebalance_days=1,
    )
    result = run_tranches(
        data=market,
        strategies=[strategy],
        start=days[-40],
        end=days[-1],
        initial_cash=Decimal(3_000_000),
        cost_model=RateCostModel(
            buy_fee_rate=Decimal("0.00015"),
            sell_fee_rate=Decimal("0.00015"),
            sell_tax_rate=Decimal("0.002"),
        ),
    )
    assert result is not None
