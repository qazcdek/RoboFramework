"""실험과 나란히 보는 손쉬운 방법들의 성과.

@doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from roboframework.features import MAX_STALE_DAYS, PartChoice, compute_selected_features
from roboframework.market import Currency, Instrument
from roboframework.models import TargetWeights

from .comparison import (
    BENCHMARK_CASH,
    BENCHMARK_SIZE,
    BENCHMARK_VALUE_DAYS,
    EqualWeightStrategy,
    adjusted_sharpe,
    choose_largest,
)
from .market_data import PastMarketData
from .metrics import (
    DailyRecord,
    PerformanceMetrics,
    compute_metrics,
    daily_returns,
    excess_correlation,
    excess_returns,
)
from .research import ResearchSettings
from .runner import BacktestResult, run_tranches
from .tranches import TrancheSchedule

_VOLATILITY_DAYS = 60
_VOLATILITY = PartChoice("volatility", {"days": _VOLATILITY_DAYS})
_UNIVERSE = PartChoice(
    "top_trading_value", {"days": BENCHMARK_VALUE_DAYS, "size": BENCHMARK_SIZE}
)
_WEIGHT_UNIT = Decimal("1e-12")
# 첫 일수익률의 기준 가격을 찾는 날까지 든다.
_WINDOW = _VOLATILITY_DAYS + MAX_STALE_DAYS + 1


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferencePerformance:
    """견줄 기준 하나의 성과와, 실험의 초과수익과 얼마나 같이 움직이는지.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """

    total_return: float
    metrics: PerformanceMetrics
    adjusted_sharpe: float
    excess_correlation: float | None
    blocked_buy_count: int
    blocked_sell_count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class References:
    """같은 기간의 KOSPI, 같은 비중 200종목, 변동성이 낮은 종목.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """

    kospi: ReferencePerformance
    equal_weight: ReferencePerformance
    low_volatility: ReferencePerformance


def run_references(
    data: PastMarketData,
    settings: ResearchSettings,
    backtest: BacktestResult,
    *,
    schedule: TrancheSchedule,
    benchmark: Mapping[date, float],
) -> References:
    """실험의 백테스트와 같은 기간, 같은 고르는 날, 같은 비용으로 실행한 견줄 기준 셋.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """

    def run(
        choose: Callable[[PastMarketData], Sequence[Instrument]],
        cash: Decimal,
        skip_threshold: Decimal,
    ) -> ReferencePerformance:
        result = run_tranches(
            data=data,
            strategies=[
                EqualWeightStrategy(choose, rebalance_days=schedule.horizon_days, offset=offset)
                for offset in schedule.offsets
            ],
            start=backtest.records[0].day,
            end=backtest.records[-1].day,
            initial_cash=cash,
            cost_model=settings.cost_model,
            skip_threshold=skip_threshold,
            annualization=settings.annualization,
            fill=settings.fills()[0],
        )
        return measure(
            result.records,
            result.initial_equity,
            result.metrics,
            blocked=(result.blocked_buy_count, result.blocked_sell_count),
        )

    def measure(
        records: Sequence[DailyRecord],
        initial_equity: Decimal,
        metrics: PerformanceMetrics,
        *,
        blocked: tuple[int, int] = (0, 0),
    ) -> ReferencePerformance:
        index = backtest.initial_index
        return ReferencePerformance(
            total_return=float(records[-1].equity / initial_equity - 1),
            metrics=metrics,
            adjusted_sharpe=adjusted_sharpe(
                daily_returns(records, initial_equity=initial_equity),
                benchmark,
                annualization=settings.annualization,
            ),
            excess_correlation=excess_correlation(
                own, excess_returns(records, initial_equity=initial_equity, initial_index=index)
            ),
            blocked_buy_count=blocked[0],
            blocked_sell_count=blocked[1],
        )

    own = excess_returns(
        backtest.records,
        initial_equity=backtest.initial_equity,
        initial_index=backtest.initial_index,
    )
    # 지수를 그대로 들고 있는 전략으로 보면 다른 기준과 같은 지표로 잴 수 있다.
    kospi = [
        replace(
            record,
            equity=record.index_value,
            cash=Decimal(0),
            buy_amount=Decimal(0),
            sell_amount=Decimal(0),
            weights={},
        )
        for record in backtest.records
    ]
    return References(
        kospi=measure(
            kospi,
            backtest.initial_index,
            compute_metrics(
                kospi,
                initial_equity=backtest.initial_index,
                initial_index=backtest.initial_index,
                annualization=settings.annualization,
            ),
        ),
        # 종목마다의 목표가 0.5%뿐이라, 설정의 기준을 쓰면 새로 고른 종목도 사지 않는다.
        equal_weight=run(choose_largest, BENCHMARK_CASH, Decimal(0)),
        low_volatility=run(
            lambda market: _least_volatile(market, settings.holding_count),
            settings.initial_cash,
            settings.skip_threshold,
        ),
    )


class InverseVolatilityStrategy(EqualWeightStrategy):
    """정한 주기마다 거래대금 상위 200종목을 60일 변동성의 역수에 비례해 담는 전략.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """

    def __init__(self, *, rebalance_days: int, offset: int = 0) -> None:
        super().__init__(choose_largest, rebalance_days=rebalance_days, offset=offset)

    def decide(self, market: PastMarketData) -> TargetWeights:
        """바로 앞(그날 포함)의 고르는 날의 변동성으로 나눈 비중."""
        volatility = _volatilities(PastMarketData(market, self._choice_day(market)))
        inverse = {item: 1 / volatility[item] for item in sorted(volatility, key=lambda item: item.symbol) if volatility[item] > 0}
        total = math.fsum(inverse.values())
        weights = {
            item: Decimal(repr(value / total)).quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
            for item, value in inverse.items()
        }
        cash = 1 - sum(weights.values(), Decimal(0))
        return TargetWeights(as_of=market.as_of, weights=weights, cash={Currency.KRW: cash})


def _least_volatile(market: PastMarketData, count: int) -> list[Instrument]:
    volatility = _volatilities(market)
    return sorted(volatility, key=lambda item: (volatility[item], item.symbol))[:count]


def _volatilities(market: PastMarketData) -> dict[Instrument, float]:
    day = market.last_day
    rows = compute_selected_features(
        market.trading_days()[-_WINDOW:],
        market.daily_series(_WINDOW),
        [day],
        universe=_UNIVERSE,
        features=(_VOLATILITY,),
        horizon_days=1,
    )[day]
    return {instrument: float(next(iter(row.values()))) for instrument, row in rows.items()}
