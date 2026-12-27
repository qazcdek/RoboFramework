"""9단계의 시험: 변환(카드 → 툴과 검사 제안 → 실험 제안)과 제안 실행기(창, 지문, 다시 하지 않음, 메모리와 시간),
가짜 LLM과 가짜 실험 명령으로 카드 → 제안 → 거르기 → 시도 → 일지까지 한 번 돈다.

@doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
"""

import datetime as dt
import fcntl
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import (
    AgentPaths,
    AgentSettings,
    CardStatus,
    CardStore,
    prepare_folders,
)
from roboframework.agents.actions import decide
from roboframework.agents.cards import new_card_record
from roboframework.agents.collect import formula_key
from roboframework.agents.convert import (
    BASE_EXPERIMENT_NAME,
    CONVERT_CALLER,
    REPAIR_CALLER,
    SYSTEM_TEXT,
    convert_once,
    convert_proposals,
    follow_up,
    screening_file,
    tool_id_for,
)
from roboframework.agents.execute import (
    CHILD_FIXED_ENV,
    CLOSED_FILE,
    ChildResult,
    ExecutePlaces,
    SubprocessExecutor,
    Terminated,
    clean_scratch,
    execute_once,
    run_child,
    screened_symbols,
)
from roboframework.agents.formula_check import check_formula
from roboframework.agents.grammar import FORMULA_GRAMMAR
from roboframework.agents.journal import card_journal
from roboframework.agents.proposals import Proposal, ProposalKind, ProposalQueue
from roboframework.agents.schedule import (
    HOMEWORK_LOCK_NAME,
    compute_window,
    fits,
    quiet_hours,
)
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, Usage
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 6, 21, 30, tzinfo=KST)  # 수요일, 개장일 밤의 창
HOLIDAYS = {2027: frozenset({dt.date(2027, 2, 8)})}
CARD = "c-" + "a" * 16
FORMULA = "-ts_max(returns, 20)"


class ScriptLLM(LLMClient):
    """정해 둔 답을 차례로 돌려주고 받은 메시지를 남기는 가짜 LLM(무료).

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """

    model = "fake-free"

    def __init__(self, answers: Sequence[Mapping[str, object] | str]) -> None:
        self.answers = list(answers)
        self.sent: list[list[str]] = []

    @property
    def tier(self) -> LLMTier:
        return LLMTier.FREE

    def _complete(self, messages, max_output_tokens, options):
        self.sent.append([message.content for message in messages])
        answer = self.answers.pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return Completion(text=text, usage=Usage(input_tokens=10, output_tokens=5), model=self.model,
                          cost_krw=Decimal(1), total_cost_krw=Decimal(1))


class ZeroSpend:
    """쓴 원화가 늘 0인 비용 기록.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


class FakeExperiments:
    """`python -m roboframework.experiments screen|run`을 흉내 내는 가짜 자식. 받은 인자와 환경을 남기고, 지문이 든
    이유로 기록 폴더에 시도를 적는다. mode로 실패·끊김을 흉내 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """

    def __init__(self, places: ExecutePlaces, mode: str = "ok", promising: bool = True) -> None:
        self.places = places
        self.mode = mode
        self.promising = promising
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv, env, fds, deadline) -> ChildResult:
        argv = list(argv)
        self.calls.append((argv, dict(env)))
        command, file = argv[3], json.loads(Path(argv[4]).read_text())
        reason = argv[argv.index("--reason") + 1]
        folder = self.places.screening_dir if command == "screen" else self.places.journal_dir
        number = len([path for path in folder.iterdir()]) + 1 if folder.exists() else 1
        entry = folder / f"{number:06d}"
        entry.mkdir(parents=True)
        if command == "screen":
            text = file["alphas"][0]["params"]["text"]
            key = formula_key(check_formula(text).canonical, file["target"]["params"]["horizon_days"])
            (entry / "proposal.json").write_text(json.dumps({
                "reason": reason, "quarter": "2027Q1", "candidates": [{"name": "formula_x", "key": key,
                                                                      "is_base": False}]}))
        else:
            (entry / "proposal.json").write_text(json.dumps({"reason": reason, "quarter": "2027Q1",
                                                             "experiment_id": "e" * 64}))
        if self.mode == "killed":
            return ChildResult(None, "memory", 10)
        status = "failed" if self.mode == "failed" else "succeeded"
        result = {"status": status, "result": None if status == "failed" else (
            {"candidates": [{"name": "formula_x", "power": {"t": 2.5}, "adjusted_power": {"t": 2.1}}]}
            if command == "screen" else {"comparison": {"adjusted_sharpe": 0.4}})}
        (entry / "result.json").write_text(json.dumps(result))
        if command == "screen" and status == "succeeded":
            (entry / "explorations.json").write_text(json.dumps({"explorations": [
                {"strong": [], "pool": ["formula_x"] if self.promising else [], "explored": [],
                 "tested_count": 7}]}))
        return ChildResult(1 if status == "failed" else 0)


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더와 식 카드 하나.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    CardStore(result).create(_card(CARD))
    return result


@pytest.fixture
def places(tmp_path: Path) -> ExecutePlaces:
    """시험의 시세·기록·검사 기록·연구 설정의 자리.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    for name in ("data", "research/journal", "research/screenings", "research/homework"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "research/homework/compute.lock").write_text("")
    (tmp_path / "settings.json").write_text("{}")
    return ExecutePlaces(tmp_path / "data", tmp_path / "research/journal", tmp_path / "research/screenings",
                         tmp_path / "settings.json")


