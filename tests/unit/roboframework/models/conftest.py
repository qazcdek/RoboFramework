"""투자 모델 단위 테스트가 함께 쓰는 종목, 시각, 설명서 준비물.

@doc: knowledge/semantic/design/Models.md#9-테스트
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from roboframework.market import AssetClass, BarInterval, Instrument, Market
from roboframework.models import (
    DataRequirement,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
)


@pytest.fixture
def kr_stock() -> Instrument:
    """국내 주식 종목.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)


@pytest.fixture
def kr_etf() -> Instrument:
    """국내 ETF 종목.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)


@pytest.fixture
def us_stock() -> Instrument:
    """미국 주식 종목.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)


@pytest.fixture
def as_of() -> datetime:
    """통계량의 기준 시각.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return datetime(2025, 3, 4, 6, 30, tzinfo=UTC)


@pytest.fixture
def make_manifest() -> Callable[..., ModelManifest]:
    """기본값에서 일부 필드만 바꾼 설명서를 만드는 함수.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """

    def make(**overrides: Any) -> ModelManifest:
        fields: dict[str, Any] = {
            "name": "momentum-kr",
            "version": "1.0.0",
            "kind": ModelKind.PREDICTION,
            "features": ("return_20d", "volume_ratio_5d"),
            "prediction_name": "forward_return_5d",
            "markets": frozenset({Market.KR}),
            "asset_classes": frozenset({AssetClass.STOCK, AssetClass.ETF}),
            "holding_period": HoldingPeriod(minimum=timedelta(days=1), maximum=timedelta(days=10)),
            "data": (DataRequirement(market=Market.KR, interval=BarInterval.DAY, lookback=60),),
        }
        fields.update(overrides)
        return ModelManifest(**fields)

    return make
