"""피드백 폴더의 파일 모양과 읽고 쓰는 함수: 주문 목록 요약, 받은 글, 해석 결과, 서비스의 상태.

피드백 서비스(F4), 봇(F5), 매매 서비스(F6)가 같은 함수로 읽고 쓴다. 모양이 틀리거나 심볼릭 링크이거나
너무 큰 파일은 FeedbackFileError이고, 목록을 읽는 함수는 그런 파일을 건너뛴다.

@doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
"""

import datetime as dt
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.feedback.change import (
    MAX_NOTES,
    MAX_QUANTITY,
    OPS,
    QUOTE_LIMIT,
    REFUSED_KINDS,
    Change,
    Interpretation,
    PlanOrder,
    Refusal,
)

# 피드백 폴더(텔레그램 폴더의 `feedback/`)의 절대 경로를 담는 환경 변수.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
FEEDBACK_DIR_ENV = "ROBOFRAMEWORK_FEEDBACK_DIR"

# 주문 목록 요약: 매매 서비스가 쓰고 피드백 서비스가 읽는다.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
CONTEXT_FORMAT = "roboframework.feedback-context"
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
CONTEXT_FORMAT_VERSION = 1
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
CONTEXT_MAX_BYTES = 256 * 1024
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
CONTEXT_MAX_ORDERS = 999
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
NAME_LIMIT = 100

# 받은 글 하나: 봇이 쓰고 피드백 서비스가 읽는다.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INBOX_FORMAT = "roboframework.feedback-inbox"
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INBOX_FORMAT_VERSION = 1
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INBOX_MAX_BYTES = 8 * 1024
# 글 하나의 길이(글자 수, 2.1의 FEEDBACK_TEXT_LIMIT).
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
FEEDBACK_TEXT_LIMIT = 500
# 하루에 읽는 받은 글 파일의 수. 넘으면 넘는 것은 읽지 않고, 서비스는 too_many 실패로 남긴다.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INBOX_MAX_FILES = 200
# 받은 글 폴더에서 이름을 보는 수의 끝(폴더가 터무니없이 클 때 멈춤).
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INBOX_MAX_NAMES = 100_000

# 해석 결과: 피드백 서비스가 쓰고 매매 서비스가 읽는다.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INTERPRETED_FORMAT = "roboframework.feedback-interpreted"
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INTERPRETED_FORMAT_VERSION = 1
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
INTERPRETED_MAX_BYTES = 64 * 1024
# 하루 해석 결과의 차례의 끝.
# @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
MAX_SEQ = 999
# 실패의 종류. 매매 서비스가 사용자에게 보일 글로 바꾼다(7절).
# @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
FAILURE_KINDS = (
    "budget",
    "ledger",
    "network",
    "timeout",
    "blocked",
    "bad_request",
    "malformed",
    "call_limit",
    "too_long",
    "too_many",
    "context",
    "interrupted",
    "error",
)

# 피드백 서비스의 상태: 피드백 서비스만 쓰고 읽는다(`interpreted/state/<날짜>.json`).
# @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
STATE_FORMAT = "roboframework.feedback-state"
# @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
STATE_FORMAT_VERSION = 1
# @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
STATE_MAX_BYTES = 256 * 1024
# @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
STATE_STATUSES = ("calling", "written", "discarded")

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_INBOX_NAME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9]{1,15})\.json")
_INTERPRETED_NAME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})-([1-9][0-9]{0,2})\.json")
_REF = re.compile(r"o[1-9][0-9]{0,2}")
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TEMP_PREFIX = ".tmp-"
_TEMP_SUFFIX = ".part"
_KEEP = re.compile(r"(0(\.[0-9]{1,4})?|1(\.0{1,4})?)")
_MAX_ID = 10**15


class FeedbackFileError(ValueError):
    """피드백 폴더의 파일을 쓸 수 없음: 없음이 아닌, 읽지 못함·심볼릭 링크·너무 큼·모양이 틀림.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """


