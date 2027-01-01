"""입출금 기록 경로(`POST /v1/accounts/{account}/transfers`).

@doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
"""

import json
import logging
import re
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from roboframework.api.live_accounts import LiveAccountView
from roboframework.api.settings import ApiSettings
from roboframework.broker import AccountMode
from roboframework.services.transfer_requests import parse_transfer_amount, validate_transfer_note
from roboframework.trading.accounts import AccountPaths, foreign_folder
from roboframework.trading.journal import (
    JournalError,
    JournalLockedError,
    OrderJournal,
    other_account,
    view_records,
)

_LOG = logging.getLogger(__name__)
_ALLOWED_KEYS = frozenset({"amount", "note"})
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


class TransferRoutes:
    """입출금 기록 경로를 앱에 단다.

    @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
    """

    def __init__(self, settings: ApiSettings, clock: Callable[[], datetime]) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()
        self._live = LiveAccountView(settings)

    def attach(self, app: FastAPI) -> None:
        """2.32 입출금 기록 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
        """

        @app.post("/v1/accounts/{account}/transfers")
        async def create_transfer(request: Request) -> Any:
            account = request.path_params.get("account")
            if account not in ("paper", "live"):
                return JSONResponse(
                    status_code=404,
                    content={"error": {"code": "not_found", "message": "account must be paper or live"}},
                )
            try:
                amount, note = _parse_body(await request.body())
                request_id = _idempotency_key(request.headers.get("idempotency-key"))
                status_code, result = await run_in_threadpool(self._record, account, amount, note, request_id)
                return JSONResponse(status_code=status_code, content=result)
            except _Refused as refused:
                return JSONResponse(
                    status_code=refused.status,
                    content={"account": account, "error": {"code": refused.code, "message": refused.message}},
                )

    def _record(self, account: str, amount, note: str, request_id: str | None = None) -> tuple[int, dict[str, Any]]:
        mode = AccountMode.LIVE if account == "live" else AccountMode.PAPER
        with self._lock:
            paths = self._paths(account)
            if (problem := foreign_folder(paths, mode)) is not None:
                raise _Refused(409, "wrong_account", problem)
            journal = OrderJournal(paths.folder)
            recorded_at = self._clock()
            try:
                with journal.lock():
                    records = journal.records()
                    wrong = other_account(records, mode)
                    if wrong is not None:
                        raise _Refused(409, "wrong_account", f"journal belongs to {wrong.value}, not {mode.value}")
                    if not view_records(records).adopted:
                        raise _Refused(409, "not_adopted", "adopt the account before recording transfers")
                    if request_id is not None:
                        existing = _find_transfer(records, request_id)
                        if existing is not None:
                            return _duplicate_response(account, existing, amount, note, request_id)
                    extra = {} if request_id is None else {"request_id": request_id}
                    journal.append("transfer", at=recorded_at, amount=str(amount), note=note, **extra)
            except JournalLockedError:
                raise _Refused(409, "journal_locked", "the journal is currently locked by another process") from None
            except JournalError as error:
                raise _Refused(500, "journal_error", f"cannot read journal: {type(error).__name__}") from None
            except OSError as error:
                raise _Refused(500, "transfer_unwritable", f"cannot write transfer: {type(error).__name__}") from None
            except ValueError as error:
                raise _Refused(400, "invalid_request", str(error)) from None
        _LOG.info("recorded transfer via engine api account=%s", account)
        payload: dict[str, Any] = {
            "status": "ok",
            "account": account,
            "amount": format(amount, "f"),
            "note": note,
            "recorded_at": recorded_at.isoformat(),
        }
        if request_id is not None:
            payload["request_id"] = request_id
        return 201, payload

    def _paths(self, account: str) -> AccountPaths:
        if account == "paper":
            folder = self._settings.trading_dir
            if not folder.is_dir():
                raise _Refused(503, "not_configured", "the account folder (ROBOFRAMEWORK_TRADING_DIR) does not exist")
            return AccountPaths(folder)
        if self._settings.live_trading_dir is None:
            raise _Refused(503, "account_not_configured", "ROBOFRAMEWORK_LIVE_TRADING_DIR is not set")
        paths, problem = self._live.paths()
        if paths is None:
            raise _Refused(409, "wrong_account", problem or "the live account folder is unavailable")
        return paths


def _parse_body(body: bytes):
    if not body:
        raise _Refused(400, "invalid_request", "request body is required")
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _Refused(400, "invalid_request", "request body must be valid JSON") from None
    if not isinstance(raw, dict):
        raise _Refused(400, "invalid_request", "request body must be a JSON object")
    extra = set(raw) - _ALLOWED_KEYS
    if extra:
        raise _Refused(400, "invalid_request", f"unexpected fields: {', '.join(sorted(extra))}")
    if "amount" not in raw:
        raise _Refused(400, "invalid_request", "amount is required")
    try:
        amount = parse_transfer_amount(raw["amount"])
        note = validate_transfer_note(raw.get("note", ""))
    except ValueError as error:
        raise _Refused(400, "invalid_request", str(error)) from None
    return amount, note


def _idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    if not _IDEMPOTENCY_KEY.fullmatch(value):
        raise _Refused(400, "invalid_request", "Idempotency-Key must be 1..64 chars of [A-Za-z0-9._-]")
    return value


def _find_transfer(records: list[dict[str, Any]], request_id: str) -> dict[str, Any] | None:
    for record in records:
        if record.get("type") == "transfer" and record.get("request_id") == request_id:
            return record
    return None


def _duplicate_response(
    account: str, existing: dict[str, Any], amount, note: str, request_id: str
) -> tuple[int, dict[str, Any]]:
    from decimal import Decimal

    if Decimal(existing["amount"]) != amount or existing.get("note", "") != note:
        raise _Refused(409, "idempotency_conflict", "Idempotency-Key was already used with different amount or note")
    return 200, {
        "status": "ok",
        "account": account,
        "amount": format(amount, "f"),
        "note": note,
        "recorded_at": existing["at"],
        "request_id": request_id,
        "duplicate": True,
    }
