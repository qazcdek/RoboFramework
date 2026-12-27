"""밤의 코드 툴(19.8.1): 검사와 열과 제안의 차례, 시작 앞의 상태 보기, 다시 검사의 부탁, 코드 툴이 없는 밤.

자식(검사, 열, 실험 명령)은 모두 가짜다. 컨테이너도 실제 자료도 없다.

@doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
"""

import datetime as dt
import json
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from roboframework.agents import AgentPaths, AgentRefused, tool_column, tool_night
from roboframework.agents.actions import decide, stop
from roboframework.agents.cards import CardStatus, CardStore
from roboframework.agents.cli import main as agents_main
from roboframework.agents.convert import BASE_EXPERIMENT_NAME, follow_up
from roboframework.agents.execute import ChildResult, ExecutePlaces, ExecuteReport, execute_once
from roboframework.agents.proposals import Proposal, ProposalKind, ProposalQueue
from roboframework.agents.settings import AgentSettings, load_settings
from roboframework.agents.tool_check import EXIT_UNAVAILABLE
from roboframework.agents.tool_code import make_versions, read_runner_code
from roboframework.agents.tool_column import make_column
from roboframework.agents.tool_files import (
    ToolStatus,
    load_code_tool,
    read_records,
    recheck_requested,
    request_recheck,
    tool_status,
    write_record,
)
from roboframework.agents.tool_night import find_tool_parts
from roboframework.isolation import SandboxUnavailable

from .test_convert import FORMULA, HOLIDAYS, NIGHT, FakeExperiments, _card, paths, places  # noqa: F401
from .test_tool_check import CPU, IMAGE, MOMENTUM, FakeContainer, World, example
from .test_tool_column import last_closes, make_market

ON = AgentSettings(code_tools=True)
MINUTE = dt.timedelta(minutes=1)


class Night:
    """가짜 자식들과 움직이는 시계로 도는 제안 실행기의 자리.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """

    def __init__(self, paths: AgentPaths, places: ExecutePlaces) -> None:
        self.paths, self.places = paths, places
        self.world = World.__new__(World)
        self.world.paths = paths
        self.now = NIGHT
        self.log: list[tuple[str, ...]] = []
        self.argv: list[list[str]] = []
        self.files: list[dict[str, Any]] = []
        self.envs: list[Mapping[str, str]] = []
        # 툴마다의 답: 검사는 결과의 이름, 열은 상태의 이름. "unavailable"과 "crash"도 있다.
        self.checks: dict[str, str] = {}
        self.columns: dict[str, str] = {}
        self.cost = {"check": MINUTE, "column": 3 * MINUTE, "screen": 5 * MINUTE, "run": 5 * MINUTE}
        self.after: Callable[[tuple[str, ...]], None] = lambda job: None
        self.experiments = FakeExperiments(places)
        self.count = 0

    # 만들기

    def tool(self, card: str | None = None, *, state: CardStatus = CardStatus.TAKEN, result: str | None = None,
             image: str = IMAGE, days: int | None = None, **changes: Any) -> str:
        """코드 툴 하나와 그 카드. 부를 때마다 다른 코드이고 늦게 만든 것이다."""
        self.count += 1
        card = card or f"c-{self.count:016x}"
        tool_id = self.world.add(f"{MOMENTUM}# {self.count}\n", example(5), example(7), card_ids=[card],
                                 created_at=f"2027-01-0{1 + self.count // 60}T00:{self.count % 60:02d}:00+00:00", **changes)
        if CardStore(self.paths).read(card) is None:
            record = dict(_card(card))
            record["status"] = record["history"][-1]["status"] = str(state)
            CardStore(self.paths).create(record)
        if result is not None:
            self.judge(tool_id, result, image)
        return tool_id

    def judge(self, tool_id: str, result: str, image: str = IMAGE) -> None:
        """검사 기록 하나."""
        write_record(self.paths, tool_id, {
            "kind": "check", "result": result, "check_version": version(image),
            "tool_sha256": load_code_tool(self.paths, tool_id).tool_sha256})

    def screening(self, *tools: str, kind: ProposalKind = ProposalKind.SCREENING, agent: str = "convert",
                  part: Mapping[str, Any] | None = None, **changes: Any) -> int:
        """코드 툴을 쓰는 제안. 툴이 없으면 식이다."""
        parts = [part] if part else [{"name": "code_tool", "params": {"tool": tool, "example": 0}} for tool in tools] or [
            {"name": "formula", "params": {"text": FORMULA}}]
        target = {"name": "forward_return", "params": {"horizon_days": 20}}
        file: dict[str, Any] = {"format": "roboframework.screening", "format_version": 1, "target": target,
                                "alphas": parts, "make_pairs": False}
        if kind is ProposalKind.EXPERIMENT:
            file = {"format": "roboframework.experiment", "format_version": 1, "features": parts, "target": target,
                    "periods": {"training_days": 504, "validation_days": 63}}
        cards = [load(self.paths, tool)["card_ids"][0] for tool in tools]
        self.count += 1
        return ProposalQueue(self.paths).submit(agent, Proposal(
            kind=kind, file={**file, **changes}, reason=f"시험 {self.count}", proposed_by=f"agent.{agent}",
            submitted_at=NIGHT - dt.timedelta(days=1), card_ids=tuple(cards), tool_ids=tuple(tools)))

    # 돌리기

    def run(self, settings: AgentSettings = ON) -> ExecuteReport:
        """실행기 한 번."""
        self.log, self.argv, self.files, self.envs = [], [], [], []
        return execute_once(self.paths, settings, self.places, executor_env={"PATH": "/usr/bin"}, now=lambda: self.now,
                            holidays=HOLIDAYS, runner=self.child, tool_env={"TOOL": "1"})

    def child(self, argv: Sequence[str], env: Mapping[str, str], fds: Sequence[int], deadline: dt.datetime) -> ChildResult:
        """자식 하나."""
        argv = list(argv)
        self.argv.append(argv)
        self.envs.append(env)
        module, name = argv[2].rpartition(".")[2], argv[3]
        job = (("check", name) if module == "tool_check" else ("column", name, argv[4]) if module == "tool_column"
               else (name,))
        self.log.append(job)
        self.now += self.cost[job[0]]
        answer = {"check": self._check, "column": self._column}.get(job[0], self._experiment)(argv, env, fds, deadline)
        self.after(job)
        return answer

    def _check(self, argv: list[str], *rest: Any) -> ChildResult:
        result = self.checks.get(argv[3], "passed")
        if result == "unavailable":
            return ChildResult(EXIT_UNAVAILABLE)
        if result in ("crash", "refused"):
            return ChildResult(1 if result == "crash" else 2)
        self.judge(argv[3], result)
        status = tool_status(self.paths, argv[3], version(IMAGE))
        return ChildResult(0, output=json.dumps({"tool": argv[3], "status": status, "result": result, "reason": None}))

    def _column(self, argv: list[str], *rest: Any) -> ChildResult:
        status = self.columns.get(argv[3], "made")
        if status == "unavailable":
            return ChildResult(EXIT_UNAVAILABLE)
        if status in ("overrun", "memory"):
            return ChildResult(None, status)
        if status in ("crash", "refused", "killed"):
            return ChildResult({"crash": 1, "refused": 2, "killed": -9}[status])
        answer: dict[str, Any] = {"tool": argv[3], "example": int(argv[4]), "status": status, "reason": None, "start": 9}
        if status in ("failed", "broken"):
            reason = "timeout" if status == "failed" else f"broken_column:{'b' * 64}"
            return ChildResult(1, output=json.dumps({**answer, "status": "failed", "reason": reason}))
        if status == "made":
            answer["part"] = resolved(argv[3], int(argv[4]))
        return ChildResult(0, output=json.dumps(answer))

    def _experiment(self, argv: list[str], env: Mapping[str, str], fds: Any, deadline: dt.datetime) -> ChildResult:
        file = json.loads(Path(argv[4]).read_text())
        self.files.append(file)
        if argv[3] == "run" or file["alphas"][0]["name"] == "formula":
            return self.experiments(argv, env, fds, deadline)
        # 코드 툴의 검사: 진짜 검사처럼 후보의 열쇠에 파일의 SHA-256을 적지 않는다.
        folder = self.places.screening_dir / f"{len(list(self.places.screening_dir.iterdir())) + 1:06d}"
        folder.mkdir()
        params = {name: value for name, value in file["alphas"][0]["params"].items() if name != "sha256"}
        key = json.dumps({"feature": {"name": "tool_column", "params": params}, "horizon_days": 20}, sort_keys=True)
        (folder / "proposal.json").write_text(json.dumps({
            "reason": argv[argv.index("--reason") + 1], "quarter": "2027Q1",
            "candidates": [{"name": "base", "key": "{}"}, {"name": "tool_x", "key": key}]}))
        (folder / "result.json").write_text(json.dumps({"status": "succeeded", "result": {
            "candidates": [{"name": "tool_x", "power": {"t": 3.0}, "adjusted_power": {"t": 2.2}}]}}))
        (folder / "explorations.json").write_text(json.dumps({"explorations": [
            {"strong": [], "pool": ["tool_x"], "explored": [], "tested_count": 3}]}))
        return ChildResult(0)

    # 보기

    def mark(self, number: int, agent: str = "convert") -> dict[str, Any] | None:
        """처리 표시."""
        return ProposalQueue(self.paths).mark(agent, number)

    def card(self, tool_id: str) -> CardStatus:
        """그 툴의 카드의 상태."""
        card = CardStore(self.paths).read(load(self.paths, tool_id)["card_ids"][0])
        assert card is not None
        return card.status

    def result(self, report: ExecuteReport) -> dict[str, Any]:
        """실행 기록의 결과."""
        return json.loads((self.paths.runs_dir("execute") / f"{report.run:06d}" / "result.json").read_text())


