"""밤의 코드 툴(19.8.1): 무엇을 언제 검사하고 어느 열을 만들지 정해 자식 하나씩으로 부른다.

제안 실행기가 계산 창 안에서만 만든다. 컨테이너는 자식(tool_check, tool_column)이 띄우고, 이 코드는 시세를 열지도
부품을 읽어 부르지도 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
"""

import datetime as dt
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from roboframework.agents.cards import CardStatus, CardStore, Choice
from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import append_line, read_json, read_lines, trim_unfinished_line
from roboframework.agents.paths import AgentPaths
from roboframework.agents.proposals import Proposal, ProposalRefused
from roboframework.agents.schedule import ESTIMATE_SECONDS
from roboframework.agents.tool_check import EXIT_UNAVAILABLE
from roboframework.agents.tool_code import ToolVersions, cpu_name, make_versions, read_runner_code
from roboframework.agents.tool_column import BROKEN_COLUMN, column_header
from roboframework.agents.tool_files import (
    CODE_TOOL_FORMAT,
    CheckResult,
    ToolStatus,
    load_code_tool,
    read_records,
    recheck_requested,
    tool_status,
)
from roboframework.isolation import SandboxUnavailable, image_id

# 제안에서 아직 열을 만들지 않은 코드 툴의 자리를 나타내는 통계량의 이름. 등록된 부품이 아니다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
TOOL_PART = "code_tool"
# 열 파일의 폴더. 기록 폴더(`ROBOFRAMEWORK_JOURNAL_DIR`) 옆에 둔다. 실험 명령의 처음 값과 같다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
TOOL_COLUMNS_FOLDER = "tool_columns"
# 새 툴의 검사에 먼저 쓰는 시간.
# @doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
NEW_TOOLS_TIME = dt.timedelta(minutes=30)
# 같은 열이 COLUMN_FAILURES_KEPT 안의 이만큼의 창에서 실패하면 그 열을 쓰는 제안을 모두 닫는다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
COLUMN_FAILURES_TO_CLOSE = 3
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
COLUMN_FAILURES_KEPT = dt.timedelta(days=30)
# 열마다의 실패를 적는 파일(`runs/execute/` 안). 까닭이 null인 줄은 그 열을 만들었다는 것이다.
# @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
COLUMN_FAILURES_FILE = "column_failures.jsonl"
# 툴 검사를 시작하기 앞에 창과 함께 적는 파일(`runs/execute/` 안).
# @doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
TOOL_CHECKS_FILE = "tool_checks.jsonl"
_MAX_LINES_BYTES = 32 * 1024 * 1024
# 자식이 시작을 거절한 종료 코드(`STOP`, 금지한 변수, 다른 검사가 도는 중).
_EXIT_REFUSED = 2
# 우리가 한도로 끝낸 까닭. 답이 없어도 열의 실패로 센다.
_LIMITS = ("overrun", "memory")
# 이미 푼 통계량의 이름(열 파일을 읽는 부품).
_COLUMN_PARTS = ("tool_column", "tool_path")
# 검사에는 끝날 어림 앞에 컨테이너를 거두는 시간이 더 든다.
_CHECK_GRACE = dt.timedelta(minutes=5)
_KST = dt.timezone(dt.timedelta(hours=9))
_MAX_TOOL_BYTES = 1024 * 1024
_NOT_REGISTERED = "tool_not_registered"


class _Child(Protocol):
    @property
    def returncode(self) -> int | None: ...
    @property
    def killed(self) -> str | None: ...
    @property
    def output(self) -> str: ...


type _Runner = Callable[[Sequence[str], Mapping[str, str], Sequence[int], dt.datetime], _Child]


class ToolColumnFailed(RuntimeError):
    """제안이 쓰는 열을 만들지 못했다. 그 제안의 다시 할 수 있는 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """


@dataclass(frozen=True)
class _Tool:
    tool_id: str
    created_at: str
    card_ids: tuple[str, ...]
    repair_of: str | None


def find_tool_parts(value: object) -> list[Mapping[str, Any]]:
    """제안의 파일 어디에든 든, 코드 툴을 쓰는 통계량. 나오는 차례이고 같은 것은 한 번만 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#198-툴의-파일과-상태
    """
    found: list[Mapping[str, Any]] = []
    if _is_tool_part(value):
        assert isinstance(value, Mapping)
        return [value]
    items = value.values() if isinstance(value, Mapping) else value if isinstance(value, list | tuple) else ()
    for item in items:
        found.extend(part for part in find_tool_parts(item) if part not in found)
    return found


