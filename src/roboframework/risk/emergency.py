"""긴급 정지 파일 켜기·끄기·확인. 파일이 있으면 켜진 것이다.

@doc: knowledge/semantic/design/EngineRisk.md#51-파일
"""

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from roboframework.market import require_aware


def is_halted(halt_file: Path) -> bool:
    """긴급 정지 파일이 있으면 참. 확인할 수 없으면 안전한 쪽인 참이다. 주문을 막을지 정하는 데만 쓴다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    return halt_state(halt_file) is not False


def halt_state(halt_file: Path) -> bool | None:
    """긴급 정지 파일을 본 때만 참, 없는 것을 본 때만 거짓, 볼 수 없으면 None. 사람에게 알릴 때 쓴다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    try:
        os.stat(halt_file)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True


def halt(halt_file: Path, *, reason: str, now: datetime) -> bool:
    """긴급 정지를 켠다. 이미 켜져 있으면 건드리지 않고 거짓이다. 파일을 보지 못하면 OSError다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    if not isinstance(reason, str):
        raise TypeError(f"reason must be str, got {type(reason).__name__}")
    stamp = require_aware(now, "now").isoformat()
    halt_file = Path(halt_file)
    if halt_state(halt_file):
        return False
    note = json.dumps({"halted_at": stamp, "reason": reason}, ensure_ascii=False)
    # 이름 바꾸기로 만들어, 반쯤 쓴 파일을 읽는 일이 없게 한다.
    descriptor, temporary = tempfile.mkstemp(dir=halt_file.parent, prefix=".halt-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(note + "\n")
        os.replace(temporary, halt_file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    os.stat(halt_file)
    return True


def resume(halt_file: Path) -> bool:
    """긴급 정지를 끈다. 이미 꺼져 있었으면 거짓이다. 볼 수 없으면 OSError다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    try:
        os.unlink(halt_file)
    except FileNotFoundError:
        return False
    return True


def read_halt_note(halt_file: Path) -> str | None:
    """긴급 정지 파일의 내용. 없으면 None, 읽을 수 없으면 그 이유다.

    @doc: knowledge/semantic/design/EngineRisk.md#51-파일
    """
    try:
        return Path(halt_file).read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return None
    except OSError as error:
        return f"unreadable: {error}"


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
