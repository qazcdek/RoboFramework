"""기본 종목군과 겹치는 비율: 손으로 센 값, 경계, 기본 실험.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta

import pytest

from roboframework.backtest import PastMarketData, run_walk_forward
from roboframework.backtest.base_universe import find_base_universes, measure_universe_share
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Instrument, Market

DAY = date(2026, 1, 5)
ITEMS = [
    Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
    for number in range(8)
]


def test_share_is_counted_against_the_larger_universe() -> None:
    """날마다 큰 쪽으로 나누고, 기본 종목군이 빈 날은 뺀다.

    @doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
    """
    second, third, fourth = (DAY + timedelta(days=offset) for offset in (1, 2, 3))
    universes = {DAY: ITEMS[:4], second: ITEMS[:2], third: ITEMS, fourth: []}
    base = {DAY: ITEMS[1:5], second: ITEMS[:4], third: [], fourth: ITEMS[:4]}
    assert measure_universe_share(universes, base) == pytest.approx((3 / 4 + 2 / 4 + 0) / 3)
    assert measure_universe_share({third: ITEMS}, base) is None


def test_stock_without_a_long_history_is_not_in_the_base(
    market_data: Callable, random_walk: Callable
) -> None:
    """기본 통계량을 계산할 수 없는 종목은 빠지고, 이력이 모자란 날은 빈다.

    @doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
    """
    prices = random_walk(4, 200)
    young = list(prices)[0]
    prices[young][:100] = [None] * 100
    source = market_data(prices)
    data = PastMarketData(source, source.days[-1])
    days = [source.days[position] for position in (50, 150)]
    base = find_base_universes(data, days)
    assert set(base[days[0]]) == set()
    assert set(base[days[1]]) == set(prices) - {young}
    assert max(source.requested) == days[1]


def test_change_is_marked_beyond_two_percent(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """기본 통계량만 쓰면 1이고, 종목군을 줄이면 표시한다. 정확히 98%는 표시하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
    """
    source = market_data(random_walk(10, 600))

    def call(**changes: object) -> list:
        result = run_walk_forward(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(**changes),
            settings=settings(gap_days=170),
        )
        return list(result.folds)

    # 기본 통계량은 이력이 127일 있어야 하므로 그보다 이른 구간에는 값이 없다.
    folds = call()
    assert folds[0].base_universe_share is None
    for item in folds[4:]:
        assert item.base_universe_share == 1
        assert item.is_universe_changed is False
    for item in call(universe=PartChoice("top_trading_value", {"days": 5, "size": 9}))[4:]:
        assert item.base_universe_share == pytest.approx(0.9)
        assert item.is_universe_changed is True
    assert replace(item, base_universe_share=0.98).is_universe_changed is False
    assert replace(item, base_universe_share=0.9799).is_universe_changed is True
    assert replace(item, base_universe_share=None).is_universe_changed is False
