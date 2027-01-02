"""두 세계 시험(평가·진화 순환의 설계 3.3): 숨긴 시도만 다른 두 벌의 폴더에서 모델 에이전트에게 보내는 글과 제안
검사의 결과가 바이트까지 같은지 본다. 가짜 시도 기록, 가짜 확인 장부, 가짜 실험 명령, 가짜 LLM만 쓴다.

@doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
"""

import ast
import datetime as dt
import itertools
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.convert import screening_file
from roboframework.agents.errors import AgentFileError
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once
from roboframework.agents.files import write_json
from roboframework.agents.model import (
    ProposalProblem,
    RoundState,
    build_messages,
    check_proposal,
    experiment_id_of,
    model_once,
    view_text,
)
from roboframework.agents.model_round import SHOWN_FILE, SKIPPED_FILE, main, model_round
from roboframework.agents.model_view import MODEL_VIEW_NAME, save_visible_correlations
from roboframework.agents.prompts import load_prompt
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, week_of
from roboframework.agents.weekly import summary_text, weekly_summary
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, Usage
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 6, 20, 30, tzinfo=KST)  # 수요일, 계산 창 앞
LAST_WEEK = NIGHT - dt.timedelta(days=7)
SAME = [0.01 * ((day * 7) % 5 - 2) for day in range(30)]
OTHER = [0.01 * ((day * day) % 7 - 2) for day in range(30)]  # SAME과 상관이 낮은 수익
MOMENTUM = {"name": "momentum", "params": {"days": 20, "skip_days": 0}}
# 숨긴 시도만 쓴 통계량: `tools`에 있는 식과, 보이는 시도에 없는 설정값.
FORMULA = {"name": "formula", "params": {"text": "rank(volume)"}}
LONGER = {"name": "momentum", "params": {"days": 60, "skip_days": 0}}
SENTINEL = 0.123456789
_DAYS = {"type": "int", "minimum": 0, "maximum": 252, "choices": []}
ALLOWED = {"architectures": {"boosted_trees": {"depth": {"type": "int", "minimum": 1, "maximum": 6, "choices": []}, "learning_rate": {
                                 "type": "float", "minimum": 0.005, "maximum": 0.3, "choices": []}},
                             "rank_linear": {}},
           "features": {"momentum": {"days": _DAYS, "skip_days": _DAYS}},
           "horizons": [5, 20], "training_days": {"min": 252, "max": 1260}, "max_features": 16}


def _doc(*, depth: int = 3, training: int = 504, horizon: int = 20, features: Sequence[Mapping] = (MOMENTUM,),
         architecture: Mapping | None = None) -> dict:
    return {"format": "roboframework.experiment", "format_version": 1,
            "periods": {"training_days": training, "validation_days": 126},
            "universe": {"name": "top_trading_value", "params": {"days": 5, "size": 20}},
            "features": [dict(item) for item in features],
            "target": {"name": "forward_return", "params": {"horizon_days": horizon}},
            "architecture": dict(architecture or {"name": "boosted_trees", "params": {
                "depth": depth, "feature_share": 0.8, "l2": 1.0, "learning_rate": 0.05, "max_trees": 100,
                "min_rows_per_leaf": 50, "row_share": 0.8}}), "seed": 0}


