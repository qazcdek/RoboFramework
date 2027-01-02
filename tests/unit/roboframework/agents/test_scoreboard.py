"""성적표(평가·진화 순환의 단계 2): 손으로 셈한 예, 굳힌 줄, 겨룸과 한 번의 판정, 주간 요약의 줄. 가짜 시도 기록만 쓴다.

@doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
"""

import datetime as dt
import json
import os
import random
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once, proposal_tag, run_child
from roboframework.agents.files import append_line
from roboframework.agents.proposals import (
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
    proposal_from_record,
    week_of,
)
from roboframework.agents.scoreboard import (
    Comparison,
    ScoreRow,
    arm_metrics,
    blocked,
    compare,
    decide,
    first_runs,
    judge,
    threshold,
    weekly_statistic,
    wilson,
)
from roboframework.agents.scores import (
    check_contests,
    choose_version,
    close_contest,
    fill_scores,
    keep_scores,
    main,
    note_cpu,
    open_contest,
    read_contests,
    read_scores,
    summarize,
)
from roboframework.agents.weekly import summary_message, summary_text, weekly_summary

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2027, 1, 6, 21, 30, tzinfo=KST)  # 수요일, 계산 창 안(2027-W01)
MODEL, RANDOM = "model:1", "random:2"
WAVE = [0.01 * ((day * 7) % 5 - 2) for day in range(30)]
OTHER = [0.01 * ((day * 3) % 7 - 3) for day in range(30)]


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """빈 에이전트 폴더와 시도 기록 폴더(`journal`).

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    found = AgentPaths(tmp_path / "agents")
    prepare_folders(found)
    (tmp_path / "research/journal").mkdir(parents=True)
    return found


def _journal(paths: AgentPaths) -> Path:
    return paths.root.parent / "research/journal"


def _attempt(paths: AgentPaths, number: int, *, m: float | None = 1.0, sharpe: float = 0.5, status: str = "succeeded",
             returns: list[float] = WAVE, experiment: str | None = None) -> None:
    folder = _journal(paths) / f"{number:06d}"
    folder.mkdir()
    (folder / "proposal.json").write_text(json.dumps({
        "experiment_id": experiment or f"{number:064d}", "reason": "r",
        "experiment": {"architecture": {"name": "rank_linear"}, "features": []}}))
    (folder / "result.json").write_text(json.dumps({"status": status, "result": {
        "folds": [{"validation_start": "2021-03-02"}]}}))
    if m is not None:
        (folder / "gate1_common.json").write_text(json.dumps({
            "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "sharpe": sharpe, "t_ic": 1.0, "t_money": 1.0, "m": m, "annual_cost": 0.01,
            "excess_returns": returns}))


def _proposal(moment: dt.datetime = NOW, *, reason: str = "near model low [model-view 0123456789abcdef]",
              version: int | None = 1) -> Proposal:
    return Proposal(kind=ProposalKind.EXPERIMENT, file={"format": "roboframework.experiment", "periods": {
        "training_days": 504, "validation_days": 126}, "target": {"params": {"horizon_days": 20}}}, reason=reason,
        proposed_by="agent.model", submitted_at=moment, parent="b" * 64, version=version)


def _own(paths: AgentPaths, state: MarkState, *, attempt: int | None = None, reason: str | None = None,
         moment: dt.datetime = NOW) -> tuple[int, Proposal]:
    queue, proposal = ProposalQueue(paths), _proposal(moment)
    number = queue.submit("model", proposal)
    queue.write_mark("model", number, state, at=moment, kind="experiment", week=week_of(moment + dt.timedelta(days=7)),
                     reason=reason, result=None if attempt is None else {"attempt": attempt})
    return number, proposal


def _row(week: int, arm: str, base: str | None, m: float | None, *, sharpe: float = 0.5, **more) -> ScoreRow:
    return ScoreRow(week=f"2027-W{week:02d}", arm=arm, base=base, m=m, sharpe=sharpe, **more)


HAND = [_row(1, MODEL, "A", 1.0), _row(1, MODEL, "B", 2.0), _row(1, RANDOM, "A", 0.0), _row(1, RANDOM, "C", 1.0),
        _row(2, MODEL, "A", 1.5), _row(2, MODEL, "C", 0.5), _row(2, RANDOM, "B", 0.5), _row(2, RANDOM, "C", None)]


def test_the_hand_example_gives_the_same_numbers() -> None:
    """Evolution.md 2.2의 두 주짜리 예와 같은 값이고, B*가 3이라 "모자람"이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    found = compare(HAND, MODEL, RANDOM)
    assert (found.weeks, round(found.h, 4), round(found.difference, 4)) == (2, 1.6667, 0.8)
    assert (round(found.z_measured, 3), round(found.z_filled, 3), round(found.z, 3)) == (1.461, 1.673, 1.461)
    assert found.design_effect == 1.0 and found.effective_bases == 3 and found.fill_value == pytest.approx(0.3)
    assert (found.missing, found.missing_control, found.ran, found.ran_control) == (0.0, 0.25, 4, 4)
    assert blocked(found, k=1, check=5) == "few"
    assert [(item.week, item.n, item.n_control, item.difference, round(item.h, 4)) for item in found.by_week] == [
        ("2027-W01", 2, 2, 1.0, 1.0), ("2027-W02", 2, 1, 0.5, 0.6667)]  # d_w를 주의 차례로
    measured = weekly_statistic((row.week, row.arm == MODEL, row.base, row.m) for row in HAND if row.m is not None)
    filled = weekly_statistic((row.week, row.arm == MODEL, row.base, 0.3 if row.m is None else row.m) for row in HAND)
    assert [round(value, 4) for value in (measured.independent, measured.by_base, measured.by_week, measured.bases)] \
        == [0.8333, 0.7917, 0.16, 2.8986]
    assert [round(value, 4) for value in (filled.h, filled.difference, filled.independent, filled.by_base,
                                          filled.by_week)] == [2.0, 0.8, 0.76, 0.915, 0.16]
    assert round(filled.by_base / filled.independent, 3) == 1.204
    # z_p는 지남 1, 아님 0(값이 없는 것도 0): 주 1은 (1, 1)과 (0, 1), 주 2는 (1, 1)과 (1, 0).
    assert found.z_passed == pytest.approx(weekly_statistic([
        (1, True, "A", 1.0), (1, True, "B", 1.0), (1, False, "A", 0.0), (1, False, "C", 1.0),
        (2, True, "A", 1.0), (2, True, "C", 1.0), (2, False, "B", 1.0), (2, False, "C", 0.0)]).z)


