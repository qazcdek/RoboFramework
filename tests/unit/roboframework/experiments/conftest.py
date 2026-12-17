"""실험 실행기 테스트가 함께 쓰는 시세 폴더와 실험.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import random
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import Experiment
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)

KR = Market.KR
DAYS = [date(2024, 1, 2) + timedelta(days=offset) for offset in range(280)]


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """열 종목의 280일 시세를 담은 저장소 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("marketdata")
    generator = random.Random(1)
    items = [
        Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        for number in range(10)
    ]
    bars: dict[Instrument, list[Bar]] = {item: [] for item in items}
    for item in items:
        price = 100_000
        for day in DAYS:
            price = round(price * (1 + generator.gauss(0, 0.02)))
            close = Decimal(price)
            bars[item].append(
                Bar(
                    instrument=item,
                    interval=BarInterval.DAY,
                    start=datetime.combine(day, time(0), tzinfo=KR.timezone),
                    open=close,
                    high=close,
                    low=close,
                    close=close,
                    volume=Decimal(1000),
                )
            )
    raw = RawDailyBarStore(folder)
    for offset, day in enumerate(DAYS):
        raw.replace_day(
            KR,
            day,
            [bars[item][offset] for item in items],
            [],
            listed_shares=dict.fromkeys(items, 1000),
        )
    AdjustedDailyBarStore(folder).replace(
        KR,
        {
            item: [AdjustedDay(day=day, bar=bar) for day, bar in zip(DAYS, series, strict=True)]
            for item, series in bars.items()
        },
    )
    index = IndexCloseStore(folder)
    index.update(KR, "KOSPI", {day: Decimal(2600) for day in DAYS})
    index.update(KR, "CD91", {day: Decimal("3.5") for day in DAYS})
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in items})
    return folder


@pytest.fixture
def experiment() -> Callable[..., Experiment]:
    """5일을 예측하는 작은 실험을 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def make(**overrides: object) -> Experiment:
        arguments = {
            "training_days": 30,
            "validation_days": 30,
            "universe": PartChoice("top_trading_value", {"days": 5, "size": 20}),
            "features": (
                PartChoice("momentum", {"days": 9, "skip_days": 1}),
                PartChoice("trading_value", {"days": 5}),
            ),
            "target": PartChoice("forward_return", {"horizon_days": 5}),
            "architecture": PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        }
        return Experiment(**(arguments | overrides))

    return make


@pytest.fixture
def settings() -> ResearchSettings:
    """비용이 없고 세 종목을 사는 작은 연구 설정.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    zero = Decimal(0)
    return ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000),
        gap_days=35,
        comparison_days=40,
        holding_count=3,
        tranche_count=2,
        calibrated_architectures=(),
    )
