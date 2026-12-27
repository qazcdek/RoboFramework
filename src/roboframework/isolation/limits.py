"""격리 실행의 한도, 실행 요청, 경로 검사, 호스트에서만 부르기.

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from roboframework.secrets.store import KEY_FILE_ENV, STORE_FILE_ENV

from .errors import SandboxRefused, SandboxUnavailable

DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
SUPABASE_SESSION_ENV = "ROBOFRAMEWORK_SUPABASE_SESSION"
# 에이전트 코드를 돌리는 이미지(deploy/sandbox.Dockerfile). 든 것이 바뀌면 판을 올린다.
# @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
SANDBOX_IMAGE = "roboframework-sandbox:2"
CONTAINER_MARKERS = (Path("/.dockerenv"), Path("/run/.containerenv"))
RUNTIMES = ("runc", "runsc")
DEFAULT_OUTPUTS = ("result.json", "*.safetensors", "*.npy")
# 이미지 이름과 앞말은 docker 인자로 들어가므로 옵션처럼 보이거나 공백이 든 값을 받지 않는다.
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]*")
_PREFIX = re.compile(r"[a-z][a-z0-9-]{0,30}")
_INPUT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
# 출력 이름의 무늬: 출력 이름의 글자(4.6)와 `*`, `?`만.
_OUTPUT_PATTERN = re.compile(r"[A-Za-z0-9._*?-]{1,255}")
# --mount의 값은 쉼표로, -v는 쌍점으로 나뉘므로 붙일 경로에 이런 글자를 두지 않는다.
_MOUNT_UNSAFE = re.compile(r"[,:\x00-\x1f\x7f]")
_REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class SandboxLimits:
    """한 번의 실행에 거는 한도(3.3). 모두 양수다.

    @doc: knowledge/semantic/design/Isolation.md#33-처음-값초안
    """

    wall_seconds: float = 1800.0
    answer_seconds: float = 60.0
    memory_mb: int = 8192
    cpus: float = 4.0
    pids: int = 256
    tmp_mb: int = 1024
    output_mb: int = 2048
    file_mb: int = 1024
    max_files: int = 16
    stdout_kb: int = 1024
    gpu: bool = False

    def __post_init__(self) -> None:
        for name in ("wall_seconds", "answer_seconds", "cpus"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a number")
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive")
        for name in ("memory_mb", "pids", "tmp_mb", "output_mb", "file_mb", "max_files", "stdout_kb"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(self.gpu, bool):
            raise ValueError("gpu must be a bool")
        if self.answer_seconds > self.wall_seconds:
            raise ValueError("answer_seconds must not exceed wall_seconds")
        if self.file_mb > self.output_mb:
            raise ValueError("file_mb must not exceed output_mb")
        if self.tmp_mb + self.output_mb >= self.memory_mb:
            raise ValueError("tmp_mb and output_mb count toward memory_mb and must be smaller together")


@dataclass(frozen=True)
class SandboxSpec:
    """무엇을 어떤 이미지로 돌릴지. 경로 검사는 돌리기 전에 `check_work_root`가 한다.

    `command`는 컨테이너 안에서 부를 명령 전체다(이미지의 진입점을 쓰지 않는다). `code_source`와
    `inputs`는 붙이지 않고 실행마다 새 폴더에 복사한다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """

    image: str
    command: tuple[str, ...]
    code_source: Path
    work_root: Path
    inputs: Mapping[str, Path] | None = None
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    runtime: str = "runc"
    name_prefix: str = "rf-sandbox"
    outputs: tuple[str, ...] = DEFAULT_OUTPUTS

    def __post_init__(self) -> None:
        require_image_name(self.image)
        command = self.command
        if not isinstance(command, tuple) or not command:
            raise SandboxRefused("command must be a non-empty tuple")
        if not all(isinstance(part, str) and part and "\x00" not in part for part in command):
            raise SandboxRefused("command parts must be non-empty strings without NUL")
        if self.runtime not in RUNTIMES:
            raise SandboxRefused(f"runtime must be one of {RUNTIMES}")
        if not isinstance(self.name_prefix, str) or not _PREFIX.fullmatch(self.name_prefix):
            raise SandboxRefused(f"bad name prefix {self.name_prefix!r}")
        if not isinstance(self.limits, SandboxLimits):
            raise SandboxRefused("limits must be SandboxLimits")
        for name in (self.inputs or {}):
            if not isinstance(name, str) or not _INPUT_NAME.fullmatch(name):
                raise SandboxRefused(f"bad input name {name!r}")
        if not isinstance(self.outputs, tuple) or not self.outputs or not all(
            isinstance(item, str) and _OUTPUT_PATTERN.fullmatch(item) for item in self.outputs
        ):
            raise SandboxRefused("outputs must be name patterns of letters, digits, '._-', '*' and '?'")


def require_image_name(name: object) -> None:
    """이미지의 이름표나 ID(`sha256:…`)의 꼴인지 본다. 옵션처럼 보이거나 공백이 들면 `SandboxRefused`다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    if not isinstance(name, str) or not _IMAGE.fullmatch(name):
        raise SandboxRefused(f"bad image name {name!r}")


