"""RoboFramework 엔진 패키지.

@doc: knowledge/semantic/design/Engine.md#2-패키지-구조
"""

from importlib import metadata

DISTRIBUTION_NAME = "roboframework"


def get_version() -> str:
    """설치된 배포판 메타데이터에서 엔진 버전을 읽는다.

    @doc: knowledge/semantic/design/Engine.md#3-버전-조회
    """
    return metadata.version(DISTRIBUTION_NAME)
