"""모델 에이전트의 평가 보기(17.2)와 분기마다 변환의 바탕 바꾸기(M5-T5의 2단계).

믿는 코드가 시도 기록(`<기록 폴더>/<여섯 자리>/proposal.json`, `result.json`, 1단계의 `gate1_common.json`)과
에이전트 폴더의 툴·제안 표시만 읽어 `views/model.json`을 쓴다. 실험·확인·홀드아웃 모듈을 가져오지 않는다.
확인 장부는 파일 이름(후보 ID)만 보고 내용을 열지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
"""

import datetime as dt
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json, write_json
from roboframework.agents.paths import AgentPaths
from roboframework.agents.view import clean_value, write_view

# 보기의 이름과 모양.
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
MODEL_VIEW_NAME = "model"
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
MODEL_VIEW_FORMAT = "roboframework.agent-model-view"
# 이 날 앞의 검증 구간은 보기에 옮기지 않는다(2020년은 관문 3의 구간).
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
FIRST_OPEN_DAY = dt.date(2021, 1, 4)
# 1단계가 시도 폴더에 둘 관문 1의 값(모든 후보에 함께 있는 마지막 504거래일)과 그 모양.
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
GATE1_FILE = "gate1_common.json"
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
GATE1_FORMAT = "roboframework.gate1-common"
# 1단계가 툴 폴더에 둘 2021-01-04 뒤의 예측력.
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
TOOL_POWER_FILE = "power_open.json"
# `bases`의 자리: m 상위 다섯, 1위와 상관이 낮은 셋(m 0.5 이상, 상관 0.7 미만).
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
TOP_BASES = 5
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
LOW_CORRELATION_BASES = 3
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
LOW_CORRELATION = 0.7
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
LOW_CORRELATION_MIN_M = 0.5
# 지난 제안의 수, 한 주의 멀리 몫.
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
HISTORY_COUNT = 20
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
FAR_SHARE = 0.3
# 변환의 바탕을 고른 기록(`convert/base_choice.json`).
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
BASE_CHOICE_NAME = "base_choice.json"

