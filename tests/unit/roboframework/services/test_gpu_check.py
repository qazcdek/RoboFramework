"""GPU 확인의 단위 테스트. 진짜 GPU를 쓰는 테스트는 GPU와 학습 라이브러리가 없으면 건너뛴다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
import shutil

import pytest

from roboframework.services import gpu_check
from roboframework.services.cli import main
from roboframework.services.gpu_check import GpuResult, describe, run_checks

TORCH_OK = GpuResult(library="PyTorch", usable=True, detail="PyTorch 2.15.0, CUDA 13.2, GPU")
XGBOOST_OK = GpuResult(library="XGBoost", usable=True, detail="XGBoost 3.4.1")
XGBOOST_BAD = GpuResult(library="XGBoost", usable=False, detail="DeviceError: cannot use cuda")


def test_every_check_runs_even_after_a_failure() -> None:
    """앞의 것이 실패해도 뒤의 것을 하고, 차례를 지킨다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    order: list[str] = []

    def bad() -> GpuResult:
        order.append("torch")
        return GpuResult(library="PyTorch", usable=False, detail="no GPU")

    def good() -> GpuResult:
        order.append("xgboost")
        return XGBOOST_OK

    results = run_checks([bad, good])

    assert order == ["torch", "xgboost"]
    assert [result.usable for result in results] == [False, True]


def test_torch_is_checked_before_xgboost() -> None:
    """XGBoost로 계산한 프로세스에서 PyTorch가 계산하지 않도록 PyTorch를 먼저 본다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    assert gpu_check.CHECKS == (gpu_check.check_torch, gpu_check.check_xgboost)


def test_description_says_when_a_library_cannot_use_the_gpu() -> None:
    """글과 JSON 모두 쓸 수 없는 라이브러리와 그 까닭을 알리고, CPU로 바꾸지 않았다고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    text = describe([TORCH_OK, XGBOOST_BAD])
    found = json.loads(describe([TORCH_OK, XGBOOST_BAD], as_json=True))

    assert "PyTorch: GPU를 쓴다. PyTorch 2.15.0" in text
    assert "XGBoost: GPU를 쓸 수 없다. DeviceError: cannot use cuda" in text
    assert text.endswith("CPU로 바꾸지 않았다.")
    assert found["usable"] is False
    assert found["checks"][1] == {
        "library": "XGBoost",
        "usable": False,
        "detail": "DeviceError: cannot use cuda",
    }
    assert describe([TORCH_OK, XGBOOST_OK]).endswith("모두 GPU를 쓴다.")


@pytest.mark.parametrize(
    ("results", "code"), [((TORCH_OK, XGBOOST_OK), 0), ((TORCH_OK, XGBOOST_BAD), 1)]
)
def test_gpu_check_command_exits_one_unless_every_library_uses_the_gpu(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    results: tuple[GpuResult, ...],
    code: int,
) -> None:
    """gpu-check는 모두 GPU를 쓸 때만 0이고, --json이면 JSON 하나를 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    checks = tuple(lambda result=result: result for result in results)
    monkeypatch.setattr(gpu_check, "CHECKS", checks)

    assert main(["gpu-check", "--json"], environ={}) == code

    assert json.loads(capsys.readouterr().out)["usable"] is (code == 0)


def test_libraries_compute_on_this_gpu() -> None:
    """이 컴퓨터에 NVIDIA GPU와 cnn·trees 묶음이 있으면 둘 다 정말 GPU에서 계산한다.

    @doc: knowledge/semantic/design/Deploy.md#61-gpu-확인
    """
    if shutil.which("nvidia-smi") is None:
        pytest.skip("no NVIDIA driver on this computer")
    pytest.importorskip("torch")
    pytest.importorskip("xgboost")

    results = run_checks()

    assert all(result.usable for result in results), describe(results)
