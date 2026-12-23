"""체결 모델: 매매하는 날 한 종목을 어떤 가격에 사고파는지 정한다.

@doc: knowledge/semantic/design/Backtest.md#521-체결-모델
"""

import hashlib
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from types import MappingProxyType

from roboframework.allocation import TradeSide
from roboframework.market import Bar, Instrument

# 체결 모델의 종류.
# @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
FILL_KINDS = ("open", "triangular", "uniform")
_SCALE = float(2**64)


@dataclass(frozen=True, slots=True, kw_only=True)
class FillModel:
    """체결 가격을 정하는 방법과 씨앗. open은 시가, triangular는 저가·시가·고가의 삼각 분포, uniform은 저가~고가 균등.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """

    kind: str = "open"
    seed: int = 0

    def __post_init__(self) -> None:
        if self.kind not in FILL_KINDS:
            raise ValueError(f"fill kind must be one of {FILL_KINDS}, got {self.kind!r}")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TypeError(f"fill seed must be int, got {type(self.seed).__name__}")

    @property
    def is_open(self) -> bool:
        """시가에 체결하는지. 참이면 씨앗을 보지 않는다."""
        return self.kind == "open"

    def with_seed(self, seed: int) -> "FillModel":
        """씨앗만 바꾼 것."""
        return replace(self, seed=seed)

    def price(self, *, day: date, instrument: Instrument, side: TradeSide, bar: Bar) -> Decimal:
        """그날 그 종목을 side로 체결하는 가격. 저가 이상 고가 이하이고, 같은 씨앗이면 같다."""
        low, high, opening = bar.low, bar.high, bar.open
        # 저가·고가가 없거나(0) 한 가격뿐인 봉은 시가다.
        if self.is_open or low <= 0 or high <= low:
            return opening
        draw = _uniform(self.seed, day, instrument, side)
        a, b, c = float(low), float(high), float(opening)
        if self.kind == "uniform":
            value = a + draw * (b - a)
        elif draw < (c - a) / (b - a):
            value = a + math.sqrt(draw * (b - a) * (c - a))
        else:
            value = b - math.sqrt((1 - draw) * (b - a) * (b - c))
        # 원 단위로 반올림하고 저가~고가 안에 둔다(호가 단위는 보지 않는다).
        rounded = Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
        return min(max(rounded, low), high)


OPEN_FILL = FillModel()


@dataclass(frozen=True, slots=True, kw_only=True)
class FillValues:
    """값 하나의 체결 씨앗마다의 값(씨앗 순)과 평균, 표본 표준편차(씨앗이 하나면 0).

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """

    values: tuple[float, ...]
    mean: float
    spread: float

    def to_document(self) -> dict[str, object]:
        return {"values": list(self.values), "mean": self.mean, "spread": self.spread}


@dataclass(frozen=True, slots=True, kw_only=True)
class FillSpread:
    """체결 씨앗 여럿으로 돌린 값들. values는 이름마다의 FillValues다.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """

    kind: str
    seeds: tuple[int, ...]
    values: Mapping[str, FillValues]

    def to_document(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "seeds": list(self.seeds),
            **{name: item.to_document() for name, item in self.values.items()},
        }


def measure_spread(fills: Sequence[FillModel], values: Mapping[str, Sequence[float]]) -> FillSpread | None:
    """체결 모델마다 잰 값들의 평균과 퍼짐. 모델이 하나(시가)면 None.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """
    if len(fills) < 2 and all(fill.is_open for fill in fills):
        return None
    found = {}
    for name, items in values.items():
        if len(items) != len(fills):
            raise ValueError(f"{name} needs one value per fill model, got {len(items)}")
        numbers = tuple(float(item) for item in items)
        found[name] = FillValues(
            values=numbers,
            mean=math.fsum(numbers) / len(numbers),
            spread=statistics.stdev(numbers) if len(numbers) > 1 else 0.0,
        )
    return FillSpread(
        kind=fills[0].kind, seeds=tuple(fill.seed for fill in fills), values=MappingProxyType(found)
    )


def _uniform(seed: int, day: date, instrument: Instrument, side: TradeSide) -> float:
    """씨앗, 날, 종목, 방향으로 정해지는 [0, 1)의 수."""
    text = f"{seed}|{day.isoformat()}|{instrument.market.value}|{instrument.symbol}|{side.value}"
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / _SCALE
