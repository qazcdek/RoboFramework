"""코드 툴 하나를 격리 안에서 검사하는 명령: `python -m roboframework.agents.tool_check <툴 ID>`.

소스를 글로 먼저 보고, 지나면 컨테이너에 물어 밖에서 판정해 `checks/`에 기록 하나를 남긴다. 부품을 이 프로세스에서
가져오거나 부르지 않는다. 기계 탓의 실패는 기록하지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
"""

import argparse
import ast
import datetime as dt
import json
import os
import secrets
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from roboframework.agents.env import refuse_forbidden
from roboframework.agents.errors import AgentError, AgentFileError, AgentRefused
from roboframework.agents.files import file_lock
from roboframework.agents.paths import AgentPaths, agents_root, check_folders
from roboframework.agents.tool_code import (
    RUNNER_MODULE,
    ToolVersions,
    cpu_name,
    make_versions,
    read_runner_code,
    write_code,
)
from roboframework.agents.tool_files import (
    CheckResult,
    CodeTool,
    ToolExample,
    ToolStatus,
    load_code_tool,
    read_records,
    recheck_requested,
    tool_status,
    write_record,
)
from roboframework.agents.tool_judge import (
    PartRejected,
    Question,
    Seeds,
    Values,
    check_description,
    check_example,
    describe_question,
    read_values,
)
from roboframework.features.formula_text import BLOCKED_INPUTS, EXTERNAL_INPUTS
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS, fundamentals_blocked
from roboframework.isolation import (
    SandboxCrashed,
    SandboxLimits,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxSpec,
    SandboxTimeout,
    SandboxUnavailable,
    default_work_root,
    image_id,
    open_session,
    session_command,
)
from roboframework.models.part_checks import PartCheckError, check_part_source

# 컨테이너 하나의 한도.
# @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
CHECK_LIMITS = SandboxLimits(
    wall_seconds=300.0,
    answer_seconds=60.0,
    memory_mb=1024,
    cpus=1.0,
    pids=64,
    tmp_mb=64,
    output_mb=16,
    file_mb=16,
    stdout_kb=64,
)
# 툴 하나의 검사 전체의 한도(초).
# @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
TOTAL_SECONDS = 600.0
# 기계 탓이라 나중에 다시 할 것(sysexits의 EX_TEMPFAIL).
# @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
EXIT_UNAVAILABLE = 75
_EXIT_REFUSED = 2
_LOCK_NAME = "tool_check"
_FEATURES = "roboframework.features"
_PART_BASES = {"StockFeature", "SequenceFeature", "UniverseFeature"}
# 값이 실험이 고른 종목들에 달려 있어 미리 계산할 수 없는 종류. 묻고 견주는 코드는 다룰 수 있다.
_UNSUPPORTED_KINDS = {"universe"}
_OTHER_BASES = {"FittedFeature", "UniverseRule", "Target", "Architecture"}
# 기계가 바빠서일 수도 있어 새 컨테이너로 한 번 더 해 보는 실패.
_RETRIED = {SandboxTimeout: "timeout", SandboxMemoryExceeded: "memory", SandboxCrashed: "crashed"}
_SEED_BITS = 62


