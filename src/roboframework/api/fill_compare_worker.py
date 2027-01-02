"""체결 견줌을 읽는 자식 프로세스(2.28). 엔진 API가 띄우고, 하루나 한 달의 견줌 문서를 표준 출력에 한 줄로 낸다.

주문 기록과 저장된 원주가 일봉, 종목 마스터만 읽는다. 아무것도 쓰지 않고 증권사와 계좌 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
"""

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

_VIEWS = ("day", "month")


def run_worker(request: dict[str, Any]) -> dict[str, Any]:
    """요청 `{"view": "day"|"month", "date"|"month", "today", "trading_dir", "data_dir"}` 하나를 읽어
    `{"ok": true, "result"}`나 `{"ok": false, "error", "message"}`를 돌려준다. 하루에 날이 없으면 회차가 있는 가장 늦은
    날(없으면 today)이다. 오류는 `bad_request`(틀린 날짜, 날짜 셈의 끝에 걸린 날), `journal_unreadable`(주문 기록이 깨짐, 줄의 모양이 틀림),
    `bars_unreadable`(저장된 일봉을 읽지 못함)이다.

    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
    """
    from roboframework.api.reading import BrokenData, read_journal
    from roboframework.services.order_preview import read_names
    from roboframework.storage.daily_bars import DailyBarError
    from roboframework.storage.files import StorageError
    from roboframework.trading.compare import (
        CompareDateError,
        comparison_document,
        run_days,
    )

    view = request.get("view")
    if view not in _VIEWS:
        return {"ok": False, "error": "bad_request", "message": "unknown view"}
    try:
        today = date.fromisoformat(str(request["today"]))
        trading, data = Path(str(request["trading_dir"])), Path(str(request["data_dir"]))
        day = None if request.get("date") is None else date.fromisoformat(str(request["date"]))
        month = None if request.get("month") is None else str(request["month"])
        first = date.fromisoformat(f"{month}-01") if month is not None else None
    except (KeyError, ValueError):
        return {"ok": False, "error": "bad_request", "message": "date must be YYYY-MM-DD and month YYYY-MM"}
    try:
        records = read_journal(trading)
    except BrokenData as error:
        return {"ok": False, "error": "journal_unreadable", "message": str(error)}
    try:
        names = read_names(data, today)
        if view == "day":
            if day is None:
                days = run_days(records)
                day = days[-1] if days else today
            return {"ok": True, "result": comparison_document(records, data, day=day, names=names)}
        assert first is not None
        return {"ok": True, "result": comparison_document(records, data, month=(first.year, first.month),
                                                          names=names)}
    except CompareDateError as error:
        return {"ok": False, "error": "bad_request", "message": str(error)}
    except (DailyBarError, StorageError) as error:
        return {"ok": False, "error": "bars_unreadable", "message": f"{type(error).__name__}: stored daily bars "
                                                                     "cannot be read"}
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        return {"ok": False, "error": "journal_unreadable",
                "message": f"journal line has an unexpected shape: {type(error).__name__}"}


def main(argv: list[str] | None = None) -> int:
    """argv[0]의 JSON 요청을 읽어 결과를 표준 출력에 한 줄로 낸다. 늘 0으로 끝난다(결과가 오류를 담는다).

    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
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
