"""코드 툴의 격리에 넣는 `/code`의 내용과, 그것으로 정하는 계산 판과 검사 판.

@doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
"""

import hashlib
import json
import platform
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import roboframework

RUNNER_MODULE = "tool_runner"
PART_FILE = "part.py"
# 안에 넣는 엔진 파일. 새 파일이 저절로 따라 들어가지 않게 하나씩 적는다.
# @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
ENGINE_FILES = (
    "__init__.py",
    "market.py",
    "features/__init__.py",
    "features/beta_parts.py",
    "features/builtin_parts.py",
    "features/formula_text.py",
    "features/formula_values.py",
    "features/fundamental_inputs.py",
    "features/fundamental_parts.py",
    "features/history.py",
    "features/market_track.py",
    "features/market_view.py",
    "features/pairs.py",
    "features/parts.py",
    "features/past.py",
    "features/regime_parts.py",
    "features/selected.py",
    "features/sequence.py",
    "features/series.py",
    "features/table.py",
    "features/tool_columns.py",
    "features/windows.py",
)
# 가짜 자료나 판정이 바뀌면 올린다. 올리면 합격했던 툴을 모두 다시 검사한다.
# @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
CHECK_REVISION = 1


@dataclass(frozen=True)
class ToolVersions:
    """계산 판과 검사 판. parts는 그것을 만든 것으로, 사람이 무엇이 바뀌었는지 보게 기록에 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    compute: str
    check: str
    parts: Mapping[str, object]


def read_runner_code() -> Mapping[str, bytes]:
    """`/code` 안의 이름마다 파일의 바이트. 검사할 부품은 들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    package = Path(roboframework.__file__).parent
    files = {f"roboframework/{name}": (package / name).read_bytes() for name in ENGINE_FILES}
    files[f"{RUNNER_MODULE}.py"] = (Path(__file__).parent / f"{RUNNER_MODULE}.py").read_bytes()
    return files


def write_code(folder: Path, code: Mapping[str, bytes], part: bytes) -> None:
    """빈 폴더에 read_runner_code의 파일들과 부품을 쓴다. 격리 도구가 이 폴더를 실행마다 복사한다.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    for name, content in {**code, PART_FILE: part}.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def make_versions(code: Mapping[str, bytes], image: str, cpu: str) -> ToolVersions:
    """계산 판은 이미지의 ID, 넣는 파일들, CPU의 이름으로, 검사 판은 거기에 CHECK_REVISION을 더해 정한다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    files = {name: hashlib.sha256(content).hexdigest() for name, content in code.items()}
    parts: dict[str, object] = {"image": image, "files": _digest(files), "cpu": cpu}
    compute = _digest(parts)
    parts["check_revision"] = CHECK_REVISION
    return ToolVersions(
        compute=compute,
        check=_digest({"compute": compute, "check_revision": CHECK_REVISION}),
        parts=parts,
    )


def cpu_name() -> str:
    """이 기계의 CPU 이름. 알 수 없으면 기계의 종류.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    try:
        lines = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        name, _, value = line.partition(":")
        if name.strip() == "model name" and value.strip():
            return value.strip()
    return platform.machine()


def _digest(content: object) -> str:
    text = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