class Session(Protocol):
    """열린 컨테이너에 한 줄씩 묻는 것. 격리의 SandboxSession과 시험의 가짜가 채운다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def ask(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """한 줄을 묻고 답을 받는다."""
        ...


type OpenSession = Callable[[SandboxSpec], AbstractContextManager[Session]]


@dataclass(frozen=True)
class CheckOutcome:
    """검사 명령의 결과. 돌리지 않았으면 result와 reason이 None이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    tool: str
    status: ToolStatus
    result: CheckResult | None = None
    reason: str | None = None


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """툴 하나를 검사하고 JSON 한 줄을 찍는다. 안에서 나온 글은 찍지 않는다. 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.tool_check")
    parser.add_argument("tool_id")
    tool_id = parser.parse_args(argv).tool_id
    env = dict(os.environ if environ is None else environ)
    try:
        refuse_forbidden(env)
        paths = AgentPaths(agents_root(env))
        check_folders(paths)
        if paths.stopped():
            raise AgentRefused("the agents are stopped")
        with file_lock(paths.lock_file(_LOCK_NAME), wait=False) as is_held:
            if not is_held:
                raise AgentRefused("another tool check is running")
            outcome = check_tool(
                paths, tool_id, image=image_id(), cpu=cpu_name(), work_root=default_work_root(env)
            )
    except AgentError as error:
        print(f"refused: {error}", file=sys.stderr)
        return _EXIT_REFUSED
    except SandboxUnavailable as error:
        print(f"unavailable: {error}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    print(json.dumps(asdict(outcome)))
    return 0


def check_tool(
    paths: AgentPaths,
    tool_id: str,
    *,
    image: str,
    cpu: str,
    work_root: Path,
    open_container: OpenSession = open_session,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    draw_seed: Callable[[], int] = lambda: secrets.randbits(_SEED_BITS),
) -> CheckOutcome:
    """상태가 needs_check이거나 사람이 다시 검사해 달라고 한 툴을 검사하고 기록을 남긴다. 아니면 돌리지 않고 상태만 알린다.

    기계 탓(SandboxUnavailable)과 우리 코드의 잘못은 기록하지 않고 그대로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    code = read_runner_code()
    versions = make_versions(code, image, cpu)
    # 상태보다 먼저 읽는다. 그 사이 생긴 기록은 아래의 write_record가 알아챈다.
    try:
        records = read_records(paths, tool_id)
    except AgentFileError:
        return CheckOutcome(tool_id, ToolStatus.BROKEN)
    status = tool_status(paths, tool_id, versions.check)
    is_wanted = status is ToolStatus.NEEDS_CHECK or (
        status is ToolStatus.REJECTED and recheck_requested(paths, tool_id, records)
    )
    if not is_wanted:
        return CheckOutcome(tool_id, status)
    tool = load_code_tool(paths, tool_id)
    started_at = now()
    seeds = [Seeds(draw_seed(), draw_seed(), draw_seed()) for _ in tool.examples]
    result, reason, stderr = CheckResult.PASSED, None, ""
    containers: list[dict[str, Any]] = []
    try:
        problem = source_problem(tool)
        if problem is not None:
            raise PartRejected(problem)
        with tempfile.TemporaryDirectory(prefix="tool-check-") as folder:
            write_code(Path(folder), code, tool.part)
            spec = SandboxSpec(
                image=image,
                command=session_command(RUNNER_MODULE, "answer"),
                code_source=Path(folder),
                work_root=work_root,
                limits=CHECK_LIMITS,
            )
            deadline = clock() + TOTAL_SECONDS
            for number, (example, drawn) in enumerate(zip(tool.examples, seeds, strict=True)):
                asker = _Asker(
                    spec, tool.feature_kind, example, number, open_container, clock, deadline, containers
                )
                check_example(tool.feature_kind, example, drawn, asker.ask)
    except PartRejected as error:
        result, reason, stderr = CheckResult.REJECTED, error.reason, error.stderr
    except _OverTime:
        result, reason = _over_time(records, versions)
    written = write_record(
        paths,
        tool_id,
        {
            "kind": "check",
            "check_version": versions.check,
            "compute_version": versions.compute,
            "version_parts": dict(versions.parts),
            "tool_sha256": tool.tool_sha256,
            "seeds": [asdict(drawn) for drawn in seeds],
            "result": result,
            "reason": reason,
            "containers": containers,
            "started_at": started_at.isoformat(),
            "finished_at": now().isoformat(),
            "untrusted_stderr": stderr,
        },
        # 겹쳐 돈 검사가 남긴 거절을 이 합격이 덮지 않게 한다. 거절은 늘 남긴다.
        seen=None if result is CheckResult.REJECTED else len(records),
    )
    if written is None:
        return CheckOutcome(tool_id, tool_status(paths, tool_id, versions.check))
    return CheckOutcome(tool_id, tool_status(paths, tool_id, versions.check), result, reason)


