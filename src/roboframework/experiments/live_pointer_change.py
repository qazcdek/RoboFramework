"""실전의 가리키는 파일을 바꾼다: 때와 값의 짝을 보고, 있던 것을 남긴 뒤 바꿔 넣는다. 장부의 줄은 쓰지 않는다.

@doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
"""

import hashlib
import json
import os
import stat
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from os import PathLike
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.backtest import ResearchSettings
from roboframework.market import require_aware
from roboframework.storage.files import write_atomically, write_lock

from .full_history import FullHistory, require_eligible
from .journal import ExperimentJournal
from .live_pointer import PREVIOUS_FOLDER, LivePointer, PointerKind
from .policy_pointer import POINTER_FILE
from .targets import choose_live

_SEOUL = ZoneInfo("Asia/Seoul")
# 아침의 목표와 주문이 있는 동안. 이 사이에는 바꾸지 않는다.
_CLOSED_FROM, _CLOSED_TO = time(7), time(18)
# 다른 쪽이 바꾸는 동안 기다리는 한도. 자격까지 보아도 몇 초다.
_LOCK_SECONDS = 30.0


def write_live_pointer(
    folder: str | PathLike[str],
    pointer: LivePointer,
    *,
    journal: ExperimentJournal | None = None,
    allocations: ExperimentJournal | None = None,
    settings: ResearchSettings | None = None,
    full_history: FullHistory | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Path | None:
    """가리키는 파일을 바꾸고, 남긴 앞 파일의 자리를 돌려준다. 앞 파일이 없거나 내용이 같으면 None.

    현금이 아니면 세 기록이 꼭 있어야 하고, 목표를 만들 수 없는 짝이면 TargetsRefused나 ValueError다. 그때 있던 파일은
    그대로다. 다른 쪽이 바꾸고 있어 기다리다 못 하면 StorageError다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    if pointer.planned is None:
        raise ValueError("the pointer needs the hash of the planned line of the live ledger")
    place = Path(folder)
    if not place.is_dir() or place.is_symlink():
        raise ValueError(f"{place} is not a folder (links are not followed)")
    first_day = _first_day(pointer.changed_at)
    if (place / ".lock").is_symlink():
        raise ValueError(f"{place / '.lock'} is a link")
    with write_lock(place, _LOCK_SECONDS):
        _require_usable(place, pointer, first_day, journal, allocations, settings, full_history)

        def still_open() -> None:
            now = require_aware((clock or (lambda: datetime.now(UTC)))(), "clock")
            if _first_day(now) != first_day:
                raise ValueError(f"the pointer was made to be used from {first_day}, but it is {now.isoformat()} now")

        return _replace(place, pointer, still_open)


def _require_usable(
    place: Path,
    pointer: LivePointer,
    first_day: date,
    journal: ExperimentJournal | None,
    allocations: ExperimentJournal | None,
    settings: ResearchSettings | None,
    full_history: FullHistory | None,
) -> None:
    """현금이 아니면 첫날에 목표를 만들 수 있는 짝인지 본다."""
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


def _replace(place: Path, pointer: LivePointer, still_open: Callable[[], None]) -> Path | None:
    """잠금 안에서 있던 것을 남기고 바꾼다. 쓰기 바로 앞에 still_open을 부르고, 실패하면 있던 내용이 남는다."""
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
    still_open()
    try:
        _put(path, content)
    except BaseException as error:
        # 바꿔 넣은 뒤에 실패했으면 되돌린다. 실패했다고 답한 내용이 쓰이지 않게 한다.
        try:
            if before is None:
                path.unlink(missing_ok=True)
            elif path.read_bytes() != before:
                write_atomically(path, _writer(before))
        except OSError as undone:
            raise OSError(
                f"changing {path} failed ({error!r}) and so did putting the content before back ({undone!r}); "
                "the new content may be there, look at the file"
            ) from error
        raise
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


def _writer(content: bytes) -> Callable[[Path], None]:
    def write(temporary: Path) -> None:
        # 남은 임시 파일이 링크여도 그 너머에 쓰지 않는다.
        temporary.unlink(missing_ok=True)
        with temporary.open("xb") as stream:
            stream.write(content)

    return write


def _put(path: Path, content: bytes) -> None:
    write_atomically(path, _writer(content))
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
