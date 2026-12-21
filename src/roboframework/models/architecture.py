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

from .devices import Device, DeviceUse, Library, choose_device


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
    # 참이면 시장 전체의 통계량을 종목 사이의 차이에만 쓴다. 그래야 크기 맞추기와 함께 쓸 수 있다.
    market_features_for_stocks: bool = False

    @abc.abstractmethod
    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """이 구조가 쓰지 않거나 모자란 열이 있으면 ValueError."""

    @abc.abstractmethod
    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        """학습 구간의 날들로 학습한다."""

    @abc.abstractmethod
    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        """to_files가 준 파일에서 다시 만든다. 틀리면 ValueError."""


class AcceleratedArchitecture(Architecture):
    """GPU에서도 돌 수 있는 구조. 장치를 찾지 않고 받는다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    library: Library

    @abc.abstractmethod
    def fit_on(
        self, examples: TrainingExamples, params: Parameters, seed: int, device: Device
    ) -> FittedModel:
        """받은 장치에서 학습하고, 그 장치에서 예측하는 모델을 준다."""

    @abc.abstractmethod
    def load_on(self, files: Mapping[str, bytes], device: Device) -> FittedModel:
        """받은 장치에서 예측하는 모델을 다시 만든다. 틀리면 ValueError."""

    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        """CPU에서 학습한다."""
        return self.fit_on(examples, params, seed, Device.CPU)

    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        """CPU에서 예측하는 모델을 다시 만든다."""
        return self.load_on(files, Device.CPU)


def choose_architecture_device(
    architecture: Architecture, requested: str | None = None
) -> DeviceUse:
    """구조가 쓰는 라이브러리에 맞는 장치를 고른다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    accelerated = isinstance(architecture, AcceleratedArchitecture)
    return choose_device(architecture.library if accelerated else Library.PYTHON, requested)


def fit_architecture(
    architecture: Architecture,
    examples: TrainingExamples,
    params: Parameters,
    seed: int,
    device: Device,
) -> FittedModel:
    """고른 장치에서 학습한다. GPU를 쓰지 않는 구조면 CPU다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    if isinstance(architecture, AcceleratedArchitecture):
        return architecture.fit_on(examples, params, seed, device)
    return architecture.fit(examples, params, seed)


def load_architecture(
    architecture: Architecture, files: Mapping[str, bytes], device: Device
) -> FittedModel:
    """고른 장치에서 예측하는 모델을 다시 만든다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    if isinstance(architecture, AcceleratedArchitecture):
        return architecture.load_on(files, device)
    return architecture.load(files)
