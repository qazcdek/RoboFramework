"""실험이 이름으로 고르는 부품의 추상 클래스와 목록.

@doc: knowledge/semantic/design/Features.md#8-통계량과-예측-대상을-바꾸고-더하기
"""

import abc
import enum
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from .history import StockHistory
from .table import ColumnScope, FeatureDay, TrainingExamples

type ParameterValue = bool | int | float | str
type Parameters = Mapping[str, ParameterValue]


class PartKind(enum.StrEnum):
    """부품의 종류.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    UNIVERSE = "universe"
    FEATURE = "feature"
    TARGET = "target"
    ARCHITECTURE = "architecture"


class DataKind(enum.StrEnum):
    """부품이 쓰는 자료의 종류.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    DAILY_BARS = "daily_bars"
    RISK_FREE_RATE = "cd91_rate"
    # 지수의 일별 종가. 어느 지수인지는 부품의 indexes(params)가 밝힌다.
    INDEX_CLOSES = "index_closes"
    # 시세 밖의 자료(11.1). 식이 읽는 입력에 따라 부품의 data_for(params)가 밝힌다.
    INVESTOR_FLOWS = "investor_flows"
    SHORT_SELLING = "short_selling"
    CREDIT = "credit"
    LENDING = "lending"
    # DART의 분기 재무(12절). 부품 fundamental이 밝힌다.
    QUARTERLY_FINANCIALS = "quarterly_financials"


@dataclass(frozen=True, slots=True, kw_only=True)
class ParameterSpec:
    """설정값 하나의 종류와 범위.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    type: type[bool] | type[int] | type[float] | type[str]
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    # 정해 둔 것 가운데 고르지 않는 글이면, 뜻이 같은 글을 하나로 맞추고 틀리면 ValueError를 낸다.
    to_canonical: Callable[[str], str] | None = None
    # 실험 파일에 적지 않으면 쓰는 값. None이면 꼭 적어야 한다.
    default: "ParameterValue | None" = None

    def normalize(self, value: object, name: str) -> ParameterValue:
        """뜻이 같은 값을 하나로 맞춘다. 종류나 범위가 틀리면 ValueError."""
        if self.type in (bool, str):
            if not isinstance(value, self.type):
                raise ValueError(f"{name} must be {self.type.__name__}, got {value!r}")
            if self.to_canonical is not None:
                return self.to_canonical(value)
            if self.type is str and value not in self.choices:
                raise ValueError(f"{name} must be one of {list(self.choices)}, got {value!r}")
            return value
        number = self._number(value, name)
        if self.minimum is not None and number < self.minimum:
            raise ValueError(f"{name} must be at least {self.minimum}, got {number}")
        if self.maximum is not None and number > self.maximum:
            raise ValueError(f"{name} must be at most {self.maximum}, got {number}")
        return number

    def _number(self, value: object, name: str) -> int | float:
        # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 숫자로 섞이지 않는다.
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{name} must be a number, got {value!r}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{name} must be finite, got {value}")
        if self.type is int:
            if value != int(value):
                raise ValueError(f"{name} must be a whole number, got {value}")
            return int(value)
        try:
            # 0을 더하면 -0.0이 0.0이 된다.
            return float(value) + 0.0
        except OverflowError:
            raise ValueError(f"{name} is too large") from None


class Part(abc.ABC):
    """모든 부품의 공통 모양.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    kind: PartKind
    name: str
    # 결과가 달라지게 고치면 올린다.
    revision: int = 1
    parameters: Mapping[str, ParameterSpec] = MappingProxyType({})
    data: frozenset[DataKind] = frozenset({DataKind.DAILY_BARS})

    def normalize(self, params: object) -> Parameters:
        """설정값을 하나로 맞춘다. 빠지거나 모르는 설정값이 있으면 ValueError."""
        if not isinstance(params, Mapping):
            raise ValueError(f"{self.name}: params must be a mapping, got {type(params).__name__}")
        defaults = {
            key: spec.default
            for key, spec in self.parameters.items()
            if spec.default is not None and key not in params
        }
        params = {**defaults, **params}
        if set(params) != set(self.parameters):
            raise ValueError(
                f"{self.name}: params must be {sorted(self.parameters)}, "
                f"got {sorted(map(str, params))}"
            )
        normalized = MappingProxyType(
            {
                key: self.parameters[key].normalize(params[key], f"{self.name}.{key}")
                for key in sorted(self.parameters)
            }
        )
        self.check_params(normalized)
        return normalized

    def check_params(self, params: Parameters) -> None:
        """여러 설정값 사이의 조건을 검사한다. 어기면 ValueError."""


