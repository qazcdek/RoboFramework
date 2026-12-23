"""예측 표와 매매 정책이나 포트폴리오 전략을 묶어 정한 주기마다 다시 고르는 전략.

@doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
@doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, cast

from roboframework.features import (
    Feature,
    PartChoice,
    PartKind,
    compute_selected_features,
    find_part,
)
from roboframework.market import Currency, Instrument
from roboframework.models import (
    UNMEASURED_CONFIDENCE,
    DecisionReason,
    Forecast,
    Observation,
    PortfolioDecision,
    PortfolioInputs,
    PortfolioStrategy,
    Prediction,
    TargetWeights,
    TradeCosts,
    TradingPolicy,
)

from .base_universe import BASE_FEATURES, BASE_UNIVERSE
from .market_data import PastMarketData
from .predictions import PredictionTable
from .runner import Account, HoldingStrategy, Strategy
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


# 결정 시점에서 다시 돌릴 때 다시 쓰는 값의 수. 몫 하나가 한 그룹에서 보는 날보다 넉넉하다.
_CACHE_SIZE = 64


class PortfolioModelStrategy(HoldingStrategy):
    """정한 거래일마다 다 적어 둔 예측과 지금 보유로 포트폴리오 전략이 결정하게 하는 전략.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def __init__(
        self,
        *,
        predictions: PredictionTable,
        strategy: PortfolioStrategy,
        costs: TradeCosts,
        is_calibrated: bool,
        horizon_days: int,
        rebalance_days: int,
        offset: int = 0,
    ) -> None:
        if not isinstance(predictions, PredictionTable):
            raise TypeError(
                f"predictions must be PredictionTable, got {type(predictions).__name__}"
            )
        if not isinstance(strategy, PortfolioStrategy):
            raise TypeError(f"strategy must be PortfolioStrategy, got {type(strategy).__name__}")
        if not isinstance(costs, TradeCosts):
            raise TypeError(f"costs must be TradeCosts, got {type(costs).__name__}")
        if not isinstance(is_calibrated, bool):
            raise TypeError(f"is_calibrated must be bool, got {type(is_calibrated).__name__}")
        require_length(horizon_days, "horizon_days")
        require_length(rebalance_days, "rebalance_days")
        if offset not in range(rebalance_days):
            raise ValueError(f"offset must be from 0 to {rebalance_days - 1}, got {offset}")
        manifest = strategy.manifest
        self._features = strategy_feature_choices(manifest.features)
        self._feature_names = manifest.features
        self._uses_forecast = strategy.uses_forecast
        if self._uses_forecast:
            predicted, expected = predictions.prediction_name, manifest.prediction_name
            if predicted != expected:
                raise ValueError(f"table has {predicted}, strategy expects {expected}")
            if strategy.requires_calibrated and not is_calibrated:
                raise ValueError("strategy needs a calibrated forecast")
        self._predictions = predictions
        self._strategy = strategy
        self._costs = costs
        self._is_calibrated = is_calibrated
        self._horizon_days = horizon_days
        self._rebalance_days = rebalance_days
        self._offset = offset

    @property
    def strategy(self) -> PortfolioStrategy:
        """감싼 포트폴리오 전략."""
        return self._strategy

    def decide(self, market: PastMarketData, account: Account) -> PortfolioDecision:
        """바로 앞(그날 포함)의 고르는 날의 예측과 지금 보유로 결정한다."""
        day = find_choice_day(market.trading_days(), self._rebalance_days, self._offset)
        row = self._predictions.on(day)
        features: dict[Instrument, dict[str, float]] = {item: {} for item in row}
        if row and self._features:
            features = self._cached(
                ("features", market.origin, day),
                lambda: self._compute_features(PastMarketData(market, day), row.keys()),
            )
            # 통계량을 계산할 수 없는 종목은 그날 후보에서 뺀다.
            row = {item: value for item, value in row.items() if item in features}
        if not row:
            return _all_cash(market, account)
        as_of = market.as_of
        forecast = order = None
        if self._uses_forecast:
            forecast = Forecast(
                as_of=as_of,
                prediction_name=self._predictions.prediction_name,
                predictions={
                    instrument: Prediction(value=value, confidence=UNMEASURED_CONFIDENCE)
                    for instrument, value in row.items()
                },
            )
            if self._predictions.order is not None:
                order = {item: self._predictions.order[day][item] for item in row}
        return self._strategy.decide(
            PortfolioInputs(
                observation=Observation(as_of=as_of, features={item: features[item] for item in row}),
                forecast=forecast,
                order_scores=order,
                is_calibrated=self._is_calibrated,
                holdings=account.holdings,
                costs=self._costs,
                horizon_days=self._horizon_days,
                moving=account.moving,
                smallest_steps=_smallest_steps(
                    self._cached(
                        ("closes", market.origin, market.last_day),
                        lambda: _closes(market, row.keys()),
                    ),
                    account,
                    row.keys(),
                ),
            )
        )

    def trades_after(self, market: PastMarketData) -> bool:
        """고르는 날이면 참."""
        position = len(market.trading_days()) - 1
        return position % self._rebalance_days == self._offset

    def _cached(self, key: tuple, compute: Callable[[], Any]) -> Any:
        """같은 시세 원본(origin)과 날에서 계산한 값을 다시 쓴다. 결정 시점에서 여러 번 다시 돌릴 때 쓴다.

        origin이 같은 시세는 같은 날에 늘 같은 값을 주므로(4.3) 결과가 바뀌지 않는다.
        """
        cache = self.__dict__.setdefault("_cache", {})
        if key not in cache:
            if len(cache) >= _CACHE_SIZE:
                cache.pop(next(iter(cache)))
            cache[key] = compute()
        return cache[key]

    def _compute_features(
        self, past: PastMarketData, instruments: Iterable[Instrument]
    ) -> dict[Instrument, dict[str, float]]:
        """고르는 날까지의 시세로 전략이 밝힌 통계량을 계산한다. 계산할 수 없는 종목은 없다."""
        window = max(
            [find_part(PartKind.UNIVERSE, BASE_UNIVERSE.name).window(BASE_UNIVERSE.params)]
            + [find_part(PartKind.FEATURE, choice.name).window(choice.params) for choice in self._features]
        )
        trading_days = past.trading_days()[-window:]
        rows = compute_selected_features(
            trading_days,
            past.daily_series(window),
            [past.last_day],
            universe=BASE_UNIVERSE,
            features=self._features,
            horizon_days=self._horizon_days,
        )[past.last_day]
        return {
            item: {name: float(rows[item][name]) for name in self._feature_names}
            for item in instruments
            if item in rows
        }


