"""에이전트 공통 틀의 실행기, 몫, 멈추기, 환경과 키 보관소, 폴더, 설정, 명령줄(10절의 1단계).

진짜 LLM과 비용 기록 대신 가짜를 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#139-시험
"""

import datetime as dt
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import (
    AgentPaths,
    AgentRefused,
    AgentRunner,
    AgentSettings,
    EndReason,
    FailureKind,
    ItemFailure,
    ItemResult,
    WorkItem,
    check_agent_key_store,
    check_agents_root,
    child_environment,
    load_settings,
    prepare_folders,
)
from roboframework.agents.cli import EXIT_OK, EXIT_REFUSED, main
from roboframework.agents.errors import AgentFileError
from roboframework.agents.journal import agent_status
from roboframework.agents.runner import REVIVED_FILE, RunContext, given_up_items, revive_item
from roboframework.isolation.errors import SandboxTimeout, SandboxUnavailable
from roboframework.llm.budget import Spent
from roboframework.llm.client import (
    Completion,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    Message,
    Role,
    Usage,
)
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2027, 1, 6, 19, 0, tzinfo=KST)
MESSAGES = (Message(role=Role.USER, content="공개 글 요약을 부탁한다"),)
KEYS = ("GEMINI_FREE_API_KEY", "GEMINI_API_KEY")


class FakeClient(LLMClient):
    """정해 둔 답이나 실패를 차례로 돌려주는 가짜 LLM.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """

    model = "fake-model"

    def __init__(self, tier: LLMTier = LLMTier.FREE, script: list[object] | None = None) -> None:
        self._tier = tier
        self.script = list(script or [])
        self.calls = 0

    @property
    def tier(self) -> LLMTier:
        return self._tier

    def _complete(self, messages, max_output_tokens, options):
        self.calls += 1
        step = self.script.pop(0) if self.script else "{}"
        if isinstance(step, Exception):
            raise step
        return Completion(text=str(step), usage=Usage(input_tokens=10, output_tokens=5), model=self.model)


class FakeSpend:
    """무리마다 쓴 원화를 정해 두는 가짜 비용 기록.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """

    def __init__(self, amounts: dict[str, Spent] | None = None, error: Exception | None = None) -> None:
        self.amounts = amounts or {}
        self.error = error
        self.asked: list[str] = []

    def spent_by_prefix(self, now: dt.datetime, prefix: str) -> Spent:
        self.asked.append(prefix)
        if self.error is not None:
            raise self.error
        return self.amounts.get(prefix, Spent(day_krw=Decimal(0), month_krw=Decimal(0)))


class FakeTask:
    """할 일마다 LLM을 한 번 부르거나 정해 둔 실패를 내는 가짜 에이전트.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """

    prompt_sha256 = "p" * 64
    schema_sha256 = "s" * 64

    def __init__(self, agent: str, client: FakeClient, items: list[WorkItem], *, failures=None,
                 backlog: bool = False, caller: str | None = None, on_handle=None) -> None:
        self.agent = agent
        self.client = client
        self._items = items
        self.failures = failures or {}
        self._backlog = backlog
        self.caller = caller or f"agent.{agent}.read"
        self.handled: list[str] = []
        self.paused_seen: list[bool] = []
        self.on_handle = on_handle

    def backlog(self, context: RunContext, *, paused: bool) -> bool:
        self.paused_seen.append(paused)
        return self._backlog

    def items(self, context: RunContext):
        return self._items

    def handle(self, item: WorkItem, context: RunContext) -> ItemResult:
        self.handled.append(item.item_id)
        if self.on_handle is not None:
            self.on_handle(item)
        failure = self.failures.get(item.item_id)
        if failure is not None:
            raise failure
        context.complete(self.caller, self.client, MESSAGES, max_output_tokens=64)
        return ItemResult("done", (f"c-{item.item_id}",))


def _items(count: int, source: str | None = None) -> list[WorkItem]:
    return [WorkItem(f"item-{n}", f"f{n}", source) for n in range(count)]


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험에 쓰는 것.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def _runner(paths: AgentPaths, spend: FakeSpend | None = None, settings: AgentSettings | None = None,
            monotonic=None) -> AgentRunner:
    extra = {"monotonic": monotonic} if monotonic else {}
    return AgentRunner(paths, settings or AgentSettings(), spend or FakeSpend(), clock=lambda: NOW, **extra)


def _lines(paths: AgentPaths, agent: str, run: int, name: str) -> list[dict]:
    path = paths.runs_dir(agent) / f"{run:06d}" / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _result(paths: AgentPaths, agent: str, run: int) -> dict:
    return json.loads((paths.runs_dir(agent) / f"{run:06d}" / "result.json").read_text())


# ---- 몫과 비용 기록


