"""매매 서비스와 텔레그램 봇 서비스가 주고받는 폴더: 보낼 함, 답, 보내지 못한 것.

@doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
"""

import itertools
import json
import os
import stat
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware

TELEGRAM_DIR_ENV = "ROBOFRAMEWORK_TELEGRAM_DIR"
STATE_FILE_NAME = "bot_state.json"
LOCK_FILE_NAME = "bot.lock"
# /auto off·on의 요청(14.3, 13.10). 봇이 쓰고 매매 서비스가 읽어 지운다.
AUTO_REQUEST_NAME = "auto_request.json"
_AUTO_TAKING = ".auto_request.taking"
_FILLS_REQUEST = "fills_request.json"
_FILLS_TAKING = ".fills_request.taking"
_OUTBOX = "outbox"
_ANSWERS = "answers"
_FAILED = "failed"
# 아침 목록을 다 보냈다는 표시(13.5.2). 봇이 쓰고 매매 서비스가 있는지만 본다.
_SENT = ("feedback", "sent")
_counter = itertools.count()
# 이 폴더의 파일 하나를 읽는 한도. 우리가 쓰는 파일은 텔레그램 글 몇 개의 크기다.
_READ_LIMIT = 1024 * 1024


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


@dataclass(frozen=True, slots=True, kw_only=True)
class AutoRequest:
    """`/auto off`·`/auto on`의 요청 하나.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """

    enabled: bool
    reason: str | None
    requested_at: datetime


class AutoRequestError(Exception):
    """요청 파일을 읽지 못했다. 파일은 이미 치웠다.

    @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
    """


