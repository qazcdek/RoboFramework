"""모델 에이전트의 평가 보기(17.2)와 분기마다 변환의 바탕 바꾸기(M5-T5의 2단계).

믿는 코드가 시도 기록(`<기록 폴더>/<여섯 자리>/proposal.json`, `result.json`, 1단계의 `gate1_common.json`)과
에이전트 폴더의 툴·제안 표시만 읽어 `views/model.json`을 쓴다. 실험·확인·홀드아웃 모듈을 가져오지 않는다.
확인 장부는 파일 이름(후보 ID)만 보고 내용을 열지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
"""

import datetime as dt
import hashlib
import json
import math
import os
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json, write_json
from roboframework.agents.paths import AgentPaths
from roboframework.agents.proposals import Proposal, experiment_periods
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
# 확인 장부의 이름에 든 정답의 판(experiments의 `ANSWER_VERSION`)을 이 판까지 맞춰 본다. 판이 1이면 이름이 실험
# ID 그대로이고, 아니면 `sha256("answer-v<판>\n<실험 ID>")`이다(Experiments.md 9.13).
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
ANSWER_VERSIONS_CHECKED = 32
# 변환의 바탕을 고른 기록(`convert/base_choice.json`).
# @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
BASE_CHOICE_NAME = "base_choice.json"
# 1단계가 시도 기록 폴더에 둘 통계량끼리의 순위 상관(17.4의 거리에서 0으로 셈)과 그 모양.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
FEATURE_CORRELATION_FILE = "feature_correlations.json"
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
FEATURE_CORRELATION_FORMAT = "roboframework.feature-correlations"
# 회차마다 보이는 시도의 통계량을 적는 파일(`model/visible_features.json`). 제안 실행기가 상관의 사본을 거를 때 쓴다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
VISIBLE_FEATURES_NAME = "visible_features.json"
# 모델 에이전트 제안의 결과를 처음 잰 때 굳혀 두는 파일(`model/results.json`). 뒤에 확인 장부에 적혀도 바뀌지 않는다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
RESULTS_NAME = "results.json"
# 돌린 뒤의 상관(17.4): 바탕이나 1위와 이 이상이면 멀리 몫에서 빼고 다음 주에 채우며, 둘 다 아래 값 미만이면 새것.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
SAME_AFTER_RUN = 0.9
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
NEW_AFTER_RUN = 0.7

_NUMBER = re.compile(r"[0-9]{6}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
# 바탕의 통계량과 순위 상관이 이 이상이면 넣고 빼는 거리가 0이다.
# @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
SAME_FEATURE_CORRELATION = 0.7
_MAX_BYTES = 16 * 1024 * 1024
# 통계량 상관의 표는 통계량 수의 제곱으로 는다(1,000개면 약 50만 짝).
_PAIRS_MAX_BYTES = 256 * 1024 * 1024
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
    fold_count: int = 0
    quarter: str | None = None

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
    found = (read_attempt(journal_dir, int(name)) for name in names if _NUMBER.fullmatch(name))
    return [item for item in found if item is not None]


def read_attempt(journal_dir: Path, number: int) -> ModelAttempt | None:
    """시도 하나만 읽는다. 없거나 깨졌거나 모양이 틀리면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    folder = journal_dir / f"{number:06d}"
    try:
        proposal = read_json(folder / "proposal.json", _MAX_BYTES)
        result = read_json(folder / "result.json", _MAX_BYTES)
        gate1 = read_json(folder / GATE1_FILE, _MAX_BYTES)
    except AgentFileError:
        return None
    if not isinstance(proposal, dict) or not isinstance(proposal.get("experiment"), dict) or \
            not isinstance(proposal.get("experiment_id"), str):
        return None
    result = result if isinstance(result, dict) else {}
    inner = result.get("result") if isinstance(result.get("result"), dict) else {}
    return ModelAttempt(
        number=number, experiment_id=proposal["experiment_id"], experiment=proposal["experiment"],
        proposed_by=proposal.get("proposed_by") if isinstance(proposal.get("proposed_by"), str) else None,
        status=str(result.get("status", "unfinished")),
        first_validation_day=_first_validation_day(result.get("result")),
        early_data=proposal.get("early_data") is not None or inner.get("early_data") is not None,
        gate1=_gate1(gate1),
        fold_count=len(inner.get("folds") or []) if isinstance(inner.get("folds"), list) else 0,
        quarter=proposal.get("quarter") if isinstance(proposal.get("quarter"), str) else None)


class ConfirmationNamesError(AgentFileError):
    """확인 장부의 이름을 읽을 수 없다. code는 `not_given`(자리를 주지 않음), `missing`(폴더가 없음),
    `unreadable`(폴더가 아니거나 읽을 수 없음)이다. "확인한 것이 없음"으로 보고 돌지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"the confirmation names cannot be read: {code}")
        self.code = code


