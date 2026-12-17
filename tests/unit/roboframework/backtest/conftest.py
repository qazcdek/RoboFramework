"""백테스트 테스트가 함께 쓰는 가짜 시세와 전략.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import random
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.backtest import DailyMarketData, DailyQuote, PastMarketData, Strategy
from roboframework.features import (
    FEATURE_NAMES,
    MOMENTUM_FEATURE,
    PREDICTION_NAME,
    RISK_FREE_FEATURE,
)
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.models import (
    DataRequirement,
    Forecast,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Observation,
    Prediction,
    PredictionModel,
    TargetWeights,
    TradingPolicy,
)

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
        rates: list[str] | None = None,
    ) -> None:
        self.prices = prices
        self.factors = factors or {}
        count = len(next(iter(prices.values())))
        self.index = index or [100] * count
        self.rates = rates or ["3.5"] * count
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

    def risk_free_rate(self, day: date) -> Decimal:
        self.requested.append(day)
        return Decimal(self.rates[self.days.index(day)])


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


def make_manifest(
    kind: ModelKind, version: str = "1.0.0", prediction_name: str = PREDICTION_NAME
) -> ModelManifest:
    """가짜 모델이나 정책의 설명서.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return ModelManifest(
        name=f"fake-{kind.value}",
        version=version,
        kind=kind,
        features=FEATURE_NAMES,
        prediction_name=prediction_name,
        markets=frozenset({Market.KR}),
        asset_classes=frozenset({AssetClass.STOCK}),
        holding_period=HoldingPeriod(minimum=timedelta(days=1), maximum=timedelta(days=28)),
        data=(DataRequirement(market=Market.KR, interval=BarInterval.DAY, lookback=147),),
    )


class FakeModel(PredictionModel):
    """모멘텀의 순위를 예측값으로 내고 받은 통계량을 기록하는 모델. 금리가 연 5%를 넘으면 거꾸로다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def __init__(self, version: str = "1.0.0") -> None:
        self.observations: list[Observation] = []
        self._manifest = make_manifest(ModelKind.PREDICTION, version)

    @property
    def manifest(self) -> ModelManifest:
        return self._manifest

    def _predict(self, observation: Observation) -> dict[Instrument, Prediction]:
        self.observations.append(observation)
        rows = observation.features
        ranked = sorted(rows, key=lambda i: rows[i][MOMENTUM_FEATURE])
        if rows[ranked[0]].get(RISK_FREE_FEATURE, 0) > 0.05 * 28 / 365:
            ranked.reverse()
        return {i: Prediction(value=rank, confidence=0.5) for rank, i in enumerate(ranked)}


class FakePolicy(TradingPolicy):
    """예측값이 가장 높은 두 종목에 반씩 주고 받은 값을 기록하는 정책.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """

    def __init__(self, prediction_name: str = PREDICTION_NAME) -> None:
        self.calls: list[tuple[Observation, Forecast]] = []
        self._manifest = make_manifest(ModelKind.POLICY, "2.0.0", prediction_name)

    @property
    def manifest(self) -> ModelManifest:
        return self._manifest

    def _decide(self, observation: Observation, forecast: Forecast) -> dict[Instrument, float]:
        self.calls.append((observation, forecast))
        values = forecast.predictions
        return dict.fromkeys(sorted(values, key=lambda i: -values[i].value)[:2], 0.5)


def make_walk(stocks: int, days: int, seed: int = 1) -> dict[Instrument, list[tuple[int, int]]]:
    """종목마다 무작위로 걷는 (시가, 종가) 목록. 같은 씨앗이면 같다.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    prices = {}
    for number in range(stocks):
        instrument = Instrument(
            market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
        )
        generator = random.Random(seed * 1000 + number)
        close, series = 100_000, []
        for _ in range(days):
            opening = close
            close = max(1000, round(close * (1 + generator.gauss(0, 0.02))))
            series.append((opening, close))
        prices[instrument] = series
    return prices


@pytest.fixture
def random_walk() -> Callable[..., dict[Instrument, list[tuple[int, int]]]]:
    """무작위 시세를 만드는 함수.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return make_walk


@pytest.fixture
def fake_model() -> type[FakeModel]:
    """가짜 모델 클래스.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return FakeModel


@pytest.fixture
def fake_policy() -> type[FakePolicy]:
    """가짜 정책 클래스.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return FakePolicy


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
