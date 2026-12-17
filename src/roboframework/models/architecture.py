"""모델 구조와 학습된 모델의 추상 클래스.

@doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
"""

import abc
from collections.abc import Mapping, Sequence

from roboframework.features import (
    Column,
    FeatureDay,
    Parameters,
    PartKind,
    TablePart,
    TrainingExamples,
)


class FittedModel(abc.ABC):
    """학습된 구조 하나.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    @abc.abstractmethod
    def predict(self, day: FeatureDay) -> Sequence[float]:
        """하루의 종목군 전체를 받아 줄마다의 예측을 준다."""

    @abc.abstractmethod
    def to_files(self) -> Mapping[str, bytes]:
        """저장할 파일의 이름과 내용."""


class Architecture(TablePart):
    """모델 구조. 학습하고, 저장한 파일에서 다시 만든다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    kind = PartKind.ARCHITECTURE
    # 자료는 실행기가 만들어 넘기므로 구조가 따로 쓰는 것은 없다.
    data = frozenset()

    @abc.abstractmethod
    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """이 구조가 쓰지 않거나 모자란 열이 있으면 ValueError."""

    @abc.abstractmethod
    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        """학습 구간의 날들로 학습한다."""

    @abc.abstractmethod
    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        """to_files가 준 파일에서 다시 만든다. 틀리면 ValueError."""
