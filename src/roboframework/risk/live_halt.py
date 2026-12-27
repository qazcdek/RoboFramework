"""실전의 긴급 정지를 볼 자리. 한도 파일의 `halt_file`은 컨테이너 안의 자리라, 정지 파일의 폴더를 따로 받아 함께 본다.

@doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
"""

import os
from dataclasses import dataclass
from pathlib import Path

from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME

# @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
LIVE_HALT_DIR_ENV = "ROBOFRAMEWORK_LIVE_HALT_DIR"


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveHalt:
    """본 것. state는 켜짐을 본 때만 참, 모든 자리에서 없는 것을 본 때만 거짓, 나머지는 None이고 problem이 까닭이다.

    problem은 텔레그램으로도 가므로 경로가 없다. 볼 수 없는 폴더는 folder에 따로 둔다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """

    state: bool | None
    problem: str | None = None
    folder: Path | None = None

    @property
    def detail(self) -> str | None:
        """터미널에 보일 까닭. 볼 수 없는 폴더의 경로까지 담는다.

        @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
        """
        return self.problem if self.folder is None else f"{self.problem}: {self.folder}"


def live_halt_file(folder: str | None) -> Path | None:
    """봇과 실전 매매 서비스가 함께 보는 정지 파일. 폴더를 주지 않았거나 절대 경로가 아니면 None이다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    text = (folder or "").strip()
    return Path(text) / DEFAULT_HALT_FILE_NAME if os.path.isabs(text) else None


def look_at_live_halt(folder: str | None, halt_file: Path | None) -> LiveHalt:
    """실전의 정지가 켜져 있는지. folder는 환경 변수의 폴더, halt_file은 한도 파일이 가리키는 것(읽지 못했으면 None)이다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    place = live_halt_file(folder)
    seen = [_state(path) for path in (place, halt_file) if path is not None]
    if True in seen:
        return LiveHalt(state=True)
    if place is None:
        return LiveHalt(state=None, problem=f"{LIVE_HALT_DIR_ENV}에 절대 경로가 없어 실전의 정지 파일이 어디 있는지 모른다")
    if halt_file is None:
        return LiveHalt(state=None, problem="실전의 한도 파일을 읽을 수 없다")
    if None in seen or not os.path.isdir(place.parent):
        # 폴더가 없는 것은 정지가 없는 것이 아니다.
        return LiveHalt(state=None, problem="정지 파일이나 그 폴더를 볼 수 없다", folder=place.parent)
    return LiveHalt(state=False)


def foreign_halt_problem(settings_path: Path, halt_file: Path, place: Path | None) -> str | None:
    """한도 파일의 `halt_file`이 실전의 자리가 아니면 까닭. 다른 계좌의 정지일 수 있어 지우지 않는다.

    실전의 자리는 정지 폴더의 `HALT`(place)와 한도 파일 옆의 `halt/HALT` 둘뿐이다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    if halt_file == place:
        return None
    # load_settings처럼 절대 경로로 바꿔 견준다. 링크와 `..`은 풀지 않는다.
    if halt_file != settings_path.absolute().parent / "halt" / DEFAULT_HALT_FILE_NAME:
        return f'한도 파일의 halt_file({halt_file})이 실전의 자리가 아니다. halt_file = "halt/HALT"로 고친다'
    if halt_file.parent.is_symlink() and (place is None or halt_file.parent.resolve() != place.parent.resolve()):
        return f"{halt_file.parent}가 다른 폴더를 가리키는 링크다"
    return None


def _state(path: Path) -> bool | None:
    try:
        os.lstat(path)  # 끊긴 링크도 있는 것이다
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True
