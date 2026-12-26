"""성적표의 기록과 겨룸(평가·진화 순환의 단계 2): 끝난 실험의 고르기 값을 한 줄로 굳히고, 겨룸을 분기 끝마다 보아 한 번
판정해 답을 굳힌다. 셈은 scoreboard의 순수 함수다.

믿는 코드(제안 실행기, 주간 요약, 사람의 명령)만 쓴다. 확인 장부의 자리를 받지 않고, 모델 보기를 쓰는 코드는 이 파일들을
읽지 않는다. LLM의 글에는 아무것도 들지 않는다.

    python -m roboframework.agents.scores show|open|close

@doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
"""

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import (
    append_line,
    create_json,
    file_lock,
    read_json,
    read_lines,
    trim_unfinished_line,
)
from roboframework.agents.model import PROMPT_VERSION, ProposalProblem, experiment_id_of
from roboframework.agents.model_view import (
    ModelAttempt,
    correlation,
    is_open_attempt,
    read_attempts,
    reason_parts,
)
from roboframework.agents.paths import AgentPaths
from roboframework.agents.proposals import (
    PROPOSAL_MAX_BYTES,
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
    proposal_from_record,
    week_of,
)
from roboframework.agents.random_model import RANDOM_VERSION
from roboframework.agents.scoreboard import (
    FINAL_CHECK,
    GATE1_MIN_M,
    ScoreRow,
    arm_metrics,
    compare,
    decide,
    first_runs,
)

# 굳힌 줄(`runs/execute/scores.jsonl`)과, 자식이 쓴 CPU 시간을 끝난 때 적는 파일(`runs/execute/cpu.jsonl`).
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
SCORES_FILE = "scores.jsonl"
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
CPU_FILE = "cpu.jsonl"
# 겨룸의 폴더(`runs/execute/contests/`)와 모양.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
CONTESTS_FOLDER = "contests"
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
CONTEST_FORMAT = "roboframework.agent-contest"
# 성적표에 드는 제안하는 쪽.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
SCORED_AGENTS = ("model", "random")
# 지금 돌릴 수 있는 모델 에이전트의 판들(판 파일이 생기는 단계 4까지는 하나)과 무작위 제안기의 판. 겨룸은 이것으로만 연다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
MODEL_ARMS: tuple[str, ...] = (f"model:{PROMPT_VERSION}",)
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
CONTROL_ARM = f"random:{RANDOM_VERSION}"
# 겨룸의 분기는 시작한 주부터 이만큼의 주다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
CHECK_WEEKS = 13
_GATE_FIELDS = ("first_day", "last_day", "m", "sharpe", "t_ic", "t_money", "annual_cost")
_STATUSES = ("measured", "not_measurable", "failed")
_FAILED = re.compile(r"attempt ([0-9]+) \w+")
# 시작한 시도가 끝나지 않은 채 사람에게 남긴 표시의 까닭(ProposalLeftForPerson). 사람이 닫으면 앞에 `closed_by_person: `이 붙는다.
_CUT = re.compile(r"(?:closed_by_person: )?left_for_person: (?:killed:\w+ )?attempt ([0-9]+)(?: unfinished)?")
_PROPOSAL_NAME = re.compile(r"([0-9]{6})\.json")
_MAX_BYTES = 64 * 1024 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))


