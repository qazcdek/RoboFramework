"""무작위 제안기(평가·진화 순환의 단계 3): 모델 에이전트와 같은 보기, 같은 자리, 같은 검사, 같은 몫 나누기로 바꿈을 무작위로
뽑아 실험 제안을 낸다. LLM을 부르지 않는 믿는 코드다. "운보다 나은가"를 이것과 견줘 잰다.

@doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
"""

import datetime as dt
import hashlib
import math
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from roboframework.agents.files import file_lock
from roboframework.agents.model import (
    HORIZONS,
    MAX_CHANGES,
    RUN_DAYS,
    TRAINING_DAYS_RANGE,
    ProposalProblem,
    RoundState,
    check_proposal,
    experiment_id_of,
    own_proposals,
    view_text,
)
from roboframework.agents.model_view import TOP_BASES, random_state
from roboframework.agents.paths import RANDOM_PROPOSER, AgentPaths
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, is_waiting
from roboframework.agents.settings import AgentSettings

# 뽑는 법의 판. 뽑는 법을 바꾸면 올린다(성적표의 팔 `random:<판>`이 갈린다).
# @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
# @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
RANDOM_VERSION = 2
# 한 바탕에서 제안 하나를 얻으려고 바꿈을 뽑는 많아야 몇 번. 그래도 없으면 다른 바탕으로 간다.
# @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
MAX_DRAWS = 200
_CHANGES = {"near": (1, 2), "far": (2, 6)}
_OPS = ("add_feature", "remove_feature", "set_param", "set_architecture", "set_horizon", "set_training_days")
_WIDE = 10
_KST = dt.timezone(dt.timedelta(hours=9))


class _Draw:
    """씨앗에서 고르게 뽑는다. 파이썬의 판이 바뀌어도 같게 `random()`의 값만 쓴다."""

    def __init__(self, seed: str) -> None:
        self._random = random.Random(int(seed, 16))

    def share(self) -> float:
        return self._random.random()

    def integer(self, low: int, high: int) -> int:
        return low + min(int(self.share() * (high - low + 1)), high - low)

    def pick(self, items: Sequence[Any]) -> Any:
        if not items:
            raise ProposalProblem("out_of_range")
        return items[self.integer(0, len(items) - 1)]


def random_seed(view: Mapping[str, Any], now: dt.datetime) -> str:
    """씨앗: 판, 서울 날짜, 모델 에이전트에게 보내는 글의 SHA-256(16진수). 보기 파일의 지문은 숨긴 시도에 따라 달라져 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    day = now.astimezone(_KST).date().isoformat()
    return hashlib.sha256(f"{RANDOM_VERSION}\n{day}\n{view_text(view)}".encode()).hexdigest()


def draw_value(spec: Mapping[str, Any], draw: _Draw, known: Sequence[Any] = ()) -> Any:
    """설정값 하나. 범위의 끝이 열 배 넘게 차이 나면 로그로 고르게(0에서 시작하면 1을 더한 것으로), 아니면 그대로 고르게.
    글은 고를 목록에서, 목록이 없으면 known(바탕에 쓰인 값)에서 뽑는다. 뽑을 것이 없으면 ProposalProblem.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    if spec.get("type") == "bool":
        return draw.pick((False, True))
    if spec.get("choices") or spec.get("type") == "str":
        return draw.pick(list(spec.get("choices") or known))
    low, high = spec.get("minimum"), spec.get("maximum")
    if low is None or high is None:
        return draw.pick(known)
    whole = spec.get("type") == "int"
    top = high + 1 if whole else high  # 정수는 [low, high + 1)에서 뽑아 내린다.
    if low > 0 and high / low >= _WIDE:
        value = low * (top / low) ** draw.share()
    elif low == 0 and high >= _WIDE:
        value = (1 + top) ** draw.share() - 1
    else:
        value = low + (top - low) * draw.share()
    if whole:
        return min(max(math.floor(value), low), high)
    return min(max(float(f"{value:.4g}"), low), high)


def _known_values(view: Mapping[str, Any]) -> dict[tuple[str, str], list[Any]]:
    # 바탕들의 통계량에 쓰인 값: (통계량, 설정값의 이름) → 값들. 이름만 같은 다른 통계량의 것도 쓴다(지수의 이름).
    found: dict[tuple[str, str], list[Any]] = {}
    for base in view.get("bases") or []:
        for feature in (base.get("experiment") or {}).get("features") or []:
            for name, value in (feature.get("params") or {}).items():
                for key in ((str(feature.get("name")), name), ("", name)):
                    if value not in found.setdefault(key, []):
                        found[key].append(value)
    return found


def _draw_params(owner: str, specs: Mapping[str, Any], draw: _Draw,
                 known: Mapping[tuple[str, str], Sequence[Any]]) -> dict[str, Any]:
    return {name: draw_value(specs[name], draw, known.get((owner, name)) or known.get(("", name)) or ())
            for name in sorted(specs)}


