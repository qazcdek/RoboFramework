"""학습과 추론에 쓸 장치를 기계에 맞게 고른다.

@doc: knowledge/semantic/design/Models.md#128-장치-선택
"""

import enum
import os
from dataclasses import dataclass

from . import _torch, _xgboost

AUTO = "auto"
DEVICE_VARIABLE = "ROBOFRAMEWORK_DEVICE"


class Device(enum.StrEnum):
    """계산하는 장치. 자동으로 고를 때는 앞의 것부터 본다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    CUDA = "cuda"
    MPS = "mps"
    CPU = "cpu"


class Library(enum.StrEnum):
    """구조가 계산에 쓰는 라이브러리.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    PYTHON = "python"
    TORCH = "torch"
    XGBOOST = "xgboost"


# 라이브러리마다 열 수 있는지와 GPU를 쓸 수 있는지 스스로 답하는 모듈.
_BACKENDS = {Library.TORCH: _torch, Library.XGBOOST: _xgboost}


class DeviceError(RuntimeError):
    """사람이 고른 장치를 쓸 수 없거나, 고른 장치와 다른 곳에서 계산함.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class DeviceUse:
    """쓰는 장치, 사람이 고른 값(자동이면 auto), CPU를 쓰는 까닭.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    device: Device
    requested: str = AUTO
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "device", Device(self.device))
        _require_request(self.requested)
        if not isinstance(self.note, str):
            raise TypeError(f"note must be str, got {type(self.note).__name__}")


def choose_device(library: Library, requested: str | None = None) -> DeviceUse:
    """쓸 장치를 고른다. requested가 없으면 환경 변수를, 그것도 없으면 자동으로 본다.

    고른 장치를 쓸 수 없으면 DeviceError, 라이브러리를 열 수 없으면 ImportError다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    if requested is None:
        requested = os.environ.get(DEVICE_VARIABLE) or AUTO
    _require_request(requested)
    if library is Library.PYTHON:
        return DeviceUse(
            device=Device.CPU, requested=requested, note="this architecture has no GPU version"
        )
    backend = _BACKENDS[library]
    backend.check_library()
    if requested == Device.CPU:
        return DeviceUse(device=Device.CPU, requested=requested, note="chosen by the user")
    problems = {Device(name): why for name, why in backend.find_gpu_problems().items()}
    if requested != AUTO:
        device = Device(requested)
        if device in problems:
            raise DeviceError(f"cannot use {device}: {problems[device]}")
        return DeviceUse(device=device, requested=requested)
    for device in (Device.CUDA, Device.MPS):
        if device not in problems:
            return DeviceUse(device=device)
    note = "; ".join(f"{device}: {problem}" for device, problem in problems.items())
    return DeviceUse(device=Device.CPU, note=note)


def _require_request(value: object) -> None:
    known = [AUTO, *Device]
    if value not in known:
        raise ValueError(f"device must be one of {list(map(str, known))}, got {value!r}")
