"""여러 날의 흐름을 받는 작은 1차원 CNN 구조.

@doc: knowledge/semantic/design/Models.md#124-작은-cnn
"""

import json
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from types import MappingProxyType

from roboframework.features import (
    Column,
    ColumnScope,
    FeatureDay,
    Parameters,
    ParameterSpec,
    TrainingExamples,
    register_part,
)

from ._checks import require_name, require_real
from ._time_blocks import BLOCK_COUNT, split_time_blocks
from ._torch import (
    Network,
    NetworkShape,
    library_version,
    load_networks,
    save_networks,
    train_network,
)
from .architecture import AcceleratedArchitecture, FittedModel
from .devices import Device, Library

_TRAINING_FILE = "training.json"
_WEIGHTS_FILE = "weights.safetensors"
_SCALES = "channel_scales"
_KEYS = {"features", "days", "filters", "width", "average_return", "scale", "epochs", "torch_version"}


class SmallCnnFit(FittedModel):
    """그물 넷의 평균에 정답의 크기를 곱하고 종목군 평균을 더한다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """

    def __init__(
        self,
        *,
        names: Sequence[str],
        average_return: float,
        scale: float,
        networks: Sequence[Network],
        epochs: Sequence[int],
        library: str,
    ) -> None:
        self.names = tuple(names)
        self.average_return = average_return
        self.scale = scale
        self.networks = tuple(networks)
        self.epochs = tuple(epochs)
        self.library = library

    def predict(self, day: FeatureDay) -> Sequence[float]:
        """줄마다의 예측."""
        names = tuple(column.name for column in day.columns)
        if names != self.names:
            raise ValueError(f"model needs columns {list(self.names)}, got {list(names)}")
        rows = _join_rows([day])
        return [
            self.average_return + self.scale * statistics.fmean(values)
            for values in zip(*(network.predict(rows) for network in self.networks), strict=True)
        ]

    def to_files(self) -> Mapping[str, bytes]:
        """그물의 숫자와 학습 정보."""
        shape = self.networks[0].shape
        document = {
            "features": list(self.names),
            "days": shape.days,
            "filters": shape.filters,
            "width": shape.width,
            "average_return": self.average_return,
            "scale": self.scale,
            "epochs": list(self.epochs),
            "torch_version": self.library,
        }
        if shape.scales:
            document[_SCALES] = shape.scales
        text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        return {_TRAINING_FILE: text.encode("utf-8"), _WEIGHTS_FILE: save_networks(self.networks)}


