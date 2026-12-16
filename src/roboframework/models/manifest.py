"""투자 모델 설명서 타입.

@doc: knowledge/semantic/design/Models.md#6-설명서
"""

import enum
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType

from roboframework.market import AssetClass, BarInterval, Currency, Market, require_aware

from ._checks import require_name, require_real, to_tuple

_MODEL_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
_VERSION_PATTERN = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def _require_type(value: object, expected: type, name: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")


class ModelKind(enum.StrEnum):
    """모델 종류.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    PREDICTION = "prediction"
    POLICY = "policy"


@dataclass(frozen=True, slots=True, kw_only=True)
class Period:
    """start 이상 end 미만의 기간.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        require_aware(self.start, "start")
        require_aware(self.end, "end")
        if self.start >= self.end:
            raise ValueError("start must be earlier than end")

    def overlaps(self, other: "Period") -> bool:
        """두 기간이 겹치면 참."""
        _require_type(other, Period, "other")
        return self.start < other.end and other.start < self.end

    def contains(self, other: "Period") -> bool:
        """other가 이 기간 안에 들면 참."""
        _require_type(other, Period, "other")
        return self.start <= other.start and other.end <= self.end


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldingPeriod:
    """모델이 종목을 보유하려는 시간의 범위.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    minimum: timedelta
    maximum: timedelta

    def __post_init__(self) -> None:
        for name in ("minimum", "maximum"):
            value = getattr(self, name)
            _require_type(value, timedelta, name)
            if value <= timedelta(0):
                raise ValueError(f"{name} must be positive, got {value}")
            if value.microseconds:
                raise ValueError(f"{name} must be whole seconds, got {value}")
        if self.minimum > self.maximum:
            raise ValueError("minimum must not exceed maximum")


@dataclass(frozen=True, slots=True, kw_only=True)
class DataRequirement:
    """모델이 필요한 시장과 봉 주기, 봉 개수.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    market: Market
    interval: BarInterval
    lookback: int

    def __post_init__(self) -> None:
        _require_type(self.market, Market, "market")
        _require_type(self.interval, BarInterval, "interval")
        if isinstance(self.lookback, bool) or not isinstance(self.lookback, int):
            raise TypeError(f"lookback must be int, got {type(self.lookback).__name__}")
        if self.lookback < 1:
            raise ValueError(f"lookback must be at least 1, got {self.lookback}")


class EvaluationSplit(enum.StrEnum):
    """성과 기록이 난 구간의 종류.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    TRAINING = "training"
    VALIDATION = "validation"
    HOLDOUT = "holdout"
    PAPER = "paper"


@dataclass(frozen=True, slots=True, kw_only=True)
class Evaluation:
    """한 구간의 성과 기록.

    @doc: knowledge/semantic/design/Models.md#61-구성-타입
    """

    split: EvaluationSplit
    period: Period
    metrics: Mapping[str, float]

    def __post_init__(self) -> None:
        _require_type(self.split, EvaluationSplit, "split")
        _require_type(self.period, Period, "period")
        _require_type(self.metrics, Mapping, "metrics")
        copied = {
            require_name(metric, "metric name"): require_real(value, f"metric {metric}")
            for metric, value in self.metrics.items()
        }
        if not copied:
            raise ValueError("metrics must not be empty")
        object.__setattr__(self, "metrics", MappingProxyType(copied))


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelManifest:
    """투자 모델 하나의 설명서.

    @doc: knowledge/semantic/design/Models.md#62-modelmanifest
    """

    name: str
    version: str
    kind: ModelKind
    features: tuple[str, ...]
    prediction_name: str
    base_currency: Currency | None = None
    markets: frozenset[Market]
    asset_classes: frozenset[AssetClass]
    holding_period: HoldingPeriod
    data: tuple[DataRequirement, ...]
    training_period: Period | None = None
    evaluations: tuple[Evaluation, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        self._check_identity()
        features = tuple(require_name(f, "feature") for f in to_tuple(self.features, "features"))
        if len(set(features)) != len(features):
            raise ValueError("features must not repeat")
        object.__setattr__(self, "features", features)
        require_name(self.prediction_name, "prediction_name")
        self._check_base_currency()
        object.__setattr__(self, "markets", _to_set(self.markets, Market, "markets"))
        object.__setattr__(
            self, "asset_classes", _to_set(self.asset_classes, AssetClass, "asset_classes")
        )
        _require_type(self.holding_period, HoldingPeriod, "holding_period")
        data = _to_items(self.data, DataRequirement, "data")
        if len({(item.market, item.interval) for item in data}) != len(data):
            raise ValueError("data must not repeat the same market and interval")
        object.__setattr__(self, "data", data)
        if self.training_period is not None:
            _require_type(self.training_period, Period, "training_period")
        evaluations = _to_items(self.evaluations, Evaluation, "evaluations")
        object.__setattr__(self, "evaluations", evaluations)
        self._check_evaluation_periods()

    def _check_identity(self) -> None:
        _require_type(self.name, str, "name")
        if not _MODEL_NAME_PATTERN.fullmatch(self.name):
            raise ValueError(f"name must match [a-z0-9][a-z0-9_-]*, got {self.name!r}")
        _require_type(self.version, str, "version")
        if not _VERSION_PATTERN.fullmatch(self.version):
            raise ValueError(f"version must be MAJOR.MINOR.PATCH, got {self.version!r}")
        _require_type(self.kind, ModelKind, "kind")
        _require_type(self.description, str, "description")

    def _check_base_currency(self) -> None:
        # 기준 통화는 decide가 비중을 Decimal로 바꿀 때 남는 몫을 받는 현금 통화라 정책에만 있다.
        if self.base_currency is not None:
            _require_type(self.base_currency, Currency, "base_currency")
        if self.kind is ModelKind.POLICY and self.base_currency is None:
            raise ValueError("policy manifest must have base_currency")
        if self.kind is ModelKind.PREDICTION and self.base_currency is not None:
            raise ValueError("prediction manifest must not have base_currency")

    def _check_evaluation_periods(self) -> None:
        training = self.training_period
        validations = [e.period for e in self.evaluations if e.split is EvaluationSplit.VALIDATION]
        for evaluation in self.evaluations:
            period = evaluation.period
            if evaluation.split is EvaluationSplit.TRAINING:
                if training is None or not training.contains(period):
                    raise ValueError("training evaluation must lie within training_period")
                continue
            if training is not None and training.overlaps(period):
                raise ValueError(f"{evaluation.split} evaluation must not overlap training_period")
            if evaluation.split is EvaluationSplit.HOLDOUT and any(
                period.overlaps(validation) for validation in validations
            ):
                raise ValueError("holdout evaluation must not overlap validation evaluations")


def _to_items(value: object, expected: type, name: str) -> tuple:
    items = to_tuple(value, name)
    for item in items:
        _require_type(item, expected, f"{name} item")
    return items


def _to_set(value: object, expected: type, name: str) -> frozenset:
    items = frozenset(_to_items(value, expected, name))
    if not items:
        raise ValueError(f"{name} must not be empty")
    return items
