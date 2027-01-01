"""입출금 기록 경로(`POST /v1/accounts/{account}/transfers`).

@doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
"""

import json
import logging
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
from roboframework.trading.runner import record_transfer

_LOG = logging.getLogger(__name__)
_ALLOWED_KEYS = frozenset({"amount", "note"})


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
                result = await run_in_threadpool(self._record, account, amount, note)
                return JSONResponse(status_code=201, content=result)
            except _Refused as refused:
                return JSONResponse(
                    status_code=refused.status,
                    content={"account": account, "error": {"code": refused.code, "message": refused.message}},
                )

    def _record(self, account: str, amount, note: str) -> dict[str, Any]:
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
                    journal.append("transfer", at=recorded_at, amount=str(amount), note=note)
            except JournalLockedError:
                raise _Refused(409, "journal_locked", "the journal is currently locked by another process") from None
            except JournalError as error:
                raise _Refused(500, "journal_error", f"cannot read journal: {type(error).__name__}") from None
            except OSError as error:
                raise _Refused(500, "transfer_unwritable", f"cannot write transfer: {type(error).__name__}") from None
            except ValueError as error:
                raise _Refused(400, "invalid_request", str(error)) from None
        _LOG.info("recorded transfer via engine api account=%s", account)
        return {
            "status": "ok",
            "account": account,
            "amount": format(amount, "f"),
            "note": note,
            "recorded_at": recorded_at.isoformat(),
        }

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
