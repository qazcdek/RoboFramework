"""에이전트 폴더(`ROBOFRAMEWORK_AGENTS_DIR`)의 자리와 그 검사.

@doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
"""

import errno
import os
import shutil
import stat
import tempfile
import time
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
# 사람의 손대기가 쓰는 것만 모은 폴더. 텔레그램 봇에는 이 폴더만 쓰기로 붙인다(나머지는 읽기 전용).
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
CONTROL_FOLDER = "control"
_CONTROL_TEMP_PREFIX = ".tmp-control-"
# 만들다 죽어 남은 임시 control 폴더로 보는 나이(초). 그보다 새것은 다른 프로세스가 만드는 중일 수 있다.
# @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
STALE_CONTROL_SECONDS = 3600
_CONTROL_FOLDERS = (CONTROL_FOLDER, f"{CONTROL_FOLDER}/decisions")
# 처음부터 만들지는 않고 심볼릭 링크인지만 본다. 부탁을 적을 때 생긴다.
_RECHECK_FOLDER = f"{CONTROL_FOLDER}/recheck"
_FOLDERS = ("locks", "cards", "tools", "proposals", "views", "collect", "runs")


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
        """사람이 만들면 모든 에이전트가 다음 할 일 전에 멈추는 파일. 멈췄는지는 stopped로 본다."""
        return self.control_dir / "STOP"

    @property
    def old_stop_file(self) -> Path:
        """`STOP`의 옛 자리(폴더 맨 위). 새로 만들지 않지만, 있으면 멈춘 것이다."""
        return self.root / "STOP"

    @property
    def control_dir(self) -> Path:
        """사람의 손대기가 쓰는 것의 폴더(CONTROL_FOLDER): `STOP`, 결정, 카드의 잠금, 주간 요약을 보낸 기록."""
        return self.root / CONTROL_FOLDER

    def stopped(self) -> bool:
        """사람이 멈췄는지. 새 자리나 옛 자리에 `STOP`이 있으면(무엇이든, 링크도) 참이다. control 폴더가 폴더가 아니거나
        볼 수 없거나, 쓰던 폴더(used)에 없으면 멈췄는지 알 수 없으므로 참이다. 아직 쓴 적이 없는 폴더에 없으면 거짓이다.

        @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
        """
        control = None
        try:
            control = os.lstat(self.control_dir)
            if not stat.S_ISDIR(control.st_mode):
                return True
        except FileNotFoundError:
            if self.used():
                return True
        except OSError:
            return True
        if self._stop_seen():
            return True
        if control is None:
            return False
        try:  # 보는 사이에 control이 사라지거나 바뀌었으면 STOP이 없다고 본 것을 믿을 수 없다.
            now = os.lstat(self.control_dir)
        except OSError:
            return True
        if (now.st_dev, now.st_ino) != (control.st_dev, control.st_ino):
            return True
        # 지운 폴더의 번호를 새 폴더가 바로 다시 쓸 수 있어, 번호가 같아도 STOP을 한 번 더 본다.
        return self._stop_seen()

    def _stop_seen(self) -> bool:
        for path in (self.stop_file, self.old_stop_file):
            try:
                os.lstat(path)
            except FileNotFoundError:
                continue
            except OSError:
                pass
            return True
        return False

    @property
    def settings_file(self) -> Path:
        """사람만 고치는 에이전트 설정."""
        return self.root / "agents.toml"

    def lock_file(self, name: str) -> Path:
        """실행기 하나의 잠금 파일. `cards`의 것은 봇도 쥐므로 control 폴더에 있다."""
        if name == "cards":
            return self.control_dir / "cards.lock"
        return self.root / "locks" / f"{name}.lock"

    @property
    def cards_dir(self) -> Path:
        """전략 카드의 폴더."""
        return self.root / "cards"

    def used(self) -> bool:
        """이미 쓰던 에이전트 폴더인지: 잠금 말고 2.3의 하위 폴더가 하나라도 있으면 참(잠금은 첫 회차가 먼저 만든다)."""
        return any(os.path.lexists(self.root / name) for name in _FOLDERS if name != "locks")

    @property
    def decisions_dir(self) -> Path:
        """사람의 결정의 폴더."""
        return self.control_dir / "decisions"

    @property
    def recheck_dir(self) -> Path:
        """떨어진 코드 툴을 다시 검사해 달라는 사람의 부탁의 폴더."""
        return self.root / _RECHECK_FOLDER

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
    """2.3의 폴더들을 700으로 만든다(있으면 그대로). control 폴더는 아직 쓴 적이 없는 폴더에만 만든다. 쓰던 폴더에
    없으면 `STOP`이 함께 사라졌을 수 있어 만들지 않고, 사람이 `stop`이나 `resume`을 할 때까지 멈춘 것으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if paths.control_dir.exists() or not paths.used():
        for name in _CONTROL_FOLDERS:
            (paths.root / name).mkdir(mode=0o700, exist_ok=True)
    for name in _FOLDERS:
        (paths.root / name).mkdir(mode=0o700, exist_ok=True)
    check_folders(paths)


def keep_control(paths: AgentPaths) -> None:
    """control 폴더에 쓰기 앞에 부른다. 쓰던 폴더에 없으면 `STOP`과 함께 만든다: 없는 동안은 멈춘 것이므로(stopped),
    다른 것을 쓰다가 폴더가 생겨 다시 도는 일이 없게 한다. 있으면 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    if not os.path.lexists(paths.control_dir):
        if paths.used():
            make_stopped_control(paths)
        else:
            paths.control_dir.mkdir(mode=0o700, parents=True, exist_ok=True)