class World:
    """한 벌의 폴더. 보이는 시도 여섯과 지난주에 낸 멀리 제안 둘은 늘 같고, 숨긴 시도만 다르다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """

    def __init__(self, root: Path) -> None:
        self.paths = AgentPaths(root / "agents")
        prepare_folders(self.paths)
        for name in ("data", "research/journal", "research/screenings", "research/homework", "ledger"):
            (root / name).mkdir(parents=True)
        (root / "research/homework/compute.lock").write_text("")
        (root / "settings.json").write_text("{}")
        self.journal, self.ledger = root / "research/journal", root / "ledger"
        self.places = ExecutePlaces(root / "data", self.journal, root / "research/screenings", root / "settings.json")
        self.settings = AgentSettings(model_agent=True)
        self.number = 0

    def attempt(self, document: dict, *, m: float, by: str = "human", start: str = "2021-03-02",
                early: bool = False, status: str = "succeeded", confirmed: bool | None = None,
                extra: Mapping | None = None, reason: str = "", measured: bool = True) -> tuple[int, str]:
        """시도 하나를 적는다. confirmed가 있으면 확인 장부에도 적는다(통과·떨어짐과 눈에 띄는 값)."""
        self.number += 1
        folder, experiment_id = self.journal / f"{self.number:06d}", experiment_id_of(document)
        folder.mkdir()
        proposal = {"experiment_id": experiment_id, "experiment": {**document, **(extra or {})}, "proposed_by": by,
                    "reason": reason, "settings_id": "s", "quarter": "2027Q1"}
        if early:
            proposal["early_data"] = {"start": "2016-01-04"}
        (folder / "proposal.json").write_text(json.dumps(proposal))
        (folder / "result.json").write_text(json.dumps({"status": status, "result": {
            "comparison": {"start": "2025-01-02"}, "folds": [{"validation_start": start}] * 6}}))
        if measured:
            self.measure(self.number, m)
        if confirmed is not None:
            (self.ledger / f"{experiment_id}.json").write_text(json.dumps({"passed": confirmed, "m": SENTINEL}))
        return self.number, experiment_id

    def measure(self, number: int, m: float) -> None:
        (self.journal / f"{number:06d}" / "gate1_common.json").write_text(json.dumps({
            "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "day_count": 504, "sharpe": 0.5, "t_ic": 1.0, "t_money": 1.0, "m": m,
            "annual_cost": 0.01, "excess_returns": SAME}))

    def visible(self) -> None:
        """두 세계에 똑같이 있는 것: 바탕 다섯과 여섯째, 쓸 만하다고 본 식 툴 하나."""
        self.tops = [self.attempt(_doc(depth=depth), m=3.0 - depth / 10)[1] for depth in range(1, 7)]
        write_json(self.paths.tools_dir / ("1" * 64) / "tool.json", {
            "kind": "formula", "part": FORMULA, "horizon_days": 20})
        queue = ProposalQueue(self.paths)
        number = queue.submit("convert", Proposal(
            kind=ProposalKind.SCREENING, file=screening_file("rank(volume)", 20), reason="r",
            proposed_by="agent.convert", submitted_at=LAST_WEEK, tool_ids=("1" * 64,)))
        queue.write_mark("convert", number, MarkState.DONE, at=LAST_WEEK, result={"promising": True})

    def own(self, document: dict, attempt: int, *, state: MarkState = MarkState.DONE, agent: str = "model") -> None:
        """지난주에 낸 자기 멀리 제안 하나와 그 처리 표시."""
        queue = ProposalQueue(self.paths)
        number = queue.submit(agent, Proposal(
            kind=ProposalKind.EXPERIMENT, file=document, reason="far far [model-view 0123456789abcdef]",
            proposed_by=f"agent.{agent}", submitted_at=LAST_WEEK, parent=self.tops[0], version=1))
        queue.write_mark(agent, number, state, at=LAST_WEEK, kind="experiment", week=week_of(LAST_WEEK),
                         result={"attempt": attempt} if state is MarkState.DONE else None, reason="rejected_by_human")

    def child(self, argv, env, fds, deadline) -> ChildResult:
        """`gate1-common`(값이 없는 시도의 값과, 성공한 시도의 통계량 모두의 짝을 상관 0.9로 채움)과 `run`(2020년 앞의
        날을 쓰지 않은 같은 성공이 있으면 새 기록 없이 그것을 찍음)을 흉내 낸다."""
        if argv[3] == "gate1-common":
            if not (self.journal / f"{int(argv[4]):06d}" / "gate1_common.json").exists():
                self.measure(int(argv[4]), 0.1)
            self.correlate()
            return ChildResult(0, output='{"correlation_pairs_written": 1}')
        assert argv[3] == "run"
        document = json.loads(Path(argv[4]).read_text())
        same = {"experiment_id": experiment_id_of(document), "settings_id": "s", "quarter": "2027Q1"}
        for folder in sorted(self.journal.glob("[0-9]*")):
            record = json.loads((folder / "proposal.json").read_text())
            if record["experiment_id"] == same["experiment_id"] and "early_data" not in record:
                return ChildResult(0, output=json.dumps({**same, "status": "succeeded"}))
        self.attempt(document, m=0.1, by="agent.model", reason=argv[argv.index("--reason") + 1])
        return ChildResult(0, output=json.dumps({**same, "status": "succeeded"}))

    def correlate(self) -> None:
        found = {}
        for folder in sorted(self.journal.glob("[0-9]*")):
            proposal = json.loads((folder / "proposal.json").read_text())
            if json.loads((folder / "result.json").read_text())["status"] == "succeeded" and "early_data" not in proposal:
                found.update({json.dumps(item, sort_keys=True): item for item in proposal["experiment"]["features"]})
        (self.journal / "feature_correlations.json").write_text(json.dumps({
            "format": "roboframework.feature-correlations", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "pairs": [
                {"first": one, "second": other, "rank_correlation": 0.9}
                for one, other in itertools.combinations(found.values(), 2)]}))

    def round(self, moment: dt.datetime) -> dict:
        """모델 회차 한 번. 쓴 보기를 돌려준다."""
        self.result = model_round(self.paths, self.settings, journal_dir=self.journal, confirmation_dir=self.ledger,
                                  now=moment, child_env={}, spawn=lambda argv, env: 0, allowed=ALLOWED)
        assert "view_sha256" in self.result, self.result
        return json.loads((self.paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())

    def seen(self) -> dict[str, object]:
        """회차 → 계산 창 → 다음 날 회차를 돌고, 그때 보내는 글과 고정한 답을 검사한 결과를 모은다."""
        ProposalQueue(self.paths).submit("model", Proposal(
            kind=ProposalKind.EXPERIMENT, file=REPEATED, reason="near near [model-view 0123456789abcdef]",
            proposed_by="agent.model", submitted_at=NIGHT, parent=self.tops[0], version=1))
        first = self.round(NIGHT)
        moment = NIGHT + dt.timedelta(hours=1)
        execute_once(self.paths, self.settings, self.places, executor_env={}, now=lambda: moment, holidays={},
                     runner=self.child)
        view = self.round(NIGHT + dt.timedelta(days=1))
        client = _LLM([{"proposals": ANSWERS(self.tops), "notes": "n"}, {"proposals": [], "notes": ""}])
        model_once(client, _NoSpend(), self.paths, self.settings, view_sha256=self.result["view_sha256"],
                   now=lambda: NIGHT + dt.timedelta(days=1))
        plans = [json.loads(line) for file in sorted(self.paths.runs_dir("model").glob("*/plan.jsonl"))
                 for line in file.read_text().splitlines()]
        # 무작위 제안기가 그날 밤 식을 쓰면 다음 날 `tools`에서 빠지므로, 식이 있는 첫 회차의 보기로도 검사한다.
        return {"world": self, "before": view_text(first), "checks_before": _checks(first, self.tops),
                "first": view_text(view), "sent": client.sent, "checks": _checks(view, self.tops),
                "random": self.random_proposals(),
                "remaining": view["state"]["remaining"],
                "plan": [{key: value for key, value in line.items() if key not in ("view_sha256", "base_attempt")}
                         for line in plans]}


    def random_proposals(self) -> list[dict]:
        """무작위 제안기의 제안 파일."""
        return [json.loads(file.read_text()) for file in sorted(self.paths.proposals_dir("random").glob("??????.json"))]

    def scores(self) -> list[dict]:
        """성적표의 줄에서 시도 번호와 새로움을 뺀 것."""
        text = (self.paths.runs_dir("execute") / "scores.jsonl").read_text()
        return [{key: value for key, value in json.loads(line).items()
                 if key not in ("attempt", "nearest", "nearest_passed")} for line in text.splitlines()]


class _NoSpend:
    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


class _LLM(LLMClient):
    model = "fake-paid"

    def __init__(self, answers: Sequence[Mapping[str, object]]) -> None:
        self.answers, self.sent = list(answers), []

    @property
    def tier(self) -> LLMTier:
        return LLMTier.PAID

    def _complete(self, messages, max_output_tokens, options):
        self.sent.append([_without_boundary(message.content) for message in messages])
        return Completion(text=json.dumps(self.answers.pop(0)), usage=Usage(input_tokens=1, output_tokens=1),
                          model=self.model, cost_krw=Decimal(1), total_cost_krw=Decimal(1))


def _without_boundary(text: str) -> str:
    # 경계 글은 부를 때마다 무작위라 자료가 든 줄만 남긴다.
    lines = [line for line in text.splitlines() if line.startswith("{")]
    return "\n".join(lines) if lines else text


def ANSWERS(tops: Sequence[str]) -> list[dict]:
    """고정한 답: 거리가 문턱(2와 4)에 걸치도록 숨긴 시도의 통계량을 넣은 제안들과 되풀이한 제안.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    def item(*changes: dict) -> dict:
        return {"kind": "near", "base": tops[0], "changes": list(changes), "hypothesis": "h"}

    add_formula = {"op": "add_feature", "feature": FORMULA}
    add_longer = {"op": "add_feature", "feature": LONGER}
    deeper, longer = {"op": "set_param", "name": "learning_rate", "value": 0.1}, {"op": "set_training_days", "days": 630}
    horizon = {"op": "set_horizon", "days": 5}
    return [item(add_formula, deeper, longer), item(add_longer, deeper, longer), item(horizon, add_formula),
            item(horizon, add_longer), item({"op": "set_param", "name": "depth", "value": 3})]


def _checks(view: Mapping, tops: Sequence[str]) -> list[object]:
    # 몫이 넉넉할 때와 멀리 하나만 남은 때의 종류, 무리, 거리, 거절 코드, 남은 몫.
    found: list[object] = []
    for remaining in ({"near": 9, "far": 9, "near_low": 0, "far_tool": 0},
                      {"near": 2, "far": 1, "near_low": 0, "far_tool": 1}):
        state = RoundState(remaining=dict(remaining), has_tools=bool(view["tools"]))
        for answer in ANSWERS(tops):
            try:
                line = check_proposal(answer, view, state)
                found.append([line[key] for key in ("kind", "group", "distance_own", "distance_top", "experiment_id")])
            except ProposalProblem as problem:
                found.append(problem.code)
            found.append(dict(state.remaining))
    return found


FAR_ONE = _doc(depth=1, horizon=5, training=756)
REPEATED = _doc(depth=3, horizon=5, training=756)  # 이번 밤에 도는 자기 제안. 숨긴 실험과 같을 수 있다
FAR_TWO = _doc(depth=2, horizon=5, training=756)


def _plain(world: World) -> None:
    world.visible()
    for document in (FAR_ONE, FAR_TWO):
        world.own(document, world.attempt(document, m=0.1, by="agent.model")[0])


def _hidden_before(world: World, passed: bool = True) -> None:
    # 숨긴 시도가 앞에 끼어 번호가 밀리고, 낸 사람과 통계량이 다르며, 상관 표가 이미 숨긴 시도의 짝으로 차 있다.
    world.attempt(_doc(features=(MOMENTUM, FORMULA)), m=9.0, confirmed=passed, by="human")
    world.attempt(_doc(features=(MOMENTUM, LONGER)), m=8.0, confirmed=passed, by="agent.random")
    world.correlate()
    _plain(world)


def _hidden_failed(world: World) -> None:
    _hidden_before(world, passed=False)


def _hidden_after(world: World) -> None:
    # 확인 뒤에 사람이 더 돌린 것들: 2020년 검증, 2020년 앞의 날, 실패, 합친 것. 수도 다르다.
    _plain(world)
    both = (MOMENTUM, FORMULA, LONGER)
    world.attempt(_doc(features=both), m=9.0, start="2020-06-01")
    world.attempt(_doc(features=both, depth=4), m=9.0, early=True)
    world.attempt(_doc(features=both, depth=5), m=9.0, status="failed")
    world.attempt(_doc(features=both, depth=6), m=9.0, extra={"members": [{"number": 1}, {"number": 2}]})


def _own_was_chosen(world: World) -> None:
    # 자기 멀리 제안이 결과를 굳히기 앞에 확인에 올랐다. 남의 숨긴 실험과 같은 것을 다시 낸 것도 같은 모양이다.
    world.visible()
    world.own(FAR_ONE, world.attempt(FAR_ONE, m=0.1, by="agent.model", confirmed=True)[0])
    world.own(FAR_TWO, world.attempt(FAR_TWO, m=0.1, by="human", confirmed=False)[0])


def _repeats_hidden_run_early(world: World) -> None:
    # 자기 제안이 숨긴 실험과 같고, 사람이 그 실험을 2020년 앞의 날로 다시 돌렸다.
    world.attempt(REPEATED, m=0.1, confirmed=True)
    _plain(world)
    world.attempt(REPEATED, m=0.1, early=True)


def _repeats_hidden_without_gate1(world: World) -> None:
    # 자기 제안이 1단계의 값이 생기기 앞의 숨긴 실험과 같다.
    world.attempt(REPEATED, m=0.1, confirmed=False, measured=False)
    _plain(world)


@pytest.mark.parametrize("change", [_hidden_before, _hidden_failed, _hidden_after, _own_was_chosen,
                                    _repeats_hidden_run_early, _repeats_hidden_without_gate1])
def test_hidden_attempts_change_neither_the_sent_text_nor_the_checks(tmp_path: Path,
                                                                     change: Callable[[World], None]) -> None:
    """숨긴 시도의 수, 번호, 낸 사람, 식, 상관 파일, 확인의 결과, 굳히기 앞에 확인에 오른 자기 제안이 달라도 보내는
    글(다시 묻는 글도), 검사의 종류·무리·거리·거절 코드, 남은 몫, 계획이 같다. 심은 숫자는 보내는 글에 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    worlds = []
    for name, build in (("one", _plain), ("other", change)):
        world = World(tmp_path / name)
        build(world)
        worlds.append(world.seen())
    one, other = worlds
    assert len(one["random"]) == 6  # 두 회차에 셋씩
    ran = json.loads(one["first"])["history"][-1]
    assert ran["number"] == 3 and ran["result"]["m"] == 0.1  # 이번 밤에 돈 자기 제안의 결과가 보인다
    assert "rank(volume)" in one["before"] and one["remaining"]["far"] == 6  # 모델의 멀리 4에 채워 준 둘
    assert len(one["sent"]) == 2
    assert "quota" not in one["checks_before"][:10] and "quota" in one["checks_before"]
    scores = [world.scores() for world in (one.pop("world"), other.pop("world"))]
    assert [key for key in one if json.dumps(one[key]) != json.dumps(other[key])] == []
    # 성적표의 줄은 시도 번호와, 숨긴 실험까지 세는 새로움 말고는 같다(확인에 올랐는지는 어느 칸에도 닿지 않는다).
    assert [(line["arm"], line["status"]) for line in scores[0]] == [("model:1", "measured")] * 2 + [
        ("random:2", "measured"), ("model:1", "measured")] + [("random:2", "measured")] * 2
    assert scores[0] == scores[1]
    assert str(SENTINEL) not in json.dumps(other)


NEW_FEATURES = _doc(features=(MOMENTUM, FORMULA, LONGER))


@pytest.mark.parametrize("agent", ["model", "random", "convert"])
def test_an_own_experiment_with_new_features_changes_nothing_when_confirmed(tmp_path: Path, agent: str) -> None:
    """보이는 시도에 없는 통계량을 쓴 자기 실험이 확인에 올라도 상관의 짝, 거리, 종류, 몫, 보내는 글이 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    worlds = []
    for confirmed in (None, True):
        world = World(tmp_path / str(confirmed))
        _plain(world)
        world.own(NEW_FEATURES, world.attempt(NEW_FEATURES, m=0.1, by=f"agent.{agent}", confirmed=confirmed)[0],
                  agent=agent)
        worlds.append(world.seen())
    one, other = worlds
    pairs = json.loads((one["world"].paths.root / "model" / "feature_correlations.json").read_text())["pairs"]
    assert any(LONGER in (pair["first"], pair["second"]) for pair in pairs)
    assert [one.pop("world").scores()] == [other.pop("world").scores()]
    assert [key for key in one if json.dumps(one[key]) != json.dumps(other[key])] == []


def _cells(view: Mapping) -> dict[str, object]:
    # 보기의 모든 칸(머리는 뺌). `state`와 `checks`는 안쪽 칸으로 나눈다.
    found = {key: value for key, value in view.items()
             if key not in ("format", "format_version", "created_at", "state", "checks")}
    return {**found, **{f"{name}.{key}": value for name in ("state", "checks") for key, value in view[name].items()}}


@pytest.mark.parametrize("m", [0.1, 9.0])
@pytest.mark.parametrize("author", ["model", "random", "convert", "human"])
def test_each_cell_of_the_view_changes_only_as_the_table_says(tmp_path: Path, author: str, m: float) -> None:
    """보내는 글과 검사가 읽는 칸마다, 이미 보이던 실험이 확인에 오른 앞과 뒤를 견준다. 자기 실험이면 `bases`에 들었을 때
    `bases`와 그것으로 정해지는 상관의 짝만 바뀐다. 사람의 실험이면 한계로 적은 칸도 바뀐다. 표에 없는 칸이 생기면 떨어진다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    world = World(tmp_path)
    _plain(world)
    world.attempt(_doc(features=(MOMENTUM, {"name": "momentum", "params": {"days": 40, "skip_days": 0}})), m=0.1)
    number, experiment_id = world.attempt(NEW_FEATURES, m=m, by=f"agent.{author}" if author != "human" else "human")
    if author != "human":
        world.own(NEW_FEATURES, number, agent=author)
    cells = []
    for hidden in (False, True):
        if hidden:
            (world.ledger / f"{experiment_id}.json").write_text("{}")
        for _ in range(2):  # 회차가 보이는 통계량을 적고, 실행기가 그것으로 사본을 굳힌 뒤의 회차
            view = world.round(NIGHT)
            world.correlate()
            save_visible_correlations(world.paths, world.journal)
        cells.append(_cells(world.round(NIGHT)))
    before, after = cells
    assert set(before) == {"bases", "tools", "history", "allowed", "missing", "state.remaining", "state.far_refill",
                           "state.trial_count", "checks.open_ids", "checks.open_days", "checks.feature_correlations"}
    assert any(LONGER in (pair["first"], pair["second"]) for pair in before["checks.feature_correlations"])
    expected = {"bases", "checks.feature_correlations"} if m == 9.0 else set()
    if author == "human":
        expected |= {"tools", "checks.open_ids", "checks.feature_correlations"}
    assert {name for name in before if before[name] != after[name]} == expected


@pytest.mark.parametrize("frozen", [False, True])
def test_the_top_confirmed_before_an_own_result_freezes_changes_only_the_listed_cells(tmp_path: Path,
                                                                                      frozen: bool) -> None:
    """한계: 자기 멀리 제안의 결과가 굳기 앞에 1위가 확인에 오르면, 1위와의 상관이 달라져 `history`와 멀리 몫이 바뀐다.
    굳은 뒤에 오르면 바뀌지 않는다. 어느 쪽이든 확인의 결과는 어느 칸에도 닿지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    cells = []
    for case in ("open", "passed", "failed"):
        world = World(tmp_path / case)
        world.visible()
        top, top_id = world.attempt(_doc(architecture={"name": "rank_linear", "params": {}}), m=9.0)
        mine = world.attempt(FAR_ONE, m=0.1, by="agent.model")[0]
        world.own(FAR_ONE, mine)
        for number in (top, mine):  # 1위와는 같고 바탕과는 다른 수익
            file = world.journal / f"{number:06d}" / "gate1_common.json"
            file.write_text(json.dumps({**json.loads(file.read_text()), "excess_returns": OTHER}))
        if frozen:
            world.round(NIGHT)
        if case != "open":
            (world.ledger / f"{top_id}.json").write_text(json.dumps({"passed": case == "passed", "m": SENTINEL}))
        cells.append(_cells(world.round(NIGHT)))
    before, passed, failed = cells
    assert passed == failed
    limit = set() if frozen else {"history", "state.remaining", "state.far_refill"}
    assert {name for name in before if before[name] != passed[name]} == {"bases", "checks.open_ids"} | limit
    assert before["state.far_refill"] == 1 and passed["state.far_refill"] == int(frozen)


def test_a_pair_made_only_by_a_hidden_experiment_stays_out_after_an_own_failure(tmp_path: Path) -> None:
    """실패하거나 끊긴 자기 실험의 통계량은 보이는 것으로 치지 않는다. 그 짝은 숨긴 실험이 만든 것일 수 있다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """
    world = World(tmp_path)
    _plain(world)
    world.own(NEW_FEATURES, 0, state=MarkState.FAILED)
    world.attempt(_doc(depth=5, features=(MOMENTUM, LONGER)), m=0.1, confirmed=True)
    world.round(NIGHT)
    world.correlate()
    save_visible_correlations(world.paths, world.journal)
    assert world.round(NIGHT)["checks"]["feature_correlations"] == []


def test_a_formula_used_by_the_random_arm_does_not_come_back_when_confirmed(tmp_path: Path) -> None:
    """무작위 제안기의 실험이 쓴 식은 `tools`에서 빠지고, 그 실험이 확인에 올라 숨겨져도 되돌아오지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    world.visible()
    assert "rank(volume)" in view_text(world.round(NIGHT))
    document = _doc(features=(MOMENTUM, FORMULA))
    number, experiment_id = world.attempt(document, m=0.1, by="agent.random")
    queue = ProposalQueue(world.paths)
    mine = queue.submit("random", Proposal(
        kind=ProposalKind.EXPERIMENT, file=document, reason="near near [random-2 0123456789abcdef]",
        proposed_by="agent.random", submitted_at=NIGHT, parent=world.tops[0]))
    queue.write_mark("random", mine, MarkState.DONE, at=NIGHT, kind="experiment", result={"attempt": number})
    for hidden in (False, True):
        if hidden:
            (world.ledger / f"{experiment_id}.json").write_text("{}")
        assert experiment_id in world.round(NIGHT)["checks"]["open_ids"]  # 같은 실험을 다시 낼 수 없는 것도 그대로다
        assert json.loads(view_text(world.round(NIGHT)))["tools"] == []


# 후보의 한눈 보기와 두 묶음의 순수익 견줌으로 가는 이름: 만드는 모듈, 그것을 부르는 명령과 자식.
_OVERVIEW = {"candidates", "catalog", "cli", "__main__", "models_worker", "show_candidates", "CandidateSources",
             "bundle_returns", "compare_bundles"}
_OVERVIEW_TEXT = re.compile(
    r"models_worker|show_candidates|CandidateSources|\bcatalog\b.*\bcandidates\b|^\s*catalog\s*$|models/candidates"
    r"|\bexperiments[./](candidates|catalog|cli)\b|\bcandidates\.py\b|^\.+([\w.]*\.)?(candidates|catalog|cli)$"
    r"|\bbundle_returns\b|\bcompare_bundles\b|\bcompare-returns\b"
)
# 이름을 글자로 받아 모듈이나 속성을 꺼내는 함수.
_BY_NAME = {"getattr", "attrgetter", "import_module", "__import__", "find_spec", "resolve_name", "run_module"}


def _called(node: ast.expr) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _reaches_overview(code: str, module: str) -> list[str]:
    """그 모듈의 코드에서 한눈 보기로 가는 곳. 상대 가져오기는 절대 이름으로 풀어 본다. 이어 붙여 숨긴 글자는 보지 않는다."""
    tree = ast.parse(code)
    notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}  # 설명 글
    found = []

    def is_overview(name: str) -> bool:
        parts = name.split(".")
        if parts[:2] == ["roboframework", "api"]:
            return True
        return parts[:2] == ["roboframework", "experiments"] and bool({*parts[2:]} & (_OVERVIEW | {"*"}))

    for node in ast.walk(tree):
        hit = False
        if isinstance(node, ast.Import):
            hit = any(is_overview(alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = module.split(".")[:-node.level] if node.level else []
            source = ".".join([*base, *([node.module] if node.module else [])])
            hit = any(is_overview(f"{source}.{alias.name}") for alias in node.names)
        elif isinstance(node, ast.Attribute):
            hit = node.attr in _OVERVIEW - {"__main__"}
        elif isinstance(node, ast.Call) and _called(node.func) in _BY_NAME:
            hit = any(isinstance(part, ast.Constant) and isinstance(part.value, str) and {*part.value.split(".")} & _OVERVIEW
                      for value in (*node.args, *(item.value for item in node.keywords)) for part in ast.walk(value))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes:
            hit = _OVERVIEW_TEXT.search(node.value) is not None
        if hit:
            found.append(f"{module}:{node.lineno}: {ast.unparse(node)[:120]}")
    return found


@pytest.mark.parametrize("code", [
    "from roboframework.experiments.candidates import show_candidates",
    "from roboframework.experiments import candidates as c",
    "from roboframework.experiments import *",
    "import roboframework.experiments.candidates",
    "from roboframework.experiments.catalog import list_attempts",
    "from roboframework.experiments.cli import main",
    "from roboframework.api import models_worker",
    "from roboframework import api",
    "from ..experiments.candidates import show_candidates as s",
    "from ..experiments import candidates",
    "from ..api.models_worker import run_worker",
    "from .. import api",
    "import roboframework.experiments as e\ne.candidates.show_candidates",
    "from roboframework import experiments\nx = experiments.candidates",
    "from .. import experiments\nx = getattr(experiments, 'candidates')",
    "import operator\nx = operator.attrgetter('candidates')",
    "import importlib\nimportlib.import_module('roboframework.experiments.candidates')",
    "import importlib\nimportlib.import_module('.candidates', 'roboframework.experiments')",
    "import importlib\nimportlib.import_module('..experiments.candidates', __package__)",
    "from importlib import import_module as load\nload('.candidates', package='roboframework.experiments')",
    "__import__('roboframework.experiments', fromlist=['candidates'])",
    "argv = [python, '-m', 'roboframework.experiments', 'catalog', 'candidates']",
    "command = 'python -m roboframework.experiments catalog  candidates --journal-dir x'",
    "command = f'python -m roboframework.experiments catalog candidates --journal-dir {x}'",
    "command = 'python -m roboframework.experiments catalog --journal-dir x candidates'",
    "argv = [python, '-m', 'roboframework.api.models_worker', request]",
    "url = f'{base}/v1/models/candidates'",
    "file = 'src/roboframework/experiments/candidates.py'",
    "from roboframework.experiments.bundle_returns import x",
    "from ..experiments import bundle_returns as b",
    "from roboframework.experiments import compare_bundles",
    "import importlib\nimportlib.import_module('.bundle_returns', 'roboframework.experiments')",
    "from .. import experiments\nx = experiments.bundle_returns",
    "argv = [python, '-m', 'roboframework.experiments', 'compare-returns', '--month', month]",
    "command = f'python -m roboframework.experiments compare-returns --first {x}'",
    "file = 'src/roboframework/experiments/bundle_returns.py'",
])
def test_the_wall_check_sees_every_way_to_the_overview(code: str) -> None:
    """벽을 보는 검사가 한눈 보기와 두 묶음의 순수익 견줌을 부르는 길마다(가져오기, 상대 이름, 속성, 글자로 된 이름, 명령, 자식, 주소) 걸리는지 본다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    assert _reaches_overview(code, "roboframework.agents.weekly")


@pytest.mark.parametrize("code", [
    "from roboframework.experiments.journal import quarter_at", "from .cli import main", "from . import cli",
    "from roboframework.agents.cli import main", "view = {'candidates': 3}", "getattr(error, 'kind', None)",
    "'부르지 않는다: catalog candidates'", "argv = [python, '-m', 'roboframework.experiments', 'allocate']",
    "'부르지 않는다: compare-returns'",
])
def test_the_wall_check_lets_ordinary_code_pass(code: str) -> None:
    """에이전트 자신의 모듈과 다른 실험 모듈, 설명 글은 걸리지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    assert _reaches_overview(code, "roboframework.agents.weekly") == []


def test_agents_never_reach_the_candidates_overview() -> None:
    """에이전트 패키지는 후보의 한눈 보기와 두 묶음의 순수익 견줌을 부르지 않는다: 그 모듈, 명령(`catalog`, `compare-returns`), API의 자식을 가져오거나 이름으로 부르는 곳이
    없고, 늦게 가져오는 실험 모듈까지 모두 올려도 그 모듈이 올라오지 않는다. 자식 가운데 누구에게도 장부의 자리를 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    import roboframework.agents
    from roboframework.agents.env import AGENT_ENV, BASE_ENV, FORBIDDEN_ENV

    late: set[str] = set()
    names = []
    folder = Path(roboframework.agents.__file__).parent
    for file in sorted(folder.rglob("*.py")):
        # __init__은 .__init__을 붙인 채로 두어야 상대 이름의 단계가 맞는다.
        module = ".".join(("roboframework.agents", *file.relative_to(folder).with_suffix("").parts))
        code = file.read_text(encoding="utf-8")
        # 다시 학습의 판정만 순수익 견줌의 명령을 이름으로 부른다(EngineRetrain.md 9.6). 그 모듈은 에이전트가 가져오지 않는다.
        found = [item.split(": ", 1)[1] for item in _reaches_overview(code, module)]
        assert found == (["'compare-returns'"] if file.name == "retrain_judge.py" else []), module
        # 2층 장부의 자리를 아는 곳은 금지 목록뿐이다.
        assert "PORTFOLIO_CONFIRMATION_DIR" not in code or file.name == "env.py", module
        late |= {ast.unparse(node) for node in ast.walk(ast.parse(code))
                 if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("roboframework.experiments")}
        if file.stem not in ("__init__", "__main__"):
            names.append(module)
    assert late  # 늦게 가져오는 실험 모듈이 있다
    code = "\n".join(["import sys", *(f"import {name}" for name in names), *sorted(late),
                      "print([name for name in ('candidates', 'bundle_returns') if f'roboframework.experiments.{name}' in sys.modules])"])
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
    passed = {name for names in AGENT_ENV.values() for name in names} | set(BASE_ENV)
    assert not {name for name in passed if "CONFIRMATION" in name or "HOLDOUT" in name}
    assert {"ROBOFRAMEWORK_CONFIRMATION_DIR", "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR", "ROBOFRAMEWORK_HOLDOUT_DIR"} <= {
        *FORBIDDEN_ENV}


def test_a_replaced_model_and_its_trials_never_reach_the_agent(tmp_path: Path) -> None:
    """1층을 바꾼 뒤의 번호(목표 파일, 매매의 변수), 두 구간 시험과 잠근 시험의 기록이 있으나 없으나 보내는 글과 회차의 결과가 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    world = World(tmp_path)
    _plain(world)
    before = view_text(world.round(NIGHT))
    kept = _checks(world.round(NIGHT), world.tops)
    research = world.journal.parent
    for name, document in {
        "targets/2027-01-04.json": {"day": "2027-01-04", "attempt": 3, "allocation": {"trial": 5}, "m": SENTINEL},
        "policy_tests/abc/policy_test.json": {"id": "abc", "passed": True, "m": SENTINEL},
        "holdout/abc.json": {"experiment_id": world.tops[0], "passed": True, "metrics": {"m": SENTINEL}},
    }.items():
        (research / name).parent.mkdir(parents=True, exist_ok=True)
        (research / name).write_text(json.dumps(document))
    view = world.round(NIGHT)
    assert view_text(view) == before and _checks(view, world.tops) == kept


def _reaches_bundle_month(code: str, module: str) -> list[str]:
    """그 모듈의 코드에서 매매 패키지(묶음의 한 달을 세는 곳)로 가는 줄. 가져오기, 글자로 된 이름과 명령, 파일 이름을 본다."""
    found = []
    for node in ast.walk(ast.parse(code)):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = module.split(".")[:-node.level] if node.level else []
            source = ".".join([*base, *([node.module] if node.module else [])])
            names = [f"{source}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        elif isinstance(node, ast.Attribute):
            names = [f"roboframework.{node.attr}"]
        elif isinstance(node, ast.Call) and _called(node.func) in _BY_NAME:
            names = [f"roboframework.{part}" for value in (*node.args, *(item.value for item in node.keywords))
                     for one in ast.walk(value) if isinstance(one, ast.Constant) and isinstance(one.value, str)
                     for part in one.value.split(".")]
        # 서비스 패키지도 막는다. 매매 서비스가 매매 패키지를 부른다.
        if any(re.search(r"roboframework[./](trading|services)\b|^\.+(trading|services)\b|bundle_month|BUNDLE_ANSWERS|live_ledger|bundles\.jsonl"
                         r"|LIVE_(LEDGER|TARGETS|POLICY|TRADING)", name)
               for name in names):
            found.append(f"{module}:{getattr(node, 'lineno', 0)}")
    return found


def _ledger_names(code: str) -> set[str]:
    """장부(`ledger`)에서 읽는 이름. 장부를 통째로 다른 이름에 담거나 넘기면 `ledger` 자체가 든다."""
    tree = ast.parse(code)
    read = {id(node.value): node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    return {read.get(id(node), "ledger") for node in ast.walk(tree)
            if isinstance(node, ast.Name) and node.id == "ledger" and isinstance(node.ctx, ast.Load)}


@pytest.mark.parametrize("line", ["ledger.entered", "ledger.month_bundle('2027-01', None)", "getattr(ledger, 'entered')", "x = ledger"])
def test_the_wall_check_sees_what_is_read_from_the_ledger(line: str) -> None:
    """실전 장부에서 지금 것 밖의 것(앞서 들어간 묶음들)을 읽는 줄을 더하면 벽의 검사가 걸린다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    from roboframework.agents import retrain_live

    code = Path(retrain_live.__file__).read_text(encoding="utf-8")
    assert _ledger_names(code) == {"pending", "current"} != _ledger_names(f"{code}\n{line}\n")


@pytest.mark.parametrize("code", [
    "from roboframework.trading.bundle_month import count_month", "from roboframework import trading",
    "from ..trading import bundle_month", "from .. import trading", "import roboframework.trading.bundle_month as b",
    "argv = [python, '-m', 'roboframework.trading', 'bundle', 'status']", "path = folder / 'bundle_month.jsonl'",
    "import importlib\nimportlib.import_module('..trading', 'roboframework.agents')",
    "from roboframework.services import trading", "from ..services import trading as t", "from ..services.trading import main",
    "import roboframework\nx = getattr(roboframework, 'trading')", "import roboframework\nx = roboframework.trading",
    "import os\nfolder = os.environ['ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR']", "from x import BUNDLE_ANSWERS_DIR",
    "import os\nfolder = os.environ['ROBOFRAMEWORK_LIVE_LEDGER_DIR']", "path = folder / 'bundles.jsonl'",
])
def test_the_wall_check_sees_every_way_to_the_bundle_month(code: str) -> None:
    """벽을 보는 검사가 묶음의 한 달로 가는 길마다 걸리는지 본다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    assert _reaches_bundle_month(code, "roboframework.agents.weekly")


def test_the_bundle_month_never_reaches_the_agent(tmp_path: Path) -> None:
    """에이전트 패키지에는 묶음의 한 달을 세는 모듈, 명령, 파일로 가는 줄이 없고 계좌 폴더의 자리는 받지 않는다. 그 기록(닫힌
    묶음, 체결을 본 달, 날마다의 상태와 목표의 사본, 매매 기록), 다시 학습의 폴더, 실전 장부와 실전의 목표와 정책이 있으나 없으나 보내는 글과 검사의 답이 바이트까지 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#75-여럿-가운데-고르는-치우침과-벽
    """
    import roboframework.agents
    from roboframework.agents.env import AGENT_ENV, BASE_ENV, FORBIDDEN_ENV

    folder = Path(roboframework.agents.__file__).parent
    for file in sorted(folder.rglob("*.py")):
        module = ".".join(("roboframework.agents", *file.relative_to(folder).with_suffix("").parts))
        code = file.read_text(encoding="utf-8")
        found = [code.splitlines()[int(item.split(":")[1]) - 1].strip() for item in _reaches_bundle_month(code, module)]
        # 답의 폴더와 실전의 네 변수는 금지한 변수의 목록에 한 번씩만 나온다. 다시 학습의 판정만 매매한 날을 같은 함수로 세고 실제 수익(참고)을 읽는다.
        # 실전 장부를 읽는 곳은 retrain_live 하나고, 그 자리를 받는 것은 다시 학습의 설정뿐이다(EngineRetrain.md 9.8).
        allowed = {"env.py": 5, "retrain_judge.py": 4, "retrain_state.py": 2, "retrain_live.py": 7}.get(file.name, 0)
        assert len(found) == allowed, (module, found)
        assert "retrain_live" not in code or file.name.startswith("retrain"), module
        if file.name == "retrain_live.py":  # 장부를 읽는 함수와 제안의 모양뿐이다. 한 달을 세는 모듈과 순수익의 답은 없다.
            assert sorted({line.split("#")[0].strip() for line in found}) == [
                "from roboframework.trading.live_ledger import LiveLedgerCut, LiveLedgerError, read_ledger",
                "from roboframework.trading.live_offer import LiveOffer",
                "from roboframework.trading.live_offer import OFFER_DAYS, LiveOffer",
                "if places.live_ledger is None:", "ledger = read_ledger(places.live_ledger)", "return places.live_ledger is None and places.live_pointer is None"]
            assert _ledger_names(code) == {"pending", "current"}  # 지금 든 것과 끝맺지 않은 것만 읽는다.
        if file.name == "retrain_judge.py":
            assert found == ["from roboframework.trading.accounts import AccountPaths",
                             "from roboframework.trading.records import decode_instrument, decode_snapshot",
                             "from roboframework.trading.bundle_month import MonthSources, count_month",
                             "from roboframework.trading.bundle_month import enough_days"]
    assert {"ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR"} <= {*FORBIDDEN_ENV}
    given = {*BASE_ENV, *(name for names in AGENT_ENV.values() for name in names)}
    # 두 묶음의 순수익 견줌의 답의 폴더도 자식에게 넘기지 않는다.
    assert not {"ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR"} & given

    world = World(tmp_path)
    _plain(world)
    before, kept = view_text(world.round(NIGHT)), _checks(world.round(NIGHT), world.tops)
    bundle = {"experiment_id": world.tops[0], "rule": "equal_weight", "trial": 5, "choices": [{"m": SENTINEL}], "setting": None}
    # 계좌 폴더가 에이전트가 읽는 폴더들 바로 옆이나 안에 놓여도 같다.
    for account in (tmp_path / "account", world.journal.parent, world.journal.parent / "targets"):
        for name, document in {
            "bundle_month.jsonl": {"type": "closed", "at": "2027-01-05T00:00:00+00:00", "reason": "lost", "bundle": bundle},
            "journal.jsonl": {"type": "adopted", "m": SENTINEL},
            "reports/2026-12.json": {"format": "roboframework.retrain-report", "m": SENTINEL},
            "work/2027-01/state.json": {"format": "roboframework.retrain-month", "m": SENTINEL},
            "live/current.json": {"format": "roboframework.policy-pointer", "m": SENTINEL},
            "live-offer.json": {"format": "roboframework.live-offer", "fingerprint": SENTINEL},
            "notices.jsonl": {"key": "judged:2026-12", "code": SENTINEL},
            "live-ledger/bundles.jsonl": {"type": "planned", "from": "2027-01-04", "bundle": bundle},
            "live-ledger/bundles.head.json": {"number": 2, "sha256": SENTINEL},
            "live-account/current.json": {"format": "roboframework.policy-pointer", "account": "live", "m": SENTINEL},
            "live-targets/2027-01-04.json": {"day": "2027-01-04", "account": "live", "experiment_id": world.tops[0], "m": SENTINEL},
            "answers/2026-12/0123456789abcdef.json": {"format": "roboframework.bundle-returns", "m": SENTINEL},
            "service/days/2027-01-04.json": {"day": "2027-01-04", "approval": "approved", "m": SENTINEL},
            "service/targets/2027-01-04.json": {"day": "2027-01-04", "experiment_id": world.tops[0], "m": SENTINEL},
        }.items():
            (account / name).parent.mkdir(parents=True, exist_ok=True)
            (account / name).write_text(json.dumps(document) + "\n")
    view = world.round(NIGHT)
    assert view_text(view) == before and _checks(view, world.tops) == kept


def test_the_scoreboard_never_reaches_the_agent(tmp_path: Path) -> None:
    """성적표와 겨룸, 확인 추천, 휴장일에 다시 잰 기록이 있으나 없으나, 무엇이 적혀 있으나 모델 보기의 보내는 글은 바이트까지 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    _plain(world)
    before = view_text(world.round(NIGHT))
    runs = world.paths.runs_dir("execute")
    (runs / "contests").mkdir(parents=True)
    (runs / "scores.jsonl").write_text(json.dumps({"agent": "model", "number": 1, "m": SENTINEL}) + "\n")
    (runs / "cpu.jsonl").write_text(json.dumps({"tag": "x", "cpu_seconds": SENTINEL}) + "\n")
    (runs / "contests" / "000001-check-1.json").write_text(json.dumps({"decision": "judged", "m": SENTINEL}))
    (runs / "confirm_advice").mkdir()
    (runs / "confirm_advice" / "2026Q4.json").write_text(json.dumps({"quarter": "2026Q4", "advice": {"m": SENTINEL}}))
    (runs / "holiday_done.jsonl").write_text(json.dumps({"day": "2027-01-02", "job": "cscv", "attempt": 1}) + "\n")
    (runs / "000001").mkdir(exist_ok=True)
    (runs / "000001" / "holiday.json").write_text(json.dumps({"jobs": [{"result": {"probability": SENTINEL}}]}))
    for folder in world.journal.glob("0*"):
        (folder / "remeasure").mkdir()
        (folder / "remeasure" / "yearly_m-0.json").write_text(json.dumps({"m": SENTINEL}))
    assert view_text(world.round(NIGHT)) == before


@pytest.mark.parametrize("text", [None, "{broken", json.dumps({
    "format": "roboframework.leaks-summary", "format_version": 1, "confirmations": 12, "threshold": 10, "after_review": 3})])
def test_the_leak_ledger_never_reaches_the_agent(tmp_path: Path, text: str | None) -> None:
    """확인 장부의 폴더에 비트 장부와 그 요약이 있거나 깨졌어도 보내는 글, 회차의 결과, 무작위 제안이 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    found = []
    for name in ("without", "with"):
        world = World(tmp_path / name)
        _plain(world)
        if name == "with" and text is not None:
            (world.ledger / "leaks_summary.json").write_text(text)
            (world.ledger / "leaks.jsonl").write_text(text)
        view = world.round(NIGHT)
        found.append((view_text(view), _checks(view, world.tops), sorted(world.result), world.random_proposals(),
                      (world.paths.runs_dir("model") / SHOWN_FILE).read_text()))
    assert found[0] == found[1]


def test_each_round_writes_what_it_shows_for_the_leak_ledger(tmp_path: Path) -> None:
    """모델 에이전트를 부르기 앞에 그날의 `bases`와 판을 한 줄 적는다. 쓰다 만 줄은 지우고 잇는다. 부르지 않은 회차에는 적지
    않는다. 비트 장부의 명령이 이 파일을 그대로 읽어 "재지 못함"이 아니게 된다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    from roboframework.agents.weekly import LEAKS_SUMMARY_NAME, read_leaks
    from roboframework.experiments import leak_ledger

    world = World(tmp_path)
    _plain(world)
    file = world.paths.runs_dir("model") / SHOWN_FILE
    assert file == world.paths.root / leak_ledger.SHOWN_FILE and leak_ledger.LEAKS_SUMMARY_FILE == LEAKS_SUMMARY_NAME
    ledger, journal = tmp_path / "empty-ledger", tmp_path / "empty-journal"
    ledger.mkdir()
    journal.mkdir()
    leak_ledger.update_leaks(ledger, journal=journal, agents=world.paths.root)
    assert read_leaks(ledger) == {"confirmations": 0, "threshold": 10, "after_review": None}
    seen: list[int] = []

    def spawn(argv, env) -> int:
        seen.append(len(file.read_text().splitlines()))
        return 0

    def run(moment: dt.datetime) -> dict:
        return model_round(world.paths, world.settings, journal_dir=world.journal, confirmation_dir=world.ledger,
                           now=moment, child_env={}, spawn=spawn, allowed=ALLOWED)

    run(NIGHT)
    view = json.loads((world.paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())
    line = json.loads(file.read_text())
    assert line == {"at": NIGHT.isoformat(), "bases": [base["experiment_id"] for base in view["bases"]],
                    "prompt": {"version": 1, "written_at": load_prompt(1).written_at.isoformat()}}
    assert world.tops[0] in line["bases"]
    with file.open("a") as handle:
        handle.write('{"at": "20')
    run(NIGHT + dt.timedelta(days=1))
    assert seen == [1, 2] and len(file.read_text().splitlines()) == 2
    assert "skipped" in run(NIGHT + dt.timedelta(days=3)) and len(file.read_text().splitlines()) == 2  # 토요일
    leak_ledger.update_leaks(ledger, journal=journal, agents=world.paths.root)
    assert read_leaks(ledger)["after_review"] == 0


def test_a_round_rests_when_the_folder_above_the_journal_is_closed(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """시도 기록의 위 폴더에 권한이 없으면 옛 보기를 지우고 `view_failed`로 적으며 쉰다. 점검은 까닭을 JSON으로 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    world.visible()
    world.round(NIGHT)
    above = world.journal.parent
    above.chmod(0)
    try:
        if os.access(above, os.X_OK):
            pytest.skip("root ignores folder permissions")
        calls: list = []
        result = model_round(world.paths, world.settings, journal_dir=world.journal, confirmation_dir=world.ledger,
                             now=NIGHT, child_env={}, spawn=lambda argv, env: calls.append(argv) or 0, allowed=ALLOWED)
        assert result == {"skipped": "view_failed: PermissionError"} and calls == []
        assert not (world.paths.views_dir / f"{MODEL_VIEW_NAME}.json").exists()
        assert "PermissionError" in (world.paths.runs_dir("model") / SKIPPED_FILE).read_text()
        env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": str(world.journal),
               "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR": str(world.ledger)}
        assert main(["--check"], environ=env) == 1
        assert json.loads(capsys.readouterr().out) == {"model_agent": False, "ready": False, "journal": "unreadable",
                                                       "reason": "PermissionError"}
    finally:
        above.chmod(0o700)


def test_only_listed_fields_are_sent_and_closed_states_have_no_reason(tmp_path: Path) -> None:
    """안쪽 칸까지 넣는 목록이다: 모든 시도의 수, 시도 번호, 낸 사람, 모르는 새 칸은 보내지 않는다. 거절과 만료는
    까닭 없이 `closed`, 돌다 실패한 것은 `failed`다. 보기 파일에는 코드가 쓰는 시도 번호가 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    world.visible()
    for state in (MarkState.REFUSED, MarkState.EXPIRED, MarkState.FAILED):
        world.own(FAR_ONE, 0, state=state)
    view = world.round(NIGHT)
    assert view["bases"][0]["attempt"] == 1 and view["state"]["trial_count"] == 6
    view["bases"][0]["new_field"] = view["history"][0]["new_field"] = view["state"]["new_field"] = 1
    view["history"][0]["result"]["reason"] = "rejected_by_human"
    text = view_text(view)
    assert text in build_messages(view, load_prompt(1))[-1].content
    for word in ("trial_count", "attempt", "proposed_by", "new_field", "rejected", "refused", "expired", "checks"):
        assert word not in text, word
    sent = json.loads(text)
    assert [line["result"]["status"] for line in sent["history"]] == ["closed", "closed", "failed"]
    assert set(sent["state"]) == {"remaining", "far_refill"}


def test_round_rests_without_the_ledger_and_runs_with_an_empty_one(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """확인 장부의 자리가 없거나, 폴더가 없거나, 읽을 수 없으면 옛 보기를 지우고 까닭을 남기며 쉰다. 빈 폴더면 돈다.
    점검 명령은 아무것도 쓰지 않고 폴더의 상태와 수를 보이며, 읽을 수 없으면 1로 끝난다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    world.visible()
    view = world.paths.views_dir / f"{MODEL_VIEW_NAME}.json"
    world.round(NIGHT)
    file = tmp_path / "file"
    file.write_text("x")
    calls: list = []
    for folder, code in ((None, "not_given"), (tmp_path / "typo", "missing"), (file, "unreadable")):
        view.write_text("{}")
        result = model_round(world.paths, world.settings, journal_dir=world.journal, confirmation_dir=folder,
                             now=NIGHT, child_env={}, spawn=lambda argv, env: calls.append(argv) or 0, allowed=ALLOWED)
        assert result == {"skipped": f"confirmation_names_{code}"} and not view.exists()
    # 첫 줄은 가짜 자식이 실행 기록을 남기지 않은 앞의 회차다.
    assert calls == [] and len((world.paths.runs_dir("model") / SKIPPED_FILE).read_text().splitlines()) == 4
    before = sorted(str(item) for item in tmp_path.rglob("*"))

    def check(folder: Path | None) -> tuple[int, dict]:
        env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": str(world.journal)}
        if folder is not None:
            env["ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"] = str(folder)
        code = main(["--check"], environ=env)
        return code, json.loads(capsys.readouterr().out)

    assert check(None) == (1, {"model_agent": False, "journal": "ok", "attempts": 6, "ready": False,
                                "confirmation_names": "not_given"})
    code, shown = check(world.ledger)
    assert code == 0 and shown["confirmation_names"] == "empty" and shown["visible_attempts"] == 6
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": str(tmp_path / "typo"),
           "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR": str(world.ledger)}
    assert main(["--check"], environ=env) == 1
    assert json.loads(capsys.readouterr().out) == {"model_agent": False, "ready": False, "journal": "missing"}
    assert model_round(world.paths, world.settings, journal_dir=tmp_path / "typo", confirmation_dir=world.ledger,
                       now=NIGHT, child_env={}, spawn=lambda argv, env: calls.append(argv) or 0,
                       allowed=ALLOWED) == {"skipped": "journal_missing"} and calls == []
    assert sorted(str(item) for item in tmp_path.rglob("*")) == before
    (world.ledger / f"{world.tops[0]}.json").write_text("{}")
    (world.ledger / f"{'0' * 64}.json").write_text("{}")
    code, shown = check(world.ledger)
    assert (code, shown["confirmed"], shown["confirmed_in_journal"], shown["visible_attempts"]) == (0, 2, 1, 5)


def test_correlations_are_copied_once_per_window_and_kept_when_the_fill_fails(tmp_path: Path) -> None:
    """상관의 사본은 창마다 한 번, 표를 채운 뒤 보이던 통계량끼리의 짝만 남겨 바꾼다. 채우지 못하면 앞의 사본을 두고
    같은 창에서 다시 하지 않는다. 준 시도의 값만 재지 못해 1로 끝나면 표는 채워졌으므로 사본을 바꾼다. 모델 에이전트가 꺼져 있으면 하지 않고, 시도로 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    world = World(tmp_path)
    world.settings = AgentSettings(model_agent=True, weekly_random_runs=0)  # 실험을 돌리지 않는다
    world.visible()
    world.attempt(_doc(features=(MOMENTUM, LONGER)), m=1.0)
    world.attempt(_doc(features=(MOMENTUM, FORMULA)), m=1.0, confirmed=True)
    world.round(NIGHT)
    copy = world.paths.root / "model" / "feature_correlations.json"
    calls: list = []

    def run(moment: dt.datetime, code: int = 0, settings: AgentSettings | None = None) -> None:
        def child(argv, env, fds, deadline) -> ChildResult:
            calls.append(argv)
            done = world.child(argv, env, fds, deadline)
            return ChildResult(code, output=done.output if code < 2 else "")

        execute_once(world.paths, settings or world.settings, world.places, executor_env={}, now=lambda: moment,
                     holidays={}, runner=child)

    night = NIGHT + dt.timedelta(hours=1)
    run(night, settings=AgentSettings())
    assert calls == [] and not copy.exists()
    run(night)
    run(night + dt.timedelta(hours=1))
    pairs = json.loads(copy.read_text())["pairs"]
    assert len(calls) == 1 and [(pair["first"], pair["second"]) for pair in pairs] == [(MOMENTUM, LONGER)]
    kept = copy.read_bytes()
    tomorrow = night + dt.timedelta(days=1)
    run(tomorrow, code=2)
    run(tomorrow + dt.timedelta(hours=1))
    assert len(calls) == 2 and copy.read_bytes() == kept
    text = summary_text(weekly_summary(world.paths, now=tomorrow + dt.timedelta(days=7)))
    assert "통계량 상관의 사본을 만들지 못한 창: 1번" in text
    table = world.journal / "feature_correlations.json"
    for broken in ("{}", "{", None):  # 표가 없거나 틀리면 빈 사본으로 바꾸지 않는다
        table.unlink() if broken is None else table.write_text(broken)
        with pytest.raises(AgentFileError):
            save_visible_correlations(world.paths, world.journal)
        assert copy.read_bytes() == kept
    (world.paths.root / "model" / "feature_correlations.json").unlink()
    run(tomorrow + dt.timedelta(days=1), code=1)
    assert len(calls) == 3 and copy.read_bytes() == kept
    assert ProposalQueue(world.paths).week_usage(tomorrow).runs == 0
    assert (world.round(tomorrow)["checks"]["feature_correlations"]) == pairs