def _draw_change(op: str, experiment: Mapping[str, Any], view: Mapping[str, Any], draw: _Draw,
                 known: Mapping[tuple[str, str], Sequence[Any]]) -> dict[str, Any]:
    allowed = view.get("allowed") or {}
    architectures, features = allowed.get("architectures") or {}, allowed.get("features") or {}
    architecture = str((experiment.get("architecture") or {}).get("name"))
    if op == "add_feature":
        tools = view.get("tools") or []
        if tools and draw.share() < 0.5:
            return {"op": op, "feature": {"name": "formula", "params": {"text": draw.pick(tools)["formula"]}}}
        name = draw.pick(sorted(features))
        return {"op": op, "feature": {"name": name, "params": _draw_params(name, features[name], draw, known)}}
    if op == "remove_feature":
        feature = draw.pick(experiment.get("features") or [])
        return {"op": op, "name": feature.get("name"), "params": feature.get("params")}
    if op == "set_param":
        specs = architectures.get(architecture) or {}
        name = draw.pick(sorted(specs))
        return {"op": op, "name": name, "value": draw_value(specs[name], draw)}
    if op == "set_architecture":
        name = draw.pick([item for item in sorted(architectures) if item != architecture])
        return {"op": op, "name": name, "params": _draw_params(name, architectures[name], draw, {})}
    if op == "set_horizon":
        return {"op": op, "days": draw.pick(HORIZONS)}
    return {"op": op, "days": draw.integer(*TRAINING_DAYS_RANGE)}


def _takes_paths(name: str, params: Mapping[str, Any]) -> bool:
    # 여러 날의 흐름을 받는 구조인지 부품에 묻는다. 받는 구조는 흐름만, 아닌 구조는 흐름이 아닌 것만 받는다.
    from roboframework.features.parts import PartKind, find_part
    from roboframework.features.table import Column, ColumnScope

    try:
        find_part(PartKind.ARCHITECTURE, name).check_columns((Column("path", ColumnScope.SEQUENCE, 60),), params)
    except ValueError:
        return False
    return True


def _refit(experiment: Mapping[str, Any], paths: bool, view: Mapping[str, Any], draw: _Draw,
           known: Mapping[tuple[str, str], Sequence[Any]]) -> list[dict[str, Any]]:
    # 바탕의 통계량을 모두 빼고 새 구조가 받는 것 하나나 둘을 넣는 바꿈. 흐름은 길이가 같아야 한다.
    from roboframework.features.parts import PartKind, find_part
    from roboframework.features.table import ColumnScope

    features = (view.get("allowed") or {}).get("features") or {}
    scope = ColumnScope.SEQUENCE if paths else ColumnScope.STOCK
    names = [name for name in sorted(features) if find_part(PartKind.FEATURE, name).scope is scope]
    changes: list[dict[str, Any]] = [{"op": "remove_feature", "name": item.get("name"), "params": item.get("params")}
                                     for item in experiment.get("features") or []]
    shared: dict[str, Any] = {}
    for _ in range(draw.integer(1, 2)):
        name = draw.pick(names)
        names.remove(name)
        params = {**_draw_params(name, features[name], draw, known), **shared}
        shared = params if paths else {}
        changes.append({"op": "add_feature", "feature": {"name": name, "params": params}})
    return changes


def draw_item(view: Mapping[str, Any], base: Mapping[str, Any], kind: str, draw: _Draw) -> dict[str, Any]:
    """모델 에이전트의 답과 같은 모양의 제안 하나: 준 바탕과, kind에 맞는 수의 바꿈(같은 op는 통계량을 넣고 빼는 것만
    되풀이). 거리가 kind에 맞는지는 부르는 쪽이 검사 함수로 본다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    experiment = base.get("experiment") or {}
    architecture = experiment.get("architecture") or {}
    known = _known_values(view)
    changes: list[dict[str, Any]] = []
    used: set[str] = set()
    for _ in range(draw.integer(*_CHANGES[kind])):
        op = draw.pick([op for op in _OPS if op not in used])
        change = _draw_change(op, experiment, view, draw, known)
        if op in ("set_horizon", "set_training_days"):
            used.add(op)
        if op == "set_architecture":
            used |= {op, "set_param"}
            paths = _takes_paths(change["name"], change["params"])
            if paths != _takes_paths(str(architecture.get("name")), architecture.get("params") or {}):
                changes = [item for item in changes if not item["op"].endswith("_feature")]
                changes += _refit(experiment, paths, view, draw, known)
                used |= {"add_feature", "remove_feature"}
        if change not in changes:
            changes.append(change)
        if len(used) == len(_OPS):
            break
    if len(changes) > MAX_CHANGES:
        raise ProposalProblem("out_of_range")
    return {"kind": kind, "base": str(base.get("experiment_id")), "changes": changes, "hypothesis": ""}


def draw_proposals(view: Mapping[str, Any], state: RoundState, room: int, seed: str) -> list[dict[str, Any]]:
    """많아야 room개. 종류를 남은 몫의 비율로, 바탕을 고르게 정하고, 그 종류가 되고 검사(check_proposal)를 지날 때까지 그
    바탕에서 바꿈만 MAX_DRAWS번 뽑는다. 그래도 없을 때만 남은 바탕에서 고르게 하나를 골라 옮긴다.
    받은 만큼 state의 몫을 줄인다. 같은 보기, 몫, 씨앗이면 같은 제안이다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    draw = _Draw(seed)
    found: list[dict[str, Any]] = []
    for _ in range(room):
        near, far = state.remaining.get("near", 0), state.remaining.get("far", 0)
        if near + far <= 0:
            break
        kind = "far" if draw.share() * (near + far) < far else "near"
        bases = list(view.get("bases") or [])
        line = None
        while bases and line is None:
            line = _draw_from(view, bases.pop(draw.integer(0, len(bases) - 1)), kind, state, draw)
        if line is not None:
            found.append(line)
    return found