def make_stopped_control(paths: AgentPaths) -> None:
    """`STOP`이 든 control 폴더를 한 번에 나타나게 만든다: 임시 폴더에 `STOP`을 넣은 뒤 이름을 바꾼다. 먼저 만들고 나중에
    쓰면 그 사이나 쓰기가 실패한 때 멈춤이 풀린다. 실패하면 임시 폴더를 치우고 예외를 낸다. 그 사이 다른 프로세스가 만든
    비지 않은 control이 있으면 그것을 그대로 둔다. 만들다 죽어 STALE_CONTROL_SECONDS 넘게 남은 임시 폴더는 먼저 치운다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _remove_stale_controls(paths.root)
    temporary = Path(tempfile.mkdtemp(prefix=_CONTROL_TEMP_PREFIX, dir=paths.root))
    try:
        (temporary / paths.stop_file.name).touch(mode=0o600)
        _sync(temporary)
        try:
            os.rename(temporary, paths.control_dir)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
        _sync(paths.root)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _remove_stale_controls(root: Path) -> None:
    for path in root.glob(f"{_CONTROL_TEMP_PREFIX}*"):
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and time.time() - info.st_mtime > STALE_CONTROL_SECONDS:
            shutil.rmtree(path, ignore_errors=True)


def _sync(folder: Path) -> None:
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def check_folders(paths: AgentPaths) -> None:
    """에이전트 폴더와 그 아래 폴더(2.3의 것, 제안과 실행 기록의 에이전트마다의 폴더)가 심볼릭 링크면 AgentRefused.
    링크로 저장소나 데이터 폴더 안에 쓰게 되는 일을 막는다. 없는 폴더는 건너뛴다.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """
    folders = [paths.root, *(paths.root / name for name in (*_CONTROL_FOLDERS, _RECHECK_FOLDER, *_FOLDERS))]
    for parent in ("proposals", "runs"):
        folders.extend(paths.root / parent / agent for agent in _FOLDER_NAMES)
    for folder in folders:
        if folder.is_symlink():
            raise AgentRefused(f"{folder.relative_to(paths.root.parent)} must not be a symbolic link")
