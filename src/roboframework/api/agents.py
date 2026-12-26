"""엔진 API의 에이전트 경로(2.26): 카드의 목록과 일지, 상태를 읽고, 사람의 결정과 `STOP`을 쓴다.

일은 자식 프로세스([agents_worker])가 하고 API는 모델 관리 경로와 같은 방법으로 비동기로 기다린다. 쓰는 것은 결정
파일과 `STOP`뿐이다.

@doc: knowledge/semantic/design/EngineApi.md#226-에이전트
@doc: knowledge/semantic/design/EngineApi.md#227-에이전트-오류
"""

import json
import os
import re
import sys
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from roboframework.api.models import ModelRoutes, _refusal, _Refused
from roboframework.api.settings import ApiSettings

_CARD_ID = re.compile(r"c-[0-9a-f]{16}")
_CHOICES = ("approve", "hold", "reject")
_NOTE_LIMIT = 400
_BODY_LIMIT = 4096
_ERRORS = {
    "bad_request": (400, "bad_request"),
    "not_found": (404, "card_not_found"),
    "refused": (500, "agents_refused"),
    "unreadable": (500, "agents_unreadable"),
}
_RENAMED = {"models_timeout": "agents_timeout", "models_failed": "agents_failed"}


class AgentRoutes(ModelRoutes):
    """에이전트 경로를 앱에 단다. 자식 프로세스의 띄우기, 둘까지 함께, 시간 한도, 끊긴 요청과 꺼질 때의 처리는
    모델 관리 경로(ModelRoutes)와 같다. worker는 테스트가 바꾸는 명령이다.

    @doc: knowledge/semantic/design/EngineApi.md#226-에이전트
    """

    def __init__(self, settings: ApiSettings, *, timeout: float = 30.0, worker: Sequence[str] | None = None) -> None:
        super().__init__(settings, timeout=timeout,
                         worker=worker or (sys.executable, "-m", "roboframework.api.agents_worker"))

    def attach(self, app: FastAPI) -> None:
        """2.26의 일곱 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#226-에이전트
        """

        @app.get("/v1/agents/status")
        async def status(request: Request) -> Any:
            # 비용 기록의 자리만 넘긴다(자식의 환경에는 키·폴더 변수를 넘기지 않는다). 없으면 쓴 원화가 오류로 보인다.
            # S64 표시의 폴더와 폴더 변수들(`ROBOFRAMEWORK_*_DIR`, `TMPDIR`)도 요청에 담는다(학습이 닫힌 까닭을
            # 보이려고, EngineAgents.md 18.12). 어느 것이 자식이 쓸 수 있는 폴더인지는 자식이 가린다.
            folders = {name: value for name, value in sorted(os.environ.items())
                       if value and (name == "TMPDIR" or (name.startswith("ROBOFRAMEWORK_") and name.endswith("_DIR")))}
            return await self._agents({"view": "status", "llm_dir": os.environ.get("ROBOFRAMEWORK_LLM_DIR", ""),
                                       "gate_dir": os.environ.get("ROBOFRAMEWORK_TRADE_GATE_DIR", ""),
                                       "child_dirs": folders}, request)

        @app.get("/v1/agents/scoreboard")
        async def scoreboard(request: Request) -> Any:
            return await self._agents({"view": "scoreboard"}, request)

        @app.get("/v1/agents/cards")
        async def cards(request: Request) -> Any:
            query = {"view": "cards", "status": request.query_params.get("status"),
                     "since": request.query_params.get("since")}
            return await self._agents(query, request)

        @app.get("/v1/agents/cards/{card_id}")
        async def card(request: Request, card_id: str) -> Any:
            if not _CARD_ID.fullmatch(card_id):
                return _refusal(_Refused(400, "bad_request", "card_id must be c- and 16 hex digits"))
            return await self._agents({"view": "card", "card_id": card_id}, request)

        @app.post("/v1/agents/cards/{card_id}/decision")
        async def decision(request: Request, card_id: str) -> Any:
            if not _CARD_ID.fullmatch(card_id):
                return _refusal(_Refused(400, "bad_request", "card_id must be c- and 16 hex digits"))
            try:
                choice, note = _decision_body(await request.body())
            except _Refused as refused:
                return _refusal(refused)
            return await self._agents({"view": "decide", "card_id": card_id, "choice": choice, "note": note},
                                      request)

        @app.post("/v1/agents/stop")
        async def stop(request: Request) -> Any:
            return await self._agents({"view": "stop"}, request)

        @app.post("/v1/agents/resume")
        async def resume(request: Request) -> Any:
            return await self._agents({"view": "resume"}, request)

    async def _agents(self, request: dict[str, Any], http: Request) -> Any:
        root = self._settings.agents_dir
        if root is None:
            return _refusal(_Refused(503, "not_configured", "ROBOFRAMEWORK_AGENTS_DIR is not set"))
        try:
            answer = await self._run({**request, "root": str(root),
                                      "check_env": dict(self._settings.agents_check)}, http)
        except _Refused as refused:
            if refused.code in _RENAMED:
                refused = _Refused(refused.status, _RENAMED[refused.code],
                                   refused.message.replace("reading the attempts", "the agents request"))
            return _refusal(refused)
        if answer.get("ok") is True:
            return JSONResponse(content=answer.get("result"))
        status, code = _ERRORS.get(str(answer.get("error")), (500, "agents_failed"))
        return _refusal(_Refused(status, code, str(answer.get("message", ""))))


def _decision_body(body: bytes) -> tuple[str, str]:
    if len(body) > _BODY_LIMIT:
        raise _Refused(400, "bad_request", "body is too long")
    try:
        content = json.loads(body) if body.strip() else None
    except (ValueError, RecursionError):
        raise _Refused(400, "bad_request", "body must be JSON") from None
    if not isinstance(content, dict) or set(content) - {"choice", "note"}:
        raise _Refused(400, "bad_request", 'body must be {"choice": "approve|hold|reject", "note": "<text>"}')
    choice, note = content.get("choice"), content.get("note", "")
    if choice not in _CHOICES:
        raise _Refused(400, "bad_request", "choice must be approve, hold or reject")
    if not isinstance(note, str) or len(note) > _NOTE_LIMIT:
        raise _Refused(400, "bad_request", f"note must be text of at most {_NOTE_LIMIT} characters")
    return choice, note
