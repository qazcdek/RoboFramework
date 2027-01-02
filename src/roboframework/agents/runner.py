"""에이전트 실행기의 차례(2.1, 2.4~2.7): 잠금, `STOP`, 실행 기록, 실패의 종류, 몫의 먼저 보기, 실행 한도, 이어 하기.

에이전트마다 다른 것(할 일 고르기, 프롬프트, 답 검사, 자료 쓰기)은 AgentTask가 채운다(10절의 단계 3, 9).

@doc: knowledge/semantic/design/EngineAgents.md#138-실행기
"""

import datetime as dt
import enum
import hashlib
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from roboframework.agents.errors import AgentError, AgentFileError
from roboframework.agents.files import append_line, file_lock, read_json, read_lines, remove_temporaries, write_json
from roboframework.agents.paths import AgentPaths, prepare_folders, require_agent
from roboframework.agents.settings import AgentSettings
from roboframework.isolation.errors import SandboxError, SandboxUnavailable
from roboframework.llm.budget import Spent
from roboframework.llm.client import (
    Completion,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    LLMLimit,
    Message,
)
from roboframework.llm.settings import GroupLimit, LLMSettings, LLMTier

# 실행기의 판(run.json에 적음).
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
RUNNER_VERSION = 1
# `llm` 실패가 연속 이만큼이면 실행을 멈춘다.
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
LLM_FAILURES_TO_STOP = 5
# 뜻밖의 예외(`unexpected`)가 연속 이만큼이면 실행을 멈춘다. 코드 전체의 잘못으로 멀쩡한 할 일이 모두
# given_up이 되지 않게 한다.
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
UNEXPECTED_FAILURES_TO_STOP = 5
# 사람이 다시 살린 할 일의 기록(`runs/<에이전트>/revived.jsonl`). 줄마다 할 일 ID와 그때의 마지막 실행 번호.
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
REVIVED_FILE = "revived.jsonl"
# 같은 출처에서 `source` 실패가 연속 이만큼이면 그 실행에서 그 출처를 건너뛴다.
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
SOURCE_FAILURES_TO_SKIP = 3
# 같은 할 일이 이만큼 실패하면 다시 고르지 않는다(given_up).
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
ITEM_FAILURES_TO_GIVE_UP = 3
# 다시 부를 수 있는 LLM 실패를 다시 부르는 수.
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
LLM_RETRIES = 2
# 무료의 분 한도(`LLMError.limit`이 `minute`)에 걸리면 이만큼 쉬고 같은 호출을 이어 한다. 이만큼 쉬어도 걸리면 실행을
# `minute_limit`으로 끝내고 다음 실행이 이어 한다. llm이 이미 한 번 기다린 뒤의 일이다(Connectors.md 4.8.1).
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
MINUTE_LIMIT_PAUSE_SECONDS = 60
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
MINUTE_LIMIT_PAUSES = 3
# 분 한도로 쉬는 동안 `STOP`을 보는 간격(초).
# @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
STOP_CHECK_SECONDS = 5
_RECORD_MAX_BYTES = 32 * 1024 * 1024
_ITEM_ID = re.compile(r"[A-Za-z0-9._:-]{1,120}")
_RUN = re.compile(r"[0-9]{6}")
_KST = dt.timezone(dt.timedelta(hours=9))


class FailureKind(enum.StrEnum):
    """실패의 종류(2.5).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    BUDGET = "budget"
    LEDGER = "ledger"
    LLM = "llm"
    SCHEMA = "schema"
    CHECK = "check"
    SOURCE = "source"
    SANDBOX = "sandbox"
    INPUT = "input"
    UNEXPECTED = "unexpected"


class EndReason(enum.StrEnum):
    """실행이 끝난 까닭(2.7). result.json의 `reason`.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    IDLE = "idle"
    STOPPED = "stopped"
    BUDGET = "budget"
    LEDGER = "ledger"
    LLM = "llm"
    UNEXPECTED = "unexpected"
    SANDBOX = "sandbox"
    LIMIT = "limit"
    MINUTE_LIMIT = "minute_limit"
    BACKLOG = "backlog"
    BUSY = "busy"
    ERROR = "error"