def version(image: str) -> str:
    """그 이미지의 검사 판.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return make_versions(read_runner_code(), image, CPU).check


def load(paths: AgentPaths, tool_id: str) -> dict[str, Any]:
    """tool.json.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return json.loads((paths.tools_dir / tool_id / "tool.json").read_text())


def resolved(tool_id: str, number: int) -> dict[str, Any]:
    """가짜 열을 읽는 통계량.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    return {"name": "tool_column", "params": {"tool": tool_id, "key": f"{number + 1}" * 64, "sha256": "f" * 64, "window": 26}}


@pytest.fixture
def night(paths: AgentPaths, places: ExecutePlaces, monkeypatch: pytest.MonkeyPatch) -> Night:  # noqa: F811
    """시험마다 새 자리. 이미지와 CPU는 정해 둔 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    monkeypatch.setattr(tool_night, "image_id", lambda: IMAGE)
    monkeypatch.setattr(tool_night, "cpu_name", lambda: CPU)
    return Night(paths, places)


# 차례


def test_the_order_of_a_night(night: Night) -> None:
    """새 툴의 검사, 제안(쓰는 툴의 검사와 열, 그다음 검사 명령), 판이 바뀐 옛 합격 툴의 차례다. 옛 거절은 그대로 둔다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    old = "sha256:" + "b" * 64
    passed = night.tool(state=CardStatus.SCREENED, result="passed", image=old)
    fallen = night.tool(state=CardStatus.FAILED, result="rejected", image=old)
    used = night.tool(state=CardStatus.CONVERTED, result="passed", image=old)
    new, later = night.tool(), night.tool()
    night.checks[later] = "rejected"
    number = night.screening(used)
    report = night.run()
    assert night.log == [("check", new), ("check", later), ("check", used), ("column", used, "0"), ("screen",),
                         ("check", passed)]
    assert tool_status(night.paths, fallen, version(IMAGE)) is ToolStatus.REJECTED
    assert report.reason == "idle" and night.card(new) is CardStatus.TAKEN
    mark = night.mark(number)
    assert mark is not None and mark["state"] == "done" and mark["new_keys"] == 1
    assert mark["result"]["candidate"] == "tool_x" and mark["result"]["promising"] is True
    assert night.card(used) is CardStatus.SCREENED
    tools = night.result(report)["tools"]
    assert [item["tool"] for item in tools["checks"]] == [new, later, used, passed]
    assert tools["columns"] == [{"tool": used, "example": 0, "status": "made", "reason": None, "start": 9}]
    assert "unavailable" not in tools and night.result(report)["children"] == 1
    # 검사와 열의 자식에는 제안의 자식의 환경을 주지 않는다.
    assert [env == {"TOOL": "1"} for env in night.envs] == [True] * 4 + [False, True]
    column = night.argv[3]
    assert column[5:] == ["--data-dir", str(night.places.data_dir), "--settings", str(night.places.settings_file),
                          "--tool-columns-dir", str(night.places.journal_dir.parent / "tool_columns")]
    screen = night.argv[4]
    assert screen[-2:] == ["--tool-columns-dir", str(night.places.journal_dir.parent / "tool_columns")]
    assert night.files[0]["alphas"] == [resolved(used, 0)]
    # 제안의 파일은 그대로다.
    kept = ProposalQueue(night.paths).pending(night.now)
    assert kept == [] or all(find_tool_parts(item.proposal.file) for item in kept if item.proposal)


def test_new_tools_stop_after_half_an_hour(night: Night) -> None:
    """새 툴의 검사는 쓴 시간이 30분이 되면 새로 시작하지 않고 제안으로 간다. 남은 것은 제안 뒤에 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    tools = [night.tool() for _ in range(5)]
    night.cost["check"] = 10 * MINUTE
    night.screening()
    night.run()
    assert night.log == [*(("check", tool) for tool in tools[:3]), ("screen",), *(("check", tool) for tool in tools[3:])]