def _card(card_id: str, *, direction: str = "lower_better", formula: str = FORMULA) -> dict:
    check = check_formula(formula)
    fields = {"title": "복권 성향", "idea": "한 달에 하루 크게 오른 종목은 그 뒤 덜 오른다.", "category": "rank",
              "data_needed": ["daily_bars"], "evidence": "other_market_tested", "horizon_days": 20,
              "direction": direction, "direction_written": "higher_better",
              "calculation": {"kind": "formula", "formula": check.canonical, "written": formula, "sign": check.sign,
                              "notes": ""},
              "source": {"kind": "alpha_list", "id": "C1", "url": None}}
    return new_card_record(card_id, CardStatus.READY, NIGHT - dt.timedelta(days=1), "collect", fields)


def _answer(formula: str = FORMULA, direction: str = "higher_better") -> dict:
    return {"formula": formula, "horizon_days": 20, "direction": direction}


def _clock(moment: dt.datetime):
    return lambda: moment


def _execute(paths: AgentPaths, places: ExecutePlaces, runner, moment: dt.datetime = NIGHT,
             settings: AgentSettings | None = None):
    return execute_once(paths, settings or AgentSettings(), places, executor_env={"PATH": "/usr/bin"},
                        now=_clock(moment), holidays=HOLIDAYS, runner=runner)


def test_card_to_screening_to_experiment_to_journal(paths: AgentPaths, places: ExecutePlaces) -> None:
    """끝에서 끝으로: 변환이 카드를 집어 툴과 검사 제안을 쓰고(converted), 제안 실행기가 창 안에서 `screen`을 자식으로
    부르며(정해진 인자, GPU 없음), 결과의 허락한 칸이 처리 표시와 카드의 일지에 이어지고(screened), 검사가 쓸 만하다고
    본 것만 바탕 실험에 더해 실험 제안을 내며(in_experiment), 그 `run`의 결과도 일지에 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    llm = ScriptLLM([_answer()])
    _, run = convert_once(llm, ZeroSpend(), paths, AgentSettings(), screening_dir=places.screening_dir,
                             now=_clock(NIGHT - dt.timedelta(hours=3)))
    assert str(run.reason) == "idle" and run.counts.get("done") == 1
    assert CardStore(paths).read(CARD).status is CardStatus.CONVERTED
    tool_id = tool_id_for(check_formula(FORMULA).canonical, 20)
    tool = json.loads((paths.tools_dir / tool_id / "tool.json").read_text())
    assert tool["direction"] == "lower_better" and tool["origin"] == "llm"  # 다른 방향을 내도 카드의 것
    assert FORMULA_GRAMMAR in SYSTEM_TEXT and CARD not in llm.sent[0][0]
    fake = FakeExperiments(places)
    report = _execute(paths, places, fake)
    assert report.run == 1 and [call[0][3] for call in fake.calls] == ["screen"]
    argv, env = fake.calls[0]
    assert "--early-start" not in argv and not any("holdout" in part or "confirm" in part for part in argv)
    assert all(env[name] == value for name, value in CHILD_FIXED_ENV.items())
    assert CardStore(paths).read(CARD).status is CardStatus.SCREENED
    mark = ProposalQueue(paths).mark("convert", 1)
    assert mark["state"] == "done" and mark["result"]["promising"] is True and mark["result"]["adjusted_t"] == 2.1
    (paths.root / "convert").mkdir()
    base = {"format": "roboframework.experiment", "format_version": 1, "features": [], "training_days": 504,
            "target": {"name": "forward_return", "params": {"horizon_days": 20}}}
    (paths.root / "convert" / BASE_EXPERIMENT_NAME).write_text(json.dumps(base))
    assert follow_up(paths, NIGHT)["experiments"] == [2]
    assert CardStore(paths).read(CARD).status is CardStatus.IN_EXPERIMENT
    assert follow_up(paths, NIGHT)["experiments"] == []  # 한 번만
    _execute(paths, places, fake, NIGHT + dt.timedelta(minutes=30))
    assert [call[0][3] for call in fake.calls] == ["screen", "run"]
    journal = card_journal(paths, CARD)
    results = [proposal["mark"]["result"] for proposal in journal["proposals"]]
    assert results[0]["kind"] == "screening" and results[1] == {
        "kind": "experiment", "attempt": 1, "status": "succeeded", "quarter": "2027Q1", "experiment_id": "e" * 64,
        "adjusted_sharpe": 0.4, "summary": "attempt 1"}
    assert [entry["status"] for entry in journal["history"]] == ["ready", "taken", "converted", "screened",
                                                                 "in_experiment"]
    assert journal["runs"][-1]["agent"] == "convert"


def test_not_promising_gets_no_experiment(paths: AgentPaths, places: ExecutePlaces) -> None:
    """검사가 쓸 만하다고 보지 않은 툴(강한 알파, 풀, 탐색 어느 것도 아님)에는 실험을 제안하지 않는다(거르기를
    거친 뒤에만 비싼 시도).

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    _execute(paths, places, FakeExperiments(places, promising=False))
    (paths.root / "convert").mkdir()
    (paths.root / "convert" / BASE_EXPERIMENT_NAME).write_text(json.dumps(
        {"format": "roboframework.experiment", "features": [], "training_days": 504,
         "target": {"name": "forward_return", "params": {"horizon_days": 20}}}))
    assert follow_up(paths, NIGHT)["experiments"] == []
    assert CardStore(paths).read(CARD).status is CardStatus.SCREENED