@dataclass(frozen=True)
class FeedbackPaths:
    """피드백 폴더 안의 자리. root는 텔레그램 폴더의 `feedback/`이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """

    root: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "FeedbackPaths":
        """ROBOFRAMEWORK_FEEDBACK_DIR에서 만든다. 없거나 상대 경로면 ValueError."""
        value = environ.get(FEEDBACK_DIR_ENV, "").strip()
        if not value:
            raise ValueError(f"{FEEDBACK_DIR_ENV} is not set")
        root = Path(value)
        if not root.is_absolute():
            raise ValueError(f"{FEEDBACK_DIR_ENV} must be an absolute path")
        return cls(root)

    @property
    def context_dir(self) -> Path:
        """주문 목록 요약의 폴더."""
        return self.root / "context"

    @property
    def inbox_dir(self) -> Path:
        """받은 글의 폴더."""
        return self.root / "inbox"

    @property
    def interpreted_dir(self) -> Path:
        """해석 결과의 폴더. 피드백 서비스가 쓰는 유일한 곳이다."""
        return self.root / "interpreted"

    @property
    def state_dir(self) -> Path:
        """피드백 서비스의 상태와 잠금 파일의 폴더(해석 결과의 폴더 안)."""
        return self.interpreted_dir / "state"

    def context_file(self, day: str) -> Path:
        """그날의 주문 목록 요약."""
        return self.context_dir / f"{require_day(day)}.json"

    def inbox_file(self, day: str, update_id: int) -> Path:
        """받은 글 하나."""
        return self.inbox_dir / f"{require_day(day)}-{_require_id(update_id, 'update_id')}.json"

    def interpreted_file(self, day: str, seq: int) -> Path:
        """그날 seq번째 해석 결과."""
        return self.interpreted_dir / f"{require_day(day)}-{_require_seq(seq)}.json"

    def state_file(self, day: str) -> Path:
        """그날 피드백 서비스의 상태."""
        return self.state_dir / f"{require_day(day)}.json"


@dataclass(frozen=True)
class FeedbackContext:
    """그날의 주문 목록 요약(4.2의 orders)과 글을 바꿀 수 있는 끝 시각(2.1의 FEEDBACK_CUTOFF, 없으면 None).

    금액·수량·가격·막힌 주문은 없다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """

    day: str
    orders: tuple[PlanOrder, ...]
    cutoff_at: dt.datetime | None = None

    def __post_init__(self) -> None:
        require_day(self.day)
        if self.cutoff_at is not None and (
            not isinstance(self.cutoff_at, dt.datetime) or self.cutoff_at.utcoffset() is None
        ):
            raise ValueError("cutoff_at must be a timezone-aware datetime")
        if not isinstance(self.orders, tuple) or len(self.orders) > CONTEXT_MAX_ORDERS:
            raise ValueError(f"orders must be a tuple of up to {CONTEXT_MAX_ORDERS} PlanOrder")
        refs = set()
        for order in self.orders:
            if not isinstance(order, PlanOrder):
                raise TypeError("orders must hold PlanOrder")
            _check_order(order)
            refs.add(order.ref)
        if len(refs) != len(self.orders):
            raise ValueError("orders repeat a ref")


@dataclass(frozen=True)
class InboxText:
    """봇이 받은 사용자 글 하나. text는 원문이라 LLM이나 결과 파일, 로그로 보내지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """

    day: str
    update_id: int
    message_id: int
    sent_at: dt.datetime
    # 원문이라 repr에 넣지 않는다(예외·로그로 새지 않게).
    text: str = field(repr=False)

    def __post_init__(self) -> None:
        require_day(self.day)
        _require_id(self.update_id, "update_id")
        _require_id(self.message_id, "message_id")
        if not isinstance(self.sent_at, dt.datetime) or self.sent_at.utcoffset() is None:
            raise ValueError("sent_at must be a timezone-aware datetime")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("text must be a non-empty str")
        if len(self.text) > FEEDBACK_TEXT_LIMIT:
            raise ValueError(f"text is longer than {FEEDBACK_TEXT_LIMIT} characters")
        try:
            self.text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("text has an unpaired surrogate") from None