def test_only_the_current_tool_of_a_card_is_new(night: Night) -> None:
    """고친 툴이 있으면 앞 툴은 보지 않는다. 카드가 `taken`이 아니면 새 툴이 아니다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    first = night.tool("c-" + "1" * 16)
    second = night.tool("c-" + "1" * 16, repair_of=first)
    night.tool(state=CardStatus.READY)
    night.run()
    assert night.log == [("check", second)]


@pytest.mark.parametrize("choice", ["reject", "hold"])
def test_the_tool_of_a_rejected_or_held_card_is_not_checked(night: Night, choice: str) -> None:
    """사람이 거절하거나 보류한 카드의 툴은 새것도 옛것도 검사하지 않는다. 결정이 바뀌면 다시 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    new = night.tool()
    old = night.tool(state=CardStatus.SCREENED, result="passed", image="sha256:" + "b" * 64)
    for tool in (new, old):
        decide(night.paths, load(night.paths, tool)["card_ids"][0], choice, at=NIGHT, by="cli")
    report = night.run()
    assert night.log == [] and "tools" not in night.result(report)
    decide(night.paths, load(night.paths, new)["card_ids"][0], "approve", at=NIGHT, by="cli")
    night.run()
    assert night.log == [("check", new)]


def test_a_check_without_a_verdict_is_not_repeated_tonight(night: Night) -> None:
    """`over_time`인 툴은 이 밤에 다시 검사하지 않고, 그것을 쓰는 제안은 표시 없이 남는다. 다음 밤에 한 번 더 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED)
    night.checks[used] = "over_time"
    number = night.screening(used)
    formula = night.screening()
    report = night.run()
    assert night.log == [("check", used), ("screen",)] and night.mark(number) is None
    assert [(item.number, item.reason) for item in report.outcomes if item.state == "skipped"] == [
        (number, "tool_needs_check")]
    assert (night.mark(formula) or {})["state"] == "done"
    night.checks[used] = "passed"
    night.now = NIGHT + dt.timedelta(days=1)
    night.run()
    assert night.log == [("check", used), ("column", used, "0"), ("screen",)]


# 창


def test_nothing_starts_outside_the_window(night: Night) -> None:
    """계산 창 밖에서는 검사도 열도 띄우지 않는다. `STOP`이어도 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.tool()
    night.screening(used)
    night.now = NIGHT.replace(hour=20)
    assert night.run().reason == "outside_window" and night.log == []
    night.now = NIGHT
    stop(night.paths)
    assert night.run().reason == "stopped" and night.log == []


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (0, 51, []), (0, 49, ["check"]), (0, 35, ["check", "screen"]), (0, 25, ["check", "column", "screen", "screen"]),
])
def test_a_job_starts_only_if_its_estimate_fits(night: Night, hour: int, minute: int, expected: list[str]) -> None:
    """창이 01:00에 끝날 때 검사는 10분, 열은 30분, 검사 명령은 15분 앞에만 시작한다. 들지 않은 제안에는 표시가 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.tool()
    night.cost = {name: MINUTE for name in night.cost}
    number = night.screening(used)
    night.screening()
    night.now = (NIGHT + dt.timedelta(days=1)).replace(hour=hour, minute=minute)
    night.run()
    assert [job[0] for job in night.log] == expected
    assert (night.mark(number) is None) is ("column" not in expected)


def test_a_column_that_took_too_long_waits_for_the_next_window(night: Night) -> None:
    """열을 만드는 동안 창이 모자라게 되면 검사 명령을 시작하지 않고 표시 없이 남긴다. 열은 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    number = night.screening(used)
    night.now = (NIGHT + dt.timedelta(days=1)).replace(hour=0, minute=28)
    night.cost["column"] = 25 * MINUTE
    night.run()
    assert night.log == [("column", used, "0")] and night.mark(number) is None


@pytest.mark.parametrize("job", ["check", "column"])
def test_waiting_homework_and_stop_come_between_the_jobs(night: Night, job: str) -> None:
    """검사나 열 하나를 마칠 때마다 `STOP`과 기다리는 숙제를 보고 비킨다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    if job == "check":
        night.tool()
        night.tool()
        night.screening()
    else:
        used = night.tool(state=CardStatus.CONVERTED, result="passed")
        night.screening(used)
        night.screening(used, alphas=[{"name": "code_tool", "params": {"tool": used, "example": 1}}])

    def want(done: tuple[str, ...]) -> None:
        night.places.homework_wanted.write_text("")
        os.utime(night.places.homework_wanted, (night.now.timestamp(), night.now.timestamp()))

    night.after = want
    report = night.run()
    assert [done[0] for done in night.log] == [job] and report.reason == "homework_wanted"
    night.places.homework_wanted.unlink()
    night.after = lambda done: stop(night.paths)
    report = night.run()
    assert len(night.log) == 1 and report.reason == "stopped"


def test_a_waiting_retraining_goes_before_the_tools(night: Night) -> None:
    """다시 학습이 잠금을 기다리면 검사 하나를 마친 뒤 비킨다. 까닭은 남기지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    night.tool()
    night.tool()
    wanted = night.places.retrain_wanted

    def want(done: tuple[str, ...]) -> None:
        wanted.parent.mkdir(exist_ok=True)
        wanted.write_text("")
        os.utime(wanted, (night.now.timestamp(), night.now.timestamp()))

    night.after = want
    report = night.run()
    assert len(night.log) == 1 and report.reason in ("idle", "window_end")