def test_repair_once_then_card_formula(paths: AgentPaths) -> None:
    """식 검사에 걸리면 고정한 글로 한 번만 다시 묻고(`agent.convert.repair`), 그래도 걸리면 카드의 식을 쓴다.
    다시 묻는 글에는 답의 원문 대신 정리한 값과 고정한 글만 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    llm = ScriptLLM([_answer("delta(close, 1)"), _answer("rank(delta(close, 1) / delay(close, 1))")])
    convert_once(llm, ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    tool = json.loads(next(paths.tools_dir.glob("*/tool.json")).read_text())
    assert tool["origin"] == "repair" and tool["changed"] is True and len(llm.sent) == 2
    assert "가격이나 거래량의 크기" in llm.sent[1][-1]
    calls = [json.loads(line)["caller"] for line in
             (paths.runs_dir("convert") / "000001" / "calls.jsonl").read_text().splitlines()]
    assert calls == [CONVERT_CALLER, REPAIR_CALLER]
    other = "c-" + "b" * 16
    CardStore(paths).create(_card(other))
    bad = ScriptLLM([_answer("sign(volume)"), "not json"])
    convert_once(bad, ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    tools = [json.loads(path.read_text()) for path in paths.tools_dir.glob("*/tool.json")]
    assert [tool["origin"] for tool in tools if other in tool["card_ids"]] == ["card"]
    assert CardStore(paths).read(other).status is CardStatus.CONVERTED
    half = "c-" + "f" * 16
    half_formula = "rank(volume / delay(volume, 5))"
    CardStore(paths).create(_card(half, formula=half_formula))
    (paths.tools_dir / tool_id_for(check_formula(half_formula).canonical, 20)).mkdir()  # 툴 파일을 쓰기 전에 죽음
    _, run = convert_once(ScriptLLM([_answer(half_formula)]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    assert run.counts.get("done") == 1 and CardStore(paths).read(half).status is CardStatus.CONVERTED
    same = "c-" + "e" * 16
    CardStore(paths).create(_card(same))
    _, run = convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    assert run.counts.get("same_tool") == 1 and CardStore(paths).read(same).status is CardStatus.FAILED


def test_code_cards_and_rejected_cards_are_not_taken(paths: AgentPaths) -> None:
    """코드가 필요한 카드는 집지 않고(8단계 뒤), 사람이 거절한 카드도 집지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    decide(paths, CARD, "reject", at=NIGHT, by="cli")
    code = "c-" + "c" * 16
    record = _card(code)
    record["calculation"] = {"kind": "code_needed", "formula": None, "written": None, "sign": None, "notes": "x"}
    CardStore(paths).create(record)
    llm = ScriptLLM([])
    _, run = convert_once(llm, ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    assert str(run.reason) == "idle" and llm.sent == []
    assert CardStore(paths).read(code).status is CardStatus.READY


def test_never_runs_the_same_attempt_twice(paths: AgentPaths, places: ExecutePlaces) -> None:
    """끊긴 시도(기록에 결과가 없음)는 사람에게 남기고 다시 돌리지 않는다. 실패로 적힌 시도는 바로 failed로 닫고
    다시 돌리지 않는다. 돌았는데 표시를 쓰기 전에 죽은 것은 기록에서 앞 결과를 읽어 done으로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    killed = FakeExperiments(places, mode="killed")
    first = _execute(paths, places, killed)
    assert {outcome.state for outcome in first.outcomes} == {"left_for_person"}
    _execute(paths, places, killed, NIGHT + dt.timedelta(minutes=20))
    assert len(killed.calls) == 1 and ProposalQueue(paths).mark("convert", 1)["state"] == "started"
    other = "c-" + "d" * 16
    CardStore(paths).create(_card(other, formula="rank(close / delay(close, 5))"))
    convert_once(ScriptLLM([_answer("rank(close / delay(close, 5))")]), ZeroSpend(), paths, AgentSettings(),
                 now=_clock(NIGHT))
    failing = FakeExperiments(places, mode="failed")
    _execute(paths, places, failing, NIGHT + dt.timedelta(minutes=40))
    _execute(paths, places, failing, NIGHT + dt.timedelta(minutes=60))
    assert len(failing.calls) == 1 and ProposalQueue(paths).mark("convert", 2)["state"] == "failed"
    assert CardStore(paths).read(other).status is CardStatus.FAILED


def test_resumed_after_a_crash_reads_the_recorded_result(paths: AgentPaths, places: ExecutePlaces) -> None:
    """자식은 끝까지 돌아 기록에 성공이 있는데 실행기가 done을 쓰기 전에 죽었으면(started로 남음), 다시 돌리지 않고
    기록의 결과로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    fake = FakeExperiments(places)
    proposal = ProposalQueue(paths).pending()[0].proposal
    from roboframework.agents.execute import command_for

    file = places.screening_dir.parent / "file.json"
    file.write_text(json.dumps(dict(proposal.file)))
    fake(command_for(proposal, file, places), {}, (), NIGHT)
    ProposalQueue(paths).write_mark("convert", 1, "started", at=NIGHT, kind="screening", new_keys=1)
    calls = len(fake.calls)
    report = _execute(paths, places, fake)
    assert len(fake.calls) == calls and [outcome.state for outcome in report.outcomes] == ["done"]


def test_window_stop_decision_and_weekly_cap(paths: AgentPaths, places: ExecutePlaces) -> None:
    """창 밖(개장일 낮, 개장일 01:00 뒤)이면 실행 기록 없이 끝내고, `STOP`이면 멈추며, 늦은 거절은 돌리지 않고 닫고,
    한 주 상한이면 돌리지 않는다. 창의 끝에 끝날 어림이 들지 않으면 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    fake = FakeExperiments(places)
    for moment in (dt.datetime(2027, 1, 6, 14, tzinfo=KST), dt.datetime(2027, 1, 7, 1, 5, tzinfo=KST)):
        assert _execute(paths, places, fake, moment).reason == "outside_window"
    assert _execute(paths, places, fake, dt.datetime(2027, 1, 7, 0, 50, tzinfo=KST)).reason == "window_end"
    assert not paths.runs_dir("execute").exists() or len(list(paths.runs_dir("execute").iterdir())) == 1
    paths.stop_file.touch()
    assert _execute(paths, places, fake).reason == "stopped"
    paths.stop_file.unlink()
    capped = _execute(paths, places, fake, settings=AgentSettings(weekly_new_candidates=0))
    assert [outcome.reason for outcome in capped.outcomes] == ["weekly_cap"] and fake.calls == []
    decide(paths, CARD, "reject", at=NIGHT, by="api")
    rejected = _execute(paths, places, fake)
    assert [outcome.reason for outcome in rejected.outcomes] == ["rejected_by_human"] and fake.calls == []


def test_compute_windows() -> None:
    """개장일 밤 21:00~01:00, 휴장일 10:00~22:00, 주말은 숙제가 돌지 않을 때만, 개장일의 08:00~18:00에는 없음.
    끝날 어림이 창의 끝을 넘으면 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    settings = AgentSettings()
    busy, idle = (lambda: False), (lambda: True)

    def window(*parts, homework=busy):
        return compute_window(dt.datetime(*parts, tzinfo=KST), HOLIDAYS, settings, homework_idle=homework)

    assert window(2027, 1, 6, 20, 59) is None and window(2027, 1, 6, 21, 0).kind == "trading_night"
    assert window(2027, 1, 7, 0, 59).end == dt.datetime(2027, 1, 7, 1, 0, tzinfo=KST)
    assert window(2027, 1, 7, 1, 0) is None
    assert window(2027, 2, 8, 10, 0).kind == "holiday" and window(2027, 2, 8, 21, 59) is not None
    assert window(2027, 2, 8, 22, 0) is None
    assert window(2027, 1, 9, 12, 0) is None and window(2027, 1, 9, 12, 0, homework=idle).kind == "weekend"
    assert window(2027, 1, 9, 0, 30).kind == "trading_night"  # 금요일 밤의 창
    assert quiet_hours(dt.datetime(2027, 1, 6, 17, tzinfo=KST), HOLIDAYS)
    assert quiet_hours(dt.datetime(2030, 1, 7, 9, tzinfo=KST), HOLIDAYS)  # 그해를 모르는 평일은 개장일
    assert not quiet_hours(dt.datetime(2027, 1, 9, 17, tzinfo=KST), HOLIDAYS)
    assert not quiet_hours(dt.datetime(2027, 2, 8, 12, tzinfo=KST), HOLIDAYS)
    late = window(2027, 1, 7, 0, 50)
    assert not fits(late, dt.datetime(2027, 1, 7, 0, 50, tzinfo=KST), "screening")
    assert fits(late, dt.datetime(2027, 1, 7, 0, 40, tzinfo=KST), "screening")


def test_every_window_needs_the_homework_lock(paths: AgentPaths, places: ExecutePlaces) -> None:
    """개장일 밤, 휴장일, 주말을 가리지 않고 숙제의 계산 잠금(`<기록 폴더>/../homework/compute.lock`)을 쥐어야 연다.
    파일이 없으면 `homework_lock_missing`, 숙제가 쥐고 있으면 `homework_busy`이고 실행 기록을 만들지 않는다. 실행기는
    잠금 파일을 만들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    fake = FakeExperiments(places)
    lock = places.homework_lock
    assert lock.name == HOMEWORK_LOCK_NAME and lock.parent.name == "homework"
    saturday = dt.datetime(2027, 1, 9, 12, tzinfo=KST)
    friday_night = dt.datetime(2027, 1, 8, 23, 30, tzinfo=KST)
    for moment in (NIGHT, friday_night, saturday):
        lock.unlink()
        assert _execute(paths, places, fake, moment).reason == "homework_lock_missing" and not lock.exists()
        lock.touch()
        held = os.open(lock, os.O_RDWR)
        fcntl.flock(held, fcntl.LOCK_EX)
        assert _execute(paths, places, fake, moment).reason == "homework_busy"
        os.close(held)
        assert _execute(paths, places, fake, moment).reason == "idle"
    assert sorted(path.name for path in paths.runs_dir("execute").iterdir() if path.is_dir()) == [
        "000001", "000002", "000003"]
    closed = [json.loads(line) for line in (paths.runs_dir("execute") / CLOSED_FILE).read_text().splitlines()]
    assert [line["reason"] for line in closed] == ["homework_lock_missing"] * 3 and set(closed[0]) == {"at", "reason"}
    lock.unlink()
    lock.symlink_to(lock.parent / "elsewhere")
    assert _execute(paths, places, fake, NIGHT).reason == "homework_lock_unusable"


def test_waiting_homework_closes_the_window_after_one_job(paths: AgentPaths, places: ExecutePlaces) -> None:
    """사람이 건 숙제가 기다리면(`compute.wanted`, 10분 안) 일 하나를 마친 뒤 닫는다(`homework_wanted`). 마친 일의
    표시와 기록은 그대로이고, 남은 제안은 표시 없이 다음 창에 돈다. 오래된 표시는 보지 않는다. 시작 때 이미
    기다리면 열지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    queue = ProposalQueue(paths)
    numbers = [queue.submit("convert", Proposal(kind=ProposalKind.SCREENING, file=screening_file(FORMULA, 20 + index),
                                                reason="r", proposed_by="agent.convert", submitted_at=NIGHT))
               for index in range(2)]
    wanted = places.homework_wanted
    moment = NIGHT + dt.timedelta(minutes=40)

    class WantsAfterOne(FakeExperiments):
        def __call__(self, argv, env, fds, until):
            result = super().__call__(argv, env, fds, until)
            wanted.write_text("")
            stamp = moment.timestamp()
            os.utime(wanted, (stamp, stamp))
            return result

    old = moment - dt.timedelta(hours=1)
    wanted.write_text("")
    os.utime(wanted, (old.timestamp(), old.timestamp()))
    report = _execute(paths, places, WantsAfterOne(places), moment)
    assert report.reason == "homework_wanted"
    states = [queue.mark("convert", number) for number in numbers]
    assert states[0] is not None and states[0]["state"] in ("done", "failed", "started")
    assert states[1] is None
    assert _execute(paths, places, FakeExperiments(places), moment).reason == "homework_wanted"
    assert [path.name for path in paths.runs_dir("execute").iterdir() if path.is_dir()] == ["000001"]


def test_another_waiting_computation_is_yielded_to_without_a_trace(paths: AgentPaths, places: ExecutePlaces) -> None:
    """`retrain.wanted`가 새로우면 창을 열지 않고(`homework_busy`), 도는 중이면 일 하나 뒤에 닫는다(`window_end`). 에이전트
    폴더 어디에도 그 까닭이 남지 않는다. 오래된 표시는 보지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    queue = ProposalQueue(paths)
    numbers = [queue.submit("convert", Proposal(kind=ProposalKind.SCREENING, file=screening_file(FORMULA, 20 + index),
                                                reason="r", proposed_by="agent.convert", submitted_at=NIGHT))
               for index in range(2)]
    wanted = places.retrain_wanted
    wanted.parent.mkdir()
    moment = NIGHT + dt.timedelta(minutes=40)

    def want(at: dt.datetime) -> None:
        wanted.write_text("")
        os.utime(wanted, (at.timestamp(), at.timestamp()))

    class WantsAfterOne(FakeExperiments):
        def __call__(self, argv, env, fds, until):
            result = super().__call__(argv, env, fds, until)
            want(moment)
            return result

    want(moment - dt.timedelta(hours=1))
    assert _execute(paths, places, WantsAfterOne(places), moment).reason == "window_end"
    assert queue.mark("convert", numbers[0]) is not None and queue.mark("convert", numbers[1]) is None
    assert _execute(paths, places, FakeExperiments(places), moment).reason == "homework_busy"
    assert not (paths.runs_dir("execute") / CLOSED_FILE).exists()
    assert not [path for path in paths.root.rglob("*") if path.is_file() and b"retrain" in path.read_bytes()]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the memory of a session is read from Linux's /proc")
def test_run_child_limits_memory_and_time(tmp_path: Path) -> None:
    """자식은 새 세션으로 돌고, 세션의 메모리 합이 상한을 넘거나 창의 끝(넘김 포함)을 넘으면 끝낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    hungry = [sys.executable, "-c", "x = bytearray(300 * 1024 * 1024); import time; time.sleep(60)"]
    result = run_child(hungry, {"PATH": os.environ.get("PATH", "")}, (), future, memory_limit=100 * 1024 * 1024)
    assert result.killed == "memory" and result.peak_bytes > 100 * 1024 * 1024
    sleepy = [sys.executable, "-c", "import time; time.sleep(60)"]
    past = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
    assert run_child(sleepy, {"PATH": os.environ.get("PATH", "")}, (), past).killed == "overrun"
    quick = [sys.executable, "-c", "import os, sys, time; time.sleep(0.5); sys.exit(0 if os.nice(0) >= 10 else 5)"]
    assert run_child(quick, {"PATH": os.environ.get("PATH", "")}, (), future).returncode == 0


def test_child_does_not_run_on_without_its_memory_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """메모리를 셀 `/proc`가 없는 곳(Mac)에서는 한도 없이 계속 돌리지 않는다. 오류로 멈추고 자식의 세션을 끝낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    real = os.listdir

    def listdir(path=".", *args):
        if str(path) == "/proc":
            raise FileNotFoundError(2, "No such file or directory", "/proc")
        return real(path, *args)

    monkeypatch.setattr(os, "listdir", listdir)
    pid_file = tmp_path / "child.pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with pytest.raises((OSError, RuntimeError), match="/proc"):
        run_child([sys.executable, "-c", code], {"PATH": os.environ.get("PATH", "")}, (), future)
    if pid_file.exists():  # 띄우기 전에 멈추면 파일이 없다
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)


def test_rechecks_the_window_before_each_new_proposal(paths: AgentPaths, places: ExecutePlaces) -> None:
    """앞 실행이 남긴 제안을 다시 돌린 뒤에는 지금 시각으로 창과 끝날 어림을 다시 보아, 창이 닫힐 새 제안을 시작하지
    않는다(표시도 쓰지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    other = "c-" + "d" * 16
    CardStore(paths).create(_card(other, formula="rank(close / delay(close, 5))"))
    convert_once(ScriptLLM([_answer(), _answer("rank(close / delay(close, 5))")]), ZeroSpend(), paths,
                 AgentSettings(), now=_clock(NIGHT))
    ProposalQueue(paths).write_mark("convert", 1, "started", at=NIGHT, kind="screening", new_keys=1)
    moment = [NIGHT]
    fake = FakeExperiments(places)

    def slow(argv, env, fds, deadline):
        moment[0] = dt.datetime(2027, 1, 7, 0, 50, tzinfo=KST)  # 다시 돌린 제안이 창의 끝 가까이까지 걸림
        return fake(argv, env, fds, deadline)

    report = execute_once(paths, AgentSettings(), places, executor_env={"PATH": "/usr/bin"},
                          now=lambda: moment[0], holidays=HOLIDAYS, runner=slow)
    assert len(fake.calls) == 1 and report.reason == "window_end"
    assert ProposalQueue(paths).mark("convert", 2) is None


def test_already_succeeded_run_closes_with_that_attempt(tmp_path: Path, places: ExecutePlaces) -> None:
    """같은 분기·연구 설정에서 같은 실험이 이미 성공해 `run`이 새 기록 없이 0으로 끝나면, 찍은 시도의 실험 ID·설정·
    분기가 같은 성공한 기록을 찾아 그 결과로 끝낸다. 맞는 기록이 없으면 다시 할 수 있는 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    entry = places.journal_dir / "000003"
    entry.mkdir()
    keys = {"experiment_id": "e" * 64, "settings_id": "s" * 64, "quarter": "2027Q1"}
    (entry / "proposal.json").write_text(json.dumps({"reason": "사람이 돌림", **keys}))
    (entry / "result.json").write_text(json.dumps({"status": "succeeded", "result": {
        "comparison": {"adjusted_sharpe": 0.7}}}))
    printed = json.dumps({"number": 3, "status": "succeeded", **keys}, indent=2)
    base = {"format": "roboframework.experiment", "format_version": 1, "features": [], "training_days": 504,
            "target": {"name": "forward_return", "params": {"horizon_days": 20}}}
    proposal = Proposal(kind=ProposalKind.EXPERIMENT, file=base, reason="실험", proposed_by="agent.convert",
                        submitted_at=NIGHT)
    executor = SubprocessExecutor(places, {}, deadline=lambda: NIGHT, scratch=tmp_path / "scratch",
                                  runner=lambda argv, env, fds, until: ChildResult(0, output=printed))
    assert executor(proposal)["attempt"] == 3 and executor(proposal)["adjusted_sharpe"] == 0.7
    other = json.dumps({"number": 3, "status": "succeeded", **keys, "quarter": "2027Q2"})
    missing = SubprocessExecutor(places, {}, deadline=lambda: NIGHT,
                                 runner=lambda argv, env, fds, until: ChildResult(0, output=other))
    with pytest.raises(RuntimeError, match="exit:0"):
        missing(proposal)


def test_card_with_its_tool_but_no_proposal_continues(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """툴을 쓰고 제안을 내기 전에 죽은 카드는 `same_tool`로 닫지 않고, 다음 실행이 LLM을 다시 부르지 않고 그 툴로
    제안을 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    def crash(self, agent, proposal):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(ProposalQueue, "submit", crash)
        with pytest.raises(OSError, match="disk full"):  # 실행기가 그 자리에서 죽은 것과 같다
            convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    assert list(paths.tools_dir.glob("*/tool.json")) and not ProposalQueue(paths).pending()
    assert CardStore(paths).read(CARD).status is CardStatus.TAKEN
    silent = ScriptLLM([])
    _, run = convert_once(silent, ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT + dt.timedelta(hours=1)))
    assert silent.sent == [] and run.counts.get("done") == 1 and not run.counts.get("same_tool")
    assert CardStore(paths).read(CARD).status is CardStatus.CONVERTED
    assert len(ProposalQueue(paths).pending()) == 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the memory of a session is read from Linux's /proc")
def test_session_is_always_ended_and_scratch_cleaned(tmp_path: Path) -> None:
    """자식이 끝난 뒤에도 그 세션에 남은 일꾼까지 끝내고, 표준 출력을 받는다. 앞 실행기가 남긴 임시 폴더는 지운다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    pid_file = tmp_path / "worker.pid"
    code = ("import subprocess, sys; w = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"open({str(pid_file)!r}, 'w').write(str(w.pid)); print('{{\"status\": \"x\"}}')")
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    result = run_child([sys.executable, "-c", code], {"PATH": os.environ.get("PATH", "")}, (), future)
    assert result.returncode == 0 and json.loads(result.output) == {"status": "x"}
    worker = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(worker, 0)  # /proc가 없는 곳에서도 살아 있는지 본다(아래의 읽기만으로는 늘 없다고 나온다)
            if not Path("/proc").is_dir():
                time.sleep(0.1)
                continue
            state = Path(f"/proc/{worker}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            break
        if state == "Z":
            break
        time.sleep(0.1)
    else:
        pytest.fail("the worker outlived its session")
    agents = AgentPaths(tmp_path / "agents")
    left = agents.runs_dir("execute") / "000001" / "scratch" / "roboframework-proposal-x"
    left.mkdir(parents=True)
    assert clean_scratch(agents) == 1 and not left.parent.exists()


def test_sigterm_is_not_swallowed_and_releases_the_lock(paths: AgentPaths, places: ExecutePlaces) -> None:
    """SIGTERM(Terminated)은 제안 하나의 실패로 삼켜지지 않고 실행기 밖으로 나가며, 잠금을 풀고 제안은 started로
    남는다(다음에 기록에서 지문을 먼저 찾음).

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))

    def stopped(argv, env, fds, deadline):
        raise Terminated("signal 15")

    with pytest.raises(Terminated):
        _execute(paths, places, stopped)
    mark = ProposalQueue(paths).mark("convert", 1)
    assert mark["state"] == "started" and mark["attempts"] == 0
    lock = os.open(paths.lock_file("execute"), os.O_RDWR)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.close(lock)


