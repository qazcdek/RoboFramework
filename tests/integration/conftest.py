"""컨테이너 통합 테스트의 건너뛰기 조건.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import os
import shutil
from pathlib import Path

import pytest

DOCKER_TESTS_ENV = "ROBOFRAMEWORK_DOCKER_TESTS"
INTEGRATION_DIR = Path(__file__).resolve().parent


def pytest_configure(config: pytest.Config) -> None:
    """GPU가 있어야 하는 테스트의 표시 `gpu`를 등록한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    config.addinivalue_line("markers", "gpu: needs an NVIDIA GPU and the NVIDIA Container Toolkit")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """`ROBOFRAMEWORK_DOCKER_TESTS=1`이 아니면 이 폴더의 테스트를 건너뛴다.

    `gpu` 표시가 있는 테스트는 이 컴퓨터에 `nvidia-smi`가 없어도 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    docker = os.environ.get(DOCKER_TESTS_ENV) == "1"
    has_gpu = shutil.which("nvidia-smi") is not None
    skip_docker = pytest.mark.skip(reason=f"set {DOCKER_TESTS_ENV}=1 to run container tests")
    skip_gpu = pytest.mark.skip(reason="no NVIDIA GPU driver (nvidia-smi) on this computer")
    for item in items:
        if not item.path.is_relative_to(INTEGRATION_DIR):
            continue
        if not docker:
            item.add_marker(skip_docker)
        elif not has_gpu and item.get_closest_marker("gpu") is not None:
            item.add_marker(skip_gpu)
