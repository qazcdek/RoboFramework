"""포트폴리오 전략의 입출력 값과 추상 클래스, 옛 매매 정책을 감싸는 전략.

@doc: knowledge/semantic/design/Portfolio.md#2-전략이-받는-것과-내는-것
"""

import abc
import copy
import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from roboframework.market import Instrument, require_decimal

from ._checks import require_real
from .base import (
    ModelError,
    TradingPolicy,
    _call_implementation,
    _check_observation,
    _checked_manifest,
)
from .hyperparameters import Hyperparameter
from .manifest import ModelKind, ModelManifest
from .values import Forecast, Observation, TargetWeights


class Moving(enum.StrEnum):
    """며칠에 나눠 옮기는 중인 종목의 표시.

    @doc: knowledge/semantic/design/Portfolio.md#41-옮기는-중인-종목
    """

    BUYING = "buying"
    REDUCING = "reducing"
    SELLING = "selling"


class DecisionReason(enum.StrEnum):
    """종목마다 오늘 정한 것의 이유.

    @doc: knowledge/semantic/design/Portfolio.md#22-내는-것-portfoliodecision
    """

    NEW = "new"
    KEEP = "keep"
    ADD = "add"
    REDUCE = "reduce"
    SWITCH = "switch"
    SELL = "sell"


def _require_mapping(value: object, name: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(value).__name__}")
    return value


def _require_instrument(value: object, name: str) -> Instrument:
    if not isinstance(value, Instrument):
        raise TypeError(f"{name} keys must be Instrument, got {type(value).__name__}")
    return value


def _require_share(value: object, name: str) -> Decimal:
    share = require_decimal(value, name)
    if not 0 <= share <= 1:
        raise ValueError(f"{name} must be in [0, 1], got {share}")
    return share


def _require_rate(value: object, name: str) -> float:
    rate = require_real(value, name)
    if not 0 <= rate < 1:
        raise ValueError(f"{name} must be in [0, 1), got {value}")
    return rate


@dataclass(frozen=True, slots=True, kw_only=True)
class HeldWeights:
    """지금 종목마다의 비중과 원화 현금 비중. 합은 정확히 1이다.

    @doc: knowledge/semantic/design/Portfolio.md#21-받는-것-portfolioinputs
    """

    weights: Mapping[Instrument, Decimal]
    cash: Decimal

    def __post_init__(self) -> None:
        weights: dict[Instrument, Decimal] = {}
        for instrument, weight in _require_mapping(self.weights, "weights").items():
            _require_instrument(instrument, "weights")
            weights[instrument] = _require_share(weight, f"weight of {instrument.symbol}")
        cash = _require_share(self.cash, "cash")
        total = sum(weights.values(), cash)
        if total != 1:
            raise ValueError(f"sum of weights and cash must be exactly 1, got {total}")
        object.__setattr__(self, "weights", MappingProxyType(weights))


@dataclass(frozen=True, slots=True, kw_only=True)
class TradeCosts:
    """거래 금액에 대한 사는 비용과 파는 비용(세금 포함)의 비율.

    @doc: knowledge/semantic/design/Portfolio.md#21-받는-것-portfolioinputs
    """

    buy: float
    sell: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "buy", _require_rate(self.buy, "buy"))
        object.__setattr__(self, "sell", _require_rate(self.sell, "sell"))

    @property
    def round_trip(self) -> float:
        """왕복 비용 c = 사는 비용 + 파는 비용."""
        return self.buy + self.sell


