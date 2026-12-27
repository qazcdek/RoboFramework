"""엔진 API의 FastAPI 앱: 경로, 토큰 확인, 오류 모양.

@doc: knowledge/semantic/design/EngineApi.md#2-응답-예시
@doc: knowledge/semantic/design/EngineApi.md#3-공통-규칙
"""

import hmac
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from roboframework import get_version
from roboframework.api import reading
from roboframework.api.auth import AuthRoutes
from roboframework.api.auto_trading import AutoTradingRoutes
from roboframework.api.docker_cleanup import DockerCleanupRoutes
from roboframework.api.engine_check import EngineCheckRoutes
from roboframework.api.fill_compare import FillCompareRoutes
from roboframework.api.keys import KeyRoutes
from roboframework.api.agents import AgentRoutes
from roboframework.api.models import ModelRoutes
from roboframework.api.settings import ApiSettings
from roboframework.risk import RiskSettingsError, load_settings
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.risk.emergency import halt
from roboframework.services.order_preview import read_names

API_VERSION = 1
_LOG = logging.getLogger(__name__)
_SEOUL = ZoneInfo("Asia/Seoul")
_MAX_RANGE_DAYS = 400
_REASON_LIMIT = 200
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FIRST_DAY = date(2000, 1, 1)
_LAST_DAY = date(2100, 12, 31)
_LOCAL_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
_ERROR_CODES = {400: "bad_request", 401: "unauthorized", 404: "not_found", 405: "method_not_allowed"}


class _ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


class _TokenCheck:
    """Host와 토큰을 확인하고, 경로에서 새어 나온 예외를 500 internal로 바꾼다."""

    def __init__(self, app: Any, *, expected: bytes) -> None:
        self._app, self._expected = app, expected

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        # 다른 사이트가 이름을 127.0.0.1로 돌려 부르는 일(DNS rebinding)을 막는다.
        if not _local_host(request.headers.get("host", "")):
            await _error(400, "bad_host", "the Host header must be a loopback address")(scope, receive, send)
            return
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, self._expected):
            await _error(401, "unauthorized", "missing or wrong token")(scope, receive, send)
            return
        started = False

        async def watch(message: Any) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self._app(scope, receive, watch)
        except Exception as error:
            # 글에 값이 섞일 수 있으므로 예외의 종류만 남긴다.
            _LOG.error("%s %s failed: %s", request.method, request.url.path, type(error).__name__)
            if not started:
                await _error(500, "internal", type(error).__name__)(scope, receive, send)