def test_arm_metrics_and_wilson() -> None:
    """통과율은 값이 없는 것도 센 수로 나누고, 새로움과 쓸모는 정의대로다. CPU를 모르는 줄이 있으면 시간마다의 쓸모는 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    assert [round(value, 2) for value in (*wilson(5, 25), *wilson(20, 100), *wilson(60, 300), *wilson(1, 10))] == [
        0.09, 0.39, 0.13, 0.29, 0.16, 0.25, 0.02, 0.40]
    rows = [_row(1, MODEL, "A", 1.0, nearest=0.9, nearest_passed=0.6, cpu_seconds=1800.0),
            _row(1, MODEL, "A", 2.0, nearest=0.7, nearest_passed=0.7, cpu_seconds=1800.0),
            _row(1, MODEL, "A", 0.6, sharpe=-0.1, cpu_seconds=1800.0), _row(1, MODEL, "A", None, cpu_seconds=1800.0)]
    found = arm_metrics(rows, spent_krw=500.0)
    assert (found.n, found.passed, found.pass_rate, found.new, found.new_share) == (4, 2, 0.5, 1, 0.25)
    assert (found.new_per_1000_krw, found.new_per_cpu_hour) == (2.0, 0.5)
    assert found.novelty == pytest.approx(0.2) and found.mean_m == pytest.approx(1.2) and found.measured == 3
    assert found.error_m == pytest.approx(0.4163, abs=1e-4)
    spread = arm_metrics([_row(1, MODEL, base, None) for base in "AAAB"])
    assert (spread.bases, spread.top_base_share) == (2, 0.75)
    assert (arm_metrics([]).bases, arm_metrics([]).top_base_share) == (0, None)
    assert arm_metrics([*rows, _row(1, MODEL, "A", 1.0)]).new_per_cpu_hour is None
    assert arm_metrics([]).pass_rate is None


def test_weeks_alone_repeated_experiments_and_changed_days() -> None:
    """한쪽만 돈 주는 z도 비율도 바꾸지 않고 수로만 보인다. 같은 실험 ID는 팔마다 맨 앞줄 하나다. 고르기 구간이 바뀌면 같은
    주도 나누고, 값이 없는 줄은 바로 앞에 잰 줄의 구간에 든다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    base = compare(HAND, MODEL, RANDOM)
    alone = compare([*HAND, _row(3, MODEL, "D", 9.0), _row(3, MODEL, "D", None), _row(4, RANDOM, "D", 9.0)], MODEL, RANDOM)
    assert alone.weeks_alone == 2 and {**alone.__dict__, "weeks_alone": 0} == base.__dict__
    rows = [_row(1, MODEL, "A", None, experiment_id="x"), _row(2, MODEL, "A", 3.0, experiment_id="x"),
            _row(2, RANDOM, "A", 3.0, experiment_id="x"), _row(2, MODEL, "A", 1.0), _row(2, MODEL, "A", 1.0)]
    assert first_runs(rows) == [rows[0], rows[2], rows[3], rows[4]]
    old, new = ("2024", "2026"), ("2025", "2027")
    split = compare([_row(1, MODEL, "A", 1.0, span=old), _row(1, RANDOM, "B", 0.0, span=old),
                     _row(1, RANDOM, "B", None), _row(1, MODEL, "A", 5.0, span=new), _row(1, MODEL, "A", None),
                     _row(1, MODEL, "A", 5.0, span=new)], MODEL, RANDOM)
    assert (split.weeks, split.difference, split.weeks_alone) == (1, 1.0, 1)
    assert (split.ran, split.ran_control, split.missing_control) == (1, 2, 0.5)