@dataclass(frozen=True)
class Interpreted:
    """해석 결과 하나. status가 ok이면 검사를 지난 변경, failed이면 실패의 종류(kind)를 담는다.

    원문은 담지 않는다. 인용(not_understood, refused의 quote)은 가린 글의 일부다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """

    day: str
    seq: int
    update_ids: tuple[int, ...]
    status: str
    kind: str | None = None
    # 해석에 쓴 주문 목록의 SHA-256(context_sha256). ok이면 있어야 한다.
    context_sha256: str | None = None
    changes: tuple[Change, ...] = ()
    masked: bool = False
    not_understood: tuple[str, ...] = ()
    refused: tuple[Refusal, ...] = ()
    dropped_quotes: int = 0

    def __post_init__(self) -> None:
        require_day(self.day)
        _require_seq(self.seq)
        if not isinstance(self.update_ids, tuple) or not self.update_ids:
            raise ValueError("update_ids must be a non-empty tuple")
        for update_id in self.update_ids:
            _require_id(update_id, "update_id")
        if list(self.update_ids) != sorted(set(self.update_ids)):
            raise ValueError("update_ids must be sorted and unique")
        if not isinstance(self.masked, bool):
            raise TypeError("masked must be bool")
        if self.context_sha256 is not None and (
            not isinstance(self.context_sha256, str) or not _SHA256.fullmatch(self.context_sha256)
        ):
            raise ValueError("context_sha256 must be 64 lowercase hex digits")
        if self.status == "failed":
            if self.kind not in FAILURE_KINDS:
                raise ValueError(f"kind must be one of {FAILURE_KINDS}")
            if self.changes or self.not_understood or self.refused or self.dropped_quotes:
                raise ValueError("a failed result holds no changes")
        elif self.status == "ok":
            if self.kind is not None:
                raise ValueError("an ok result has no kind")
            if self.context_sha256 is None:
                raise ValueError("an ok result needs context_sha256")
            _check_changes(self.changes)
            _check_notes(self.not_understood, self.refused)
            if isinstance(self.dropped_quotes, bool) or not isinstance(self.dropped_quotes, int):
                raise TypeError("dropped_quotes must be int")
            if not 0 <= self.dropped_quotes <= 2 * MAX_NOTES:
                raise ValueError("dropped_quotes is out of range")
        else:
            raise ValueError("status must be ok or failed")

    @classmethod
    def ok(
        cls, day: str, seq: int, update_ids: Sequence[int], interpretation: Interpretation, *, context_sha256: str
    ) -> "Interpreted":
        """검사를 지난 해석으로 만든다."""
        return cls(
            day=day,
            seq=seq,
            update_ids=tuple(sorted(set(update_ids))),
            status="ok",
            context_sha256=context_sha256,
            changes=interpretation.changes,
            masked=interpretation.masked,
            not_understood=interpretation.not_understood,
            refused=interpretation.refused,
            dropped_quotes=interpretation.dropped_quotes,
        )

    @classmethod
    def failed(
        cls, day: str, seq: int, update_ids: Sequence[int], kind: str, *, context_sha256: str | None = None
    ) -> "Interpreted":
        """실패로 만든다."""
        return cls(
            day=day,
            seq=seq,
            update_ids=tuple(sorted(set(update_ids))),
            status="failed",
            kind=kind,
            context_sha256=context_sha256,
        )

    @property
    def interpretation(self) -> Interpretation | None:
        """ok이면 caps.buy_caps와 메시지 함수에 넘길 Interpretation, failed이면 None."""
        if self.status != "ok":
            return None
        return Interpretation(
            changes=self.changes,
            not_understood=self.not_understood,
            refused=self.refused,
            dropped_quotes=self.dropped_quotes,
            masked=self.masked,
        )


def require_day(day: object) -> str:
    """`YYYY-MM-DD` 꼴의 있는 날짜인지 보고 그대로 돌려준다. 아니면 ValueError.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    if not isinstance(day, str) or not _DAY.fullmatch(day):
        raise ValueError(f"day must be YYYY-MM-DD, got {day!r}")
    dt.date.fromisoformat(day)
    return day


def read_json_file(path: Path, max_bytes: int) -> Any | None:
    """JSON 파일 하나를 읽는다. 없으면 None. 심볼릭 링크, 보통 파일이 아님, max_bytes 초과,
    UTF-8이 아님, JSON이 아님(같은 키가 겹침, NaN 포함)이면 FeedbackFileError.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as error:
        raise FeedbackFileError(f"{path.name} cannot be opened: {type(error).__name__}") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise FeedbackFileError(f"{path.name} is not a regular file")
        if info.st_size > max_bytes:
            raise FeedbackFileError(f"{path.name} is larger than {max_bytes} bytes")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(max_bytes + 1)
    except OSError as error:
        raise FeedbackFileError(f"{path.name} cannot be read: {type(error).__name__}") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw) > max_bytes:
        raise FeedbackFileError(f"{path.name} is larger than {max_bytes} bytes")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise FeedbackFileError(f"{path.name} is not JSON: {type(error).__name__}") from None


