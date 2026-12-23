"""통계량 테스트가 함께 쓰는 거래일, 종목, 일별 자료 준비물.

@doc: knowledge/semantic/design/Features.md#7-테스트
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import DailySeries
from roboframework.market import AssetClass, Instrument, Market


@pytest.fixture
def trading_days() -> list[date]:
    """거래일 200개.

    @doc: knowledge/semantic/design/Features.md#7-테스트
    """
    return [date(2024, 1, 1) + timedelta(days=offset) for offset in range(200)]


@pytest.fixture
def make_stock() -> Callable[[int], Instrument]:
    """번호로 국내 주식을 만드는 함수.

    @doc: knowledge/semantic/design/Features.md#7-테스트
    """

    def make(number: int) -> Instrument:
        return Instrument(
            market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
        )

    return make


@pytest.fixture
def make_series(trading_days: list[date]) -> Callable[..., DailySeries]:
    """첫 거래일부터의 종가로 일별 자료를 만드는 함수. 종가가 None이면 거래가 없던 날이다.

    @doc: knowledge/semantic/design/Features.md#7-테스트
    """

    def make(
        closes: Sequence[int | None],
        volume: int = 1000,
        factors: Mapping[int, Fraction] | None = None,
        first: int = 0,
    ) -> DailySeries:
        return DailySeries(
            days=trading_days[first : first + len(closes)],
            closes=[None if close is None else Decimal(close) for close in closes],
            volumes=[None if close is None else Decimal(volume) for close in closes],
            share_factors=[
                (factors or {}).get(first + offset, Fraction(1)) for offset in range(len(closes))
            ],
        )

    return make
