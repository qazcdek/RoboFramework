"""모델 구조와 예측 대상이 받는 통계량 표. 종목 코드와 날짜가 없다.

@doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
"""

import enum
from dataclasses import dataclass

from .sequence import FloatSequence


class ColumnScope(enum.StrEnum):
    """열의 값이 종목마다 숫자 하나인지, 종목마다 여러 날의 흐름인지, 종목군 전체에 하나인지.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    STOCK = "stock"
    SEQUENCE = "sequence"
    UNIVERSE = "universe"


@dataclass(frozen=True, slots=True)
class Column:
    """열 이름과 종류. 흐름이면 length가 날의 수이고, 값의 크기가 정해지지 않았으면 needs_scaling이다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    name: str
    scope: ColumnScope
    length: int = 1
    needs_scaling: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureDay:
    """하루의 종목군 전체. 줄 하나가 종목 하나다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    columns: tuple[Column, ...]
    stock_rows: tuple[tuple[float, ...], ...]
    universe_values: tuple[float, ...]
    # 흐름 열의 값. 종목마다 한 줄이고, 흐름 열이 없으면 비어 있다.
    sequences: tuple[tuple[FloatSequence, ...], ...] = ()

    def stock_column(self, name: str) -> list[float]:
        """종목별 열 하나의 값. 줄과 같은 순서다. 없으면 ValueError."""
        names = [column.name for column in self.columns if column.scope is ColumnScope.STOCK]
        if name not in names:
            raise ValueError(f"no stock column {name}, got {names}")
        index = names.index(name)
        return [row[index] for row in self.stock_rows]


@dataclass(frozen=True, slots=True, kw_only=True)
class ExampleDay:
    """하루의 통계량과, 줄과 같은 순서의 정답.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    features: FeatureDay
    targets: tuple[float, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingExamples:
    """학습 구간의 날들. 이른 날부터이고 정답도 학습 구간 안에서 끝난다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    columns: tuple[Column, ...]
    horizon_days: int
    days: tuple[ExampleDay, ...]
    # 정답을 알기까지 필요한 거래일 수. 주지 않으면 예측 기간과 같다.
    answer_days: int = 0

    def __post_init__(self) -> None:
        if self.answer_days == 0:
            object.__setattr__(self, "answer_days", self.horizon_days)
        if self.answer_days < self.horizon_days:
            raise ValueError(
                f"answer_days must be at least horizon_days {self.horizon_days}, "
                f"got {self.answer_days}"
            )
