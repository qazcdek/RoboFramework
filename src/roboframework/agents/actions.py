"""손대기(5단계, 8.2): 사람의 결정과 `STOP`. 쓰는 것은 결정 파일(`decisions/<카드 ID>.json`과 그 이력
`decisions/<카드 ID>.log.jsonl`)과 `STOP`뿐이고 카드의 상태는 바꾸지 않는다(결정이 상태보다 먼저다, 13.4).

@doc: knowledge/semantic/design/EngineAgents.md#154-손대기
"""

import datetime as dt
import re
from typing import Any

from roboframework.agents.cards import CardStore, Choice, Decision
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, file_lock, read_lines
from roboframework.agents.journal import DECISION_LOG_SUFFIX
from roboframework.agents.paths import AgentPaths, check_folders

# 결정을 낸 길(이력에 남김).
# @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
DECIDED_BY = ("cli", "api", "telegram")
_CARD_ID = re.compile(r"c-[0-9a-f]{16}")


# 결정 이력을 읽는 크기 한도(일지와 같음).
# @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
DECISION_LOG_MAX_BYTES = 4 * 1024 * 1024


def decide(paths: AgentPaths, card_id: str, choice: str, *, at: dt.datetime, by: str, note: str = "") -> dict[str, Any]:
    """카드에 사람의 결정을 쓴다(뒤의 결정이 앞의 것을 바꾼다). 없는 카드면 LookupError, 틀린 값이면 ValueError,
    폴더가 심볼릭 링크면 AgentRefused다. `locks/cards.lock`을 쥔 채 이력에 한 줄을 먼저 더하고 결정 파일을 쓴다.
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
    paths.decisions_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = CardStore(paths)
    with file_lock(paths.lock_file("cards")):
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


def stop(paths: AgentPaths) -> dict[str, Any]:
    """`STOP`을 만든다(있으면 그대로). 모든 에이전트가 다음 할 일과 다음 제안 앞에서 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    _check_root(paths)
    paths.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths.stop_file.touch(mode=0o600, exist_ok=True)
    return {"stopped": True}


def resume(paths: AgentPaths) -> dict[str, Any]:
    """`STOP`을 지운다(없으면 그대로).

    @doc: knowledge/semantic/design/EngineAgents.md#154-손대기
    """
    _check_root(paths)
    paths.stop_file.unlink(missing_ok=True)
    return {"stopped": False}


def _check_root(paths: AgentPaths) -> None:
    if paths.root.is_symlink():
        raise AgentRefused("the agents folder must not be a symbolic link")
    if paths.stop_file.is_symlink():
        raise AgentRefused("STOP must not be a symbolic link")