class AnswerFileError(Exception):
    """답 파일이 있는데 읽지 못했다(모양이 틀림, 읽기 실패). 글 받기(14.6)는 읽지 못한 것으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1466-파일이-깨지거나-디스크가-가득-찰-때
    """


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

    def post_text(
        self, text: str, *, buttons: list[list[list[str]]] | None = None, offer: str | None = None,
        halts: dict[str, bool | None] | None = None, live_button: dict[str, Any] | None = None,
    ) -> Path:  # fmt: skip
        """글 하나를 보낼 함에 둔다. `buttons`(다시 학습의 알림의 버튼)와 `offer`(봇이 보낼 때 달 버튼의 이름, 14.8)는
        주었을 때만 적고, 다시 학습의 창구를 끈 봇은 보지 않는다. `halts`는 글이 말하는 계좌마다의 긴급 정지다(14.11).
        `live_button`은 실전의 단추가 가리키는 것이다(14.12)."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty str")
        content: dict[str, Any] = {"kind": "text", "text": text}
        if buttons:
            content["buttons"] = buttons
        if offer is not None:
            content["offer"] = offer
        if halts:
            content["halts"] = halts
        if live_button is not None:
            content["live_button"] = live_button
        return self._post(content)

    def post_confirmation(
        self, request_id: str, text: str, *, expires_at: datetime, supersedes: str | None = None, again: bool = False
    ) -> Path:
        """확인 요청 하나를 보낼 함에 둔다. `supersedes`(피드백을 켰을 때만, 13.11.2)는 주었을 때만 적는다.

        `again`(목표가 바뀌어 다시 물음, 13.5.3)이면 봇이 앞의 요청에 답이 있어도 보낸다. 참일 때만 적는다.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty str")
        expiry = require_aware(expires_at, "expires_at").isoformat()
        content: dict[str, Any] = {"kind": "confirmation", "request_id": request_id, "text": text, "expires_at": expiry}
        if supersedes is not None:
            _require_request_id(supersedes)
            content["supersedes"] = supersedes
        if again:
            content["again"] = True
        return self._post(content)

    def post_close_confirmation(self, request_id: str, note: str) -> Path:
        """그날의 버튼을 닫으라는 것 하나를 보낼 함에 둔다(피드백의 쉬기, 13.11.2).

        @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
        """
        _require_request_id(request_id)
        if not isinstance(note, str) or not note.strip():
            raise ValueError("note must be a non-empty str")
        return self._post({"kind": "close_confirmation", "request_id": request_id, "note": note})

    def post_order_list(self, request_id: str, texts: Sequence[str], *, expires_at: datetime) -> Path:
        """아침 목록 하나(버튼 없는 글 여럿)를 보낼 함에 둔다.

        @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
        """
        _require_request_id(request_id)
        if not texts or not all(isinstance(text, str) and text.strip() for text in texts):
            raise ValueError("texts must be non-empty strs")
        expiry = require_aware(expires_at, "expires_at").isoformat()
        return self._post(
            {"kind": "order_list", "request_id": request_id, "texts": list(texts), "expires_at": expiry}
        )

    def write_list_sent(self, request_id: str, *, sent_at: datetime) -> None:
        """아침 목록을 다 보냈다고 적는다(봇).

        @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
        """
        _write_private(
            self._sent_path(request_id),
            {"request_id": request_id, "sent_at": require_aware(sent_at, "sent_at").isoformat()},
        )

    def list_sent(self, request_id: str) -> bool:
        """아침 목록을 보낸 표시가 있는지. 읽지 못하면 없는 것으로 본다(그래도 주문은 한다).

        @doc: knowledge/semantic/design/Deploy.md#1352-아침-목록
        """
        path = self._sent_path(request_id)
        try:
            data = json.loads(read_small_text(path))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            return False
        return isinstance(data, dict) and data.get("request_id") == request_id

    def outbox(self) -> Iterator[OutboxItem]:
        """보낼 함의 파일을 이름 순(둔 순)으로 준다."""
        for name in self.outbox_names():
            if (item := self.outbox_item(name)) is not None:
                yield item

    def outbox_names(self) -> list[str]:
        """보낼 함의 파일 이름을 둔 순으로 준다. 내용은 읽지 않는다."""
        try:
            return sorted(name for name in os.listdir(self._folder / _OUTBOX) if name.endswith(".json"))
        except FileNotFoundError:
            return []

    def outbox_item(self, name: str) -> OutboxItem | None:
        """보낼 함의 파일 하나를 읽는다. 그 사이에 없어졌으면 None이다."""
        path = self._folder / _OUTBOX / name
        try:
            content = json.loads(read_small_text(path))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            content = None
        return OutboxItem(path, content if isinstance(content, dict) else None)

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

    def has_answer(self, request_id: str) -> bool:
        """답 파일이 있는지(읽을 수 없어도 있는 것이다).

        @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
        """
        return os.path.lexists(self._answer_path(request_id))

    def read_answer(self, request_id: str) -> StoredAnswer | None:
        """답 파일을 읽는다. 없거나 모양이 틀리면 None이다. 너무 깊은 파일의 RecursionError는 올린다(주문 명령이 까닭을 가른다)."""
        try:
            data = json.loads(read_small_text(self._answer_path(request_id)))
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

    def read_answer_checked(self, request_id: str) -> StoredAnswer | None:
        """답 파일을 읽는다. 없으면 None, 있는데 읽지 못하면 AnswerFileError다(글 받기, 14.6).

        @doc: knowledge/semantic/design/Deploy.md#1466-파일이-깨지거나-디스크가-가득-찰-때
        """
        path = self._answer_path(request_id)
        if not path.exists() and not path.is_symlink():
            return None
        try:
            answer = self.read_answer(request_id)
        except RecursionError:  # 너무 깊은 파일. 글 받기를 켠 봇의 고리를 멈추지 않는다.
            answer = None
        if answer is None:
            raise AnswerFileError(f"answer {request_id} cannot be read")
        return answer

    def write_auto_request(self, request: AutoRequest) -> None:
        """자동 투자 요청을 둔다. 앞의 요청이 남아 있으면 덮는다.

        @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
        """
        if not isinstance(request.enabled, bool):
            raise TypeError("enabled must be bool")
        _write_private(
            self._folder / AUTO_REQUEST_NAME,
            {
                "enabled": request.enabled,
                "reason": request.reason,
                "requested_at": require_aware(request.requested_at, "requested_at").isoformat(),
            },
        )

    def peek_auto_request(self) -> AutoRequest | None:
        """아직 처리되지 않은 요청을 지우지 않고 읽는다. 없거나 모양이 틀리면 None이다.

        @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
        """
        try:
            return _auto_request(self._folder / AUTO_REQUEST_NAME)
        except AutoRequestError:
            return None

    def take_auto_request(self) -> AutoRequest | None:
        """처리할 요청을 가져온다. 없으면 None이다. 지우지 않으므로 다 처리한 뒤 finish_auto_request를 부른다.

        처리하던 요청(`.auto_request.taking`)이 남아 있으면 그것부터 준다(옮긴 뒤 죽었을 때). 아니면
        `auto_request.json`을 그 이름으로 옮긴 뒤 읽는다. 읽는 사이에 봇이 둔 새 요청은 다음에 준다.
        읽지 못하면 지우고 AutoRequestError다.

        @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
        """
        taking = self._folder / _AUTO_TAKING
        if not taking.exists():
            try:
                os.replace(self._folder / AUTO_REQUEST_NAME, taking)
            except FileNotFoundError:
                return None
            sync_folder(self._folder)
        try:
            return _auto_request(taking)
        except AutoRequestError:
            self.finish_auto_request()
            raise

    def finish_auto_request(self) -> None:
        """처리한 요청을 지운다.

        @doc: knowledge/semantic/design/Deploy.md#1310-자동-투자-스위치
        """
        (self._folder / _AUTO_TAKING).unlink(missing_ok=True)
        sync_folder(self._folder)

    def write_fills_request(self, requested_at: datetime) -> bool:
        """모의의 요청을 둔다. 같은 날 기다리거나 처리 중인 요청이 있으면 거짓이다.

        @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
        """
        day = require_aware(requested_at, "requested_at").astimezone(Market.KR.timezone).date()
        pending = self._folder / _FILLS_REQUEST
        for path in (pending, self._folder / _FILLS_TAKING):
            try:
                previous = _fills_request(path)
            except ValueError:
                continue
            if previous is not None and previous.astimezone(Market.KR.timezone).date() >= day:
                return False
        _write_private(pending, {"requested_at": requested_at.isoformat()})
        return True

    def take_fills_request(self) -> datetime | None:
        """요청을 가져오고 마칠 때까지 남긴다. 읽을 수 없는 것은 보내지 않고 치운다.

        @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
        """
        taking = self._folder / _FILLS_TAKING
        if not os.path.lexists(taking):
            try:
                os.replace(self._folder / _FILLS_REQUEST, taking)
            except FileNotFoundError:
                return None
            sync_folder(self._folder)
        try:
            return _fills_request(taking)
        except ValueError:
            self.finish_fills_request()
            raise

    def finish_fills_request(self) -> None:
        """처리한 체결 확인 요청을 지운다.

        @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
        """
        (self._folder / _FILLS_TAKING).unlink(missing_ok=True)
        sync_folder(self._folder)

    def _answer_path(self, request_id: str) -> Path:
        _require_request_id(request_id)
        return self._folder / _ANSWERS / f"{request_id}.json"

    def _sent_path(self, request_id: str) -> Path:
        _require_request_id(request_id)
        return self._folder.joinpath(*_SENT, f"{request_id}.json")

    def _post(self, content: dict[str, Any]) -> Path:
        name = f"{time.time_ns():020d}-{os.getpid()}-{next(_counter):06d}.json"
        path = self._folder / _OUTBOX / name
        _write_private(path, content)
        return path


