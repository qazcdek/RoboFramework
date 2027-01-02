"""회차 결과 파일과 종료 코드.

@doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
"""

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.runner import RunResult, RunStatus

EXIT_OK = 0
EXIT_STOPPED = 1
EXIT_USAGE = 2
EXIT_REJECTED = 3
EXIT_AUTO_OFF = 4
_RESULT_VERSION = 1


def exit_code_for(result: RunResult) -> int:
    """회차 결과의 종료 코드: 성공 0, 멈춤 1, 거부 3, 자동 투자 꺼짐 4.

    @doc: knowledge/semantic/design/EngineTrading.md#95-종료-코드
    """
    if result.stopped is not None:
        return EXIT_STOPPED
    if result.status is RunStatus.ALREADY_RAN:
        return EXIT_OK
    if result.status is RunStatus.AUTO_OFF:
        return EXIT_AUTO_OFF
    if result.status is not RunStatus.DONE:
        return EXIT_STOPPED
    if any(not decision.approved for decision in result.decisions):
        return EXIT_REJECTED
    return EXIT_OK


_JOURNAL_LINE = re.compile(r"journal line ([0-9]+)(?= |$)")
_DAILY_RUN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-daily")
_NEXT = "컴퓨터의 터미널에서 `python -m roboframework.trading status`를 보고"


def failure_note(result: RunResult) -> str | None:
    """사람이 손대야 풀리는 두 끝의 까닭과 다음에 칠 명령. 텔레그램으로 가므로 경로와 계좌번호가 없다. 그 밖의 끝은 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    if result.status is RunStatus.INTERRUPTED:
        runs = result.message.removeprefix("unfinished runs: ").split(", ")
        names = ", ".join(run for run in runs if _DAILY_RUN.fullmatch(run)) or "앞의 회차"
        return (
            f"앞의 회차({names})가 도중에 멈춰 끝나지 않았어요. 그때 주문이 나갔을 수 있으니 증권사 앱에서 주문과 체결을 확인하세요. "
            f"그다음 {_NEXT} `adopt`로 계좌를 다시 받아들이세요."
        )
    if result.status is RunStatus.JOURNAL_ERROR:
        line = _JOURNAL_LINE.match(result.message)
        where = f"{line[1]}번째 줄이 깨졌어요" if line else "읽을 수 없거나 마지막 줄이 끊겼어요"
        return f"주문 기록의 {where}. 고치거나 지우지 말고 먼저 사본을 남기세요. 그다음 {_NEXT} 까닭을 확인하세요."
    return None


def result_record(
    result: RunResult, *, at: datetime, exit_code: int, account: AccountMode | None = None
) -> dict[str, Any]:
    """다른 구성 요소가 읽는 회차 결과 JSON을 만든다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    record: dict[str, Any] = {
        "version": _RESULT_VERSION,
        "at": require_aware(at, "at").isoformat(),
        "run_id": result.run_id,
        "status": result.status.value,
        "exit_code": exit_code,
        "dry_run": result.dry_run,
        "message": result.message,
        "issues": [
            {
                "kind": issue.kind.value,
                "symbol": None if issue.instrument is None else issue.instrument.symbol,
                "detail": issue.detail,
            }
            for issue in result.issues
        ],
        "decisions": [
            {
                "client_order_id": d.request.client_order_id,
                "symbol": d.request.instrument.symbol,
                "side": d.request.side.value,
                "quantity": str(d.request.quantity),
                "approved": d.approved,
                "reasons": [r.reason.value for r in d.rejections],
                "details": [r.detail for r in d.rejections],
                # 나눌 수 없는 매도에만 붙인다. 없으면 지금까지의 모양 그대로다.
                **({"unsplittable": True} if d.request.client_order_id in result.unsplittable else {}),
            }
            for d in result.decisions
        ],
        "orders": [
            {
                "order_id": o.order_id,
                "client_order_id": o.request.client_order_id,
                "symbol": o.request.instrument.symbol,
                "side": o.request.side.value,
                "quantity": str(o.request.quantity),
                "status": o.status.value,
            }
            for o in result.orders
        ],
    }
    if account is not None:
        # 계좌의 이름을 정한 회차에만 붙인다. 없으면 지금까지의 모양 그대로다.
        record["account"] = account.value
    if result.stopped is not None:
        # 실전이 스스로 잠근 회차에만 붙인다.
        record["stopped"] = result.stopped
    if (unpaid := getattr(result, "unpaid", 0)) > 0:
        record["unpaid"] = str(unpaid)
    if account is AccountMode.LIVE and (note := failure_note(result)) is not None:
        record["explain"] = note
    if result.adjusted is not None:
        # 조정 파일로 돈 회차에만 붙인다. 없으면 지금까지의 모양 그대로다.
        record["adjust"] = {
            "file_sha256": result.adjusted.file_sha256,
            "changes": [
                {"symbol": c.symbol, "before": str(c.before), "after": str(c.after)}
                for c in result.adjusted.changes
            ],
        }
    return record


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".result-")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_result(paths: AccountPaths, record: dict[str, Any]) -> None:
    """회차 결과를 results/<회차 ID>.json과 last_result.json에 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    text = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    run_id = record.get("run_id")
    if run_id is not None:
        _write_private(paths.results_dir / f"{run_id}.json", text)
    _write_private(paths.last_result_file, text)