class UniverseRule(Part):
    """그날의 종목군을 고르는 규칙.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """

    kind = PartKind.UNIVERSE

    @abc.abstractmethod
    def window(self, params: Parameters) -> int:
        """그날을 포함해 필요한 거래일 수."""

    @abc.abstractmethod
    def size(self, params: Parameters) -> int:
        """고를 종목 수."""

    @abc.abstractmethod
    def score(self, history: StockHistory, params: Parameters) -> float | None:
        """클수록 먼저 고르는 점수. None이면 뺀다."""


class Feature(Part):
    """통계량의 공통 모양. StockFeature, SequenceFeature, UniverseFeature 가운데 하나를 채워 쓴다.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    kind = PartKind.FEATURE
    scope: ColumnScope

    @abc.abstractmethod
    def column(self, params: Parameters) -> str:
        """열 이름. 설정값이 다르면 이름도 달라야 한다."""

    def uses_full_bars(self, params: Parameters) -> bool:
        """시가·고가·저가가 필요하면 참."""
        return False

    def indexes(self, params: Parameters) -> tuple[str, ...]:
        """종가가 필요한 지수의 이름. 있으면 data에 지수 종가가 든다."""
        return ()

    def external_inputs(self, params: Parameters) -> tuple[str, ...]:
        """읽는 시세 밖의 입력(Features.md 11.1)의 이름. 이름순이고 없으면 빈 튜플이다."""
        return ()

    def data_for(self, params: Parameters) -> frozenset[DataKind]:
        """이 설정값으로 쓰는 자료의 종류. 기본은 부품의 data다."""
        return self.data

    @abc.abstractmethod
    def window(self, params: Parameters) -> int:
        """그날을 포함해 필요한 거래일 수."""


class StockFeature(Feature):
    """종목마다의 통계량.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    scope = ColumnScope.STOCK

    @abc.abstractmethod
    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """종목 하나의 값. 계산할 수 없으면 None."""


class SequenceFeature(Feature):
    """종목마다의, 길이가 정해진 여러 날의 흐름.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    scope = ColumnScope.SEQUENCE

    @abc.abstractmethod
    def length(self, params: Parameters) -> int:
        """흐름의 길이."""

    @abc.abstractmethod
    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """이른 날부터의 값. 계산할 수 없으면 None."""

    def needs_scaling(self, params: Parameters) -> bool:
        """값의 크기가 -1과 1 사이로 정해져 있지 않아, 구조가 학습 자료로 맞춰야 하면 참."""
        return False


class UniverseFeature(Feature):
    """종목군 전체에 하나인 통계량.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    scope = ColumnScope.UNIVERSE

    @abc.abstractmethod
    def is_ready(self, history: StockHistory, params: Parameters) -> bool:
        """이 종목을 계산에 넣을 수 있으면 참."""

    @abc.abstractmethod
    def compute(self, histories: Sequence[StockHistory], params: Parameters) -> float:
        """종목군의 모든 종목으로 계산한 값 하나."""