def _comparison(**changes: object) -> Comparison:
    values: dict = {"weeks": 20, "h": 125.0, "difference": 0.3, "design_effect": 1.5, "effective_bases": 8,
                    "z_measured": 2.0, "z_filled": 2.0, "z_passed": 1.0, "fill_value": 0.0, "ran": 250,
                    "ran_control": 250, "missing": 0.0, "missing_control": 0.0, "weeks_alone": 0}
    return Comparison(**{**values, **changes})


def test_when_a_decision_waits_and_what_it_says() -> None:
    """필요한 수(바탕 8개, 설계 효과 1.5에서 무리마다 250개와 343개), 첫 분기의 1.5, 바탕 4, 실패의 차이 10%p, 65주, t의
    표, Holm, "못함"의 경계.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    assert blocked(_comparison(), k=1, check=2) is None and blocked(_comparison(h=124.0), k=1, check=2) == "few"
    assert blocked(_comparison(), k=2, check=2) == "few" and blocked(_comparison(h=171.5), k=2, check=2) is None
    small = _comparison(h=90.0, design_effect=1.0)
    assert blocked(small, k=1, check=1) == "few" and blocked(small, k=1, check=2) is None
    assert blocked(_comparison(effective_bases=3, h=9999.0), k=1, check=5) == "few"
    assert blocked(_comparison(weeks=1), k=1, check=5) == "few"
    assert blocked(_comparison(z_filled=None), k=1, check=5) == "few"
    assert blocked(_comparison(missing=0.4, missing_control=0.3), k=1, check=2) is None
    assert blocked(_comparison(missing=0.41, missing_control=0.3), k=1, check=2) == "failures_differ"
    assert blocked(_comparison(h=1.0), k=1, check=4) == "few" and blocked(_comparison(h=1.0), k=1, check=5) is None
    assert [threshold(bases, 1) for bases in (3, 4, 12, 13, 99)] == [None, 2.353, 1.812, 1.782, 1.697]
    assert judge({MODEL: _comparison(z_measured=1.895)}, k=1) == {MODEL: "passed"}
    assert judge({MODEL: _comparison(z_filled=1.894)}, k=1) == {MODEL: "not_passed"}
    assert judge({MODEL: _comparison(z_measured=-1.9, z_filled=-1.895)}, k=1) == {MODEL: "worse"}
    assert judge({MODEL: _comparison(z_measured=-9.0, z_filled=-1.8)}, k=1) == {MODEL: "not_passed"}

    def two(one: float, other: float) -> list[str]:
        return list(judge({"model:1": _comparison(z_filled=one), "model:2": _comparison(z_measured=other)}, k=2).values())

    big = {"z_measured": 9.0, "z_filled": 9.0}
    assert two(1.9, 1.9) == ["not_passed", "not_passed"]  # 둘 다 K = 2의 문턱(2.365) 아래
    assert list(judge({"model:1": _comparison(**big), "model:2": _comparison(z_filled=1.9)}, k=2).values()) == [
        "passed", "passed"]
    assert list(judge({"model:1": _comparison(**big), "model:2": _comparison(z_filled=1.8)}, k=2).values()) == [
        "passed", "not_passed"]
    ready = {"model:1": _comparison(h=999.0), "model:2": _comparison(effective_bases=3)}
    assert decide(ready, 4)[0] == "wait" and decide(ready, 5) == (
        "judged", {"model:1": None, "model:2": "few"}, {"model:1": "not_passed", "model:2": "undecided"})  # K = 2 그대로
    assert decide({MODEL: ready["model:2"]}, 5) == ("closed", {MODEL: "few"}, {MODEL: "undecided"})


def test_lines_are_frozen_without_the_ledger_and_refilled_to_the_byte(paths: AgentPaths) -> None:
    """잰 것, 잴 수 없음, 돌다 실패를 한 줄씩 굳힌다. 주는 낸 주다. 뒤에 시도가 늘거나 줄을 잃어도(끝이 잘림, 모두 사라짐)
    채운 줄은 바이트까지 같다. 끝나지 않은 것은 줄이 없고 수로만 보인다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    _attempt(paths, 1, m=2.0, returns=[-value + 0.01 * (place % 3) for place, value in enumerate(WAVE)])
    _attempt(paths, 2, m=0.1, returns=OTHER)
    _attempt(paths, 3, m=1.5)
    _attempt(paths, 4, m=None)
    _attempt(paths, 5, m=None, status="failed")
    _attempt(paths, 6, m=9.0, status="succeeded")
    _, first = _own(paths, MarkState.DONE, attempt=3)
    _own(paths, MarkState.DONE, attempt=4)
    _own(paths, MarkState.FAILED, reason="attempt 5 failed")
    _own(paths, MarkState.STARTED, reason="left_for_person: attempt 9 unfinished")
    _own(paths, MarkState.FAILED, reason="RuntimeError")
    _own(paths, MarkState.REFUSED, reason="rejected_by_human")
    note_cpu(paths, proposal_tag(first), 60.04)
    note_cpu(paths, proposal_tag(first), None)
    _own(paths, MarkState.STARTED, reason="RuntimeError")  # 시도 기록이 없고 다시 부를 차례가 남음
    _own(paths, MarkState.STARTED, reason="left_for_person: killed:memory attempt 10")
    _own(paths, MarkState.EXPIRED, reason="backlog")
    _own(paths, MarkState.DONE, attempt=99)
    assert fill_scores(paths, _journal(paths)) == 6 and fill_scores(paths, _journal(paths)) == 0
    file = paths.runs_dir("execute") / "scores.jsonl"
    frozen = file.read_bytes()
    lines = read_scores(paths)
    assert [line["status"] for line in lines] == ["measured", "not_measurable"] + ["failed"] * 4
    assert [(line["attempt"], line["cut"], line["week"], line["base"]) for line in lines[2:]] == [
        (number, cut, "2027-W01", "b" * 64) for number, cut in ((5, False), (9, True), (None, True), (10, True))]
    assert {key: lines[0][key] for key in ("week", "run_week", "arm", "kind", "group", "low_base", "base", "m",
                                           "cpu_seconds", "first_day")} == {
        "week": "2027-W01", "run_week": "2027-W02", "arm": MODEL, "kind": "near", "group": "model", "low_base": True,
        "base": "b" * 64, "m": 1.5, "cpu_seconds": 60.0, "first_day": "2025-01-02"}
    # 뒤 번호의 6(같은 수익)은 보지 않는다. 앞 번호의 1은 거꾸로 움직여도 절댓값으로 센다.
    assert 0.7 < lines[0]["nearest"] < 0.95 and lines[0]["nearest_passed"] == lines[0]["nearest"]
    assert lines[1]["m"] is None and lines[2]["experiment_id"] == f"{5:064d}"
    _attempt(paths, 7, m=9.0)
    (_journal(paths) / "000004" / "gate1_common.json").write_text("{}")
    for keep in (len(frozen) - 5, frozen.index(b"\n") + 1, 0):
        file.write_bytes(frozen[:keep])
        fill_scores(paths, _journal(paths))
        assert file.read_bytes() == frozen
    changed = {**lines[0], "m": 0.0}
    append_line(file, changed)
    assert read_scores(paths) == lines  # 같은 제안의 두 줄이면 앞의 것
    shown = summarize(paths)
    assert (shown["arms"][MODEL]["n"], shown["arms"][MODEL]["passed"], shown["arms"][MODEL]["unscored"]) == (6, 1, 1)
    file.write_bytes(b"{broken\n" + frozen)
    with pytest.raises(AgentFileError):
        fill_scores(paths, _journal(paths))
    assert file.read_bytes() == b"{broken\n" + frozen and summarize(paths) == {"broken": 1}