def test_paid_share_used_up_stops_without_calling(paths: AgentPaths) -> None:
    """`agent.`의 유료 하루 몫이 찼으면 부르지 않고 budget으로 멈추고, 그 할 일은 줄 없이 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    spend = FakeSpend({"agent.": Spent(day_krw=Decimal(500), month_krw=Decimal(600))})
    client = FakeClient(LLMTier.PAID)
    task = FakeTask("model", client, _items(2), caller="agent.model.propose")
    result = _runner(paths, spend).run(task)
    assert result.reason is EndReason.BUDGET
    assert client.calls == 0
    assert _lines(paths, "model", 1, "items.jsonl") == []
    assert _lines(paths, "model", 1, "calls.jsonl")[0]["outcome"] == "refused:budget"
    monthly = FakeSpend({"agent.": Spent(day_krw=Decimal(0), month_krw=Decimal(10000))})
    again = FakeTask("model", FakeClient(LLMTier.PAID), _items(1), caller="agent.model.propose")
    assert _runner(paths, monthly).run(again).reason is EndReason.BUDGET


def test_free_shares_are_separate(paths: AgentPaths) -> None:
    """수집이 제 무료 몫(600원)을 다 써도 변환은 제 몫(100원)으로 부른다(무료 전체 800원 안). 무료는 유료 몫을
    보지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    full = Spent(day_krw=Decimal(500), month_krw=Decimal(10000), free_shadow_day_krw=Decimal(600))
    spend = FakeSpend({"agent.collect.": Spent(day_krw=Decimal(0), month_krw=Decimal(0),
                                               free_shadow_day_krw=Decimal(600)), "agent.": full})
    collect = FakeTask("collect", FakeClient(), _items(1))
    assert _runner(paths, spend).run(collect).reason is EndReason.BUDGET
    convert_client = FakeClient()
    convert = FakeTask("convert", convert_client, _items(1), caller="agent.convert.formula")
    assert _runner(paths, spend).run(convert).reason is EndReason.IDLE
    assert convert_client.calls == 1
    assert "agent.convert." in spend.asked and "agent." in spend.asked


def test_ledger_error_stops(paths: AgentPaths) -> None:
    """비용 기록을 읽지 못하면(ledger) 멈춘다. 호출 중의 budget도 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    spend = FakeSpend(error=LLMBudgetError("ledger broken", kind=LLMFailure.LEDGER))
    result = _runner(paths, spend).run(FakeTask("collect", FakeClient(), _items(1)))
    assert result.reason is EndReason.LEDGER
    assert _result(paths, "collect", 1)["spent"] is None
    client = FakeClient(script=[LLMBudgetError("over", kind=LLMFailure.BUDGET)])
    assert _runner(paths).run(FakeTask("collect", client, _items(1))).reason is EndReason.BUDGET


def test_caller_must_belong_to_the_agent(paths: AgentPaths) -> None:
    """`caller`가 `agent.<에이전트>.`로 시작하지 않으면 부르지 않는다. 할 일 안의 뜻밖의 예외라 그 할 일만
    `failed`(`unexpected`, `ValueError`)다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    client = FakeClient()
    task = FakeTask("collect", client, _items(1), caller="feedback")
    _runner(paths).run(task)
    assert client.calls == 0
    (line,) = _lines(paths, "collect", 1, "items.jsonl")
    assert (line["status"], line["kind"], line["detail"]) == ("failed", "unexpected", "ValueError")


# ---- 멈추기와 이어 하기


def test_stop_file_stops_before_next_item_and_run_resumes(paths: AgentPaths) -> None:
    """STOP이 생기면 다음 할 일 전에 멈추고, 지운 뒤 다음 실행은 끝나지 않은 할 일만 이어서 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    def stop_after_first(item: WorkItem) -> None:
        if item.item_id == "item-0":
            paths.stop_file.touch()

    task = FakeTask("collect", FakeClient(), _items(3), on_handle=stop_after_first)
    first = _runner(paths).run(task)
    assert first.reason is EndReason.STOPPED and task.handled == ["item-0"]
    assert _runner(paths).run(task).reason is EndReason.STOPPED  # 시작 전 STOP: 기록을 만들지 않음
    assert not (paths.runs_dir("collect") / "000002").exists()
    paths.stop_file.unlink()
    task.on_handle = None
    second = _runner(paths).run(task)
    assert second.reason is EndReason.IDLE and second.run == 2
    assert task.handled == ["item-0", "item-1", "item-2"]
    assert _runner(paths).run(task).reason is EndReason.IDLE and task.handled[-1] == "item-2"


def test_crash_mid_item_redoes_only_that_item(paths: AgentPaths) -> None:
    """할 일 도중에 죽으면(줄 없음) 다음 실행이 그 할 일부터 다시 한다. 반쯤 쓴 마지막 줄은 버린다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    class Crash(BaseException):
        pass

    def crash(item: WorkItem) -> None:
        if item.item_id == "item-1":
            raise Crash

    task = FakeTask("collect", FakeClient(), _items(3), on_handle=crash)
    with pytest.raises(Crash):
        _runner(paths).run(task)
    with (paths.runs_dir("collect") / "000001" / "items.jsonl").open("a") as stream:
        stream.write('{"item_id": "item-2", "sta')  # 쓰다가 죽은 줄
    task.on_handle = None
    task.handled.clear()
    assert _runner(paths).run(task).reason is EndReason.IDLE
    assert task.handled == ["item-1", "item-2"]