def _require_request_id(request_id: object) -> None:
    if not isinstance(request_id, str) or not request_id or "/" in request_id or request_id.startswith("."):
        raise ValueError(f"bad request id {request_id!r}")


def _auto_request(path: Path) -> AutoRequest | None:
    try:
        text = read_small_text(path)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise AutoRequestError(f"{path.name} cannot be read: {type(error).__name__}") from None
    try:
        data = json.loads(text)
        enabled, reason = data["enabled"], data.get("reason")
        if not isinstance(enabled, bool) or not (reason is None or isinstance(reason, str)):
            raise TypeError("wrong field types")
        at = require_aware(datetime.fromisoformat(data["requested_at"]), "requested_at")
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise AutoRequestError(f"{path.name} is malformed: {type(error).__name__}") from None
    return AutoRequest(enabled=enabled, reason=reason, requested_at=at)


def _fills_request(path: Path) -> datetime | None:
    try:
        if path.is_symlink():
            raise ValueError("a fills request cannot be a symlink")
        data = json.loads(read_small_text(path))
        if not isinstance(data, dict) or set(data) != {"requested_at"}:
            raise ValueError("wrong fields")
        return require_aware(datetime.fromisoformat(data["requested_at"]), "requested_at").astimezone(Market.KR.timezone)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("cannot read the fills request") from None


def read_small_text(path: Path) -> str:
    """보통 파일만 기다리지 않고 1MiB까지 읽는다. 파이프, 장치, 너무 큰 파일은 OSError다. 봇의 고리가 파일 하나에 서지 않게 한다.

    @doc: knowledge/semantic/design/Deploy.md#143-텔레그램-폴더
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError(f"{path.name} is not a regular file")
        data = stream.read(_READ_LIMIT + 1)
    if len(data) > _READ_LIMIT:
        raise OSError(f"{path.name} is larger than {_READ_LIMIT} bytes")
    return data.decode("utf-8")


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
