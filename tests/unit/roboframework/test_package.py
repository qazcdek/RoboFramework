"""패키지 루트 모듈 roboframework의 버전 조회를 검증한다.

@doc: knowledge/semantic/design/Engine.md#4-테스트
"""

import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import roboframework

PYPROJECT = Path(__file__).resolve().parents[3] / "pyproject.toml"


def test_get_version_matches_pyproject() -> None:
    """설치된 버전이 pyproject.toml의 version과 같다.

    @doc: knowledge/semantic/design/Engine.md#3-버전-조회
    """
    with PYPROJECT.open("rb") as f:
        expected = tomllib.load(f)["project"]["version"]

    assert roboframework.get_version() == expected


def test_get_version_raises_when_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """배포판 메타데이터가 없으면 PackageNotFoundError를 그대로 낸다.

    @doc: knowledge/semantic/design/Engine.md#3-버전-조회
    """

    def missing(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(roboframework.metadata, "version", missing)

    with pytest.raises(metadata.PackageNotFoundError):
        roboframework.get_version()
