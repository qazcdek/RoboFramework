"""모델 관리 자료를 읽는 자식 프로세스. 엔진 API가 띄우고, 실험 쪽 catalog의 JSON을 표준 출력에 한 줄로 낸다.

@doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_VIEWS = ("list", "show", "current", "candidates")
_KINDS = ("prediction", "portfolio", "allocation")


def run_worker(request: dict[str, Any]) -> dict[str, Any]:
    """요청 하나를 catalog로 읽어 {"ok": true, "result"} 또는 {"ok": false, "error", "message"}를 돌려준다.

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
    """
    view, kind, number = request.get("view"), request.get("kind", "prediction"), request.get("number")
    if view not in _VIEWS or kind not in _KINDS:
        return {"ok": False, "error": "bad_request", "message": "unknown view or kind"}
    # 무거운 실험 패키지는 이 자식 프로세스에서만 올린다.
    from roboframework.experiments.catalog import (
        CatalogSources,
        current_models,
        list_attempts,
        show_attempt,
        show_portfolio,
    )

    try:
        if view == "candidates":
            from roboframework.experiments.candidates import CandidateSources, show_candidates

            # 읽지 못한 쪽은 오류가 아니라 결과의 unreadable에 있다. 명령 catalog candidates와 같다.
            result = show_candidates(CandidateSources(**request["sources"]), now=datetime.now(UTC))
            if problem := request.get("live_ledger_problem"):
                result["unreadable"].append({"name": "live", "why": problem, "count": None})
            return {"ok": True, "result": result}
        sources = CatalogSources(**request["sources"])
        if kind == "portfolio":
            if view == "list":
                return {"ok": True, "result": list_attempts(sources, kind="portfolio")}
            if view == "current":
                return {"ok": True, "result": current_models(sources)}
            if not isinstance(number, str):
                return {"ok": False, "error": "bad_request", "message": "the portfolio id must be 64 hex digits"}
            try:
                return {"ok": True, "result": show_portfolio(sources, number)}
            except ValueError as error:
                message = str(error)
                code = "not_found" if message.startswith("no portfolio") else "bad_request"
                return {"ok": False, "error": code, "message": message}
        place = sources.journal if kind == "prediction" else sources.allocations
        folder = Path(place) if place is not None else None
        if kind == "allocation" and request.get("allocations_optional") is True and folder is not None and not folder.exists():
            # 정하지 않은 기본 운용 폴더가 없으면 운용 시도가 없는 것이다.
            if view == "show":
                return {"ok": False, "error": "not_found", "message": f"no {kind} attempt with the number {number}"}
            return {"ok": True, "result": list_attempts(sources, kind=kind)}
        if folder is None or not folder.is_dir():
            # 없는 기록 폴더를 빈 목록으로 보이면 설정이 틀린 것을 감춘다.
            return {"ok": False, "error": "unreadable", "message": f"the {kind} attempts folder is not a folder"}
        if view == "list":
            return {"ok": True, "result": list_attempts(sources, kind=kind)}
        if view == "current":
            return {"ok": True, "result": current_models(sources)}
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            return {"ok": False, "error": "bad_request", "message": "the attempt number must be a positive integer"}
        if not _has_attempt(folder, number):
            return {"ok": False, "error": "not_found", "message": f"no {kind} attempt with the number {number}"}
        # 있는 시도의 내용이 틀려 난 ValueError는 아래에서 unreadable이 된다.
        return {"ok": True, "result": show_attempt(sources, number, kind=kind)}
    except OSError as error:
        return {"ok": False, "error": "unreadable", "message": f"{type(error).__name__}: {error.strerror or ''}"}
    except (ValueError, KeyError, TypeError) as error:
        return {"ok": False, "error": "unreadable", "message": type(error).__name__}


def _has_attempt(folder: Path, number: int) -> bool:
    # 시도 기록의 번호 폴더 규칙(이름이 숫자인 폴더)과 같다.
    return any(path.is_dir() and path.name.isdecimal() and int(path.name) == number for path in folder.iterdir())


def main(argv: list[str] | None = None) -> int:
    """argv[0]의 JSON 요청을 읽어 결과를 표준 출력에 한 줄로 낸다. 늘 0으로 끝난다(결과가 오류를 담는다).

    @doc: knowledge/semantic/design/EngineApi.md#217-모델-관리읽기만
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
