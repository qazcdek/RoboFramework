"""손대기(5단계, 8.2): 사람의 결정과 `STOP`. 쓰는 것은 사람에게 남은 제안을 닫는 표시(close_left), 결정 파일(`control/decisions/<카드 ID>.json`과 그 이력
`control/decisions/<카드 ID>.log.jsonl`)과 `STOP`뿐이고 카드의 상태는 바꾸지 않는다(결정이 상태보다 먼저다, 13.4).

@doc: knowledge/semantic/design/EngineAgents.md#154-손대기
"""

import datetime as dt
import os
import re
from typing import Any

from roboframework.agents.cards import CardStore, Choice, Decision, card_lock
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, file_lock, read_json, read_lines
from roboframework.agents.journal import DECISION_LOG_SUFFIX
from roboframework.agents.paths import AgentPaths, check_folders, keep_control, make_stopped_control
from roboframework.agents.proposals import (
    MarkState,
    ProposalQueue,
    left_proposals,
    proposal_from_record,
    week_of,
)

# 결정을 낸 길(이력에 남김).
# @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
DECIDED_BY = ("cli", "api", "telegram")
_CARD_ID = re.compile(r"c-[0-9a-f]{16}")


# 결정 이력을 읽는 크기 한도(일지와 같음).
# @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
DECISION_LOG_MAX_BYTES = 4 * 1024 * 1024


def decide(paths: AgentPaths, card_id: str, choice: str, *, at: dt.datetime, by: str, note: str = "") -> dict[str, Any]:
    """카드에 사람의 결정을 쓴다(뒤의 결정이 앞의 것을 바꾼다). 없는 카드면 LookupError, 틀린 값이면 ValueError,
    폴더가 심볼릭 링크면 AgentRefused다. `control/cards.lock`을 쥔 채 이력에 한 줄을 먼저 더하고 결정 파일을 쓴다.
    카드 파일은 읽기만 한다(깨졌어도 결정은 쓴다, 거절과 보류는 언제든 듣는다).

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    if not isinstance(card_id, str) or not _CARD_ID.fullmatch(card_id):
        raise ValueError("card_id must be c- and 16 hex digits")
    if by not in DECIDED_BY:
        raise ValueError(f"by must be one of {DECIDED_BY}")
    decision = Decision(card_id, Choice(choice), at, note)
    check_folders(paths)
    if not (paths.cards_dir / f"{card_id}.json").exists():
        raise LookupError(f"no card {card_id}")
    keep_control(paths)
    paths.decisions_dir.mkdir(mode=0o700, exist_ok=True)
    store = CardStore(paths)
    with card_lock(paths):
        _mark_unapplied(paths, store, card_id)
        # 이력을 먼저 쓴다. 그 사이에 죽으면 이력의 마지막 줄이 결정 파일과 달라 일지가 "들지 않음"으로 보인다
        # (결정 파일만 바뀌고 이력이 빠지는 일은 없다).
        append_line(paths.decisions_dir / f"{card_id}{DECISION_LOG_SUFFIX}",
                    {"at": at.isoformat(), "choice": str(decision.choice), "note": note, "by": by})
        store.write_decision(decision)
    return {"card_id": card_id, "choice": str(decision.choice), "at": at.isoformat(), "note": note, "by": by}


def _mark_unapplied(paths: AgentPaths, store: CardStore, card_id: str) -> None:
    # 이력의 마지막 줄이 지금의 결정 파일과 다르면(앞 decide가 이력만 쓰고 죽음) 그 줄이 들지 않았다는 표시 줄을
    # 덧붙인다. 그러지 않으면 다음 결정 뒤에는 그 줄이 마지막이 아니어서 들었던 결정처럼 보인다.
    log = paths.decisions_dir / f"{card_id}{DECISION_LOG_SUFFIX}"
    try:
        lines = read_lines(log, DECISION_LOG_MAX_BYTES)
    except AgentFileError:
        return
    if not lines or lines[-1].get("unapplied") is True:
        return
    try:
        current = store.decision(card_id)
    except AgentFileError:
        current = None
    last = lines[-1]
    if current is not None and (last.get("at"), last.get("choice")) == (current.at.isoformat(), str(current.choice)):
        return
    append_line(log, {"unapplied": True, "at": last.get("at"), "choice": last.get("choice")})


def close_left(paths: AgentPaths, agent: str, number: int, *, at: dt.datetime) -> dict[str, Any]:
    """사람을 기다리는 제안(left_proposals) 하나를 닫는다. 끊긴 것은 `failed`(`closed_by_person: <앞의 까닭>`)로 하고 한
    주의 셈에 남긴다. 앞날로 튄 표시는 끝난 것이면 상태를 두고 시각과 주만 at으로 고친다. 표시가 깨진 것도 돌았을 수
    있어 셈에 남긴다. 사람을 기다리지 않으면 LookupError, 실행기가 돌고 있으면 AgentRefused.

    @doc: knowledge/semantic/design/EngineAgents.md#155-명령줄
    """
    check_folders(paths)
    with file_lock(paths.lock_file("execute"), wait=False) as locked:
        if not locked:
            raise AgentRefused("the executor is running; close the proposal after it ends")
        row = next((row for row in left_proposals(paths, at) if (row["agent"], row["number"]) == (agent, number)), None)
        if row is None:
            raise LookupError(f"no proposal {agent}/{number} waits for a person")
        queue = ProposalQueue(paths)
        try:
            mark = queue.mark(agent, number) or {}
        except AgentFileError:
            mark = {}
        try:
            proposal = proposal_from_record(read_json(paths.proposals_dir(agent) / f"{number:06d}.json", 1024 * 1024))
            kind, alphas = str(proposal.kind), proposal.file.get("alphas")
        except (AgentFileError, ValueError):
            kind, alphas = None, None
        state = MarkState(mark["state"]) if mark else MarkState.STARTED
        ended = row["why"] == "broken_mark" and bool(mark) and state is not MarkState.STARTED
        reason = mark.get("reason") if ended else f"closed_by_person: {row['reason'] or row['why']}"[:200]
        week = mark.get("week") if row["why"] != "broken_mark" else None
        queue.write_mark(
            agent, number, state if ended else MarkState.FAILED, at=at, reason=reason, kind=mark.get("kind") or kind,
            new_keys=int(mark.get("new_keys", len(alphas) if isinstance(alphas, list) else 0)),
            sources=mark.get("sources"), attempts=int(mark.get("attempts", 0)), week=week or week_of(at),
            was_started=bool(mark.get("was_started")) if ended else row["why"] != "card" or bool(mark),
            result=mark.get("result"), pauses=mark.get("pauses"))
    return {"agent": agent, "number": number, "state": str(state if ended else MarkState.FAILED), "reason": reason}


def stop(paths: AgentPaths) -> dict[str, Any]:
    """`STOP`을 만든다(있으면 그대로). 모든 에이전트가 다음 할 일과 다음 제안 앞에서 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    _check_root(paths)
    if not os.path.lexists(paths.control_dir):
        make_stopped_control(paths)
    paths.stop_file.touch(mode=0o600, exist_ok=True)
    return {"stopped": True}


