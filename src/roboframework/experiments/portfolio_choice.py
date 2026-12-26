"""견줄 포트폴리오 전략과 그 값을 적은 전략 파일, 전략 시도의 이름.

@doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
"""

import hashlib
import inspect
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType

from roboframework.models import (
    PORTFOLIO_RULES_VERSION,
    CostAwareTopEqualStrategy,
    ForecastSizeWeightStrategy,
    InverseVolatilityTopStrategy,
    LowBetaStrategy,
    LowVolatilityStrategy,
    MarketWideStrategy,
    MinimumVarianceStrategy,
    PortfolioStrategy,
    SlowTradeStrategy,
)

CHOICE_FORMAT = "roboframework.portfolio-choice"
TRIAL_FORMAT = "roboframework.portfolio-trial"
_FORMAT_VERSION = 1
_KEYS = {"format", "format_version", "strategy", "parameters", "settings"}
_ID = re.compile(r"[0-9a-f]{64}")
# 전략 파일의 이름과, 만들 때 정하는 값마다의 타입. horizon_days는 예측에서 정한다.
_STRATEGIES: dict[str, tuple[type[PortfolioStrategy], dict[str, type]]] = {
    "cost_aware_top_equal": (CostAwareTopEqualStrategy, {"slots": int}),
    "low_volatility": (LowVolatilityStrategy, {"slots": int}),
    "market_wide": (MarketWideStrategy, {}),
    "forecast_size": (ForecastSizeWeightStrategy, {"slots": int, "cap": Decimal}),
    "top_inverse_volatility": (InverseVolatilityTopStrategy, {"slots": int, "cap": Decimal}),
    "low_beta": (LowBetaStrategy, {"slots": int}),
    "slow_trade": (SlowTradeStrategy, {"slots": int, "cap": Decimal}),
    "min_variance": (MinimumVarianceStrategy, {"floor": Decimal, "cap": Decimal}),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioChoice:
    """견줄 전략 하나: 전략의 이름, 만들 때 정하는 값, 하이퍼파라미터의 값.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """

    strategy: str
    parameters: Mapping[str, int | str] = MappingProxyType({})
    settings: Mapping[str, str | float] = MappingProxyType({})

    def __post_init__(self) -> None:
        if not isinstance(self.strategy, str):
            raise TypeError(f"strategy must be str, got {type(self.strategy).__name__}")
        if self.strategy not in _STRATEGIES:
            raise ValueError(f"strategy must be one of {sorted(_STRATEGIES)}, got {self.strategy!r}")
        for name in ("parameters", "settings"):
            value = getattr(self, name)
            if not isinstance(value, Mapping):
                raise TypeError(f"{name} must be a mapping, got {type(value).__name__}")
            object.__setattr__(self, name, MappingProxyType(dict(sorted(value.items()))))
        # 틀린 값은 시도로 적기 전에 알린다. 하이퍼파라미터는 전략이 검사한다.
        self.build(1)

    @property
    def id(self) -> str:
        """전략 파일의 내용으로 계산한 64자 16진수."""
        return _digest(self.to_document())

    def build(self, horizon_days: int) -> PortfolioStrategy:
        """예측 기간을 넣어 전략을 만들고 하이퍼파라미터의 값을 넣는다."""
        kind, types = _STRATEGIES[self.strategy]
        unknown = set(self.parameters) - set(types)
        if unknown:
            raise ValueError(f"{self.strategy} has no parameters {sorted(unknown)}")
        arguments = {name: _convert(value, types[name], name) for name, value in self.parameters.items()}
        return kind(horizon_days=horizon_days, **arguments).with_settings(self.settings)

    def resolved(self) -> dict[str, object]:
        """적지 않은 값까지 채우고 비율의 적는 법을 맞춘 전략. 같은 전략이면 적은 법과 관계없이 같다.

        @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
        """
        kind, types = _STRATEGIES[self.strategy]
        defaults = inspect.signature(kind).parameters
        parameters = {
            name: _convert(self.parameters[name], types[name], name) if name in self.parameters else defaults[name].default
            for name in types
        }
        return {
            "strategy": self.strategy,
            "parameters": {name: _same_text(value) for name, value in sorted(parameters.items())},
            "settings": {name: _same_text(value) for name, value in sorted(self.build(1).settings.items())},
        }

    def to_document(self) -> dict[str, object]:
        """전략 파일의 JSON 값."""
        return {
            "format": CHOICE_FORMAT,
            "format_version": _FORMAT_VERSION,
            "strategy": self.strategy,
            "parameters": dict(self.parameters),
            "settings": dict(self.settings),
        }

    @classmethod
    def from_document(cls, document: object) -> "PortfolioChoice":
        """JSON 값에서 만든다. 모르는 키나 빠진 키, 틀린 판이면 ValueError."""
        if not isinstance(document, Mapping):
            raise ValueError(f"a portfolio choice must be an object, got {type(document).__name__}")
        if set(document) != _KEYS:
            raise ValueError(f"a portfolio choice must have keys {sorted(_KEYS)}, got {sorted(document)}")
        if (document["format"], document["format_version"]) != (CHOICE_FORMAT, _FORMAT_VERSION):
            raise ValueError(
                f"unknown format {document['format']!r} version {document['format_version']!r}"
            )
        try:
            return cls(
                strategy=document["strategy"],
                parameters=document["parameters"],
                settings=document["settings"],
            )
        except TypeError as error:
            raise ValueError(str(error)) from error


def choice_from_resolved(document: Mapping[str, object]) -> PortfolioChoice:
    """PortfolioChoice.resolved의 값(모두 글)에서 전략을 되만든다. 다시 푼 값이 준 것과 같지 않으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    try:
        strategy, parameters, settings = (document[name] for name in ("strategy", "parameters", "settings"))
        types = _STRATEGIES[strategy][1]  # type: ignore[index]
        choice = PortfolioChoice(
            strategy=strategy,  # type: ignore[arg-type]
            parameters={name: int(value) if types.get(name) is int else value for name, value in parameters.items()},  # type: ignore[attr-defined]
        )
        # 하이퍼파라미터는 글로 정하는 것과 수로 정하는 것이 있다. 기본값의 타입으로 가른다.
        defaults = choice.build(1).settings
        choice = replace(
            choice,
            settings={
                name: value if isinstance(defaults.get(name), str) else float(value)
                for name, value in settings.items()  # type: ignore[attr-defined]
            },
        )
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"the values of a portfolio cannot be read: {error!r}") from error
    if choice.resolved() != {"strategy": strategy, "parameters": parameters, "settings": settings}:
        raise ValueError(f"the values of {strategy} mean something else now")
    return choice


def read_choice(path: str | os.PathLike[str]) -> PortfolioChoice:
    """전략 파일을 읽는다. 내용이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not JSON: {error}") from error
    return PortfolioChoice.from_document(document)


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioTrial:
    """전략 시도 하나: 예측을 빌려 온 시도와 그 실험 ID, 견줄 전략.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """

    number: int
    experiment_id: str
    choice: PortfolioChoice
    rules_version: int = PORTFOLIO_RULES_VERSION

    def __post_init__(self) -> None:
        require_rules_version(self.rules_version)
        if isinstance(self.number, bool) or not isinstance(self.number, int):
            raise TypeError(f"number must be int, got {type(self.number).__name__}")
        if not (isinstance(self.experiment_id, str) and _ID.fullmatch(self.experiment_id)):
            raise ValueError(f"experiment_id must be 64 hex digits, got {self.experiment_id!r}")
        if not isinstance(self.choice, PortfolioChoice):
            raise TypeError(f"choice must be PortfolioChoice, got {type(self.choice).__name__}")

    @property
    def id(self) -> str:
        """예측의 실험 ID, 전략 파일, 규칙의 판으로 계산한 64자 16진수. 시도 번호는 보지 않는다."""
        return _digest(
            with_rules_version(
                {"format": TRIAL_FORMAT, "predictions": self.experiment_id, "choice": self.choice.id},
                self.rules_version,
            )
        )

    def to_document(self) -> dict[str, object]:
        """시도 기록에 실험 대신 적을 값."""
        return {
            "format": TRIAL_FORMAT,
            "format_version": _FORMAT_VERSION,
            "predictions": {"number": self.number, "experiment_id": self.experiment_id},
            "choice": self.choice.to_document(),
            "rules_version": self.rules_version,
        }


def is_trial_document(document: Mapping[str, object]) -> bool:
    """시도 기록의 실험 칸이 전략 시도이면 참.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    return document.get("format") == TRIAL_FORMAT


def rules_version_of(document: Mapping[str, object]) -> int:
    """전략 시도나 운용 시도의 기록에 적힌 2층 규칙의 판. 판이 없는 옛 기록은 1이다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    value = document.get("rules_version", 1)
    require_rules_version(value)
    return int(value)  # type: ignore[arg-type]


def require_rules_version(value: object) -> None:
    """규칙의 판은 1 이상의 정수다. 아니면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"rules_version must be a positive integer, got {value!r}")


def with_rules_version(content: Mapping[str, object], version: int) -> dict[str, object]:
    """ID를 계산할 내용. 판 1은 판이 생기기 전과 같은 ID가 되도록 판을 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    return dict(content) if version == 1 else {**content, "rules_version": version}


def _convert(value: object, kind: type, name: str) -> object:
    if kind is Decimal:
        # 비율은 float로 받으면 끝수가 생겨 문자열로 받는다.
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a decimal string, got {type(value).__name__}")
        try:
            return Decimal(value)
        except InvalidOperation as error:
            raise ValueError(f"{name} must be a decimal string, got {value!r}") from error
    return value


def _same_text(value: object) -> object:
    """같은 수면 같은 글이 되게 한다(0.10과 0.1). 글은 그대로다."""
    if isinstance(value, bool | str):
        return value
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)  # type: ignore[arg-type]
    return format(number.normalize(), "f")


def _digest(content: Mapping[str, object]) -> str:
    text = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
