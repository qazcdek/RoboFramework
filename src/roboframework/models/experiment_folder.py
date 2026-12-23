"""실험대로 학습한 모델을 폴더 하나에 저장하고 읽는다.

@doc: knowledge/semantic/design/Models.md#116-저장-형식
"""

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

from roboframework.features import PartKind, find_part

from .architecture import Architecture, choose_architecture_device, load_architecture
from .calibration import Calibration
from .devices import Device, DeviceUse
from .experiment import Experiment, experiment_from_json, experiment_to_json
from .experiment_model import ExperimentModel
from .fitted_features import FILE_NAME as _FITTED_FILE
from .fitted_features import fitted_from_bytes, fitted_to_bytes
from .manifest_json import manifest_from_json, manifest_to_json
from .model_folder import ModelFileError, write_folder

_MANIFEST = "manifest.json"
_EXPERIMENT = "experiment.json"
_CALIBRATION = "calibration.json"
_CHECKSUMS = "checksums.json"
_MODEL_PREFIX = "model/"
_DEVICE = "training_device"
_FORMAT = "roboframework.experiment-model"
_FORMAT_VERSION = 1
# 읽을 때 코드를 실행하는 형식(pickle 등)을 막는다.
_MODEL_FILE = re.compile(r"[a-z0-9][a-z0-9_-]*\.(json|txt|safetensors)")


def save_experiment_model(model: ExperimentModel, folder: str | os.PathLike[str]) -> None:
    """임시 폴더에 다 쓴 뒤 이름을 바꿔 저장한다. 이미 있는 폴더는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Models.md#116-저장-형식
    """
    if not isinstance(model, ExperimentModel):
        raise TypeError(f"model must be ExperimentModel, got {type(model).__name__}")
    files = {
        _MANIFEST: manifest_to_json(model.manifest).encode("utf-8"),
        _EXPERIMENT: _to_bytes(
            _experiment_record(model.experiment) | {_DEVICE: asdict(model.training_device)}
        ),
    }
    if model.calibration is not None:
        files[_CALIBRATION] = _to_bytes(model.calibration.to_document())
    model_files = model.fitted.to_files()
    check_model_files(model_files)
    if _FITTED_FILE in model_files:
        raise ValueError(f"the architecture must not write {_FITTED_FILE}")
    files.update({_MODEL_PREFIX + name: content for name, content in model_files.items()})
    if model.fitted_features:
        files[_MODEL_PREFIX + _FITTED_FILE] = fitted_to_bytes(model.fitted_features)
    files[_CHECKSUMS] = _to_bytes(_checksum_document(files))
    write_folder(files, folder)


def check_model_files(files: Mapping[str, bytes]) -> None:
    """구조가 낸 파일이 하나 이상이고 이름과 내용의 형식이 허락한 것인지 검사한다.

    @doc: knowledge/semantic/design/Models.md#116-저장-형식
    """
    if not files:
        raise ValueError("the architecture gave no file to save")
    for name, content in files.items():
        if not isinstance(name, str) or not _MODEL_FILE.fullmatch(name):
            raise ValueError(f"model file name is not allowed: {name!r}")
        if not isinstance(content, bytes):
            raise TypeError(f"{name} must be bytes, got {type(content).__name__}")