def test_missing_explorations_is_left_for_a_person(paths: AgentPaths, places: ExecutePlaces) -> None:
    """검사의 판정(`explorations.json`)이 없으면 '쓸 만하지 않음'으로 닫지 않고 사람에게 남기며, 그 까닭이 카드의
    일지에 보인다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    fake = FakeExperiments(places)

    def no_verdict(argv, env, fds, deadline):
        result = fake(argv, env, fds, deadline)
        for path in places.screening_dir.glob("*/explorations.json"):
            path.unlink()
        return result

    report = _execute(paths, places, no_verdict)
    assert {outcome.state for outcome in report.outcomes} == {"left_for_person"} and len(fake.calls) == 1
    assert CardStore(paths).read(CARD).status is CardStatus.CONVERTED
    shown = card_journal(paths, CARD)["proposals"][0]["mark"]
    assert shown["state"] == "started" and "explorations" in shown["reason"]


def test_screening_records_with_paired_keys_do_not_stop_the_executor(paths: AgentPaths, places: ExecutePlaces) -> None:
    """실제 검사 기록처럼 홑식 열쇠와 숙제의 짝 열쇠(`first`, `second`, `pair`, `horizon_days`), 식이 아닌 특성,
    모르는 모양, 깨진 열쇠, 아주 깊은 열쇠가 섞여 있어도 실행기의 차례가 죽지 않고, 닮음에는 홑식만 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    single = formula_key(check_formula("rank(close)").canonical, 20)
    paired = json.dumps({"first": {"name": "formula", "params": {"text": "rank(close)"}},
                         "second": {"name": "formula", "params": {"text": "rank(volume)"}},
                         "pair": "product", "horizon_days": 20}, sort_keys=True)
    other = json.dumps({"feature": {"name": "momentum", "params": {"days": 20}}, "horizon_days": 20})
    deep = '{"feature": ' + "[" * 100_000 + "]" * 100_000 + ', "formula": 1}'  # RecursionError로 읽힘
    odd = [json.dumps({"feature": {"name": "formula", "params": {}}}), json.dumps([1, 2]), "{not json", '"formula"',
           deep]
    keys = [single, paired, other, *odd]
    assert screened_symbols(keys) == [screened_symbols([single])[0]]
    assert screened_symbols([single])[0] >= {"rank", "close"}
    entry = places.screening_dir / "000001"
    entry.mkdir()
    (entry / "proposal.json").write_text(json.dumps({"quarter": "2027Q1", "candidates": [
        {"name": f"c{index}", "key": key} for index, key in enumerate(keys)]}))
    _, run = convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(),
                          screening_dir=places.screening_dir, now=_clock(NIGHT - dt.timedelta(hours=3)))
    assert run.counts.get("done") == 1
    fake = FakeExperiments(places)
    report = _execute(paths, places, fake)
    assert report.run == 1 and [call[0][3] for call in fake.calls] == ["screen"]


