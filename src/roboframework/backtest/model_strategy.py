"""예측 모델과 매매 정책을 묶어 정한 주기마다 다시 고르는 전략.

@doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal

from roboframework.features import FEATURE_WINDOW, compute_features
from roboframework.market import Currency
from roboframework.models import Observation, PredictionModel, TargetWeights, TradingPolicy

from .market_data import PastMarketData
from .runner import Strategy
from .splits import require_length

DEFAULT_REBALANCE_DAYS = 20


class ModelStrategy(Strategy):
    """정한 거래일마다 종목군 전체를 예측하고 정책으로 목표 비중을 고르는 전략.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """

    def __init__(
        self,
        *,
        model: PredictionModel,
        policy: TradingPolicy,
        rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    ) -> None:
        if not isinstance(model, PredictionModel):
            raise TypeError(f"model must be PredictionModel, got {type(model).__name__}")
        if not isinstance(policy, TradingPolicy):
            raise TypeError(f"policy must be TradingPolicy, got {type(policy).__name__}")
        require_length(rebalance_days, "rebalance_days")
        predicted, expected = model.manifest.prediction_name, policy.manifest.prediction_name
        if predicted != expected:
            raise ValueError(f"model predicts {predicted}, policy expects {expected}")
        self._model = model
        self._policy = policy
        self._rebalance_days = rebalance_days
        self._last_choice: tuple[object, date, TargetWeights] | None = None

    def decide(self, market: PastMarketData) -> TargetWeights:
        """바로 앞(그날 포함)의 고르는 날에 정한 목표 비중을 낸다."""
        days = market.trading_days()
        chosen_day = days[len(days) - 1 - self._days_since_choice(market)]
        target = self._recall(market, chosen_day)
        if target is None:
            target = self._choose(PastMarketData(market, chosen_day))
            self._last_choice = (market.origin, chosen_day, target)
        return replace(target, as_of=market.as_of)

    def trades_after(self, market: PastMarketData) -> bool:
        """고르는 날이면 참."""
        return self._days_since_choice(market) == 0

    def _days_since_choice(self, market: PastMarketData) -> int:
        return (len(market.trading_days()) - 1) % self._rebalance_days

    def _recall(self, market: PastMarketData, chosen_day: date) -> TargetWeights | None:
        # 날짜만 보면 같은 객체를 다른 시세에 다시 쓸 때 앞 시세의 비중이 나온다.
        if self._last_choice is None:
            return None
        origin, day, target = self._last_choice
        return target if origin is market.origin and day == chosen_day else None

    def _choose(self, market: PastMarketData) -> TargetWeights:
        day = market.last_day
        universe = compute_features(
            market.trading_days()[-FEATURE_WINDOW:],
            market.daily_series(FEATURE_WINDOW),
            [day],
            rates=market.risk_free_rates(1),
        )[day]
        if not universe:
            return TargetWeights(as_of=market.as_of, weights={}, cash={Currency.KRW: Decimal(1)})
        # 일부만 넣으면 종목군 안의 순위가 달라져 오류 없이 다른 예측이 나온다.
        observation = Observation(as_of=market.as_of, features=universe)
        return self._policy.decide(observation, self._model.predict(observation))
