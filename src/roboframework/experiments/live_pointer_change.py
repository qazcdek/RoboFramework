"""실전의 가리키는 파일을 바꾼다: 때와 값의 짝을 보고, 있던 것을 남긴 뒤 바꿔 넣는다. 장부의 줄은 쓰지 않는다.

@doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
"""

import hashlib
import json
import os
import stat
from datetime import UTC, date, datetime, time, timedelta
from os import PathLike
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.backtest import ResearchSettings
from roboframework.storage.files import write_atomically

from .full_history import FullHistory, require_eligible
from .journal import ExperimentJournal
from .live_pointer import PREVIOUS_FOLDER, LivePointer, PointerKind
from .policy_pointer import POINTER_FILE
from .targets import choose_live

_SEOUL = ZoneInfo("Asia/Seoul")
# 아침의 목표와 주문이 있는 동안. 이 사이에는 바꾸지 않는다.
_CLOSED_FROM, _CLOSED_TO = time(7), time(18)


def write_live_pointer(
    folder: str | PathLike[str],
    pointer: LivePointer,
    *,
    journal: ExperimentJournal | None = None,
    allocations: ExperimentJournal | None = None,
    settings: ResearchSettings | None = None,
    full_history: FullHistory | None = None,
) -> Path | None:
    """가리키는 파일을 바꾸고, 남긴 앞 파일의 자리를 돌려준다. 앞 파일이 없거나 내용이 같으면 None.

    현금이 아니면 세 기록이 꼭 있어야 하고, 목표를 만들 수 없는 짝이면 TargetsRefused나 ValueError다. 그때 있던 파일은
    그대로다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    if pointer.planned is None:
        raise ValueError("the pointer needs the hash of the planned line of the live ledger")
    place = Path(folder)
    if not place.is_dir() or place.is_symlink():
        raise ValueError(f"{place} is not a folder (links are not followed)")
    first_day = _first_day(pointer.changed_at)
    if pointer.kind is not PointerKind.CASH:
        if journal is None or allocations is None or settings is None:
            raise ValueError("a pointer that is not cash needs the two journals and the research settings")
        chosen, _ = choose_live(
            place, pointer, first_day, journal=journal, allocations=allocations, settings=settings
        )
        if pointer.prediction is not None and pointer.prediction.full_history:
            if full_history is None:
                raise ValueError("the pointer learns from the full history; give the two ledgers")
            require_eligible(full_history, chosen.experiment, settings)
    content = (json.dumps(pointer.to_document(), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    path = place / POINTER_FILE
    before = _current(path)
    if before == content:
        return None
    kept = None
    if before is not None:
        moment = pointer.changed_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
        kept = place / PREVIOUS_FOLDER / f"{moment}-{hashlib.sha256(before).hexdigest()[:16]}.json"
        if kept.parent.is_symlink():
            raise ValueError(f"{kept.parent} is a link")
        _put(kept, before)
    _put(path, content)
    return kept


def _first_day(changed_at: datetime) -> date:
    """이 파일이 쓰일 수 있는 첫날. 바꾸지 않는 때면 ValueError."""
    moment = changed_at.astimezone(_SEOUL)
    if _CLOSED_FROM <= moment.time() < _CLOSED_TO:
        raise ValueError(f"the live pointer is not changed between 07:00 and 18:00 in Seoul, got {moment.isoformat()}")
    return moment.date() if moment.time() < _CLOSED_FROM else moment.date() + timedelta(days=1)


def _current(path: Path) -> bytes | None:
    """지금 파일의 내용 그대로. 깨진 것도 읽는다. 없으면 None이고, 보통 파일이 아니면 ValueError."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(found.st_mode):
        raise ValueError(f"{path} is not a regular file")
    return path.read_bytes()


def _put(path: Path, content: bytes) -> None:
    def write(temporary: Path) -> None:
        # 남은 임시 파일이 링크여도 그 너머에 쓰지 않는다.
        temporary.unlink(missing_ok=True)
        with temporary.open("xb") as stream:
            stream.write(content)

    write_atomically(path, write)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
