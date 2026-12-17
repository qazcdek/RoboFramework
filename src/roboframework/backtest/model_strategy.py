"""예측 표와 매매 정책을 묶어 정한 주기마다 다시 고르는 전략.

@doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal

from roboframework.market import Currency
from roboframework.models import (
    UNMEASURED_CONFIDENCE,
    Forecast,
    Observation,
    Prediction,
    TargetWeights,
    TradingPolicy,
)

from .market_data import PastMarketData
from .predictions import PredictionTable
from .runner import Strategy
from .splits import require_length


class ModelStrategy(Strategy):
    """정한 거래일마다 다 적어 둔 예측과 정책으로 목표 비중을 고르는 전략.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """

    def __init__(
        self,
        *,
        predictions: PredictionTable,
        policy: TradingPolicy,
        rebalance_days: int,
        offset: int = 0,
    ) -> None:
        if not isinstance(predictions, PredictionTable):
            raise TypeError(
                f"predictions must be PredictionTable, got {type(predictions).__name__}"
            )
        if not isinstance(policy, TradingPolicy):
            raise TypeError(f"policy must be TradingPolicy, got {type(policy).__name__}")
        require_length(rebalance_days, "rebalance_days")
        if offset not in range(rebalance_days):
            raise ValueError(f"offset must be from 0 to {rebalance_days - 1}, got {offset}")
        predicted, expected = predictions.prediction_name, policy.manifest.prediction_name
        if predicted != expected:
            raise ValueError(f"table has {predicted}, policy expects {expected}")
        if policy.manifest.features:
            raise ValueError("policy must not need features: a prediction table has none")
        self._predictions = predictions
        self._policy = policy
        self._rebalance_days = rebalance_days
        self._offset = offset

    def decide(self, market: PastMarketData) -> TargetWeights:
        """바로 앞(그날 포함)의 고르는 날의 예측으로 목표 비중을 낸다."""
        day = self._choice_day(market)
        row = self._predictions.on(day)
        if not row:
            return TargetWeights(as_of=market.as_of, weights={}, cash={Currency.KRW: Decimal(1)})
        chosen_at = PastMarketData(market, day).as_of
        target = self._policy.decide(
            Observation(as_of=chosen_at, features={instrument: {} for instrument in row}),
            Forecast(
                as_of=chosen_at,
                prediction_name=self._predictions.prediction_name,
                predictions={
                    instrument: Prediction(value=value, confidence=UNMEASURED_CONFIDENCE)
                    for instrument, value in row.items()
                },
            ),
        )
        return replace(target, as_of=market.as_of)

    def trades_after(self, market: PastMarketData) -> bool:
        """고르는 날이면 참."""
        position = len(market.trading_days()) - 1
        return position % self._rebalance_days == self._offset

    def _choice_day(self, market: PastMarketData) -> date:
        return find_choice_day(market.trading_days(), self._rebalance_days, self._offset)


def find_choice_day(trading_days: Sequence[date], rebalance_days: int, offset: int = 0) -> date:
    """마지막 거래일에 쓸 고르는 날. 번호가 offset인 거래일부터 rebalance_days마다 고른다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    position = len(trading_days) - 1
    if position < offset:
        raise ValueError(f"no choice is made before trading day number {offset}")
    return trading_days[position - (position - offset) % rebalance_days]