def test_same_agent_runs_once_at_a_time(paths: AgentPaths) -> None:
    """같은 에이전트의 다른 프로세스가 잠금을 쥐고 있으면 시작하지 않는다(busy, 기록 없음).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; d = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); "
         "fcntl.flock(d, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(30)",
         str(paths.lock_file("collect"))],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        result = _runner(paths).run(FakeTask("collect", FakeClient(), _items(1)))
        assert result.reason is EndReason.BUSY and result.run is None
    finally:
        holder.kill()
        holder.wait()
    assert _runner(paths).run(FakeTask("collect", FakeClient(), _items(1))).reason is EndReason.IDLE


def test_backlog_ends_run_and_next_run_sees_paused(paths: AgentPaths) -> None:
    """밀렸으면 backlog로 끝나고, 다음 실행은 앞 실행이 backlog였다는 것을 받는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = FakeTask("convert", FakeClient(), _items(1), backlog=True, caller="agent.convert.formula")
    assert _runner(paths).run(task).reason is EndReason.BACKLOG
    _runner(paths).run(task)
    assert task.paused_seen == [False, True]
    assert task.handled == []
    assert _result(paths, "convert", 2)["paused"] is True


def _result(paths: AgentPaths, agent: str, run: int) -> dict:
    return json.loads((paths.runs_dir(agent) / f"{run:06d}" / "result.json").read_text(encoding="utf-8"))


def _resuming(**options) -> FakeTask:
    items = [WorkItem("old-1", "f"), WorkItem("held-1", "f", None, True), WorkItem("held-2", "f", None, True)]
    task = FakeTask("convert", FakeClient(), items, caller="agent.convert.formula", **options)
    task.resumes = True
    return task


def test_only_resumed_items_run_while_paused(paths: AgentPaths) -> None:
    """밀리면 잇는 할 일만 하고 backlog로 끝난다. 풀리면 나머지를 한다. 잇는 것이 없어도 backlog다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = _resuming(backlog=True)
    result = _runner(paths).run(task)
    assert (result.reason, task.handled) == (EndReason.BACKLOG, ["held-1", "held-2"])
    again = _resuming(backlog=True)
    assert _runner(paths).run(again).reason is EndReason.BACKLOG and again.handled == []
    free = _resuming()
    assert _runner(paths).run(free).reason is EndReason.IDLE and free.handled == ["old-1"]
    assert free.paused_seen == [True] and _result(paths, "convert", 3)["paused"] is False


def test_agents_that_do_not_resume_are_not_asked_for_items(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """잇는 할 일을 쓰지 않는 에이전트는 밀렸을 때 할 일을 고르지 않는다. 그 칸이 든 할 일을 내도 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = FakeTask("collect", FakeClient(), [WorkItem("held", "f", None, True)], backlog=True)
    monkeypatch.setattr(task, "items", lambda context: pytest.fail("asked"))
    assert _runner(paths).run(task).reason is EndReason.BACKLOG