def confirmed_candidates(confirmation_dir: Path | None) -> frozenset[str]:
    """확인 장부에 적힌 후보 ID들. 파일 이름(`<후보 ID>.json`)만 보고 내용(결과)은 열지 않는다. 빈 폴더면 빈 집합이고,
    자리가 없거나 폴더가 없거나 읽을 수 없으면 ConfirmationNamesError다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    if confirmation_dir is None:
        raise ConfirmationNamesError("not_given")
    try:
        names = os.listdir(confirmation_dir)
    except FileNotFoundError:
        raise ConfirmationNamesError("missing") from None
    except OSError:
        raise ConfirmationNamesError("unreadable") from None
    return frozenset(name[:-5] for name in names if name.endswith(".json") and _HEX64.fullmatch(name[:-5]))


def ledger_names(experiment_id: str) -> frozenset[str]:
    """실험 하나가 확인 장부에 적힐 수 있는 이름들: 정답의 판 1의 실험 ID와, 판 2부터 ANSWER_VERSIONS_CHECKED까지의
    `sha256("answer-v<판>\n<실험 ID>")`. 확인 모듈을 가져오지 않으려고 같은 규칙을 여기서 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    return frozenset({experiment_id, *(hashlib.sha256(f"answer-v{version}\n{experiment_id}".encode()).hexdigest()
                                       for version in range(2, ANSWER_VERSIONS_CHECKED + 1))})


def is_open_attempt(attempt: ModelAttempt, confirmed: frozenset[str]) -> bool:
    """보기에 옮길 수 있는 시도: 성공한 실험 하나이고, 2020년 앞의 날을 쓰지 않았고, 첫 검증일이 2021-01-04
    뒤이며, 확인 장부에 없다(결과와 관계없이. 정답의 판이 1이 아닐 때의 이름도 ledger_names로 맞춤).

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    return (attempt.status == "succeeded" and attempt.is_single_experiment and not attempt.early_data
            and attempt.first_validation_day is not None and attempt.first_validation_day >= FIRST_OPEN_DAY
            and not (ledger_names(attempt.experiment_id) & confirmed))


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
    used_near_low: int = 0
    used_far_tool: int = 0
    far_refill: int = 0
    feature_correlations: Sequence[Mapping[str, Any]] = ()
    # 에이전트와 무작위 제안기의 끝까지 돈 제안의 실험 ID. 그 실험이 확인에 올라 숨겨져도 `open_ids`에서 빠지지 않는다.
    run_ids: frozenset[str] = frozenset()


def open_days_lower(attempts: Sequence[ModelAttempt]) -> int | None:
    """열린 구간의 거래일 수의 하한: 준 시도(`bases`에 든 것)마다 학습 + 예측 기간 + 구간 수 × 검증(워크포워드가 맨 앞의 남는
    날을 버리므로 실제는 이 이상)의 가장 큰 값. 잴 시도가 없으면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    found = []
    for item in attempts:
        experiment = item.experiment
        horizon = ((experiment.get("target") or {}).get("params") or {}).get("horizon_days")
        values = (*experiment_periods(experiment), horizon)
        if item.fold_count > 0 and all(isinstance(value, int) and not isinstance(value, bool) for value in values):
            found.append(values[0] + values[2] + item.fold_count * values[1])
    return max(found) if found else None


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
    # 보내는 `bases`에서만 잰다. 보이는 시도 전체에서 재면, 거기 없던 실험이 확인에 오른 것이 검사의 답에 드러난다.
    base_attempts = {base["attempt"] for base in bases}
    open_days = open_days_lower([item for item in open_attempts if item.number in base_attempts])
    if open_days is None:
        missing.append("open_days")
    if not inputs.feature_correlations:
        missing.append("feature_correlations")
    view = {
        "format": MODEL_VIEW_FORMAT, "format_version": 1, "created_at": created_at.isoformat(),
        "bases": bases, "tools": [dict(item) for item in inputs.tools],
        "history": [dict(item) for item in inputs.history][-HISTORY_COUNT:],
        "state": {"remaining": remaining_shares(
            inputs.weekly_model_runs, used_near=inputs.used_near, used_far=inputs.used_far,
            used_near_low=inputs.used_near_low, used_far_tool=inputs.used_far_tool, far_refill=inputs.far_refill),
                  "far_refill": inputs.far_refill, "trial_count": len(inputs.attempts)},
        "allowed": dict(inputs.allowed), "missing": missing,
        "checks": {"open_ids": sorted({item.experiment_id for item in open_attempts} | inputs.run_ids),
                   "open_days": open_days,
                   "feature_correlations": _used_pairs(inputs.feature_correlations, bases)},
    }
    return clean_value(view)