_NUMBER = re.compile(r"[0-9]{6}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES = 16 * 1024 * 1024
_KST = dt.timezone(dt.timedelta(hours=9))


@dataclass(frozen=True)
class ModelAttempt:
    """시도 기록에서 읽은 예측 시도 하나(보기에 옮길 수 있는 칸만). `gate1`은 1단계의 값이고 없으면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """

    number: int
    experiment_id: str
    experiment: Mapping[str, Any]
    proposed_by: str | None
    status: str
    first_validation_day: dt.date | None
    early_data: bool
    gate1: Mapping[str, Any] | None = None

    @property
    def is_single_experiment(self) -> bool:
        """여럿을 합친 것이 아닌 실험 하나(구조와 통계량이 있음)."""
        return isinstance(self.experiment.get("architecture"), Mapping) and \
            isinstance(self.experiment.get("features"), list) and not self.experiment.get("members")


def read_attempts(journal_dir: Path) -> list[ModelAttempt]:
    """시도 기록 폴더의 예측 시도. 깨진 폴더와 모양이 틀린 것은 건너뛴다. 결과가 없으면 `unfinished`다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    try:
        names = sorted(os.listdir(journal_dir))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if not _NUMBER.fullmatch(name):
            continue
        folder = journal_dir / name
        try:
            proposal = read_json(folder / "proposal.json", _MAX_BYTES)
            result = read_json(folder / "result.json", _MAX_BYTES)
            gate1 = read_json(folder / GATE1_FILE, _MAX_BYTES)
        except AgentFileError:
            continue
        if not isinstance(proposal, dict) or not isinstance(proposal.get("experiment"), dict) or \
                not isinstance(proposal.get("experiment_id"), str):
            continue
        result = result if isinstance(result, dict) else {}
        inner = result.get("result") if isinstance(result.get("result"), dict) else {}
        early = proposal.get("early_data") is not None or inner.get("early_data") is not None
        found.append(ModelAttempt(
            number=int(name), experiment_id=proposal["experiment_id"], experiment=proposal["experiment"],
            proposed_by=proposal.get("proposed_by") if isinstance(proposal.get("proposed_by"), str) else None,
            status=str(result.get("status", "unfinished")),
            first_validation_day=_first_validation_day(result.get("result")),
            early_data=early,
            gate1=_gate1(gate1)))
    return found


def confirmed_candidates(confirmation_dir: Path | None) -> frozenset[str]:
    """확인 장부에 적힌 후보 ID들. 파일 이름(`<후보 ID>.json`)만 보고 내용(결과)은 열지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    if confirmation_dir is None:
        return frozenset()
    try:
        names = os.listdir(confirmation_dir)
    except FileNotFoundError:
        return frozenset()
    return frozenset(name[:-5] for name in names if name.endswith(".json") and _HEX64.fullmatch(name[:-5]))


def is_open_attempt(attempt: ModelAttempt, confirmed: frozenset[str]) -> bool:
    """보기에 옮길 수 있는 시도: 성공한 실험 하나이고, 2020년 앞의 날을 쓰지 않았고, 첫 검증일이 2021-01-04
    뒤이며, 확인 장부에 없다(결과와 관계없이).

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    return (attempt.status == "succeeded" and attempt.is_single_experiment and not attempt.early_data
            and attempt.first_validation_day is not None and attempt.first_validation_day >= FIRST_OPEN_DAY
            and attempt.experiment_id not in confirmed)


@dataclass(frozen=True)
class ModelViewInputs:
    """보기 하나를 만들 자료. `tools`·`history`·`allowed`는 이미 보일 칸만 든 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """

    attempts: Sequence[ModelAttempt]
    confirmed: frozenset[str] = frozenset()
    tools: Sequence[Mapping[str, Any]] = ()
    history: Sequence[Mapping[str, Any]] = ()
    allowed: Mapping[str, Any] = field(default_factory=dict)
    weekly_model_runs: int = 25
    used_near: int = 0
    used_far: int = 0


def build_model_view(inputs: ModelViewInputs, *, created_at: dt.datetime) -> dict[str, Any]:
    """17.2의 보기: `bases`, `tools`, `history`, `state`, `allowed`. 1단계의 값이 하나도 없으면 `bases`는 최근
    성공한 실험 여덟을 `m` 없이 번호 차례로 두고 `missing`에 `gate1_common`을 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    if not isinstance(created_at, dt.datetime) or created_at.utcoffset() is None:
        raise ValueError("created_at must be an aware datetime")
    open_attempts = [item for item in inputs.attempts if is_open_attempt(item, inputs.confirmed)]
    measured = [item for item in open_attempts if item.gate1 is not None]
    missing: list[str] = []
    if measured:
        bases = choose_bases(measured)
    else:
        missing.append("gate1_common")
        bases = [_base(item, None) for item in sorted(open_attempts, key=lambda item: -item.number)
                 [:TOP_BASES + LOW_CORRELATION_BASES]]
    far = math.floor(inputs.weekly_model_runs * FAR_SHARE + 0.5)
    near = inputs.weekly_model_runs - far
    view = {
        "format": MODEL_VIEW_FORMAT, "format_version": 1, "created_at": created_at.isoformat(),
        "bases": bases, "tools": [dict(item) for item in inputs.tools],
        "history": [dict(item) for item in inputs.history][-HISTORY_COUNT:],
        "state": {"remaining": {"near": max(0, near - inputs.used_near), "far": max(0, far - inputs.used_far)},
                  "trial_count": len(inputs.attempts)},
        "allowed": dict(inputs.allowed), "missing": missing,
    }
    return clean_value(view)


def choose_bases(measured: Sequence[ModelAttempt]) -> list[dict[str, Any]]:
    """1단계의 값이 있는 시도에서 `m` 상위 다섯과, 그 밖에서 `m` 0.5 이상이면서 1위와 상관 0.7 미만인 것을 상관이
    낮은 차례로 셋. 상관은 같은 504일의 초과수익으로 잰다(날이 다르면 None이고 상관이 낮은 자리에 들지 않는다).

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    ranked = sorted(measured, key=lambda item: (-float(item.gate1["m"]), item.number))  # type: ignore[index]
    top = ranked[:TOP_BASES]
    if not top:
        return []
    first = top[0]
    correlations = {item.number: correlation(first.gate1, item.gate1) for item in ranked}  # type: ignore[arg-type]
    others = [item for item in ranked[TOP_BASES:]
              if float(item.gate1["m"]) >= LOW_CORRELATION_MIN_M  # type: ignore[index]
              and correlations[item.number] is not None and correlations[item.number] < LOW_CORRELATION]
    others.sort(key=lambda item: (correlations[item.number], item.number))
    return [_base(item, correlations[item.number]) for item in [*top, *others[:LOW_CORRELATION_BASES]]]


def correlation(one: Mapping[str, Any], other: Mapping[str, Any]) -> float | None:
    """두 시도의 504일 초과수익의 상관. 날의 범위나 길이가 다르거나 흩어짐이 0이면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    if (one.get("first_day"), one.get("last_day")) != (other.get("first_day"), other.get("last_day")):
        return None
    a, b = one.get("excess_returns"), other.get("excess_returns")
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b) or len(a) < 3:
        return None
    mean_a, mean_b = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True))
    var_a = sum((x - mean_a) ** 2 for x in a)
    var_b = sum((y - mean_b) ** 2 for y in b)
    if var_a <= 0 or var_b <= 0:
        return None
    return cov / math.sqrt(var_a * var_b)


