"""앱이 보는 성적표(`GET /v1/agents/scoreboard`의 문서): 없음·깨짐·꺼짐, 겨룸의 답, 숨긴 것, 읽기만 하기.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import datetime as dt
import inspect
import json
import re
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders, prompts
from roboframework.agents.files import append_line, write_json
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


_EMPTY = dict.fromkeys(("spent_krw", "unknown_calls", "checked", "dropped", "drop_rate"))
_OK = {"arm": MODEL, "version": 1, "state": "ok", "spent_krw": 30.5, "unknown_calls": 1, "checked": 4, "dropped": 1, "drop_rate": 0.25}


def _run(paths: AgentPaths, number: int, *, digest: str | None = None, costs: tuple = ("10.5", "20", None)) -> Path:
    folder = paths.runs_dir("model") / f"{number:06d}"
    write_json(folder / "run.json", {"prompt_sha256": digest or prompts.PROMPT_PINS[1], "started_at": OPENED.isoformat()})
    for cost in costs:
        append_line(folder / "calls.jsonl", {"outcome": "llm:network" if cost is None else "ok", "cost_krw": cost})
    append_line(folder / "calls.jsonl", {"outcome": "refused:budget", "cost_krw": None})
    append_line(folder / "plan.jsonl", {"type": "notes", "checked": 4, "dropped": 1})
    write_json(folder / "result.json", {"calls": {"free": 0, "paid": sum(cost is not None for cost in costs)}})
    return folder


def test_costs_are_shown_without_scores_and_apart_from_records(paths: AgentPaths) -> None:
    """돈 실행이 없으면 `none`이다. 성적표도 겨룸도 없을 때(`arms`는 그대로 `[]`)와 성적표가 깨졌을 때도 쌓인 비용은 보인다.
    원화를 모르는 호출은 수로 센다. 실행 기록을 쓰기 앞에 죽은 빈 폴더와, 판으로 적히지 않은 글로 돈 실행은 합을 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    assert _view(paths, OPENED)["costs"] == [{"arm": MODEL, "version": 1, "state": "none", **_EMPTY}]
    _run(paths, 1)
    (paths.runs_dir("model") / "000002").mkdir()
    _run(paths, 3, digest="0" * 64)
    found = _view(paths, OPENED)
    assert (found["records"], found["arms"], found["unreadable"], found["costs"]) == ("none", [], [], [_OK])
    open_contest(paths, [MODEL], now=OPENED)
    _weeks(paths, 0, 1, gain=0.8)
    found = _view(paths, _after(1))
    assert found["records"] == "ok" and found["costs"] == [_OK]
    assert {name: found["arms"][0][name] for name in ("spent_krw", "checked", "dropped")} == {
        "spent_krw": 30.5, "checked": 4, "dropped": 1}
    (paths.runs_dir("execute") / "scores.jsonl").write_text("{broken\n{}\n")
    found = _view(paths, _after(1))
    assert (found["records"], found["unreadable"], found["costs"]) == ("broken", ["records"], [_OK])