def _places(paths: AgentPaths) -> ExecutePlaces:
    root = paths.root.parent
    for name in ("data", "research/screenings", "research/homework"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "research/homework/compute.lock").write_text("")
    (root / "settings.json").write_text("{}")
    return ExecutePlaces(root / "data", _journal(paths), root / "research/screenings", root / "settings.json")


@pytest.mark.parametrize("state", ["on", "off", "broken"])
def test_the_executor_writes_lines_only_when_the_agent_is_on(paths: AgentPaths, state: str) -> None:
    """켜져 있으면 제안을 마친 때 CPU 시간까지 굳힌다. 꺼져 있으면 성적표의 파일도 실행 기록의 칸도 생기지 않고 요약의 글이
    앞과 같다. 기록이 깨져도 제안은 돈다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    places, runs = _places(paths), paths.runs_dir("execute")
    ProposalQueue(paths).submit("model", _proposal())
    if state == "broken":
        runs.mkdir(parents=True, exist_ok=True)
        (runs / "scores.jsonl").write_text("{broken\n")

    def child(argv, env, fds, deadline) -> ChildResult:
        _attempt(paths, 1)
        file = _journal(paths) / "000001/proposal.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "reason": argv[argv.index("--reason") + 1]}))
        return ChildResult(0, cpu_seconds=12.0)

    report = execute_once(paths, AgentSettings(model_agent=state != "off"), places, executor_env={}, now=lambda: NOW,
                          holidays={}, runner=child)
    assert [str(item.state) for item in report.outcomes] == ["done"]
    result = json.loads((runs / "000001/result.json").read_text())
    text = summary_text(weekly_summary(paths, now=NOW + dt.timedelta(days=7)))
    if state == "on":
        assert result["scores"] == "ok" and [line["cpu_seconds"] for line in read_scores(paths)] == [12.0]
        assert "성적표 model:1: 돈 것 1개, 바탕 1개(가장 많은 것 100%), 관문 1 통과 1개(100%" in text
    elif state == "off":
        assert "scores" not in result and not list(runs.glob("*.jsonl")) and "성적표" not in text
    else:
        assert result["scores"] == "failed: AgentFileError" and "성적표의 기록을 읽지 못했습니다" in text


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the memory of a session is read from Linux's /proc")
def test_a_child_reports_its_cpu_time() -> None:
    """자식이 쓴 CPU 시간은 자식의 것만이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    until = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)
    code = "import time\nwhile time.process_time() < 0.4: pass"
    busy = run_child([sys.executable, "-c", code], {}, (), until)
    idle = run_child([sys.executable, "-c", "pass"], {}, (), until)
    assert busy.returncode == 0 and busy.cpu_seconds >= 0.4 > idle.cpu_seconds