def write_json_file(path: Path, content: Mapping[str, Any]) -> None:
    """같은 폴더의 임시 파일(권한 600)에 쓰고 fsync한 뒤 이름을 바꾼다. 폴더가 없으면 700으로 만든다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(content, stream, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    try:
        folder = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(folder)
    except OSError:
        pass
    finally:
        os.close(folder)


def remove_temp_files(folder: Path) -> int:
    """write_json_file이 죽으며 남긴 임시 파일(`.tmp-*.part`)을 지운다. 지운 수. 폴더가 없으면 0.

    @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
    """
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    removed = 0
    for name in names:
        if name.startswith(_TEMP_PREFIX) and name.endswith(_TEMP_SUFFIX):
            try:
                (folder / name).unlink()
            except OSError:
                continue
            removed += 1
    return removed


# ---- 주문 목록 요약


def context_record(context: FeedbackContext) -> dict[str, Any]:
    """주문 목록 요약 파일의 내용.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    record: dict[str, Any] = {
        "format": CONTEXT_FORMAT,
        "format_version": CONTEXT_FORMAT_VERSION,
        "day": context.day,
        "orders": [
            {"ref": o.ref, "symbol": o.symbol, **({"name": o.name} if o.name else {}), "side": o.side}
            for o in context.orders
        ],
    }
    if context.cutoff_at is not None:
        record["cutoff_at"] = context.cutoff_at.isoformat()
    return record


def context_sha256(context: FeedbackContext) -> str:
    """주문 목록 요약의 SHA-256: context_record를 키 차례대로, 빈칸 없이 UTF-8 JSON으로 쓴 것의 해시.

    파일의 바이트가 아니라 내용으로 셈하므로 쓰는 쪽의 꼴(줄바꿈, 들여쓰기)에 매이지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    text = json.dumps(context_record(context), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_context(paths: FeedbackPaths, context: FeedbackContext) -> Path:
    """그날의 주문 목록 요약을 쓴다(매매 서비스).

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    path = paths.context_file(context.day)
    write_json_file(path, context_record(context))
    return path


def read_context(paths: FeedbackPaths, day: str) -> FeedbackContext | None:
    """그날의 주문 목록 요약. 없으면 None, 쓸 수 없으면 FeedbackFileError.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    data = read_json_file(paths.context_file(day), CONTEXT_MAX_BYTES)
    if data is None:
        return None
    try:
        _require_keys(data, {"format", "format_version", "day", "orders"}, optional={"cutoff_at"})
        _require_format(data, CONTEXT_FORMAT, CONTEXT_FORMAT_VERSION)
        if data["day"] != day or not isinstance(data["orders"], list):
            raise ValueError("wrong day or orders")
        cutoff = data.get("cutoff_at")
        if cutoff is not None:
            if not isinstance(cutoff, str):
                raise TypeError("cutoff_at must be str")
            cutoff = dt.datetime.fromisoformat(cutoff)
        orders = []
        for item in data["orders"]:
            _require_keys(item, {"ref", "symbol", "side"}, optional={"name"})
            orders.append(PlanOrder(item["ref"], item["symbol"], item.get("name"), item["side"]))
        return FeedbackContext(day=day, orders=tuple(orders), cutoff_at=cutoff)
    except (ValueError, TypeError, KeyError) as error:
        raise FeedbackFileError(f"context for {day} is malformed: {type(error).__name__}") from None


# ---- 받은 글


def inbox_record(item: InboxText) -> dict[str, Any]:
    """받은 글 파일의 내용.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    return {
        "format": INBOX_FORMAT,
        "format_version": INBOX_FORMAT_VERSION,
        "day": item.day,
        "update_id": item.update_id,
        "message_id": item.message_id,
        "sent_at": item.sent_at.isoformat(),
        "text": item.text,
    }


