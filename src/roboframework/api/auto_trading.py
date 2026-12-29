"""자동 투자 스위치 경로(GET·PUT /v1/auto-trading). 저장과 읽기는 trading.auto_switch를 그대로 쓴다.

@doc: knowledge/semantic/design/EngineApi.md#219-get-v1auto-trading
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

from roboframework.api.live_accounts import LiveAccountView, _safe
from roboframework.api.settings import ApiSettings
from roboframework.broker import AccountMode
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import (
    LINK_REFUSAL, AutoSwitchError, read_auto_switch, require_reason, set_auto_switch,
)

_LOG = logging.getLogger(__name__)
_FIELDS = frozenset({"enabled", "reason"})
_STATUS = {"live_account": (409, "live_account"), "unwritable": (500, "auto_trading_unwritable")}


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


class AutoTradingRoutes:
    """자동 투자 스위치 경로를 앱에 단다. 바꾸는 곳은 app이다.

    @doc: knowledge/semantic/design/EngineApi.md#219-get-v1auto-trading
    """

    def __init__(self, settings: ApiSettings, clock: Callable[[], datetime]) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = threading.Lock()
        self._live = LiveAccountView(settings)

    def attach(self, app: FastAPI) -> None:
        """2.19~2.20의 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
        """

        @app.get("/v1/auto-trading")
        @app.get("/v1/accounts/{account}/auto-trading")
        async def read(request: Request) -> Any:
            account = request.path_params.get("account")
            try:
                _require_account(account)
                if account == "live":
                    return {**await run_in_threadpool(self._read_live), "account": account}
                paths = self._paths()
            except _Refused as refused:
                return _refusal(refused, account)
            result = (await run_in_threadpool(read_auto_switch, paths)).as_json()
            return result if account is None else {**result, "account": account}

        @app.put("/v1/auto-trading")
        @app.put("/v1/accounts/{account}/auto-trading")
        async def change(request: Request) -> Any:
            account = request.path_params.get("account")
            try:
                _require_account(account)
                enabled, reason = _body(await request.body())
                return await run_in_threadpool(self._change, account, enabled, reason)
            except _Refused as refused:
                return _refusal(refused, account)

    def _paths(self) -> AccountPaths:
        folder = self._settings.trading_dir
        if not folder.is_dir():
            raise _Refused(503, "not_configured", "the account folder (ROBOFRAMEWORK_TRADING_DIR) does not exist")
        return AccountPaths(folder)

    def _change(self, account: str | None, enabled: bool, reason: str | None) -> Any:
        with self._lock:
            if account == "live":
                if enabled:
                    raise _Refused(409, "live_account", "refusing to turn on auto trading for a live account")
                return {**self._write_live(reason), "account": account}
            if account is None and self._settings.has_live_settings:
                return self._change_both(enabled, reason)
            result = self._write_paper(self._paths(), enabled, reason)
            return result if account is None else {**result, "account": account}

    def _write_paper(self, paths: AccountPaths, enabled: bool, reason: str | None) -> dict[str, Any]:
        try:
            switch = set_auto_switch(paths, enabled=enabled, by="app", reason=reason, at=self._clock())
        except AutoSwitchError as error:
            status, code = _STATUS.get(error.code, (500, "auto_trading_unwritable"))
            raise _Refused(status, code, str(error)) from None
        _LOG.info("auto trading %s through the engine api", "on" if switch.enabled else "off")
        return switch.as_json()

    def _read_live(self) -> dict[str, Any]:
        if self._settings.live_trading_dir is None:
            raise _Refused(503, "account_not_configured", "ROBOFRAMEWORK_LIVE_TRADING_DIR is not set")
        paths, problem = self._live.switch_paths()
        if paths is None:
            return {"enabled": None, "changed_at": None, "changed_by": None, "reason": None, "problem": problem}
        result = read_auto_switch(paths, AccountMode.LIVE, reject_link=True).as_json()
        return {**result, "reason": _safe(result.get("reason")),
                "enabled": None if result["problem"] == LINK_REFUSAL else result["enabled"]}

    def _write_live(self, reason: str | None) -> dict[str, Any]:
        if self._settings.live_trading_dir is None:
            raise _Refused(503, "account_not_configured", "ROBOFRAMEWORK_LIVE_TRADING_DIR is not set")
        paths, problem = self._live.switch_paths()
        if paths is None:
            raise _Refused(500, "auto_trading_unwritable", problem or "the live account folder is unavailable")
        try:
            switch = set_auto_switch(
                paths, enabled=False, by="app", reason=reason, at=self._clock(), account=AccountMode.LIVE, reject_link=True,
            )
        except AutoSwitchError:
            raise _Refused(500, "auto_trading_unwritable", "the live auto trading switch could not be written") from None
        _LOG.info("auto trading off through the engine api: live")
        result = switch.as_json()
        return {**result, "reason": _safe(result.get("reason"))}

    def _change_both(self, enabled: bool, reason: str | None) -> Any:
        paper, problem, paths = None, None, None
        try:
            paths = self._paths()
            paper = self._write_paper(paths, enabled, reason)
        except _Refused as error:
            problem = error
            if enabled:
                raise
        live = self._report_live(enabled, reason)
        if problem is None:
            accounts = {"paper": {"enabled": enabled, "code": None}, "live": live}
            if enabled or (live["enabled"] is False and live["code"] is None):
                return {**(paper or {}), "accounts": accounts}
            error = _Refused(500, "auto_trading_partial", "모의는 껐지만 실전은 끄지 못했습니다. 텔레그램에서 /auto off 실전을 보내세요.")
        else:
            seen = read_auto_switch(paths).enabled if paths is not None else None
            accounts = {"paper": {"enabled": seen, "code": "auto_trading_unwritable"}, "live": live}
            error = _Refused(500, "auto_trading_unwritable", "모의의 자동 투자를 끄지 못했습니다. 계좌별 상태를 확인하세요.")
        return _refusal(error, accounts=accounts)

    def _report_live(self, enabled: bool, reason: str | None) -> dict[str, Any]:
        try:
            view = self._read_live() if enabled else self._write_live(reason)
            code = "account_folder_wrong" if view["enabled"] is None else None
            return {"enabled": view["enabled"], "code": code}
        except _Refused as error:
            if error.code == "account_not_configured":
                return {"enabled": None, "code": error.code}
            view = self._read_live()
            code = "account_folder_wrong" if self._live.switch_paths()[0] is None else error.code
            return {"enabled": view["enabled"], "code": code}


def _require_account(account: str | None) -> None:
    if account is not None and account not in ("paper", "live"):
        raise _Refused(404, "unknown_account", "unknown account")


def _body(body: bytes) -> tuple[bool, str | None]:
    try:
        content = json.loads(body) if body.strip() else None
    except (ValueError, RecursionError):
        raise _Refused(400, "bad_request", "body must be JSON") from None
    if not isinstance(content, dict) or set(content) - _FIELDS:
        raise _Refused(400, "bad_request", 'body must be {"enabled": true|false, "reason": "<text>"}')
    enabled = content.get("enabled")
    if not isinstance(enabled, bool):
        raise _Refused(400, "bad_request", "enabled must be true or false")
    try:
        reason = require_reason(content.get("reason"))
    except (TypeError, ValueError) as error:
        raise _Refused(400, "bad_request", str(error)) from None
    return enabled, reason


def _refusal(refused: _Refused, account: str | None = None, *, accounts: dict | None = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": refused.code, "message": refused.message}}
    if account in ("paper", "live"):
        body["account"] = account
    if accounts is not None:
        body["accounts"] = accounts
    return JSONResponse(status_code=refused.status, content=body)
