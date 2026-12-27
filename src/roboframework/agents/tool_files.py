"""코드 툴의 폴더(`tools/<툴 ID>/`)를 읽고, 검사 기록을 쓰고, 기록에서 지금 상태를 계산한다.

@doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
"""

import datetime as dt
import enum
import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import (
    create_json,
    parse_json,
    read_bytes,
    read_json,
    write_bytes,
    write_json,
)
from roboframework.agents.paths import AgentPaths, check_folders, keep_control

# 식 툴(convert의 TOOL_FORMAT)과 같은 이름이다. 그 모듈은 LLM까지 가져오므로 여기 따로 적는다.
CODE_TOOL_FORMAT = "roboframework.agent-tool"
_RECORD_FORMAT = "roboframework.agent-tool-check"
_RECHECK_FORMAT = "roboframework.agent-tool-recheck"
_FEATURE_KINDS = ("stock", "sequence", "universe")
_MAX_EXAMPLES = 3
_MAX_WINDOW = 1_000
# 물을 종목은 많으면 400개이고, 종목 수와 길이의 곱은 60,000까지다(19.7).
_MAX_LENGTH = 150
_MAX_PARAMS = 16
_MAX_TEXT = 200
_MAX_FILE_BYTES = 1024 * 1024
_TOOL_ID = re.compile(r"[0-9a-f]{64}")
_EXAMPLE_KEYS = {"params", "window", "length", "external_inputs", "indexes"}


class ToolStatus(enum.StrEnum):
    """기록에서 계산한 코드 툴의 상태. REGISTERED만 쓸 수 있다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    NEEDS_CHECK = "needs_check"
    REGISTERED = "registered"
    REJECTED = "rejected"
    UNSTABLE = "unstable"
    BROKEN = "broken"


class CheckResult(enum.StrEnum):
    """검사 한 번의 결과.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    PASSED = "passed"
    REJECTED = "rejected"
    OVER_TIME = "over_time"


@dataclass(frozen=True)
class ToolExample:
    """설정값 한 벌과, 그 설정값일 때 부품이 쓴다고 밝힌 것. length는 흐름일 때만 있다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    params: Mapping[str, bool | int | float | str]
    window: int
    length: int | None
    external_inputs: tuple[str, ...]
    indexes: tuple[str, ...]


@dataclass(frozen=True)
class CodeTool:
    """읽어서 검사한 코드 툴. part는 부품 파일의 바이트이고 그 SHA-256이 tool_id다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    tool_id: str
    feature_kind: str
    examples: tuple[ToolExample, ...]
    part: bytes
    tool_sha256: str


@dataclass(frozen=True)
class ListedTool:
    """`tool.json`만 읽은 코드 툴. repaired는 고치기를 이미 썼는지이고, 적혀 있지 않으면 쓴 것으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """

    tool_id: str
    created_at: str
    card_ids: tuple[str, ...]
    repair_of: str | None
    repaired: bool
    record: Mapping[str, Any]


def load_code_tool(paths: AgentPaths, tool_id: str) -> CodeTool:
    """코드 툴 하나를 읽는다. 없거나, 부품의 해시가 폴더 이름과 다르거나, 칸이 틀리면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    folder = _tool_folder(paths, tool_id)
    raw = _read_required(folder / "tool.json")
    part = _read_required(folder / "part.py")
    if hashlib.sha256(part).hexdigest() != tool_id:
        raise AgentFileError("part.py is not the file the tool was made of")
    record = parse_json(raw, "tool.json")
    if not isinstance(record, dict) or type(record.get("format_version")) is not int:
        raise AgentFileError("tool.json is not a code tool")
    for name, expected in (
        ("format", CODE_TOOL_FORMAT),
        ("format_version", 1),
        ("kind", "code"),
        ("tool_id", tool_id),
    ):
        if record.get(name) != expected:
            raise AgentFileError(f"tool.json has a wrong {name}")
    kind = record.get("feature_kind")
    if kind not in _FEATURE_KINDS:
        raise AgentFileError("tool.json has a wrong feature_kind")
    examples = read_examples(record.get("examples"), kind)
    return CodeTool(tool_id, kind, examples, part, hashlib.sha256(raw).hexdigest())


def read_examples(listed: object, kind: str) -> tuple[ToolExample, ...]:
    """`tool.json`의 `examples`를 검사해 읽는다. 모양이 틀리거나 같은 설정값이 두 번이면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    if not isinstance(listed, list) or not 1 <= len(listed) <= _MAX_EXAMPLES:
        raise AgentFileError(f"tool.json must have 1 to {_MAX_EXAMPLES} examples")
    examples = tuple(_read_example(item, kind) for item in listed)
    if len({json.dumps(dict(e.params), sort_keys=True) for e in examples}) != len(examples):
        raise AgentFileError("tool.json has the same example twice")
    return examples


