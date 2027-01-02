"""3층(운용 층)의 입출력 값, 추상 클래스, 단순한 규칙 둘.

@doc: knowledge/semantic/design/Portfolio.md#11-운용-층
"""

import abc
import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from types import MappingProxyType
from typing import Any

from roboframework.market import require_decimal

from ._checks import require_real
from .base import ModelError, _call_implementation
from .hyperparameters import Hyperparameter
from .portfolio import TradeCosts

type SettingValue = str | float
type Settings = Mapping[str, SettingValue]

_PLACE = Decimal("0.000001")
_FULL_DAYS = 60


def _require_share(value: object, name: str) -> Decimal:
    share = require_decimal(value, name)
    if not 0 <= share <= 1:
        raise ValueError(f"{name} must be in [0, 1], got {share}")
    return share


def _require_mapping(value: object, name: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(value).__name__}")
    return value


def _checked_settings(
    settings: object, declared: tuple[Hyperparameter, ...], name: str
) -> Mapping[str, SettingValue]:
    """밝힌 이름만, 그 하이퍼파라미터의 check를 통과한 값만 받는다."""
    known = {item.name: item for item in declared}
    checked: dict[str, SettingValue] = {}
    for key, value in _require_mapping(settings, name).items():
        if key not in known:
            raise ValueError(f"{name} has the undeclared hyperparameter {key!r}")
        checked[key] = known[key].check(value)
    return MappingProxyType(checked)


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioInput:
    """운용 규칙이 보는 포트폴리오 하나.

    `report`는 그날의 명세(6.2)이고 아직 없으면 None이다. `surprise`는 놀람(11.1)의 평균과
    표준편차이고 예측을 쓰지 않거나 모르면 None이다.

    @doc: knowledge/semantic/design/Portfolio.md#111-받는-것
    """

    report: Mapping[str, Any] | None
    weight: Decimal
    settings: Settings
    hyperparameters: tuple[Hyperparameter, ...] = ()
    settings_locked_days: int = 0
    surprise: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        if self.report is not None:
            object.__setattr__(
                self, "report", MappingProxyType(dict(_require_mapping(self.report, "report")))
            )
        object.__setattr__(self, "weight", _require_share(self.weight, "weight"))
        declared = tuple(self.hyperparameters)
        object.__setattr__(self, "hyperparameters", declared)
        object.__setattr__(self, "settings", _checked_settings(self.settings, declared, "settings"))
        days = self.settings_locked_days
        if isinstance(days, bool) or not isinstance(days, int):
            raise TypeError(f"settings_locked_days must be int, got {type(days).__name__}")
        if days < 0:
            raise ValueError(f"settings_locked_days must not be negative, got {days}")
        if self.surprise is not None:
            mean, spread = self.surprise
            object.__setattr__(
                self,
                "surprise",
                (require_real(mean, "surprise mean"), require_real(spread, "surprise spread")),
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketState:
    """시장 상태 셋(11.1). 모르면 None이다.

    @doc: knowledge/semantic/design/Portfolio.md#111-받는-것
    """

    index_volatility: float | None = None
    trend: float | None = None
    average_correlation: float | None = None

    def __post_init__(self) -> None:
        for name in ("index_volatility", "trend", "average_correlation"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, require_real(value, name))


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationInputs:
    """운용 규칙이 t일 장이 끝난 뒤 받는 값.

    `portfolios`의 키는 부르는 쪽이 정한 이름이다. 결정을 돌려줄 때만 쓰고, 규칙은 이름으로 판단하지
    않는다(7절의 1). `equity`(원), `held_cash`(실제로 든 현금의 비중), `unbought`(못 산 몫의 비중)는
    계좌의 실제 상태이고 모르면 None이다.

    @doc: knowledge/semantic/design/Portfolio.md#111-받는-것
    """

    portfolios: Mapping[str, PortfolioInput]
    cash: Decimal
    market: MarketState
    risk_free: float
    costs: TradeCosts
    # 계좌의 실제 상태(I73). 상태 판 2의 정책만 읽는다. 모르면 None.
    equity: Decimal | None = None
    held_cash: Decimal | None = None
    unbought: Decimal | None = None

    def __post_init__(self) -> None:
        portfolios: dict[str, PortfolioInput] = {}
        for name, item in _require_mapping(self.portfolios, "portfolios").items():
            if not isinstance(name, str):
                raise TypeError(f"portfolio names must be str, got {type(name).__name__}")
            if not isinstance(item, PortfolioInput):
                raise TypeError(f"portfolios values must be PortfolioInput, got {type(item).__name__}")
            portfolios[name] = item
        if not portfolios:
            raise ValueError("portfolios must have at least one portfolio")
        object.__setattr__(self, "portfolios", MappingProxyType(portfolios))
        cash = _require_share(self.cash, "cash")
        total = sum((item.weight for item in portfolios.values()), cash)
        if total != 1:
            raise ValueError(f"weights and cash must sum to exactly 1, got {total}")
        if not isinstance(self.market, MarketState):
            raise TypeError(f"market must be MarketState, got {type(self.market).__name__}")
        object.__setattr__(self, "risk_free", require_real(self.risk_free, "risk_free"))
        if not isinstance(self.costs, TradeCosts):
            raise TypeError(f"costs must be TradeCosts, got {type(self.costs).__name__}")
        if self.equity is not None:
            equity = require_decimal(self.equity, "equity")
            if not equity > 0:
                raise ValueError(f"equity must be positive, got {equity}")
            object.__setattr__(self, "equity", equity)
        for name in ("held_cash", "unbought"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _require_share(value, name))


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationDecision:
    """포트폴리오마다 맡길 비중과 현금, 포트폴리오마다의 하이퍼파라미터 값.

    @doc: knowledge/semantic/design/Portfolio.md#112-내는-것
    """

    weights: Mapping[str, Decimal]
    cash: Decimal
    settings: Mapping[str, Settings]

    def __post_init__(self) -> None:
        weights = {
            name: _require_share(value, f"weight of {name}")
            for name, value in _require_mapping(self.weights, "weights").items()
        }
        object.__setattr__(self, "weights", MappingProxyType(weights))
        cash = _require_share(self.cash, "cash")
        total = sum(weights.values(), cash)
        if total != 1:
            raise ValueError(f"weights and cash must sum to exactly 1, got {total}")
        settings = {
            name: MappingProxyType(dict(_require_mapping(values, f"settings of {name}")))
            for name, values in _require_mapping(self.settings, "settings").items()
        }
        object.__setattr__(self, "settings", MappingProxyType(settings))

    @classmethod
    def from_shares(
        cls, shares: Mapping[str, float], settings: Mapping[str, Settings] | None = None
    ) -> "AllocationDecision":
        """float 비중을 소수 여섯째 자리에서 내리고, 남는 몫을 현금으로 둔다(11.2)."""
        weights = {}
        for name, value in _require_mapping(shares, "shares").items():
            number = require_real(value, f"share of {name}")
            if number < 0:
                raise ValueError(f"share of {name} must not be negative, got {number}")
            weights[name] = Decimal(repr(number)).quantize(_PLACE, rounding=ROUND_DOWN)
        total = sum(weights.values(), Decimal(0))
        if total > 1:
            raise ValueError(f"shares must not sum to more than 1, got {total}")
        return cls(weights=weights, cash=1 - total, settings=settings or {})


class AllocationRule(abc.ABC):
    """포트폴리오들과 현금에 돈을 나누고 하이퍼파라미터를 고르는 운용 규칙.

    @doc: knowledge/semantic/design/Portfolio.md#112-내는-것
    """

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """규칙의 이름."""

    def decide(self, inputs: AllocationInputs) -> AllocationDecision:
        """입력을 검사하고 _decide를 부른 뒤 결과를 검사한다. 고르지 않은 하이퍼파라미터는 지금 값이다."""
        if not isinstance(inputs, AllocationInputs):
            raise TypeError(f"inputs must be AllocationInputs, got {type(inputs).__name__}")
        decision = _call_implementation(self._decide, inputs)
        if not isinstance(decision, AllocationDecision):
            raise ModelError(f"result must be AllocationDecision, got {type(decision).__name__}")
        if set(decision.weights) != set(inputs.portfolios):
            raise ModelError("result must give a weight to every portfolio and no others")
        unknown = set(decision.settings) - set(inputs.portfolios)
        if unknown:
            raise ModelError(f"result has settings for unknown portfolios {sorted(unknown)}")
        settings: dict[str, Settings] = {}
        for name, item in inputs.portfolios.items():
            chosen = dict(item.settings)
            if item.settings_locked_days == 0:
                try:
                    chosen.update(
                        _checked_settings(
                            decision.settings.get(name, {}), item.hyperparameters, f"settings of {name}"
                        )
                    )
                except (TypeError, ValueError) as error:
                    raise ModelError(f"invalid settings: {error}") from error
            elif dict(decision.settings.get(name, item.settings)) != dict(item.settings):
                raise ModelError(f"settings of {name} cannot change for {item.settings_locked_days} days")
            settings[name] = MappingProxyType(chosen)
        return AllocationDecision(weights=decision.weights, cash=decision.cash, settings=settings)

    @abc.abstractmethod
    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        """구현이 채운다."""


def _require_cash_share(value: object) -> Decimal:
    share = _require_share(value, "cash_share")
    if share == 1:
        raise ValueError("cash_share must be less than 1")
    return share


class EqualWeightRule(AllocationRule):
    """포트폴리오 n개에 (1 − cash_share) ÷ n씩. 하이퍼파라미터는 지금 값 그대로다.

    @doc: knowledge/semantic/design/Portfolio.md#113-단순한-규칙-둘
    """

    def __init__(self, *, cash_share: Decimal = Decimal(0)) -> None:
        self._cash_share = _require_cash_share(cash_share)

    @property
    def name(self) -> str:
        """규칙의 이름."""
        return "equal_weight"

    @property
    def cash_share(self) -> Decimal:
        """현금 비중."""
        return self._cash_share

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        share = (1 - self._cash_share) / len(inputs.portfolios)
        return _decision(dict.fromkeys(inputs.portfolios, share))


class InverseVolatilityRule(AllocationRule):
    """(1 − cash_share) × (1 ÷ σ_k) ÷ Σ(1 ÷ σ_j). σ를 모르면 같은 비중의 몫이다.

    @doc: knowledge/semantic/design/Portfolio.md#113-단순한-규칙-둘
    """

    def __init__(self, *, cash_share: Decimal = Decimal(0)) -> None:
        self._cash_share = _require_cash_share(cash_share)

    @property
    def name(self) -> str:
        """규칙의 이름."""
        return "inverse_volatility"

    @property
    def cash_share(self) -> Decimal:
        """현금 비중."""
        return self._cash_share

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        budget = 1 - self._cash_share
        volatilities = {name: report_volatility(item.report) for name, item in inputs.portfolios.items()}
        known = {name: value for name, value in volatilities.items() if value is not None}
        unknown = [name for name in volatilities if name not in known]
        count = len(volatilities)
        # 모르는 포트폴리오는 같은 비중 규칙의 몫을 받고, 남은 예산을 아는 것들이 1/σ로 나눈다.
        shares = dict.fromkeys(unknown, budget / count)
        rest = budget - budget * len(unknown) / count
        inverse = {name: 1 / value for name, value in known.items()}
        total = math.fsum(inverse.values())
        for name, value in inverse.items():
            shares[name] = Decimal(repr(float(rest) * value / total)) if total else Decimal(0)
        return _decision(shares)


def report_volatility(report: Mapping[str, Any] | None) -> float | None:
    """운용 규칙이 쓰는 포트폴리오의 하루 변동성.

    고른 뒤가 60거래일 이상(`after_choice.all.day_count`)이면 `after_choice.recent_60.volatility`, 아니면
    `before_choice.recent_60.volatility`다. 없거나 0 이하이면 None이다.

    @doc: knowledge/semantic/design/Portfolio.md#113-단순한-규칙-둘
    """
    if report is None:
        return None
    # 명세의 기간마다 값은 창(all, recent_252, recent_60)마다 있고, 날 수도 창 안에 있다.
    after = report.get("after_choice") or {}
    after_days = (after.get("all") or {}).get("day_count", 0)
    period = "after_choice" if after_days >= _FULL_DAYS else "before_choice"
    section = report.get(period) or {}
    recent = section.get("recent_60") or {}
    value = recent.get("volatility")
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if value > 0 else None


def _decision(shares: Mapping[str, Decimal | float]) -> AllocationDecision:
    floored = {
        name: Decimal(repr(value) if isinstance(value, float) else value).quantize(
            _PLACE, rounding=ROUND_DOWN
        )
        for name, value in shares.items()
    }
    return AllocationDecision(
        weights=floored, cash=1 - sum(floored.values(), Decimal(0)), settings={}
    )


def limit_new_portfolio(
    decision: AllocationDecision,
    name: str | None = None,
    days_entered: int = 0,
    *,
    floor: Decimal = Decimal("0.15"),
    cap: Decimal = Decimal("0.25"),
    floor_days: int = 60,
) -> AllocationDecision:
    """시험 중인 새 후보의 비중을 3층의 결정 뒤에 자른다. 후보가 없으면 받은 결정 그대로.

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """
    if not isinstance(decision, AllocationDecision):
        raise TypeError(f"decision must be AllocationDecision, got {type(decision).__name__}")
    floor = _require_share(floor, "floor")
    cap = _require_share(cap, "cap")
    if floor > cap:
        raise ValueError(f"floor must not exceed cap, got {floor} > {cap}")
    for label, value in (("days_entered", days_entered), ("floor_days", floor_days)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{label} must be int, got {type(value).__name__}")
        if value < 0:
            raise ValueError(f"{label} must not be negative, got {value}")
    if name is None:
        return decision
    if name not in decision.weights:
        raise ValueError(f"{name!r} is not in the decision")
    weight = decision.weights[name]
    low = floor if days_entered < floor_days else Decimal(0)
    target = min(max(weight, low), cap).quantize(_PLACE, rounding=ROUND_DOWN)
    if target == weight:
        return decision
    others = {key: value for key, value in decision.weights.items() if key != name}
    cash = decision.cash
    if target < weight:
        spare = weight - target
        total = sum(others.values(), Decimal(0))
        if total > 0:
            others = {key: value + spare * value / total for key, value in others.items()}
        else:
            cash += spare
    else:
        need = target - weight
        pool = sum(others.values(), cash)
        others = {key: value - need * value / pool for key, value in others.items()}
        cash -= need * cash / pool
    weights = {key: value.quantize(_PLACE, rounding=ROUND_DOWN) for key, value in others.items()}
    weights[name] = target
    ordered = {key: weights[key] for key in decision.weights}
    return AllocationDecision(
        weights=ordered,
        cash=1 - sum(ordered.values(), Decimal(0)),
        settings=decision.settings,
    )
