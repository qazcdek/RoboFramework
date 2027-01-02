"""앱이 보는 성적표(엔진 API의 `GET /v1/agents/scoreboard`). 읽기만 하고, 사람만 본다.

칸은 넣는 목록이다. 실험의 ID, 시도 번호, 확인과 홀드아웃의 값은 들지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#226-에이전트
"""

import datetime as dt
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from roboframework.agents import scores
from roboframework.agents.paths import AgentPaths
from roboframework.agents.prompts import load_prompt
from roboframework.agents.proposals import ProposalQueue, left_proposals, week_of
from roboframework.agents.scoreboard import compare
from roboframework.agents.settings import AgentSettings

_ARM_FIELDS = ("n", "passed", "pass_rate", "pass_low", "pass_high", "mean_m", "error_m", "new", "new_share", "bases",
               "top_base_share", "unscored", "spent_krw", "checked", "dropped", "drop_rate")
_COMPARE_FIELDS = ("weeks", "difference", "effective_bases", "z", "ran", "ran_control", "missing", "missing_control")
_CONTEST_FIELDS = ("number", "state", "closed_by", "start_week", "opened_at", "ended_at", "arms", "control", "versions",
                   "chosen", "recommended", "novelty")
_WEEK_FIELDS = ("week", "n", "n_control", "difference")


def scoreboard_view(paths: AgentPaths, settings: AgentSettings, *, now: dt.datetime) -> dict[str, Any]:
    """성적표의 문서. `records`는 `none`(기록 없음), `ok`, `broken`(깨짐)이고, 꺼져 있는지는 `enabled`다. 읽지 못한 쪽의
    칸은 비우고 `unreadable`에 이름을 적는다. 판마다의 비용(`costs`)은 `records`와 따로 읽고 줄마다 상태가 있다. 아무것도
    쓰지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#226-에이전트
    """
    unreadable: list[str] = []

    def read(name: str, reader: Callable[[], Any]) -> Any:
        try:
            return reader()
        except Exception:  # 한쪽이 깨져도 나머지는 보인다.
            unreadable.append(name)
            return None

    parts = read("records", lambda: _parts(paths))
    versions = read("versions", lambda: _versions(paths))
    usage = read("week", lambda: ProposalQueue(paths).week_usage(now))
    left = read("left", lambda: left_proposals(paths, now))
    return {
        "now": now.isoformat(), "enabled": settings.model_agent,
        "records": "broken" if "records" in unreadable else "none" if parts is None else "ok",
        **(parts or {"arms": [], "weekly": {}, "contests": None, "contest": None}),
        "costs": scores.version_cost_rows(paths), "versions": versions,
        "week": None if usage is None else {
            "week": week_of(now), "model": {"used": usage.model_runs, "cap": settings.model_share},
            "random": {"used": usage.random_runs, "cap": settings.weekly_random_runs},
            "all_runs": {"used": usage.runs, "cap": settings.weekly_runs}},
        "left": None if left is None else dict(sorted(Counter(row["agent"] for row in left).items())),
        "unreadable": unreadable,
    }


def _versions(paths: AgentPaths) -> dict[str, Any]:
    current, running, start = scores.current_versions(paths)
    for version in running:
        load_prompt(version)
    return {"current": current, "running": list(running), "alternating_from": start}


def _weeks(found: Any) -> list[dict[str, Any]]:
    return [{name: item[name] for name in _WEEK_FIELDS} for item in found]


def _parts(paths: AgentPaths) -> dict[str, Any] | None:
    board = scores.summarize(paths)
    if board is None:
        return None
    if "broken" in board:
        raise ValueError("records")
    arms = [{"arm": arm, "agent": arm.partition(":")[0], "version": int(arm.partition(":")[2]),
             **{name: item[name] for name in _ARM_FIELDS}, "without_value": item["n"] - item["measured"]}
            for arm, item in board["arms"].items()]
    rows = scores.score_rows(scores.read_scores(paths))
    weekly = {item["arm"]: _weeks(asdict(compare(rows, item["arm"], scores.CONTROL_ARM))["by_week"])
              for item in arms if item["agent"] == "model"}
    last = board["last"]
    judged = last is not None and last["state"] == "judged"
    contest = None if last is None else {
        **{name: last[name] for name in _CONTEST_FIELDS},
        "answers": last["checks"][-1]["answers"] if judged else None,
        "checks": [{"check": index, **_check(item)} for index, item in enumerate(last["checks"], start=1)],
        # 판정했으면 답을 낸 때 굳힌 견줌이다. 뒤에 든 줄로 답과 다른 수를 보이지 않는다.
        "comparison": {arm: {**{name: item[name] for name in _COMPARE_FIELDS}, "by_week": _weeks(item["by_week"])}
                       for arm, item in (last["checks"][-1]["arms"] if judged else last["now"]).items()}}
    found = {"arms": arms, "weekly": weekly, "contests": board["contests"], "contest": contest}
    _require_numbers(found)
    return found


def _require_numbers(value: Any) -> None:
    # 겨룸이나 비용의 기록에 든 너무 큰 수를 성한 값처럼 보이지 않는다(JSON으로 보낼 수도 없다).
    if isinstance(value, Mapping):
        value = value.values()
    elif not isinstance(value, (list, tuple)):
        if isinstance(value, (int, float)) and not abs(value) <= scores.MAX_NUMBER:
            raise ValueError("records")
        return
    for item in value:
        _require_numbers(item)


def _check(item: Mapping[str, Any]) -> dict[str, Any]:
    return {name: item[name] for name in ("at", "decision", "reasons")}
