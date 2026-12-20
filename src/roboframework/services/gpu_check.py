"""PyTorch와 XGBoost가 이 컴퓨터(컨테이너)의 NVIDIA GPU에서 정말 계산하는지 확인한다.

@doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class GpuResult:
    """라이브러리 하나의 확인 결과. detail은 쓰는 GPU나 쓸 수 없는 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """

    library: str
    usable: bool
    detail: str


def check_torch() -> GpuResult:
    """PyTorch로 GPU에서 작은 계산을 시켜 보고, 결과가 GPU에 있고 맞는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    from roboframework.models import DeviceError, Library, choose_device

    try:
        choose_device(Library.TORCH, "cuda")
        import torch

        # 드라이버에 GPU가 보여도 이 PyTorch에 그 GPU의 커널이 없으면 계산에서야 실패한다.
        values = torch.arange(1, 5, dtype=torch.float32, device="cuda")
        total = (values @ values).item()
        if values.device.type != "cuda" or total != 30.0:
            return GpuResult(library="PyTorch", usable=False, detail="the GPU gave a wrong result")
        major, minor = torch.cuda.get_device_capability(0)
        name = torch.cuda.get_device_name(0)
        detail = (
            f"PyTorch {torch.__version__}, CUDA {torch.version.cuda}, "
            f"{name} (compute capability {major}.{minor})"
        )
        return GpuResult(library="PyTorch", usable=True, detail=detail)
    except (DeviceError, ImportError, RuntimeError) as error:
        return GpuResult(library="PyTorch", usable=False, detail=_first_line(error))


def check_xgboost() -> GpuResult:
    """XGBoost로 GPU에 작은 학습을 새 프로세스에서 시켜 보고, 정말 GPU에서 했는지 본다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    from roboframework.models import DeviceError, Library, choose_device

    try:
        # 장치 선택기가 새 프로세스에서 학습시켜, XGBoost가 CPU로 바꾸면 쓸 수 없다고 답한다.
        choose_device(Library.XGBOOST, "cuda")
        import xgboost

        return GpuResult(library="XGBoost", usable=True, detail=f"XGBoost {xgboost.__version__}")
    except (DeviceError, ImportError) as error:
        return GpuResult(library="XGBoost", usable=False, detail=_first_line(error))


# PyTorch를 먼저 본다. XGBoost로 계산한 프로세스에서 PyTorch가 계산하면 죽을 수 있다(엔진 설계 1.3절).
CHECKS: tuple[Callable[[], GpuResult], ...] = (check_torch, check_xgboost)


def run_checks(checks: Sequence[Callable[[], GpuResult]] | None = None) -> list[GpuResult]:
    """확인을 차례로 모두 한다. 하나가 실패해도 나머지를 한다. 주지 않으면 CHECKS다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    return [check() for check in (CHECKS if checks is None else checks)]


def describe(results: Sequence[GpuResult], *, as_json: bool = False) -> str:
    """사람이 읽는 글이나 JSON 하나로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    usable = all(result.usable for result in results)
    if as_json:
        return json.dumps(
            {"usable": usable, "checks": [asdict(result) for result in results]},
            ensure_ascii=False,
        )
    lines = [
        f"{result.library}: {'GPU를 쓴다' if result.usable else 'GPU를 쓸 수 없다'}. {result.detail}"
        for result in results
    ]
    lines.append("모두 GPU를 쓴다." if usable else "GPU를 쓸 수 없는 것이 있다. CPU로 바꾸지 않았다.")
    return "\n".join(lines)


def _first_line(error: BaseException) -> str:
    text = str(error).strip().partition("\n")[0]
    return f"{type(error).__name__}: {text}" if text else type(error).__name__