class ItemFailure(Exception):
    """할 일 하나의 실패. AgentTask.handle이 낸다(schema, check, source, input, sandbox). detail은 짧은 까닭이고
    원문을 담지 않는다. check면 detail이 그 할 일의 상태가 된다(거절의 까닭).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    def __init__(self, kind: FailureKind, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = FailureKind(kind)
        if self.kind in (FailureKind.BUDGET, FailureKind.LEDGER, FailureKind.LLM):
            raise ValueError("budget, ledger and llm failures come from LLM calls")
        self.detail = str(detail)[:200]


@dataclass(frozen=True)
class WorkItem:
    """할 일 하나: ID(파일 이름에 쓸 수 있는 글자), 입력의 지문, 출처의 묶음(같은 주소의 연속 실패를 셈), 밀려도
    잇는 것인지(resumes. 앞서 시작한 일의 나머지).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    item_id: str
    fingerprint: str
    source: str | None = None
    resumes: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not _ITEM_ID.fullmatch(self.item_id):
            raise ValueError("item_id must be 1 to 120 safe characters")
        if not isinstance(self.fingerprint, str) or not self.fingerprint:
            raise ValueError("fingerprint must be non-empty text")


@dataclass(frozen=True)
class ItemResult:
    """할 일 하나를 끝낸 것: 상태(처음 값 `done`)와 나온 파일의 ID.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    status: str = "done"
    outputs: tuple[str, ...] = ()


class SpendSource(Protocol):
    """비용 기록에서 `caller` 앞부분 무리의 쓴 원화를 읽는 것. 비용 기록의 `spent_by_prefix`(10절의 단계 2)와 같은 모양이다.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    def spent_by_prefix(self, now: dt.datetime, prefix: str) -> Spent:
        """그 앞부분으로 시작하는 `caller`만 더한 오늘과 이번 달의 원화."""
        ...