def read_tools(paths: AgentPaths, attempts: Sequence[ModelAttempt]) -> list[dict[str, Any]]:
    """`tools`: 검사가 쓸 만하다고 본(약한 알파 풀이나 탐색에 든) 식 툴 가운데 아직 어느 시도의 통계량에도 없는 것.
    칸은 툴 ID, 식, 예측 기간, 2021-01-04 뒤의 예측력 t값(1단계, 없으면 None), 카드의 제목.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    from roboframework.agents.cards import CardStore
    from roboframework.agents.convert import convert_proposals

    used = {str((part.get("params") or {}).get("text")) for item in attempts
            for part in item.experiment.get("features") or [] if isinstance(part, Mapping)}
    promising = []
    for _, proposal, mark in convert_proposals(paths):
        result = (mark or {}).get("result") or {}
        if (mark or {}).get("state") == "done" and result.get("promising") is True and proposal.tool_ids:
            promising.append((proposal.tool_ids[0], proposal.card_ids))
    store = CardStore(paths)
    found = []
    for tool_id, card_ids in promising:
        try:
            tool = read_json(paths.tools_dir / tool_id / "tool.json", 1024 * 1024)
            power = read_json(paths.tools_dir / tool_id / TOOL_POWER_FILE, 1024 * 1024)
        except AgentFileError:
            continue
        if not isinstance(tool, dict) or tool.get("kind") != "formula":
            continue
        text = (tool.get("part") or {}).get("params", {}).get("text")
        if not isinstance(text, str) or text in used:
            continue
        title = None
        if card_ids:
            try:
                title = store.read(card_ids[0]).record.get("title")
            except (AgentFileError, LookupError, OSError):
                title = None
        t_value = power.get("t") if isinstance(power, dict) and isinstance(power.get("t"), (int, float)) else None
        found.append({"tool_id": tool_id, "formula": text, "horizon_days": tool.get("horizon_days"),
                      "power_t_open": t_value, "title": title})
    return found


def write_model_view(paths: AgentPaths, journal_dir: Path, *, confirmation_dir: Path | None,
                     now: dt.datetime, allowed: Mapping[str, Any] | None = None,
                     history: Sequence[Mapping[str, Any]] = (), weekly_model_runs: int = 25,
                     used_near: int = 0, used_far: int = 0) -> dict[str, Any]:
    """기록을 읽어 보기를 만들어 `views/model.json`에 쓰고, 분기가 바뀌었으면 변환의 바탕을 바꾼다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    attempts = read_attempts(journal_dir)
    confirmed = confirmed_candidates(confirmation_dir)
    view = build_model_view(ModelViewInputs(
        attempts=attempts, confirmed=confirmed, tools=read_tools(paths, attempts), history=history,
        allowed=allowed or {}, weekly_model_runs=weekly_model_runs, used_near=used_near, used_far=used_far),
        created_at=now)
    write_view(paths, MODEL_VIEW_NAME, view)
    rotate_convert_base(paths, attempts, view, now)
    return view


