"""엔진 API의 모델 관리 경로(읽기만). 기록을 읽는 일은 자식 프로세스가 하고 API는 비동기로 기다린다.

@doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
@doc: knowledge/semantic/design/EngineApi.md#218-모델-관리-오류
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from roboframework.api.settings import (
    CONFIRMATION_DIR_ENV,
    PORTFOLIO_CONFIRMATION_DIR_ENV,
    RESEARCH_SETTINGS_ENV,
    ApiSettings,
)

_LOG = logging.getLogger(__name__)
_KINDS = ("prediction", "portfolio", "allocation")
_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_TRIAL = re.compile(r"[1-9][0-9]{0,8}")
_PARALLEL = 2
_POLL = 0.2
_CHILD_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV")
_OUTPUT_LIMIT = 64 * 1024 * 1024
_ERRORS = {
    "bad_request": (400, "bad_request"),
    "not_found": (404, "attempt_not_found"),
    "unreadable": (500, "models_unreadable"),
}


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def catalog_sources(settings: ApiSettings) -> dict[str, Any] | None:
    """catalog의 읽는 곳(CatalogSources의 인자). 기록 폴더가 없으면 None, 운용 시도 번호가 틀리면 ValueError다.

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    journal = settings.journal_dir
    if journal is None:
        return None
    trial = settings.allocation_trial
    if trial is not None and not _TRIAL.fullmatch(trial):
        raise ValueError("ROBOFRAMEWORK_ALLOCATION_TRIAL must be a positive integer")
    return {
        "journal": str(journal),
        "allocations": str(settings.allocation_dir or journal.parent / "allocations"),
        "targets": str(settings.targets_dir or journal.parent / "targets"),
        "holdout": None if settings.holdout_dir is None else str(settings.holdout_dir),
        "allocation_trial": None if trial is None else int(trial),
        "portfolio_confirmations": (
            None if settings.portfolio_confirmation_dir is None else str(settings.portfolio_confirmation_dir)
        ),
    }


def candidate_sources(settings: ApiSettings) -> dict[str, Any] | None:
    """후보의 한눈 보기가 읽는 곳(CandidateSources의 인자). 설정하지 않은 자리는 None이다. 기록 폴더가 없으면 None,
    운용 시도 번호가 틀리거나 절대 경로가 아니면 ValueError다(글에는 변수의 이름만).

    @doc: knowledge/semantic/design/EngineApi.md#2171-실전-후보의-한눈-보기
    """
    base = catalog_sources(settings)
    if base is None or settings.journal_dir is None:
        return None
    given = {
        "settings": (RESEARCH_SETTINGS_ENV, settings.research_settings),
        "prediction_confirmations": (CONFIRMATION_DIR_ENV, settings.confirmation_dir),
        "portfolio_confirmations": (PORTFOLIO_CONFIRMATION_DIR_ENV, settings.portfolio_confirmation_dir),
    }
    for name, path in given.values():
        if path is not None and not path.is_absolute():
            raise ValueError(f"{name} must be an absolute path")
    return {
        "journal": base["journal"],
        "allocations": base["allocations"],
        "targets": base["targets"],
        "policy_tests": str(settings.journal_dir.parent / "policy_tests"),
        "locked_tests": base["holdout"],
        "allocation_trial": base["allocation_trial"],
    } | {key: None if path is None else str(path) for key, (_, path) in given.items()}