def test_a_run_without_calls_costs_nothing(paths: AgentPaths) -> None:
    """돌았지만 부르지 않은 실행만 있으면 `none`이 아니라 0인 `ok`다. 버린 비율은 없다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    write_json(paths.runs_dir("model") / "000001" / "run.json", {"prompt_sha256": prompts.PROMPT_PINS[1]})
    assert _view(paths, OPENED)["costs"] == [{
        "arm": MODEL, "version": 1, "state": "ok", "spent_krw": 0.0, "unknown_calls": 0, "checked": 0, "dropped": 0,
        "drop_rate": None}]


@pytest.mark.parametrize(("file", "text"), [
    ("calls.jsonl", "{/secret/path\n{}\n"), ("calls.jsonl", None), ("plan.jsonl", "{broken\n{}\n"), ("result.json", "{"),
    ("run.json", "{"), ("run.json", None), ("run.json", "{}"), ("run.json", '{"prompt_sha256": "short"}'),
    ("plan.jsonl", '{"checked": 1, "dropped": 2}\n'), ("plan.jsonl", '{"checked": 1e999}\n'),
    *(("calls.jsonl", '{"outcome": "ok", "cost_krw": "1"}\n' + '{"outcome": "ok", "cost_krw": %s}\n' % cost)
      for cost in ('"-5"', '"NaN"', '"1e999"', '"1e200"', '"/secret/path"', "[]", '""')),
    ("calls.jsonl", '{"outcome": "ok", "cost_krw": "1"}\n'),
    *(("calls.jsonl", '{"outcome": "ok", "cost_krw": "1"}\n' * 2 + '{"outcome": "ok", "cost_krw": %s}\n' % cost)
      for cost in ("true", "false")),
    ("calls.jsonl", '{"outcome": "ok", "cost_krw": "1"}\n' * 2 + '{"outcome": "llm:empty", "cost_kr'),
    ("plan.jsonl", None), ("plan.jsonl", ""), ("plan.jsonl", '{"type": "proposal"}\n'),
    ("plan.jsonl", '{"type": "proposal"}\n{"type": "notes", "checked": 4, "dro'),
    *(("plan.jsonl", '{"checked": %s, "dropped": 0}\n' % count) for count in ("null", "true", "-1", "1.0", '"1"')),
    ("plan.jsonl", '{"checked": 1, "dropped": null}\n'), ("plan.jsonl", '{"checked": 1}\n'),
    ("result.json", "null"), ("result.json", "[]"), ("result.json", "{}"), ("result.json", '{"calls": null}'),
    ("result.json", '{"calls": []}'), ("result.json", '{"calls": {"free": 0}}'),
    *(("result.json", '{"calls": {"free": 0, "paid": %s}}' % count) for count in ("null", "true", "-1", "1.0", '"1"')),
])
def test_a_short_sum_is_broken_and_has_no_value(paths: AgentPaths, file: str, text: str | None) -> None:
    """실행 하나의 기록을 읽지 못하거나, 호출의 줄이 빠졌거나, 셈할 수 없는 값이 있으면 그 판은 `broken`이고 값이 없다. 다른 칸은
    그대로고 경로와 오류의 글은 나오지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    _run(paths, 1)
    folder = _run(paths, 2)
    if text is None:
        (folder / file).unlink()
    else:
        (folder / file).write_text(text)
    found = _view(paths, OPENED)
    assert found["costs"] == [{"arm": MODEL, "version": 1, "state": "broken", **_EMPTY}]
    assert (found["records"], found["unreadable"]) == ("none", [])
    shown = json.dumps(found)
    assert "secret" not in shown and str(paths.root) not in shown and "Error" not in shown


def test_a_run_that_ended_without_an_answer_or_was_cut_is_not_broken(paths: AgentPaths) -> None:
    """답을 하나도 받지 못하고 끝난 실행은 계획이 없어도 `ok`다. 끝 기록이 없는 끊긴 실행의 잘린 끝 줄은 알 수 없어 앞의 줄까지
    센다(문서에 적은 한계).

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    folder = _run(paths, 1, costs=(None,))
    (folder / "plan.jsonl").unlink()
    row = _view(paths, OPENED)["costs"][0]
    assert (row["state"], row["spent_krw"], row["unknown_calls"], row["checked"]) == ("ok", 0, 1, 0)
    folder = _run(paths, 2)
    (folder / "result.json").unlink()
    (folder / "plan.jsonl").write_text('{"type": "notes", "checked": 4')
    row = _view(paths, OPENED)["costs"][0]
    assert (row["state"], row["spent_krw"], row["checked"]) == ("ok", 30.5, 0)


def test_each_version_has_its_own_state(paths: AgentPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """한 판의 기록이 깨져도 다른 판의 비용은 보인다. 어느 판의 것인지 모르는 실행이 있거나 폴더를 읽지 못하면 모든 판이
    `broken`이다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    monkeypatch.setattr(prompts, "PROMPT_PINS", {**prompts.PROMPT_PINS, 2: "2" * 64, 3: "3" * 64})
    _run(paths, 1)
    folder = _run(paths, 2, digest="2" * 64)
    (folder / "calls.jsonl").write_text("{\n{}\n")

    def states() -> dict[str, str]:
        return {item["arm"]: item["state"] for item in _view(paths, OPENED)["costs"]}

    assert states() == {"model:1": "ok", "model:2": "broken"}
    (folder / "run.json").write_text("{")
    assert states() == {"model:1": "broken"}
    for path in sorted(paths.runs_dir("model").rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    paths.runs_dir("model").rmdir()
    paths.runs_dir("model").write_text("not a folder")
    assert states() == {"model:1": "broken"}


def test_the_examples_of_the_document_have_the_fields_of_the_code(paths: AgentPaths) -> None:
    """문서의 온전한 예마다 바깥의 칸과 `costs`의 칸이 코드가 내는 것과 같다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    text = (Path(__file__).resolve().parents[4] / "knowledge/semantic/design/EngineApi.md").read_text()
    part = text.split("#### 2.26.1 성적표")[1].split("### 2.27")[0]
    examples = [json.loads(piece) for piece in re.findall(r"```json\n(.*?)```", part, flags=re.S)]
    full = [item for item in examples if "now" in item]
    found = _view(paths, OPENED)
    assert len(full) == 3 and all(list(item) == list(found) for item in full)
    rows = [row for item in full for row in item["costs"]] + [item for item in examples if "arm" in item]
    assert [row["state"] for row in rows] == ["none", "ok", "ok", "broken"]
    assert all(list(row) == list(found["costs"][0]) for row in rows)