def arm_of(agent: str, proposal: Proposal) -> str:
    """제안의 팔 `<낸 쪽>:<판>`. 판은 낸 때 제안 파일에 적은 것이고, 없으면 0이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    return f"{agent}:{proposal.version or 0}"


def _runs(paths: AgentPaths) -> Path:
    return paths.runs_dir("execute")


def _proposals(paths: AgentPaths, agent: str) -> Iterator[tuple[int, Proposal, Mapping[str, Any]]]:
    # 표시가 있는 실험 제안을 번호 차례로. 깨진 제안과 표시는 건너뛴다.
    queue = ProposalQueue(paths)
    folder = paths.proposals_dir(agent)
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return
    for name in names:
        match = _PROPOSAL_NAME.fullmatch(name)
        if match is None:
            continue
        number = int(match.group(1))
        try:
            mark = queue.mark(agent, number)
            if mark is None:
                continue
            proposal = proposal_from_record(read_json(folder / name, PROPOSAL_MAX_BYTES))
        except (AgentFileError, ValueError):
            continue
        if proposal.kind is ProposalKind.EXPERIMENT:
            yield number, proposal, mark


def note_cpu(paths: AgentPaths, tag: str, cpu_seconds: float | None) -> None:
    """제안의 지문과 그 자식이 쓴 CPU 시간을 적는다(모르면 아무것도 하지 않음). 한 제안의 자식이 여럿이면 줄도 여럿이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    if cpu_seconds is None:
        return
    path = _runs(paths) / CPU_FILE
    trim_unfinished_line(path)
    append_line(path, {"tag": tag, "cpu_seconds": round(cpu_seconds, 1)})


def _cpu_times(paths: AgentPaths) -> dict[str, float]:
    found: dict[str, float] = {}
    try:
        lines = read_lines(_runs(paths) / CPU_FILE, _MAX_BYTES)
    except AgentFileError:
        return {}
    for line in lines:
        value = line.get("cpu_seconds")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            found[str(line.get("tag"))] = round(found.get(str(line.get("tag")), 0.0) + value, 1)
    return found


def _attempt_number(mark: Mapping[str, Any]) -> int | None:
    # 돈 제안의 시도 번호: done은 결과의 번호, 돌다 실패했거나 끊긴 것은 까닭에 적힌 번호. 없으면 None.
    if mark.get("state") == MarkState.DONE:
        number = (mark.get("result") or {}).get("attempt")
        return number if isinstance(number, int) and not isinstance(number, bool) else None
    reason = str(mark.get("reason"))
    match = _CUT.fullmatch(reason) or (_FAILED.fullmatch(reason) if mark.get("state") == MarkState.FAILED else None)
    return int(match.group(1)) if match else None


def _without_value(mark: Mapping[str, Any]) -> bool:
    # 돌았지만 끝내지 못한 것: failed로 닫혔거나(시도 기록이 없어도) 시작한 시도가 끊긴 채 사람에게 남음. 시작하지 못한
    # 것(기록 없는 started, 거절, 만료)은 아니다.
    return mark.get("state") == MarkState.FAILED or (
        mark.get("state") == MarkState.STARTED and _attempt_number(mark) is not None)