def _weeks(paths: AgentPaths, first: dt.date, count: int, *, gain: float, bases: int = 8, start: int = 0,
           missing: int = 0, arms: Mapping[str, float] | None = None) -> None:
    """주마다 판과 무작위의 줄 12개씩을 성적표에 바로 쓴다. gain은 판의 나음, missing은 판의 실패 수."""
    draw = random.Random(first.toordinal())
    file = paths.runs_dir("execute") / "scores.jsonl"
    number = start
    for week in range(count):
        name = week_of(dt.datetime.combine(first + dt.timedelta(weeks=week), dt.time(12), KST))
        for arm, shift in {RANDOM: 0.0, **(arms or {MODEL: gain})}.items():
            for place in range(12):
                number += 1
                failed = arm != RANDOM and place < missing
                append_line(file, {
                    "agent": arm.split(":")[0], "number": number, "week": name, "arm": arm,
                    "base": f"b{place % bases}", "experiment_id": f"{arm}-{number}", "sharpe": 0.5,
                    "status": "failed" if failed else "measured", "m": None if failed else draw.gauss(shift, 1.0),
                    "first_day": "2025-01-02", "last_day": "2026-12-24"})


OPENED = dt.datetime(2026, 12, 30, 12, tzinfo=KST)
START = dt.date(2027, 1, 4)  # 연 다음 주의 월요일


def _after(weeks: int) -> dt.datetime:
    return dt.datetime.combine(START + dt.timedelta(weeks=weeks), dt.time(0, 0), KST)