@dataclass(frozen=True, slots=True, kw_only=True)
class ForecastErrors:
    """예측의 표준오차를 시장의 몫과 종목의 몫으로 나눠 담은 값.

    @doc: knowledge/semantic/design/Portfolio.md#21-받는-것-portfolioinputs
    """

    market: float
    stocks: Mapping[Instrument, float]

    def __post_init__(self) -> None:
        market = require_real(self.market, "market")
        if market < 0:
            raise ValueError(f"market must not be negative, got {market}")
        object.__setattr__(self, "market", market)
        stocks: dict[Instrument, float] = {}
        for instrument, error in _require_mapping(self.stocks, "stocks").items():
            _require_instrument(instrument, "stocks")
            value = require_real(error, f"error of {instrument.symbol}")
            if value < 0:
                raise ValueError(f"error of {instrument.symbol} must not be negative, got {value}")
            stocks[instrument] = value
        object.__setattr__(self, "stocks", MappingProxyType(stocks))


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioInputs:
    """포트폴리오 전략이 t일 장이 끝난 뒤 받는 값.

    @doc: knowledge/semantic/design/Portfolio.md#21-받는-것-portfolioinputs
    """

    observation: Observation
    forecast: Forecast | None
    is_calibrated: bool
    holdings: HeldWeights
    costs: TradeCosts
    horizon_days: int
    order_scores: Mapping[Instrument, float] | None = None
    errors: ForecastErrors | None = None
    moving: Mapping[Instrument, Moving] = field(default_factory=dict)
    smallest_steps: Mapping[Instrument, Decimal] = field(default_factory=dict)
    # 그날 거래가 없던(정지한) 보유 종목. 부르는 쪽이 채우고, 비면 지금과 같다(13.8).
    halted: frozenset[Instrument] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.observation, Observation):
            raise TypeError(
                f"observation must be Observation, got {type(self.observation).__name__}"
            )
        self._check_forecast()
        if not isinstance(self.is_calibrated, bool):
            raise TypeError(f"is_calibrated must be bool, got {type(self.is_calibrated).__name__}")
        for name, expected in (("holdings", HeldWeights), ("costs", TradeCosts)):
            if not isinstance(getattr(self, name), expected):
                raise TypeError(f"{name} must be {expected.__name__}")
        if self.errors is not None and not isinstance(self.errors, ForecastErrors):
            raise TypeError(f"errors must be ForecastErrors, got {type(self.errors).__name__}")
        if isinstance(self.horizon_days, bool) or not isinstance(self.horizon_days, int):
            raise TypeError(f"horizon_days must be int, got {type(self.horizon_days).__name__}")
        if self.horizon_days < 1:
            raise ValueError(f"horizon_days must be at least 1, got {self.horizon_days}")
        moving: dict[Instrument, Moving] = {}
        for instrument, mark in _require_mapping(self.moving, "moving").items():
            _require_instrument(instrument, "moving")
            if not isinstance(mark, Moving):
                raise TypeError(f"moving values must be Moving, got {type(mark).__name__}")
            moving[instrument] = mark
        object.__setattr__(self, "moving", MappingProxyType(moving))
        steps: dict[Instrument, Decimal] = {}
        for instrument, step in _require_mapping(self.smallest_steps, "smallest_steps").items():
            _require_instrument(instrument, "smallest_steps")
            steps[instrument] = _require_share(step, f"smallest step of {instrument.symbol}")
        object.__setattr__(self, "smallest_steps", MappingProxyType(steps))
        if not isinstance(self.halted, frozenset):
            raise TypeError(f"halted must be frozenset, got {type(self.halted).__name__}")
        for instrument in self.halted:
            _require_instrument(instrument, "halted")

    def _check_forecast(self) -> None:
        forecast = self.forecast
        if forecast is not None:
            if not isinstance(forecast, Forecast):
                raise TypeError(f"forecast must be Forecast, got {type(forecast).__name__}")
            if forecast.as_of != self.observation.as_of:
                raise ValueError("forecast.as_of must equal observation.as_of")
        if self.order_scores is None:
            return
        scores: dict[Instrument, float] = {}
        for instrument, score in _require_mapping(self.order_scores, "order_scores").items():
            _require_instrument(instrument, "order_scores")
            scores[instrument] = require_real(score, f"order score of {instrument.symbol}")
        if forecast is None:
            raise ValueError("order_scores needs a forecast")
        if set(scores) != set(forecast.predictions):
            raise ValueError("order_scores must cover exactly the forecast instruments")
        object.__setattr__(self, "order_scores", MappingProxyType(scores))

    def smallest_step(self, instrument: Instrument) -> Decimal:
        """종목의 가장 작은 걸음. 주지 않은 종목은 0이다."""
        return self.smallest_steps.get(instrument, Decimal(0))


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioDecision:
    """포트폴리오 전략이 낸 목표 비중과 그대로 둘 종목, 옮기는 중인 종목, 이유.

    @doc: knowledge/semantic/design/Portfolio.md#22-내는-것-portfoliodecision
    """

    target: TargetWeights
    kept: frozenset[Instrument]
    moving: Mapping[Instrument, Moving]
    reasons: Mapping[Instrument, DecisionReason]

    def __post_init__(self) -> None:
        if not isinstance(self.target, TargetWeights):
            raise TypeError(f"target must be TargetWeights, got {type(self.target).__name__}")
        kept = frozenset(self.kept)
        for instrument in kept:
            _require_instrument(instrument, "kept")
            if instrument not in self.target.weights:
                raise ValueError(f"kept {instrument.symbol} must be in target")
        object.__setattr__(self, "kept", kept)
        for name, expected in (("moving", Moving), ("reasons", DecisionReason)):
            copied = {}
            for instrument, value in _require_mapping(getattr(self, name), name).items():
                _require_instrument(instrument, name)
                if not isinstance(value, expected):
                    raise TypeError(f"{name} values must be {expected.__name__}")
                copied[instrument] = value
            object.__setattr__(self, name, MappingProxyType(copied))


