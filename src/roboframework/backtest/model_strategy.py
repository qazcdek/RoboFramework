"""예측 표와 매매 정책이나 포트폴리오 전략을 묶어 정한 주기마다 다시 고르는 전략.

@doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
@doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
"""

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, cast

from roboframework.features import (
    Feature,
    FeatureValue,
    FloatSequence,
    PartChoice,
    PartKind,
    compute_selected_features,
    find_part,
)
from roboframework.features.beta_parts import BETA_DAYS, BETA_INDEX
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

from roboframework.models.portfolio_candidates import MIN_VARIANCE_DAYS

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


# 기본 지표 넷 말고 전략이 밝힐 수 있는 통계량: KOSPI200에 대한 252일 베타(전략 G, Portfolio.md 13.3)와
# 252일의 일수익률 흐름(전략 D, Portfolio.md 13.7).
# 창이 253일과 273일이라 그만큼 앞의 시세가 있어야 값이 나온다.
# @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
STRATEGY_FEATURES = (
    PartChoice("beta", {"days": BETA_DAYS, "index": BETA_INDEX}),
    PartChoice("return_path", {"days": MIN_VARIANCE_DAYS}),
)
# 결정 시점에서 다시 돌릴 때 다시 쓰는 값의 수. 몫 하나가 한 그룹에서 보는 날보다 넉넉하다.
_CACHE_SIZE = 64
_SHARED_FEATURE_DAYS = 320


class _SharedPortfolioInputs:
    def __init__(self) -> None:
        self.features: OrderedDict[tuple, Any] = OrderedDict()
        self.series_key: tuple | None = None
        self.series: Any = None

    def selected_features(self, key: tuple, compute: Callable[[], Any]) -> Any:
        if key not in self.features:
            self.features[key] = compute()
            if len(self.features) > _SHARED_FEATURE_DAYS:
                self.features.popitem(last=False)
        self.features.move_to_end(key)
        return self.features[key]

    def daily_series(self, past: PastMarketData, window: int) -> Any:
        key = past.origin, past.last_day, window
        if key != self.series_key:
            self.series = past.daily_series(window)
            self.series_key = key
        return self.series


_SHARED_INPUTS: ContextVar[_SharedPortfolioInputs | None] = ContextVar("portfolio_inputs", default=None)


@contextmanager
def reuse_portfolio_inputs() -> Iterator[None]:
    """같은 2층 확인 작업 안에서 시세와 특성 계산을 재사용한다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    token = _SHARED_INPUTS.set(_SharedPortfolioInputs())
    try:
        yield
    finally:
        _SHARED_INPUTS.reset(token)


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
        expanded_day: date | None = None,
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
        self._feature_key = tuple(choice.sort_key for choice in self._features)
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
        self._expanded_day = expanded_day

    @property
    def strategy(self) -> PortfolioStrategy:
        """감싼 포트폴리오 전략."""
        return self._strategy

    def decide(self, market: PastMarketData, account: Account) -> PortfolioDecision:
        """바로 앞(그날 포함)의 고르는 날의 예측과 지금 보유로 결정한다."""
        day = find_choice_day(market.trading_days(), self._rebalance_days, self._offset)
        row = self._predictions.on(day)
        features: dict[Instrument, dict[str, FeatureValue]] = {item: {} for item in row}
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
                halted=_halted(market, account),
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

    @property
    def history_days(self) -> int:
        """통계량을 계산하려면 고르는 날까지 있어야 하는 거래일 수(종목군과 통계량의 창 가운데 큰 것)."""
        return max(
            [find_part(PartKind.UNIVERSE, BASE_UNIVERSE.name).window(BASE_UNIVERSE.params)]
            + [find_part(PartKind.FEATURE, choice.name).window(choice.params) for choice in self._features]
        )

    def countable(self, market: PastMarketData, day: date) -> int:
        """그날 고른다면 예측과 전략의 통계량이 모두 있는 종목의 수. 창이 덜 찼으면 0이다."""
        row = self._predictions.days.get(day) or {}
        past = PastMarketData(market, day)
        if not row or len(past.trading_days()) < self.history_days:
            return 0
        return len(self._compute_features(past, row.keys())) if self._features else len(row)

    @property
    def needs_long_history(self) -> bool:
        """기본 지표 넷 밖의 통계량(베타, 일수익률 흐름)을 쓰는지. 그 창이 차기 전에는 전략이 아무것도 들지 못한다."""
        return any(choice not in BASE_FEATURES for choice in self._features)

    @property
    def index_names(self) -> tuple[str, ...]:
        """통계량이 밝힌 지수의 이름. 기본 지표만 쓰면 비어 있다."""
        names: list[str] = []
        for choice in self._features:
            part = find_part(PartKind.FEATURE, choice.name)
            for name in getattr(part, "indexes", lambda params: ())(choice.params):
                if name not in names:
                    names.append(name)
        return tuple(names)

    def _compute_features(
        self, past: PastMarketData, instruments: Iterable[Instrument]
    ) -> dict[Instrument, dict[str, FeatureValue]]:
        """고르는 날까지의 시세로 전략이 밝힌 통계량을 계산한다. 계산할 수 없는 종목은 없다.

        숫자 하나인 값은 float로 바꾸고, 여러 날의 흐름(return_path)은 바꾸지 않고 그대로 넘긴다.
        """
        requested = tuple(instruments)
        held = requested if past.last_day == self._expanded_day else None
        shared = _SHARED_INPUTS.get()

        def select() -> Any:
            window = self.history_days
            trading_days = past.trading_days()[-window:]
            names = self.index_names
            indexes = (
                {name: past.named_index_closes(name, trading_days[0], past.last_day) for name in names}
                if names
                else None
            )
            return compute_selected_features(
                trading_days,
                past.daily_series(window) if shared is None else shared.daily_series(past, window),
                [past.last_day],
                universe=BASE_UNIVERSE,
                features=self._features,
                horizon_days=self._horizon_days,
                indexes=indexes,
                held_by_day={past.last_day: held} if held is not None else None,
            )[past.last_day]

        # 장기간 수익률 경로는 종목마다 큰 배열을 담으므로 공유 캐시에 쌓지 않는다.
        if shared is None or any(choice.name == "return_path" for choice in self._features):
            rows = select()
        else:
            key = past.origin, past.last_day, self._horizon_days, self._feature_key, held
            rows = shared.selected_features(key, select)
        return {
            item: {name: _plain_value(rows[item][name]) for name in self._feature_names}
            for item in requested
            if item in rows
        }


def _plain_value(value: FeatureValue) -> FeatureValue:
    """숫자 하나면 float, 여러 날의 흐름(FloatSequence)이면 바꾸지 않고 그대로."""
    if isinstance(value, FloatSequence):
        return value
    return float(value)


def strategy_feature_choices(names: Sequence[str]) -> tuple[PartChoice, ...]:
    """전략이 밝힌 통계량의 이름마다 백테스트가 계산할 부품. 기본 지표 넷과 STRATEGY_FEATURES에서 찾는다.

    찾을 수 없는 이름이면 ValueError다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """
    known = {
        cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params): choice
        for choice in (*BASE_FEATURES, *STRATEGY_FEATURES)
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


def _halted(market: PastMarketData, account: Account) -> frozenset[Instrument]:
    """결정하는 날 거래가 없던 보유 종목. 폐지된 보유는 실행기가 먼저 현금으로 바꿔 여기에 없다."""
    if not account.shares:
        return frozenset()
    quotes = market.quotes(market.last_day)
    return frozenset(
        item for item in account.shares if (quote := quotes.get(item)) is None or quote.bar is None
    )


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