def test_a_contest_is_judged_once_and_the_answer_never_changes(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """연 다음 주부터의 줄만 쓴다. 분기 끝에서 한 주가 지나야 보고, 모자라면 기다렸다가 처음 판정할 수 있게 된 때 한 번
    판정한다. 다시 보아도, 자료가 늘거나 바뀌어도, 기록을 쓰기 앞에 죽었다 다시 돌아도 답이 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    monkeypatch.setattr("roboframework.agents.scores.MODEL_ARMS", ("model:1", "model:2"))  # 단계 4의 두 판
    _weeks(paths, START - dt.timedelta(weeks=20), 20, gain=-9.0, start=900_000 - 480)  # 여는 앞의 줄은 쓰지 않는다
    assert open_contest(paths, [MODEL], now=OPENED) == 1
    assert read_contests(paths)[0]["start_week"] == "2027-W01"
    with pytest.raises(AgentRefused):
        open_contest(paths, ["model:2"], now=OPENED)
    _weeks(paths, START, 13, gain=0.8)
    assert check_contests(paths, now=_after(14) - dt.timedelta(seconds=1)) == []
    assert [item["decision"] for item in check_contests(paths, now=_after(14))] == ["wait"]
    assert summarize(paths)["last"]["checks"][0]["reasons"] == {MODEL: "few"}
    _weeks(paths, START + dt.timedelta(weeks=13), 13, gain=0.8, start=10_000)
    judged = check_contests(paths, now=_after(27))
    assert [(item["check"], item["decision"], item["answers"]) for item in judged] == [(2, "judged", {MODEL: "passed"})]
    assert [item["week"] for item in judged[0]["arms"][MODEL]["by_week"]] == [
        week_of(_after(week)) for week in range(26)]
    folder = paths.runs_dir("execute") / "contests"
    answer = folder / "000001-check-2.json"
    kept = answer.read_bytes()
    _weeks(paths, START + dt.timedelta(weeks=26), 30, gain=-9.0, start=20_000)
    assert check_contests(paths, now=_after(60)) == [] and answer.read_bytes() == kept
    shown = summarize(paths)
    assert shown["last"]["state"] == "judged" and shown["last"]["now"][MODEL]["z"] < 0  # 지금의 z는 적기만 한다
    assert shown["contests"] == {"judged_early": 1, "judged_at_end": 0, "closed": 0, "open": 0, "chance_at_most": pytest.approx(0.05)}
    # 답을 쓰기 앞에 죽었다: 뒤의 자료가 늘었어도 그 분기 끝까지의 줄로 같은 답을 낸다.
    answer.unlink()
    again = check_contests(paths, now=_after(27))
    assert answer.read_bytes() == kept and again[0]["answers"] == {MODEL: "passed"}
    assert open_contest(paths, ["model:2"], now=_after(60)) == 2
    summary = weekly_summary(paths, now=_after(60))
    assert "지난주에 한 일이 없습니다" in summary_text(summary)  # 끝난 겨룸이 없는 조용한 주는 그대로 한 줄이다
    text = summary_text({**summary, "runs": {**summary["runs"], "experiments": 1}})
    assert "겨룸 2(" in text and "아직 첫 분기 끝 앞" in text and "마감 앞에 판정 1번, 마감에 판정 0번, 판정 없이 닫음 0번, 진행" in text


def test_a_contest_ends_after_five_quarters(paths: AgentPaths) -> None:
    """65주에는 수가 모자라도 B*가 4 이상이고 실패가 비슷하면 판정하고, 아니면 판정 없이 닫는다. 실행기가 쉬었으면 밀린
    분기 끝을 차례로 보고, 앞의 분기 끝에는 뒤의 줄이 들지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, START, 65, gain=9.0, bases=2)
    found = check_contests(paths, now=_after(80))
    assert [item["decision"] for item in found] == ["wait"] * 4 + ["closed"] and found[-1]["answers"] == {
        MODEL: "undecided"}
    assert [item["arms"][MODEL]["weeks"] for item in found] == [13, 26, 39, 52, 65]
    assert summarize(paths)["contests"]["closed"] == 1
    text = summary_text(weekly_summary(paths, now=_after(81)))
    assert "겨룸 1(2027-W01부터): 판정 없이 닫음(마감까지 model:1 모자람. 지금 판을 둠)" in text
    second = open_contest(paths, [MODEL], now=_after(80))
    assert second == 2
    later = START + dt.timedelta(weeks=81)
    _weeks(paths, later, 2, gain=9.0, start=50_000)
    found = check_contests(paths, now=_after(81 + 70))
    assert [item["decision"] for item in found] == ["wait"] * 4 + ["judged"]
    assert found[-1]["answers"] == {MODEL: "passed"} and summarize(paths)["contests"]["judged_at_end"] == 1
    assert "무작위보다 나음(값이 없는 비율 0%, 무작위 0%)" in summary_text(weekly_summary(paths, now=_after(152)))