def replace_tool_parts(value: Any, replace: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> Any:
    """코드 툴을 쓰는 통계량만 바꾼 사본.

    @doc: knowledge/semantic/design/EngineAgents.md#197-합격한-부품으로-실제-계산하기
    """
    if _is_tool_part(value):
        return replace(value)
    if isinstance(value, Mapping):
        return {name: replace_tool_parts(item, replace) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [replace_tool_parts(item, replace) for item in value]
    return value


@dataclass
class ToolNight:
    """제안 실행기 한 번 동안의 코드 툴 일. can_run은 종류를 받아 지금 시작해도 되는지(`STOP`, 숙제, 창, 끝날 어림)를 본다.

    window는 계산 창이 열린 때다. 한 창에 실행기가 여러 번 돌아도 툴의 검사와 실패한 열은 한 번만 한다.
    is_recorded는 그 제안의 시도가 이미 기록에 있는지 본다. 한 일은 report에 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1981-새-툴의-저녁과-밤
    """

    paths: AgentPaths
    data_dir: Path
    settings_file: Path
    columns_dir: Path
    env: Mapping[str, str]
    keep_fds: Sequence[int]
    runner: _Runner
    now: Callable[[], dt.datetime]
    deadline: Callable[[], dt.datetime]
    can_run: Callable[[str], bool]
    is_recorded: Callable[[Proposal], bool]
    window: dt.datetime
    read_versions: Callable[[], ToolVersions] = lambda: make_versions(read_runner_code(), image_id(), cpu_name())
    report: dict[str, Any] = field(default_factory=dict)
    # 제안에 실패를 돌려준 수. 자식을 부르지 않았어도 다음 제안으로 가게 한다.
    failures: int = 0
    _versions: ToolVersions | None = None
    _tried: set[str] = field(default_factory=set)
    _can_check: bool | None = None
    _columns: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    _failed: dict[str, str] = field(default_factory=dict)
    _ready: dict[int, Any] = field(default_factory=dict)

    def check_new(self) -> None:
        """집은 카드의 지금 툴 가운데 검사를 기다리는 것을 오래된 차례로 검사한다. NEW_TOOLS_TIME을 쓰면 멈춘다."""
        began = self.now()
        for tool in self._waiting("new"):
            if self.now() - began >= NEW_TOOLS_TIME or not self._check(tool.tool_id):
                return

    def check_rest(self) -> None:
        """check_new에서 남은 것, 사람이 다시 검사해 달라고 한 툴, 판이 바뀐 옛 합격 툴의 차례로 검사한다."""
        for group in ("new", "asked", "old"):
            for tool in self._waiting(group):
                if not self._check(tool.tool_id):
                    return

    def prepare(self, proposal: Proposal) -> str | None:
        """제안이 쓰는 툴을 검사하고 열을 만든다. 돌려도 되면 None, 이번에 넘어갈 것이면 까닭이다.

        툴을 쓸 수 없으면 ProposalRefused를 낸다. 열을 만들지 못했으면 None이고, file_for가 그 실패를 낸다.
        """
        parts = find_tool_parts(proposal.file)
        if not parts or self.is_recorded(proposal):
            return None
        universe = self._universe(proposal)
        places = [self._locate(part) for part in parts]
        for tool_id, _ in places:
            reason = self._register(tool_id)
            if reason is not None:
                return reason
        made: list[Mapping[str, Any]] = []
        for tool_id, number in places:
            column = self._column(tool_id, number, universe)
            if isinstance(column, str):
                return column
            if isinstance(column, ToolColumnFailed):
                self._ready[id(proposal)] = column
                return None
            made.append(column)
        if not self.can_run(str(proposal.kind)):
            return "window_end"
        self._ready[id(proposal)] = replace_tool_parts(
            dict(proposal.file), lambda part: made[parts.index(part)]
        )
        return None

    def file_for(self, proposal: Proposal) -> Mapping[str, Any]:
        """자식에게 넘길 파일. 코드 툴의 자리를 만든 열로 바꾼 것이다. 열을 만들지 못했으면 ToolColumnFailed."""
        if not find_tool_parts(proposal.file):
            return proposal.file
        ready = self._ready.pop(id(proposal), None)
        if isinstance(ready, dict):
            return ready
        self.failures += 1
        raise ready or ToolColumnFailed("the columns are not ready")

    def _universe(self, proposal: Proposal) -> str | None:
        found = proposal.file.get("universe")
        return json.dumps(found, sort_keys=True) if isinstance(found, Mapping) else None

    def _locate(self, part: Mapping[str, Any]) -> tuple[str, int]:
        """통계량이 가리키는 툴과 설정값의 차례."""
        params = part.get("params")
        refused = ProposalRefused(_NOT_REGISTERED, recorded=False)
        if not isinstance(params, Mapping) or not isinstance(params.get("tool"), str):
            raise refused
        tool_id = params["tool"]
        try:
            examples = load_code_tool(self.paths, tool_id).examples
        except AgentFileError:
            raise refused from None
        if part["name"] == TOOL_PART:
            number = params.get("example")
            if set(params) != {"tool", "example"} or type(number) is not int or not 0 <= number < len(examples):
                raise refused
            return tool_id, number
        header = column_header(self.columns_dir, str(params.get("sha256"))) if _is_hash(params.get("sha256")) else None
        for number, example in enumerate(examples):
            if header is not None and header.get("tool") == tool_id and _text(header.get("params")) == _text(
                    dict(example.params)):
                return tool_id, number
        raise refused

    def _register(self, tool_id: str) -> str | None:
        """툴을 쓸 수 있게 한다. 넘어갈 까닭이나 None. 쓸 수 없는 툴이면 ProposalRefused."""
        status = self._status(tool_id)
        if status is ToolStatus.NEEDS_CHECK:
            if not self._check(tool_id):
                return "sandbox_unavailable" if self._is_unavailable() else "window_end"
            status = self._status(tool_id)
        if status is None:
            return "sandbox_unavailable"
        if status is ToolStatus.NEEDS_CHECK:
            return "tool_needs_check"
        if status is not ToolStatus.REGISTERED:
            raise ProposalRefused(_NOT_REGISTERED, recorded=False)
        return None

    def _column(self, tool_id: str, number: int, universe: str | None) -> Mapping[str, Any] | str | ToolColumnFailed:
        """열을 읽는 통계량이나, 이번에 넘어갈 까닭이나, 처음 난 실패."""
        today = self.now().astimezone(_KST).date()
        key = f"{today.year}Q{(today.month - 1) // 3 + 1}:{tool_id}:{number}:{universe}"
        if key in self._columns:
            return self._columns[key]
        column = {"tool": tool_id, "example": number, "universe": universe, "calculation": self._compute_version()}
        if self._failed.get(key) == BROKEN_COLUMN:
            return BROKEN_COLUMN
        failures = self._failures(column)
        if failures is None:
            return "tool_failed_tonight"
        if len({line["window"] for line in failures if line["counted"]}) >= COLUMN_FAILURES_TO_CLOSE:
            raise ProposalRefused("column_failed", recorded=False)
        if key in self._failed or any(line["window"] == self._window for line in failures):
            return "tool_failed_tonight"
        if not self._is_writable(COLUMN_FAILURES_FILE):
            return "tool_failed_tonight"
        if self._is_unavailable():
            return "sandbox_unavailable"
        if not self.can_run("column"):
            return "window_end"
        child, answer = self._run(
            [sys.executable, "-m", "roboframework.agents.tool_column", tool_id, str(number),
             *(() if universe is None else ("--universe", universe)), "--data-dir", str(self.data_dir), "--settings", str(self.settings_file),
             "--tool-columns-dir", str(self.columns_dir)],
            dt.timedelta(seconds=ESTIMATE_SECONDS["column"]))
        status = str(answer.get("status", "failed"))
        reason = answer.get("reason") if status != "failed" or answer else _death(child)
        self.report.setdefault("columns", []).append({
            "tool": tool_id, "example": number, "status": status, "reason": reason, "start": answer.get("start")})
        if child.returncode == EXIT_UNAVAILABLE and child.killed is None:
            self._note_unavailable("the column command had no sandbox")
            return "sandbox_unavailable"
        if status in ("unstable", "not_registered"):
            raise ProposalRefused(_NOT_REGISTERED, recorded=False)
        part = answer.get("part")
        if status in ("made", "reused") and child.returncode == 0 and isinstance(part, Mapping):
            self._columns[key] = part
            if failures:
                self._note(COLUMN_FAILURES_FILE, {**column, "reason": None})
            return part
        if str(reason).partition(":")[0] == BROKEN_COLUMN:
            # 사람이 파일을 봐야 풀린다. 열이나 제안의 실패로 세지 않는다.
            self._failed[key] = BROKEN_COLUMN
            return BROKEN_COLUMN
        self._failed[key] = str(reason)
        if child.returncode == _EXIT_REFUSED and child.killed is None:
            return "tool_failed_tonight"
        is_counted = answer.get("status") == "failed" or child.killed in _LIMITS
        self._note(COLUMN_FAILURES_FILE, {**column, "reason": str(reason), "counted": is_counted})
        if not is_counted:
            # 시세를 열지 못했거나 우리 코드의 잘못이다. 열과 제안의 실패로 세지 않고 이 창만 넘어간다.
            return "tool_failed_tonight"
        if len({line["window"] for line in failures if line["counted"]} | {self._window}) >= COLUMN_FAILURES_TO_CLOSE:
            raise ProposalRefused("column_failed", recorded=False)
        return ToolColumnFailed(str(reason))

    def _compute_version(self) -> str | None:
        return None if self._versions is None else self._versions.compute

    @property
    def _window(self) -> str:
        return self.window.isoformat()

    def _note(self, name: str, row: Mapping[str, Any]) -> bool:
        """한 줄을 덧붙인다. 쓰지 못했으면 거짓이다."""
        path = self.paths.runs_dir("execute") / name
        try:
            trim_unfinished_line(path)
            append_line(path, {**row, "window": self._window, "at": self.now().isoformat()})
        except (AgentFileError, OSError):
            self._note_unreadable(name)
            return False
        return True

    def _is_writable(self, name: str) -> bool:
        path = self.paths.runs_dir("execute") / name
        # 아직 없으면 적을 때 만든다
        if os.access(next(place for place in (path, *path.parents) if place.exists()), os.W_OK):
            return True
        self._note_unreadable(name)
        return False

    def _note_unreadable(self, name: str) -> None:
        names = {*filter(None, str(self.report.get("unreadable", "")).split(", ")), name}
        self.report["unreadable"] = ", ".join(sorted(names))

    def _lines(self, name: str) -> Sequence[Mapping[str, Any]] | None:
        try:
            return read_lines(self.paths.runs_dir("execute") / name, _MAX_LINES_BYTES)
        except AgentFileError:
            self._note_unreadable(name)
            return None

    def _failures(self, column: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
        """그 열을 마지막으로 만든 뒤, COLUMN_FAILURES_KEPT 안에 만들지 못한 줄. 파일을 읽을 수 없으면 None."""
        lines = self._lines(COLUMN_FAILURES_FILE)
        if lines is None:
            return None
        found: list[Mapping[str, Any]] = []
        for line in lines:
            if any(line.get(name) != value for name, value in column.items()):
                continue
            if line.get("reason") is None:
                found = []
                continue
            try:
                is_kept = self.now() - dt.datetime.fromisoformat(line["at"]) <= COLUMN_FAILURES_KEPT
            except (KeyError, TypeError, ValueError):
                continue
            if is_kept and isinstance(line.get("window"), str) and isinstance(line.get("counted"), bool):
                found.append(line)
        return found

    def _was_checked(self, tool_id: str) -> bool:
        """이 실행이나 같은 창의 앞 실행에서 검사했는가. 적은 파일을 믿을 수 없으면 모두 한 것으로 보아 검사를 멈춘다."""
        if self._can_check is None:
            lines = self._lines(TOOL_CHECKS_FILE)
            self._can_check = lines is not None
            for line in lines or ():
                if line.get("window") == self._window:
                    (self._tried.discard if line.get("undone") else self._tried.add)(str(line.get("tool")))
        return not self._can_check or tool_id in self._tried

    def _check(self, tool_id: str) -> bool:
        """툴 하나를 검사한다. 이 창에 이미 했으면 넘어간다. 지금 검사를 시작할 수 없으면 거짓."""
        if self._was_checked(tool_id):
            return True
        if self._is_unavailable() or not self.can_run("tool_check"):
            return False
        # 먼저 적는다. 검사하다 실행기가 죽거나 끝난 뒤에 적지 못해도 이 창에 두 번 하지 않는다.
        if not self._note(TOOL_CHECKS_FILE, {"tool": tool_id}):
            self._can_check = False
            return True
        self._tried.add(tool_id)
        child, answer = self._run(
            [sys.executable, "-m", "roboframework.agents.tool_check", tool_id],
            dt.timedelta(seconds=ESTIMATE_SECONDS["tool_check"]) + _CHECK_GRACE)
        if child.returncode == EXIT_UNAVAILABLE and child.killed is None:
            self._note(TOOL_CHECKS_FILE, {"tool": tool_id, "undone": True})
            self._note_unavailable("the check command had no sandbox")
            return False
        if child.returncode == _EXIT_REFUSED and child.killed is None:
            self._note(TOOL_CHECKS_FILE, {"tool": tool_id, "undone": True})
        self.report.setdefault("checks", []).append({
            "tool": tool_id, "status": answer.get("status", "failed"),
            "reason": answer.get("reason") if answer else _death(child)})
        return True

    def _run(self, argv: Sequence[str], limit: dt.timedelta) -> tuple[_Child, Mapping[str, Any]]:
        child = self.runner(argv, self.env, self.keep_fds, min(self.now() + limit, self.deadline()))
        try:
            answer = json.loads(child.output)
        except (ValueError, RecursionError):
            answer = None
        return child, answer if isinstance(answer, dict) and child.killed is None else {}

    def _status(self, tool_id: str) -> ToolStatus | None:
        """지금 판으로 본 상태. 판을 알 수 없으면(상자를 쓸 수 없음) None."""
        if self._is_unavailable():
            return None
        if self._versions is None:
            try:
                self._versions = self.read_versions()
            except SandboxUnavailable as error:
                self._note_unavailable(str(error))
                return None
        return tool_status(self.paths, tool_id, self._versions.check)

    def _is_unavailable(self) -> bool:
        return "unavailable" in self.report

    def _note_unavailable(self, reason: str) -> None:
        self.report["unavailable"] = reason[:200]

    def _waiting(self, group: str) -> list[_Tool]:
        """검사할 툴. group은 집은 카드의 지금 툴(new), 사람이 부탁한 것(asked), 옛 합격(old) 가운데 하나다."""
        tools = _read_tools(self.paths)
        if not tools:
            return []
        scan = CardStore(self.paths).scan()
        taken = {card.card_id for card in scan.cards if card.status is CardStatus.TAKEN}
        closed = {name for name, decision in scan.decisions.items() if decision.choice in (Choice.HOLD, Choice.REJECT)}
        closed |= set(scan.broken_decisions)
        repaired = {tool.repair_of for tool in tools}
        found = []
        for tool in tools:
            if self._was_checked(tool.tool_id) or closed & set(tool.card_ids):
                continue
            status = self._status(tool.tool_id)
            if status is None:
                return []
            is_current = tool.tool_id not in repaired and bool(set(tool.card_ids[:1]) & taken)
            if self._group(tool.tool_id, status, is_current) == group:
                found.append(tool)
        return found

    def _group(self, tool_id: str, status: ToolStatus, is_current: bool) -> str | None:
        """그 툴을 검사할 차례. 검사하지 않을 것이면 None."""
        if status not in (ToolStatus.NEEDS_CHECK, ToolStatus.REJECTED):
            return None
        try:
            records = read_records(self.paths, tool_id)
        except AgentFileError:
            return None
        if recheck_requested(self.paths, tool_id, records):
            return "asked"
        if status is ToolStatus.REJECTED:
            return None
        if is_current:
            return "new"
        # 옛 합격을 다시 검사하다 시간이 넘은 것도 다음 밤에 잇는다.
        verdicts = [record["result"] for record in records if record["result"] != CheckResult.OVER_TIME]
        return "old" if verdicts[-1:] == [CheckResult.PASSED] else None


def _read_tools(paths: AgentPaths) -> list[_Tool]:
    """코드 툴을 만든 차례로 읽는다. 읽을 수 없는 것과 다른 종류의 툴은 건너뛴다."""
    try:
        names = os.listdir(paths.tools_dir)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            record = read_json(paths.tools_dir / name / "tool.json", _MAX_TOOL_BYTES)
        except AgentFileError:
            continue
        if not isinstance(record, dict) or (record.get("format"), record.get("kind"), record.get("tool_id")) != (
                CODE_TOOL_FORMAT, "code", name):
            continue
        cards = record.get("card_ids")
        repair_of = record.get("repair_of")
        found.append(_Tool(
            name, str(record.get("created_at", "")),
            tuple(card for card in cards if isinstance(card, str)) if isinstance(cards, list) else (),
            repair_of if isinstance(repair_of, str) else None))
    return sorted(found, key=lambda tool: (tool.created_at, tool.tool_id))


def _is_tool_part(value: object) -> bool:
    return isinstance(value, Mapping) and value.get("name") in (TOOL_PART, *_COLUMN_PARTS)


def _is_hash(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= set("0123456789abcdef")


def _death(child: _Child) -> str:
    return f"killed:{child.killed}" if child.killed else f"exit:{child.returncode}"


def _text(value: object) -> str:
    return json.dumps(value, sort_keys=True)