type SettingValue = str | float


class PortfolioStrategy(abc.ABC):
    """예측과 지금 보유를 받아 종목과 비중을 정하는 포트폴리오 전략.

    @doc: knowledge/semantic/design/Portfolio.md#24-공개-메서드와-검사
    """

    @property
    @abc.abstractmethod
    def manifest(self) -> ModelManifest:
        """이 전략의 설명서. kind는 ModelKind.POLICY다."""

    @property
    @abc.abstractmethod
    def uses_forecast(self) -> bool:
        """예측을 받으면 참. 거짓이면 forecast는 None이어야 한다."""

    @property
    def requires_calibrated(self) -> bool:
        """크기를 맞춘 예측만 받으면 참."""
        return False

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """이 전략이 밝히는 하이퍼파라미터. 기본은 없음이다."""
        return ()

    @property
    def settings(self) -> Mapping[str, SettingValue]:
        """하이퍼파라미터마다 지금 쓰는 값. 고르지 않은 것은 기본값이다."""
        chosen = getattr(self, "_chosen_settings", {})
        return MappingProxyType(
            {item.name: chosen.get(item.name, item.default) for item in self.hyperparameters}
        )

    def with_settings(self, settings: Mapping[str, SettingValue]) -> "PortfolioStrategy":
        """준 하이퍼파라미터만 바꾼 새 전략을 돌려준다. 이 전략은 바뀌지 않는다."""
        declared = {item.name: item for item in self.hyperparameters}
        chosen = dict(self.settings)
        for name, value in _require_mapping(settings, "settings").items():
            if name not in declared:
                raise ValueError(f"unknown hyperparameter {name!r}")
            chosen[name] = declared[name].check(value)
        result = copy.copy(self)
        result._chosen_settings = MappingProxyType(chosen)
        return result

    def decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        """입력을 검사하고 _decide를 부른 뒤 결과를 검사한다."""
        if not isinstance(inputs, PortfolioInputs):
            raise TypeError(f"inputs must be PortfolioInputs, got {type(inputs).__name__}")
        manifest = _checked_manifest(self, ModelKind.POLICY)
        _check_observation(manifest, inputs.observation)
        self._check_inputs(manifest, inputs)
        decision = _call_implementation(self._decide, inputs)
        _check_decision(decision, inputs)
        return decision

    def _check_inputs(self, manifest: ModelManifest, inputs: PortfolioInputs) -> None:
        uses_forecast = _call_implementation(lambda: self.uses_forecast)
        if not uses_forecast:
            if inputs.forecast is not None:
                raise ValueError("this strategy does not use a forecast; pass None")
        else:
            if inputs.forecast is None:
                raise ValueError("this strategy needs a forecast")
            TradingPolicy._check_forecast(manifest, inputs.observation, inputs.forecast)
            if _call_implementation(lambda: self.requires_calibrated) and not inputs.is_calibrated:
                raise ValueError("this strategy needs a calibrated forecast")
        for instrument in inputs.holdings.weights:
            if instrument.market not in manifest.markets:
                raise ValueError(f"{instrument.symbol}: market {instrument.market} is not a target")

    @abc.abstractmethod
    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        """구현이 채운다. Decimal 비중으로 결정을 돌려준다."""