def quarter_of(moment: dt.datetime) -> str:
    """서울 시각의 분기(`2027Q1`).

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    local = moment.astimezone(_KST)
    return f"{local.year}Q{(local.month - 1) // 3 + 1}"


def rotate_convert_base(paths: AgentPaths, attempts: Iterable[ModelAttempt], view: Mapping[str, Any],
                        now: dt.datetime) -> dict[str, Any] | None:
    """분기의 첫 실행에 변환의 바탕(`convert/base_experiment.json`)을 그날 `bases`의 `m` 1위로 바꾼다. 지금 매매하는
    모델과는 잇지 않는다. 이번 분기에 이미 골랐거나, `m`이 없어 고를 수 없으면 바꾸지 않는다(그때 까닭을 적음).
    고른 기록은 `convert/base_choice.json`(분기, 실험 ID, 시도 번호, 고른 때)이다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    from roboframework.agents.convert import BASE_EXPERIMENT_NAME

    folder = paths.root / "convert"
    quarter = quarter_of(now)
    try:
        previous = read_json(folder / BASE_CHOICE_NAME, 1024 * 1024)
    except AgentFileError:
        previous = None
    if isinstance(previous, dict) and previous.get("quarter") == quarter:
        return None
    bases = [item for item in view.get("bases") or [] if item.get("m") is not None]
    if not bases:
        choice = {"quarter": quarter, "experiment_id": None, "attempt": None, "chosen_at": now.isoformat(),
                  "reason": "no_gate1_common"}
        write_json(folder / BASE_CHOICE_NAME, choice)
        return choice
    chosen = bases[0]
    experiment = next(item.experiment for item in attempts if item.experiment_id == chosen["experiment_id"])
    write_json(folder / BASE_EXPERIMENT_NAME, dict(experiment))
    choice = {"quarter": quarter, "experiment_id": chosen["experiment_id"], "attempt": chosen["attempt"],
              "chosen_at": now.isoformat(), "reason": "top_m"}
    write_json(folder / BASE_CHOICE_NAME, choice)
    return choice


def _base(item: ModelAttempt, correlation_to_top: float | None) -> dict[str, Any]:
    experiment, gate = item.experiment, item.gate1 or {}
    target = experiment.get("target") or {}
    return {
        "experiment_id": item.experiment_id, "attempt": item.number,
        "features": [dict(part) for part in experiment.get("features") or [] if isinstance(part, Mapping)],
        "architecture": dict(experiment.get("architecture") or {}),
        "horizon_days": (target.get("params") or {}).get("horizon_days"),
        "training_days": experiment.get("training_days"), "validation_days": experiment.get("validation_days"),
        "calibration": experiment.get("calibration"),
        "sharpe": gate.get("sharpe"), "t_ic": gate.get("t_ic"), "t_money": gate.get("t_money"), "m": gate.get("m"),
        "annual_cost": gate.get("annual_cost"), "correlation_to_top": correlation_to_top,
        "proposed_by": item.proposed_by,
    }


def _gate1(content: Any) -> Mapping[str, Any] | None:
    if not isinstance(content, dict) or content.get("format") != GATE1_FORMAT or content.get("format_version") != 1:
        return None
    if not isinstance(content.get("m"), (int, float)) or isinstance(content.get("m"), bool):
        return None
    first = content.get("first_day")
    try:
        if not isinstance(first, str) or dt.date.fromisoformat(first) < FIRST_OPEN_DAY:
            return None
    except ValueError:
        return None
    return content


def _first_validation_day(result: Any) -> dt.date | None:
    if not isinstance(result, dict):
        return None
    days = []
    for fold in result.get("folds") or []:
        if isinstance(fold, dict) and isinstance(fold.get("validation_start"), str):
            try:
                days.append(dt.date.fromisoformat(fold["validation_start"]))
            except ValueError:
                return None
    comparison = result.get("comparison")
    if isinstance(comparison, dict) and isinstance(comparison.get("start"), str):
        try:
            days.append(dt.date.fromisoformat(comparison["start"]))
        except ValueError:
            return None
    return min(days) if days else None