class AgentTask(Protocol):
    """에이전트 하나가 채우는 것. 클래스에 `resumes = True`를 두면 밀렸을 때에도 items를 불러 WorkItem.resumes가 참인
    할 일을 잇는다. 두지 않으면 밀렸을 때 items를 부르지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    agent: str
    prompt_sha256: str
    schema_sha256: str

    def backlog(self, context: "RunContext", *, paused: bool) -> bool:
        """다음 단계가 밀려 이번에는 새 일을 하지 않는가(3.4.2). paused는 앞 실행이 밀려서 쉬었는지."""
        ...

    def items(self, context: "RunContext") -> Sequence[WorkItem]:
        """할 일의 후보. 실행기가 끝난 것, given_up, 실행 한도로 거른다."""
        ...

    def handle(self, item: WorkItem, context: "RunContext") -> ItemResult:
        """할 일 하나. LLM은 context.complete로만 부른다. 실패는 ItemFailure로 낸다."""
        ...


class _StopRun(Exception):
    def __init__(self, reason: EndReason) -> None:
        super().__init__(str(reason))
        self.reason = reason


@dataclass
class RunContext:
    """할 일이 쓰는 것: 폴더, 설정, 시각, 그리고 몫을 먼저 보고 기록하며 부르는 complete.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    agent: str
    paths: AgentPaths
    settings: AgentSettings
    run_dir: Path
    spend: SpendSource
    group_limits: Mapping[str, GroupLimit]
    clock: Callable[[], dt.datetime]
    call_limit: int
    calls: int = 0
    item_id: str | None = None
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    # 실행을 끝낸 한도의 종류(`minute`, `day`, `money`)와, 답을 받은 호출의 무료·유료 수(result.json에 적음).
    limit: str | None = None
    free_calls: int = 0
    paid_calls: int = 0
    # 밀려서 새 할 일을 쉬는가(result.json에 적음). 밀림을 보기 앞에는 앞 실행의 값이다.
    paused: bool = False

    def complete(
        self,
        caller: str,
        client: LLMClient,
        messages: Sequence[Message],
        *,
        max_output_tokens: int,
        response_schema: Mapping[str, object] | None = None,
        thinking_level: str | None = None,
        retries: int = LLM_RETRIES,
    ) -> Completion:
        """LLM을 한 번 부른다(다시 부를 수 있는 실패는 retries번까지 다시. LLM_RETRIES를 넘지 않음). 부르기 전마다 check_shares로 무리의
        몫을 보고, 실행의 호출 수 한도를 보며, 호출마다 `calls.jsonl`에 원문 없이 적는다.
        몫이 찼거나 `budget`이면 실행을 멈추고, `ledger`도 멈춘다. 한도의 실패(`LLMError.limit`)는 LLM의 실패로 세지
        않는다: `minute`이면 MINUTE_LIMIT_PAUSE_SECONDS 쉬고 이어 하며(MINUTE_LIMIT_PAUSES번까지, 넘으면 실행을
        `minute_limit`으로 끝냄), `day`와 `money`면 실행을 `budget`으로 끝내고 그날은 다시 시작하지 않는다. 끝낸 한도를
        `limit`에 남긴다. 답을 받으면 무료로 받았는지 유료로 받았는지(무료 등급인데 답한 줄의 원화가 0보다 크면 유료로
        이은 것) 세고 줄에 적는다. 그 밖의 실패는 LLMError로 낸다. 줄에는 걸린 초와
        (클라이언트가 주면) 원화 비용도 적는다. 비용은 그 호출의 모든 비용 기록 줄의 합(`total_cost_krw`, 다시 부른
        시도와 실패 포함)이고, 그것이 없는 클라이언트면 답을 낸 줄의 `cost_krw`다.
        thinking_level은 그대로 클라이언트에 넘긴다(주지 않으면 클라이언트의 처음 값).

        @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
        """
        if not caller.startswith(f"agent.{self.agent}."):
            raise ValueError(f"caller must start with agent.{self.agent}.")
        sent = "\n".join(f"{message.role}:{message.content}" for message in messages).encode("utf-8")
        digest = hashlib.sha256(sent).hexdigest()
        attempt = 0
        pauses = 0
        while True:
            if self.calls >= self.call_limit:
                raise _StopRun(EndReason.LIMIT)
            now = self.clock()
            try:
                check_shares(self.spend, self.group_limits, caller=caller, tier=client.tier, now=now)
            except LLMBudgetError as error:
                self._record(now, caller, client, digest, len(sent), f"refused:{error.kind}", None)
                if error.kind is not LLMFailure.LEDGER:
                    self.limit = str(LLMLimit.MONEY)  # 우리 무리의 원화 몫이 찼다.
                raise _StopRun(EndReason.LEDGER if error.kind is LLMFailure.LEDGER else EndReason.BUDGET) from None
            self.calls += 1
            began = self.monotonic()
            try:
                completion = client.complete(messages, max_output_tokens=max_output_tokens,
                                             response_schema=response_schema, thinking_level=thinking_level)
            except LLMError as error:
                limit = getattr(error, "limit", None)
                outcome = f"limit:{limit}" if limit is not None else f"llm:{error.kind}"
                self._record(now, caller, client, digest, len(sent), outcome, error.usage,
                             seconds=self.monotonic() - began, cost_krw=getattr(error, "total_cost_krw", None))
                if limit is not None:
                    if LLMLimit(limit) is LLMLimit.MINUTE and pauses < MINUTE_LIMIT_PAUSES:
                        pauses += 1
                        self._pause(MINUTE_LIMIT_PAUSE_SECONDS)
                        continue
                    self.limit = str(LLMLimit(limit))
                    raise _StopRun(EndReason.MINUTE_LIMIT if LLMLimit(limit) is LLMLimit.MINUTE
                                   else EndReason.BUDGET) from None
                if isinstance(error, LLMBudgetError):
                    raise _StopRun(EndReason.LEDGER if error.kind is LLMFailure.LEDGER else EndReason.BUDGET) \
                        from None
                if error.retryable and attempt < min(retries, LLM_RETRIES):
                    attempt += 1
                    continue
                raise
            answered = answered_tier(client, completion)
            if answered is LLMTier.FREE:
                self.free_calls += 1
            else:
                self.paid_calls += 1
            self._record(now, caller, client, digest, len(sent), "ok", completion.usage, completion.model,
                         seconds=self.monotonic() - began, cost_krw=_call_cost(completion), answered=answered)
            return completion

    def _pause(self, seconds: int) -> None:
        # 쉬는 동안에도 STOP_CHECK_SECONDS마다 `STOP`을 보아, 있으면 바로 실행을 `stopped`로 끝낸다.
        left = seconds
        while left > 0:
            if self.paths.stopped():
                raise _StopRun(EndReason.STOPPED)
            step = min(STOP_CHECK_SECONDS, left)
            self.sleep(step)
            left -= step
        if self.paths.stopped():
            raise _StopRun(EndReason.STOPPED)

    def _record(self, now: dt.datetime, caller: str, client: LLMClient, digest: str, size: int, outcome: str,
                usage: Any, model: str | None = None, *, seconds: float | None = None,
                cost_krw: Any = None, answered: LLMTier | None = None) -> None:
        append_line(self.run_dir / "calls.jsonl", {
            "answered_tier": None if answered is None else str(answered),
            "at": now.isoformat(), "caller": caller, "tier": str(client.tier), "model": model or client.model,
            "item_id": self.item_id, "sent_sha256": digest, "sent_bytes": size, "outcome": outcome,
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "seconds": None if seconds is None else round(seconds, 3),
            "cost_krw": None if cost_krw is None else str(cost_krw),
        })