def score_line(agent: str, number: int, proposal: Proposal, mark: Mapping[str, Any],
               attempts: Mapping[int, ModelAttempt], cpu_seconds: float | None) -> dict[str, Any] | None:
    """돈 실험 제안 하나의 굳힐 줄. 끊긴 것과 시도 기록 없이 닫힌 것도 `failed`다. `done`인데 시도 기록을 찾지 못하면
    None(줄이 없는 것). 확인 장부와 관계없이 같은 줄이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    attempt_number = _attempt_number(mark)
    attempt = attempts.get(attempt_number or 0)
    failed = _without_value(mark)
    if attempt is None and not failed:
        return None
    nobody: frozenset[str] = frozenset()
    gate = attempt.gate1 if attempt is not None and not failed and is_open_attempt(attempt, nobody) else None
    status = "failed" if failed else "not_measurable" if gate is None else "measured"
    try:
        experiment_id = attempt.experiment_id if attempt is not None else experiment_id_of(proposal.file)
    except ProposalProblem:
        experiment_id = None
    nearest: list[float] = []
    nearest_passed: list[float] = []
    if attempt is not None and gate is not None:
        for other in attempts.values():
            if other.number >= attempt.number or other.gate1 is None or not is_open_attempt(other, nobody):
                continue
            found = correlation(other.gate1, gate)
            if found is None:
                continue
            nearest.append(abs(found))
            sharpe = other.gate1.get("sharpe")
            if float(other.gate1["m"]) >= GATE1_MIN_M and isinstance(sharpe, (int, float)) and sharpe > 0:
                nearest_passed.append(abs(found))
    kind, group, low_base = reason_parts(proposal.reason)
    values = {name: gate.get(name) if gate is not None else None for name in _GATE_FIELDS}
    return {
        "agent": agent, "number": number, "week": week_of(proposal.submitted_at), "run_week": mark.get("week"),
        "arm": arm_of(agent, proposal), "kind": kind, "group": group, "base": proposal.parent, "low_base": low_base,
        "experiment_id": experiment_id, "attempt": attempt_number, "status": status,
        "cut": failed and _FAILED.fullmatch(str(mark.get("reason"))) is None, **values,
        "nearest": max(nearest, default=None), "nearest_passed": max(nearest_passed, default=None),
        "cpu_seconds": cpu_seconds}


def read_scores(paths: AgentPaths) -> list[dict[str, Any]]:
    """굳힌 줄. 같은 (agent, number)는 앞의 것만이다. 가운데 줄이 깨졌거나 모양이 틀리면 AgentFileError.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    seen = set()
    found = []
    for line in read_lines(_runs(paths) / SCORES_FILE, _MAX_BYTES):
        numbers = [line.get(name) for name in ("m", "sharpe", "nearest", "nearest_passed", "cpu_seconds")]
        if not isinstance(line.get("number"), int) or line.get("status") not in _STATUSES or \
                not all(isinstance(line.get(name), str) for name in ("agent", "week", "arm")) or \
                any(value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)))
                    for value in numbers) or (line["status"] == "measured") != (line.get("m") is not None):
            raise AgentFileError(f"{SCORES_FILE} holds a line of a wrong shape")
        key = (line["agent"], line["number"])
        if key not in seen:
            seen.add(key)
            found.append(line)
    return found


def fill_scores(paths: AgentPaths, journal_dir: Path) -> int:
    """끝난 실험 제안 가운데 줄이 없는 것을 번호 차례로 더한다. 더한 수. 끝이 잘린 줄은 먼저 지운다. 기록의 가운데가
    깨졌으면 더하지 않고 AgentFileError. 실행기의 잠금을 쥔 채 부른다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    from roboframework.agents.execute import proposal_tag

    path = _runs(paths) / SCORES_FILE
    trim_unfinished_line(path)
    known = {(line["agent"], line["number"]) for line in read_scores(paths)}
    waiting = [(agent, number, proposal, mark) for agent in SCORED_AGENTS
               for number, proposal, mark in _proposals(paths, agent)
               if (agent, number) not in known and (mark.get("state") == MarkState.DONE or _without_value(mark))]
    if not waiting:
        return 0
    attempts = {item.number: item for item in read_attempts(journal_dir)}
    cpu = _cpu_times(paths)
    added = 0
    for agent, number, proposal, mark in waiting:
        line = score_line(agent, number, proposal, mark, attempts, cpu.get(proposal_tag(proposal)))
        if line is not None:
            append_line(path, line)
            added += 1
    return added


def unscored(paths: AgentPaths, known: Collection[tuple[str, int]]) -> dict[str, int]:
    """팔마다 돌았는데 줄이 없는 제안의 수: `done`인데 시도 기록을 찾지 못한 것과 아직 굳히지 않은 것.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    found: dict[str, int] = {}
    for agent in SCORED_AGENTS:
        for number, proposal, mark in _proposals(paths, agent):
            if (agent, number) not in known and (mark.get("state") == MarkState.DONE or _without_value(mark)):
                arm = arm_of(agent, proposal)
                found[arm] = found.get(arm, 0) + 1
    return found


