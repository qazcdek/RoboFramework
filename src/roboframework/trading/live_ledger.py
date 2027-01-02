"""실전 장부: 실제 돈에 어느 묶음이 언제부터 들어 있었는지를 덧붙이기만 하는 파일로 남기고, 달마다의 답을 낸다.

주문하지도, 계좌를 조회하지도, 가리키는 파일을 바꾸지도 않는다. 읽을 수 없거나 앞뒤가 맞지 않으면 "실전 없음"이 아니라 모름
(LiveLedgerError)이다.

@doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
"""

import fcntl
import hashlib
import json
import os
import re
import time as clock
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from io import FileIO
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.trading.bundle_month import Bundle, TradingDayCalendar

# @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
LEDGER_FILE_NAME = "bundles.jsonl"
# @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
HEAD_FILE_NAME = "bundles.head.json"
# 읽는 쪽이 남이 쥔 잠금을 기다리는 한도. 넘으면 모름이다.
# @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
READ_LOCK_SECONDS = 5.0
_LOCK_POLL_SECONDS = 0.05

_START = "0" * 64  # 첫 줄의 앞줄 해시
_CASH = {"cash": True}
_BY = ("command", "button", "rollback", "leave", "pilot")
_SEOUL = ZoneInfo("Asia/Seoul")
# 이때부터 적은 것은 그날의 목표에 쓰이지 않는다(EngineLive.md 4.3).
_MORNING = time(7, 0)
_HASH = re.compile(r"[0-9a-f]{64}")
_COMMON = {"number", "type", "at", "previous", "sha256"}
_FIELDS = {
    "opened": set(),
    "planned": {"from", "bundle", "pointer", "month", "reason", "by"},
    "entered": {"planned"},
    "cancelled": {"planned", "reason"},
    "length": {"from", "experiment_id", "account", "reason"},
}


class LiveLedgerError(Exception):
    """장부를 모르거나(없음, 깨짐, 쓰다 끊김, 끝맺지 않은 바꾸기) 적을 수 없다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """


class LiveLedgerCut(LiveLedgerError):
    """장부나 머리 파일을 쓰다 끊겼다. `live repair`가 맞춘다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveChange:
    """묶음을 바꾸는 `planned` 한 줄. bundle이 None이면 현금이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """

    number: int
    sha256: str
    at: datetime
    first_day: date
    bundle: Bundle | None
    pointer: str
    month: str | None
    reason: str | None
    by: str
    pilot: str | None = None

    def is_pointer(self, document: Mapping[str, Any]) -> bool:
        """가리키는 파일의 내용이 이 줄이 넣으려던 것인지. 내용의 해시와, 파일에 적힌 이 줄의 해시를 함께 본다.

        @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
        """
        return document.get("planned") == self.sha256 and pointer_digest(document) == self.pointer


@dataclass(frozen=True, slots=True, kw_only=True)
class TestedLength:
    """1층이 시험한 길이로 돌아갔다는 `length` 한 줄.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """

    __test__ = False  # pytest가 시험으로 모으지 않게 한다

    number: int
    first_day: date
    experiment_id: str
    account: AccountMode
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveLedger:
    """온전히 읽은 장부. entered는 끝맺은 바꾸기, pending은 끝맺지 않은 것, tested_length는 마지막 `length` 줄이다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """

    entered: tuple[LiveChange, ...] = ()
    pending: LiveChange | None = None
    tested_length: TestedLength | None = None

    @property
    def current(self) -> LiveChange | None:
        """마지막으로 들어간 것(현금도 듦). 아직 하나도 없으면 None이다. 끝맺지 않은 바꾸기가 있으면 LiveLedgerError다.

        @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
        """
        self._require_finished()
        return self.entered[-1] if self.entered else None

    def month_bundle(self, month: str, calendar: TradingDayCalendar) -> Bundle | None:
        """그달에 현금이 아닌 묶음이 들어 있던 마지막 거래일의 묶음. 그런 날이 없으면 None이다. 끝맺지 않은 바꾸기가 있거나
        거래일을 모르면 예외다.

        @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
        """
        self._require_finished()
        for day in reversed(_days(month)):
            change = next((item for item in reversed(self.entered) if item.first_day <= day), None)
            if change is not None and change.bundle is not None and calendar.is_trading_day(day):
                return change.bundle
        return None

    def _require_finished(self) -> None:
        if self.pending is not None:
            raise LiveLedgerError(f"the change planned in line {self.pending.number} is not finished")


def pointer_digest(document: Mapping[str, Any]) -> str:
    """`planned` 칸을 뺀 가리키는 파일의 내용의 해시. 그 칸에는 장부의 줄의 해시가 들어가므로 빼야 서로 맞물리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    return _digest({name: value for name, value in document.items() if name != "planned"})