def write_inbox(paths: FeedbackPaths, item: InboxText) -> Path:
    """받은 글 하나를 쓴다(봇). 같은 update_id는 같은 파일이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    path = paths.inbox_file(item.day, item.update_id)
    write_json_file(path, inbox_record(item))
    return path


def read_inbox_file(path: Path) -> InboxText:
    """받은 글 파일 하나. 없거나 쓸 수 없거나 이름과 내용이 다르면 FeedbackFileError.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    name = _INBOX_NAME.fullmatch(path.name)
    if name is None:
        raise FeedbackFileError(f"{path.name} is not an inbox file name")
    data = read_json_file(path, INBOX_MAX_BYTES)
    if data is None:
        raise FeedbackFileError(f"{path.name} does not exist")
    try:
        _require_keys(data, {"format", "format_version", "day", "update_id", "message_id", "sent_at", "text"})
        _require_format(data, INBOX_FORMAT, INBOX_FORMAT_VERSION)
        if not isinstance(data["sent_at"], str):
            raise TypeError("sent_at must be str")
        item = InboxText(
            day=data["day"],
            update_id=data["update_id"],
            message_id=data["message_id"],
            sent_at=dt.datetime.fromisoformat(data["sent_at"]),
            text=data["text"],
        )
    except (ValueError, TypeError, KeyError) as error:
        raise FeedbackFileError(f"{path.name} is malformed: {type(error).__name__}") from None
    if (item.day, str(item.update_id)) != (name.group(1), name.group(2).lstrip("0") or "0"):
        raise FeedbackFileError(f"{path.name} does not match its content")
    return item


@dataclass(frozen=True)
class InboxScan:
    """그날 받은 글을 읽은 결과: 읽은 글(update_id 차례), 쓸 수 없어 건너뛴 파일의 수,
    INBOX_MAX_FILES를 넘어 읽지 않은 파일이 있는지.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """

    texts: tuple[InboxText, ...]
    skipped: int = 0
    over_limit: bool = False


def scan_inbox(paths: FeedbackPaths, day: str) -> InboxScan:
    """그날 받은 글을 update_id(수) 차례로 INBOX_MAX_FILES개까지 읽는다.

    폴더가 없거나 읽을 수 없으면 빈 것이다. 쓸 수 없는 파일과 이름이 틀린 파일은 건너뛰고 센다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    require_day(day)
    try:
        with os.scandir(paths.inbox_dir) as entries:
            names = []
            for entry in entries:
                if entry.name.startswith(f"{day}-"):
                    names.append(entry.name)
                    if len(names) >= INBOX_MAX_NAMES:
                        break
    except OSError:
        return InboxScan(())
    numbered = []
    skipped = 0
    for name in names:
        match = _INBOX_NAME.fullmatch(name)
        if match is None or match.group(1) != day:
            skipped += 1
            continue
        numbered.append((int(match.group(2)), name))
    numbered.sort()
    over = len(numbered) > INBOX_MAX_FILES
    found: dict[int, InboxText] = {}
    for _, name in numbered[:INBOX_MAX_FILES]:
        try:
            item = read_inbox_file(paths.inbox_dir / name)
        except FeedbackFileError:
            skipped += 1
            continue
        if item.update_id in found:
            skipped += 1
            continue
        found[item.update_id] = item
    return InboxScan(tuple(found[key] for key in sorted(found)), skipped=skipped, over_limit=over)


def read_inbox(paths: FeedbackPaths, day: str) -> tuple[InboxText, ...]:
    """그날 받은 글을 update_id 차례로(scan_inbox의 글만).

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    return scan_inbox(paths, day).texts


# ---- 해석 결과


def interpreted_record(item: Interpreted) -> dict[str, Any]:
    """해석 결과 파일의 내용.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    record: dict[str, Any] = {
        "format": INTERPRETED_FORMAT,
        "format_version": INTERPRETED_FORMAT_VERSION,
        "day": item.day,
        "seq": item.seq,
        "update_ids": list(item.update_ids),
        "status": item.status,
        "context_sha256": item.context_sha256,
    }
    if item.status == "failed":
        record["kind"] = item.kind
        return record
    record.update(
        changes=[_change_record(change) for change in item.changes],
        masked=item.masked,
        not_understood=list(item.not_understood),
        refused=[{"kind": r.kind, "quote": r.quote} for r in item.refused],
        dropped_quotes=item.dropped_quotes,
    )
    return record


def write_interpreted(paths: FeedbackPaths, item: Interpreted) -> Path:
    """해석 결과 하나를 쓴다(피드백 서비스).

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    path = paths.interpreted_file(item.day, item.seq)
    write_json_file(path, interpreted_record(item))
    return path