def default_work_root(environ: Mapping[str, str]) -> Path:
    """3.4의 기본 작업 폴더: `${XDG_STATE_HOME:-~/.local/state}/roboframework/sandbox`.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    state = environ.get("XDG_STATE_HOME", "").strip()
    base = Path(state) if state and Path(state).is_absolute() else _home(environ) / ".local" / "state"
    return base / "roboframework" / "sandbox"


def protected_paths(environ: Mapping[str, str]) -> tuple[Path, ...]:
    """작업 폴더와 어느 쪽으로도 겹치면 안 되는 자리: 저장소, `private/`, 데이터 폴더, 키, 계좌.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    home = _home(environ)
    config = _xdg(environ, "XDG_CONFIG_HOME", home / ".config")
    data = _xdg(environ, "XDG_DATA_HOME", home / ".local" / "share")
    found: list[Path] = [config / "secrets.key", data / "secrets.json"]
    if (_REPO_ROOT / "pyproject.toml").is_file():
        found += [_REPO_ROOT, _REPO_ROOT / "private"]
    for name in (DATA_DIR_ENV, TRADING_DIR_ENV, SUPABASE_SESSION_ENV, KEY_FILE_ENV, STORE_FILE_ENV):
        value = environ.get(name, "").strip()
        if value:
            found.append(Path(value).expanduser())
    return tuple(dict.fromkeys(_real(path) for path in found))


def check_work_root(work_root: Path, environ: Mapping[str, str]) -> Path:
    """작업 폴더를 검사해 진짜 경로를 돌려준다. 걸리면 `SandboxRefused`.

    홈 폴더 자신이나 `/`, 상대 경로, 붙일 수 없는 글자, 보호할 자리와 겹치는 곳을 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    if not isinstance(work_root, Path) or not work_root.is_absolute():
        raise SandboxRefused("work_root must be an absolute path")
    real = _real(work_root)
    if _MOUNT_UNSAFE.search(str(real)):
        raise SandboxRefused("work_root holds characters that cannot be mounted")
    home = _real(_home(environ))
    if real == Path("/") or real == home or real in home.parents:
        raise SandboxRefused("work_root must not be / or the home folder or above it")
    for guarded in protected_paths(environ):
        if real == guarded or real.is_relative_to(guarded) or guarded.is_relative_to(real):
            raise SandboxRefused(f"work_root overlaps a protected place: {guarded}")
    return real


def require_host(
    environ: Mapping[str, str], markers: Sequence[Path] = CONTAINER_MARKERS
) -> None:
    """컨테이너 안에서 부르면 `SandboxUnavailable`. 붙이는 경로는 호스트의 경로이기 때문이다.

    @doc: knowledge/semantic/design/Isolation.md#1-범위와-원칙
    """
    if environ.get("container", "").strip():
        raise SandboxUnavailable("called inside a container; run the sandbox from the host")
    for marker in markers:
        if os.path.lexists(marker):
            raise SandboxUnavailable(f"called inside a container ({marker}); run from the host")


def _home(environ: Mapping[str, str]) -> Path:
    value = environ.get("HOME", "").strip()
    return Path(value) if value and Path(value).is_absolute() else Path.home()


def _xdg(environ: Mapping[str, str], name: str, fallback: Path) -> Path:
    value = environ.get(name, "").strip()
    return Path(value) if value and Path(value).is_absolute() else fallback


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))