def list_code_tools(paths: AgentPaths) -> list[ListedTool]:
    """코드 툴을 만든 차례로 읽는다. `tool.json`을 읽을 수 없는 것과 다른 종류의 툴은 건너뛴다. 부품은 보지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    try:
        names = os.listdir(paths.tools_dir)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            record = read_json(paths.tools_dir / name / "tool.json", _MAX_FILE_BYTES)
        except AgentFileError:
            continue
        if not isinstance(record, dict) or (record.get("format"), record.get("kind"), record.get("tool_id")) != (
                CODE_TOOL_FORMAT, "code", name):
            continue
        cards = record.get("card_ids")
        repair_of = record.get("repair_of")
        found.append(ListedTool(
            name, str(record.get("created_at", "")),
            tuple(card for card in cards if isinstance(card, str)) if isinstance(cards, list) else (),
            repair_of if isinstance(repair_of, str) else None,
            record.get("repaired") is not False, record))
    return sorted(found, key=lambda tool: (tool.created_at, tool.tool_id))


def count_unreadable_tools(paths: AgentPaths) -> int:
    """부품과 `tool.json`이 다 있는데 `tool.json`을 코드 툴로 읽을 수 없는 툴의 수. 어느 카드의 것인지는 알 수 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    listed = {tool.tool_id for tool in list_code_tools(paths)}
    return sum(folder.parent.name not in listed and os.path.lexists(folder.parent / "tool.json")
               for folder in paths.tools_dir.glob("*/part.py"))


def write_code_tool(paths: AgentPaths, record: Mapping[str, Any], part: bytes) -> str:
    """새 코드 툴을 쓰고 그 ID를 준다. record는 `format`, `format_version`, `tool_id`, `kind`를 뺀 `tool.json`의 칸이다.

    `part.py`를 먼저, `tool.json`을 맨 나중에 쓴다. `tool.json`이 있어야 툴이므로 사이에 죽으면 없는 툴이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
    """
    tool_id = hashlib.sha256(part).hexdigest()
    folder = _tool_folder(paths, tool_id)
    write_bytes(folder / "part.py", part)
    create_json(folder / "tool.json", {
        **record, "format": CODE_TOOL_FORMAT, "format_version": 1, "tool_id": tool_id, "kind": "code"})
    return tool_id


def read_records(paths: AgentPaths, tool_id: str) -> tuple[dict[str, Any], ...]:
    """툴의 검사 기록을 번호순으로 읽는다. 번호가 비거나 읽을 수 없는 기록이 있으면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    folder = _tool_folder(paths, tool_id) / "checks"
    if folder.is_symlink():
        raise AgentFileError("checks must not be a symbolic link")
    try:
        names = sorted(name for name in os.listdir(folder) if not name.startswith("."))
    except FileNotFoundError:
        return ()
    except OSError as error:
        raise AgentFileError(f"checks cannot be read: {type(error).__name__}") from None
    if names != [_record_name(number) for number in range(1, len(names) + 1)]:
        raise AgentFileError("the check records are not numbered one by one")
    records = []
    for name in names:
        record = read_json(folder / name, _MAX_FILE_BYTES)
        if not _is_record(record):
            raise AgentFileError(f"checks/{name} is not a check record")
        records.append(record)
    return tuple(records)


def write_record(
    paths: AgentPaths, tool_id: str, content: Mapping[str, Any], *, seen: int | None = None
) -> int | None:
    """검사 기록 하나를 다음 번호로 쓴다. 있는 기록은 건드리지 않는다. 그 번호를 돌려준다.

    seen을 주면 기록이 그 수만큼일 때만 쓴다. 그 사이 다른 기록이 생겼으면 쓰지 않고 None이다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    record = {"format": _RECORD_FORMAT, "format_version": 1, "tool_id": tool_id, **content}
    if not _is_record(record):
        raise ValueError("a check record needs a kind and one of its results")
    number = (len(read_records(paths, tool_id)) if seen is None else seen) + 1
    folder = _tool_folder(paths, tool_id) / "checks"
    while not create_json(folder / _record_name(number), record):
        if seen is not None:
            return None
        number += 1
    return number