def source_problem(tool: CodeTool) -> str | None:
    """부품의 글과 밝힌 입력을 실행하지 않고 본다. 거절할 까닭의 이름이나 None.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """
    try:
        source = tool.part.decode("utf-8")
        check_part_source(source)
    except UnicodeDecodeError:
        return "source_syntax"
    except PartCheckError as error:
        return error.code or "source_syntax"
    if not _has_one_part(ast.parse(source)):
        return "not_one_part"
    if tool.feature_kind in _UNSUPPORTED_KINDS:
        return "kind_not_supported"
    known = EXTERNAL_INPUTS.keys() | FUNDAMENTAL_INPUTS
    blocked = set(BLOCKED_INPUTS) | (FUNDAMENTAL_INPUTS if fundamentals_blocked() else set())
    for example in tool.examples:
        # 지수는 시장 전체의 요약으로만 읽는데, 그 요약을 아직 주지 않는다.
        if example.indexes or not set(example.external_inputs) <= known - blocked:
            return "input_not_allowed"
    return None


def _has_one_part(tree: ast.Module) -> bool:
    """이어받는 이름을 따라가, 다루는 종류의 클래스가 맨 위에 하나만 있는지 본다."""
    parts: set[str] = set()
    others: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                name = alias.asname or alias.name
                if node.module == _FEATURES and alias.name in _PART_BASES:
                    parts.add(name)
                elif alias.name in _OTHER_BASES:
                    others.add(name)
    found = 0
    # 위에서 아래로 도는 차례라, 이어받는 클래스는 늘 먼저 적혀 있다.
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            if bases & others:
                return False
            if bases & parts:
                parts.add(node.name)
                found += 1
                if node not in tree.body:
                    return False
    return found == 1


class _OverTime(Exception):
    """툴 하나의 검사 전체의 한도에 닿았다."""


@dataclass
class _Asker:
    """설정값 한 벌의 컨테이너를 하나씩 띄워 묻는다. 띄운 것마다 containers에 적는다."""

    spec: SandboxSpec
    kind: str
    example: ToolExample
    number: int
    open_container: OpenSession
    clock: Callable[[], float]
    deadline: float
    containers: list[dict[str, Any]]

    def ask(self, step: int, questions: Sequence[Question]) -> list[Values]:
        """컨테이너 하나에 모두 묻는다. 멈추거나 죽으면 새 컨테이너로 한 번 더 한다."""
        try:
            return self._ask_once(step, questions)
        except tuple(_RETRIED):
            pass
        try:
            return self._ask_once(step, questions)
        except tuple(_RETRIED) as error:
            stderr = error.stderr_tail if isinstance(error, SandboxCrashed) else ""
            raise PartRejected(_RETRIED[type(error)], stderr) from None

    def _ask_once(self, step: int, questions: Sequence[Question]) -> list[Values]:
        began = self.clock()
        note: dict[str, Any] = {"example": self.number, "step": step, "failure": None}
        self.containers.append(note)
        try:
            with self.open_container(self._limited(began)) as session:
                described = session.ask(describe_question(self.example))
                check_description(described, self.kind, self.example)
                answers = []
                for question in questions:
                    self._require_time()
                    answers.append(
                        read_values(session.ask(question.message), question, self.example.length)
                    )
                return answers
        except tuple(_RETRIED) as error:
            note["failure"] = _RETRIED[type(error)]
            # 남은 시간에 맞춰 줄인 한도에 걸린 것은 부품의 멈춤이 아니라 전체 한도다.
            self._require_time()
            raise
        except SandboxProtocolError:
            raise PartRejected("bad_answer") from None
        except SandboxOutputTooLarge:
            raise PartRejected("too_much_output") from None
        finally:
            note["seconds"] = round(self.clock() - began, 3)

    def _limited(self, now: float) -> SandboxSpec:
        left = self.deadline - now
        if left <= 0:
            raise _OverTime
        limits = self.spec.limits
        wall = min(limits.wall_seconds, left)
        return replace(
            self.spec,
            limits=replace(limits, wall_seconds=wall, answer_seconds=min(limits.answer_seconds, wall)),
        )

    def _require_time(self) -> None:
        if self.clock() >= self.deadline:
            raise _OverTime


def _over_time(
    records: Sequence[Mapping[str, Any]], versions: ToolVersions
) -> tuple[CheckResult, str | None]:
    """같은 검사 판에서 두 번째로 닿은 것이면 거절한다. records는 검사를 시작할 때의 기록이다."""
    if (
        records
        and records[-1]["result"] == CheckResult.OVER_TIME
        and records[-1]["check_version"] == versions.check
    ):
        return CheckResult.REJECTED, "timeout"
    return CheckResult.OVER_TIME, None


if __name__ == "__main__":
    sys.exit(main())