# ---- 읽기 --------------------------------------------------------------------------------


def read_ledger(folder: Path) -> LiveLedger:
    """장부를 읽는다. 없거나, 깨졌거나, 쓰다 끊겼거나, 머리 파일과 맞지 않거나, 남이 READ_LOCK_SECONDS를 넘게
    잠그고 있으면 LiveLedgerError다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    with _locked(folder, os.O_RDONLY, fcntl.LOCK_SH) as stream:
        return _whole(folder, stream).ledger()


@dataclass(slots=True)
class _Replay:
    """줄을 앞에서부터 이은 상태. 읽기와 쓰기가 같은 규칙을 쓴다. 어긋나면 ValueError, KeyError, TypeError다."""

    hashes: list[str] = field(default_factory=lambda: [_START])
    at: datetime | None = None
    entered: list[LiveChange] = field(default_factory=list)
    pending: LiveChange | None = None
    tested_length: TestedLength | None = None

    def ledger(self) -> LiveLedger:
        return LiveLedger(entered=tuple(self.entered), pending=self.pending, tested_length=self.tested_length)

    def sealed(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """다음 줄이 될 기록에 번호와 해시를 붙인다."""
        found = {**record, "number": len(self.hashes), "previous": self.hashes[-1]}
        return {**found, "sha256": _digest(found)}

    def add(self, record: Mapping[str, Any]) -> None:
        kind = record["type"]
        if kind not in _FIELDS:
            raise ValueError("the line has an unknown type")
        fields = set(record)
        if kind == "planned" and "pilot" in fields:
            fields.remove("pilot")
            if not isinstance(record["pilot"], str) or not _HASH.fullmatch(record["pilot"]):
                raise ValueError("pilot must be a sha256")
        if fields != _COMMON | _FIELDS[kind]:
            raise ValueError("the line has wrong fields")
        # 값으로 견주면 2.0과 true가 2와 1로 보인다.
        body = {name: record[name] for name in set(record) - {"number", "previous", "sha256"}}
        if _canonical(record) != _canonical(self.sealed(body)):
            raise ValueError("the line does not follow the one before it")
        if (kind == "opened") != (len(self.hashes) == 1):
            raise ValueError("only the first line opens the ledger")
        at = require_aware(datetime.fromisoformat(record["at"]), "at")
        if self.at is not None and at < self.at:
            raise ValueError("the time is before the last line")
        if kind == "planned":
            self._plan(record, at)
        elif kind == "length":
            self.tested_length = TestedLength(
                number=record["number"],
                first_day=_first_day(record["from"], at),
                experiment_id=_text(record["experiment_id"]),
                account=AccountMode(record["account"]),
                reason=_text(record["reason"]),
            )
        elif kind in ("entered", "cancelled"):
            self._finish(record)
        self.at = at
        self.hashes.append(record["sha256"])

    def _plan(self, record: Mapping[str, Any], at: datetime) -> None:
        bundle = None if _canonical(record["bundle"]) == _canonical(_CASH) else Bundle.from_document(record["bundle"])
        # 끝맺지 않은 현금은 새 현금만 대신한다. 그만둘 수 없는 줄이라 날이 지나면 달리 끝맺을 길이 없다.
        if self.pending is not None and not (self.pending.bundle is None and bundle is None):
            raise ValueError(f"the change planned in line {self.pending.number} is not finished")
        month, reason, by = record["month"], record["reason"], record["by"]
        pilot = record.get("pilot")
        if bundle is None:
            _text(reason)
            if month is not None or pilot is not None:
                raise ValueError("cash needs a reason, not a month or pilot")
        else:
            if bundle.choices is None or bundle.setting is None:
                raise ValueError("the portfolios and the setting of the bundle must be known")
            if pilot is None:
                _days(month)
                if by == "pilot":
                    raise ValueError("a pilot entry needs its evidence ID")
            elif month is not None or by not in ("pilot", "rollback"):
                raise ValueError("a pilot entry uses one evidence ID and no paper month")
            if reason is not None:
                raise ValueError("a bundle needs a month or pilot, not a reason")
        if by not in _BY or (by == "leave" and bundle is not None) or (by == "pilot" and bundle is None):
            raise ValueError("wrong name of who changes the bundle")
        if not isinstance(record["pointer"], str) or not _HASH.fullmatch(record["pointer"]):
            raise ValueError("pointer must be a sha256")
        first_day = _first_day(record["from"], at)
        # 현금은 아직 쓰이지 않은 묶음보다 앞선 날부터도 넣는다. 물러나기가 막히지 않게 하고, 그 묶음은 쓰이지 않는다.
        if bundle is not None and self.entered and first_day < self.entered[-1].first_day:
            raise ValueError("the first day is before the one of the last change")
        self.pending = LiveChange(
            number=record["number"],
            sha256=record["sha256"],
            at=at,
            first_day=first_day,
            bundle=bundle,
            pointer=record["pointer"],
            month=month,
            reason=reason,
            by=by,
            pilot=pilot,
        )

    def _finish(self, record: Mapping[str, Any]) -> None:
        change = self.pending
        if change is None or type(record["planned"]) is not int or record["planned"] != change.number:
            raise ValueError("there is no such unfinished change")
        if record["type"] == "entered":
            self.entered.append(change)
        else:
            _text(record["reason"])
            if change.bundle is None:
                raise ValueError("a change to cash is only finished forward")
        self.pending = None


@dataclass(frozen=True, slots=True)
class _Loaded:
    replay: _Replay
    # 머리 파일보다 앞선 줄의 수(0이나 1)와, 줄 나눔 없이 끊긴 끝의 바이트 수.
    ahead: int
    torn: int


def _whole(folder: Path, stream: FileIO) -> _Replay:
    found = _load(folder, stream)
    if found.ahead or found.torn:
        raise LiveLedgerCut(f"the last write to {LEDGER_FILE_NAME} was cut short and needs a repair")
    if len(found.replay.hashes) == 1:
        raise LiveLedgerError(f"{LEDGER_FILE_NAME} is not opened")
    return found.replay


def _load(folder: Path, stream: FileIO) -> _Loaded:
    """장부와 머리 파일을 견준다. 쓰다 끊긴 모양까지는 받고, 그 밖의 어긋남은 깨진 것이다."""
    *lines, torn = stream.read().split(b"\n")
    replay = _Replay()
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
            # 뜻이 같아도 바이트가 다르면 이 코드가 쓴 줄이 아니다.
            if _canonical(record) != line:
                raise ValueError("the line is not written by this module")
            replay.add(record)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            raise LiveLedgerError(f"{LEDGER_FILE_NAME} line {number} is broken") from None
    number = _read_head(folder, replay.hashes)
    ahead = len(lines) - number
    if ahead > 1 or (ahead and torn):
        raise LiveLedgerError(f"{LEDGER_FILE_NAME} goes on after {HEAD_FILE_NAME}")
    return _Loaded(replay, ahead, len(torn))


def _read_head(folder: Path, hashes: Sequence[str]) -> int:
    """머리 파일이 가리키는 줄의 번호. 그 줄이 장부에 없거나 해시가 다르면 깨진 것이다."""
    try:
        with open(os.open(folder / HEAD_FILE_NAME, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            content = stream.read()
    except OSError as error:
        raise LiveLedgerError(f"{HEAD_FILE_NAME} cannot be read: {type(error).__name__}") from None
    # 맞는 것은 마지막 줄이나 그 앞줄을 적은 것뿐이다. 나머지는 모두 어긋난 것이다.
    for number, sha256 in enumerate(hashes):
        if content == _head(number, sha256):
            return number
    raise LiveLedgerError(f"{LEDGER_FILE_NAME} does not match {HEAD_FILE_NAME}")


# ---- 쓰기 --------------------------------------------------------------------------------


def open_ledger(folder: Path, *, at: datetime) -> None:
    """빈 장부를 연다(`opened`). 폴더는 만들지 않는다. 이미 줄이 있으면 LiveLedgerError다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    with _locked(folder, os.O_RDWR | os.O_APPEND | os.O_CREAT, fcntl.LOCK_EX) as stream:
        if stream.read():
            raise LiveLedgerError(f"{LEDGER_FILE_NAME} already has lines")
        if os.path.lexists(folder / HEAD_FILE_NAME):
            _read_head(folder, [_START])  # 줄을 적은 적이 있는 머리 파일이면 장부가 잘린 것이다
        else:
            _write_head(folder, 0, _START)
        _append(folder, stream, _Replay(), {"type": "opened"}, at)


