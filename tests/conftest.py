"""모든 시험에 진짜 증권사 서버를 부르지 못하게 하는 막기를 건다.

@doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
"""

import importlib.util
from collections.abc import Iterator
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("kis_guard", Path(__file__).parent / "unit" / "roboframework" / "broker" / "kis_guard.py")
assert _SPEC is not None and _SPEC.loader is not None
_GUARD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_GUARD)


@pytest.fixture(autouse=True)
def _no_real_kis() -> Iterator[None]:
    with _GUARD.no_real_kis():
        yield
