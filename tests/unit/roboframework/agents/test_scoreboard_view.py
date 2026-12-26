"""앱이 보는 성적표(`GET /v1/agents/scoreboard`의 문서): 없음·깨짐·꺼짐, 겨룸의 답, 숨긴 것, 읽기만 하기.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import datetime as dt
import inspect
import json
import re
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.files import append_line
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, week_of
from roboframework.agents.scoreboard import blocked, decide, judge
from roboframework.agents.scoreboard_view import scoreboard_view
from roboframework.agents.scores import check_contests, close_contest, open_contest, summarize

KST = dt.timezone(dt.timedelta(hours=9))
OPENED = dt.datetime(2026, 12, 30, 12, 0, tzinfo=KST)
START = dt.date(2027, 1, 4)
MODEL, RANDOM = "model:1", "random:2"
SECRET = "f" * 64


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """빈 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    found = AgentPaths(tmp_path / "agents")
    prepare_folders(found)
    return found


def _after(weeks: int) -> dt.datetime:
    return dt.datetime.combine(START, dt.time(21, 0), KST) + dt.timedelta(weeks=weeks)


def _weeks(paths: AgentPaths, first: int, count: int, *, gain: float) -> None:
    for week in range(first, first + count):
        for place in range(8):
            for arm in (MODEL, RANDOM):
                append_line(paths.runs_dir("execute") / "scores.jsonl", {
                    "agent": arm.split(":")[0], "number": 7_000 + week * 10 + place, "week": week_of(_after(week)),
                    "arm": arm, "base": f"base-{place}", "experiment_id": SECRET[:-6] + f"{week:03d}{place:03d}",
                    "attempt": 654_321, "status": "measured", "cut": False, "m": place / 10 + week % 3 / 10 + (
                        gain if arm == MODEL else 0.0), "sharpe": 0.5, "nearest": None, "nearest_passed": None,
                    "last_day": "2026-12-24", "cpu_seconds": None})


def _view(paths: AgentPaths, now: dt.datetime, *, on: bool = True) -> dict:
    before = {path: path.read_bytes() if path.is_file() else None for path in paths.root.rglob("*")}
    found = scoreboard_view(paths, AgentSettings(model_agent=on), now=now)
    assert before == {path: path.read_bytes() if path.is_file() else None for path in paths.root.rglob("*")}
    text = json.dumps(found, allow_nan=False)
    assert SECRET[:20] not in text and "654321" not in text and "attempt" not in text and "base-" not in text
    return found


def test_nothing_yet_and_off_are_told_apart(paths: AgentPaths) -> None:
    """기록이 없으면 `none`이고 칸은 비어 있다. 켜져 있는지는 기록과 따로 `enabled`에 있다. 이번 주에 쓴 몫과 끊겨 남은
    제안은 기록이 없어도 보인다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    off = _view(paths, OPENED, on=False)
    assert (off["enabled"], off["records"], off["arms"], off["contest"], off["unreadable"]) == (False, "none", [], None, [])
    assert off["versions"] == {"current": 1, "running": [1], "alternating_from": None}
    queue = ProposalQueue(paths)
    for agent, state in (("model", MarkState.STARTED), ("random", MarkState.DONE)):
        number = queue.submit(agent, Proposal(kind=ProposalKind.EXPERIMENT, file={"n": agent}, reason="near model low [x y]",
                                              proposed_by=f"agent.{agent}", submitted_at=OPENED))
        queue.write_mark(agent, number, state, at=OPENED, kind="experiment", week=week_of(OPENED), result={"attempt": 654_321})
    on = _view(paths, OPENED)
    assert on["enabled"] and on["records"] == "none"
    assert on["week"]["week"] == "2026-W53" and on["week"]["model"]["cap"] == 13
    assert on["week"]["random"] == {"used": 1, "cap": 12} and on["week"]["all_runs"]["cap"] == 35


def test_a_running_a_judged_and_a_closed_contest(paths: AgentPaths) -> None:
    """도는 겨룸은 지금까지의 견줌을, 판정한 겨룸은 답과 답을 낸 때의 견줌을 보인다. 뒤에 자료가 바뀌어도 판정한 겨룸의 수는
    같다. 사람이 닫은 것은 답이 없다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, 0, 13, gain=0.8)
    check_contests(paths, now=_after(14))
    running = _view(paths, _after(14))
    contest = running["contest"]
    assert (contest["state"], contest["answers"], contest["ended_at"]) == ("open", None, None)
    assert [item["decision"] for item in contest["checks"]] == ["wait"]
    arm = next(item for item in running["arms"] if item["arm"] == MODEL)
    assert (arm["agent"], arm["version"], arm["n"], arm["without_value"], arm["bases"]) == ("model", 1, 104, 0, 8)
    assert len(running["weekly"][MODEL]) == 13 == len(contest["comparison"][MODEL]["by_week"])
    assert set(running["weekly"][MODEL][0]) == {"week", "n", "n_control", "difference"}
    _weeks(paths, 13, 13, gain=0.8)
    check_contests(paths, now=_after(27))
    judged = _view(paths, _after(27))["contest"]
    assert judged["state"] == "judged" and judged["answers"] == {MODEL: "passed"} and judged["checks"][-1]["check"] == 2
    _weeks(paths, 26, 10, gain=-9.0)
    later = _view(paths, _after(40))
    assert later["contest"] == judged and len(later["weekly"][MODEL]) == 36
    open_contest(paths, [MODEL], now=_after(40))
    close_contest(paths, now=_after(41))
    closed = _view(paths, _after(41))
    assert (closed["contest"]["state"], closed["contest"]["closed_by"], closed["contest"]["answers"]) == ("closed", "person", None)
    assert closed["contests"] == {"judged_early": 1, "judged_at_end": 0, "closed": 1, "open": 0,
                                  "chance_at_most": pytest.approx(1 - 0.95 ** 2)}