def test_the_pause_outlives_other_endings(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """잇다가 `STOP`으로 끝나거나 밀림을 보다 실패해도 다음 실행은 멈춘 것으로 본다. 칸이 없는 옛 기록은 끝난 까닭으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    stopping = _resuming(backlog=True, on_handle=lambda item: paths.stop_file.touch())
    assert _runner(paths).run(stopping).reason is EndReason.STOPPED and stopping.handled == ["held-1"]
    assert _result(paths, "convert", 1)["paused"] is True
    paths.stop_file.unlink()
    failing = _resuming()

    def fail(context: RunContext, *, paused: bool) -> bool:
        raise OSError("disk")

    monkeypatch.setattr(failing, "backlog", fail)
    with pytest.raises(OSError):
        _runner(paths).run(failing)
    assert _result(paths, "convert", 2)["reason"] == "error"
    seen = _resuming()
    _runner(paths).run(seen)
    assert seen.paused_seen == [True]
    for reason, expected in (("backlog", True), ("idle", False)):
        number = len(list(paths.runs_dir("convert").glob("[0-9]*")))
        path = paths.runs_dir("convert") / f"{number:06d}" / "result.json"
        path.write_text(json.dumps({"reason": reason}), encoding="utf-8")
        old = _resuming()
        _runner(paths).run(old)
        assert old.paused_seen == [expected]


def test_run_limits(paths: AgentPaths, tmp_path: Path) -> None:
    """할 일 수와 벽시계의 한도에서 limit으로 끝난다. 호출 수 한도도 limit이다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    settings = AgentSettings(items_per_run={"collect": 2, "convert": 20, "model": 4, "trade": 2, "execute": 40})
    task = FakeTask("collect", FakeClient(), _items(5))
    assert _runner(paths, settings=settings).run(task).reason is EndReason.LIMIT
    assert task.handled == ["item-0", "item-1"]
    ticks = iter([0.0, 0.0, 2000.0] + [2000.0] * 10)
    slow = FakeTask("collect", FakeClient(), _items(5))
    assert _runner(AgentPaths(tmp_path / "other"), monotonic=lambda: next(ticks)).run(slow).reason is EndReason.LIMIT
    assert slow.handled == ["item-0"]
    retry = FakeClient(script=[LLMError("busy", kind=LLMFailure.SERVER, retryable=True)] * 3)
    one = FakeTask("collect", retry, _items(1))
    assert _runner(AgentPaths(tmp_path / "third"), settings=AgentSettings(
        calls_per_item=1, items_per_run={"collect": 1, "convert": 20, "model": 4, "trade": 2, "execute": 40})).run(one).reason \
        is EndReason.LIMIT


# ---- 실패의 종류


def test_failure_kinds(paths: AgentPaths, tmp_path: Path) -> None:
    """schema·input은 그 할 일만 failed, check는 거절의 까닭이 상태, 같은 출처 source 세 번이면 나머지를 skipped,
    sandbox는 그 할 일만 failed이고 SandboxUnavailable은 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    items = [WorkItem("a", "fa"), WorkItem("b", "fb"), WorkItem("c", "fc"), WorkItem("d", "fd")]
    failures = {"a": ItemFailure(FailureKind.SCHEMA, "not json"), "b": ItemFailure(FailureKind.CHECK, "duplicate"),
                "c": ItemFailure(FailureKind.INPUT, "card broken"), "d": SandboxTimeout("slow")}
    _runner(paths).run(FakeTask("collect", FakeClient(), items, failures=failures))
    statuses = {line["item_id"]: (line["status"], line["kind"]) for line in _lines(paths, "collect", 1, "items.jsonl")}
    assert statuses == {"a": ("failed", "schema"), "b": ("duplicate", "check"), "c": ("failed", "input"),
                        "d": ("failed", "sandbox")}
    host = _items(5, "arxiv.org")
    source = {item.item_id: ItemFailure(FailureKind.SOURCE, "too big") for item in host}
    second = AgentPaths(tmp_path / "second")
    _runner(second).run(FakeTask("collect", FakeClient(), host, failures=source))
    assert [line["status"] for line in _lines(second, "collect", 1, "items.jsonl")] == \
        ["failed", "failed", "failed", "skipped", "skipped"]
    gone = FakeTask("collect", FakeClient(), _items(2), failures={"item-0": SandboxUnavailable("no docker")})
    assert _runner(AgentPaths(tmp_path / "third")).run(gone).reason is EndReason.SANDBOX
    with pytest.raises(ValueError):
        ItemFailure(FailureKind.BUDGET, "x")


def test_llm_failures_retry_then_fail_then_stop(paths: AgentPaths, tmp_path: Path) -> None:
    """다시 부를 수 있는 실패는 두 번까지 다시 부르고, 그래도 실패하면 그 할 일만 failed, 다섯 번 이어지면 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    busy = LLMError("busy", kind=LLMFailure.SERVER, retryable=True)
    client = FakeClient(script=[busy, busy, "{}"])
    _runner(paths).run(FakeTask("collect", client, _items(1)))
    assert client.calls == 3
    outcomes = [line["outcome"] for line in _lines(paths, "collect", 1, "calls.jsonl")]
    assert outcomes == ["llm:server", "llm:server", "ok"]
    blocked = LLMError("blocked", kind=LLMFailure.BLOCKED)
    result = _runner(AgentPaths(tmp_path / "second")).run(
        FakeTask("collect", FakeClient(script=[blocked] * 10), _items(7)))
    assert result.reason is EndReason.LLM and result.counts == {"failed": 5}


def test_three_failures_give_up(paths: AgentPaths) -> None:
    """같은 할 일이 세 번(실행 셋에 걸쳐) 실패하면 다시 고르지 않고 given_up을 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = FakeTask("collect", FakeClient(), _items(1), failures={"item-0": ItemFailure(FailureKind.SCHEMA, "bad")})
    for _ in range(3):
        _runner(paths).run(task)
    assert len(task.handled) == 3
    _runner(paths).run(task)
    assert len(task.handled) == 3
    assert _lines(paths, "collect", 4, "items.jsonl")[0]["status"] == "given_up"
    _runner(paths).run(task)
    assert _result(paths, "collect", 5)["reason"] == "idle"


def test_records_hold_no_raw_text(paths: AgentPaths) -> None:
    """calls.jsonl에는 보낸 글의 SHA-256과 바이트 수만 있고 글과 답은 없다. run.json과 result.json이 있다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    client = FakeClient(script=["비밀스러운 답"])
    _runner(paths).run(FakeTask("collect", client, _items(1)))
    folder = paths.runs_dir("collect") / "000001"
    text = "".join(path.read_text() for path in folder.iterdir())
    assert "공개 글 요약" not in text and "비밀스러운 답" not in text
    call = _lines(paths, "collect", 1, "calls.jsonl")[0]
    assert len(call["sent_sha256"]) == 64 and call["sent_bytes"] > 0 and call["item_id"] == "item-0"
    run = json.loads((folder / "run.json").read_text())
    assert run["agent"] == "collect" and run["limits"]["calls"] == 150
    assert _result(paths, "collect", 1)["spent"]["day_krw"] == "0"
    assert (folder / "run.json").stat().st_mode & 0o777 == 0o600


def test_calls_record_seconds_and_the_whole_cost(paths: AgentPaths) -> None:
    """calls.jsonl의 줄마다 걸린 초와 그 호출의 모든 비용 기록 줄의 합(total_cost_krw)을 적는다. 실패한 호출도
    LLMError의 합을 적고, 합이 없는 답이면 답을 낸 줄의 원화를 적는다. items.jsonl에는 할 일의 초가 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    ticks = iter(float(n) for n in range(1000))
    busy = LLMError("busy", kind=LLMFailure.SERVER, retryable=True)
    busy.total_cost_krw = Decimal("0.4")
    answered = Completion(text="{}", usage=Usage(input_tokens=1, output_tokens=1), model="m",
                          cost_krw=Decimal("1.0"), total_cost_krw=Decimal("1.7"))
    single = Completion(text="{}", usage=Usage(input_tokens=1, output_tokens=1), model="m", cost_krw=Decimal("2"))

    class Scripted(FakeClient):
        def _complete(self, messages, max_output_tokens, options):
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step

    client = Scripted(script=[busy, answered, single])
    _runner(paths, monotonic=lambda: next(ticks)).run(FakeTask("collect", client, _items(2)))
    calls = _lines(paths, "collect", 1, "calls.jsonl")
    assert [(call["outcome"], call["cost_krw"]) for call in calls] == [("llm:server", "0.4"), ("ok", "1.7"),
                                                                     ("ok", "2")]
    assert all(call["seconds"] == 1.0 for call in calls)
    items = _lines(paths, "collect", 1, "items.jsonl")
    assert [item["seconds"] for item in items] == [5.0, 3.0]


def test_limits_are_not_llm_failures(paths: AgentPaths, tmp_path: Path) -> None:
    """한도의 실패(`LLMError.limit`)는 LLM의 실패로 세지 않는다. `minute`은 쉬고 같은 할 일을 이어 하며, 쉬어도
    걸리면 `minute_limit`으로 끝내 다음 실행이 이어 한다. `day`와 `money`는 `budget`으로 끝내고 한도를 result.json에
    적으며, 그날은 다시 시작하지 않는다. 무료와 유료(무료 한도에서 유료로 이음)로 답을 받은 수를 적고 상태에 싣는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    from roboframework.agents.journal import agent_status
    from roboframework.agents.settings import free_options

    assert free_options("free") == {"wait_for_minute_limit": True, "paid_backup": True}
    assert free_options("paid") == {}
    minute = LLMBudgetError("minute", kind=LLMFailure.BUDGET, limit="minute")
    paid = Completion(text="{}", usage=Usage(input_tokens=1, output_tokens=1), model="m", cost_krw=Decimal("0.3"))
    free = Completion(text="{}", usage=Usage(input_tokens=1, output_tokens=1), model="m", cost_krw=Decimal(0))

    class Scripted(FakeClient):
        def _complete(self, messages, max_output_tokens, options):
            self.calls += 1
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            return step

    slept: list[float] = []
    runner = AgentRunner(paths, AgentSettings(), FakeSpend(), clock=lambda: NOW, sleep=slept.append)
    result = runner.run(FakeTask("collect", Scripted(script=[minute, free, paid]), _items(2)))
    assert result.reason is EndReason.IDLE and result.counts == {"done": 2} and sum(slept) == 60 and max(slept) <= 5
    finished = _result(paths, "collect", 1)
    assert finished["calls"] == {"free": 1, "paid": 1} and finished["limit"] is None
    assert [line["answered_tier"] for line in _lines(paths, "collect", 1, "calls.jsonl")] == [None, "free", "paid"]
    status = agent_status(paths, AgentSettings(), now=NOW)
    assert status["last_runs"]["collect"]["calls"] == {"free": 1, "paid": 1}

    other = AgentPaths(tmp_path / "minute")
    prepare_folders(other)
    stuck = AgentRunner(other, AgentSettings(), FakeSpend(), clock=lambda: NOW, sleep=slept.append)
    task = FakeTask("collect", Scripted(script=[minute] * 4 + [free]), _items(1))
    assert stuck.run(task).reason is EndReason.MINUTE_LIMIT
    assert _result(other, "collect", 1)["limit"] == "minute" and not _lines(other, "collect", 1, "items.jsonl")
    assert stuck.run(task).counts == {"done": 1}  # 다음 실행이 이어 한다

    halted = AgentPaths(tmp_path / "halted")
    prepare_folders(halted)

    def stop_while_waiting(seconds: float) -> None:
        halted.stop_file.touch()  # 쉬는 동안 사람이 STOP을 만든다

    waiting = AgentRunner(halted, AgentSettings(), FakeSpend(), clock=lambda: NOW, sleep=stop_while_waiting)
    paused = FakeTask("collect", Scripted(script=[minute, free]), _items(1))
    assert waiting.run(paused).reason is EndReason.STOPPED and paused.client.calls == 1

    for limit in ("day", "money"):
        folder = AgentPaths(tmp_path / limit)
        prepare_folders(folder)
        error = LLMBudgetError(limit, kind=LLMFailure.BUDGET, limit=limit)
        task = FakeTask("convert", Scripted(script=[error] * 10), _items(3), caller="agent.convert.formula")
        ended = _runner(folder).run(task)
        assert ended.reason is EndReason.BUDGET and ended.counts == {}
        assert _result(folder, "convert", 1)["limit"] == limit
        again = _runner(folder).run(task)
        assert again.run is None and again.reason is EndReason.BUDGET and task.client.calls == 1
        tomorrow = AgentRunner(folder, AgentSettings(), FakeSpend(), clock=lambda: NOW + dt.timedelta(days=1))
        assert tomorrow.run(task).run == 2


# ---- 환경과 키 보관소


def _store(path: Path, names: list[str], key_id: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "key_id": key_id,
                                "entries": {name: {"nonce": "n", "ciphertext": "c"} for name in names}}))
    path.chmod(0o600)
    return path


