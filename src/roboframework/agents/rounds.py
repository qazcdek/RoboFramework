"""믿는 회차(model_round, trade_round)가 함께 쓰는 것: 자식이 끝난 뒤 답을 받았는지 실행 기록으로 보고, 받지 못했으면
까닭을 정한다. 회차가 거절로 끝날 때의 까닭도 남긴다. 까닭은 `runs/<이름>/skipped.jsonl`에 적고 주간 요약이 센다.

@doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
"""

import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import append_line, read_json, read_lines
from roboframework.agents.paths import AgentPaths, keep_control
from roboframework.agents.runner import EndReason

_MAX_BYTES = 4 * 1024 * 1024
_SKIPPED_FILE = "skipped.jsonl"


def run_folders(paths: AgentPaths, agent: str) -> frozenset[Path]:
    """그 에이전트의 실행 기록 폴더들. 자식을 부르기 앞에 보아 두고 child_problem에 넘긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    return frozenset(path for path in paths.runs_dir(agent).glob("??????") if path.name.isdigit())


def child_problem(paths: AgentPaths, agent: str, before: frozenset[Path], exit_code: int) -> str | None:
    """끝난 자식이 답을 받지 못했거나 답 뒤에 실패한 까닭. 종료 코드가 0이 아니면 `child_failed: exit <코드>`, `STOP`이면 `stopped`, 새 실행
    기록에 받은 답이 없으면 `no_answer: <까닭>`(`not_started`, 한도, 실행이 끝난 까닭, `failed`), 답은 받았지만 그 뒤에
    실패했으면 `failed_after_answer: <까닭>`이다. 탈 없이 끝났거나 물을 것이 없던 회차(밀림, 남은 몫 없음, 이번 주에 이미
    답을 받음)면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    if exit_code != 0:
        return f"child_failed: exit {exit_code}"
    new = sorted(run_folders(paths, agent) - before)
    if not new:
        return "stopped" if paths.stopped() else "no_answer: not_started"
    name = "no_answer"
    try:
        if any(line.get("outcome") == "ok" for folder in new for line in read_lines(folder / "calls.jsonl", _MAX_BYTES)):
            name = "failed_after_answer"
        result = read_json(new[-1] / "result.json", _MAX_BYTES)
    except (AgentFileError, OSError):
        return f"{name}: unreadable"
    if not isinstance(result, dict):
        return f"{name}: unreadable"
    reason, counts = result.get("reason"), result.get("counts") or {}
    if reason == EndReason.STOPPED:
        return "stopped"
    if reason == EndReason.BACKLOG or (reason == EndReason.IDLE and not counts.get("failed")):
        return None
    return f"{name}: {result.get('limit') or ('failed' if reason == EndReason.IDLE else reason)}"


def round_exit_code(result: Mapping[str, Any]) -> int:
    """회차 명령의 종료 코드: 자식을 불렀으면 자식의 것, 잠금 파일을 만들지 못했으면 2, 그 밖의 쉼은 0.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    return 2 if str(result.get("skipped", "")).startswith("lock_failed") else int(result.get("exit_code", 0))


def note_refusal(paths: AgentPaths | None, agent: str, now: dt.datetime, error: Exception) -> None:
    """켜진 회차가 거절로 끝난 까닭(`refused: <예외 이름>`)을 남긴다. 적지 못해도 예외를 내지 않는다(거절은 그대로 알린다).
    새 폴더에 `runs/`만 생겨 멈춤으로 굳지 않게 control 폴더를 먼저 만든다(keep_control).

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    if paths is None:
        return
    try:
        keep_control(paths)
        append_line(paths.runs_dir(agent) / _SKIPPED_FILE,
                    {"at": now.isoformat(), "reason": f"refused: {type(error).__name__}"})
    except (AgentFileError, OSError):
        pass