def answered_tier(client: LLMClient, completion: Completion) -> LLMTier:
    """답을 받은 등급. 유료 클라이언트면 유료, 무료 클라이언트면 답한 줄의 원화(`cost_krw`)가 0보다 클 때만 유료다
    (무료 한도에서 같은 모델의 유료로 이은 것, Connectors.md 4.8.1. 무료 줄의 원화는 늘 0이다).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    if client.tier is not LLMTier.FREE:
        return LLMTier.PAID
    cost = completion.cost_krw
    return LLMTier.PAID if cost is not None and cost > 0 else LLMTier.FREE


def _call_cost(completion: Completion) -> Any:
    total = getattr(completion, "total_cost_krw", None)
    return completion.cost_krw if total is None else total


def check_shares(spend: SpendSource, group_limits: Mapping[str, GroupLimit], *, caller: str, tier: LLMTier,
                 now: dt.datetime) -> None:
    """caller가 드는 모든 무리(앞부분이 맞는 것)의 몫이 이미 찼으면 LLMBudgetError(budget). 유료는 하루·한 달 원,
    무료는 그림자 값의 하루 원을 본다. 비용 기록을 읽지 못하면 그 LLMBudgetError(ledger)를 그대로 낸다.

    일찍 멈추는 데만 쓴다. 이번 호출의 최악 값을 더해 막는 것은 비용 기록의 `reserve`다(2.6).

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    for prefix, limit in group_limits.items():
        if not prefix.endswith(".") or not caller.startswith(prefix):
            continue
        spent = spend.spent_by_prefix(now, prefix)
        if tier is LLMTier.FREE:
            checks = ((spent.free_shadow_day_krw, limit.free_shadow_daily_limit_krw, "free shadow daily"),)
        else:
            checks = ((spent.day_krw, limit.daily_limit_krw, "daily"),
                      (spent.month_krw, limit.monthly_limit_krw, "monthly"))
        for used, cap, label in checks:
            if cap is not None and used >= cap:
                raise LLMBudgetError(f"{prefix} {label} share {cap} KRW is used up ({used:.2f})",
                                     kind=LLMFailure.BUDGET)


@dataclass(frozen=True)
class RunResult:
    """실행 하나의 끝: 번호(시작하지 않았으면 None), 끝난 까닭, 결과마다 할 일의 수.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    run: int | None
    reason: EndReason
    counts: Mapping[str, int] = field(default_factory=dict)


@dataclass
class _History:
    finished: set[str] = field(default_factory=set)
    failures: dict[str, int] = field(default_factory=dict)
    given_up: set[str] = field(default_factory=set)


def _run_dirs(runs: Path) -> list[Path]:
    try:
        names = os.listdir(runs)
    except FileNotFoundError:
        return []
    return [runs / name for name in sorted(names) if _RUN.fullmatch(name) and (runs / name).is_dir()]


def _revived(runs: Path) -> dict[str, int]:
    try:
        lines = read_lines(runs / REVIVED_FILE, _RECORD_MAX_BYTES)
    except AgentFileError:
        return {}
    found: dict[str, int] = {}
    for line in lines:
        item_id, after = line.get("item_id"), line.get("after_run")
        if isinstance(item_id, str) and isinstance(after, int) and not isinstance(after, bool):
            found[item_id] = max(found.get(item_id, 0), after)
    return found


def item_history(runs: Path) -> _History:
    """실행 기록에서 끝난 할 일과 할 일마다의 실패 수. 사람이 다시 살린 할 일은 살린 때의 실행 뒤의 실패만 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    history = _History()
    revived = _revived(runs)
    for run_dir in _run_dirs(runs):
        try:
            lines = read_lines(run_dir / "items.jsonl", _RECORD_MAX_BYTES)
        except AgentFileError:
            continue  # 읽을 수 없는 기록의 할 일은 끝나지 않은 것으로 보고 다시 고른다.
        number = int(run_dir.name)
        for line in lines:
            item_id, status = line.get("item_id"), line.get("status")
            if not isinstance(item_id, str) or not isinstance(status, str):
                continue
            if number <= revived.get(item_id, 0) and status in ("failed", "given_up"):
                continue  # 살리기 앞의 실패와 포기는 세지 않는다
            if status == "failed":
                history.failures[item_id] = history.failures.get(item_id, 0) + 1
            elif status == "given_up":
                history.given_up.add(item_id)
                history.finished.add(item_id)
            elif status != "skipped":
                history.finished.add(item_id)
                history.given_up.discard(item_id)
    return history