def plan_change(
    folder: Path,
    *,
    bundle: Bundle | None,
    first_day: date,
    pointer: str,
    by: str,
    at: datetime,
    month: str | None = None,
    reason: str | None = None,
    pilot: str | None = None,
) -> LiveChange:
    """묶음(None이면 현금)을 first_day부터 넣으려 한다고 적는다(`planned`). pointer는 넣을 가리키는 파일의 pointer_digest다.
    묶음은 근거가 된 달 또는 모의 검증 ID가 필요하고, 현금은 까닭이 있어야 한다. 끝맺지 않은 현금은 새 현금이 대신한다. 돌려준 것의 sha256을 가리키는 파일의 `planned`에 적는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    document = _CASH if bundle is None else bundle.to_document()
    record = {"type": "planned", "from": first_day.isoformat(), "bundle": document, "pointer": pointer,
              "month": month, "reason": reason, "by": by}  # fmt: skip
    if pilot is not None:
        record["pilot"] = pilot
    found = _add(folder, record, at).pending
    assert found is not None
    return found


def enter_change(folder: Path, number: int, *, at: datetime) -> None:
    """가리키는 파일을 바꿨다고 적어 number번 줄의 바꾸기를 끝맺는다(`entered`).

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _add(folder, {"type": "entered", "planned": number}, at)


