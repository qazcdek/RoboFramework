"""컨테이너 통합 테스트의 건너뛰기 조건.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import os
from pathlib import Path

import pytest

DOCKER_TESTS_ENV = "ROBOFRAMEWORK_DOCKER_TESTS"
INTEGRATION_DIR = Path(__file__).resolve().parent


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """`ROBOFRAMEWORK_DOCKER_TESTS=1`이 아니면 이 폴더의 테스트를 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    if os.environ.get(DOCKER_TESTS_ENV) == "1":
        return
    skip = pytest.mark.skip(reason=f"set {DOCKER_TESTS_ENV}=1 to run container tests")
    for item in items:
        if item.path.is_relative_to(INTEGRATION_DIR):
            item.add_marker(skip)