def resume(paths: AgentPaths) -> dict[str, Any]:
    """`STOP`을 지운다(없으면 그대로). 옛 자리의 것도 지우고, 없던 control 폴더는 만든다(stopped가 풀리게). 옛 자리의 것을
    지울 수 없거나(봇에는 읽기 전용) `STOP`이 폴더거나 control이 폴더가 아니면 아무것도 바꾸지 않고 AgentRefused다.

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    _check_root(paths)
    for path in (paths.stop_file, paths.old_stop_file):
        if path.is_dir():
            raise AgentRefused(f"{path.relative_to(paths.root)} is a folder, not a file; look inside, remove it by hand, "
                               "then resume again")
    if paths.control_dir.exists() and not paths.control_dir.is_dir():
        raise AgentRefused("control is not a folder; remove it by hand, then resume again")
    try:
        if os.path.lexists(paths.old_stop_file):  # 읽기 전용으로 붙인 곳에서는 없는 것을 지워도 EROFS다.
            paths.old_stop_file.unlink(missing_ok=True)
    except OSError as error:
        raise AgentRefused(f"the old STOP at the top of the agents folder cannot be removed here "
                           f"({type(error).__name__})") from None
    if paths.root.exists():
        paths.control_dir.mkdir(mode=0o700, exist_ok=True)
    paths.stop_file.unlink(missing_ok=True)
    return {"stopped": False}


def _check_root(paths: AgentPaths) -> None:
    if paths.root.is_symlink():
        raise AgentRefused("the agents folder must not be a symbolic link")
    if paths.control_dir.is_symlink():
        raise AgentRefused("the control folder must not be a symbolic link")
    if paths.stop_file.is_symlink() or paths.old_stop_file.is_symlink():
        raise AgentRefused("STOP must not be a symbolic link")