def read_interpreted_file(path: Path) -> Interpreted:
    """해석 결과 파일 하나. 없거나 쓸 수 없거나 이름과 내용이 다르면 FeedbackFileError.

    매매 서비스는 이것을 읽은 뒤에도 그날의 주문 목록과 가린 글로 다시 검사한다(3.3).

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    name = _INTERPRETED_NAME.fullmatch(path.name)
    if name is None:
        raise FeedbackFileError(f"{path.name} is not an interpreted file name")
    data = read_json_file(path, INTERPRETED_MAX_BYTES)
    if data is None:
        raise FeedbackFileError(f"{path.name} does not exist")
    try:
        item = _parse_interpreted(data)
    except (ValueError, TypeError, KeyError) as error:
        raise FeedbackFileError(f"{path.name} is malformed: {type(error).__name__}") from None
    if (item.day, item.seq) != (name.group(1), int(name.group(2))):
        raise FeedbackFileError(f"{path.name} does not match its content")
    return item


def read_interpreted(paths: FeedbackPaths, day: str) -> tuple[Interpreted, ...]:
    """그날의 해석 결과를 차례로. 폴더가 없거나 읽을 수 없으면 빈 것, 쓸 수 없는 파일은 건너뛴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    require_day(day)
    try:
        names = [entry for entry in os.listdir(paths.interpreted_dir) if entry.startswith(f"{day}-")]
    except OSError:
        return ()
    found = []
    for entry in names:
        try:
            found.append(read_interpreted_file(paths.interpreted_dir / entry))
        except FeedbackFileError:
            continue
    return tuple(sorted(found, key=lambda item: item.seq))


def _parse_interpreted(data: Any) -> Interpreted:
    common = {"format", "format_version", "day", "seq", "update_ids", "status", "context_sha256"}
    if not isinstance(data, dict):
        raise TypeError("not an object")
    if data.get("status") == "failed":
        _require_keys(data, common | {"kind"})
    else:
        _require_keys(data, common | {"changes", "masked", "not_understood", "refused", "dropped_quotes"})
    _require_format(data, INTERPRETED_FORMAT, INTERPRETED_FORMAT_VERSION)
    if not isinstance(data["update_ids"], list):
        raise TypeError("update_ids must be a list")
    if data["status"] == "failed":
        return Interpreted(
            day=data["day"],
            seq=data["seq"],
            update_ids=tuple(data["update_ids"]),
            status="failed",
            kind=data["kind"],
            context_sha256=data["context_sha256"],
        )
    for name in ("changes", "not_understood", "refused"):
        if not isinstance(data[name], list):
            raise TypeError(f"{name} must be a list")
    refused = []
    for item in data["refused"]:
        _require_keys(item, {"kind", "quote"})
        refused.append(Refusal(item["kind"], item["quote"]))
    return Interpreted(
        day=data["day"],
        seq=data["seq"],
        update_ids=tuple(data["update_ids"]),
        status=data["status"],
        context_sha256=data["context_sha256"],
        changes=tuple(_parse_change(item) for item in data["changes"]),
        masked=data["masked"],
        not_understood=tuple(data["not_understood"]),
        refused=tuple(refused),
        dropped_quotes=data["dropped_quotes"],
    )


def _change_record(change: Change) -> dict[str, Any]:
    record: dict[str, Any] = {"op": change.op}
    if change.ref is not None:
        record["ref"] = change.ref
    if change.max_quantity is not None:
        record["max_quantity"] = change.max_quantity
    if change.keep is not None:
        record["keep"] = str(change.keep)
    return record


