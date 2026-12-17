"""기본 제공 예측 모델을 폴더 하나에 저장하고 읽는다.

@doc: knowledge/semantic/design/Models.md#105-저장
"""

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .manifest import ModelManifest
from .manifest_json import manifest_from_json, manifest_to_json
from .rank_linear import RankLinearModel
from .risk_premium import RiskPremiumModel
from .universe_return import UniverseReturnFit

MANIFEST_FILE = "manifest.json"
COEFFICIENTS_FILE = "coefficients.json"

type _StoredModel = RankLinearModel | RiskPremiumModel

_RANK_LINEAR = "roboframework.rank-linear-model"
_RISK_PREMIUM = "roboframework.risk-premium-model"
_VALUE_KEYS = {
    _RANK_LINEAR: ("coefficients",),
    _RISK_PREMIUM: ("coefficients", "universe_return"),
}
_FORMAT_VERSION = 1
# 체크섬은 자기 자신을 덮을 수 없어, 계산할 때 그 자리에 이 값을 둔다.
_EMPTY_CHECKSUM = "0" * 64


class ModelFileError(ValueError):
    """저장된 모델이 깨졌거나 설명서와 맞지 않음.

    @doc: knowledge/semantic/design/Models.md#105-저장
    """


def save_model(model: _StoredModel, folder: str | os.PathLike[str]) -> None:
    """임시 폴더에 다 쓴 뒤 이름을 바꿔 저장한다. 이미 있는 폴더는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Models.md#105-저장
    """
    if not isinstance(model, RankLinearModel | RiskPremiumModel):
        raise TypeError(f"model must be a built-in prediction model, got {type(model).__name__}")
    manifest = manifest_to_json(model.manifest).encode("utf-8")
    files = {MANIFEST_FILE: manifest, COEFFICIENTS_FILE: _coefficients_file(model, manifest)}
    write_folder(files, folder)


def write_folder(files: Mapping[str, bytes], folder: str | os.PathLike[str]) -> None:
    """파일들을 임시 폴더에 다 쓴 뒤 이름을 바꾼다. 있는 폴더면 FileExistsError.

    @doc: knowledge/semantic/design/Models.md#116-저장-형식
    """
    target = Path(folder)
    # 이름 바꾸기는 빈 폴더를 조용히 덮으므로 따로 막는다.
    if os.path.lexists(target):
        raise FileExistsError(f"{target} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    temporary.mkdir()
    try:
        for name, content in files.items():
            path = temporary / name
            path.parent.mkdir(exist_ok=True)
            _write_durably(path, content)
        temporary.rename(target)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def load_model(folder: str | os.PathLike[str]) -> _StoredModel:
    """폴더에서 모델을 읽는다. 깨졌거나 서로 맞지 않으면 ModelFileError.

    @doc: knowledge/semantic/design/Models.md#105-저장
    """
    source = Path(folder)
    try:
        manifest_content = (source / MANIFEST_FILE).read_bytes()
        content = (source / COEFFICIENTS_FILE).read_bytes()
        manifest = manifest_from_json(manifest_content.decode("utf-8"))
        document = json.loads(content.decode("utf-8"))
        model_format = _check_header(document, manifest)
        _check_checksum(document["sha256"], manifest_content, content)
        return _build(model_format, manifest, document)
    except (TypeError, ValueError, OverflowError) as error:
        raise ModelFileError(f"cannot load model from {source}: {error}") from error


def _header(model_format: str, manifest: ModelManifest) -> dict[str, object]:
    return {
        "format": model_format,
        "format_version": _FORMAT_VERSION,
        "name": manifest.name,
        "version": manifest.version,
    }


def _coefficients_file(model: _StoredModel, manifest_content: bytes) -> bytes:
    values: dict[str, object] = {"coefficients": dict(model.coefficients)}
    model_format = _RANK_LINEAR
    if isinstance(model, RiskPremiumModel):
        model_format = _RISK_PREMIUM
        values["universe_return"] = asdict(model.universe_return)
    document = {
        **_header(model_format, model.manifest),
        **values,
        "sha256": _EMPTY_CHECKSUM,
    }
    text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    empty = text.encode("utf-8")
    return _with_checksum(empty, _EMPTY_CHECKSUM, _checksum(manifest_content, empty))


def _build(model_format: str, manifest: ModelManifest, document: dict[str, Any]) -> _StoredModel:
    coefficients = document["coefficients"]
    if model_format == _RANK_LINEAR:
        return RankLinearModel(manifest=manifest, coefficients=coefficients)
    return RiskPremiumModel(
        manifest=manifest,
        coefficients=coefficients,
        universe_return=UniverseReturnFit(**document["universe_return"]),
    )


def _checksum(manifest_content: bytes, empty_content: bytes) -> str:
    return hashlib.sha256(manifest_content + empty_content).hexdigest()


def _with_checksum(content: bytes, old: str, new: str) -> bytes:
    # 체크섬은 파일의 마지막 값이라, 뒤에서부터 찾은 첫 자리만 바꾼다.
    return new.encode("ascii").join(content.rsplit(old.encode("utf-8"), 1))


def _check_checksum(stored: object, manifest_content: bytes, content: bytes) -> None:
    if not isinstance(stored, str) or len(stored) != len(_EMPTY_CHECKSUM):
        raise ValueError(f"sha256 must be 64 hexadecimal digits, got {stored!r}")
    empty = _with_checksum(content, stored, _EMPTY_CHECKSUM)
    if _checksum(manifest_content, empty) != stored:
        raise ValueError("checksum does not match: the manifest or coefficients have changed")


def _check_header(document: object, manifest: ModelManifest) -> str:
    """머리 값과 키를 검사하고 모델의 형식 이름을 돌려준다."""
    if not isinstance(document, dict):
        raise ValueError(f"{COEFFICIENTS_FILE} must be a JSON object")
    model_format = document.get("format")
    if not isinstance(model_format, str) or model_format not in _VALUE_KEYS:
        raise ValueError(f"unknown model format {model_format!r}")
    expected = _header(model_format, manifest)
    if set(document) != {*expected, *_VALUE_KEYS[model_format], "sha256"}:
        raise ValueError(f"{COEFFICIENTS_FILE} has wrong keys {sorted(document)}")
    for key, value in expected.items():
        # 1.0이나 true가 정수 1과 같다고 비교되므로 타입도 본다.
        if type(document[key]) is not type(value) or document[key] != value:
            raise ValueError(f"{key} must be {value!r}, got {document[key]!r}")
    return model_format


def _write_durably(path: Path, content: bytes) -> None:
    with path.open("wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
