"""텔레그램 `/transfer` 요청을 매매 서비스로 넘기는 파일 대기열.

@doc: knowledge/semantic/design/Deploy.md#144-명령
"""

import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.market import require_aware
from roboframework.services.telegram_folder import _write_private, sync_folder
from roboframework.trading.cash_check import AUTO_ADJUST_PREFIX

TRANSFER_REQUESTS_DIR = "transfer_requests"
TRANSFER_FORMAT = "roboframework.transfer-request"
TRANSFER_FORMAT_VERSION = 1
NOTE_LIMIT = 200
_STRICT_AMOUNT = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")
_REQUIRED_KEYS = frozenset({"format", "format_version", "request_id", "amount", "note", "requested_at"})


@dataclass(frozen=True, slots=True, kw_only=True)
class TransferRequest:
    """입출금 기록 요청 하나.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """

    request_id: str
    amount: Decimal
    note: str
    requested_at: datetime


def parse_transfer_amount(text: str, *, allow_commas: bool = False) -> Decimal:
    """입출금 금액 문자열을 0이 아닌 유한한 Decimal로 바꾼다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    if not isinstance(text, str):
        raise ValueError("금액은 문자열이어야 합니다.")
    cleaned = text.replace(",", "") if allow_commas else text
    if not _STRICT_AMOUNT.fullmatch(cleaned):
        raise ValueError("금액은 0이 아닌 숫자로 입력하세요(예: +1000000 또는 -500000).")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError("금액을 숫자로 해석할 수 없습니다.") from None
    if not value.is_finite() or value == 0:
        raise ValueError("금액은 0이 아닌 유한한 수여야 합니다.")
    return value


def validate_transfer_note(note: object) -> str:
    """입출금 메모를 검사한다(최대 200자, 제어 문자 금지).

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    if not isinstance(note, str):
        raise ValueError("메모는 문자열이어야 합니다.")
    if len(note) > NOTE_LIMIT:
        raise ValueError(f"메모는 {NOTE_LIMIT}자 이하여야 합니다.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in note):
        raise ValueError("메모에는 줄바꿈이나 제어 문자를 넣을 수 없습니다.")
    trimmed = note.strip()
    if trimmed.startswith(AUTO_ADJUST_PREFIX):
        raise ValueError(f"메모는 {AUTO_ADJUST_PREFIX}으로 시작할 수 없습니다.")
    return trimmed


def write_transfer_request(
    telegram_dir: Path,
    *,
    amount: Decimal,
    note: str,
    requested_at: datetime,
    request_id: str | None = None,
) -> TransferRequest:
    """입출금 요청 파일을 `transfer_requests/`에 권한 600으로 원자적으로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount == 0:
        raise ValueError("amount must be a finite non-zero Decimal")
    checked_note = validate_transfer_note(note)
    checked_at = require_aware(requested_at, "requested_at")
    rid = request_id or uuid.uuid4().hex
    if not _REQUEST_ID.fullmatch(rid):
        raise ValueError("invalid transfer request_id")
    folder = Path(telegram_dir) / TRANSFER_REQUESTS_DIR
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_private(
        folder / f"{rid}.json",
        {
            "format": TRANSFER_FORMAT,
            "format_version": TRANSFER_FORMAT_VERSION,
            "request_id": rid,
            "amount": format(amount, "f"),
            "note": checked_note,
            "requested_at": checked_at.isoformat(),
        },
    )
    return TransferRequest(request_id=rid, amount=amount, note=checked_note, requested_at=checked_at)


def take_transfer_requests(telegram_dir: Path) -> list[tuple[Path, TransferRequest | None, str | None]]:
    """처리할 입출금 요청 파일들을 `.taking`으로 옮겨 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    folder = Path(telegram_dir) / TRANSFER_REQUESTS_DIR
    if not folder.is_dir():
        return []
    taking_files: list[Path] = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".taking"):
            taking_files.append(folder / name)
        elif name.endswith(".json") and not name.startswith("."):
            source = folder / name
            target = source.with_suffix(".taking")
            try:
                os.replace(source, target)
            except FileNotFoundError:
                continue
            taking_files.append(target)
            sync_folder(folder)
    results: list[tuple[Path, TransferRequest | None, str | None]] = []
    for path in sorted(set(taking_files)):
        try:
            results.append((path, _read_request(path), None))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as error:
            results.append((path, None, f"요청 파일을 읽지 못했습니다({type(error).__name__})"))
    return results


def finish_transfer_request(taking_path: Path) -> None:
    """처리가 끝난 `.taking` 요청 파일을 지운다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    taking_path.unlink(missing_ok=True)
    sync_folder(taking_path.parent)


def _read_request(path: Path) -> TransferRequest:
    if path.is_symlink():
        raise ValueError("symlink refused")
    raw: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != _REQUIRED_KEYS:
        raise ValueError("unexpected request shape")
    if raw["format"] != TRANSFER_FORMAT or raw["format_version"] != TRANSFER_FORMAT_VERSION:
        raise ValueError("unexpected request format")
    rid = raw["request_id"]
    if not isinstance(rid, str) or not _REQUEST_ID.fullmatch(rid):
        raise ValueError("invalid request_id")
    amount = parse_transfer_amount(raw["amount"])
    note = validate_transfer_note(raw["note"])
    requested_at = datetime.fromisoformat(raw["requested_at"])
    require_aware(requested_at, "requested_at")
    return TransferRequest(request_id=rid, amount=amount, note=note, requested_at=requested_at)