def create_app(
    settings: ApiSettings,
    *,
    token: str,
    clock: Callable[[], datetime] | None = None,
    accounts_http: Callable[[HttpRequest], HttpResponse] | None = None,
    lookup: Callable[[str], str | None] | None = None,
    models: ModelRoutes | None = None,
    docker_cleanup: DockerCleanupRoutes | None = None,
    agents: AgentRoutes | None = None,
    fill_compare: FillCompareRoutes | None = None,
    engine_check: EngineCheckRoutes | None = None,
) -> FastAPI:
    """경로와 토큰 확인을 단 앱을 만든다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    if not isinstance(token, str) or len(token) < 16:
        raise ValueError("token must be a string of at least 16 characters")
    now = clock or (lambda: datetime.now(UTC))
    expected = f"Bearer {token}".encode()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    # 순수 ASGI 미들웨어다. BaseHTTPMiddleware는 경로가 연결이 끊긴 것을 알 수 없게 만든다(모델 관리의 자식 끝내기).
    app.add_middleware(_TokenCheck, expected=expected)

    @app.exception_handler(_ApiError)
    async def api_error(request: Request, error: _ApiError) -> JSONResponse:
        return _error(error.status, error.code, error.message)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        code = _ERROR_CODES.get(error.status_code, "internal")
        return _error(error.status_code, code, str(error.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return _error(400, "bad_request", "request is not valid")

    cache: dict[str, Any] = {}

    def names() -> dict[str, str]:
        # 종목 마스터는 하루에 한 번만 바뀌므로 서울 날짜가 바뀔 때만 다시 읽는다.
        today = now().astimezone(_SEOUL).date()
        if cache.get("day") != today:
            cache["names"] = read_names(settings.data_dir, today)
            cache["day"] = today
        return cache["names"]

    def journal() -> tuple[list[dict[str, Any]] | None, str | None]:
        try:
            return reading.read_journal(settings.trading_dir), None
        except reading.BrokenData as error:
            return None, str(error)

    @app.get("/v1/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "api_version": API_VERSION, "engine_version": get_version(), "time": now().isoformat()}

    @app.get("/v1/account")
    def account() -> dict[str, Any]:
        records, problem = journal()
        if records is None:
            return {**reading.empty_account(), "status": "broken", "problem": problem}
        try:
            return reading.account(records, settings.data_dir, now(), names())
        except reading.BrokenData as error:
            return {**reading.empty_account(), "status": "broken", "problem": str(error)}

    @app.get("/v1/targets/latest")
    def targets_latest() -> dict[str, Any]:
        return reading.targets_latest(settings.targets_dir, names())

    @app.get("/v1/orders")
    def orders(request: Request) -> dict[str, Any]:
        start, end = _period(request, now(), 30)
        records, problem = journal()
        empty = {"status": "broken", "as_of": None, "problem": problem, "from": start.isoformat(),
                 "to": end.isoformat(), "orders": []}
        if records is None:
            return empty
        try:
            return reading.orders(records, start, end, names())
        except reading.BrokenData as error:
            return {**empty, "problem": str(error)}

    @app.get("/v1/history")
    def history(request: Request) -> dict[str, Any]:
        start, end = _period(request, now(), 90)
        records, problem = journal()
        empty = {"status": "broken", "as_of": None, "problem": problem, "from": start.isoformat(),
                 "to": end.isoformat(), "baseline_equity": None, "days": [], "transfers": []}
        if records is None:
            return empty
        try:
            return reading.history(records, start, end)
        except reading.BrokenData as error:
            return {**empty, "problem": str(error)}

    @app.get("/v1/safety")
    def safety() -> dict[str, Any]:
        records, problem = journal()
        return reading.safety(settings.risk_settings, records, now(), problem)

    @app.post("/v1/safety/stop")
    async def stop(request: Request) -> dict[str, Any]:
        reason = await _reason(request)
        if settings.risk_settings is None:
            raise _ApiError(
                500,
                "stop_not_applied",
                "the halt was NOT turned on: ROBOFRAMEWORK_RISK_SETTINGS is not set, so the halt file is unknown; "
                "orders may still go out",
            )
        try:
            halt_file = load_settings(settings.risk_settings).halt_file
        except RiskSettingsError:
            raise _ApiError(
                500,
                "stop_failed_settings_broken",
                "the halt was not turned on because the risk settings cannot be read; "
                "while they stay broken every order is refused, but orders resume once they are fixed",
            ) from None
        problem = None
        try:
            made = halt(halt_file, reason=f"desktop: {reason}" if reason else "desktop", now=now())
        except OSError as error:
            problem = type(error).__name__
        if problem is not None:
            raise _ApiError(
                500,
                "stop_not_applied",
                f"the halt was NOT turned on: the halt file cannot be written ({problem}); orders may still go out",
            )
        _LOG.warning("emergency halt %s from the desktop", "turned on" if made else "was already on")
        return {"status": "ok", "stopped": True, "already_halted": not made, "halt": reading.halt_info(halt_file)}

    AuthRoutes(settings, now, http=accounts_http, lookup=lookup).attach(app)
    KeyRoutes(settings, now).attach(app)
    AutoTradingRoutes(settings, now).attach(app)
    (docker_cleanup or DockerCleanupRoutes(now)).attach(app)
    workers = models or ModelRoutes(settings)
    workers.attach(app)
    agent_workers = agents or AgentRoutes(settings)
    agent_workers.attach(app)
    fill_workers = fill_compare or FillCompareRoutes(settings, now)
    fill_workers.attach(app)
    checks = engine_check or EngineCheckRoutes(settings, now)
    checks.attach(app)

    def stop_workers() -> None:
        workers.stop()
        agent_workers.stop()
        fill_workers.stop()
        checks.stop()

    # 꺼질 때 도는 자식을 바로 끝내도록 신호 처리가 부른다(cli._serve).
    app.state.stop_workers = stop_workers
    return app


def _period(request: Request, now: datetime, default_days: int) -> tuple[date, date]:
    today = now.astimezone(_SEOUL).date()
    end = _date(request.query_params.get("to"), "to") or today
    start = _date(request.query_params.get("from"), "from") or end - timedelta(days=default_days)
    if start > end:
        raise _ApiError(400, "bad_request", "from must not be later than to")
    if (end - start).days > _MAX_RANGE_DAYS:
        raise _ApiError(400, "bad_request", f"the period must be at most {_MAX_RANGE_DAYS} days")
    return start, end


def _date(text: str | None, name: str) -> date | None:
    if text is None or text == "":
        return None
    problem = f"{name} must be YYYY-MM-DD between {_FIRST_DAY} and {_LAST_DAY}"
    if not _DATE.fullmatch(text):
        raise _ApiError(400, "bad_request", problem)
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise _ApiError(400, "bad_request", problem) from None
    if not _FIRST_DAY <= day <= _LAST_DAY:
        raise _ApiError(400, "bad_request", problem)
    return day


def _local_host(header: str) -> bool:
    host = header.strip().lower()
    if host.startswith("["):
        name, _, rest = host[1:].partition("]")
        port = rest.removeprefix(":") if rest.startswith(":") else (None if not rest else "x")
    else:
        name, _, port = host.partition(":")
        port = port if _ else None
    if port is not None and not port.isdigit():
        return False
    return name in _LOCAL_NAMES


async def _reason(request: Request) -> str:
    body = await request.body()
    if not body.strip():
        return ""
    try:
        content = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _ApiError(400, "bad_request", "body must be JSON") from None
    if not isinstance(content, dict):
        raise _ApiError(400, "bad_request", "body must be a JSON object")
    reason = content.get("reason", "")
    if not isinstance(reason, str) or len(reason) > _REASON_LIMIT:
        raise _ApiError(400, "bad_request", f"reason must be text of at most {_REASON_LIMIT} characters")
    return reason.strip()
