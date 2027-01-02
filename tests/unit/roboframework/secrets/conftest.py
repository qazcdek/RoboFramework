"""키 보관 테스트가 함께 쓰는 임시 경로.

@doc: knowledge/semantic/design/EngineSecrets.md#9-테스트
"""

from pathlib import Path

import pytest


@pytest.fixture
def environ(tmp_path: Path) -> dict[str, str]:
    """임시 폴더의 열쇠·저장 파일 경로를 담은 환경 변수.

    @doc: knowledge/semantic/design/EngineSecrets.md#9-테스트
    """
    return {
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "config" / "secrets.key"),
        "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "data" / "secrets.json"),
    }