def _used_pairs(pairs: Sequence[Mapping[str, Any]], bases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    # 거리의 셈이 쓰는 짝만: 한쪽이 바탕의 통계량이고 상관이 문턱 이상. 나머지는 없는 것과 답이 같다. 다 두면 짝이 통계량
    # 수의 제곱으로 늘어 보기가 읽기 한도를 넘고 모델 에이전트가 영영 멈춘다.
    known = {feature_key(item) for base in bases for item in (base.get("experiment") or {}).get("features") or []}
    return [dict(pair) for pair in pairs if float(pair.get("rank_correlation") or 0.0) >= SAME_FEATURE_CORRELATION
            and (feature_key(pair["first"]) in known or feature_key(pair["second"]) in known)]


def remaining_shares(weekly: int, *, used_near: int, used_far: int, used_near_low: int, used_far_tool: int,
                     far_refill: int) -> dict[str, int]:
    """한 주 weekly개에서 남은 몫: 멀리는 FAR_SHARE를 반올림한 것에 far_refill을 더한 것, 나머지는 가까이. 가까이의 셋에
    하나는 상관이 낮은 바탕, 멀리의 절반은 새 툴이다. 모델 에이전트와 무작위 제안기에 같게 쓴다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    far = min(weekly, math.floor(weekly * FAR_SHARE + 0.5) + far_refill)
    near = weekly - far
    return {"near": max(0, near - used_near), "far": max(0, far - used_far),
            "near_low": max(0, math.ceil(near / 3) - used_near_low),
            "far_tool": max(0, math.ceil(far / 2) - used_far_tool)}


def random_state(paths: AgentPaths, journal_dir: Path, *, confirmation_dir: Path | None, now: dt.datetime,
                 weekly_runs: int) -> dict[str, int]:
    """무작위 제안기의 남은 몫. 모델 에이전트의 것과 같은 셈(model_history)을 무작위 제안기의 제안으로 한다. 결과는
    `random/`의 RESULTS_NAME에 따로 굳힌다. 모델 에이전트의 `history`와 몫은 읽지도 바꾸지도 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    confirmed = confirmed_candidates(confirmation_dir)
    _, used = model_history(paths, read_attempts(journal_dir), confirmed, now, agent="random")
    return remaining_shares(weekly_runs, **used)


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


def feature_key(feature: Mapping[str, Any]) -> str:
    """통계량 하나(`{"name", "params"}`)의 열쇠.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    return json.dumps({"name": feature.get("name"), "params": feature.get("params") or {}}, sort_keys=True)


def visible_features(attempts: Iterable[ModelAttempt], files: Iterable[Mapping[str, Any]] = ()) -> frozenset[str]:
    """그 시도들(이미 is_open_attempt로 거른 것)과 실험 파일들(끝까지 돈 자기 제안)의 통계량의 열쇠. 자기 제안은 그 실험이
    확인에 올라 숨겨져도 짝이 빠지지 않게 넣는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    experiments = [*(item.experiment for item in attempts), *files]
    return frozenset(feature_key(part) for experiment in experiments for part in experiment.get("features") or []
                     if isinstance(part, Mapping))


def visible_pairs(pairs: Iterable[Mapping[str, Any]], features: Collection[str]) -> list[dict[str, Any]]:
    """양쪽이 모두 features에 든 짝만. 한쪽이라도 없으면 숨긴 시도가 만든 짝일 수 있어 뺀다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    return [dict(pair) for pair in pairs
            if isinstance(pair.get("first"), Mapping) and isinstance(pair.get("second"), Mapping)
            and feature_key(pair["first"]) in features and feature_key(pair["second"]) in features]


def _run_files(paths: AgentPaths) -> list[tuple[str, Mapping[str, Any]]]:
    # 에이전트(모델, 변환)와 무작위 제안기가 낸 실험 제안 가운데 돌기 시작한 것의 상태와 실험 파일. 시도 기록이 아니라
    # 제안과 표시로 본다. 그래야 그 실험이 확인에 올라 숨겨져도 식이 `tools`에 되돌아오지 않고 ID도 남는다.
    from roboframework.agents.proposals import PROPOSAL_MAX_BYTES, ProposalQueue, proposal_from_record

    queue = ProposalQueue(paths)
    found: list[tuple[str, Mapping[str, Any]]] = []
    for agent in ("model", "convert", "random"):
        folder = paths.proposals_dir(agent)
        try:
            names = sorted(os.listdir(folder))
        except FileNotFoundError:
            continue
        for name in names:
            if len(name) != 11 or not name.endswith(".json") or not name[:6].isdigit():
                continue
            try:
                proposal = proposal_from_record(read_json(folder / name, PROPOSAL_MAX_BYTES))
                mark = queue.mark(agent, int(name[:6]))
            except (AgentFileError, ValueError):
                continue
            if mark is None or (mark.get("state") not in ("started", "done", "failed") and not mark.get("was_started")):
                continue
            found.append((str(mark.get("state")), proposal.file))
    return found


def _run_formulas(paths: AgentPaths) -> set[str]:
    return {str((part.get("params") or {}).get("text")) for _, file in _run_files(paths)
            for part in file.get("features") or [] if isinstance(part, Mapping) and part.get("name") == "formula"}


def _done_files(paths: AgentPaths) -> list[Mapping[str, Any]]:
    # 끝까지 돈(done) 실험 제안의 파일. 실패하거나 끊긴 것은 넣지 않는다: 상관의 표는 성공한 실험으로만 만들므로, 그
    # 통계량의 짝이 있으면 숨긴 실험이 만든 것이다. 실패한 실험은 다시 낼 수도 있어야 한다.
    return [file for state, file in _run_files(paths)
            if state == "done" and file.get("format") == "roboframework.experiment"]


def _run_ids(files: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    from roboframework.models.experiment import experiment_from_json

    found = set()
    for file in files:
        try:
            found.add(experiment_from_json(json.dumps(dict(file))).id)
        except (ValueError, TypeError, KeyError):
            continue
    return frozenset(found)


def read_tools(paths: AgentPaths, attempts: Sequence[ModelAttempt]) -> list[dict[str, Any]]:
    """`tools`: 검사가 쓸 만하다고 본(약한 알파 풀이나 탐색에 든) 식 툴 가운데 아직 쓰지 않은 것. 쓴 것은 보이는
    시도(attempts는 이미 거른 것)와 돌기 시작한 에이전트의 실험 제안으로만 본다. 숨긴 시도로는 사라지지 않는다.
    칸은 툴 ID, 식, 예측 기간, 2021-01-04 뒤의 예측력 t값(1단계, 없으면 None), 카드의 제목.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    from roboframework.agents.cards import CardStore
    from roboframework.agents.convert import convert_proposals

    used = {str((part.get("params") or {}).get("text")) for item in attempts
            for part in item.experiment.get("features") or [] if isinstance(part, Mapping)} | _run_formulas(paths)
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
        t_value = _open_power(power)
        found.append({"tool_id": tool_id, "formula": text, "horizon_days": tool.get("horizon_days"),
                      "power_t_open": t_value, "title": title})
    return found


def write_model_view(paths: AgentPaths, journal_dir: Path, *, confirmation_dir: Path | None,
                     now: dt.datetime, allowed: Mapping[str, Any] | None = None,
                     weekly_model_runs: int = 25) -> dict[str, Any]:
    """기록을 읽어 보기를 만들어 `views/model.json`에 쓰고, 분기가 바뀌었으면 변환의 바탕을 바꾼다. `history`와 이번
    주의 몫은 model_history다. 통계량 상관은 제안 실행기가 굳힌 사본(save_visible_correlations)에서 지금 보이는
    시도와 끝까지 돈 자기 제안의 통계량끼리의 짝만 쓴다. 보이는 통계량을 VISIBLE_FEATURES_NAME에 적어 다음 사본이 그것으로 거르게 한다.
    확인 장부의 이름을 읽을 수 없으면 아무것도 쓰지 않고 ConfirmationNamesError다.

    @doc: knowledge/semantic/design/EngineAgents.md#179-평가-보기와-변환의-바탕코드
    """
    confirmed = confirmed_candidates(confirmation_dir)
    attempts = read_attempts(journal_dir)
    shown = [item for item in attempts if is_open_attempt(item, confirmed)]
    done = _done_files(paths)
    features = visible_features(shown, done)
    history, used = model_history(paths, attempts, confirmed, now)
    view = build_model_view(ModelViewInputs(
        attempts=attempts, confirmed=confirmed, tools=read_tools(paths, shown), history=history,
        allowed=allowed or {}, weekly_model_runs=weekly_model_runs,
        feature_correlations=visible_pairs(read_feature_correlations(paths.root / "model"), features),
        run_ids=_run_ids(done),
        **used), created_at=now)
    write_view(paths, MODEL_VIEW_NAME, view)
    write_json(paths.root / "model" / VISIBLE_FEATURES_NAME, {"features": sorted(features)})
    rotate_convert_base(paths, attempts, view, now)
    return view


def save_visible_correlations(paths: AgentPaths, journal_dir: Path) -> int:
    """시도 기록의 통계량 상관을, 지난 회차에 보이던 통계량(VISIBLE_FEATURES_NAME)끼리의 짝만 남겨
    `model/feature_correlations.json`에 굳힌다. 남긴 짝의 수. 표는 한 번만 읽는다(읽는 사이에 바뀌어도 날과 짝이 어긋나지
    않게). 읽을 수 없거나, 없거나, 모양이 틀리면 AgentFileError이고 앞의 사본을 둔다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    folder = paths.root / "model"
    shown = read_json(folder / VISIBLE_FEATURES_NAME, _MAX_BYTES)
    features = shown.get("features") if isinstance(shown, dict) else None
    content = read_json(journal_dir / FEATURE_CORRELATION_FILE, _PAIRS_MAX_BYTES)
    measured = _measured_pairs(content)
    if not isinstance(features, list) or measured is None:
        raise AgentFileError("the visible features or the feature correlations are missing or have a wrong shape")
    pairs = visible_pairs(measured, {str(item) for item in features})
    write_json(folder / FEATURE_CORRELATION_FILE, {
        "format": FEATURE_CORRELATION_FORMAT, "format_version": 1, "first_day": content.get("first_day"),
        "last_day": content.get("last_day"), "pairs": pairs})
    return len(pairs)


def read_feature_correlations(folder: Path) -> list[dict[str, Any]]:
    """폴더의 통계량 상관(FEATURE_CORRELATION_FILE. 시도 기록의 것이나 save_visible_correlations의 사본). 없거나 모양이 틀리거나 `first_day`가 2021-01-04 앞이면 빈 목록.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    try:
        return _measured_pairs(read_json(folder / FEATURE_CORRELATION_FILE, _PAIRS_MAX_BYTES)) or []
    except AgentFileError:
        return []


def _measured_pairs(content: Any) -> list[dict[str, Any]] | None:
    # 읽은 표의 짝들. 모양이 틀리거나 `first_day`가 2021-01-04 앞이면 None.
    if not isinstance(content, dict) or content.get("format") != FEATURE_CORRELATION_FORMAT or \
            content.get("format_version") != 1 or not isinstance(content.get("pairs"), list):
        return None
    try:
        if dt.date.fromisoformat(str(content.get("first_day"))) < FIRST_OPEN_DAY:
            return None
    except ValueError:
        return None
    return [dict(pair) for pair in content["pairs"] if isinstance(pair, dict)
            and isinstance(pair.get("rank_correlation"), (int, float))
            and not isinstance(pair["rank_correlation"], bool)]


def _plan_lines(paths: AgentPaths, agent: str) -> list[dict[str, Any]]:
    from roboframework.agents.files import read_lines

    runs = paths.runs_dir(agent)
    try:
        names = sorted(os.listdir(runs))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if not _NUMBER.fullmatch(name):
            continue
        try:
            found.extend(dict(line) for line in read_lines(runs / name / "plan.jsonl", _MAX_BYTES))
        except AgentFileError:
            continue
    return found


def model_history(paths: AgentPaths, attempts: Sequence[ModelAttempt], confirmed: frozenset[str],
                  now: dt.datetime, *, agent: str = "model") -> tuple[list[dict[str, Any]], dict[str, int]]:
    """`history`(지난 제안: 번호, 가까이·멀리, 바탕, 바꾼 것, 결과, 그 실행의 notes)와 이번 주에 쓴 몫. 결과는 처리
    표시의 시도 번호로 찾되 열린 구간만 쓴 성공이고 1단계의 값이 있을 때만 재며, 처음 잰 값을 RESULTS_NAME에
    굳힌다. 자기 제안의 결과와 바탕의 값은 확인 장부에 있든 없든 같다(1위만 보이는 시도에서 고름). 닫힌 표시(`failed`·`refused`·`expired`)는 상태만 적는다.
    몫은 이번 주(표시의 주)에 돈 제안과 이번 주에 내고 아직 돌지 않은(표시 없음) 제안을 종류마다 세고, 지난 주의 멀리 가운데 돌린 뒤 바탕이나 1위와 상관이
    SAME_AFTER_RUN 이상인 것의 수만큼 이번 주의 멀리를 채운다(`far_refill`). agent는 제안을 낸 쪽이고, 다른 쪽의 제안은 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    from roboframework.agents.proposals import ProposalQueue, week_of

    queue = ProposalQueue(paths)
    cache_path = paths.root / agent / RESULTS_NAME
    try:
        cache = read_json(cache_path, _MAX_BYTES)
    except AgentFileError:
        cache = None
    cache = dict(cache) if isinstance(cache, dict) else {}
    by_number = {item.number: item for item in attempts}
    visible = [item for item in attempts if is_open_attempt(item, confirmed) and item.gate1 is not None]
    top = max(visible, key=lambda item: (float(item.gate1["m"]), -item.number), default=None)  # type: ignore[index]
    by_id = {item.experiment_id: item for item in attempts
             if is_open_attempt(item, frozenset()) and item.gate1 is not None}
    lines = _plan_lines(paths, agent)
    notes = {line.get("view_sha256"): line.get("notes") for line in lines if line.get("type") == "notes"}
    # 제안 파일이 셈의 바탕이다. 계획의 줄이 없는 제안(제안을 쓰고 줄을 적기 전에 죽음)은 제안 파일의 까닭과
    # 툴로 줄을 채운다. 같은 번호는 한 번만 센다.
    planned = {line["number"] for line in lines if line.get("type") == "proposal" and isinstance(line.get("number"),
                                                                                                    int)}
    lines = [*lines, *(line for line in _unplanned_lines(paths, agent) if line["number"] not in planned)]
    lines.sort(key=lambda line: (line.get("type") != "proposal", line.get("number") or 0))
    seen: set[int] = set()
    this_week, last_week = week_of(now), week_of(now - dt.timedelta(days=7))
    used = {"used_near": 0, "used_far": 0, "used_near_low": 0, "used_far_tool": 0, "far_refill": 0}
    history = []
    changed = False
    for line in lines:
        if line.get("type") != "proposal" or not isinstance(line.get("number"), int):
            continue
        number = line["number"]
        if number in seen:
            continue
        seen.add(number)
        try:
            mark = queue.mark(agent, number)
        except AgentFileError:
            mark = None
        result = cache.get(str(number))
        if result is None and mark is not None:
            result = _result(mark, line, by_number, by_id, top)
            if result is not None:
                cache[str(number)] = result
                changed = True
        ran = mark is not None and (mark.get("state") in ("started", "done") or mark.get("was_started"))
        # 이번 주에 냈고 아직 돌지 않은(표시 없음) 자기 제안도 이번 주의 몫을 쓴 것으로 센다.
        waiting = mark is None and _week_of_text(line.get("at"), week_of) == this_week
        if (ran and mark.get("week") == this_week) or waiting:
            used["used_" + ("far" if line.get("kind") == "far" else "near")] += 1
            used["used_near_low"] += line.get("kind") == "near" and bool(line.get("low_base"))
            used["used_far_tool"] += line.get("kind") == "far" and bool(line.get("uses_tool"))
        if ran and mark.get("week") == last_week and isinstance(result, dict) and result.get("far_removed"):
            used["far_refill"] += 1
        history.append({"number": number, "kind": line.get("kind"), "group": line.get("group"),
                        "base": line.get("base"), "changes": line.get("changes"), "result": result,
                        "notes": notes.get(line.get("view_sha256"))})
    if changed:
        write_json(cache_path, cache)
    return history[-HISTORY_COUNT:], used


def _unplanned_lines(paths: AgentPaths, agent: str) -> list[dict[str, Any]]:
    """그 에이전트의 제안 파일마다 계획의 줄을 대신할 것: 까닭의 첫 낱말(near·far), `low` 낱말(상관이 낮은 바탕),
    툴, 낸 때, 바탕. 깨진 파일은 건너뛴다."""
    from roboframework.agents.proposals import PROPOSAL_MAX_BYTES, proposal_from_record

    folder = paths.proposals_dir(agent)
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if len(name) != 11 or not name.endswith(".json") or not name[:6].isdigit():
            continue
        try:
            proposal = proposal_from_record(read_json(folder / name, PROPOSAL_MAX_BYTES))
        except (AgentFileError, ValueError):
            continue
        kind, group, low_base = reason_parts(proposal.reason)
        found.append({"type": "proposal", "number": int(name[:6]), "kind": kind, "group": group, "low_base": low_base,
                      "uses_tool": bool(proposal.tool_ids), "at": proposal.submitted_at.isoformat(),
                      "base": proposal.parent, "changes": None, "unplanned": True})
    return found


def reason_parts(reason: str) -> tuple[str, str | None, bool]:
    """모델 제안의 이유 글(`<몫> <무리>[ low] [model-view <지문>]`, 무작위 제안기는
    `[random-<판> <씨앗>]`)에서 가까이·멀리, 바꾼 묶음, 상관이 낮은 바탕인지.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    words = reason.split()
    return "far" if words[:1] == ["far"] else "near", words[1] if len(words) > 1 else None, "low" in words[2:-2]


def shares_left(view: Mapping[str, Any], mine: Iterable[tuple[int, Proposal, Any]]) -> dict[str, int]:
    """보기의 남은 몫(`state.remaining`)에서 그 보기를 쓴 뒤(`created_at` 뒤)에 낸 자기 제안을 뺀 것. 회차가 죽고 남은
    자식이 낸 제안은 다음 회차의 보기가 모른다. 모델 에이전트와 운용 에이전트가 묻기 바로 앞에 함께 쓴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    remaining = {key: int(value) for key, value in ((view.get("state") or {}).get("remaining") or {}).items()}
    if view.get("created_at") is None:
        return remaining
    written = dt.datetime.fromisoformat(str(view["created_at"]))
    for _, proposal, _ in mine:
        if proposal.submitted_at <= written:
            continue
        kind, _, low_base = reason_parts(proposal.reason)
        for name, counts in ((kind, True), ("near_low", kind == "near" and low_base),
                             ("far_tool", kind == "far" and bool(proposal.tool_ids))):
            if counts and name in remaining:
                remaining[name] = max(0, remaining[name] - 1)
    return remaining


def _week_of_text(text: Any, week_of: Any) -> str | None:
    try:
        moment = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return week_of(moment) if moment.utcoffset() is not None else None


def _result(mark: Mapping[str, Any], line: Mapping[str, Any], by_number: Mapping[int, ModelAttempt],
            by_id: Mapping[str, ModelAttempt], top: ModelAttempt | None) -> dict[str, Any] | None:
    state = mark.get("state")
    if state in ("failed", "refused", "expired"):
        return {"status": state}
    attempt_number = (mark.get("result") or {}).get("attempt") if state == "done" else None
    attempt = by_number.get(attempt_number) if isinstance(attempt_number, int) else None
    if attempt is None or not is_open_attempt(attempt, frozenset()) or attempt.gate1 is None:
        return None
    gate, base = attempt.gate1, by_id.get(str(line.get("base")))
    to_top = correlation(top.gate1, gate) if top is not None and top.number != attempt.number else None  # type: ignore[arg-type]
    to_base = correlation(base.gate1, gate) if base is not None else None  # type: ignore[arg-type]
    known = [value for value in (to_top, to_base) if value is not None]
    return {"status": "done", "attempt": attempt.number, "m": gate.get("m"), "sharpe": gate.get("sharpe"),
            "m_gain": None if base is None else float(gate["m"]) - float(base.gate1["m"]),  # type: ignore[index]
            "sharpe_gain": None if base is None or gate.get("sharpe") is None or base.gate1.get("sharpe") is None  # type: ignore[union-attr]
            else float(gate["sharpe"]) - float(base.gate1["sharpe"]),  # type: ignore[index]
            "annual_cost_change": None if base is None or gate.get("annual_cost") is None
            or base.gate1.get("annual_cost") is None  # type: ignore[union-attr]
            else float(gate["annual_cost"]) - float(base.gate1["annual_cost"]),  # type: ignore[index]
            "correlation_to_top": to_top, "correlation_to_base": to_base,
            "new": bool(known) and all(value < NEW_AFTER_RUN for value in known),
            "far_removed": line.get("kind") == "far" and any(value >= SAME_AFTER_RUN for value in known)}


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
        "training_days": experiment_periods(experiment)[0], "validation_days": experiment_periods(experiment)[1],
        "calibration": experiment.get("calibration"),
        "sharpe": gate.get("sharpe"), "t_ic": gate.get("t_ic"), "t_money": gate.get("t_money"), "m": gate.get("m"),
        "annual_cost": gate.get("annual_cost"), "correlation_to_top": correlation_to_top,
        "proposed_by": item.proposed_by, "experiment": dict(experiment),
    }


def _open_power(content: Any) -> float | None:
    # 툴의 예측력은 2021-01-04 뒤의 날로 잰 것만 보인다(`first_day`가 없거나 앞이면 없는 것).
    if not isinstance(content, dict) or isinstance(content.get("t"), bool) or \
            not isinstance(content.get("t"), (int, float)):
        return None
    first = content.get("first_day")
    try:
        if not isinstance(first, str) or dt.date.fromisoformat(first) < FIRST_OPEN_DAY:
            return None
    except ValueError:
        return None
    return float(content["t"])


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
