"""재현에 필요한 실행 코드, 계산 장치와 환경 변수의 기록.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import csv
import hashlib
import importlib.util
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Any

from roboframework._native import NATIVE
from roboframework.models.devices import AUTO, DEVICE_VARIABLE, Device

_VARIABLES = (
    DEVICE_VARIABLE, "BLIS_NUM_THREADS", "CUBLAS_WORKSPACE_CONFIG", "CUDA_DEVICE_ORDER",
    "CUDA_LAUNCH_BLOCKING", "CUDA_VISIBLE_DEVICES", "MKL_CBWR", "MKL_DYNAMIC", "MKL_NUM_THREADS",
    "NUMBA_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NVIDIA_TF32_OVERRIDE", "OMP_DYNAMIC", "OMP_NUM_THREADS",
    "OMP_SCHEDULE", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS", "PYTHONHASHSEED", "PYTORCH_ALLOC_CONF",
    "PYTORCH_CUDA_ALLOC_CONF", "RAYON_NUM_THREADS", "TORCH_ALLOW_TF32_CUBLAS_OVERRIDE", "TZ",
    "VECLIB_MAXIMUM_THREADS",
)
_PACKAGES = frozenset((
    "numpy", "pandas", "pyarrow", "roboframework", "roboframework-native", "safetensors", "scipy",
    "torch", "triton", "xgboost", "xgboost-cu12",
))
_ENGINE = Path(__file__).resolve().parents[1]
_COMMAND_TIMEOUT = 10
_ARCHIVE_TIMEOUT = 60
_COMMIT_MARKER = "ROBOFRAMEWORK_REPLAY_GIT_COMMIT"
_SOURCE_IDENTITY = ("git_commit", "engine_sha256", "uv_lock_sha256")
_SOURCE_PATH = Path("src") / "roboframework"
_LOCKFILE = Path("uv.lock")
_FULL_GIT_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def capture_runtime(devices: Mapping[str, str]) -> dict[str, Any]:
    """실행 코드를 실제 파일로 식별하고 계산 조건과 장치를 JSON으로 적는다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    chosen = _devices(devices)
    return {
        "code": _code_identity(_ENGINE),
        "python": {"implementation": sys.implementation.name, "version": sys.version},
        "machine": _machine_identity(),
        "packages": _package_identity(),
        "devices": chosen,
        "environment": {key: os.environ[key] for key in _VARIABLES if key in os.environ},
        "cuda": _cuda_identity() if Device.CUDA in chosen.values() else None,
    }


def replay_environment(record: Mapping[str, object]) -> dict[str, str]:
    """기록한 변수만 자식에게 복원하며, 실제 장치 하나가 정해졌으면 자동 선택을 고정한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    original = _recorded_environment(record.get("environment"))
    chosen = set(_devices(record.get("devices")).values())
    overlay = dict(original)
    if len(chosen) == 1 and overlay.get(DEVICE_VARIABLE) in (None, "", AUTO):
        overlay[DEVICE_VARIABLE] = next(iter(chosen))
    return {key: value for key, value in os.environ.items() if key not in _VARIABLES} | overlay


def prepare_replay_code(record: Mapping[str, object], directory: Path) -> dict[str, str]:
    """지금 코드가 다르면 기록한 커밋의 코드와 잠금 파일을 빈 임시 폴더에 펼쳐 검증한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    expected = record.get("code")
    if not isinstance(expected, Mapping):
        raise ValueError("the replay runtime has no code specification")
    current = _code_identity(_ENGINE)
    if all(current[key] == expected.get(key) for key in _SOURCE_IDENTITY):
        return {}
    commit = expected.get("git_commit")
    repository = _checkout(_ENGINE)
    if (
        not isinstance(commit, str) or _FULL_GIT_COMMIT.fullmatch(commit) is None
        or repository is None or _command(["git", "cat-file", "-t", commit], directory=repository) != "commit"
    ):
        raise ValueError("the recorded Git commit is unavailable locally; use the exact source in the specification")

    if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("the replay source directory must be an empty temporary directory")
    _extract_archive(repository, commit, directory)
    source = directory / _SOURCE_PATH
    lock = directory / _LOCKFILE
    if (
        not source.is_dir() or _tree_digest(source) != expected.get("engine_sha256")
        or not lock.is_file() or _file_digest(lock) != expected.get("uv_lock_sha256")
    ):
        raise ValueError("the recorded Git tree does not match the source fingerprints; use the exact recorded source")
    entries = [str(source.parent.resolve())]
    if inherited := os.environ.get("PYTHONPATH"):
        entries.append(inherited)
    return {"PYTHONPATH": os.pathsep.join(entries), _COMMIT_MARKER: commit}