def tool_status(paths: AgentPaths, tool_id: str, check_version: str) -> ToolStatus:
    """기록에서 계산한 지금 상태. 떨어진 것은 판이 바뀌어도 그대로이고, 합격은 지금 판의 것만 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    try:
        records = read_records(paths, tool_id)
        if any(record["kind"] == "column" for record in records):
            return ToolStatus.UNSTABLE
        tool = load_code_tool(paths, tool_id)
    except AgentFileError:
        return ToolStatus.BROKEN
    if not records:
        return ToolStatus.NEEDS_CHECK
    last = records[-1]
    if last["tool_sha256"] != tool.tool_sha256:
        return ToolStatus.BROKEN
    if last["result"] == CheckResult.REJECTED:
        return ToolStatus.REJECTED
    if last["result"] == CheckResult.PASSED and last["check_version"] == check_version:
        return ToolStatus.REGISTERED
    return ToolStatus.NEEDS_CHECK


def request_recheck(paths: AgentPaths, tool_id: str, *, at: dt.datetime) -> dict[str, Any]:
    """떨어진 툴을 다음 계산 창에서 한 번 다시 검사해 달라고 적는다. 사람의 명령줄만 부른다.

    그런 툴이 없으면 LookupError, `rejected`가 아니면 AgentRefused다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    check_folders(paths)
    if not (_tool_folder(paths, tool_id) / "tool.json").exists():
        raise LookupError(f"no tool {tool_id}")
    # 떨어진 상태는 판과 상관이 없어 지금 판을 알 필요가 없다.
    status = tool_status(paths, tool_id, "")
    if status is not ToolStatus.REJECTED:
        raise AgentRefused("only a rejected tool can be checked again")
    keep_control(paths)
    content = {
        "format": _RECHECK_FORMAT,
        "format_version": 1,
        "tool_id": tool_id,
        "records": len(read_records(paths, tool_id)),
        "requested_at": at.isoformat(),
    }
    write_json(paths.recheck_dir / f"{tool_id}.json", content)
    return content


def recheck_requested(paths: AgentPaths, tool_id: str, records: Sequence[Mapping[str, Any]]) -> bool:
    """사람이 다시 검사해 달라고 한 뒤 아직 판정이 없으면 참. records는 그 툴의 기록이다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    try:
        content = read_json(paths.recheck_dir / f"{tool_id}.json", _MAX_FILE_BYTES)
    except AgentFileError:
        return False
    if not isinstance(content, dict) or content.get("format") != _RECHECK_FORMAT:
        return False
    count = content.get("records")
    if content.get("tool_id") != tool_id or type(count) is not int or not 1 <= count <= len(records):
        return False
    return all(record["result"] == CheckResult.OVER_TIME for record in records[count:])


def _tool_folder(paths: AgentPaths, tool_id: str) -> Path:
    if not _TOOL_ID.fullmatch(tool_id):
        raise AgentFileError("a tool ID must be a SHA-256 hex digest")
    folder = paths.tools_dir / tool_id
    if paths.tools_dir.is_symlink() or folder.is_symlink():
        raise AgentFileError("the tool folder must not be a symbolic link")
    return folder


def _read_required(path: Path) -> bytes:
    raw = read_bytes(path, _MAX_FILE_BYTES)
    if raw is None:
        raise AgentFileError(f"{path.name} is missing")
    return raw


def _read_example(item: object, kind: str) -> ToolExample:
    if not isinstance(item, dict) or set(item) != _EXAMPLE_KEYS:
        raise AgentFileError(f"an example must have exactly {sorted(_EXAMPLE_KEYS)}")
    params = item["params"]
    if (
        not isinstance(params, dict)
        or len(params) > _MAX_PARAMS
        or not all(_is_text(name) and _is_parameter(value) for name, value in params.items())
    ):
        raise AgentFileError("the params of an example are wrong")
    if not _is_count(item["window"], _MAX_WINDOW):
        raise AgentFileError(f"a window must be 1 to {_MAX_WINDOW}")
    length = item["length"]
    if not (_is_count(length, _MAX_LENGTH) if kind == "sequence" else length is None):
        raise AgentFileError(f"a length must be 1 to {_MAX_LENGTH} for a sequence and null otherwise")
    for name in ("external_inputs", "indexes"):
        names = item[name]
        if (
            not isinstance(names, list)
            or not all(_is_text(value) for value in names)
            or names != sorted(set(names))
        ):
            raise AgentFileError(f"{name} must be a sorted list of names without repeats")
    return ToolExample(
        params, item["window"], length, tuple(item["external_inputs"]), tuple(item["indexes"])
    )


def _is_count(value: object, maximum: int) -> bool:
    return type(value) is int and 1 <= value <= maximum


def _is_text(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= _MAX_TEXT and _is_sendable(value)


def _is_sendable(value: str) -> bool:
    # 짝이 없는 서로게이트는 줄로 보낼 수 없다.
    return value.encode("utf-8", "replace").decode() == value


def _is_parameter(value: object) -> bool:
    if isinstance(value, str):
        return len(value) <= _MAX_TEXT and _is_sendable(value)
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, bool) or type(value) is int and abs(value) < 2**63


def _record_name(number: int) -> str:
    return f"{number:06d}.json"


def _is_record(record: object) -> bool:
    if not isinstance(record, dict) or record.get("format") != _RECORD_FORMAT:
        return False
    if not isinstance(record.get("result"), str):
        return False
    if record.get("kind") == "column":
        return record.get("result") == "unstable"
    return (
        record.get("kind") == "check"
        and record.get("result") in set(CheckResult)
        and isinstance(record.get("check_version"), str)
        and isinstance(record.get("tool_sha256"), str)
    )
