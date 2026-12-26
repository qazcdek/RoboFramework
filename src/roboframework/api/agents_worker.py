"""에이전트의 카드와 상태를 읽고 결정·`STOP`을 쓰는 자식 프로세스. 엔진 API가 띄우고 결과를 표준 출력에 한 줄로 낸다.

API 프로세스는 `roboframework.agents`(LLM 연결과 격리를 함께 올림)를 올리지 않는다. 이 자식만 올린다.

@doc: knowledge/semantic/design/EngineApi.md#226-에이전트
"""

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

_VIEWS = ("cards", "card", "status", "scoreboard", "decide", "stop", "resume")


def run_worker(request: dict[str, Any]) -> dict[str, Any]:
    """요청 하나: `{"view", "root", "check_env", ...}`. `{"ok": true, "result"}` 또는 `{"ok": false, "error", "message"}`.
    error는 `bad_request`, `not_found`, `refused`(폴더가 보호할 자리와 겹침이나 심볼릭 링크), `unreadable`이다.

    @doc: knowledge/semantic/design/EngineApi.md#226-에이전트
    """
    view = request.get("view")
    if view not in _VIEWS or not isinstance(request.get("root"), str):
        return {"ok": False, "error": "bad_request", "message": "unknown view"}
    from roboframework.agents import actions, journal
    from roboframework.agents.errors import AgentFileError, AgentRefused
    from roboframework.agents.paths import AgentPaths, check_agents_root
    from roboframework.agents.settings import load_settings

    now = dt.datetime.now(dt.UTC)
    try:
        paths = AgentPaths(check_agents_root(Path(request["root"]), dict(request.get("check_env") or {})))
        if view == "cards":
            since = request.get("since")
            moment = None if since is None else _aware(since)
            return {"ok": True, "result": journal.list_cards(paths, status=request.get("status"), since=moment)}
        if view == "card":
            found = journal.card_journal(paths, str(request.get("card_id")))
            if found is None:
                return {"ok": False, "error": "not_found", "message": "no such card"}
            return {"ok": True, "result": found}
        if view == "status":
            llm_dir = request.get("llm_dir")
            spent = journal.agent_spent(now, {"ROBOFRAMEWORK_LLM_DIR": llm_dir} if isinstance(llm_dir, str) else {})
            from roboframework.agents.trade_round import child_dirs

            gate = request.get("gate_dir")
            gate_dir = Path(gate) if isinstance(gate, str) and gate.strip() and Path(gate).is_absolute() else None
            others = child_dirs({key: value for key, value in dict(request.get("child_dirs") or {}).items()
                                 if isinstance(key, str) and isinstance(value, str)})
            return {"ok": True, "result": journal.agent_status(paths, load_settings(paths.settings_file), now=now,
                                                               spent=spent, gate_dir=gate_dir, others=others)}
        if view == "scoreboard":
            from roboframework.agents.scoreboard_view import scoreboard_view

            return {"ok": True, "result": scoreboard_view(paths, load_settings(paths.settings_file), now=now)}
        if view == "decide":
            note = request.get("note", "")
            if not isinstance(note, str):
                raise ValueError("note must be text")
            return {"ok": True, "result": actions.decide(paths, str(request.get("card_id")), str(request.get("choice")),
                                                         at=now, by="api", note=note)}
        return {"ok": True, "result": actions.stop(paths) if view == "stop" else actions.resume(paths)}
    except LookupError as error:
        return {"ok": False, "error": "not_found", "message": str(error)[:200]}
    except AgentRefused as error:
        return {"ok": False, "error": "refused", "message": str(error)[:200]}
    except AgentFileError as error:
        return {"ok": False, "error": "unreadable", "message": str(error)[:200]}
    except (ValueError, TypeError) as error:
        return {"ok": False, "error": "bad_request", "message": str(error)[:200]}
    except OSError as error:
        return {"ok": False, "error": "unreadable", "message": f"{type(error).__name__}: {error.strerror or ''}"}


def _aware(text: object) -> dt.datetime:
    if not isinstance(text, str):
        raise ValueError("since must be a time")
    moment = dt.datetime.fromisoformat(text)
    if moment.utcoffset() is None:
        raise ValueError("since must have a time zone")
    return moment


def main(argv: list[str] | None = None) -> int:
    """argv[0]의 JSON 요청을 읽어 결과를 표준 출력에 한 줄로 낸다. 늘 0으로 끝난다(결과가 오류를 담는다).

    @doc: knowledge/semantic/design/EngineApi.md#226-에이전트
    """
    args = sys.argv[1:] if argv is None else argv
    try:
        request = json.loads(args[0])
    except (IndexError, json.JSONDecodeError):
        answer: dict[str, Any] = {"ok": False, "error": "bad_request", "message": "the request must be JSON"}
    else:
        answer = run_worker(request) if isinstance(request, dict) else {
            "ok": False, "error": "bad_request", "message": "the request must be a JSON object"}
    sys.stdout.write(json.dumps(answer, ensure_ascii=False, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