def _parse_change(item: Any) -> Change:
    if not isinstance(item, dict) or not isinstance(item.get("op"), str):
        raise TypeError("change must be an object with op")
    fields = {
        "drop": {"op", "ref"},
        "cap_quantity": {"op", "ref", "max_quantity"},
        "scale": {"op", "ref", "keep"},
        "scale_all_buys": {"op", "keep"},
        "skip_day": {"op"},
    }.get(item["op"])
    if fields is None:
        raise ValueError("unknown op")
    _require_keys(item, fields)
    keep = item.get("keep")
    if keep is not None:
        if not isinstance(keep, str) or not _KEEP.fullmatch(keep):
            raise ValueError("keep must be a number from 0 to 1 written as text")
        keep = Decimal(keep)
    return Change(op=item["op"], ref=item.get("ref"), max_quantity=item.get("max_quantity"), keep=keep)


def _check_changes(changes: object) -> None:
    if not isinstance(changes, tuple):
        raise TypeError("changes must be a tuple")
    skip = False
    for change in changes:
        if not isinstance(change, Change) or change.op not in OPS:
            raise ValueError("changes must hold Change with a known op")
        needs_ref = change.op in ("drop", "cap_quantity", "scale")
        if needs_ref != (isinstance(change.ref, str) and bool(_REF.fullmatch(change.ref))):
            raise ValueError(f"{change.op} has a wrong ref")
        if (change.op == "cap_quantity") != (change.max_quantity is not None):
            raise ValueError("max_quantity belongs to cap_quantity only")
        if change.max_quantity is not None and (
            isinstance(change.max_quantity, bool)
            or not isinstance(change.max_quantity, int)
            or not 0 <= change.max_quantity <= MAX_QUANTITY
        ):
            raise ValueError("max_quantity is out of range")
        if (change.op in ("scale", "scale_all_buys")) != (change.keep is not None):
            raise ValueError("keep belongs to scale and scale_all_buys only")
        if change.keep is not None and (not isinstance(change.keep, Decimal) or not 0 <= change.keep <= 1):
            raise ValueError("keep is out of range")
        skip = skip or change.op == "skip_day"
    if skip and len(changes) != 1:
        raise ValueError("skip_day stands alone")


def _check_notes(notes: object, refused: object) -> None:
    if not isinstance(notes, tuple) or len(notes) > MAX_NOTES:
        raise ValueError("not_understood is too long")
    if not isinstance(refused, tuple) or len(refused) > MAX_NOTES:
        raise ValueError("refused is too long")
    for note in notes:
        if not isinstance(note, str) or not 0 < len(note) <= QUOTE_LIMIT:
            raise ValueError("not_understood holds a wrong quote")
    for item in refused:
        if not isinstance(item, Refusal) or item.kind not in REFUSED_KINDS:
            raise ValueError("refused holds a wrong item")
        if not isinstance(item.quote, str) or not 0 < len(item.quote) <= QUOTE_LIMIT:
            raise ValueError("refused holds a wrong quote")


def _check_order(order: PlanOrder) -> None:
    if not isinstance(order.ref, str) or not _REF.fullmatch(order.ref):
        raise ValueError("ref must be o1…o999")
    if not isinstance(order.symbol, str) or not _SYMBOL.fullmatch(order.symbol):
        raise ValueError("symbol must be six digits or capital letters")
    if order.side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")
    if order.name is not None and (
        not isinstance(order.name, str) or not 0 < len(order.name) <= NAME_LIMIT or not order.name.isprintable()
    ):
        raise ValueError("name must be printable text")


def _require_keys(data: object, required: set[str], *, optional: frozenset[str] | set[str] = frozenset()) -> None:
    if not isinstance(data, dict):
        raise TypeError("not an object")
    keys = set(data)
    if not required <= keys or not keys <= required | set(optional):
        raise KeyError("wrong keys")


def _require_format(data: Mapping[str, Any], name: str, version: int) -> None:
    if data["format"] != name or type(data["format_version"]) is not int or data["format_version"] != version:
        raise ValueError("wrong format or version")


def _require_id(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < _MAX_ID:
        raise ValueError(f"{name} must be an int from 0 below {_MAX_ID}")
    return value


def _require_seq(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_SEQ:
        raise ValueError(f"seq must be an int from 1 to {MAX_SEQ}")
    return value


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("repeated key")
    return dict(pairs)


def _no_constant(text: str) -> Any:
    raise ValueError(f"{text} is not allowed")