class ModelRoutes:
    """모델 관리 경로를 앱에 단다. 자식 프로세스는 한 번에 둘까지, timeout초가 넘으면 끝낸다. worker는 테스트가 바꾸는 명령이다.

    @doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
    """

    def __init__(
        self, settings: ApiSettings, *, timeout: float = 60.0, worker: Sequence[str] | None = None
    ) -> None:
        self._settings = settings
        self._timeout = timeout
        # 자식 프로세스의 명령. 요청의 JSON이 마지막 인자로 붙는다.
        self._worker = tuple(worker or (sys.executable, "-m", "roboframework.api.models_worker"))
        self._slots: asyncio.Semaphore | None = None
        self._running: set[asyncio.subprocess.Process] = set()
        self._closing = False

    def stop(self) -> None:
        """도는 자식을 모두 바로 끝내고 새 자식을 띄우지 않는다. 신호 처리기에서 불러도 된다.

        @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
        """
        self._closing = True
        for process in list(self._running):
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()

    def attach(self, app: FastAPI) -> None:
        """2.17의 네 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
        """

        @app.get("/v1/models/attempts")
        async def attempts(request: Request, kind: str = "prediction") -> Any:
            return await self._answer({"view": "list", "kind": kind}, request)

        @app.get("/v1/models/attempts/{kind}/{number}")
        async def attempt(request: Request, kind: str, number: str) -> Any:
            if kind == "portfolio":
                if not _HEX64.fullmatch(number):
                    return _refusal(_Refused(400, "bad_request", "the portfolio id must be 64 lowercase hex digits"))
                return await self._answer({"view": "show", "kind": kind, "number": number}, request)
            if not _NUMBER.fullmatch(number):
                return _refusal(_Refused(400, "bad_request", "the attempt number must be a positive integer"))
            return await self._answer({"view": "show", "kind": kind, "number": int(number)}, request)

        @app.get("/v1/models/current")
        async def current(request: Request) -> Any:
            return await self._answer({"view": "current", "kind": "prediction"}, request)

        @app.get("/v1/models/candidates")
        async def candidates(request: Request) -> Any:
            return await self._answer({"view": "candidates", "kind": "prediction"}, request)

    async def _answer(self, request: dict[str, Any], http: Request) -> Any:
        try:
            if request["kind"] not in _KINDS:
                raise _Refused(400, "bad_request", "kind must be prediction, portfolio or allocation")
            try:
                find = candidate_sources if request["view"] == "candidates" else catalog_sources
                sources = find(self._settings)
            except ValueError as error:
                raise _Refused(503, "not_configured", str(error)) from None
            if sources is None:
                raise _Refused(503, "not_configured", "ROBOFRAMEWORK_JOURNAL_DIR is not set")
            # 운용 폴더를 정하지 않았으면 기본 폴더가 없어도 오류가 아니다(빈 목록).
            optional = self._settings.allocation_dir is None
            payload = {**request, "sources": sources, "allocations_optional": optional}
            if request["view"] == "candidates" and self._settings.has_live_settings:
                folder = self._settings.live_ledger_dir
                if folder is None:
                    payload["live_ledger_problem"] = "not_given"
                elif not folder.is_absolute() or not await asyncio.to_thread(folder.is_dir):
                    payload["live_ledger_problem"] = "unreadable"
                else:
                    payload["sources"] = {**sources, "live_ledger": str(folder)}
            answer = await self._run(payload, http)
        except _Refused as refused:
            return _refusal(refused)
        if answer.get("ok") is True:
            return JSONResponse(content=answer.get("result"))
        status, code = _ERRORS.get(str(answer.get("error")), (500, "models_failed"))
        return _refusal(_Refused(status, code, str(answer.get("message", ""))))

    async def _gone(self, http: Request) -> bool:
        return self._closing or await http.is_disconnected()

    async def _acquire(self, http: Request) -> None:
        if self._slots is None:
            self._slots = asyncio.Semaphore(_PARALLEL)
        waiting = asyncio.ensure_future(self._slots.acquire())
        while True:
            done, _ = await asyncio.wait({waiting}, timeout=_POLL)
            if done:
                return
            if await self._gone(http):
                waiting.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await waiting
                if waiting.done() and not waiting.cancelled():
                    self._slots.release()
                raise self._ended()

    def _ended(self) -> _Refused:
        if self._closing:
            return _Refused(503, "shutting_down", "the engine API is shutting down")
        return _Refused(503, "cancelled", "the caller went away")

    async def _run(self, request: dict[str, Any], http: Request) -> dict[str, Any]:
        await self._acquire(http)
        assert self._slots is not None
        try:
            if self._closing:
                raise self._ended()
            process = await asyncio.create_subprocess_exec(
                *self._worker, json.dumps(request),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_OUTPUT_LIMIT,
                env=_child_environment(),
            )
            self._running.add(process)
            try:
                out = await self._talk(process, http)
            finally:
                self._running.discard(process)
        finally:
            self._slots.release()
        try:
            answer = json.loads(out.decode("utf-8").strip().splitlines()[-1])
        except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
            if self._closing:
                raise self._ended() from None
            _LOG.warning("models worker ended without an answer: exit %s", process.returncode)
            raise _Refused(500, "models_failed", f"the reader ended with exit code {process.returncode}") from None
        if not isinstance(answer, dict):
            raise _Refused(500, "models_failed", "the reader answered in a wrong shape")
        return answer

    async def _talk(self, process: asyncio.subprocess.Process, http: Request) -> bytes:
        talking = asyncio.ensure_future(process.communicate())
        deadline = asyncio.get_running_loop().time() + self._timeout
        try:
            while True:
                done, _ = await asyncio.wait({talking}, timeout=_POLL)
                if done:
                    return talking.result()[0]
                late = asyncio.get_running_loop().time() >= deadline
                if late or await self._gone(http):
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    with contextlib.suppress(Exception):
                        await talking
                    if late:
                        raise _Refused(
                            504, "models_timeout", f"reading the attempts took more than {self._timeout:g} seconds"
                        )
                    raise self._ended()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            raise


def _child_environment() -> dict[str, str]:
    """자식에게 넘길 환경 변수. 키·토큰 따위는 넘기지 않는다."""
    return {name: os.environ[name] for name in _CHILD_ENV if name in os.environ}


def _refusal(refused: _Refused) -> JSONResponse:
    return JSONResponse(
        status_code=refused.status, content={"error": {"code": refused.code, "message": refused.message}}
    )