def load_experiment_model(
    folder: str | os.PathLike[str], *, device: str | None = None
) -> ExperimentModel:
    """폴더에서 모델을 읽는다. 바뀌었거나 부품의 판이 다르면 ModelFileError.

    @doc: knowledge/semantic/design/Models.md#116-저장-형식
    """
    source = Path(folder)
    # 폴더가 없으면 깨진 모델이 아니라 없는 것이라 FileNotFoundError를 그대로 낸다.
    files = _read_files(source)
    try:
        _check_checksums(files.pop(_CHECKSUMS), files)
        experiment, training_device = _read_experiment_record(_from_bytes(files.pop(_EXPERIMENT)))
        manifest = manifest_from_json(files.pop(_MANIFEST).decode("utf-8"))
        calibration = None
        if _CALIBRATION in files:
            calibration = Calibration.from_document(_from_bytes(files.pop(_CALIBRATION)))
        architecture = cast(
            Architecture, find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
        )
        use = choose_architecture_device(architecture, device)
        fitted_features = None
        if experiment.fitted_features:
            fitted_features = fitted_from_bytes(files.pop(_MODEL_PREFIX + _FITTED_FILE), experiment)
        fitted = load_architecture(
            architecture,
            {name.removeprefix(_MODEL_PREFIX): content for name, content in files.items()},
            use.device,
        )
        return ExperimentModel(
            experiment=experiment,
            fitted=fitted,
            manifest=manifest,
            training_device=training_device,
            inference_device=use,
            calibration=calibration,
            fitted_features=fitted_features,
        )
    except (LookupError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ModelFileError(f"cannot load model from {source}: {error}") from error


def _experiment_record(experiment: Experiment) -> dict[str, object]:
    return {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "experiment": json.loads(experiment_to_json(experiment)),
        "experiment_id": experiment.id,
        "parts": experiment.part_revisions,
        "engine_version": version("roboframework"),
    }


def _read_experiment_record(document: object) -> tuple[Experiment, DeviceUse]:
    if not isinstance(document, dict) or "experiment" not in document:
        raise ValueError(f"{_EXPERIMENT} must have an experiment")
    # 장치를 적기 전에 저장한 모델은 모두 CPU에서 학습했다.
    device = document.pop(_DEVICE, {"device": Device.CPU})
    if not isinstance(device, dict):
        raise ValueError(f"{_DEVICE} must be a JSON object")
    experiment = experiment_from_json(json.dumps(document["experiment"]))
    expected = _experiment_record(experiment)
    # 엔진 버전은 남겨 두기만 하고, 계산이 같은지는 부품의 판으로 본다.
    expected["engine_version"] = document.get("engine_version")
    if document.get("parts") != expected["parts"]:
        raise ValueError(
            f"model was trained with parts {document.get('parts')}, now {expected['parts']}"
        )
    if document != expected:
        raise ValueError(f"{_EXPERIMENT} does not match its experiment")
    return experiment, DeviceUse(**device)


def _checksum_document(files: Mapping[str, bytes]) -> dict[str, Any]:
    return {
        "format": "roboframework.checksums",
        "format_version": 1,
        "sha256": {name: hashlib.sha256(files[name]).hexdigest() for name in sorted(files)},
    }


def _check_checksums(content: bytes, files: Mapping[str, bytes]) -> None:
    """체크섬 파일이 지금 파일들로 다시 만든 것과 바이트까지 같은지 본다."""
    current = _checksum_document(files)
    if content == _to_bytes(current):
        return
    recorded = _from_bytes(content)
    before = recorded.get("sha256") if isinstance(recorded, dict) else None
    if not isinstance(before, dict):
        raise ValueError(f"{_CHECKSUMS} must have the checksums of files")
    after = current["sha256"]
    raise ValueError(
        f"checksums do not match: added {sorted(set(after) - set(before))}, "
        f"missing {sorted(set(before) - set(after))}, "
        f"changed {sorted(name for name in set(after) & set(before) if after[name] != before[name])}"
    )


def _read_files(source: Path) -> dict[str, bytes]:
    """폴더의 모든 파일. 이름은 폴더에서의 상대 경로다."""
    files = {}
    for path in sorted(source.iterdir()):
        children = sorted(path.iterdir()) if path.is_dir() and not path.is_symlink() else [path]
        if not children:
            raise ModelFileError(f"{path} must not be an empty folder")
        for child in children:
            if child.is_symlink() or not child.is_file():
                raise ModelFileError(f"{child} must be a regular file")
            files[child.relative_to(source).as_posix()] = child.read_bytes()
    return files


def _to_bytes(document: object) -> bytes:
    text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return text.encode("utf-8")


def _from_bytes(content: bytes) -> object:
    return json.loads(content.decode("utf-8"))