class SmallCnn(AcceleratedArchitecture):
    """종목의 초과 몫을 최근 흐름의 모양으로, 종목군 평균은 과거 평균으로 배운다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """

    name = "small_cnn"
    library = Library.TORCH
    parameters = MappingProxyType(
        {
            "dropout": ParameterSpec(type=float, minimum=0, maximum=0.8),
            "filters": ParameterSpec(type=int, minimum=2, maximum=32),
            "learning_rate": ParameterSpec(type=float, minimum=0.00001, maximum=0.1),
            "max_epochs": ParameterSpec(type=int, minimum=1, maximum=100),
            "weight_decay": ParameterSpec(type=float, minimum=0, maximum=1),
            "width": ParameterSpec(type=int, minimum=3, maximum=15),
        }
    )

    def check_params(self, params: Parameters) -> None:
        """한 번에 보는 날 수는 홀수다."""
        if params["width"] % 2 == 0:
            raise ValueError(f"{self.name}: width must be odd, got {params['width']}")

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """길이가 같은 흐름만 하나 이상 있어야 한다."""
        if not columns or any(column.scope is not ColumnScope.SEQUENCE for column in columns):
            raise ValueError(f"{self.name} needs features with many days in one value and no others")
        if len({column.length for column in columns}) > 1:
            raise ValueError(f"{self.name} needs sequences of the same length")
        _to_shape(columns, params)

    def fit_on(
        self, examples: TrainingExamples, params: Parameters, seed: int, device: Device
    ) -> FittedModel:
        """네 토막을 하나씩 빼고 배운 그물 넷을 만든다."""
        blocks = split_time_blocks(len(examples.days), examples.horizon_days)
        averages = [statistics.fmean(day.targets) for day in examples.days]
        targets = [
            [value - average for value in day.targets]
            for day, average in zip(examples.days, averages, strict=True)
        ]
        # 정답의 크기를 1쯤으로 맞춰야 배우는 빠르기가 예측 기간에 따라 달라지지 않는다.
        scale = math.sqrt(statistics.fmean(value**2 for day in targets for value in day))
        if scale == 0:
            raise ValueError(f"{self.name}: the answers are all the same, so nothing can be learned")

        def select(numbers: Sequence[int]) -> tuple[bytearray, list[float]]:
            return (
                _join_rows(examples.days[number].features for number in numbers),
                [value / scale for number in numbers for value in targets[number]],
            )

        shape = replace(
            _to_shape(examples.columns, params), scales=_measure_scales(examples)
        )
        trained = [
            train_network(
                select(block.learning),
                select(block.stopping),
                shape=shape,
                dropout=params["dropout"],
                learning_rate=params["learning_rate"],
                weight_decay=params["weight_decay"],
                max_epochs=params["max_epochs"],
                # 씨앗이 이웃한 두 실험이 같은 그물을 나눠 갖지 않게 한다.
                seed=seed * BLOCK_COUNT + number,
                device=device,
            )
            for number, block in enumerate(blocks)
        ]
        return SmallCnnFit(
            names=[column.name for column in examples.columns],
            average_return=statistics.fmean(averages),
            scale=scale,
            networks=[network for network, _ in trained],
            epochs=[epoch for _, epoch in trained],
            library=library_version(),
        )

    def load_on(self, files: Mapping[str, bytes], device: Device) -> FittedModel:
        """저장한 파일에서 다시 만든다."""
        if set(files) != {_TRAINING_FILE, _WEIGHTS_FILE}:
            raise ValueError(
                f"files must be {[_TRAINING_FILE, _WEIGHTS_FILE]}, got {sorted(files)}"
            )
        document = json.loads(files[_TRAINING_FILE].decode("utf-8"))
        if not isinstance(document, dict) or set(document) - {_SCALES} != _KEYS:
            raise ValueError(f"{_TRAINING_FILE} must have keys {sorted(_KEYS)}")
        names, epochs = document["features"], document["epochs"]
        if not isinstance(names, list) or not names or not isinstance(document["torch_version"], str):
            raise ValueError(f"{_TRAINING_FILE} has wrong values")
        shape = NetworkShape(
            channels=len(names),
            **{key: _require_count(document[key], key) for key in ("days", "filters", "width")},
            scales=_read_scales(document[_SCALES], len(names)) if _SCALES in document else (),
        )
        if not isinstance(epochs, list) or len(epochs) != BLOCK_COUNT:
            raise ValueError(f"epochs must have {BLOCK_COUNT} values")
        return SmallCnnFit(
            names=[require_name(name, "feature") for name in names],
            average_return=require_real(document["average_return"], "average_return"),
            scale=require_real(document["scale"], "scale"),
            networks=load_networks(files[_WEIGHTS_FILE], shape, BLOCK_COUNT, device),
            epochs=[_require_count(epoch, "epochs") for epoch in epochs],
            library=document["torch_version"],
        )


def _to_shape(columns: Sequence[Column], params: Parameters) -> NetworkShape:
    return NetworkShape(
        channels=len(columns),
        days=columns[0].length,
        filters=params["filters"],
        width=params["width"],
    )


def _measure_scales(examples: TrainingExamples) -> tuple[tuple[float, float] | None, ...]:
    """크기가 정해지지 않은 채널의 가운데와 퍼진 정도. 학습 자료의 입력만 보고 정답은 보지 않는다."""
    if not any(column.needs_scaling for column in examples.columns):
        return ()
    scales: list[tuple[float, float] | None] = []
    for channel, column in enumerate(examples.columns):
        if not column.needs_scaling:
            scales.append(None)
            continue
        # 흐름은 날마다 하루씩 밀린 것이라 마지막 날의 값만 모아도 모든 날을 본다.
        values = [row[channel][-1] for day in examples.days for row in day.features.sequences]
        low, middle, high = (statistics.quantiles(values, n=20)[place] for place in (2, 9, 16))
        # 가운데 70%의 절반이면 정규분포에서 표준편차쯤이고, 극단값에 흔들리지 않는다.
        scales.append((middle, (high - low) / 2 or 1.0))
    return tuple(scales)


def _read_scales(value: object, channels: int) -> tuple[tuple[float, float] | None, ...]:
    if not isinstance(value, list) or len(value) != channels:
        raise ValueError(f"{_SCALES} must have {channels} items")
    scales: list[tuple[float, float] | None] = []
    for item in value:
        if item is None:
            scales.append(None)
            continue
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError(f"{_SCALES} must have pairs of numbers or null")
        middle, spread = (require_real(number, _SCALES) for number in item)
        if spread <= 0:
            raise ValueError(f"the spread in {_SCALES} must be positive")
        scales.append((middle, spread))
    return tuple(scales)


def _join_rows(days: Iterable[FeatureDay]) -> bytearray:
    """줄, 채널, 날의 순서로 이은 단정밀도 실수."""
    return bytearray().join(
        path.to_bytes() for day in days for sequences in day.sequences for path in sequences
    )


def _require_count(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive whole number, got {value!r}")
    return value


register_part(SmallCnn())