def verify_runtime(record: Mapping[str, object]) -> None:
    """복원한 프로세스의 코드, 패키지, 장치와 환경이 다르면 학습 전에 거절한다.

    명세를 읽은 실행기는 실제 모델 장치 선택도 devices 값과 따로 대조한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    found = capture_runtime(_devices(record.get("devices")))
    different = [
        key for key in ("code", "python", "machine", "packages", "cuda")
        if found[key] != record.get(key)
    ]
    restored = replay_environment(record)
    expected = {key: restored[key] for key in _VARIABLES if key in restored}
    if found["environment"] not in (_recorded_environment(record.get("environment")), expected):
        different.append("environment variables")
    if different:
        raise ValueError(f"replay runtime differs in {', '.join(different)}")


def _devices(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or any(
        not isinstance(name, str) or not name or not isinstance(device, str) or device not in Device
        for name, device in value.items()
    ):
        raise ValueError("the replay runtime has invalid devices")
    return {name: str(device) for name, device in value.items()}


def _recorded_environment(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or any(
        key not in _VARIABLES or not isinstance(item, str) or "\0" in item
        for key, item in value.items()
    ):
        raise ValueError("the replay runtime has an invalid environment variable")
    return dict(value)


def _command(command: list[str], *, directory: Path | None = None) -> str | None:
    try:
        result = subprocess.run(
            command, cwd=directory, capture_output=True, text=True, check=True, timeout=_COMMAND_TIMEOUT,
            env=_local_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _code_identity(engine: Path) -> dict[str, object]:
    project = _source_project(engine)
    checkout = _checkout(engine)
    lock = project / _LOCKFILE if project is not None else None
    if checkout is not None:
        head = _command(["git", "rev-parse", "--verify", "HEAD"], directory=checkout)
    else:
        head = os.environ.get(_COMMIT_MARKER) if lock is not None and lock.is_file() else None
    if head is not None and _FULL_GIT_COMMIT.fullmatch(head) is None:
        raise ValueError("the replay runtime could not identify the Git commit")
    return {
        "git_commit": head,
        "engine_sha256": _tree_digest(engine),
        "uv_lock_sha256": _file_digest(lock) if lock is not None and lock.is_file() else None,
        "native_active": NATIVE,
        "native_sha256": _native_digest() if NATIVE else None,
    }


def _source_project(engine: Path) -> Path | None:
    return engine.parent.parent if engine.parent.name == "src" else None


def _checkout(engine: Path) -> Path | None:
    project = _source_project(engine)
    return project if project is not None and (project / ".git").exists() else None


def _local_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")} | {
        "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
    }


def _extract_archive(repository: Path, commit: str, directory: Path) -> None:
    try:
        with tempfile.TemporaryFile() as stream:
            subprocess.run(
                ["git", "archive", "--format=tar", commit, "--", _SOURCE_PATH.as_posix(), _LOCKFILE.as_posix()],
                cwd=repository, stdout=stream, stderr=subprocess.PIPE, check=True,
                timeout=_ARCHIVE_TIMEOUT, env=_local_environment(),
            )
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode="r:") as archive:
                members = archive.getmembers()
                if not all(_archive_member_allowed(member) for member in members):
                    raise ValueError("the recorded Git archive contains an unexpected file or link")
                archive.extractall(directory, members=members, filter="data")
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        raise ValueError("the recorded Git source could not be extracted; use the exact recorded source") from error


def _archive_member_allowed(member: tarfile.TarInfo) -> bool:
    relative = PurePosixPath(member.name)
    if relative.is_absolute() or ".." in relative.parts:
        return False
    if relative.as_posix() == _LOCKFILE.as_posix():
        return member.isfile()
    if relative.parts in (("src",), _SOURCE_PATH.parts):
        return member.isdir()
    return relative.parts[:2] == _SOURCE_PATH.parts and (member.isfile() or member.isdir())


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            continue
        if path.is_file() and path.suffix not in (".pyc", ".pyo"):
            digest.update(relative.as_posix().encode("utf-8") + b"\0" + _file_digest(path).encode("ascii"))
    return digest.hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _native_digest() -> str:
    spec = importlib.util.find_spec("roboframework_native")
    if spec is None or spec.origin is None or not Path(spec.origin).is_file():
        raise ValueError("the replay runtime cannot identify the active native extension")
    location = Path(spec.origin)
    return _tree_digest(location.parent) if spec.submodule_search_locations else _file_digest(location)


def _package_identity() -> dict[str, dict[str, str | None] | None]:
    found: dict[str, dict[str, str | None] | None] = dict.fromkeys(_PACKAGES)
    for dist in metadata.distributions():
        name = dist.metadata.get("Name", "").lower().replace("_", "-")
        if (name not in _PACKAGES and not name.startswith("nvidia-")) or found.get(name) is not None:
            continue
        record = dist.read_text("RECORD")
        found[name] = {
            "version": dist.version,
            "distribution_sha256": hashlib.sha256(record.encode("utf-8")).hexdigest() if record else None,
        }
    return dict(sorted(found.items()))


def _machine_identity() -> dict[str, object]:
    models: set[str] = set()
    if platform.system() == "Linux":
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition(":")
                if key.strip() in ("model name", "Hardware") and value.strip():
                    models.add(value.strip())
        except OSError:
            pass
    if platform.system() == "Darwin":
        brand = _command(["sysctl", "-n", "machdep.cpu.brand_string"])
        if brand:
            models.add(brand)
    return {
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "libc": list(platform.libc_ver()),
        "cpu_models": sorted(models or {platform.processor() or platform.machine()}),
        "available_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
    }


def _cuda_identity() -> list[dict[str, str]]:
    output = _command(["nvidia-smi", "--query-gpu=index,uuid,name,driver_version", "--format=csv,noheader"])
    if not output:
        raise ValueError("the replay runtime cannot identify the CUDA devices and NVIDIA driver")
    keys = ("index", "uuid", "name", "driver")
    rows = [tuple(item.strip() for item in row) for row in csv.reader(output.splitlines())]
    if not rows or any(len(row) != len(keys) or not all(row) for row in rows):
        raise ValueError("the replay runtime received invalid CUDA device information")
    return [dict(zip(keys, row, strict=True)) for row in rows]
