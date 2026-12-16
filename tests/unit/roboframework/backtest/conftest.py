"""백테스트 테스트가 함께 쓰는 가짜 시세와 전략.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.backtest import DailyMarketData, DailyQuote, PastMarketData, Strategy
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.models import TargetWeights

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.ETF)
DAY0 = date(2026, 1, 5)


def make_quote(
    instrument: Instrument,
    day: date,
    prices: tuple[int, int] | None,
    factor: Fraction = Fraction(1),
) -> DailyQuote:
    """시가와 종가로 하루 시세를 만든다. None이면 거래가 없던 날이다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    if prices is None:
        return DailyQuote(bar=None, share_factor=factor)
    opening, close = map(Decimal, prices)
    bar = Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(0), tzinfo=Market.KR.timezone),
        open=opening,
        high=max(opening, close),
        low=min(opening, close),
        close=close,
        volume=Decimal(1000),
    )
    return DailyQuote(bar=bar, share_factor=factor)


class FakeMarketData(DailyMarketData):
    """종목별 (시가, 종가) 목록을 DAY0부터 하루씩 주는 시세. 요청한 날을 기록한다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def __init__(
        self,
        prices: Mapping[Instrument, list[tuple[int, int] | None]],
        factors: Mapping[tuple[Instrument, int], Fraction] | None = None,
        index: list[int] | None = None,
    ) -> None:
        self.prices = prices
        self.factors = factors or {}
        count = len(next(iter(prices.values())))
        self.index = index or [100] * count
        self.days = tuple(DAY0 + timedelta(days=offset) for offset in range(count))
        self.requested: list[date] = []

    def trading_days(self) -> tuple[date, ...]:
        return self.days

    def quotes(self, day: date) -> dict[Instrument, DailyQuote]:
        self.requested.append(day)
        offset = self.days.index(day)
        return {
            instrument: make_quote(
                instrument, day, series[offset], self.factors.get((instrument, offset), Fraction(1))
            )
            for instrument, series in self.prices.items()
        }

    def index_close(self, day: date) -> Decimal:
        self.requested.append(day)
        return Decimal(self.index[self.days.index(day)])


class FakeStrategy(Strategy):
    """함수가 준 종목 비중으로 나머지를 원화 현금에 두는 전략.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def __init__(self, choose: Callable[[PastMarketData], Mapping[Instrument, str]]) -> None:
        self.choose = choose

    def decide(self, market: PastMarketData) -> TargetWeights:
        weights = {i: Decimal(weight) for i, weight in self.choose(market).items()}
        rest = 1 - sum(weights.values(), Decimal(0))
        return TargetWeights(as_of=market.as_of, weights=weights, cash={Currency.KRW: rest})


@pytest.fixture
def market_data() -> type[FakeMarketData]:
    """가짜 시세 클래스.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return FakeMarketData


@pytest.fixture
def strategy() -> type[FakeStrategy]:
    """가짜 전략 클래스.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return FakeStrategy
