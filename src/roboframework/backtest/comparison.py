"""기준 바구니, 시장 영향을 뺀 성과, 우연의 기준.

@doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
"""

import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from roboframework.allocation import ZeroCostModel
from roboframework.features import DailySeries
from roboframework.market import AssetClass, Currency, Instrument
from roboframework.models import TargetWeights

from .market_data import DailyMarketData, PastMarketData
from .metrics import daily_returns, require_annualization
from .model_strategy import find_choice_day
from .runner import Strategy, run_backtest
from .splits import require_length

BENCHMARK_SIZE = 200
_BENCHMARK_REBALANCE_DAYS = 20
BENCHMARK_VALUE_DAYS = 60
# 종목이 200개여도 주식 수를 정수로 자른 영향이 보이지 않는 큰돈이다.
BENCHMARK_CASH = Decimal(10**13)
_WEIGHT_UNIT = Decimal("1e-12")
# 이보다 작은 표준편차는 반올림 오차로 본다.
_NO_VARIATION = 1e-12
_MIN_DAYS = 3
# 252일로 잰 연 Sharpe의 오차가 약 1이다.
_MIN_SCORE_DEVIATION = 1.0
_CHANCE_CONFIDENCE = 0.95


class EqualWeightStrategy(Strategy):
    """정한 주기마다 정한 방법으로 고른 종목을 같은 비중으로 담는 전략.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """

    def __init__(
        self,
        choose: Callable[[PastMarketData], Sequence[Instrument]],
        *,
        rebalance_days: int,
        offset: int = 0,
    ) -> None:
        self._choose = choose
        self._offset = offset
        self._rebalance_days = rebalance_days

    def decide(self, market: PastMarketData) -> TargetWeights:
        """바로 앞(그날 포함)의 고르는 날에 고른 종목의 같은 비중."""
        day = self._choice_day(market)
        members = self._choose(PastMarketData(market, day))
        weights: dict[Instrument, Decimal] = {}
        if members:
            share = (Decimal(1) / len(members)).quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
            weights = dict.fromkeys(members, share)
        cash = 1 - sum(weights.values(), Decimal(0))
        return TargetWeights(as_of=market.as_of, weights=weights, cash={Currency.KRW: cash})

    def trades_after(self, market: PastMarketData) -> bool:
        """고르는 날이면 참."""
        return self._choice_day(market) == market.last_day

    def _choice_day(self, market: PastMarketData) -> date:
        return find_choice_day(market.trading_days(), self._rebalance_days, self._offset)


def run_benchmark(data: DailyMarketData, start: date, end: date) -> Mapping[date, float]:
    """거래대금 상위 200종목을 같은 비중으로 담은 바구니의 날짜별 수익률.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    result = run_backtest(
        data=data,
        strategy=EqualWeightStrategy(
            choose_largest, rebalance_days=_BENCHMARK_REBALANCE_DAYS
        ),
        start=start,
        end=end,
        initial_cash=BENCHMARK_CASH,
        cost_model=ZeroCostModel(),
        skip_threshold=Decimal(0),
    )
    return daily_returns(result.records, initial_equity=result.initial_equity)


def adjusted_sharpe(
    returns: Mapping[date, float], benchmark: Mapping[date, float], *, annualization: int = 252
) -> float:
    """수익률에서 바구니를 따라 움직인 몫을 빼고 남은 것의 연 Sharpe.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    require_annualization(annualization)
    if returns.keys() != benchmark.keys():
        raise ValueError("returns and benchmark must have the same days")
    if len(returns) < _MIN_DAYS:
        raise ValueError(f"need at least {_MIN_DAYS} days, got {len(returns)}")
    own = list(returns.values())
    market = [benchmark[day] for day in returns]
    own_mean, market_mean = statistics.fmean(own), statistics.fmean(market)
    y = [value - own_mean for value in own]
    x = [value - market_mean for value in market]
    xx = math.sumprod(x, x)
    moves = math.sqrt(xx / len(x)) > _NO_VARIATION
    beta = math.sumprod(x, y) / xx if moves else 0.0
    residuals = [b - beta * a for a, b in zip(x, y, strict=True)]
    deviation = math.sqrt(math.sumprod(residuals, residuals) / (len(own) - 2))
    if deviation <= _NO_VARIATION:
        return 0.0
    alpha = own_mean - beta * market_mean
    return alpha / deviation * math.sqrt(annualization)


def chance_threshold(trial_count: int, scores: Sequence[float]) -> float:
    """실력 없는 실험만 trial_count번 했을 때 가장 좋은 것이 넘을 확률이 5%인 값.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    require_length(trial_count, "trial_count")
    spread = statistics.stdev(scores) if len(scores) > 1 else 0.0
    quantile = statistics.NormalDist().inv_cdf(_CHANCE_CONFIDENCE ** (1 / trial_count))
    return max(_MIN_SCORE_DEVIATION, spread) * quantile


def choose_largest(market: PastMarketData) -> list[Instrument]:
    """마지막 날 거래가 있던 주식 가운데 평균 거래대금이 큰 200개.

    @doc: knowledge/semantic/design/Backtest.md#67-시장-영향을-뺀-성과
    """
    values = {
        instrument: _trading_value(item)
        for instrument, item in market.daily_series(BENCHMARK_VALUE_DAYS).items()
        if instrument.asset_class is AssetClass.STOCK
        and item.days[-1] == market.last_day
        and item.closes[-1] is not None
    }
    ordered = sorted(values, key=lambda item: (-values[item], item.symbol))
    return ordered[:BENCHMARK_SIZE]


def _trading_value(series: DailySeries) -> float:
    # 날 수로 나누지 않아도 순서는 평균과 같다.
    return math.fsum(
        close * volume
        for close, volume in zip(series.closes, series.volumes, strict=True)
        if close is not None and volume is not None
    )