def score_rows(lines: Sequence[Mapping[str, Any]]) -> list[ScoreRow]:
    """셈에 쓸 줄: 팔마다 같은 실험 ID는 맨 앞의 것만(first_runs).

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    return first_runs(ScoreRow(
        week=line["week"], arm=line["arm"], base=line.get("base"), m=line.get("m"), sharpe=line.get("sharpe"),
        experiment_id=line.get("experiment_id"), span=(line.get("first_day"), line.get("last_day")),
        nearest=line.get("nearest"), nearest_passed=line.get("nearest_passed"), cpu_seconds=line.get("cpu_seconds"))
        for line in lines)


def _monday(week: str) -> dt.date:
    year, number = week.split("-W")
    return dt.date.fromisocalendar(int(year), int(number), 1)


def _today(now: dt.datetime) -> dt.date:
    return now.astimezone(_KST).date()


def read_contests(paths: AgentPaths) -> list[dict[str, Any]]:
    """겨룸들(번호 차례). 연 기록에 `checks`(본 기록들), `state`(`open`, `judged`, `closed`), `ended_at`을 더한다. 깨졌거나
    모양이 틀리면 AgentFileError.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    folder = _runs(paths) / CONTESTS_FOLDER
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        match = _PROPOSAL_NAME.fullmatch(name)
        if match is None:
            continue
        try:
            contest = read_json(folder / name, _MAX_BYTES)
            if contest["format"] != CONTEST_FORMAT or contest["number"] != int(match.group(1)) or \
                    not 1 <= len(contest["arms"]) <= 2:
                raise ValueError(name)
            _monday(contest["start_week"])
            state, ended_at, checks = "open", None, []
            for check in range(1, FINAL_CHECK + 1):
                seen = read_json(_check_file(paths, contest["number"], check), _MAX_BYTES)
                if seen is None:
                    break
                checks.append(seen)
                if seen["decision"] != "wait":
                    state, ended_at = seen["decision"], seen["at"]
                    break
            person = read_json(folder / f"{contest['number']:06d}-closed.json", _MAX_BYTES)
            if state == "open" and person is not None:
                state, ended_at = "closed", person["at"]
        except (KeyError, TypeError, ValueError):
            raise AgentFileError(f"the contest record {name} has a wrong shape") from None
        found.append({**contest, "checks": checks, "state": state, "ended_at": ended_at,
                      "closed_by": "person" if state == "closed" and person is not None else None})
    return found


def _check_file(paths: AgentPaths, number: int, check: int) -> Path:
    return _runs(paths) / CONTESTS_FOLDER / f"{number:06d}-check-{check}.json"


def _last_week(contest: Mapping[str, Any]) -> dt.date:
    # 끝난 겨룸이 차지한 마지막 주의 월요일. 사람이 닫았으면 닫은 주이고, 시작하기 앞에 닫았어도 시작한 주는 차지한다.
    start = _monday(contest["start_week"])
    if contest["closed_by"] != "person":
        return start + dt.timedelta(weeks=len(contest["checks"]) * CHECK_WEEKS - 1)
    return max(start, _monday(week_of(dt.datetime.fromisoformat(contest["ended_at"]))))