def _draw_from(view: Mapping[str, Any], base: Mapping[str, Any], kind: str, state: RoundState,
               draw: _Draw) -> dict[str, Any] | None:
    for _ in range(MAX_DRAWS):
        trial = RoundState(dict(state.remaining), set(state.taken_ids), state.low_bases, state.has_tools)
        try:
            line = check_proposal(draw_item(view, base, kind, draw), view, trial)
        except ProposalProblem:
            continue
        if line["group"] == kind:
            state.remaining, state.taken_ids = trial.remaining, trial.taken_ids
            return line
    return None


def propose_random(paths: AgentPaths, settings: AgentSettings, view: Mapping[str, Any], *, journal_dir: Path,
                   confirmation_dir: Path | None, now: dt.datetime) -> dict[str, Any]:
    """이번 회차의 보기로 무작위 제안을 `proposals/random/`에 쓴다. 꺼져 있으면 `off`, `STOP`이면 `stopped`, 같은 씨앗으로 낸
    것이 있으면 `already`, 기다리는 자기 제안이 하루 몫 이상이거나 남은 몫이 없으면 `no_room`으로 쉰다. 돌려주는 것은
    `proposed`(쓴 수)와 쉰 까닭(`reason`)이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    if not settings.model_agent:
        return {"proposed": 0, "reason": "off"}
    if paths.stop_file.exists():
        return {"proposed": 0, "reason": "stopped"}
    seed = random_seed(view, now)
    tag = f"[random-{RANDOM_VERSION} {seed[:16]}]"
    # 회차가 겹쳐 불려도 앞의 것이 낸 제안을 보고 정한다.
    with file_lock(paths.lock_file(RANDOM_PROPOSER)):
        mine = own_proposals(paths, RANDOM_PROPOSER)
        if any(tag in proposal.reason for _, proposal, _ in mine):
            return {"proposed": 0, "reason": "already"}
        weekly = settings.weekly_random_runs
        remaining = random_state(paths, journal_dir, confirmation_dir=confirmation_dir, now=now, weekly_runs=weekly)
        waiting = sum(is_waiting(mark, now) for _, _, mark in mine)
        room = min(math.ceil(weekly / RUN_DAYS) - waiting, remaining["near"] + remaining["far"])
        if room <= 0:
            return {"proposed": 0, "reason": "no_room"}
        taken = set()
        for _, proposal, mark in mine:
            if mark is None or mark.get("state") in (MarkState.STARTED, MarkState.DONE):
                try:
                    taken.add(experiment_id_of(proposal.file))
                except ProposalProblem:
                    continue
        state = RoundState(remaining=remaining, taken_ids=taken, low_bases=frozenset(
            str(base.get("experiment_id")) for base in (view.get("bases") or [])[TOP_BASES:]),
            has_tools=bool(view.get("tools")))
        lines = draw_proposals(view, state, room, seed)
        queue = ProposalQueue(paths)
        source = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        for line in lines:
            queue.submit(RANDOM_PROPOSER, Proposal(
                kind=ProposalKind.EXPERIMENT, file=line["experiment"],
                reason=f"{line['kind']} {line['group']}{' low' if line['low_base'] else ''} {tag}",
                proposed_by=f"agent.{RANDOM_PROPOSER}", submitted_at=now, parent=line["base"],
                tool_ids=tuple(line["tool_ids"]), version=RANDOM_VERSION, prompt_sha256=source))
        return {"proposed": len(lines), "reason": None if len(lines) == room else "short"}
