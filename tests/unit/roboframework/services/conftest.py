"""서비스 테스트가 함께 쓰는 준비. 진짜 키 저장소를 읽지 않게 한다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def fake_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """홈 폴더를 빈 임시 폴더로 바꾼다.

    키 저장소의 경로 변수가 없는 environ은 홈 폴더 아래의 기본 경로를 읽으므로,
    테스트가 사용자의 진짜 키 저장소를 읽지 않게 한다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home