@pytest.fixture
def key_env(tmp_path: Path) -> dict[str, str]:
    """시험에 쓰는 것.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    home = tmp_path / "home"
    key = home / ".config" / "roboframework" / "agents.key"
    key.parent.mkdir(parents=True)
    key.write_text("k")
    key.chmod(0o600)
    _store(home / ".local" / "share" / "roboframework" / "secrets.json", ["KIS_APP_KEY"], "main")
    store = _store(home / ".local" / "share" / "roboframework" / "secrets-agents.json", [KEYS[0]], "own")
    return {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"), "PATH": "/usr/bin", "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE": str(key),
            "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(store), "ROBOFRAMEWORK_AGENTS_DIR": str(tmp_path / "agents"),
            "ROBOFRAMEWORK_LLM_DIR": str(tmp_path / "llm"), "KIS_APP_KEY": "secret",
            "TELEGRAM_BOT_TOKEN": "t", "ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data")}


def test_child_environment_passes_only_allowed(key_env: dict[str, str]) -> None:
    """허락 목록의 이름과 에이전트 키 보관소(원래 이름으로 바꿈)만 넘긴다. 제안 실행기에는 키가 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    child = child_environment("collect", key_env, key_names=KEYS)
    assert set(child) == {"HOME", "PATH", "ROBOFRAMEWORK_AGENTS_DIR", "ROBOFRAMEWORK_LLM_DIR",
                          "ROBOFRAMEWORK_SECRETS_KEY_FILE", "ROBOFRAMEWORK_SECRETS_FILE"}
    assert child["ROBOFRAMEWORK_SECRETS_FILE"].endswith("secrets-agents.json")
    execute = child_environment("execute", key_env)
    assert "ROBOFRAMEWORK_SECRETS_FILE" not in execute and execute["ROBOFRAMEWORK_DATA_DIR"]
    with pytest.raises(AgentRefused, match="not given"):
        child_environment("collect", key_env, key_names=())
    from roboframework.llm import agent_key_names

    assert child_environment("collect", key_env) == child_environment("collect", key_env, key_names=agent_key_names())