def revived_broken(paths: AgentPaths, agent: str) -> bool:
    """`revived.jsonl`이 깨져 읽을 수 없는가. 깨졌으면 살린 것을 모두 없는 것으로 보아(앞의 실패를 다시 셈) 그 할
    일은 다시 given_up이다. `status`가 이것을 드러낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    try:
        read_lines(paths.runs_dir(agent) / REVIVED_FILE, _RECORD_MAX_BYTES)
    except AgentFileError:
        return True
    return False


def given_up_items(paths: AgentPaths, agent: str) -> dict[str, int]:
    """다시 고르지 않는 할 일(실패가 ITEM_FAILURES_TO_GIVE_UP 이상이고 끝나지 않음)과 그 실패 수.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    history = item_history(paths.runs_dir(agent))
    return {item_id: count for item_id, count in sorted(history.failures.items())
            if count >= ITEM_FAILURES_TO_GIVE_UP and (item_id in history.given_up or item_id not in history.finished)}


def revive_item(paths: AgentPaths, agent: str, item_id: str, *, at: dt.datetime) -> dict[str, Any]:
    """사람이 given_up인 할 일을 다시 살린다: 그때까지의 실패를 세지 않게 `revived.jsonl`에 적는다. given_up이 아니면
    LookupError다. 다음 실행이 그 할 일을 다시 고른다.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """
    runs = paths.runs_dir(agent)
    failures = given_up_items(paths, agent)
    if item_id not in failures:
        raise LookupError(f"no given up item {item_id} for {agent}")
    numbers = [int(path.name) for path in _run_dirs(runs)]
    row = {"item_id": item_id, "after_run": max(numbers, default=0), "at": at.isoformat(), "failures": failures[item_id]}
    append_line(runs / REVIVED_FILE, row)
    return row


