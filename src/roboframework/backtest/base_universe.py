"""실험의 종목군이 기본 종목군과 얼마나 겹치는지 잰다.

@doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
"""

import statistics
from bisect import bisect_left
from collections.abc import Collection, Mapping, Sequence
from datetime import date

from roboframework.features import (
    FEATURE_WINDOW,
    MOMENTUM_DAYS,
    RECENT_DAYS,
    TRADING_VALUE_DAYS,
    UNIVERSE_SIZE,
    VOLATILITY_DAYS,
    PartChoice,
    compute_selected_features,
)
from roboframework.market import Instrument

from .market_data import PastMarketData

# 이보다 덜 겹치면 다른 종목들을 놓고 고른 실험으로 본다.
MIN_UNIVERSE_SHARE = 0.98
BASE_UNIVERSE = PartChoice("top_trading_value", {"days": TRADING_VALUE_DAYS, "size": UNIVERSE_SIZE})
BASE_FEATURES = (
    PartChoice("momentum", {"days": MOMENTUM_DAYS, "skip_days": RECENT_DAYS}),
    PartChoice("momentum", {"days": RECENT_DAYS, "skip_days": 0}),
    PartChoice("trading_value", {"days": TRADING_VALUE_DAYS}),
    PartChoice("volatility", {"days": VOLATILITY_DAYS}),
)


def find_base_universes(
    data: PastMarketData, days: Sequence[date]
) -> Mapping[date, Collection[Instrument]]:
    """이른 날부터인 날마다의 기본 종목군.

    @doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
    """
    past = PastMarketData(data, days[-1])
    trading_days = past.trading_days()
    length = len(trading_days) - bisect_left(trading_days, days[0]) + FEATURE_WINDOW - 1
    rows = compute_selected_features(
        trading_days[-length:],
        past.daily_series(length),
        days,
        universe=BASE_UNIVERSE,
        features=BASE_FEATURES,
        horizon_days=1,
    )
    return {day: row.keys() for day, row in rows.items()}


def measure_universe_share(
    universes: Mapping[date, Collection[Instrument]],
    base: Mapping[date, Collection[Instrument]],
) -> float | None:
    """날마다 겹치는 종목의 비율의 평균. 기본 종목군이 있는 날이 없으면 None.

    @doc: knowledge/semantic/design/Backtest.md#69-기본-종목군과-겹치는-비율
    """
    shares = [
        len(set(universe) & set(base[day])) / max(len(universe), len(base[day]))
        for day, universe in universes.items()
        if base[day]
    ]
    return statistics.fmean(shares) if shares else None