def cancel_change(folder: Path, number: int, *, reason: str, at: datetime) -> None:
    """바꾸지 못한 number번 줄을 그만두었다고 적는다(`cancelled`). 현금으로 가던 것은 그만두지 못한다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    _add(folder, {"type": "cancelled", "planned": number, "reason": reason}, at)


def record_length(
    folder: Path, *, experiment_id: str, first_day: date, account: AccountMode, reason: str, at: datetime
) -> bool:
    """1층이 시험한 길이로 돌아갔다고 적는다(`length`). 마지막 `length` 줄이 이미 그 1층이면 적지 않고 False다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    record = {"type": "length", "from": first_day.isoformat(), "experiment_id": experiment_id,
              "account": account.value, "reason": reason}  # fmt: skip
    with _locked(folder, os.O_RDWR | os.O_APPEND, fcntl.LOCK_EX) as stream:
        replay = _whole(folder, stream)
        if replay.tested_length is not None and replay.tested_length.experiment_id == experiment_id:
            return False
        _append(folder, stream, replay, record, at)
    return True


def repair_ledger(folder: Path) -> bool:
    """쓰다 끊긴 것만 맞춘다: 끝의 줄이 되지 못한 조각을 버리거나, 한 줄 뒤처진 머리 파일을 따라오게 한다. 고칠 것이 없으면
    False, 깨진 장부는 고치지 않고 LiveLedgerError다. 끝맺지 않은 바꾸기는 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    with _locked(folder, os.O_RDWR | os.O_APPEND, fcntl.LOCK_EX) as stream:
        found = _load(folder, stream)
        try:
            if found.torn:
                os.ftruncate(stream.fileno(), os.fstat(stream.fileno()).st_size - found.torn)
                os.fsync(stream.fileno())
        except OSError as error:
            raise LiveLedgerError(f"{LEDGER_FILE_NAME} cannot be written: {type(error).__name__}") from None
        if found.ahead:
            _write_head(folder, len(found.replay.hashes) - 1, found.replay.hashes[-1])
        return bool(found.torn or found.ahead)


def _add(folder: Path, record: Mapping[str, Any], at: datetime) -> LiveLedger:
    with _locked(folder, os.O_RDWR | os.O_APPEND, fcntl.LOCK_EX) as stream:
        return _append(folder, stream, _whole(folder, stream), record, at)


def _append(folder: Path, stream: FileIO, replay: _Replay, record: Mapping[str, Any], at: datetime) -> LiveLedger:
    """읽을 때와 같은 규칙으로 먼저 이어 보고, 맞을 때만 줄을 쓰고 머리 파일을 바꾼다."""
    try:
        line = _canonical(sealed := replay.sealed({**record, "at": require_aware(at, "at").isoformat()}))
        replay.add(sealed)
    except (ValueError, KeyError, TypeError) as error:
        raise LiveLedgerError(f"refused to write {record['type']}: {error}") from None
    try:
        rest = line + b"\n"
        while rest:
            rest = rest[stream.write(rest) :]
        os.fsync(stream.fileno())
    except OSError as error:
        raise LiveLedgerError(f"{LEDGER_FILE_NAME} cannot be written: {type(error).__name__}") from None
    _write_head(folder, len(replay.hashes) - 1, replay.hashes[-1])
    return replay.ledger()


def _write_head(folder: Path, number: int, sha256: str) -> None:
    temporary = folder / f".{HEAD_FILE_NAME}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with open(descriptor, "wb") as stream:
            stream.write(_head(number, sha256))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, folder / HEAD_FILE_NAME)
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError as error:
        raise LiveLedgerError(f"{HEAD_FILE_NAME} cannot be written: {type(error).__name__}") from None


# ---- 작은 것들 -----------------------------------------------------------------------------


@contextmanager
def _locked(folder: Path, flags: int, lock: int) -> Iterator[FileIO]:
    """장부를 열어 잠근다. 링크는 따라가지 않는다. 읽는 쪽도 잠가 줄과 머리 파일 사이를 보지 않게 한다."""
    try:
        descriptor = os.open(folder / LEDGER_FILE_NAME, flags | os.O_NOFOLLOW, 0o600)
        # 버퍼를 두면 쓰지 못한 바이트를 닫을 때 다시 쓰다가 다른 예외가 난다.
        stream = FileIO(descriptor, "rb" if lock == fcntl.LOCK_SH else "a+b")
    except OSError as error:
        raise LiveLedgerError(f"{LEDGER_FILE_NAME} cannot be opened: {type(error).__name__}") from None
    with stream:
        try:
            if lock == fcntl.LOCK_SH:
                _wait_to_read(stream)
            else:
                fcntl.flock(stream, lock)
            stream.seek(0)
        except OSError as error:
            raise LiveLedgerError(f"{LEDGER_FILE_NAME} cannot be locked: {type(error).__name__}") from None
        yield stream


def _wait_to_read(stream: FileIO) -> None:
    until = clock.monotonic() + READ_LOCK_SECONDS
    while True:
        try:
            return fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            if clock.monotonic() >= until:
                raise
        clock.sleep(_LOCK_POLL_SECONDS)


def _days(month: object) -> list[date]:
    if not isinstance(month, str) or len(month) != 7:
        raise ValueError(f"month must be YYYY-MM, got {month!r}")
    first = date.fromisoformat(f"{month}-01")
    days = (first + timedelta(days=ahead) for ahead in range(31))
    return [day for day in days if day.month == first.month]


def _first_day(value: object, at: datetime) -> date:
    """쓰일 첫날. 이미 지났거나 아침의 목표를 만들기 시작한 날이면 지난 답이 바뀌므로 거절한다."""
    day = date.fromisoformat(value)  # type: ignore[arg-type]
    written = at.astimezone(_SEOUL)
    if day < written.date() or (day == written.date() and written.time() >= _MORNING):
        raise ValueError("the first day has already begun")
    return day


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"expected a text, got {value!r}")
    return value


def _canonical(value: object) -> bytes:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _head(number: int, sha256: str) -> bytes:
    return _canonical({"number": number, "sha256": sha256}) + b"\n"
