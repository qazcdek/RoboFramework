"""한도 파일이 정한 긴급 정지 파일의 자리를 본다: 폴더 밖인가, 두 자리가 같은 파일인가.

@doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
"""

import logging
import os
from collections.abc import Mapping
from pathlib import Path

from roboframework.risk.limits import SETTINGS_ENV, RiskSettingsError, load_settings
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import TelegramFolder

_LOG = logging.getLogger(LOGGER_NAME)
OUTSIDE_TEXT = (
    "[긴급 정지] 경고! 정지 파일이 위험 관리 폴더 밖으로 정해져 있어요. "
    "/halt 를 보내거나 앱에서 멈춰도 매매가 멈추지 않을 수 있어요!\n"
    "컴퓨터에서 한도 파일의 halt_file 줄을 지우거나 그 폴더 안의 이름으로 고치고, 봇과 매매 서비스를 다시 켜요. "
    "그때까지 급하면 증권사 앱에서 막아요."
)


def halt_file_of(settings_path: Path | None) -> Path | None:
    """한도 파일이 정한 정지 파일. 한도 파일을 읽을 수 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    if settings_path is None:
        return None
    try:
        return load_settings(settings_path).halt_file
    except RiskSettingsError:
        return None


def is_outside(settings_path: Path) -> bool:
    """정지 파일이 한도 파일의 폴더 밖인가. 링크를 푼 자리로 본다. 한도 파일을 읽을 수 없으면 거짓이다(따로 거부된다).

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    halt_file = halt_file_of(settings_path)
    if halt_file is None:
        return False
    folder = Path(os.path.realpath(Path(settings_path).absolute().parent))
    return folder not in Path(os.path.realpath(halt_file)).parents


def is_same_file(left: Path | None, right: Path | None) -> bool:
    """두 정지 파일이 같은 것인가. 아직 없는 파일도, 같은 폴더를 다른 이름으로 붙인 것도 가린다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    if left is None or right is None:
        return False
    first, second = Path(os.path.realpath(left)), Path(os.path.realpath(right))
    if first == second:
        return True
    pairs = [(first, second)]
    if first.name == second.name:
        pairs.append((first.parent, second.parent))
    for one, other in pairs:
        try:
            if os.path.samefile(one, other):
                return True
        except OSError:
            continue
    return False


def warn_if_outside(environ: Mapping[str, str], folder: TelegramFolder) -> None:
    """서비스가 켜질 때 정지 파일이 폴더 밖이면 로그와 보낼 함으로 크게 알린다. 서비스를 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1410-정지-파일의-자리
    """
    raw = environ.get(SETTINGS_ENV, "").strip()
    try:
        if not raw or not is_outside(Path(raw)):
            return
        _LOG.error("the halt file is outside the folder of %s; a halt may not stop trading", SETTINGS_ENV)
        folder.post_text(OUTSIDE_TEXT)
    except (OSError, ValueError, RuntimeError) as error:
        _LOG.error("cannot check or tell where the halt file is: %s", type(error).__name__)
