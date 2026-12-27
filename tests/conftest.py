"""모든 시험이 진짜 증권사 서버를 부르지 못하고, 이 컴퓨터의 진짜 키 저장 파일을 읽지 못하게 한다.

@doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
"""

import importlib.util
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("kis_guard", Path(__file__).parent / "unit" / "roboframework" / "broker" / "kis_guard.py")
assert _SPEC is not None and _SPEC.loader is not None
_GUARD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_GUARD)

# 경로를 정하지 않은 코드는 홈의 진짜 저장 파일을 읽는다. 시험과 그 자식은 없는 파일을 보게 한다.
_NO_SECRETS = Path(tempfile.gettempdir()) / "roboframework-tests-have-no-secrets"
os.environ["ROBOFRAMEWORK_SECRETS_KEY_FILE"] = str(_NO_SECRETS / "secrets.key")
os.environ["ROBOFRAMEWORK_SECRETS_FILE"] = str(_NO_SECRETS / "secrets.json")


@pytest.fixture(autouse=True)
def _no_real_kis() -> Iterator[None]:
    with _GUARD.no_real_kis():
        yield