class AgentRunner:
    """실행기의 차례: 잠금 → STOP → 밀림 → 실행 폴더 → 할 일마다(멈출지, 한도, 부르기, 실패 다루기) → result.json.

    @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
    """

    def __init__(
        self,
        paths: AgentPaths,
        settings: AgentSettings,
        spend: SpendSource,
        *,
        clock: Callable[[], dt.datetime],
        monotonic: Callable[[], float] = time.monotonic,
        group_limits: Mapping[str, GroupLimit] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._paths = paths
        self._sleep = sleep
        self._settings = settings
        self._spend = spend
        self._clock = clock
        self._monotonic = monotonic
        self._item_began: float | None = None
        # 무리의 몫은 LLM 설정의 caller_group_limits 한곳에 둔다. 주지 않으면 그 처음 값이다.
        self._limits = dict(LLMSettings().caller_group_limits if group_limits is None else group_limits)

    def run(self, task: AgentTask) -> RunResult:
        """한 번 돈다. 같은 에이전트가 이미 돌면 시작하지 않고(BUSY), 시작 전에 STOP이 있으면 STOPPED다.
        폴더가 심볼릭 링크면 AgentRefused(prepare_folders).
        이 둘은 실행 기록을 만들지 않는다.

        @doc: knowledge/semantic/design/EngineAgents.md#138-실행기
        """
        agent = require_agent(task.agent)
        with file_lock(self._paths.lock_file(agent), wait=False) as locked:
            if not locked:
                return RunResult(None, EndReason.BUSY)
            if self._paths.stopped():
                return RunResult(None, EndReason.STOPPED)
            prepare_folders(self._paths)
            return self._run_locked(agent, task)

    def _run_locked(self, agent: str, task: AgentTask) -> RunResult:
        runs = self._paths.runs_dir(agent)
        remove_temporaries(runs)
        if self._ended_today(runs):
            return RunResult(None, EndReason.BUDGET)
        history = self._history(runs)
        paused = self._was_paused(runs)
        number, run_dir = self._new_run(runs)
        started = self._monotonic()
        items_limit = self._settings.items_per_run[agent]
        context = RunContext(agent, self._paths, self._settings, run_dir, self._spend, self._limits, self._clock,
                             call_limit=items_limit * self._settings.calls_per_item, monotonic=self._monotonic,
                             sleep=self._sleep, paused=paused)
        write_json(run_dir / "run.json", {
            "agent": agent, "runner_version": RUNNER_VERSION, "prompt_sha256": task.prompt_sha256,
            "schema_sha256": task.schema_sha256, "started_at": self._clock().isoformat(),
            "limits": {"items": items_limit, "wall_seconds": self._settings.wall_seconds,
                       "calls": context.call_limit},
        })
        counts: dict[str, int] = {}
        try:
            reason = self._work(task, context, history, items_limit, started, counts, run_dir)
        except Exception:
            self._finish(run_dir, EndReason.ERROR, counts, started, context)
            raise
        self._finish(run_dir, reason, counts, started, context)
        return RunResult(number, reason, counts)

    def _work(self, task: AgentTask, context: RunContext, history: _History, items_limit: int, started: float,
              counts: dict[str, int], run_dir: Path) -> EndReason:
        context.paused = task.backlog(context, paused=context.paused)
        if context.paused and not getattr(task, "resumes", False):
            return EndReason.BACKLOG
        done_reason = EndReason.BACKLOG if context.paused else EndReason.IDLE
        candidates = [item for item in task.items(context)
                      if item.item_id not in history.finished and (item.resumes or not context.paused)]
        llm_streak = 0
        unexpected_streak = 0
        source_streak: dict[str, int] = {}
        done = 0
        for item in candidates:
            self._item_began = None
            if self._paths.stopped():
                return EndReason.STOPPED
            if done >= items_limit or self._monotonic() - started >= self._settings.wall_seconds:
                return EndReason.LIMIT
            if history.failures.get(item.item_id, 0) >= ITEM_FAILURES_TO_GIVE_UP:
                self._line(run_dir, item, "given_up", None, counts)
                continue
            if item.source is not None and source_streak.get(item.source, 0) >= SOURCE_FAILURES_TO_SKIP:
                self._line(run_dir, item, "skipped", FailureKind.SOURCE, counts)
                continue
            context.item_id = item.item_id
            done += 1
            self._item_began = self._monotonic()
            try:
                result = task.handle(item, context)
            except _StopRun as stop:
                return stop.reason
            except ItemFailure as failure:
                if failure.kind is FailureKind.CHECK:
                    self._line(run_dir, item, failure.detail, failure.kind, counts)
                else:
                    self._line(run_dir, item, "failed", failure.kind, counts, failure.detail)
                if failure.kind is FailureKind.SOURCE and item.source is not None:
                    source_streak[item.source] = source_streak.get(item.source, 0) + 1
                llm_streak = unexpected_streak = 0
                continue
            except SandboxUnavailable:
                return EndReason.SANDBOX
            except SandboxError as error:
                self._line(run_dir, item, "failed", FailureKind.SANDBOX, counts, type(error).__name__)
                continue
            except LLMError as error:
                self._line(run_dir, item, "failed", FailureKind.LLM, counts, str(error.kind))
                llm_streak += 1
                if llm_streak >= LLM_FAILURES_TO_STOP:
                    return EndReason.LLM
                continue
            except AgentFileError as error:
                # 할 일이 읽은 파일 하나의 깨짐은 그 할 일의 input 실패다.
                self._line(run_dir, item, "failed", FailureKind.INPUT, counts, type(error).__name__)
                llm_streak = unexpected_streak = 0
                continue
            except (OSError, AgentError):
                raise  # 디스크와 에이전트 폴더의 문제는 할 일 하나가 아니라 실행 전체의 문제다
            except Exception as error:
                # 할 일 하나의 뜻밖의 예외(코드의 잘못이나 처음 보는 입력)는 그 할 일만 실패로 세고 다음으로 간다.
                # 세 번이면 given_up이라 같은 할 일이 실행마다 다시 뽑혀 전체를 끝내지 않는다. 연속 다섯 번이면
                # 할 일이 아니라 코드의 잘못이라 보고 멈춘다.
                self._line(run_dir, item, "failed", FailureKind.UNEXPECTED, counts, type(error).__name__)
                llm_streak = 0
                unexpected_streak += 1
                if unexpected_streak >= UNEXPECTED_FAILURES_TO_STOP:
                    return EndReason.UNEXPECTED
                continue
            unexpected_streak = 0
            llm_streak = 0
            if item.source is not None:
                source_streak[item.source] = 0
            self._line(run_dir, item, result.status, None, counts, outputs=result.outputs)
        return done_reason

    def _line(self, run_dir: Path, item: WorkItem, status: str, kind: FailureKind | None, counts: dict[str, int],
              detail: str | None = None, outputs: Sequence[str] = ()) -> None:
        append_line(run_dir / "items.jsonl", {
            "at": self._clock().isoformat(), "item_id": item.item_id, "fingerprint": item.fingerprint,
            "status": status, "kind": None if kind is None else str(kind), "detail": detail,
            "outputs": list(outputs),
            "seconds": None if self._item_began is None else round(self._monotonic() - self._item_began, 3),
        })
        counts[status] = counts.get(status, 0) + 1

    def _finish(self, run_dir: Path, reason: EndReason, counts: Mapping[str, int], started: float,
                context: RunContext) -> None:
        now = self._clock()
        try:
            spent = self._spend.spent_by_prefix(now, "agent.")
            money = {"day_krw": str(spent.day_krw), "month_krw": str(spent.month_krw),
                     "free_shadow_day_krw": str(spent.free_shadow_day_krw)}
        except LLMError:
            money = None
        write_json(run_dir / "result.json", {
            "reason": str(reason), "counts": dict(counts), "spent": money, "finished_at": now.isoformat(),
            "seconds": round(self._monotonic() - started, 3), "limit": context.limit, "paused": context.paused,
            "calls": {"free": context.free_calls, "paid": context.paid_calls},
        })

    def _ended_today(self, runs: Path) -> bool:
        # 오늘(KST) 앞 실행이 하루나 돈의 한도로 끝났으면 그날은 다시 시작하지 않는다(실행 기록도 만들지 않음).
        today = self._clock().astimezone(_KST).date()
        for run_dir in reversed(self._run_dirs(runs)):
            try:
                result = read_json(run_dir / "result.json", 1024 * 1024)
            except AgentFileError:
                continue
            if not isinstance(result, dict):
                continue
            try:
                finished = dt.datetime.fromisoformat(str(result.get("finished_at"))).astimezone(_KST).date()
            except ValueError:
                return False
            return finished == today and result.get("limit") in (LLMLimit.DAY, LLMLimit.MONEY)
        return False

    def _history(self, runs: Path) -> _History:
        return item_history(runs)

    def _was_paused(self, runs: Path) -> bool:
        for run_dir in reversed(self._run_dirs(runs)):
            try:
                result = read_json(run_dir / "result.json", 1024 * 1024)
            except AgentFileError:
                continue
            if isinstance(result, dict):
                paused = result.get("paused")
                # 칸이 없는 옛 기록은 끝난 까닭으로 본다.
                return paused if isinstance(paused, bool) else result.get("reason") == EndReason.BACKLOG
        return False

    def _new_run(self, runs: Path) -> tuple[int, Path]:
        runs.mkdir(mode=0o700, parents=True, exist_ok=True)
        number = max((int(path.name) for path in self._run_dirs(runs)), default=0) + 1
        while True:
            run_dir = runs / f"{number:06d}"
            try:
                run_dir.mkdir(mode=0o700)
            except FileExistsError:
                number += 1
                continue
            return number, run_dir

    @staticmethod
    def _run_dirs(runs: Path) -> list[Path]:
        return _run_dirs(runs)

