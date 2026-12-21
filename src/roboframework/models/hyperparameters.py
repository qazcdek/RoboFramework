"""포트폴리오 전략이 밝히는 하이퍼파라미터와 그 공용 어휘.

@doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
"""

import enum
from dataclasses import dataclass

from ._checks import require_name, require_real, to_tuple


@dataclass(frozen=True, slots=True, kw_only=True)
class ChoiceHyperparameter:
    """선택지 가운데 하나를 고르는 하이퍼파라미터.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    name: str
    options: tuple[str, ...]
    default: str
    description: str = ""

    def __post_init__(self) -> None:
        require_name(self.name, "name")
        options = tuple(require_name(item, "option") for item in to_tuple(self.options, "options"))
        if len(options) < 2:
            raise ValueError(f"{self.name}: options must have at least two items")
        if len(set(options)) != len(options):
            raise ValueError(f"{self.name}: options must not repeat")
        object.__setattr__(self, "options", options)
        if not isinstance(self.description, str):
            raise TypeError(f"description must be str, got {type(self.description).__name__}")
        self.check(self.default)

    def check(self, value: object) -> str:
        """값이 선택지 가운데 하나인지 검사하고 그대로 돌려준다."""
        if not isinstance(value, str):
            raise TypeError(f"{self.name} must be str, got {type(value).__name__}")
        if value not in self.options:
            raise ValueError(f"{self.name} must be one of {list(self.options)}, got {value!r}")
        return value


@dataclass(frozen=True, slots=True, kw_only=True)
class RangeHyperparameter:
    """양 끝을 포함한 구간 안의 실수 하나를 고르는 하이퍼파라미터.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    name: str
    low: float
    high: float
    default: float
    description: str = ""

    def __post_init__(self) -> None:
        require_name(self.name, "name")
        low = require_real(self.low, "low")
        high = require_real(self.high, "high")
        if low >= high:
            raise ValueError(f"{self.name}: low must be less than high, got {low} and {high}")
        object.__setattr__(self, "low", low)
        object.__setattr__(self, "high", high)
        if not isinstance(self.description, str):
            raise TypeError(f"description must be str, got {type(self.description).__name__}")
        object.__setattr__(self, "default", self.check(self.default))

    def check(self, value: object) -> float:
        """값이 구간 안의 실수인지 검사하고 float로 돌려준다."""
        number = require_real(value, self.name)
        if not self.low <= number <= self.high:
            raise ValueError(f"{self.name} must be in [{self.low}, {self.high}], got {value}")
        return number


type Hyperparameter = ChoiceHyperparameter | RangeHyperparameter


class Rebalance(enum.StrEnum):
    """오른 종목의 비중이 커지거나 내린 종목이 작아졌을 때 맞추는 기준.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    NEVER = "never"
    BAND = "band"
    ALWAYS = "always"


class UncalibratedUse(enum.StrEnum):
    """크기를 맞추지 않은 예측을 쓰는 법.

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    RANK_ONLY = "rank_only"
    SKIP = "skip"


REBALANCE = ChoiceHyperparameter(
    name="rebalance",
    options=tuple(item.value for item in Rebalance),
    default=Rebalance.BAND.value,
    description="비중을 맞추는 기준: 줄이지 않음, 여유 폭을 벗어나면 맞춤, 늘 맞춤",
)
BAND_UPPER = RangeHyperparameter(
    name="band_upper",
    low=1.25,
    high=4.0,
    default=2.0,
    description="비중이 주려던 비중의 몇 배를 넘으면 주려던 비중까지 줄이는지(band일 때)",
)
BAND_LOWER = RangeHyperparameter(
    name="band_lower",
    low=0.0,
    high=0.8,
    default=0.5,
    description="비중이 주려던 비중의 몇 배보다 작으면 주려던 비중까지 더 사는지(band, never일 때)",
)
UNCALIBRATED = ChoiceHyperparameter(
    name="uncalibrated",
    options=tuple(item.value for item in UncalibratedUse),
    default=UncalibratedUse.RANK_ONLY.value,
    description="크기를 맞추지 않은 예측: 순서만 씀, 쓰지 않음",
)
EXIT_RANK_MULTIPLE = RangeHyperparameter(
    name="exit_rank_multiple",
    low=1.0,
    high=4.0,
    default=2.0,
    description="순위의 여유: 자리 수의 몇 배 밖으로 나가야 파는지",
)
SPEED = RangeHyperparameter(
    name="speed",
    low=0.05,
    high=1.0,
    default=1.0,
    description="목표 비중으로 옮기는 속도: 하루에 남은 차이의 몇 배를 옮기는지(1이면 한 번에)",
)