def test_two_versions_wait_for_each_other_and_failures_block(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """판이 둘이면 하나가 먼저 찼어도 모두 판정할 수 있을 때까지 기다린다. 실패가 많이 다르면 판정하지 않는다. 사람이 닫으면
    판정 없이 닫음이고 그 뒤에는 보지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    monkeypatch.setattr("roboframework.agents.scores.MODEL_ARMS", ("model:1", "model:2"))  # 단계 4의 두 판
    open_contest(paths, ["model:2", "model:1"], now=OPENED)
    _weeks(paths, START, 26, gain=0.0, arms={"model:1": 0.9})
    _weeks(paths, START + dt.timedelta(weeks=26), 26, gain=0.0, arms={"model:1": 0.9, "model:2": 0.0}, start=10_000)
    found = check_contests(paths, now=_after(53))
    assert found[1]["reasons"] == {"model:1": None, "model:2": "few"} and found[1]["decision"] == "wait"
    assert found[-1]["decision"] == "judged" and found[-1]["answers"] == {"model:1": "passed", "model:2": "not_passed"}
    choose_version(paths, "model:1", now=_after(54))
    number = open_contest(paths, [MODEL], now=_after(60))
    _weeks(paths, START + dt.timedelta(weeks=61), 13, gain=0.0, missing=2, start=50_000)
    _weeks(paths, START + dt.timedelta(weeks=74), 13, gain=0.0, missing=2, start=60_000)
    found = check_contests(paths, now=_after(61 + 27))
    assert found[-1]["reasons"] == {MODEL: "failures_differ"} and found[-1]["decision"] == "wait"
    assert close_contest(paths, now=_after(89)) == number
    assert check_contests(paths, now=_after(200)) == [] and read_contests(paths)[-1]["closed_by"] == "person"
    with pytest.raises(AgentRefused):
        close_contest(paths, now=_after(90))


@pytest.mark.parametrize(("cut", "answer", "reason"), [(0, "passed", None), (1, "not_passed", None),
                                                       (3, None, "failures_differ")])
def test_cut_experiments_change_the_answer(paths: AgentPaths, cut: int, answer: str | None, reason: str | None) -> None:
    """도중에 끊겨 사람에게 남긴 실험은 채운 값으로 판정에 든다: 없으면 지날 겨룸이 주마다 하나 끊기면 지나지 못하고, 셋이
    끊기면 실패가 달라 판정하지 않는다. 뒤에 다시 돌려 성공해도 앞줄 그대로다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, START, 39, gain=0.25, start=10_000)
    for week in range(39):
        for _ in range(cut):
            _own(paths, MarkState.STARTED, reason="left_for_person: killed:overrun attempt 7", moment=_after(week))
    fill_scores(paths, _journal(paths))
    if cut:  # 사람이 다시 돌려 성공했다
        _attempt(paths, 7, m=9.0)
        ProposalQueue(paths).write_mark("model", 1, MarkState.DONE, at=_after(39), kind="experiment", result={"attempt": 7})
        assert fill_scores(paths, _journal(paths)) == 0
    found = check_contests(paths, now=_after(40))[-1]
    assert found["answers"].get(MODEL) == answer and found["reasons"][MODEL] == reason
    assert found["arms"][MODEL]["missing"] == pytest.approx(cut / (12 + cut))


def test_the_command_opens_shows_and_closes(paths: AgentPaths, capsys: pytest.CaptureFixture[str]) -> None:
    """사람의 명령. 모양이 틀린 판과 겹친 겨룸은 2로 끝난다. 깨진 겨룸 기록은 요약이 알린다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(paths.root)}
    assert main(["show"], environ=env) == 0 and capsys.readouterr().out == "null\n"
    for wrong in (["random:2"], ["model:2"], ["model:0"], [MODEL, "--control", "random:3"], [MODEL, "--arm", "model:2"]):
        assert main(["open", "--arm", *wrong], environ=env) == 2 and "no such version" in capsys.readouterr().err
    assert main(["open", "--arm", MODEL, "--arm", MODEL], environ=env) == 2
    assert main(["open", "--arm", MODEL], environ=env) == 0
    assert main(["open", "--arm", MODEL], environ=env) == 2
    capsys.readouterr()
    assert main(["show"], environ=env) == 0
    assert json.loads(capsys.readouterr().out)["last"]["state"] == "open"
    assert main(["close"], environ=env) == 0 and main(["close"], environ=env) == 2
    (paths.runs_dir("execute") / "contests/000001.json").write_text("[]")
    assert summarize(paths) == {"broken": 1}


def test_a_new_contest_never_shares_a_week_with_an_earlier_one(paths: AgentPaths) -> None:
    """시작하기 앞에 닫고 그 주에 다시 열면 시작한 주가 같아지므로 거절한다. 다음 주에는 열린다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    open_contest(paths, [MODEL], now=OPENED)
    close_contest(paths, now=OPENED + dt.timedelta(hours=1))
    with pytest.raises(AgentRefused, match="2027-01-04"):
        open_contest(paths, [MODEL], now=OPENED + dt.timedelta(hours=2))
    assert open_contest(paths, [MODEL], now=_after(0)) == 2
    close_contest(paths, now=_after(5))  # 시작한 주(둘째 주)부터 여섯째 주까지 차지한다
    with pytest.raises(AgentRefused):
        open_contest(paths, [MODEL], now=_after(4))  # 시계가 뒤로 갔다
    assert open_contest(paths, [MODEL], now=_after(5)) == 3
    weeks = [item["start_week"] for item in read_contests(paths)]
    assert weeks == ["2027-W01", "2027-W02", "2027-W07"]


