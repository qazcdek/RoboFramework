"""매매 서비스와 텔레그램 봇 서비스가 주고받는 폴더: 보낼 함, 답, 보내지 못한 것.

@doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
"""

import itertools
import json
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from roboframework.market import require_aware

TELEGRAM_DIR_ENV = "ROBOFRAMEWORK_TELEGRAM_DIR"
STATE_FILE_NAME = "bot_state.json"
LOCK_FILE_NAME = "bot.lock"
_OUTBOX = "outbox"
_ANSWERS = "answers"
_FAILED = "failed"
_counter = itertools.count()


@dataclass(frozen=True, slots=True)
class OutboxItem:
    """보낼 함의 파일 하나와 그 내용. 모양이 틀린 파일은 content가 None이다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """

    path: Path
    content: dict[str, Any] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredAnswer:
    """답 파일 하나.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """

    request_id: str
    decision: str
    expired: bool
    answered_at: datetime


class TelegramFolder:
    """텔레그램 폴더 하나. 파일은 주인만 읽고 쓰며 임시 파일에 써서 이름을 바꾼다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """

    def __init__(self, folder: Path) -> None:
        self._folder = Path(folder)

    @property
    def folder(self) -> Path:
        return self._folder

    @property
    def state_file(self) -> Path:
        return self._folder / STATE_FILE_NAME

    @property
    def lock_file(self) -> Path:
        return self._folder / LOCK_FILE_NAME

    def post_text(self, text: str) -> Path:
        """글 하나를 보낼 함에 둔다."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty str")
        return self._post({"kind": "text", "text": text})

    def post_confirmation(self, request_id: str, text: str, *, expires_at: datetime) -> Path:
        """확인 요청 하나를 보낼 함에 둔다."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty str")
        expiry = require_aware(expires_at, "expires_at").isoformat()
        return self._post(
            {"kind": "confirmation", "request_id": request_id, "text": text, "expires_at": expiry}
        )

    def outbox(self) -> Iterator[OutboxItem]:
        """보낼 함의 파일을 이름 순(둔 순)으로 준다."""
        folder = self._folder / _OUTBOX
        try:
            names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
        except FileNotFoundError:
            return
        for name in names:
            path = folder / name
            try:
                content = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                content = None
            yield OutboxItem(path, content if isinstance(content, dict) else None)

    def remove(self, item: OutboxItem) -> None:
        """보낸 것을 지운다."""
        item.path.unlink(missing_ok=True)

    def move_to_failed(self, item: OutboxItem) -> None:
        """보낼 수 없는 것을 failed/로 옮긴다."""
        target = self._folder / _FAILED
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.replace(item.path, target / item.path.name)

    def write_answer(self, answer: StoredAnswer) -> None:
        """버튼 응답을 적는다. 이미 있으면 처음 답을 남긴다."""
        path = self._answer_path(answer.request_id)
        if path.exists():
            return
        _write_private(
            path,
            {
                "request_id": answer.request_id,
                "decision": answer.decision,
                "expired": answer.expired,
                "answered_at": require_aware(answer.answered_at, "answered_at").isoformat(),
            },
        )

    def read_answer(self, request_id: str) -> StoredAnswer | None:
        """답 파일을 읽는다. 없거나 모양이 틀리면 None이다."""
        try:
            data = json.loads(self._answer_path(request_id).read_text(encoding="utf-8"))
            answered_at = datetime.fromisoformat(data["answered_at"])
            answer = StoredAnswer(
                request_id=data["request_id"],
                decision=data["decision"],
                expired=bool(data["expired"]),
                answered_at=require_aware(answered_at, "answered_at"),
            )
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
            return None
        if answer.request_id != request_id or answer.decision not in ("approved", "rejected"):
            return None
        return answer

    def _answer_path(self, request_id: str) -> Path:
        if not isinstance(request_id, str) or not request_id or "/" in request_id:
            raise ValueError(f"bad request id {request_id!r}")
        return self._folder / _ANSWERS / f"{request_id}.json"

    def _post(self, content: dict[str, Any]) -> Path:
        name = f"{time.time_ns():020d}-{os.getpid()}-{next(_counter):06d}.json"
        path = self._folder / _OUTBOX / name
        _write_private(path, content)
        return path


def _write_private(path: Path, content: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(content, stream, ensure_ascii=False)
            stream.write("\n")
            # 전원이 나가도 넣은 글이 남게 내용과 폴더 항목을 디스크에 내린다(15.7, 14.3).
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    sync_folder(path.parent)


def sync_folder(folder: Path) -> None:
    """폴더 항목(새 파일, 바꾼 이름)을 디스크에 내린다. 지원하지 않는 곳에서는 넘어간다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    try:
        descriptor = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)