def test_every_answer_and_reason_of_the_code_is_in_the_document() -> None:
    """코드가 낼 수 있는 답, 결정, 판정하지 못한 까닭이 앱 담당이 보는 문서의 그 칸에 모두 있다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    text = (Path(__file__).resolve().parents[4] / "knowledge/semantic/design/EngineApi.md").read_text()
    answers = set(re.findall(r'answers\[arm\] = "(\w+)"', inspect.getsource(judge)))
    answers |= set(re.findall(r'answers\.get\(arm, "(\w+)"\)', inspect.getsource(decide)))
    reasons = set(re.findall(r'return "(\w+)"', inspect.getsource(blocked)))
    assert answers == {"passed", "not_passed", "worse", "undecided"} and reasons == {"few", "failures_differ"}
    rows = {name: next(line for line in text.splitlines() if line.startswith(f"| `contest.{name}")) for name in ("answers", "checks")}
    assert all(f"`{word}`" in rows["answers"] for word in answers)
    assert all(f"`{word}`" in rows["checks"] for word in reasons | {"wait", "judged", "closed"})


@pytest.mark.parametrize("number", ["1e999", "-1e999", "1e308", "1" + "0" * 400])
@pytest.mark.parametrize("place", ["scores", "check"])
def test_numbers_too_large_to_count_are_a_broken_record(paths: AgentPaths, number: str, place: str) -> None:
    """성적표의 줄이나 굳힌 판정에 셈할 수 없게 큰 수가 있으면 답을 내지 못하는 것이 아니라 `broken`으로 답한다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, 0, 26, gain=0.8)
    check_contests(paths, now=_after(27))
    file = paths.runs_dir("execute") / ("scores.jsonl" if place == "scores" else "contests/000001-check-2.json")
    text = file.read_text()
    changed = re.sub(r'("m"|"difference"): [-0-9.e]+', lambda found: f"{found[1]}: {number}", text, count=1)
    assert changed != text and _view(paths, _after(27))["records"] == "ok"
    file.write_text(changed)
    found = _view(paths, _after(27))
    assert found["records"] == "broken" and found["unreadable"] == ["records"] and found["contest"] is None
    if place == "scores":  # 주간 요약과 판정도 그 줄로 셈하지 않는다.
        assert summarize(paths) == {"broken": 1}


@pytest.mark.parametrize("file", ["scores.jsonl", "contests/000001.json"])
def test_a_broken_record_empties_only_its_part(paths: AgentPaths, file: str) -> None:
    """깨진 성적표나 겨룸은 `broken`이고 0으로 보이지 않는다. 이번 주의 몫은 그대로 보인다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, 0, 1, gain=0.8)
    (paths.runs_dir("execute") / file).write_text("{broken\n{}\n")
    found = _view(paths, _after(1))
    assert (found["records"], found["arms"], found["weekly"], found["contests"]) == ("broken", [], {}, None)
    assert "records" in found["unreadable"] and found["week"]["model"]["used"] == 0