def test_taken_cards_go_on_while_the_tools_wait(paths: AgentPaths) -> None:
    """검사를 기다리는 툴이 밀리면 집은 카드만 잇고 새 카드는 집지 않는다. 다시 집는 것은 30 아래에서다.

    @doc: knowledge/semantic/design/EngineAgents.md#167-명령줄과-시험
    """
    store = CardStore(paths)
    held = "c-" + "e" * 16
    store.create(_card(held))
    assert store.take(held, at=NIGHT, by="convert", approval_needed=False)
    settings = AgentSettings(tools_stop=1, tools_resume=1)
    queue = ProposalQueue(paths)
    waiting = [queue.submit("convert", Proposal(
        kind=ProposalKind.SCREENING, file=screening_file(FORMULA, days), reason="기다림", proposed_by="agent.convert",
        submitted_at=NIGHT)) for days in (5, 6)]
    llm = ScriptLLM([_answer()])
    _, run = convert_once(llm, ZeroSpend(), paths, settings, now=_clock(NIGHT))
    assert run.reason == "backlog" and run.counts == {"done": 1} and len(llm.sent) == 1
    assert store.read(held).status is CardStatus.CONVERTED and store.read(CARD).status is CardStatus.READY
    for number, _, _ in convert_proposals(paths):
        if number not in waiting[:1]:
            queue.write_mark("convert", number, "done", at=NIGHT, kind="screening")
    silent = ScriptLLM([])
    _, run = convert_once(silent, ZeroSpend(), paths, settings, now=_clock(NIGHT))  # 하나 남음: 아직 1 아래가 아니다
    assert run.reason == "backlog" and silent.sent == []
    queue.write_mark("convert", waiting[0], "done", at=NIGHT, kind="screening")
    _, run = convert_once(ScriptLLM([_answer("close / delay(close, 9)")]), ZeroSpend(), paths, settings, now=_clock(NIGHT))
    assert run.reason == "idle" and store.read(CARD).status is CardStatus.CONVERTED


def test_a_card_with_a_proposal_only_changes_its_state(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """제안을 쓴 뒤 죽으면 툴이 그 사이에 없어졌어도 제안을 먼저 보고 `converted`로만 바꾼다.

    @doc: knowledge/semantic/design/EngineAgents.md#161-고르는-차례
    """
    change = CardStore.change

    def crash(self, card_id, to, **options):
        if to is CardStatus.CONVERTED:
            raise OSError("disk full")
        return change(self, card_id, to, **options)

    with monkeypatch.context() as patch:
        patch.setattr(CardStore, "change", crash)
        with pytest.raises(OSError, match="disk full"):
            convert_once(ScriptLLM([_answer()]), ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    for path in paths.tools_dir.glob("*/tool.json"):
        path.unlink()
    silent = ScriptLLM([])
    convert_once(silent, ZeroSpend(), paths, AgentSettings(), now=_clock(NIGHT))
    assert silent.sent == [] and CardStore(paths).read(CARD).status is CardStatus.CONVERTED
    assert len(ProposalQueue(paths).pending()) == 1 and not list(paths.tools_dir.glob("*/tool.json"))
