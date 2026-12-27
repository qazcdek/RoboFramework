"""코드 툴의 지금 상태를 보인다(명령줄의 `status`와 `cards show`). 아무것도 바꾸지 않고 컨테이너를 띄우지 않는다.

상자 안에서 나온 글(`untrusted_stderr`)은 보이지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#1982-코드-카드의-변환
"""

import datetime as dt
from typing import Any

from roboframework.agents.backlog import code_waiting_cards
from roboframework.agents.cards import CardStore
from roboframework.agents.convert_code import count_waiting, current_tools, read_check_version, stuck_cards
from roboframework.agents.errors import AgentFileError
from roboframework.agents.paths import AgentPaths
from roboframework.agents.tool_files import (
    ToolStatus,
    count_unreadable_tools,
    list_code_tools,
    read_records,
    tool_status,
)


def tools_status(paths: AgentPaths, now: dt.datetime) -> dict[str, Any]:
    """`status`의 `tools`: 검사 판을 알 수 있었는지, 상태마다의 수, 밤의 검사를 기다리는 새 툴의 수, 쓸 수 없게 된 툴의 ID,
    읽을 수 없는 툴의 수, 그래서 `taken`에 남은 카드, 코드를 기다리는 카드 가운데 가장 오래된 것이 기다린 날 수(없으면 None).

    @doc: knowledge/semantic/design/EngineAgents.md#1982-코드-카드의-변환
    """
    tools = list_code_tools(paths)
    version = read_check_version() if tools else None
    scan = CardStore(paths).scan()
    waiting = code_waiting_cards(scan)
    statuses = {tool.tool_id: tool_status(paths, tool.tool_id, version or "") for tool in tools}
    return {
        "version_known": version is not None,
        "counts": {str(status): list(statuses.values()).count(status) for status in ToolStatus},
        "waiting_check": count_waiting(paths, scan, lambda _, tool_id: statuses[tool_id]),
        "unusable": sorted(name for name, status in statuses.items()
                           if status in (ToolStatus.UNSTABLE, ToolStatus.BROKEN)),
        "unreadable": count_unreadable_tools(paths),
        "stuck_cards": list(stuck_cards(paths, scan, lambda _, tool_id: statuses[tool_id])),
        "oldest_waiting_days": (now - min(card.since for card in waiting)).days if waiting else None,
    }


def card_tools(paths: AgentPaths, card_id: str) -> list[dict[str, Any]]:
    """그 카드의 코드 툴: 상태, 마지막 검사의 결과와 까닭의 이름, 고친 앞 툴, 지금 툴인지. 만든 차례다.

    @doc: knowledge/semantic/design/EngineAgents.md#1982-코드-카드의-변환
    """
    listed = list_code_tools(paths)
    current = current_tools(listed).get(card_id)
    tools = [tool for tool in listed if card_id in tool.card_ids]
    version = read_check_version() if tools else None
    rows = []
    for tool in tools:
        try:
            records = read_records(paths, tool.tool_id)
        except AgentFileError:
            records = ()
        last = records[-1] if records else {}
        rows.append({
            "tool_id": tool.tool_id, "name": tool.record.get("name"), "created_at": tool.created_at,
            "status": str(tool_status(paths, tool.tool_id, version or "")), "version_known": version is not None,
            "is_current": current is not None and tool.tool_id == current.tool_id,
            "repair_of": tool.repair_of, "repaired": tool.repaired, "checks": len(records),
            "last_result": last.get("result"), "last_reason": last.get("reason")})
    return rows
