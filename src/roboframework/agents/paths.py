"""에이전트 폴더(`ROBOFRAMEWORK_AGENTS_DIR`)의 자리와 그 검사.

@doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from roboframework.agents.errors import AgentRefused
from roboframework.isolation.limits import protected_paths

# 에이전트 폴더의 절대 경로를 주는 변수.
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
AGENTS_DIR_ENV = "ROBOFRAMEWORK_AGENTS_DIR"
# 실행기 이름: 네 에이전트와 제안 실행기.
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
AGENT_NAMES = ("collect", "convert", "model", "trade", "execute")
# 실행기(AgentRunner)가 아니라 믿는 코드가 제안만 쓰는 이름. `proposals/`와 `runs/`에 자기 폴더를 갖는다.
# @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
RANDOM_PROPOSER = "random"
_FOLDER_NAMES = (*AGENT_NAMES, RANDOM_PROPOSER)
_FOLDERS = ("locks", "cards", "decisions", "tools", "proposals", "views", "collect", "runs")


def require_agent(name: str) -> str:
    """실행기 이름을 검사한다. AGENT_NAMES와 RANDOM_PROPOSER 밖이면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    if name not in _FOLDER_NAMES:
        raise ValueError(f"agent must be one of {_FOLDER_NAMES}")
    return name


@dataclass(frozen=True)
class AgentPaths:
    """에이전트 폴더 안의 자리(2.3).

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """

    root: Path

    @property
    def stop_file(self) -> Path:
        """사람이 만들면 모든 에이전트가 다음 할 일 전에 멈추는 파일."""
        return self.root / "STOP"

    @property
    def settings_file(self) -> Path:
        """사람만 고치는 에이전트 설정."""
        return self.root / "agents.toml"

    def lock_file(self, name: str) -> Path:
        """실행기 하나(또는 `cards`)의 잠금 파일."""
        return self.root / "locks" / f"{name}.lock"

    @property
    def cards_dir(self) -> Path:
        """전략 카드의 폴더."""
        return self.root / "cards"

    @property
    def decisions_dir(self) -> Path:
        """사람의 결정의 폴더."""
        return self.root / "decisions"

    @property
    def tools_dir(self) -> Path:
        """통계량 툴의 폴더."""
        return self.root / "tools"

    def proposals_dir(self, agent: str) -> Path:
        """그 에이전트의 제안 폴더."""
        return self.root / "proposals" / require_agent(agent)

    @property
    def views_dir(self) -> Path:
        """믿는 코드가 만든 평가 보기의 폴더."""
        return self.root / "views"

    def runs_dir(self, agent: str) -> Path:
        """그 실행기의 실행 기록 폴더."""
        return self.root / "runs" / require_agent(agent)


def agents_root(environ: Mapping[str, str]) -> Path:
    """`ROBOFRAMEWORK_AGENTS_DIR`을 읽어 check_agents_root로 검사한 진짜 경로. 없거나 비면 AgentRefused.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    value = environ.get(AGENTS_DIR_ENV, "").strip()
    if not value:
        raise AgentRefused(f"{AGENTS_DIR_ENV} is not set")
    return check_agents_root(Path(value), environ)


def check_agents_root(root: Path, environ: Mapping[str, str]) -> Path:
    """절대 경로이고, `/`나 홈 폴더 자신이 아니며, 격리의 protected_paths(저장소, `private/`, 데이터·매매 폴더,
    키의 자리)와 어느 쪽으로도 겹치지 않아야 한다. 걸리면 AgentRefused. 진짜 경로를 돌려준다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    if not isinstance(root, Path) or not root.is_absolute():
        raise AgentRefused(f"{AGENTS_DIR_ENV} must be an absolute path")
    real = Path(os.path.realpath(root))
    home = Path(os.path.realpath(environ.get("HOME") or Path.home()))
    if real == Path(real.anchor) or real == home:
        raise AgentRefused(f"{AGENTS_DIR_ENV} must not be / or the home folder")
    for protected in protected_paths(environ):
        if real == protected or protected in real.parents or real in protected.parents:
            raise AgentRefused(f"{AGENTS_DIR_ENV} overlaps a protected place ({protected.name})")
    return real


def prepare_folders(paths: AgentPaths) -> None:
    """2.3의 폴더들을 700으로 만든다(있으면 그대로).

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in _FOLDERS:
        (paths.root / name).mkdir(mode=0o700, exist_ok=True)
    check_folders(paths)


def check_folders(paths: AgentPaths) -> None:
    """에이전트 폴더와 그 아래 폴더(2.3의 것, 제안과 실행 기록의 에이전트마다의 폴더)가 심볼릭 링크면 AgentRefused.
    링크로 저장소나 데이터 폴더 안에 쓰게 되는 일을 막는다. 없는 폴더는 건너뛴다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    folders = [paths.root, *(paths.root / name for name in _FOLDERS)]
    for parent in ("proposals", "runs"):
        folders.extend(paths.root / parent / agent for agent in _FOLDER_NAMES)
    for folder in folders:
        if folder.is_symlink():
            raise AgentRefused(f"{folder.relative_to(paths.root.parent)} must not be a symbolic link")
