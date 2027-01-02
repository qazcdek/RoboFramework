"""엔진 API의 체결 견줌 경로(2.28, 읽기만). 견주는 일은 자식 프로세스([fill_compare_worker])가 하고 API는 모델
관리 경로와 같은 방법으로 비동기로 기다린다.

@doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
@doc: knowledge/semantic/design/EngineApi.md#229-체결-견줌-오류
"""

import re
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from roboframework.api.live_accounts import LiveAccountView
from roboframework.api.models import ModelRoutes, _Refused
from roboframework.api.settings import ApiSettings

_SEOUL = ZoneInfo("Asia/Seoul")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_ERRORS = {
    "bad_request": (400, "bad_request"),
    "journal_unreadable": (500, "fill_compare_unreadable"),
    "bars_unreadable": (500, "daily_bars_unreadable"),
}
_RENAMED = {"models_timeout": "fill_compare_timeout", "models_failed": "fill_compare_failed"}


class FillCompareRoutes(ModelRoutes):
    """체결 견줌 경로를 앱에 단다. 자식 프로세스의 띄우기, 둘까지 함께, 끊긴 요청과 꺼질 때의 처리는 모델 관리
    경로(ModelRoutes)와 같고 시간 한도는 30초다. clock은 기본 날짜·달을 정하는 시각, worker는 테스트가 바꾸는 명령이다.

    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
    """

    def __init__(self, settings: ApiSettings, clock: Callable[[], datetime], *, timeout: float = 30.0,
                 worker: Sequence[str] | None = None) -> None:
        super().__init__(settings, timeout=timeout,
                         worker=worker or (sys.executable, "-m", "roboframework.api.fill_compare_worker"))
        self._clock = clock
        self._live = LiveAccountView(settings)

    def attach(self, app: FastAPI) -> None:
        """2.28의 두 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
        """

        @app.get("/v1/fill-compare/day")
        @app.get("/v1/accounts/{account}/fill-compare/day")
        async def day(request: Request) -> Any:
            account = request.path_params.get("account")
            if account not in (None, "paper", "live"):
                return _failure(404, "unknown_account", "unknown account")
            text = request.query_params.get("date")
            if text is not None and not _real_date(text):
                return _failure(400, "bad_request", "date must be YYYY-MM-DD", account)
            return await self._compare({"view": "day", "date": text}, request, account)

        @app.get("/v1/fill-compare/month")
        @app.get("/v1/accounts/{account}/fill-compare/month")
        async def month(request: Request) -> Any:
            account = request.path_params.get("account")
            if account not in (None, "paper", "live"):
                return _failure(404, "unknown_account", "unknown account")
            text = request.query_params.get("month")
            if text is not None and not _MONTH.fullmatch(text):
                return _failure(400, "bad_request", "month must be YYYY-MM", account)
            if text is None:
                text = self._clock().astimezone(_SEOUL).strftime("%Y-%m")
            return await self._compare({"view": "month", "month": text}, request, account)

    async def _compare(self, request: dict[str, Any], http: Request, account: str | None) -> Any:
        trading = self._settings.trading_dir
        if account == "live":
            if self._settings.live_trading_dir is None:
                return _failure(503, "account_not_configured", "ROBOFRAMEWORK_LIVE_TRADING_DIR is not set", account)
            paths, problem = await run_in_threadpool(self._live.switch_paths)
            if paths is None:
                return _failure(500, "account_folder_wrong", problem or "the live account folder is unavailable", account)
            trading = paths.folder
        data = self._settings.data_dir
        if data is None:
            return _failure(503, "not_configured", "ROBOFRAMEWORK_DATA_DIR is not set", account)
        today = self._clock().astimezone(_SEOUL).date().isoformat()
        try:
            answer = await self._run({**request, "today": today, "trading_dir": str(trading),
                                      "data_dir": str(data)}, http)
        except _Refused as refused:
            code = _RENAMED.get(refused.code, refused.code)
            message = refused.message.replace("reading the attempts", "comparing the fills") if code != refused.code else refused.message
            return _failure(refused.status, code, message, account)
        if answer.get("ok") is True:
            result = answer.get("result")
            return JSONResponse(content=result if account is None else {**result, "account": account})
        status, code = _ERRORS.get(str(answer.get("error")), (500, "fill_compare_failed"))
        message = str(answer.get("message", ""))
        if account == "live" and code == "fill_compare_unreadable":
            message = "the live order journal cannot be read"
        return _failure(status, code, message, account)


def _failure(status: int, code: str, message: str, account: str | None = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if account is not None:
        body["account"] = account
    return JSONResponse(content=body, status_code=status)


def _real_date(text: str) -> bool:
    if not _DATE.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True