def _check_decision(decision: object, inputs: PortfolioInputs) -> None:
    if not isinstance(decision, PortfolioDecision):
        raise ModelError(f"result must be PortfolioDecision, got {type(decision).__name__}")
    held = {item: weight for item, weight in inputs.holdings.weights.items() if weight > 0}
    target = decision.target
    if target.as_of != inputs.observation.as_of:
        raise ModelError("target.as_of must equal observation.as_of")
    known = set(inputs.observation.features) | set(held)
    for instrument in target.weights:
        if instrument not in known:
            raise ModelError(f"target has an unknown instrument: {instrument.symbol}")
    for instrument in decision.kept:
        if instrument not in held or target.weights[instrument] != held[instrument]:
            raise ModelError(f"kept {instrument.symbol} must stay at its held weight")
    for instrument in decision.moving:
        if instrument not in held and instrument not in target.weights:
            raise ModelError(f"moving {instrument.symbol} is neither held nor in target")


class TradingPolicyStrategy(PortfolioStrategy):
    """지금 보유를 보지 않는 옛 매매 정책을 포트폴리오 전략으로 감싼다.

    @doc: knowledge/semantic/design/Portfolio.md#23-tradingpolicy에서-바뀌는-것
    """

    def __init__(self, policy: TradingPolicy) -> None:
        if not isinstance(policy, TradingPolicy):
            raise TypeError(f"policy must be TradingPolicy, got {type(policy).__name__}")
        self._policy = policy

    @property
    def policy(self) -> TradingPolicy:
        """감싼 정책."""
        return self._policy

    @property
    def manifest(self) -> ModelManifest:
        """감싼 정책의 설명서."""
        return self._policy.manifest

    @property
    def uses_forecast(self) -> bool:
        """옛 정책은 늘 예측을 받는다."""
        return True

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        # 공개 메서드가 예측이 있는지 이미 검사했다.
        target = self._policy.decide(inputs.observation, inputs.forecast)  # type: ignore[arg-type]
        held = {item: weight for item, weight in inputs.holdings.weights.items() if weight > 0}
        reasons: dict[Instrument, DecisionReason] = {}
        for instrument in set(held) | set(target.weights):
            reason = _compare(
                held.get(instrument, Decimal(0)), target.weights.get(instrument, Decimal(0))
            )
            if reason is not None:
                reasons[instrument] = reason
        return PortfolioDecision(target=target, kept=frozenset(), moving={}, reasons=reasons)


def _compare(held: Decimal, target: Decimal) -> DecisionReason | None:
    if held == 0:
        return DecisionReason.NEW if target > 0 else None
    if target == 0:
        return DecisionReason.SELL
    if target > held:
        return DecisionReason.ADD
    if target < held:
        return DecisionReason.REDUCE
    return DecisionReason.KEEP

