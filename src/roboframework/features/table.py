"""모델 구조와 예측 대상이 받는 통계량 표. 종목 코드와 날짜가 없다.

@doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
"""

import enum
from dataclasses import dataclass


class ColumnScope(enum.StrEnum):
    """열의 값이 종목마다 다른지, 종목군 전체에 하나인지.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    STOCK = "stock"
    UNIVERSE = "universe"


@dataclass(frozen=True, slots=True)
class Column:
    """열 이름과 종류.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    name: str
    scope: ColumnScope


@dataclass(frozen=True, slots=True, kw_only=True)
class FeatureDay:
    """하루의 종목군 전체. 줄 하나가 종목 하나다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    columns: tuple[Column, ...]
    stock_rows: tuple[tuple[float, ...], ...]
    universe_values: tuple[float, ...]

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