class FittedFeature(Feature):
    """학습 자료로 맞춘 숫자로 같은 실험의 다른 통계량에서 계산하는 종목마다의 값.

    지난 시세를 받지 않으므로 실행기가 시세에서 계산하지 않고, 모델이 학습할 때 맞추고 예측할 때 쓴다.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """

    scope = ColumnScope.STOCK

    def window(self, params: Parameters) -> int:
        """시세를 보지 않으므로 그날 하루다. 창은 부모의 것이 정한다."""
        return 1

    @abc.abstractmethod
    def parents(self, params: Parameters) -> tuple[str, ...]:
        """계산에 쓰는 같은 실험의 다른 통계량의 열 이름."""

    @abc.abstractmethod
    def fit(self, examples: TrainingExamples, params: Parameters) -> Mapping[str, float]:
        """학습 구간의 날들(부모의 열과 정답)로 맞춘 숫자. 이름마다 유한한 수다."""

    @abc.abstractmethod
    def apply(
        self, day: FeatureDay, fitted: Mapping[str, float], params: Parameters
    ) -> Sequence[float]:
        """맞춘 숫자로 하루의 줄마다 값을 낸다. 줄과 같은 순서다."""


class TablePart(Part):
    """통계량 표를 받는 부품(예측 대상, 모델 구조)의 공통 모양.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    def required_features(self, params: Parameters) -> tuple["PartChoice", ...]:
        """실험이 꼭 골라야 하는 통계량."""
        return ()


class Target(TablePart):
    """모델이 배울 정답.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    kind = PartKind.TARGET
    is_tradable: bool
    # 참이면 실행기가 그날 종가가 아니라 다음 거래일 시가에서 잰 수익률을 준다.
    buys_at_next_open: bool = False

    @abc.abstractmethod
    def horizon_days(self, params: Parameters) -> int:
        """들고 있는 기간(거래일)."""

    def answer_days(self, params: Parameters) -> int:
        """정답을 알기까지 그날 뒤로 필요한 거래일 수."""
        return self.horizon_days(params) + int(self.buys_at_next_open)

    @abc.abstractmethod
    def prediction_name(self, params: Parameters) -> str:
        """정답의 이름."""

    @abc.abstractmethod
    def label(
        self, returns: Sequence[float], day: FeatureDay, params: Parameters
    ) -> Sequence[float]:
        """앞으로의 수익률과 그날의 통계량으로 만든 줄마다의 정답."""

    def to_returns(
        self, predictions: Sequence[float], day: FeatureDay, params: Parameters
    ) -> Sequence[float]:
        """예측을 예상 수익률로 되돌린다. is_tradable이 참이면 채워야 한다."""
        raise NotImplementedError(f"{self.name} cannot be turned into returns")


@dataclass(frozen=True, slots=True)
class PartChoice:
    """실험이 고른 부품의 이름과 설정값.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    name: str
    params: Parameters

    def normalized(self, kind: PartKind) -> "PartChoice":
        """목록에서 부품을 찾아 설정값을 하나로 맞춘 것."""
        return PartChoice(self.name, find_part(kind, self.name).normalize(self.params))

    @property
    def sort_key(self) -> tuple[str, str]:
        """이름, 그다음 설정값을 적은 JSON."""
        return self.name, json.dumps(dict(self.params), sort_keys=True, separators=(",", ":"))


_PARTS: dict[tuple[PartKind, str], Part] = {}


def register_part(part: Part) -> None:
    """부품을 목록에 넣는다. 검사는 하지 않는다.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """
    if not isinstance(part, Part):
        raise TypeError(f"part must be Part, got {type(part).__name__}")
    key = (part.kind, part.name)
    if key in _PARTS:
        raise ValueError(f"{part.kind} {part.name} is already registered")
    _PARTS[key] = part


def find_part(kind: PartKind, name: str) -> Part:
    """목록에서 부품을 찾는다. 없으면 ValueError.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """
    part = _PARTS.get((kind, name)) if isinstance(name, str) else None
    if part is None:
        known = sorted(item for item_kind, item in _PARTS if item_kind is kind)
        raise ValueError(f"unknown {kind} {name!r}, known: {known}")
    return part