@pytest.mark.parametrize("name", ["ROBOFRAMEWORK_ALLOCATION_TRIAL", "ROBOFRAMEWORK_TARGETS_ATTEMPT",
                                  "ROBOFRAMEWORK_TARGETS_FULL_HISTORY", "ROBOFRAMEWORK_HOLDOUT_DIR",
                                  "ROBOFRAMEWORK_CONFIRMATION_DIR", "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
                                  "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR", "ROBOFRAMEWORK_TRADING_DIR",
                                  "ROBOFRAMEWORK_TELEGRAM_DIR", "ROBOFRAMEWORK_FEEDBACK_DIR",
                                  "ROBOFRAMEWORK_TARGETS_DIR",
                                  "ROBOFRAMEWORK_LIVE_TRADING_DIR", "ROBOFRAMEWORK_LIVE_PERMIT_DIR",
                                  "ROBOFRAMEWORK_LIVE_LEDGER_DIR", "ROBOFRAMEWORK_LIVE_TARGETS_DIR",
                                  "ROBOFRAMEWORK_LIVE_POLICY_POINTER"])
def test_forbidden_variable_refuses(key_env: dict[str, str], name: str) -> None:
    """금지한 변수가 있으면 어느 실행기도 시작하지 않는다(메시지에 값이 없음).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    for agent in ("collect", "execute"):
        with pytest.raises(AgentRefused) as caught:
            child_environment(agent, {**key_env, name: "/secret/place"}, key_names=KEYS)
        assert name in str(caught.value) and "/secret/place" not in str(caught.value)


def test_key_store_checks(key_env: dict[str, str], tmp_path: Path) -> None:
    """원래 보관소와 같은 경로, 원래 열쇠를 쓰는 나눈 파일, 다른 이름, 넓은 권한, 빠진 변수를 거부한다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    assert check_agent_key_store(key_env, allowed_names=KEYS).store_file.name == "secrets-agents.json"
    main_store = str(tmp_path / "home" / ".local" / "share" / "roboframework" / "secrets.json")
    with pytest.raises(AgentRefused):
        check_agent_key_store({**key_env, "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": main_store}, allowed_names=KEYS)
    split = _store(tmp_path / "split" / "secrets-trading.json", [KEYS[1]], "main")
    with pytest.raises(AgentRefused, match="own key file"):
        check_agent_key_store({**key_env, "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(split)}, allowed_names=KEYS)
    extra = _store(tmp_path / "extra" / "s.json", [KEYS[1], "KIS_APP_KEY"], "own")
    with pytest.raises(AgentRefused, match="only"):
        check_agent_key_store({**key_env, "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(extra)}, allowed_names=KEYS)
    empty = _store(tmp_path / "empty" / "s.json", [], "own")
    with pytest.raises(AgentRefused):
        check_agent_key_store({**key_env, "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(empty)}, allowed_names=KEYS)
    Path(key_env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]).chmod(0o644)
    with pytest.raises(AgentRefused, match="600"):
        check_agent_key_store(key_env, allowed_names=KEYS)
    Path(key_env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]).chmod(0o600)
    other_main = {**key_env, "ROBOFRAMEWORK_SECRETS_FILE": key_env["ROBOFRAMEWORK_AGENTS_SECRETS_FILE"]}
    with pytest.raises(AgentRefused):
        check_agent_key_store(other_main, allowed_names=KEYS)
    missing = {name: value for name, value in key_env.items() if name != "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE"}
    with pytest.raises(AgentRefused, match="not set"):
        child_environment("model", missing, key_names=KEYS)


def test_agents_root_must_not_overlap(tmp_path: Path) -> None:
    """에이전트 폴더가 저장소나 데이터 폴더와 겹치거나, 상대 경로거나, 홈 자신이면 거부한다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    environ = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data")}
    assert check_agents_root(tmp_path / "agents", environ) == Path(os.path.realpath(tmp_path / "agents"))
    repo = Path(__file__).resolve().parents[4]
    for bad in (repo / "agents", repo / "private" / "agents", tmp_path / "data" / "agents", tmp_path,
                tmp_path / "home"):
        with pytest.raises(AgentRefused):
            check_agents_root(bad, environ)
    with pytest.raises(AgentRefused):
        check_agents_root(Path("agents"), environ)


# ---- 설정과 명령줄


def test_settings_defaults_are_recommendations(tmp_path: Path) -> None:
    """파일이 없으면 처음 값(S69의 답과 11절의 추천, 3.4.1·3.4.2·2.6의 수)이다. 답에 따라 칸만 바꾸면 된다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    settings = load_settings(tmp_path / "agents.toml")
    assert (settings.weekly_new_candidates, settings.weekly_runs, settings.weekly_allocations) == (30, 35, 15)
    assert (settings.tools_stop, settings.tools_resume, settings.cards_stop, settings.cards_resume) == (60, 30, 40, 20)
    assert settings.items_per_run["collect"] == 75 and settings.reading_tier == "free"
    assert settings.sources == ("alpha_list", "arxiv") and settings.raw_keep_days is None
    assert settings.human_approval == "never" and settings.notify == "weekly"
    assert (settings.compute_hours_trading_night, settings.compute_hours_holiday) == (4.0, 12.0)
    path = tmp_path / "answered.toml"
    path.write_text('[choices]\nreading_tier = "paid"\nraw_keep_days = 30\nhuman_approval = "first_weeks"\n'
                    '[run.items]\ncollect = 10\n')
    changed = load_settings(path)
    assert changed.reading_tier == "paid" and changed.raw_keep_days == 30 and changed.human_approval == "first_weeks"
    assert changed.items_per_run["collect"] == 10
    assert changed.items_per_run["convert"] == 20


@pytest.mark.parametrize("text", ["[unknown]\nx = 1\n", "[weekly]\nrunz = 3\n", "[choices]\nnotify = \"loud\"\n",
                                  "[backlog]\ntools_stop = 10\ntools_resume = 20\n", "[weekly]\nruns = -1\n",
                                  "[choices]\ncompute_hours_holiday = 0\n", "[choices]\ncompute_hours_per_day = 2\n", "not toml [", "[run.items]\nx = 1\n",
                                  "x = " + "[" * 30_000])
def test_bad_settings_refuse(tmp_path: Path, text: str) -> None:
    """모르는 절이나 칸, 틀린 값, TOML이 아닌 파일(아주 깊게 겹친 괄호도)은 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    path = tmp_path / "agents.toml"
    path.write_text(text)
    with pytest.raises(AgentRefused):
        load_settings(path)


def test_stop_and_resume_commands(tmp_path: Path, capsys) -> None:
    """`stop`은 STOP을 만들고 `resume`은 지운다. 폴더가 틀리면 2로 끝난다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    environ = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_AGENTS_DIR": str(tmp_path / "agents")}
    assert main(["stop"], environ=environ) == EXIT_OK
    assert (tmp_path / "agents" / "control" / "STOP").exists()
    assert main(["resume"], environ=environ) == EXIT_OK
    assert not (tmp_path / "agents" / "control" / "STOP").exists()
    assert main(["stop"], environ={"HOME": str(tmp_path)}) == EXIT_REFUSED
    assert "not set" in capsys.readouterr().err


def test_does_not_import_forbidden_modules() -> None:
    """에이전트 패키지는 홀드아웃·확인 장부·계좌·매매·텔레그램·피드백·주문 모듈을 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    code = ("import sys, roboframework.agents, roboframework.agents.cli; "
            "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('roboframework'))))")
    loaded = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    forbidden = ("holdout", "confirmation", "accounts", "trading", "telegram", "feedback", "broker", "risk",
                 "policy_test", "catalog", "notify", "services")
    assert [name for name in loaded if any(part in name for part in forbidden)] == []


def test_unexpected_item_error_fails_only_that_item(paths: AgentPaths, tmp_path: Path) -> None:
    """할 일 하나가 낸 뜻밖의 예외는 그 할 일만 `failed`(`unexpected`, 예외 이름만)이고 다음 할 일로 간다. 세 번이면
    `given_up`이라 실행마다 다시 뽑혀 전체를 끝내지 않는다. 디스크 문제(`OSError`)는 여전히 실행을 끝낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = FakeTask("collect", FakeClient(), _items(2), failures={"item-0": KeyError("short_volume")})
    result = _runner(paths).run(task)
    assert result.reason is EndReason.IDLE
    lines = _lines(paths, "collect", 1, "items.jsonl")
    assert [(line["item_id"], line["status"], line["kind"], line["detail"]) for line in lines] == [
        ("item-0", "failed", "unexpected", "KeyError"), ("item-1", "done", None, None)]
    for _ in range(2):
        _runner(paths).run(task)
    _runner(paths).run(task)
    assert _lines(paths, "collect", 4, "items.jsonl")[0]["status"] == "given_up"
    disk = FakeTask("collect", FakeClient(), _items(2), failures={"item-0": OSError("disk full")})
    with pytest.raises(OSError):
        _runner(AgentPaths(tmp_path / "second")).run(disk)


def test_unexpected_streak_stops_and_file_errors_are_input(paths: AgentPaths) -> None:
    """뜻밖의 예외가 연속 다섯 번이면 `unexpected`로 멈춘다(코드 전체의 잘못으로 멀쩡한 할 일이 given_up이 되지
    않음). 사이에 다른 결과가 끼면 다시 센다. 할 일 안의 `AgentFileError`는 그 할 일의 `input` 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    items = _items(8)
    failures = {item.item_id: TypeError("bug") for item in items}
    failures["item-2"] = AgentFileError("card broken")
    result = _runner(paths).run(FakeTask("collect", FakeClient(), items, failures=failures))
    assert result.reason is EndReason.UNEXPECTED
    lines = _lines(paths, "collect", 1, "items.jsonl")
    assert [(line["item_id"], line["kind"]) for line in lines] == [
        ("item-0", "unexpected"), ("item-1", "unexpected"), ("item-2", "input"), ("item-3", "unexpected"),
        ("item-4", "unexpected"), ("item-5", "unexpected"), ("item-6", "unexpected"), ("item-7", "unexpected")]
    assert _result(paths, "collect", 1)["reason"] == "unexpected"


def test_given_up_items_are_shown_and_can_be_revived(paths: AgentPaths, tmp_path: Path, capsys) -> None:
    """세 번 실패해 given_up이 된 할 일은 `status`에 보이고, `revive`로 살리면 앞의 실패를 세지 않아 다음 실행이 다시
    고른다. given_up이 아닌 할 일은 살리지 못한다(3).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    task = FakeTask("collect", FakeClient(), _items(1), failures={"item-0": ItemFailure(FailureKind.SCHEMA, "bad")})
    for _ in range(4):
        _runner(paths).run(task)
    assert given_up_items(paths, "collect") == {"item-0": 3}
    assert agent_status(paths, AgentSettings(), now=NOW)["given_up"]["collect"] == {"item-0": 3}
    environ = {"HOME": str(tmp_path / "home"), "ROBOFRAMEWORK_AGENTS_DIR": str(paths.root)}
    assert main(["revive", "collect", "item-0"], environ=environ) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["after_run"] == 4
    assert given_up_items(paths, "collect") == {}
    assert agent_status(paths, AgentSettings(), now=NOW)["revived_broken"] == []
    # 살린 기록이 깨지면 살린 것을 없는 것으로 보고(다시 given_up), status에 드러낸다.
    revived = paths.runs_dir("collect") / REVIVED_FILE
    kept = revived.read_bytes()
    revived.write_bytes(b"{broken\n")
    status = agent_status(paths, AgentSettings(), now=NOW)
    assert status["revived_broken"] == ["collect"] and status["given_up"]["collect"] == {"item-0": 3}
    revived.write_bytes(kept)
    task.failures.clear()
    task.handled.clear()
    _runner(paths).run(task)
    assert task.handled and _lines(paths, "collect", 5, "items.jsonl")[0]["status"] == "done"
    assert main(["revive", "collect", "item-0"], environ=environ) == 3
    with pytest.raises(LookupError):
        revive_item(paths, "collect", "nothing", at=NOW)