# 상자가 없을 때


@pytest.mark.parametrize("where", ["image", "check", "column"])
def test_formulas_run_without_a_sandbox(night: Night, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """상자를 쓸 수 없으면 검사와 코드 툴이 든 제안만 그 밤에 건너뛰고 까닭을 남긴다. 식만 쓰는 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    if where != "column":
        new = night.tool()
        night.checks[new] = "unavailable"
        night.tool()
    night.columns[used] = "unavailable"
    if where == "image":
        def missing() -> str:
            raise SandboxUnavailable("docker is not there")

        monkeypatch.setattr(tool_night, "image_id", missing)
    number, formula = night.screening(used), night.screening()
    report = night.run()
    first = {"image": [], "check": ["check"], "column": ["column"]}[where]
    assert [job[0] for job in night.log] == [*first, "screen"]
    assert night.mark(number) is None and (night.mark(formula) or {})["state"] == "done"
    assert night.result(report)["tools"]["unavailable"]
    assert [item.reason for item in report.outcomes if item.number == number] == ["sandbox_unavailable"]
    assert len(read_records(night.paths, used)) == 1


# 시작 앞의 상태


def _fall(night: Night, tool_id: str) -> None:
    night.judge(tool_id, "rejected")


def _break(night: Night, tool_id: str) -> None:
    (night.paths.tools_dir / tool_id / "part.py").write_text("changed")


def _shake(night: Night, tool_id: str) -> None:
    write_record(night.paths, tool_id, {"kind": "column", "result": "unstable"})


def _drop(night: Night, tool_id: str) -> None:
    shutil.rmtree(night.paths.tools_dir / tool_id)


@pytest.mark.parametrize("change", [_fall, _break, _shake, _drop])
def test_a_tool_that_fell_after_the_proposal_starts_nothing(
    night: Night, change: Callable[[Night, str], None]
) -> None:
    """제안을 낸 뒤 툴이 떨어지거나 파일이 바뀌면 자식을 부르지 않고 `refused`로 닫는다. 카드는 `failed`이고, 뒤의 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    other = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    card = load(night.paths, used)["card_ids"][0]
    number, last = night.screening(used), night.screening()
    second = night.screening(other, kind=ProposalKind.EXPERIMENT)
    change(night, used)
    change(night, other)
    night.run()
    assert night.log == [("screen",)] and (night.mark(last) or {})["state"] == "done"
    # 돌지 않았으므로 한 주의 셈에 들지 않는다. 든 것은 식의 검사 하나다.
    usage = ProposalQueue(night.paths).week_usage(night.now)
    assert (usage.new_candidates, usage.runs) == (1, 0)
    for proposal in (number, second):
        mark = night.mark(proposal)
        assert mark is not None and (mark["state"], mark["reason"], mark["attempts"]) == (
            "refused", "tool_not_registered", 0)
    assert CardStore(night.paths).read(card).status is CardStatus.FAILED  # type: ignore[union-attr]


def test_cards_past_the_screening_stay(night: Night) -> None:
    """검사나 실험을 마친 카드는 툴이 새 판에서 떨어져도 그대로다. 카드가 바뀌는 것은 `converted`뿐이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    old = "sha256:" + "b" * 64
    states = (CardStatus.SCREENED, CardStatus.IN_EXPERIMENT)
    tools = [night.tool(state=state, result="passed", image=old) for state in states]
    waiting = night.tool(state=CardStatus.CONVERTED, result="passed", image=old)
    night.checks = {tool: "rejected" for tool in (*tools, waiting)}
    night.screening(waiting)
    night.run()
    assert night.log == [("check", waiting), *(("check", tool) for tool in tools)]
    assert [night.card(tool) for tool in (*tools, waiting)] == [*states, CardStatus.FAILED]


def test_an_unstable_column_closes_the_proposal(night: Night) -> None:
    """열을 만들다 `unstable`이 되면 그 제안을 같은 까닭으로 닫고 다음 제안으로 간다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = "unstable"
    number, _ = night.screening(used), night.screening()
    night.run()
    assert night.log == [("column", used, "0"), ("screen",)]
    assert (night.mark(number) or {})["reason"] == "tool_not_registered" and night.card(used) is CardStatus.FAILED


@pytest.mark.parametrize("how", ["failed", "overrun", "memory"])
def test_a_failed_column_is_tried_on_three_nights(night: Night, how: str) -> None:
    """열을 만들지 못한 것은 다시 할 수 있는 실패다. 한 밤에 한 번이고, 세 번째에 그 열을 쓰는 제안을 모두 닫는다. 툴은 그대로이고 뒤의 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = how
    number = night.screening(used)
    twin = night.screening(used)
    formula = night.screening()
    report = night.run()
    assert night.log == [("column", used, "0"), ("screen",)] and (night.mark(formula) or {})["state"] == "done"
    mark = night.mark(number)
    assert mark is not None and (mark["state"], mark["attempts"], mark["reason"]) == ("started", 1, "ToolColumnFailed")
    # 같은 열을 쓰는 다른 제안의 실패로는 세지 않는다.
    assert night.mark(twin) is None
    reason = {"failed": "timeout", "overrun": "killed:overrun", "memory": "killed:memory"}[how]
    assert night.result(report)["tools"]["columns"][0]["reason"] == reason
    night.now = NIGHT + dt.timedelta(days=1)
    night.run()
    assert night.log == [("column", used, "0")] and night.mark(twin) is None
    assert (night.mark(number) or {})["attempts"] == 2
    night.now = NIGHT + dt.timedelta(days=2)
    last = night.screening()
    night.run()
    assert night.log == [("column", used, "0"), ("screen",)] and (night.mark(last) or {})["state"] == "done"
    for proposal in (number, twin):
        mark = night.mark(proposal)
        assert mark is not None and (mark["state"], mark["reason"]) == ("refused", "column_failed")
    assert tool_status(night.paths, used, version(IMAGE)) is ToolStatus.REGISTERED
    assert night.card(used) is CardStatus.FAILED


MONDAY = NIGHT + dt.timedelta(days=5)


def _fail_twice(night: Night) -> str:
    used = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    night.columns[used] = "failed"
    night.screening(used, kind=ProposalKind.EXPERIMENT)
    for day in range(2):
        night.now = NIGHT + dt.timedelta(days=day)
        night.run()
    return used


def test_a_column_that_failed_three_times_closes_later_proposals_too(night: Night) -> None:
    """닫힌 열은 뒤에 낸 제안도 자식 없이 닫는다. 다른 설정값과 다른 종목군의 열은 따로 세고, 30일이 지나거나 계산 판이 바뀌면 다시 해 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = _fail_twice(night)
    night.now = MONDAY
    night.run()

    def later(**changes: Any) -> dict[str, Any]:
        number = night.screening(used, kind=ProposalKind.EXPERIMENT, **changes)
        night.run()
        return night.mark(number) or {}

    night.now = MONDAY + dt.timedelta(days=1)
    assert later()["reason"] == "column_failed" and night.log == []
    night.columns[used] = "made"
    assert later(features=[{"name": "code_tool", "params": {"tool": used, "example": 1}}])["state"] == "done"
    assert later(universe={"name": "top_trading_value", "params": {"size": 50, "days": 20}})["state"] == "done"
    night.now = NIGHT + dt.timedelta(days=30)  # 첫 실패(NIGHT의 3분 뒤)가 아직 30일이 되지 않았다
    assert later()["reason"] == "column_failed" and night.log == []
    night.now = MONDAY + dt.timedelta(days=29)  # 앞의 두 실패만 30일이 지났다
    assert later()["state"] == "done" and night.log == [("column", used, "0"), ("run",)]


def test_failures_are_counted_by_the_calculation(night: Night, monkeypatch: pytest.MonkeyPatch) -> None:
    """이미지가 바뀌면 새 열이라 실패를 처음부터 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = _fail_twice(night)
    night.now += dt.timedelta(days=1)
    night.run()
    image = "sha256:" + "c" * 64
    monkeypatch.setattr(tool_night, "image_id", lambda: image)
    night.judge(used, "passed", image)
    night.columns[used] = "made"
    number = night.screening(used, kind=ProposalKind.EXPERIMENT)
    night.run()
    assert (night.mark(number) or {})["state"] == "done"


def test_a_made_column_forgets_its_failures(night: Night) -> None:
    """만들어지면 앞의 실패를 잊는다. 실패가 없던 열은 아무것도 적지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = _fail_twice(night)
    night.columns[used] = "made"
    night.now += dt.timedelta(days=1)
    night.run()
    path = night.paths.runs_dir("execute") / "column_failures.jsonl"
    assert [json.loads(line)["reason"] for line in path.read_text().splitlines()] == ["timeout", "timeout", None]
    night.screening(used, kind=ProposalKind.EXPERIMENT, note=1)
    night.run()
    assert night.log == [("column", used, "0"), ("run",)] and len(path.read_text().splitlines()) == 3
    night.columns[used] = "failed"
    number = night.screening(used, kind=ProposalKind.EXPERIMENT, note=2)
    for day in range(2):
        night.now = MONDAY + dt.timedelta(days=day)
        night.run()
        assert (night.mark(number) or {})["state"] == "started"


def _window(day: int) -> list[dt.datetime]:
    """한 창에서 예약이 실행기를 부르는 네 때."""
    first = (NIGHT + dt.timedelta(days=day)).replace(hour=21, minute=5)
    return [first + dt.timedelta(hours=hour) for hour in range(4)]


@pytest.mark.parametrize("how", ["failed", "overrun"])
def test_one_window_is_one_failure_however_often_the_executor_runs(night: Night, how: str) -> None:
    """한 창에 네 번 불려도 실패한 열은 한 번 만들고 한 번만 센다. 창이 바뀌면 다시 만들고, 셋째 창에서 모두 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = how
    number, twin = night.screening(used), night.screening(used)
    for count, day in enumerate((0, 1), start=1):
        for turn, moment in enumerate(_window(day)):
            night.now = moment
            report = night.run()
            assert night.log == ([("column", used, "0")] if turn == 0 else [])
            mark = night.mark(number) or {}
            assert (mark["state"], mark["attempts"]) == ("started", count) and night.mark(twin) is None
            if turn:
                assert {item.reason for item in report.outcomes} == {"tool_failed_tonight"}
    night.now = _window(2)[0]
    night.run()
    assert [(night.mark(item) or {})["reason"] for item in (number, twin)] == ["column_failed"] * 2


def test_a_column_that_works_in_the_next_window_goes_on(night: Night) -> None:
    """바쁜 밤 하나는 제안을 닫지 않는다. 다음 창에 만들어지면 두 제안이 모두 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = "failed"
    numbers = [night.screening(used), night.screening(used)]
    for moment in _window(0):
        night.now = moment
        night.run()
    night.columns[used] = "made"
    night.now = _window(1)[0]
    night.run()
    assert [(night.mark(number) or {})["state"] for number in numbers] == ["done", "done"]


@pytest.mark.parametrize("how", ["crash", "killed"])
def test_an_end_without_an_answer_is_not_a_failure_of_the_column(night: Night, how: str) -> None:
    """답 없이 끝난 자식(시세를 못 엶, 디스크가 참, 우리 코드의 잘못)은 몇 밤이 지나도 세지 않고 표시도 바꾸지 않는다. 한 창에 한 번이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = how
    numbers = [night.screening(used), night.screening(used)]
    for day in (0, 1, 2, 5):
        for turn, moment in enumerate(_window(day)[:2]):
            night.now = moment
            report = night.run()
            assert night.log == ([("column", used, "0")] if turn == 0 else [])
            assert [night.mark(number) for number in numbers] == [None, None]
            assert [item.reason for item in report.outcomes] == ["tool_failed_tonight"] * 2
    night.columns[used] = "made"
    night.now = _window(6)[0]
    night.run()
    assert [(night.mark(number) or {})["state"] for number in numbers] == ["done", "done"]


def test_a_refused_start_is_tried_again_in_the_same_window(night: Night) -> None:
    """자식이 시작을 거절한 것(`STOP` 따위)은 남기지 않아, 같은 창의 다음 실행이 검사도 열도 다시 해 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    new = night.tool()
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.checks[new] = night.columns[used] = "refused"
    number = night.screening(used)
    night.run()
    assert night.log == [("check", new), ("column", used, "0")] and night.mark(number) is None
    night.checks[new], night.columns[used] = "passed", "made"
    night.run()
    assert night.log == [("check", new), ("column", used, "0"), ("screen",)]


@pytest.mark.parametrize("how", ["over_time", "crash"])
def test_a_tool_is_checked_once_in_a_window(night: Night, how: str) -> None:
    """한 창에 네 번 불려도 검사는 한 번이다. 새 툴도, 제안이 쓰는 툴도 같다. 다음 창에 다시 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    new, used = night.tool(), night.tool(state=CardStatus.CONVERTED)
    night.checks[new] = night.checks[used] = how
    number = night.screening(used)
    for day in (0, 1):
        for turn, moment in enumerate(_window(day)):
            night.now = moment
            report = night.run()
            assert night.log == ([("check", new), ("check", used)] if turn == 0 else [])
            assert night.mark(number) is None
            assert [item.reason for item in report.outcomes] == ["tool_needs_check"]


@pytest.mark.parametrize("how", ["line", "folder", "link", "closed", "read_only"])
def test_a_broken_list_of_checks_stops_only_the_checks(night: Night, how: str) -> None:
    """검사를 적은 파일을 믿을 수 없으면 검사만 멈춘다. 식의 제안과 합격한 툴의 열은 돌고, `over_time`은 한 밤에 한 번만 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    slow, used = night.tool(), night.tool(state=CardStatus.CONVERTED, result="passed")
    night.checks[slow] = "over_time"
    path = night.paths.runs_dir("execute") / "tool_checks.jsonl"
    night.now = _window(0)[0]
    night.run()
    assert night.log == [("check", slow)]
    kept = path.read_bytes()
    if how == "line":
        path.write_bytes(b"{oops\n" + kept)
    elif how in ("folder", "link"):
        path.unlink()
        path.mkdir() if how == "folder" else path.symlink_to(path.parent / "elsewhere")
    else:
        path.chmod(0o000 if how == "closed" else 0o400)
    fresh, formula, column, needs = night.tool(), night.screening(), night.screening(used), night.screening(slow)
    try:
        for moment in _window(0)[1:]:
            night.now = moment
            report = night.run()
            assert not [job for job in night.log if job[0] == "check"]
            assert night.result(report)["tools"]["unreadable"] == "tool_checks.jsonl"
            assert night.mark(needs) is None
        assert [(night.mark(number) or {})["state"] for number in (formula, column)] == ["done", "done"]
    finally:
        if how in ("closed", "read_only"):
            path.chmod(0o600)
    if how in ("folder", "link"):
        path.rmdir() if how == "folder" else path.unlink()
    path.write_bytes(kept)
    night.now = _window(1)[0]
    night.run()
    assert {("check", slow), ("check", fresh)} <= set(night.log)


def test_a_check_is_noted_before_it_starts(night: Night) -> None:
    """검사하던 실행기가 죽어도 같은 창에는 다시 검사하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    new = night.tool()
    child = night.child
    night.now = _window(0)[0]

    def die(*args: Any) -> ChildResult:
        raise KeyboardInterrupt

    night.child = die  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        night.run()
    night.child = child  # type: ignore[method-assign]
    night.run()
    assert night.log == []
    night.now = _window(1)[0]
    night.run()
    assert night.log == [("check", new)]


def test_a_check_without_a_sandbox_is_tried_again(night: Night) -> None:
    """상자가 없어 하지 못한 검사는 물러, 같은 창의 뒤 실행이 다시 한다. 마친 검사는 다시 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    new = night.tool()
    night.checks[new] = "unavailable"
    logs = []
    for moment in _window(0)[:3]:
        night.now = moment
        night.run()
        logs.append(list(night.log))
        night.checks[new] = "over_time"
    assert logs == [[("check", new)], [("check", new)], []]


def test_a_list_of_failures_that_cannot_be_written_makes_no_column(night: Night) -> None:
    """실패를 적을 수 없으면 열을 만들지 않고, 식의 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = _fail_twice(night)
    path = night.paths.runs_dir("execute") / "column_failures.jsonl"
    formula, number = night.screening(), night.screening(used)
    night.now = MONDAY
    path.chmod(0o400)
    path.with_name("tool_checks.jsonl").write_bytes(b"{oops\n{}\n")
    report = night.run()
    path.chmod(0o600)
    assert ("column", used, "0") not in night.log and night.mark(number) is None
    assert (night.mark(formula) or {})["state"] == "done"
    assert night.result(report)["tools"]["unreadable"] == "column_failures.jsonl, tool_checks.jsonl"


def test_a_broken_list_of_failures_makes_no_column(night: Night) -> None:
    """실패를 적은 파일을 읽을 수 없으면 창마다 한 번을 지킬 수 없어 열을 만들지 않는다. 쓰다 끊긴 끝줄은 버리고 잇는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = _fail_twice(night)
    path = night.paths.runs_dir("execute") / "column_failures.jsonl"
    whole = path.read_bytes()
    number = night.screening(used)
    night.now = MONDAY
    path.write_bytes(b"{oops\n" + whole)
    report = night.run()
    assert night.log == [] and night.mark(number) is None
    assert night.result(report)["tools"]["unreadable"] == "column_failures.jsonl"
    path.write_bytes(whole + b'{"tool": "')
    night.run()
    assert night.log == [("column", used, "0")] and (night.mark(number) or {})["reason"] == "column_failed"


def test_a_broken_file_closes_nothing(night: Night) -> None:
    """앞선 열 파일이 깨진 것은 세지 않는다. 몇 밤이 지나도 제안은 표시 없이 남고, 파일을 고치면 이어진다. 식의 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.columns[used] = "broken"
    numbers = [night.screening(used), night.screening(used)]
    for day in range(4):
        night.now = NIGHT + dt.timedelta(days=day)
        night.screening()
        report = night.run()
        assert night.log == [("column", used, "0"), ("screen",)]
        assert [night.mark(number) for number in numbers] == [None, None]
        skipped = [item for item in report.outcomes if item.state == "skipped"]
        assert [(item.number, item.reason) for item in skipped] == [(number, "broken_column") for number in numbers]
        assert night.result(report)["tools"]["columns"][0]["reason"] == f"broken_column:{'b' * 64}"
    night.columns[used] = "made"
    night.now = MONDAY
    night.run()
    assert [(night.mark(number) or {})["state"] for number in numbers] == ["done", "done"]


def test_a_recorded_attempt_is_closed_without_a_column(night: Night) -> None:
    """앞 실행이 기록을 남기고 죽었으면 열을 만들지 않고 그 결과로 닫는다. 그 뒤 툴이 떨어졌어도 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    number = night.screening(used)

    def die(job: tuple[str, ...]) -> None:
        if job == ("screen",):
            raise KeyboardInterrupt

    night.after = die
    with pytest.raises(KeyboardInterrupt):
        night.run()
    assert (night.mark(number) or {})["state"] == "started"
    night.after = lambda job: None
    _fall(night, used)
    night.run()
    assert night.log == [] and (night.mark(number) or {})["state"] == "done"


# 열의 자리


def test_an_experiment_names_its_universe_and_shares_columns(night: Night) -> None:
    """실험의 열은 그 파일의 종목군으로 만든다. 같은 밤의 같은 열은 다시 부르지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    universe = {"name": "top_trading_value", "params": {"size": 50, "days": 20}}
    for reason in range(2):
        night.screening(used, kind=ProposalKind.EXPERIMENT, universe=universe, note=reason)
    night.run()
    assert night.log == [("column", used, "0"), ("run",), ("run",)]
    assert json.loads(night.argv[0][night.argv[0].index("--universe") + 1]) == universe
    assert all(file["features"] == [resolved(used, 0)] for file in night.files)


def test_the_quarter_of_the_column_is_remembered(night: Night) -> None:
    """분기를 넘긴 뒤의 제안은 앞 분기에 만든 열을 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    for reason in range(2):
        night.screening(used, kind=ProposalKind.EXPERIMENT, note=reason)
    night.now = dt.datetime(2027, 3, 31, 23, 52, tzinfo=NIGHT.tzinfo)
    night.run()
    assert night.log == [("column", used, "0"), ("run",), ("column", used, "0"), ("run",)]


def test_a_column_named_by_its_file_is_made_again(night: Night) -> None:
    """이미 푼 꼴로 적은 제안도 열 파일의 머리에서 툴과 설정값을 찾아 지금 자료로 다시 만든다. 머리가 없으면 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    folder = night.places.tool_columns_dir
    folder.mkdir()
    header = {"format": "roboframework.tool-column", "tool": used, "params": {"days": 7}}
    (folder / f"{'d' * 64}.jsonl").write_text(json.dumps(header) + "\n")
    part = {"name": "tool_column", "params": {"tool": used, "key": "2" * 64, "sha256": "d" * 64, "window": 28}}
    night.screening(used, kind=ProposalKind.EXPERIMENT, part=part)
    night.run()
    assert night.log == [("column", used, "1"), ("run",)] and night.files[0]["features"] == [resolved(used, 1)]
    for sha256 in ("e" * 64, "../secret"):
        lost = {**part, "params": {**part["params"], "sha256": sha256}}
        number = night.screening(used, kind=ProposalKind.EXPERIMENT, part=lost)
        night.run()
        assert night.log == [] and (night.mark(number) or {})["state"] == "refused"


@pytest.mark.parametrize("params", [
    {"example": 2}, {"example": -1}, {"example": True}, {"example": "0"}, {}, {"example": 0, "more": 1}, {"tool": 3}])
def test_a_wrong_place_is_refused(night: Night, params: dict[str, Any]) -> None:
    """없는 설정값이나 틀린 꼴은 자식을 부르지 않고 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    number = night.screening(used, part={"name": "code_tool", "params": {"tool": used, **params}})
    night.run()
    assert night.log == [] and (night.mark(number) or {})["reason"] == "tool_not_registered"


def test_the_real_column_command_understands_the_executor(
    night: Night, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """실행기가 만든 인자를 진짜 명령이 읽고, 그 답을 실행기가 읽는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    real = make_column
    monkeypatch.setattr(tool_column, "image_id", lambda: IMAGE)
    monkeypatch.setattr(tool_column, "cpu_name", lambda: CPU)
    monkeypatch.setattr(tool_column, "open_market", lambda *args: make_market(40))
    monkeypatch.setattr(tool_column, "make_column", lambda *args, **named: real(
        *args, **named, open_container=lambda spec: FakeContainer(last_closes)))

    def column(argv: list[str], *rest: Any) -> ChildResult:
        capsys.readouterr()
        code = tool_column.main(argv[3:], environ={
            "ROBOFRAMEWORK_AGENTS_DIR": str(night.paths.root), "HOME": str(night.paths.root.parent)})
        return ChildResult(code, output=capsys.readouterr().out)

    monkeypatch.setattr(night, "_column", column)
    used = night.tool(state=CardStatus.IN_EXPERIMENT, result="passed")
    universe = {"name": "top_trading_value", "params": {"size": 2, "days": 3}}
    night.screening(used, kind=ProposalKind.EXPERIMENT, universe=universe)
    night.run()
    assert night.log == [("column", used, "0"), ("run",)]
    params = night.files[0]["features"][0]["params"]
    assert (night.places.tool_columns_dir / f"{params['sha256']}.jsonl").is_file() and params["tool"] == used


# 다시 검사


def test_a_person_can_ask_for_one_more_check(
    night: Night, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`tools recheck`는 부탁만 적고, 다음 창에서 한 번 검사한다. 또 떨어지면 부탁 없이는 다시 하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    fallen = night.tool(state=CardStatus.FAILED, result="rejected")
    environ = {"ROBOFRAMEWORK_AGENTS_DIR": str(night.paths.root), "HOME": str(night.paths.root.parent)}
    night.run()
    assert night.log == []
    assert agents_main(["tools", "recheck", fallen], environ=environ) == 0
    assert json.loads(capsys.readouterr().out)["tool_id"] == fallen and night.log == []
    night.checks[fallen] = "over_time"
    night.run()
    assert night.log == [("check", fallen)]
    # 판정이 없었으니 다음 밤에 잇는다. 같은 밤에 또 부탁해도 그 밤에는 하지 않는다.
    night.checks[fallen] = "rejected"
    night.run()
    assert night.log == []
    night.now = NIGHT + dt.timedelta(days=1)
    night.run()
    assert night.log == [("check", fallen)]
    night.now = NIGHT + dt.timedelta(days=2)
    night.run()
    assert night.log == [] and tool_status(night.paths, fallen, version(IMAGE)) is ToolStatus.REJECTED
    assert agents_main(["tools", "recheck", fallen], environ=environ) == 0
    night.checks[fallen] = "passed"
    night.run()
    assert night.log == [("check", fallen)] and night.card(fallen) is CardStatus.FAILED
    assert tool_status(night.paths, fallen, version(IMAGE)) is ToolStatus.REGISTERED
    assert agents_main(["tools", "recheck", fallen], environ=environ) == 2
    assert agents_main(["tools", "recheck", "0" * 64], environ=environ) == 3
    assert agents_main(["tools", "recheck", "../x"], environ=environ) == 2


def test_asked_tools_come_after_the_proposals_and_before_the_old_ones(night: Night) -> None:
    """사람이 부탁한 툴은 집은 카드의 것이어도 제안 뒤이고, 남은 새 툴 다음, 판이 바뀐 옛 툴 앞이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    old = night.tool(state=CardStatus.SCREENED, result="passed", image="sha256:" + "b" * 64)
    taken = night.tool(result="rejected")
    closed = night.tool(state=CardStatus.FAILED, result="rejected")
    news = [night.tool() for _ in range(2)]
    for tool in (taken, closed):
        request_recheck(night.paths, tool, at=NIGHT)
    night.cost["check"] = 30 * MINUTE
    night.screening()
    night.run()
    assert night.log == [("check", news[0]), ("screen",), ("check", news[1]), ("check", taken), ("check", closed),
                         ("check", old)]


def test_only_a_rejected_tool_can_be_asked_for(night: Night) -> None:
    """`unstable`과 `broken`, 검사를 기다리는 툴은 부탁할 수 없다. 깨진 부탁은 없는 것으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    waiting = night.tool()
    shaken, broken = night.tool(result="rejected"), night.tool(result="rejected")
    _shake(night, shaken)
    _break(night, broken)
    for tool in (waiting, shaken, broken):
        with pytest.raises(AgentRefused):
            request_recheck(night.paths, tool, at=NIGHT)
    fallen = night.tool(state=CardStatus.FAILED, result="rejected")
    request_recheck(night.paths, fallen, at=NIGHT)
    records = read_records(night.paths, fallen)
    path = night.paths.recheck_dir / f"{fallen}.json"
    content = json.loads(path.read_text())
    assert recheck_requested(night.paths, fallen, records)
    for change in ({"records": 0}, {"records": 2}, {"records": True}, {"tool_id": waiting}, {"format": "x"}):
        path.write_text(json.dumps({**content, **change}))
        assert not recheck_requested(night.paths, fallen, records)
    path.write_text("{")
    assert not recheck_requested(night.paths, fallen, records)


# 코드 툴이 없는 밤


def test_nights_without_code_tools_are_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """코드 툴이 없으면 설정을 켜든 끄든 부르는 명령, 환경, 실행 기록, 처리 표시가 같고 docker에 묻지도 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    def refuse() -> str:
        raise AssertionError("docker was asked")

    monkeypatch.setattr(tool_night, "image_id", refuse)
    seen = []
    folder = tmp_path / "same"
    for settings in (AgentSettings(), ON):
        folder.mkdir()
        night = Night(paths.__wrapped__(folder), places.__wrapped__(folder))
        for kind in (ProposalKind.SCREENING, ProposalKind.EXPERIMENT, ProposalKind.SCREENING):
            night.screening(kind=kind)
        report = night.run(settings)
        assert [job[0] for job in night.log] == ["screen", "screen", "run"] and "code_tool" not in str(night.files)
        assert not any("--tool-columns-dir" in argv for argv in night.argv)
        argv = [[part for part in argv if "roboframework-proposal-" not in part] for argv in night.argv]
        written = {str(path.relative_to(folder)): path.read_text() for path in sorted(folder.rglob("*"))
                   if path.is_file() and path.parent.name != "locks"}
        assert set(json.loads(written[f"agents/runs/execute/{report.run:06d}/result.json"])) == {
            "reason", "finished_at", "children", "synced", "holiday"}
        seen.append((argv, night.envs, night.files, report, written))
        shutil.rmtree(folder)
    assert seen[0] == seen[1]


def test_code_tools_are_off_at_first(night: Night, tmp_path: Path) -> None:
    """설정의 처음 값은 끔이다. 끄면 검사도 열도 하지 않고, 코드 툴이 든 제안은 표시 없이 남고, 다른 제안은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.tool()
    number = night.screening(used)
    night.screening()
    report = night.run(AgentSettings())
    assert night.log == [("screen",)] and night.mark(number) is None
    assert [item.reason for item in report.outcomes if item.number == number] == ["code_tools_off"]
    file = tmp_path / "agents.toml"
    assert load_settings(file).code_tools is False
    file.write_text("[enable]\ncode_tools = true\n")
    assert load_settings(file).code_tools is True
    file.write_text("[enable]\ncode_tools = 1\n")
    with pytest.raises(AgentRefused):
        load_settings(file)


def test_a_promising_tool_goes_into_the_base_experiment(night: Night) -> None:
    """검사가 쓸 만하다고 본 코드 툴은 같은 꼴로 바탕 실험에 더해 실험 제안이 되고, 그 실험에도 열이 간다.

    @doc: knowledge/semantic/design/EngineAgents.md#1910-구현-단계와-시험
    """
    used = night.tool(state=CardStatus.CONVERTED, result="passed")
    night.screening(used)
    night.run()
    (night.paths.root / "convert").mkdir()
    base = {"format": "roboframework.experiment", "format_version": 1, "features": [], "periods": {"training_days": 504},
            "target": {"name": "forward_return", "params": {"horizon_days": 20}}}
    (night.paths.root / "convert" / BASE_EXPERIMENT_NAME).write_text(json.dumps(base))
    assert follow_up(night.paths, night.now)["experiments"] == [2]
    assert night.card(used) is CardStatus.IN_EXPERIMENT
    night.run()
    assert night.log == [("column", used, "0"), ("run",)] and night.files[0]["features"] == [resolved(used, 0)]
