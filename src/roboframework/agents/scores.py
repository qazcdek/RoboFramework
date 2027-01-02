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
from roboframework.agents.model import PLAN_FILE, ProposalProblem, experiment_id_of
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
from roboframework.agents import prompts
from roboframework.agents.prompts import (
    FIRST_VERSION,
    asked_days,
    known_versions,
    latest_version,
    load_prompt,
    model_runs,
    next_version,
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
# 지금 돌릴 수 있는 모델 에이전트의 판들(판 파일이 있는 것)과 무작위 제안기의 판. 겨룸은 이것으로만 연다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
MODEL_ARMS: tuple[str, ...] = tuple(f"model:{version}" for version in known_versions())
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


# 기록의 수로 받는 가장 큰 크기. 넘으면(끝없는 수도) 제곱의 합을 셀 수 없어 깨진 기록으로 본다.
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
MAX_NUMBER = 1e100


def read_scores(paths: AgentPaths) -> list[dict[str, Any]]:
    """굳힌 줄. 같은 (agent, number)는 앞의 것만이다. 가운데 줄이 깨졌거나 모양이 틀리거나 수가
    MAX_NUMBER보다 크면 AgentFileError.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    seen = set()
    found = []
    for line in read_lines(_runs(paths) / SCORES_FILE, _MAX_BYTES):
        numbers = [line.get(name) for name in ("m", "sharpe", "nearest", "nearest_passed", "cpu_seconds")]
        if not isinstance(line.get("number"), int) or line.get("status") not in _STATUSES or \
                not all(isinstance(line.get(name), str) for name in ("agent", "week", "arm")) or \
                any(value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or
                                           not abs(value) <= MAX_NUMBER)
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
            chosen = _chosen(paths, contest["number"])
            if state == "open" and person is not None:
                state, ended_at = "closed", person["at"]
        except (KeyError, TypeError, ValueError):
            raise AgentFileError(f"the contest record {name} has a wrong shape") from None
        found.append({**contest, "checks": checks, "state": state, "ended_at": ended_at,
                      "closed_by": "person" if state == "closed" and person is not None else None,
                      "versions": _versions(contest), "chosen": chosen})
    return found


def _versions(contest: Mapping[str, Any]) -> list[int]:
    # 그 겨룸 동안 돌리는 판들. 둘이면 앞의 것이 지금 판이다.
    versions = contest["versions"]
    if not isinstance(versions, list) or not 1 <= len(versions) <= 2 or \
            not all(isinstance(item, int) and not isinstance(item, bool) for item in versions):
        raise ValueError("versions")
    return versions


def _chosen(paths: AgentPaths, number: int) -> int | None:
    # 겨룸이 끝난 뒤 사람이 고른 판. 아직이면 None.
    found = read_json(_runs(paths) / CONTESTS_FOLDER / f"{number:06d}-chosen.json", _MAX_BYTES)
    if found is None:
        return None
    if not isinstance(found["version"], int) or isinstance(found["version"], bool):
        raise ValueError("chosen")
    return found["version"]


def current_versions(paths: AgentPaths) -> tuple[int, tuple[int, ...], str | None]:
    """(지금 판, 지금 돌리는 판들, 번갈기의 첫 주). 지금 판은 사람이 마지막으로 고른 것(없으면 FIRST_VERSION)의 자리를 잇는
    판(latest_version)이다. 마지막 겨룸이 두 판의 것이고 **열려 있으면** 둘이다. 판정이 굳거나 닫히면 사람이 고르기 앞에도
    지금 판 하나다. 겨룸의 기록이 깨졌거나, 열린 겨룸의 판을 다른 판이 이었으면 AgentFileError. 지금까지 판이 하나뿐이면
    (PROMPT_PINS의 줄이 하나) 기록을 읽지 않는다. 판 파일이 있는지는 보지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    if len(prompts.PROMPT_PINS) == 1:
        return FIRST_VERSION, (FIRST_VERSION,), None
    current, versions, start = FIRST_VERSION, (FIRST_VERSION,), None
    for contest in read_contests(paths):
        number, running, chosen = contest["number"], contest["versions"], contest["chosen"]
        if latest_version(running[0]) != latest_version(current) or (chosen is not None and chosen not in running):
            raise AgentFileError(f"the version record of contest {number} does not follow the one before it")
        if contest["state"] == "open" and any(latest_version(version) != version for version in running):
            raise AgentFileError(f"the prompts of the open contest {number} were replaced; close it")
        current = running[0] if chosen is None else chosen
        both = len(running) == 2 and chosen is None and contest["state"] == "open"
        versions, start = (tuple(running), contest["start_week"]) if both else ((current,), None)
    current = latest_version(current)
    return current, versions if start is not None else (current,), start


def todays_version(paths: AgentPaths, now: dt.datetime) -> int:
    """이번 회차에 돌릴 판. 겨룸이 시작하는 주부터 두 판을 하루씩 번갈아 쓴다(next_version). 기록이나, 지금 판과 열린 겨룸의
    판 가운데 하나라도 그 파일을 읽지 못하거나 지문이 다르면 AgentFileError다. 다른 판으로 바꿔 가지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    version, versions, start = current_versions(paths)
    for needed in versions:
        load_prompt(needed)
    if start is not None and _today(now) >= _monday(start):
        asked, given_up = asked_days(paths, versions, _monday(start))
        version = next_version(versions, asked, _today(now), given_up=given_up)
    return version


def _frozen_answer(contests: Sequence[Mapping[str, Any]], version: int, control: str) -> str | None:
    # 그 판이 이 무작위 제안기와 견줘 마지막으로 받은 굳힌 답. 판정한 적이 없으면 None.
    for contest in reversed(contests):
        if contest["state"] == "judged" and contest["control"] == control:
            answer = contest["checks"][-1]["answers"].get(f"model:{version}")
            if answer in ("passed", "not_passed", "worse"):
                return answer
    return None


def recommend(contests: Sequence[Mapping[str, Any]]) -> int | None:
    """마지막 겨룸이 끝났고 사람이 아직 고르지 않았을 때 추천할 판. 굳힌 답만 본다: 지금 판이 지났으면(앞 겨룸의 답도)
    그대로, 아니고 새 판이 지났으면 새 판, 지난 판이 없으면(판정 없이 닫음도) 지금 판이다. 두 판의 답은 모두 그 겨룸의
    무작위 제안기와 견준 것만 쓴다. 뒤에 무작위 제안기의 판이 바뀌어도 추천은 같다. 추천할 때가 아니면 None.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    last = contests[-1] if contests else None
    if last is None or last["state"] == "open" or len(last["versions"]) != 2 or last["chosen"] is not None:
        return None
    current, new = last["versions"]
    answers = last["checks"][-1]["answers"] if last["state"] == "judged" else {}
    if _frozen_answer(contests, current, last["control"]) != "passed" and answers.get(f"model:{new}") == "passed":
        return new
    return current


def choose_version(paths: AgentPaths, arm: str, *, now: dt.datetime) -> int:
    """사람이 끝난 겨룸 뒤 다음 회차부터 돌릴 판을 정한다. 지금 판을 그대로 두는 것은 추천(recommend)과 관계없이 받고, 새 판은
    추천이고 판 파일이 있을 때만 받는다. 번호를 다시 매겼으면 옛 번호와 새 번호를 모두 받는다. 그 밖의 판, 끝나지 않은 겨룸, 이미 고른 겨룸은 AgentRefused. 겨룸의 번호.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    with file_lock(paths.lock_file("contests")):
        contests = read_contests(paths)
        recommended = recommend(contests)
        if recommended is None:
            raise AgentRefused("there is no ended contest of two versions to choose from")
        last = contests[-1]
        current = last["versions"][0]
        version = next((item for item in (current, recommended)
                        if arm in (f"model:{item}", f"model:{latest_version(item)}")), None)
        if version is None:
            raise AgentRefused(f"only the current model:{current} or the recommended model:{recommended} can be chosen; "
                               "another version needs a new contest")
        if version != current:
            _require_prompt(latest_version(version))
        create_json(_runs(paths) / CONTESTS_FOLDER / f"{last['number']:06d}-chosen.json", {
            "format": CONTEST_FORMAT, "format_version": 1, "number": last["number"], "version": version,
            "recommended": recommended, "from": current, "answers": last["checks"][-1]["answers"] if last["checks"] else {},
            "at": now.isoformat()})
        return last["number"]


def _check_file(paths: AgentPaths, number: int, check: int) -> Path:
    return _runs(paths) / CONTESTS_FOLDER / f"{number:06d}-check-{check}.json"


def _last_week(contest: Mapping[str, Any]) -> dt.date:
    # 끝난 겨룸이 차지한 마지막 주의 월요일. 사람이 닫았으면 닫은 주이고, 시작하기 앞에 닫았어도 시작한 주는 차지한다.
    start = _monday(contest["start_week"])
    if contest["closed_by"] != "person":
        return start + dt.timedelta(weeks=len(contest["checks"]) * CHECK_WEEKS - 1)
    return max(start, _monday(week_of(dt.datetime.fromisoformat(contest["ended_at"]))))


def _require_prompt(version: int) -> None:
    try:
        load_prompt(version)
    except AgentFileError as error:
        raise AgentRefused(str(error)) from None


def open_contest(paths: AgentPaths, arms: Sequence[str], *, now: dt.datetime, control: str = CONTROL_ARM) -> int:
    """겨룸을 연다. 새 판을 주면 그 주부터 지금 판과 하루씩 번갈아 돈다. 그때 지금 판은 판정한 적이 없으면 겨룸에 함께
    들고, 있으면 들지 않는다(굳힌 답을 씀). 새 판은 하나만이다. 판은 하나나 둘이고, 시작한 주는 now의 다음 주다(그 앞의 줄은 쓰지 않음). 지금 돌릴 수 없는
    판이거나, 지금 판의 파일이 없거나 지문이 다르거나, 열린 겨룸이 있거나, 앞 겨룸이 차지한 주와 겹치면 AgentRefused. 연 번호.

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
        if recommend(contests) is not None:
            raise AgentRefused("choose a version from the last contest first")
        current = current_versions(paths)[0]
        _require_prompt(current)
        new = sorted(set(arms) - {f"model:{current}"})
        if len(new) > 1:
            raise AgentRefused(f"only one new version can run beside model:{current}")
        judged = _frozen_answer(contests, current, CONTROL_ARM) is not None
        if new:
            arms = new if judged else [f"model:{current}", *new]
        versions = [current, *(int(arm.partition(":")[2]) for arm in new)]
        number = max((contest["number"] for contest in contests), default=0) + 1
        create_json(_runs(paths) / CONTESTS_FOLDER / f"{number:06d}.json", {
            "format": CONTEST_FORMAT, "format_version": 1, "number": number, "arms": sorted(arms), "control": control,
            "versions": versions,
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


def version_costs(paths: AgentPaths) -> dict[str, dict[str, float]]:
    """팔(`model:<판>`)마다 쓴 원화(`spent_krw`)와, 코드가 검사한 제안(`checked`), 그 가운데 버린 것(`dropped`)의 수. 다시 물은
    것도 든다. 판은 실행 기록의 글 지문으로 안다. 기록을 읽지 못한 실행이 있으면 그 판은 뺀다(모자란 합을 보이지 않게).

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    found: dict[str, dict[str, float]] = {}
    broken = set()
    for folder, _, version in model_runs(paths):
        arm = f"model:{version}"
        total = found.setdefault(arm, {"spent_krw": 0.0, "checked": 0, "dropped": 0})
        try:
            for call in read_lines(folder / "calls.jsonl", _MAX_BYTES):
                total["spent_krw"] += float(call.get("cost_krw") or 0)
            for line in read_lines(folder / PLAN_FILE, _MAX_BYTES):
                for name in ("checked", "dropped"):
                    total[name] += int(line.get(name) or 0)
        except (OSError, AgentFileError, ValueError, TypeError):
            broken.add(arm)
    return {arm: total for arm, total in found.items() if arm not in broken and math.isfinite(total["spent_krw"])}


def version_cost_rows(paths: AgentPaths) -> list[dict[str, Any]]:
    """판마다의 비용의 상태와 값. 성적표와 겨룸의 기록은 보지 않는다. `state`는 `none`(그 판으로 돈 실행이 없음), `ok`,
    `broken`(읽지 못했거나 빠진 기록이 있음)이고, `ok`가 아니면 값은 모두 None이다. 어느 판의 것인지 알 수 없는 실행이 하나라도
    있으면 모든 판이 `broken`이다. 줄은 돌릴 수 있는 판과 기록이 있는 판이다. 읽기만 하고, 기록이 어떻게 깨졌어도 오류를 내지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#23-판과-고르기
    """
    versions = {digest: version for version, digest in prompts.PROMPT_PINS.items()}
    totals: dict[int, dict[str, Any]] = {}
    broken: set[int] = set()
    lost = False  # 폴더를 읽지 못했거나, 어느 판의 것인지 모르는 실행이 있음
    folder = paths.runs_dir("model")
    try:
        names = sorted(name for name in os.listdir(folder) if name.isdigit())
    except FileNotFoundError:
        names = []
    except OSError:
        names, lost = [], True
    for name in names:
        version = None
        try:
            try:
                digest = (read_json(folder / name / "run.json", _MAX_BYTES) or {})["prompt_sha256"]
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("prompt_sha256")
            except Exception:
                # 실행 기록을 쓰기 앞에 죽은 폴더에는 부른 것도 없다. 부른 것이 있으면 어느 판의 돈인지 모른다.
                lost |= any(read_lines(folder / name / file, _MAX_BYTES) for file in ("calls.jsonl", PLAN_FILE))
                continue
            version = versions.get(digest)
            if version is None:
                continue  # 판으로 적히지 않은 글로 돈 실행이다. 어느 판의 합에도 들지 않는다.
            total = totals.setdefault(version, {"spent_krw": 0.0, "unknown_calls": 0, "checked": 0, "dropped": 0})
            for key, value in _run_costs(folder / name).items():
                total[key] += value
        except Exception:
            if version is None:
                lost = True
            else:
                broken.add(version)
    found = []
    for version in sorted({*known_versions(), *totals}):
        total = totals.get(version)
        bad = lost or version in broken or (total is not None and max(total.values()) > MAX_NUMBER)
        values: dict[str, Any] = dict.fromkeys(("spent_krw", "unknown_calls", "checked", "dropped", "drop_rate"))
        if total is not None and not bad:
            values |= total | {"drop_rate": total["dropped"] / total["checked"] if total["checked"] else None}
        found.append({"arm": f"model:{version}", "version": version,
                      "state": "broken" if bad else "none" if total is None else "ok", **values})
    return found


def _run_costs(folder: Path) -> dict[str, float]:
    # 실행 하나의 비용. 셈할 수 없는 값이 있거나, 끝 기록(result.json)과 견주어 빠진 줄이 있으면 오류다(모자란 합을 내지 않는다).
    calls = read_lines(folder / "calls.jsonl", _MAX_BYTES)
    plan = [line for line in read_lines(folder / PLAN_FILE, _MAX_BYTES) if "checked" in line or "dropped" in line]
    values = [call.get("cost_krw") for call in calls]
    costs = [float(value) for value in values if value is not None]
    if any(isinstance(value, bool) for value in values) or not all(0 <= cost <= MAX_NUMBER for cost in costs):
        raise AgentFileError("a call has a wrong cost")
    if not all(_is_count(line.get("dropped")) and _is_count(line.get("checked")) and line["dropped"] <= line["checked"]
               for line in plan):
        raise AgentFileError("a plan has wrong counts")
    checked, dropped = (sum(line[name] for line in plan) for name in ("checked", "dropped"))
    if checked and not calls:
        raise AgentFileError("the calls of a run are missing")
    if os.path.lexists(folder / "result.json"):
        found = read_json(folder / "result.json", _MAX_BYTES)
        answered = [found["calls"][name] for name in ("free", "paid")]
        if not all(map(_is_count, answered)) or sum(call.get("outcome") == "ok" for call in calls) < sum(answered):
            raise AgentFileError("the calls of a run are missing")
        # 답을 하나라도 받고 끝난 실행은 검사한 수를 적은 줄을 남긴다(EngineEvolution.md 2.3).
        if sum(answered) and not plan or any(_is_cut(folder / name) for name in ("calls.jsonl", PLAN_FILE)):
            raise AgentFileError("the last line of a run is missing")
    return {"spent_krw": sum(costs), "checked": checked, "dropped": dropped,
            "unknown_calls": sum(call.get("cost_krw") is None and not str(call.get("outcome")).startswith("refused:")
                                 for call in calls)}


def _is_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _is_cut(path: Path) -> bool:
    # 줄바꿈 없이 끝난 파일인지. read_lines는 그런 끝 줄을 버린다.
    return path.is_file() and not (path.read_bytes() or b"\n").endswith(b"\n")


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


def _novelty(contest: Mapping[str, Any], rows: Sequence[ScoreRow]) -> dict[str, dict[str, Any]]:
    # 겨룸 동안(판정했으면 그 분기 끝까지) 두 판이 낸 것의 새로움 F_v: 관문 1을 지난 새것 / 돈 것. 두 판의 겨룸에만 있다.
    if len(contest["versions"]) != 2:
        return {}
    used = contest_rows(contest, rows, until=len(contest["checks"]) if contest["checks"] and
                        contest["closed_by"] is None and contest["state"] != "open" else None)
    found = {}
    for version in contest["versions"]:
        metrics = arm_metrics([row for row in used if row.arm == f"model:{version}"])
        found[f"model:{version}"] = {"n": metrics.n, "new": metrics.new, "new_share": metrics.new_share}
    return found


def _summarize(paths: AgentPaths) -> dict[str, Any] | None:
    lines, contests = read_scores(paths), read_contests(paths)
    if not lines and not contests:
        return None
    rows = score_rows(lines)
    missing = unscored(paths, {(line["agent"], line["number"]) for line in lines})
    arms = {}
    costs = version_costs(paths)
    for arm in sorted({row.arm for row in rows} | set(missing) | set(costs)):
        cost = costs.get(arm, {})
        metrics = arm_metrics([row for row in rows if row.arm == arm], spent_krw=cost.get("spent_krw"))
        arms[arm] = {**asdict(metrics), "unscored": missing.get(arm, 0), "spent_krw": cost.get("spent_krw"),
                     "checked": cost.get("checked"), "dropped": cost.get("dropped"),
                     "drop_rate": cost["dropped"] / cost["checked"] if cost.get("checked") else None}
    counts = {state: sum(contest["state"] == state for contest in contests) for state in ("closed", "open")}
    judged = [len(contest["checks"]) for contest in contests if contest["state"] == "judged"]
    counts |= {"judged_early": sum(check < FINAL_CHECK for check in judged),
               "judged_at_end": sum(check >= FINAL_CHECK for check in judged)}
    last = None
    if contests:
        contest = contests[-1]
        used = contest_rows(contest, rows)
        last = {**contest, "recommended": recommend(contests), "novelty": _novelty(contest, rows), "now": {arm: asdict(found) | {"z": found.z} for arm in contest["arms"]
                                   for found in (compare(used, arm, contest["control"]),)}}
    return {"arms": arms, "contests": {**counts, "chance_at_most": 1 - 0.95 ** len(contests)}, "last": last}


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄 `python -m roboframework.agents.scores`: `show`(읽기만), `open`(겨룸을 엶), `close`(판정 없이 닫음),
    `choose`(끝난 겨룸 뒤 지금 판을 두거나 추천된 새 판으로 바꿈). 결과를 JSON으로 찍고 0, 거절이면 2.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.scores")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="show the scoreboard and the last contest; writes nothing")
    opening = commands.add_parser("open", help="open a contest that starts next week")
    opening.add_argument("--arm", action="append", required=True, help="a prompt version, such as model:2; a new one runs every other day beside the current one")
    opening.add_argument("--control", default=CONTROL_ARM)
    commands.add_parser("close", help="close the open contest without a decision")
    choosing = commands.add_parser("choose", help="after a contest: keep the current version, or take the recommended new one")
    choosing.add_argument("arm", help="the current or the recommended version, such as model:2")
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
            number = open_contest(paths, options.arm, now=now, control=options.control)
            opened = read_contests(paths)[-1]
            shown: Any = {"opened": number, "start_week": opened["start_week"], "judges": opened["arms"],
                          "runs": [f"model:{version}" for version in opened["versions"]]}
        elif options.command == "choose":
            shown = {"chosen": options.arm, "contest": choose_version(paths, options.arm, now=now)}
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
