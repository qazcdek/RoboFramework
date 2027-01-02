"""분기에 한 번, 사람에게 확인을 권할 모델 에이전트의 후보 하나를 고른다(17.5). 믿는 코드이고 LLM을 부르지 않는다.

굳힌 성적표와 시도 기록의 고르기 값만 읽는다. 확인 장부의 자리는 받지 않고, 어떤 명령도 부르지 않는다. 고른 것은 파일
하나로 남아 주간 요약에만 나오고, 보기와 LLM에게 보내는 글을 만드는 코드는 이 파일을 읽지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
"""

import datetime as dt
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import create_json, read_json
from roboframework.agents.model_view import read_attempts
from roboframework.agents.paths import AgentPaths
from roboframework.agents.scores import read_scores, score_rows

# 추천 기록의 폴더(`runs/execute/confirm_advice/<분기>.json`).
# @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
ADVICE_FOLDER = "confirm_advice"
# 견줄 대상(지금 매일 모의 매매에 쓰는 시도, Models.md 17.3).
# @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
REFERENCE_ATTEMPT = 33
# 권하는 `m`의 문턱.
# @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
ADVICE_MIN_M = 2.5
# 견줄 대상과 너무 닮았다고 보는 상관.
# @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
SAME_AS_REFERENCE = 0.9
# 분기가 끝난 뒤 기다리는 날: 마지막 주의 끝(6일)과 제안의 만료(7일)가 지나야 그 분기의 실험이 다 끝난다.
# @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
ADVICE_WAIT_DAYS = 14
_ADVICE_NAME = re.compile(r"[0-9]{4}Q[1-4]\.json")
_MIN_SHARED_DAYS = 252
_MAX_BYTES = 1024 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))


def _quarter(day: dt.date) -> str:
    return f"{day.year}Q{(day.month - 1) // 3 + 1}"


def _trading_days(after: dt.date, last: dt.date, holidays: Mapping[int, frozenset[dt.date]]) -> int | None:
    # after 다음 날부터 last까지의 거래일 수. 휴장일을 모르는 해가 끼면 None.
    count = 0
    for number in range(1, (last - after).days + 1):
        day = after + dt.timedelta(days=number)
        if day.year not in holidays:
            return None
        count += day.weekday() < 5 and day not in holidays[day.year]
    return count


def shared_correlation(one: Mapping[str, Any], other: Mapping[str, Any],
                       holidays: Mapping[int, frozenset[dt.date]]) -> float | None:
    """두 시도의 초과수익의 상관을 함께 있는 날로 잰다. 분기가 다르면 504일의 끝이 달라, 끝 사이의 거래일 수만큼 밀어
    맞춘다. 그 사이의 휴장일을 모르거나 함께 있는 날이 252보다 적거나 흩어짐이 0이면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
    """
    try:
        early, late = sorted((one, other), key=lambda item: dt.date.fromisoformat(item["last_day"]))
        shift = _trading_days(dt.date.fromisoformat(early["last_day"]), dt.date.fromisoformat(late["last_day"]), holidays)
        if shift is None:
            return None
        a, b = early["excess_returns"], late["excess_returns"]
        b = b[:len(b) - shift]
        shared = min(len(a), len(b))
        if shared < _MIN_SHARED_DAYS:
            return None
        a, b = a[-shared:], b[-shared:]
        mean_a, mean_b = sum(a) / shared, sum(b) / shared
        spread = sum((x - mean_a) ** 2 for x in a) * sum((y - mean_b) ** 2 for y in b)
        if spread <= 0:
            return None
        return float(sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True)) / spread ** 0.5)
    except (KeyError, TypeError, ValueError):
        return None


def advise_confirmation(paths: AgentPaths, journal_dir: Path, *, now: dt.datetime,
                        holidays: Mapping[int, frozenset[dt.date]]) -> dict[str, Any] | None:
    """지난 분기의 권할 후보를 한 번 정해 파일로 굳힌다. 새로 적었으면 그 기록, 아직 때가 아니거나 이미 적었거나 그 분기에
    모델 에이전트가 돈 실험이 없으면 None. 낸 주의 월요일이 든 분기로 나눈다.

    @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
    """
    today = now.astimezone(_KST).date()
    start = dt.date(today.year, (today.month - 1) // 3 * 3 + 1, 1)
    quarter = _quarter(start - dt.timedelta(days=1))
    file = paths.runs_dir("execute") / ADVICE_FOLDER / f"{quarter}.json"
    if today < start + dt.timedelta(days=ADVICE_WAIT_DAYS) or file.exists():
        return None
    lines = [line for line in read_scores(paths) if line["agent"] == "model" and
             _quarter(dt.date.fromisocalendar(int(line["week"][:4]), int(line["week"][6:]), 1)) == quarter]
    if not lines:
        return None
    passed = sorted((line for line in lines if score_rows([line])[0].passed), key=lambda line: (-line["m"], line["number"]))
    gates = {item.number: item.gate1 for item in read_attempts(journal_dir)}
    reference = gates.get(REFERENCE_ATTEMPT)
    found, close = None, 0
    for line in passed:
        if line["m"] < ADVICE_MIN_M:
            break
        gate = gates.get(line.get("attempt"))
        value = None if reference is None or gate is None else shared_correlation(reference, gate, holidays)
        if value is not None and value >= SAME_AS_REFERENCE:
            close += 1
            continue
        found = {"attempt": line.get("attempt"), "experiment_id": line.get("experiment_id"), "m": line["m"],
                 "sharpe": line.get("sharpe"), "correlation_to_reference": value}
        break
    record = {"format": "roboframework.confirm-advice", "format_version": 1, "quarter": quarter, "at": now.isoformat(),
              "ran": len(lines), "passed": len(passed), "too_close": close, "reference": REFERENCE_ATTEMPT,
              "advice": found}
    return record if create_json(file, record) else None


def keep_advice(paths: AgentPaths, journal_dir: Path, *, now: dt.datetime,
                holidays: Mapping[int, frozenset[dt.date]]) -> str | None:
    """제안 실행기가 창마다 처음 한 번 부르는 것. 새로 적었으면 `made`, 할 것이 없으면 None, 못 했으면 `failed: <예외
    이름>`. 여기의 문제로 제안과 실험을 멈추지 않는다. 다음 창에서 다시 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
    """
    try:
        return None if advise_confirmation(paths, journal_dir, now=now, holidays=holidays) is None else "made"
    except Exception as error:
        return f"failed: {type(error).__name__}"


def advice_between(paths: AgentPaths, start: dt.datetime, end: dt.datetime) -> dict[str, Any] | None:
    """[start, end)에 적은 기록(마지막 것). 없으면 None, 깨졌으면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#175-확인-추천
    """
    folder = paths.runs_dir("execute") / ADVICE_FOLDER
    try:
        names = sorted(name for name in os.listdir(folder) if _ADVICE_NAME.fullmatch(name))
    except FileNotFoundError:
        return None
    if not names:
        return None
    record = read_json(folder / names[-1], _MAX_BYTES)
    try:
        return record if start <= dt.datetime.fromisoformat(record["at"]) < end else None
    except (KeyError, TypeError, ValueError):
        raise AgentFileError(f"the confirmation advice {names[-1]} has a wrong shape") from None