def strategy_feature_choices(names: Sequence[str]) -> tuple[PartChoice, ...]:
    """전략이 밝힌 통계량의 이름마다 백테스트가 계산할 부품. 기본 지표 넷에서 찾는다.

    찾을 수 없는 이름이면 ValueError다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """
    known = {
        cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params): choice
        for choice in BASE_FEATURES
    }
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(
            f"strategy needs features {unknown} that the backtest cannot compute; "
            f"it can compute {sorted(known)}"
        )
    return tuple(known[name] for name in names)


def _closes(market: PastMarketData, candidates: Iterable[Instrument]) -> dict[Instrument, Decimal]:
    """후보마다 그날 종가. 거래가 없던 후보는 없다."""
    quotes = market.quotes(market.last_day)
    return {
        item: quote.bar.close
        for item in candidates
        if (quote := quotes.get(item)) is not None and quote.bar is not None
    }


def _smallest_steps(
    closes: Mapping[Instrument, Decimal], account: Account, candidates: Iterable[Instrument]
) -> dict[Instrument, Decimal]:
    """보유와 후보마다 가장 작은 걸음. 그날 종가가 없는 후보는 건너뛰기 기준이다."""
    prices = dict(account.prices)
    for instrument in candidates:
        if instrument not in prices and instrument in closes:
            prices[instrument] = closes[instrument]
    steps = {item: account.smallest_step(price) for item, price in prices.items()}
    for instrument in candidates:
        steps.setdefault(instrument, account.skip_threshold)
    return steps


def _all_cash(market: PastMarketData, account: Account) -> PortfolioDecision:
    """종목군이 없던 날: 예측이 없는 보유는 모두 판다."""
    held = [item for item, weight in account.holdings.weights.items() if weight > 0]
    return PortfolioDecision(
        target=TargetWeights(as_of=market.as_of, weights={}, cash={Currency.KRW: Decimal(1)}),
        kept=frozenset(),
        moving={},
        reasons=dict.fromkeys(held, DecisionReason.SELL),
    )


def find_choice_day(trading_days: Sequence[date], rebalance_days: int, offset: int = 0) -> date:
    """마지막 거래일에 쓸 고르는 날. 번호가 offset인 거래일부터 rebalance_days마다 고른다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    position = len(trading_days) - 1
    if position < offset:
        raise ValueError(f"no choice is made before trading day number {offset}")
    return trading_days[position - (position - offset) % rebalance_days]
