"""maturin 빌드 백엔드를 감싸, PATH에 없는 rustup의 cargo도 찾고 Rust를 말없이 내려받지 않게 한다.

@doc: knowledge/semantic/design/Native.md#32-uv가-빌드하는-방법
"""

import os
import shutil
from pathlib import Path

import maturin
from maturin import (
    build_sdist,
    get_requires_for_build_editable,
    get_requires_for_build_sdist,
    get_requires_for_build_wheel,
)

_RUSTUP_BIN = Path.home() / ".cargo" / "bin"

# maturin은 cargo가 없으면 Rust를 임시 폴더에 내려받는다. 수백 MB를 말없이 받지 않게 막는다.
os.environ["MATURIN_NO_INSTALL_RUST"] = "1"
if shutil.which("cargo") is None and (_RUSTUP_BIN / "cargo").is_file():
    os.environ["PATH"] = os.pathsep.join([str(_RUSTUP_BIN), os.environ.get("PATH", "")])

_MISSING_RUST = (
    "roboframework-native needs Rust (cargo) to build, but cargo is not on PATH or in "
    f"{_RUSTUP_BIN}. Install Rust with rustup (https://rustup.rs), or skip the extension "
    "with `uv sync --no-install-package roboframework-native`; the engine then uses its "
    "slower Python implementation."
)


def _require_cargo() -> None:
    if shutil.which("cargo") is None:
        raise RuntimeError(_MISSING_RUST)


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    """cargo가 있는지 보고 maturin으로 배포판 메타데이터를 만든다.

    @doc: knowledge/semantic/design/Native.md#32-uv가-빌드하는-방법
    """
    _require_cargo()
    return maturin.prepare_metadata_for_build_wheel(metadata_directory, config_settings)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    """cargo가 있는지 보고 maturin으로 wheel을 만든다.

    @doc: knowledge/semantic/design/Native.md#32-uv가-빌드하는-방법
    """
    _require_cargo()
    return maturin.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    """cargo가 있는지 보고 maturin으로 편집 가능 wheel을 만든다.

    @doc: knowledge/semantic/design/Native.md#32-uv가-빌드하는-방법
    """
    _require_cargo()
    return maturin.build_editable(wheel_directory, config_settings, metadata_directory)


__all__ = [
    "build_editable",
    "build_sdist",
    "build_wheel",
    "get_requires_for_build_editable",
    "get_requires_for_build_sdist",
    "get_requires_for_build_wheel",
    "prepare_metadata_for_build_wheel",
]