def open_contest(paths: AgentPaths, arms: Sequence[str], *, now: dt.datetime, control: str = CONTROL_ARM) -> int:
    """겨룸을 연다. 판은 하나나 둘이고, 시작한 주는 now의 다음 주다(그 앞의 줄은 쓰지 않음). 지금 돌릴 수 없는
    판이거나, 열린 겨룸이 있거나, 앞 겨룸이 차지한 주와 겹치면 AgentRefused. 연 번호.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    if not 1 <= len(set(arms)) == len(arms) <= 2:
        raise AgentRefused("a contest holds one or two different versions")
    if not set(arms) <= set(MODEL_ARMS) or control != CONTROL_ARM:
        raise AgentRefused(f"no such version: a contest holds {', '.join(MODEL_ARMS)} against {CONTROL_ARM}")
    start = week_of(now + dt.timedelta(days=7))
    with file_lock(paths.lock_file("contests")):
        contests = read_contests(paths)
        if any(contest["state"] == "open" for contest in contests):
            raise AgentRefused("another contest is still open")
        taken = max((_last_week(contest) for contest in contests), default=None)
        if taken is not None and _monday(start) <= taken:
            raise AgentRefused(f"an earlier contest holds the weeks up to {taken.isoformat()}; open this one later")
        number = max((contest["number"] for contest in contests), default=0) + 1
        create_json(_runs(paths) / CONTESTS_FOLDER / f"{number:06d}.json", {
            "format": CONTEST_FORMAT, "format_version": 1, "number": number, "arms": sorted(arms), "control": control,
            "start_week": start, "opened_at": now.isoformat()})
        return number


def close_contest(paths: AgentPaths, *, now: dt.datetime) -> int:
    """열린 겨룸을 사람이 "판정 없이 닫음"으로 끝낸다. 열린 것이 없으면 AgentRefused. 닫은 번호.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    with file_lock(paths.lock_file("contests")):
        number = next((contest["number"] for contest in read_contests(paths) if contest["state"] == "open"), None)
        if number is None:
            raise AgentRefused("there is no open contest")
        create_json(_runs(paths) / CONTESTS_FOLDER / f"{number:06d}-closed.json",
                    {"format": CONTEST_FORMAT, "format_version": 1, "number": number, "at": now.isoformat()})
        return number


def contest_rows(contest: Mapping[str, Any], rows: Sequence[ScoreRow], *, until: int | None = None) -> list[ScoreRow]:
    """겨룸이 시작한 주부터(until이 있으면 until번째 분기 끝까지) **낸** 줄.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    start = _monday(contest["start_week"])
    end = dt.date.max if until is None else start + dt.timedelta(weeks=until * CHECK_WEEKS)
    return [row for row in rows if start <= _monday(row.week) < end]


def check_contests(paths: AgentPaths, *, now: dt.datetime) -> list[dict[str, Any]]:
    """열린 겨룸의 지난 분기 끝 가운데 아직 보지 않은 것을 차례로 본다. 분기 끝에서 한 주가 더 지난 뒤에만 보고, 본 기록이
    있으면 다시 셈하지 않는다. 새로 적은 기록들.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    if not (_runs(paths) / CONTESTS_FOLDER).is_dir():
        return []
    written = []
    with file_lock(paths.lock_file("contests")):
        contest = next((item for item in read_contests(paths) if item["state"] == "open"), None)
        if contest is None:
            return []
        rows = score_rows(read_scores(paths))
        for check in range(len(contest["checks"]) + 1, FINAL_CHECK + 1):
            due = _monday(contest["start_week"]) + dt.timedelta(weeks=check * CHECK_WEEKS + 1)
            if _today(now) < due:
                break
            used = contest_rows(contest, rows, until=check)
            found = {arm: compare(used, arm, contest["control"]) for arm in contest["arms"]}
            decision, reasons, answers = decide(found, check)
            record = {"format": CONTEST_FORMAT, "format_version": 1, "number": contest["number"], "check": check,
                      "at": now.isoformat(), "decision": decision, "reasons": reasons, "answers": answers,
                      "arms": {arm: {**asdict(item), "z": item.z} for arm, item in found.items()}}
            create_json(_check_file(paths, contest["number"], check), record)
            written.append(record)
            if decision != "wait":
                break
    return written


