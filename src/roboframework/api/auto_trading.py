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

from roboframework.api.settings import ApiSettings
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import AutoSwitchError, read_auto_switch, require_reason, set_auto_switch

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

    def attach(self, app: FastAPI) -> None:
        """2.19~2.20의 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
        """

        @app.get("/v1/auto-trading")
        async def read() -> Any:
            try:
                paths = self._paths()
            except _Refused as refused:
                return _refusal(refused)
            return (await run_in_threadpool(read_auto_switch, paths)).as_json()

        @app.put("/v1/auto-trading")
        async def change(request: Request) -> Any:
            try:
                enabled, reason = _body(await request.body())
                paths = self._paths()
                return await run_in_threadpool(self._change, paths, enabled, reason)
            except _Refused as refused:
                return _refusal(refused)

    def _paths(self) -> AccountPaths:
        folder = self._settings.trading_dir
        if not folder.is_dir():
            raise _Refused(503, "not_configured", "the account folder (ROBOFRAMEWORK_TRADING_DIR) does not exist")
        return AccountPaths(folder)

    def _change(self, paths: AccountPaths, enabled: bool, reason: str | None) -> dict[str, Any]:
        with self._lock:
            try:
                switch = set_auto_switch(paths, enabled=enabled, by="app", reason=reason, at=self._clock())
            except AutoSwitchError as error:
                status, code = _STATUS.get(error.code, (500, "auto_trading_unwritable"))
                raise _Refused(status, code, str(error)) from None
        _LOG.info("auto trading %s through the engine api", "on" if switch.enabled else "off")
        return switch.as_json()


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


def _refusal(refused: _Refused) -> JSONResponse:
    return JSONResponse(
        status_code=refused.status, content={"error": {"code": refused.code, "message": refused.message}}
    )