def test_without_the_folder_the_command_refuses_and_makes_nothing(tmp_path: Path,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    """에이전트 폴더가 없으면 `show`, `open`, `close` 모두 그 까닭을 알리고 2로 끝나며 폴더를 만들지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(tmp_path / "typo")}
    for command in (["show"], ["open", "--arm", MODEL], ["close"]):
        assert main(command, environ=env) == 2 and "folder does not exist" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def _shapes(paths: AgentPaths) -> dict[str, tuple[Path, str]]:
    runs = paths.runs_dir("execute")
    line = json.loads((runs / "scores.jsonl").read_text().splitlines()[0])
    check = json.loads((runs / "contests/000001-check-1.json").read_text())
    contest = json.loads((runs / "contests/000001.json").read_text())
    return {
        "a list for a base": (runs / "scores.jsonl", json.dumps({**line, "base": ["x"]}) + "\n"),
        "a huge number": (runs / "scores.jsonl", json.dumps({**line, "m": 10 ** 400}) + "\n"),
        "a wrong week": (runs / "scores.jsonl", json.dumps({**line, "week": "x"}) + "\n"),
        "arms of a wrong kind": (runs / "contests/000001.json", json.dumps({**contest, "arms": 3})),
        "no reasons": (runs / "contests/000001-check-1.json", json.dumps({"decision": "wait"})),
        "an unknown decision": (runs / "contests/000001-check-1.json", json.dumps({**check, "decision": "judged", "answers": 3})),
        "a wrong time": (runs / "contests/000001-check-1.json", json.dumps({**check, "decision": "closed", "at": 3})),
    }


def test_no_broken_record_stops_the_weekly_message(paths: AgentPaths) -> None:
    """기록의 모양이 어떻게 틀려도, 폴더에 권한이 없어도 주간 요약은 가고 성적표만 깨졌다고 알린다. 멈춤 버튼도 든다. 실행기가
    부르는 채움도 예외를 내지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, START, 13, gain=0.8)
    check_contests(paths, now=_after(14))

    def told() -> bool:
        message = summary_message(weekly_summary(paths, now=_after(14)))
        assert "모두 멈춤" in json.dumps(message["buttons"], ensure_ascii=False)
        keep_scores(paths, _journal(paths), now=_after(14))
        return "성적표의 기록을 읽지 못했습니다" in message["text"]

    assert not told()
    for name, (file, text) in _shapes(paths).items():
        kept = file.read_bytes()
        file.write_text(text)
        assert told(), name
        file.write_bytes(kept)
    for folder in (paths.runs_dir("execute") / "contests", paths.runs_dir("execute") / "scores.jsonl"):
        mode = folder.stat().st_mode
        folder.chmod(0)
        assert told() or os.geteuid() == 0
        folder.chmod(mode)
    assert not told()


def test_the_arm_is_the_version_written_when_proposed(paths: AgentPaths) -> None:
    """팔은 제안 파일의 판이다. 뒤에 코드의 판이 올라가도 바뀌지 않고, 판이 없는 제안은 0이다. 판이 없는 옛 제안의 지문은
    그대로다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    queue = ProposalQueue(paths)
    for number, version in enumerate((1, 2, None), start=1):
        _attempt(paths, number)
        queue.submit("model", _proposal(version=version))
        queue.write_mark("model", number, MarkState.DONE, at=NOW, kind="experiment", week=week_of(NOW),
                         result={"attempt": number})
    fill_scores(paths, _journal(paths))
    assert [line["arm"] for line in read_scores(paths)] == ["model:1", "model:2", "model:0"]
    record = _proposal(version=None).to_record()
    assert not {"version", "prompt_sha256"} & set(record)
    for wrong in ({"version": 0}, {"version": True}, {"version": "1"}, {"prompt_sha256": "x"}):
        with pytest.raises(ValueError):
            proposal_from_record({**record, **wrong})