def keep_scores(paths: AgentPaths, journal_dir: Path, *, now: dt.datetime) -> str:
    """제안 실행기가 부르는 것: 빠진 줄을 채우고 겨룸을 본다. 성적표의 문제로 제안과 실험을 멈추지 않으므로 예외 대신
    `ok`나 `failed: <예외 이름>`을 돌려준다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    try:
        fill_scores(paths, journal_dir)
        check_contests(paths, now=now)
    except Exception as error:  # 어떤 기록이 어떻게 깨졌어도 실행기는 돈다.
        return f"failed: {type(error).__name__}"
    return "ok"


def _spent_krw(paths: AgentPaths) -> float | None:
    # 모델 에이전트의 호출 기록에 적힌 원화의 합. 줄에 든 판이 하나일 때만 그 판의 것으로 쓴다.
    runs = paths.runs_dir("model")
    try:
        names = sorted(os.listdir(runs))
        lines = [line for name in names if name.isdigit() for line in read_lines(runs / name / "calls.jsonl", _MAX_BYTES)]
        total = sum(float(line["cost_krw"]) for line in lines if line.get("cost_krw") is not None)
    except (OSError, AgentFileError, ValueError, TypeError):
        return None
    return total if math.isfinite(total) else None


def summarize(paths: AgentPaths) -> dict[str, Any] | None:
    """주간 요약과 `show`에 쓸 것: 팔마다의 지표와 줄이 없는 수, 겨룸의 수(마감 앞과 마감에 판정함, 판정 없이 닫음, 진행
    중)와 마지막 겨룸. 성적표도 겨룸도 없으면 None,
    읽을 수 없으면 `{"broken": 1}`. 읽기만 한다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    try:
        return _summarize(paths)
    except Exception:  # 어떤 기록이 어떻게 깨졌어도 멈춤 버튼이 든 주간 요약은 간다.
        return {"broken": 1}


def _summarize(paths: AgentPaths) -> dict[str, Any] | None:
    lines, contests = read_scores(paths), read_contests(paths)
    if not lines and not contests:
        return None
    rows = score_rows(lines)
    missing = unscored(paths, {(line["agent"], line["number"]) for line in lines})
    arms = {}
    models = {line["arm"] for line in lines if line["agent"] == "model"}
    for arm in sorted({row.arm for row in rows} | set(missing)):
        metrics = arm_metrics([row for row in rows if row.arm == arm],
                              spent_krw=_spent_krw(paths) if models == {arm} else None)
        arms[arm] = {**asdict(metrics), "unscored": missing.get(arm, 0)}
    counts = {state: sum(contest["state"] == state for contest in contests) for state in ("closed", "open")}
    judged = [len(contest["checks"]) for contest in contests if contest["state"] == "judged"]
    counts |= {"judged_early": sum(check < FINAL_CHECK for check in judged),
               "judged_at_end": sum(check >= FINAL_CHECK for check in judged)}
    last = None
    if contests:
        contest = contests[-1]
        used = contest_rows(contest, rows)
        last = {**contest, "now": {arm: asdict(found) | {"z": found.z} for arm in contest["arms"]
                                   for found in (compare(used, arm, contest["control"]),)}}
    return {"arms": arms, "contests": {**counts, "chance_at_most": 1 - 0.95 ** len(contests)}, "last": last}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.scores`: `show`(읽기만), `open`(겨룸을 엶), `close`(판정 없이 닫음). 결과를
    JSON으로 찍고 0, 거절이면 2.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.scores")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="show the scoreboard and the last contest; writes nothing")
    opening = commands.add_parser("open", help="open a contest that starts next week")
    opening.add_argument("--arm", action="append", required=True, help="a prompt version, such as model:1 (at most two)")
    opening.add_argument("--control", default=CONTROL_ARM)
    commands.add_parser("close", help="close the open contest without a decision")
    options = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.env import refuse_forbidden
    from roboframework.agents.paths import agents_root, check_folders

    try:
        refuse_forbidden(env)
        paths = AgentPaths(agents_root(env))
        if not paths.root.is_dir():
            raise AgentRefused("the agents folder does not exist")
        check_folders(paths)
        now = dt.datetime.now(dt.UTC)
        if options.command == "open":
            shown: Any = {"opened": open_contest(paths, options.arm, now=now, control=options.control)}
        elif options.command == "close":
            shown = {"closed": close_contest(paths, now=now)}
        else:
            shown = summarize(paths)
    except (AgentRefused, AgentFileError, OSError, ValueError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps(shown, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
