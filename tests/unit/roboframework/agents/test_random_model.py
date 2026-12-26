"""무작위 제안기와 두 팔의 차례(평가·진화 순환의 단계 3). 가짜 시도 기록과 가짜 실험 명령만 쓴다.

@doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
"""

import datetime as dt
import hashlib
import json
import math
import os
import random
import threading
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

import roboframework.models.experiment  # noqa: F401  (부품을 등록함. 혼자 돌려도 뽑기의 지문이 같게)
from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.cli import main as agents_main
from roboframework.agents.convert import waiting_tools
from roboframework.agents.errors import AgentRefused
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once, main, next_arm, run_child
from roboframework.agents.model_view import write_model_view
from roboframework.agents.model import (
    SCHEMA_SHA256,
    ProposalProblem,
    RoundState,
    allowed_choices,
    experiment_id_of,
    model_once,
)
from roboframework.agents.model_round import SKIPPED_FILE, model_round
from roboframework.agents.model_view import reason_parts
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, week_of
from roboframework.agents.prompts import PROMPT_PINS, known_versions, load_prompt
from roboframework.agents.random_model import RANDOM_VERSION, _Draw, draw_item, draw_proposals, draw_value, random_seed
from roboframework.agents.scores import fill_scores, read_scores
from roboframework.agents.settings import load_settings
from roboframework.agents.weekly import summary_text, weekly_summary
from roboframework.llm import Completion, LLMClient, LLMTier, Spent, Usage

KST = dt.timezone(dt.timedelta(hours=9))
MONDAY = dt.datetime(2027, 1, 4, 20, 30, tzinfo=KST)
EXPERIMENT = ProposalKind.EXPERIMENT


def _doc(depth: int = 3, *, horizon: int = 20, training: int = 504, linear: bool = False) -> dict:
    tree = {"name": "boosted_trees", "params": {"depth": depth, "feature_share": 0.8, "l2": 1.0, "learning_rate": 0.05,
                                                "max_trees": 100, "min_rows_per_leaf": 50, "row_share": 0.8}}
    return {"format": "roboframework.experiment", "format_version": 1,
            "periods": {"training_days": training, "validation_days": 126},
            "universe": {"name": "top_trading_value", "params": {"days": 5, "size": 20}},
            "features": [{"name": "momentum", "params": {"days": 20, "skip_days": 0}},
                         {"name": "volatility", "params": {"days": 20}}],
            "target": {"name": "forward_return", "params": {"horizon_days": horizon}},
            "architecture": {"name": "rank_linear", "params": {}} if linear else tree, "seed": 0}


BASES = [*(_doc(depth) for depth in range(1, 6)), _doc(linear=True), _doc(horizon=5), _doc(training=756)]


@pytest.fixture(scope="module")
def view() -> dict:
    """바탕 여덟과 식 둘과 실제 부품 목록의 보기.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    return {"bases": [{"experiment_id": experiment_id_of(item), "experiment": item, "attempt": place}
                      for place, item in enumerate(BASES, start=1)],
            "tools": [{"tool_id": "1" * 64, "formula": "rank(volume)"}, {"tool_id": "2" * 64, "formula": "rank(close)"}],
            "allowed": allowed_choices(), "checks": {"open_days": 1440}, "state": {"trial_count": 8}}


def _state(view: dict) -> RoundState:
    return RoundState({"near": 8, "far": 4, "near_low": 3, "far_tool": 2}, set(),
                      frozenset(base["experiment_id"] for base in view["bases"][5:]), True)


def test_the_same_view_and_day_give_the_same_proposals(view: dict) -> None:
    """씨앗은 서울 날짜와 보내는 글이다. 시도 번호나 시도의 수처럼 보내지 않는 칸은 바꾸지 않는다. 몫의 표대로 다 내고,
    가까이와 멀리와 상관이 낮은 바탕과 새 툴의 몫을 지킨다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    seed = random_seed(view, MONDAY)
    hidden = {**view, "state": {"trial_count": 99}, "bases": [{**base, "attempt": 70} for base in view["bases"]]}
    assert random_seed(hidden, MONDAY + dt.timedelta(hours=3)) == seed
    assert random_seed(view, MONDAY + dt.timedelta(hours=4)) != seed  # 서울 날짜가 바뀜
    assert random_seed({**view, "tools": []}, MONDAY) != seed
    found = draw_proposals(view, _state(view), 12, seed)
    assert [{**line, "base_attempt": 70} for line in found] == draw_proposals(hidden, _state(view), 12, seed)
    for number in range(8):
        lines = draw_proposals(view, _state(view), 25, f"{number:064x}")
        assert Counter(line["group"] for line in lines) == {"near": 8, "far": 4}  # 몫까지만
        assert sum(line["low_base"] for line in lines if line["kind"] == "near") >= 3
        assert sum(line["uses_tool"] for line in lines if line["kind"] == "far") >= 2
        assert len({line["experiment_id"] for line in lines}) == 12


def test_the_draws_cover_what_the_agent_can_choose(view: dict) -> None:
    """바탕 여덟, 여섯 가지 op, 두 툴, 네 구조를 모두 뽑는다. 넓은 범위의 날 수는 로그로 고르게다. 범위가 없는 글 값은
    바탕에 쓰인 값에서만 뽑는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    lines = [line for number in range(20) for line in draw_proposals(view, _state(view), 12, f"{number:064x}")]
    assert len({line["base"] for line in lines}) == 8
    assert len({change["op"] for line in lines for change in line["changes"]}) == 6
    assert {line["experiment"]["architecture"]["name"] for line in lines} == set(view["allowed"]["architectures"])
    assert {tool for line in lines for tool in line["tool_ids"]} == {"1" * 64, "2" * 64}
    assert all(len(line["changes"]) <= 8 for line in lines)
    assert not any("index" in feature["params"] for line in lines for feature in line["experiment"]["features"])
    draw = _Draw("1")
    days = sorted(draw_value({"type": "int", "minimum": 1, "maximum": 1000}, draw) for _ in range(2000))
    assert (days[0], days[-1] > 900) == (1, True) and 20 < days[1000] < 45
    small = [draw_value({"type": "int", "minimum": 1, "maximum": 6}, draw) for _ in range(6000)]
    assert set(small) == set(range(1, 7)) and max(Counter(small).values()) < 1150
    shares = [draw_value({"type": "float", "minimum": 0.3, "maximum": 1}, draw) for _ in range(2000)]
    assert 0.3 <= min(shares) and max(shares) <= 1 and math.isclose(sum(shares) / 2000, 0.65, abs_tol=0.02)
    assert draw_value({"type": "str"}, draw, ["kospi"]) == "kospi"
    with pytest.raises(ValueError):
        draw_value({"type": "str"}, draw)


# 판마다의 지문: 프롬프트와 답의 꼴, 무작위 제안기가 정해 둔 씨앗에서 뽑은 것. 있는 줄은 고치지 않는다. 글이나 뽑는 법을
# 바꾸면 새 판 파일과 PROMPT_PINS의 줄을 더하거나 RANDOM_VERSION을 올리고 줄을 더한다.
PROMPTS = {1: ("965603baab3392fe6a7299d35b23117bcf1afc941cbdf2a60cca5829ee34cc47", "4b49f187ab7840a3eb1bb92fbeb2a6bcaf92b501533919510869dedcf7bc2f34")}
DRAWS = {1: "23af0897719e53fc1c00a0ace195349f46c28ad4d1729af793e09bea1d7b50d1",
         2: "e20a180ccad2cdf9802f93db5d814e40be41f68f9c3429f9ff38dcbf15f5e100"}


def test_a_changed_prompt_or_draw_needs_a_new_version() -> None:
    """프롬프트나 답의 꼴, 무작위로 뽑는 법이 바뀌었는데 판 번호가 그대로면 떨어진다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    assert {version: (load_prompt(version).sha256, SCHEMA_SHA256) for version in known_versions()} == PROMPTS
    assert dict(PROMPT_PINS) == {version: digest for version, (digest, _) in PROMPTS.items()}
    assert len(set(PROMPT_PINS.values())) == len(PROMPT_PINS)
    specs = {"depth": ("int", 1, 6), "feature_share": ("float", 0.3, 1), "l2": ("float", 0, 1000),
             "learning_rate": ("float", 0.005, 0.3), "max_trees": ("int", 10, 2000),
             "min_rows_per_leaf": ("int", 20, 20000), "row_share": ("float", 0.3, 1)}
    network = {"dropout": ("float", 0, 0.8), "filters": ("int", 2, 32), "learning_rate": ("float", 0.00001, 0.1),
               "max_epochs": ("int", 1, 100), "weight_decay": ("float", 0, 1), "width": ("int", 3, 15)}

    def table(items: dict) -> dict:
        return {name: {"type": kind, "minimum": low, "maximum": high, "choices": []}
                for name, (kind, low, high) in items.items()}

    days = {"days": ("int", 3, 1000)}
    fixed = {"bases": [{"experiment_id": f"{place:064d}", "experiment": item} for place, item in enumerate(BASES)],
             "tools": [{"tool_id": "1" * 64, "formula": "rank(volume)"}], "allowed": {
                 "architectures": {"boosted_trees": table(specs), "rank_linear": {}, "small_cnn": table(network)},
                 "features": {"momentum": table({**days, "skip_days": ("int", 0, 1000)}), "price_path": table(days),
                              "volatility": table(days)}}}
    draw, drawn = _Draw("7"), []
    for number in range(200):
        try:
            drawn.append(draw_item(fixed, fixed["bases"][number % 8], "far" if number % 2 else "near", draw))
        except ProposalProblem as problem:
            drawn.append(problem.code)
    drawn.append([[line["base"], line["changes"]] for line in draw_proposals(
        {**fixed, "checks": {"open_days": 1440}}, _state(fixed), 12, "7")])
    found = hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()
    assert max(DRAWS) == RANDOM_VERSION and DRAWS[RANDOM_VERSION] == found


def test_every_base_is_drawn_equally_often(view: dict) -> None:
    """바탕은 고르게 고르고, 검사에서 떨어지면 그 바탕 안에서 바꿈만 다시 뽑는다. 이웃이 거의 다 돈 바탕(잘 떨어짐)도 같은
    몫으로 나오고, 낼 것이 아예 없는 바탕만 다른 바탕에 넘긴다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    full = {"near": 9, "far": 9, "near_low": 0, "far_tool": 0}
    hard = json.loads(json.dumps(view))
    # 첫 바탕은 통계량이 16개라 더할 수 없고, 학습이 길어 길이를 늘릴 수도 없다.
    hard["bases"][0]["experiment"]["features"] = [
        {"name": "momentum", "params": {"days": days, "skip_days": 0}} for days in range(20, 36)]
    hard["bases"][0]["experiment"]["periods"]["training_days"] = 900
    for kind in ("near", "far"):
        only = {**full, "far" if kind == "near" else "near": 0}
        counts = Counter(draw_proposals(hard, RoundState(dict(only), set(), frozenset(), True), 1,
                                        f"{number:064x}")[0]["base"] for number in range(480))
        assert len(counts) == 8 and all(35 <= count <= 87 for count in counts.values()), counts  # 60 ± 3.7σ
    dead = json.loads(json.dumps(view))
    dead["bases"][0]["experiment"]["universe"]["name"] = "nothing"
    counts = Counter(draw_proposals(dead, RoundState(dict(full), set(), frozenset(), True), 1, f"{number:064x}")[0]["base"]
                     for number in range(120))
    assert len(counts) == 7 and sum(counts.values()) == 120


class World:
    """바탕 여섯이 든 시도 기록과 자리, 그리고 `run`을 흉내 내는 가짜 명령.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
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
        self.ran: list[str] = []
        for depth in range(1, 7):
            self.attempt(_doc(depth), 3.0 - depth / 10, "r")

    def attempt(self, document: dict, m: float, reason: str) -> None:
        """성공한 시도 하나."""
        folder = self.journal / f"{len(list(self.journal.glob('[0-9]*'))) + 1:06d}"
        folder.mkdir()
        (folder / "proposal.json").write_text(json.dumps({
            "experiment_id": experiment_id_of(document), "experiment": document, "reason": reason}))
        (folder / "result.json").write_text(json.dumps({"status": "succeeded", "result": {
            "folds": [{"validation_start": "2022-03-02"}] * 8}}))
        (folder / "gate1_common.json").write_text(json.dumps({
            "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "sharpe": 0.5, "t_ic": 1.0, "t_money": 1.0, "m": m, "annual_cost": 0.01,
            "excess_returns": [0.01, -0.01, 0.02, 0.0]}))

    def round(self, moment: dt.datetime) -> dict:
        """모델 회차 한 번(모델 에이전트는 부르지 않음)."""
        return model_round(self.paths, self.settings, journal_dir=self.journal, confirmation_dir=self.ledger, now=moment,
                           child_env={}, spawn=lambda argv, env: 0)

    def model_proposes(self, count: int, moment: dt.datetime) -> None:
        """모델 에이전트가 낸 것처럼 서로 다른 실험 제안을 쓴다."""
        queue = ProposalQueue(self.paths)
        for _ in range(count):
            number = max((int(file.stem) for file in self.paths.proposals_dir("model").glob("??????.json")), default=0)
            queue.submit("model", Proposal(
                kind=EXPERIMENT, file=_doc(1 + number % 6, training=600 + number), reason="near near [model-view 0]",
                proposed_by="agent.model", submitted_at=moment, parent="b" * 64, version=1))

    def night(self, moment: dt.datetime, *, most: int = 99) -> list[str]:
        """계산 창 한 번. most번 돌면 창이 끝난다. 돈 쪽의 차례를 돌려준다."""
        ran: list[str] = []

        def child(argv, env, fds, deadline) -> ChildResult:
            if argv[3] == "run":
                reason = argv[argv.index("--reason") + 1]
                self.attempt(json.loads(Path(argv[4]).read_text()), 0.1, reason)
                ran.append(argv[argv.index("--proposed-by") + 1].removeprefix("agent."))
            return ChildResult(0, output='{"correlation_pairs_written": 0}')

        execute_once(self.paths, self.settings, self.places, executor_env={}, holidays={}, runner=child,
                     now=lambda: moment if len(ran) < most else moment.replace(hour=23, minute=59) + dt.timedelta(hours=2))
        return ran


def test_a_round_writes_random_proposals_apart_from_the_agent(tmp_path: Path) -> None:
    """회차가 하루 몫 셋을 `proposals/random/`에 `agent.random`으로 쓴다. 같은 보기로 다시 부르면 내지 않는다. `STOP`이나
    꺼짐이면 내지 않는다. 모델의 제안, `history`, 남은 몫은 무작위의 제안이 있으나 없으나 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    world = World(tmp_path)
    folder = world.paths.proposals_dir("random")
    world.paths.stop_file.write_text("")
    assert world.round(MONDAY)["random"] == {"proposed": 0, "reason": "stopped"} and not folder.exists()
    world.paths.stop_file.unlink()
    world.model_proposes(2, MONDAY)
    first = world.round(MONDAY)
    assert first["random"] == {"proposed": 3, "reason": None} and first["exit_code"] == 0
    assert world.round(MONDAY + dt.timedelta(minutes=5))["random"]["reason"] == "already"
    assert world.round(MONDAY + dt.timedelta(days=1))["random"]["reason"] == "no_room"  # 셋이 아직 기다린다
    records = [json.loads(file.read_text()) for file in sorted(folder.glob("*.json"))]
    assert len(records) == 3 and {record["proposed_by"] for record in records} == {"agent.random"}
    assert all(record["version"] == RANDOM_VERSION and len(record["prompt_sha256"]) == 64 for record in records)
    assert all(reason_parts(record["reason"])[0] in ("near", "far") and "[random-2 " in record["reason"]
               for record in records)
    shown = json.loads((world.paths.views_dir / "model.json").read_text())
    for file in folder.glob("*.json"):
        file.unlink()
    world.round(MONDAY + dt.timedelta(days=1))
    alone = json.loads((world.paths.views_dir / "model.json").read_text())
    assert (shown["history"], shown["state"]) == (alone["history"], alone["state"])
    assert [line["number"] for line in shown["history"]] == [1, 2]
    assert shown["state"]["remaining"] == {"near": 7, "far": 4, "near_low": 3, "far_tool": 2}  # 13에서 둘을 뺀 것


def test_off_writes_nothing_and_a_failure_does_not_stop_the_agent(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """꺼져 있으면 무작위 제안기의 폴더도 생기지 않는다. 켜져 있는데 무작위 제안기가 실패하면 까닭을 적고 모델 에이전트는
    부른다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    monkeypatch.setattr(os, "fsync", lambda descriptor: None)  # 시간을 아낀다
    world = World(tmp_path)
    world.settings = AgentSettings()
    assert world.round(MONDAY) == {"skipped": "off"}
    assert not list(world.paths.root.rglob("*random*"))
    world.settings = AgentSettings(model_agent=True)

    def broken(*args, **values):
        raise ValueError("x")

    monkeypatch.setattr("roboframework.agents.random_model.draw_proposals", broken)
    result = world.round(MONDAY)
    assert result["random"] == "failed: ValueError" and result["exit_code"] == 0
    assert "failed: ValueError" in (world.paths.runs_dir("random") / SKIPPED_FILE).read_text()


def test_shares_are_kept_apart_and_never_exceed_the_sum(tmp_path: Path) -> None:
    """한 주에 모델 13, 무작위 12까지다. 모델이 다섯만 내도 무작위는 12에서 멈추고, 거꾸로도 그렇다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    world = World(tmp_path)
    queue = ProposalQueue(world.paths)
    for number in range(5):
        moment = MONDAY + dt.timedelta(days=number)
        world.model_proposes(1, moment)
        world.round(moment)
        world.night(moment + dt.timedelta(hours=1))
    usage = queue.week_usage(MONDAY)
    assert (usage.model_runs, usage.random_runs, usage.runs) == (5, 12, 17)
    kinds = Counter(reason_parts(json.loads(file.read_text())["reason"])[0]
                    for file in world.paths.proposals_dir("random").glob("??????.json"))
    assert kinds["far"] <= 4 and sum(kinds.values()) == 12
    assert Counter(line["arm"] for line in read_scores(world.paths)) == {"model:1": 5, "random:2": 12}
    week = MONDAY + dt.timedelta(days=7)
    world.model_proposes(20, week)
    ran = world.night(week + dt.timedelta(hours=1))
    assert Counter(ran) == {"model": 13}
    outcome = queue.week_usage(week)
    assert (outcome.model_runs, outcome.random_runs) == (13, 0)
    # 무작위의 제안이 몫보다 많이 쌓여도 12에서 멈춘다.
    later = week + dt.timedelta(days=7)
    for number in range(15):
        queue.submit("random", Proposal(kind=EXPERIMENT, file=_doc(training=700 + number), reason="near near",
                                        proposed_by="agent.random", submitted_at=later, parent="b" * 64, version=1))
    assert Counter(world.night(later + dt.timedelta(hours=1))) == {"random": 12}


def test_the_two_arms_take_turns_and_the_first_changes_every_day(tmp_path: Path) -> None:
    """두 팔은 하나씩 번갈아 돈다. 창이 짧아 끊기면 다음에는 그 창에서 덜 돈 쪽이 먼저이고, 날마다 먼저인 쪽이 바뀌어 여러
    날의 수가 같아진다.

    @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
    """
    world = World(tmp_path)
    queue = ProposalQueue(world.paths)
    nights = []
    for number in range(4):
        moment = MONDAY + dt.timedelta(days=number)
        world.model_proposes(3, moment)
        world.round(moment)
        nights.append(world.night(moment + dt.timedelta(hours=1), most=3))
        if number == 0:  # 같은 창에 다시 떠도 덜 돈 쪽이 먼저다
            assert next_arm(queue, MONDAY + dt.timedelta(minutes=30)) != nights[0][0]
    assert all(len(ran) == 3 and ran[0] == ran[2] != ran[1] for ran in nights), nights
    assert [ran[0] for ran in nights[:2]] == [ran[0] for ran in nights[2:]] and nights[0][0] != nights[1][0]
    assert queue.week_usage(MONDAY).model_runs == queue.week_usage(MONDAY).random_runs == 6
    last, first = dt.datetime(2027, 1, 31, 21, tzinfo=KST), dt.datetime(2027, 2, 1, 21, tzinfo=KST)
    empty = ProposalQueue(AgentPaths(tmp_path / "empty"))
    assert next_arm(empty, last) != next_arm(empty, first)  # 31일과 1일도 바뀐다


def test_an_experiment_left_for_a_person_is_counted_only_in_its_window(tmp_path: Path) -> None:
    """끊겨 사람에게 남긴 실험은 끊긴 창에서만 그 팔의 돈 것으로 센다. 다음 창에서 다시 보아도 표시가 바뀌지 않아 차례가
    기울지 않는다.

    @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
    """
    world = World(tmp_path)
    queue = ProposalQueue(world.paths)
    world.model_proposes(1, MONDAY)
    start = MONDAY + dt.timedelta(hours=1)

    def cut(argv, env, fds, deadline) -> ChildResult:
        if argv[3] == "run":
            folder = world.journal / "000099"
            folder.mkdir()
            (folder / "proposal.json").write_text(json.dumps({"reason": argv[argv.index("--reason") + 1]}))
        return ChildResult(-9, killed="memory")

    def window(moment: dt.datetime) -> None:
        execute_once(world.paths, world.settings, world.places, executor_env={}, holidays={}, runner=cut,
                     now=lambda: moment)

    window(start)
    kept = queue.mark("model", 1)
    assert kept["reason"] == "left_for_person: killed:memory attempt 99" and queue.experiments_since("model", start) == 1
    tomorrow = start + dt.timedelta(days=1)
    window(tomorrow)
    assert queue.mark("model", 1) == kept and queue.experiments_since("model", tomorrow) == 0
    line, = read_scores(world.paths)
    assert (line["status"], line["cut"], line["attempt"]) == ("failed", True, 99) and line["experiment_id"]


def test_old_random_proposals_expire_and_weekends_do_not_run_them(tmp_path: Path) -> None:
    """7일 만료와 주말의 쉼은 두 팔에 같다.

    @doc: knowledge/semantic/design/EngineEvolution.md#43-두-팔의-차례
    """
    world = World(tmp_path)
    world.round(MONDAY)
    world.model_proposes(1, MONDAY)
    assert world.night(dt.datetime(2027, 1, 9, 11, tzinfo=KST)) == []
    assert world.night(MONDAY + dt.timedelta(days=8, hours=1)) == []
    queue = ProposalQueue(world.paths)
    assert [queue.mark(agent, 1)["state"] for agent in ("model", "random")] == [MarkState.EXPIRED] * 2


def test_the_random_share_is_a_setting(tmp_path: Path) -> None:
    """`[weekly] random_runs`로 바꾼다. 켠 채로 합친 몫보다 크면 시작하지 않고, 꺼져 있으면 앞처럼 읽힌다.

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """
    file = tmp_path / "agents.toml"
    file.write_text("[weekly]\nrandom_runs = 5\n[enable]\nmodel_agent = true\n")
    assert (load_settings(file).weekly_random_runs, load_settings(file).model_share) == (5, 20)
    assert (AgentSettings().weekly_random_runs, AgentSettings().model_share) == (12, 13)
    file.write_text("[weekly]\nmodel_runs = 10\n")
    assert load_settings(file).weekly_model_runs == 10
    file.write_text("[weekly]\nmodel_runs = 10\n[enable]\nmodel_agent = true\n")
    with pytest.raises(AgentRefused):
        load_settings(file)


def test_without_proc_nothing_is_started_or_marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """`/proc`가 없으면 자식을 띄우기 앞에 `/proc`가 든 오류로 멈춘다. 명령줄은 제안을 집지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/EngineAgents.md#165-제안-실행기
    """
    import os

    real = os.listdir

    def listdir(path=".", *args):
        if str(path) == "/proc":
            raise FileNotFoundError(2, "No such file or directory", "/proc")
        return real(path, *args)

    world = World(tmp_path)
    world.model_proposes(1, MONDAY)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr("roboframework.agents.execute.subprocess.Popen", lambda *args, **values: pytest.fail("started"))
    with pytest.raises(RuntimeError, match="/proc"):
        run_child(["x"], {}, (), MONDAY)
    assert main([], environ={"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root)}) == 2
    assert "/proc" in capsys.readouterr().err
    assert ProposalQueue(world.paths).mark("model", 1) is None and week_of(MONDAY) == "2027-W01"


class _Client(LLMClient):
    """보기의 1위 바탕에서 학습 속도만 바꾼 제안 여덟을 늘 내는 가짜 유료 LLM."""

    model = "fake"
    tier = LLMTier.PAID

    def __init__(self, world: World) -> None:
        self.world = world
        self.count = 0

    def _complete(self, messages, max_output_tokens, options):
        base = json.loads((self.world.paths.views_dir / "model.json").read_text())["bases"][0]["experiment_id"]
        items = []
        for _ in range(8):
            self.count += 1
            items.append({"kind": "near", "base": base, "hypothesis": "", "changes": [
                {"op": "set_param", "name": "learning_rate", "value": round(0.06 + self.count / 10000, 4)}]})
        return Completion(text=json.dumps({"proposals": items, "notes": ""}), usage=Usage(input_tokens=1, output_tokens=1),
                          model=self.model, cost_krw=Decimal(1), total_cost_krw=Decimal(1))


class _NoSpend:
    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


def _both(world: World, client: _Client, moment: dt.datetime) -> tuple[int, int]:
    """모델 에이전트까지 실제로 부르는 회차. 두 팔이 낸 수."""
    def spawn(argv, env) -> int:
        model_once(client, _NoSpend(), world.paths, world.settings, view_sha256=argv[-1], now=lambda: moment)
        return 0

    before = len(list(world.paths.proposals_dir("model").glob("??????.json")))
    result = model_round(world.paths, world.settings, journal_dir=world.journal, confirmation_dir=world.ledger, now=moment,
                         child_env={}, spawn=spawn)
    return len(list(world.paths.proposals_dir("model").glob("??????.json"))) - before, result["random"]["proposed"]


def _mark_all(world: World, state: MarkState, reason: str | None, moment: dt.datetime) -> None:
    queue = ProposalQueue(world.paths)
    for item in queue.pending(moment):
        if item.mark is None:
            queue.write_mark(item.agent, item.number, state, at=moment, reason=reason, kind="experiment",
                             week=week_of(moment))


@pytest.mark.parametrize("count", [3, 10])
def test_cut_experiments_do_not_stop_the_two_arms(tmp_path: Path, count: int) -> None:
    """끊겨 사람에게 남은 것이 셋이든 열이든 다음 날 두 팔이 하루 몫을 다 낸다. 앞날로 튄 표시도 그렇다. 그 주의 몫과 이미
    낸 실험에는 그대로 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    world = World(tmp_path)
    client, moment = _Client(world), MONDAY
    left = 0
    while left < count:
        assert _both(world, client, moment)[1] > 0, moment
        _mark_all(world, MarkState.STARTED, "left_for_person: attempt 1 unfinished", moment)
        left = len(list(world.paths.proposals_dir("random").glob("??????.json")))
        moment += dt.timedelta(days=1)
    moment += dt.timedelta(days=7 - moment.weekday())  # 새 주
    assert _both(world, client, moment) == (3, 3)
    assert ProposalQueue(world.paths).week_usage(MONDAY).random_runs == min(left, 12)
    files = [json.loads(file.read_text())["file"] for arm in ("model", "random")
             for file in world.paths.proposals_dir(arm).glob("??????.json")]
    assert len({experiment_id_of(file) for file in files}) == len(files)
    _mark_all(world, MarkState.STARTED, None, moment + dt.timedelta(days=40))  # 시계가 앞으로 튀었다
    assert _both(world, client, moment + dt.timedelta(days=1)) == (3, 3)


def test_a_person_sees_and_closes_what_was_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    """주간 요약이 남은 수를 알리고, 명령이 까닭을 보이고 닫는다. 닫아도 그 주의 셈과 성적표의 줄은 같다. 다른 제안은 닫지
    않고, 실행기가 도는 동안에는 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#155-명령줄
    """
    from roboframework.agents.files import file_lock

    world = World(tmp_path)
    queue = ProposalQueue(world.paths)
    now = dt.datetime.now(dt.UTC)
    world.model_proposes(4, now)
    queue.write_mark("model", 1, MarkState.STARTED, at=now, kind="experiment",
                     reason="left_for_person: killed:memory attempt 99")
    queue.write_mark("model", 2, MarkState.DONE, at=now + dt.timedelta(days=40), kind="experiment",
                     result={"attempt": 1})
    (world.paths.proposals_dir("model") / "000003.mark.json").write_text("{")
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root)}
    used = queue.week_usage(now).model_runs
    fill_scores(world.paths, world.journal)
    kept = read_scores(world.paths)
    assert "사람을 기다리는 제안(끊겼거나 표시가 깨짐): model 3개" in summary_text(weekly_summary(world.paths, now=now))
    assert agents_main(["proposals", "left"], environ=env) == 0
    assert [(row["number"], row["why"]) for row in json.loads(capsys.readouterr().out)] == [
        (1, "left"), (2, "broken_mark"), (3, "broken_mark")]
    assert agents_main(["proposals", "close", "model", "4"], environ=env) == 3
    with file_lock(world.paths.lock_file("execute")):
        assert agents_main(["proposals", "close", "model", "1"], environ=env) == 2
    for number in ("1", "2", "3"):
        assert agents_main(["proposals", "close", "model", number], environ=env) == 0
    capsys.readouterr()
    assert agents_main(["proposals", "left"], environ=env) == 0 and json.loads(capsys.readouterr().out) == []
    assert [queue.mark("model", number)["state"] for number in (1, 2, 3)] == ["failed", "done", "failed"]
    assert queue.mark("model", 2)["result"] == {"attempt": 1} and queue.week_usage(now).model_runs == used == 3
    assert "사람을 기다리는" not in summary_text(weekly_summary(world.paths, now=now))
    (world.paths.runs_dir("execute") / "scores.jsonl").unlink()  # 닫은 뒤에 굳혀도 같은 줄이다
    fill_scores(world.paths, world.journal)
    line = read_scores(world.paths)[0]
    assert (line["number"], line["status"], line["cut"], line["attempt"]) == (1, "failed", True, 99) and line == kept[0]


def test_left_screenings_do_not_stop_the_conversion(tmp_path: Path) -> None:
    """사람에게 남은 검사 제안은 변환의 밀림에도 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    from roboframework.agents.convert import screening_file

    world = World(tmp_path)
    queue = ProposalQueue(world.paths)
    for _ in range(3):
        queue.submit("convert", Proposal(kind=ProposalKind.SCREENING, file=screening_file("rank(volume)", 20), reason="r",
                                         proposed_by="agent.convert", submitted_at=MONDAY))
    queue.write_mark("convert", 1, MarkState.STARTED, at=MONDAY, reason="left_for_person: attempt 1 unfinished")
    queue.write_mark("convert", 2, MarkState.STARTED, at=MONDAY)
    assert waiting_tools(world.paths, MONDAY) == 2


def test_half_a_year_with_cuts_failures_and_refusals_never_stops(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """반년 동안 주마다 다른 요일에 한 번씩 회차와 계산 창을 돌린다(기록이 느는 만큼 느려져 날마다 돌리지 않는다. 하루 몫이 둘이라 둘만 영영 남아도 멈춘다). 실험의 일부가 끊기고, 실패하고, 기록 없이 죽고, 거절되고, 시계가
    튀어도 마지막 달까지 주마다 두 팔이 제안을 내고 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#135-제안과-처리-표시
    """
    world = World(tmp_path)
    world.settings = AgentSettings(model_agent=True, weekly_model_runs=12, weekly_random_runs=6)
    client, queue, luck = _Client(world), ProposalQueue(world.paths), random.Random(3)
    seen: Counter[str] = Counter()

    def child(argv, env, fds, deadline) -> ChildResult:
        if argv[3] != "run":
            return ChildResult(0, output='{"correlation_pairs_written": 0}')
        chance = luck.random()
        if chance < 0.12:
            seen["no record"] += 1
            return ChildResult(2)
        document, reason = json.loads(Path(argv[4]).read_text()), argv[argv.index("--reason") + 1]
        world.attempt(document, min(2.0, luck.gauss(0, 1)), reason)
        folder = sorted(world.journal.glob("[0-9]*"))[-1]
        if chance < 0.4:
            seen["cut"] += 1
            (folder / "result.json").unlink()
            return ChildResult(-9, killed="memory")
        if chance < 0.6:
            seen["failed"] += 1
            (folder / "result.json").write_text(json.dumps({"status": "failed"}))
            return ChildResult(1)
        return ChildResult(0)

    weeks: dict[int, Counter[str]] = {}
    for day in range(26 * 7):
        moment = MONDAY + dt.timedelta(days=day)
        if moment.weekday() != day // 7 % 5:
            continue
        numbers = _both(world, client, moment)
        weeks.setdefault(day // 7, Counter()).update({"model": numbers[0], "random": numbers[1]})
        if day // 7 % 5 == 1:  # 가끔 표시가 앞날로 튀고, 제안 하나가 거절된다
            for item in queue.pending(moment):
                if item.mark is None:
                    state = MarkState.STARTED if seen["jumped"] % 2 else MarkState.REFUSED
                    queue.write_mark(item.agent, item.number, state, kind="experiment",
                                     at=moment + (dt.timedelta(days=9) if seen["jumped"] % 2 else dt.timedelta()))
                    seen["jumped"] += 1
        start = moment + dt.timedelta(hours=1)
        report = execute_once(world.paths, world.settings, world.places, executor_env={}, holidays={}, runner=child,
                              now=lambda start=start: start)
        assert report.scores == "ok"
    assert min(seen[name] for name in ("no record", "cut", "failed", "jumped")) >= 4, seen
    # 앞날로 튄 표시가 제때가 되어 다시 도는 주 말고는 두 팔이 낸다. 두 주를 이어 쉬는 일은 없다.
    assert len(weeks) == 26 and all(weeks[week][arm] + weeks[week + 1][arm] > 0 for week in range(25)
                                    for arm in ("model", "random")), weeks
    late = [weeks[week] for week in range(16, 26)]
    assert min(sum(found[arm] for found in late) for arm in ("model", "random")) >= 13, weeks
    assert weekly_summary(world.paths, now=moment + dt.timedelta(days=5))["left"]["model"] >= 5


def test_the_view_does_not_grow_with_the_square_of_the_features(view: dict) -> None:
    """보기에는 거리의 셈이 쓰는 짝만 든다: 한쪽이 바탕의 통계량이고 상관이 문턱 이상인 것. 뺀 짝 때문에 거리가 달라지지
    않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1710-모델-에이전트의-코드
    """
    from roboframework.agents.model import correlation_lookup, structure_distance
    from roboframework.agents.model_view import _used_pairs

    features = [{"name": "momentum", "params": {"days": days, "skip_days": 0}} for days in range(20, 60)]
    draw = random.Random(1)
    pairs = [{"first": one, "second": two, "rank_correlation": draw.uniform(-1, 1)}
             for place, one in enumerate(features) for two in features[:place]]
    used = _used_pairs(pairs, view["bases"])
    assert 0 < len(used) < 39  # 바탕에 든 통계량은 하나(20일)뿐이다. 모두는 780짝
    for feature in features:
        other = {**BASES[0], "features": [feature]}
        assert structure_distance(BASES[0], other, correlation_lookup(used)) == structure_distance(
            BASES[0], other, correlation_lookup(pairs))


@pytest.mark.parametrize(("result", "counted"), [("failed", 1), ("cut", 1), ("gate1", 1), ("exit", 0)])
def test_a_run_that_fails_halfway_uses_the_week(tmp_path: Path, result: str, counted: int) -> None:
    """돌다 실패했거나, 끊겼거나, 1단계의 값을 채우지 못해 닫힌 실험은 그 주의 몫을 쓴다. 시도 기록 없이 끝나 시작하지 못한
    것은 세 번 부르고 닫으며 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1711-실행기의-몫과-휴장일의-일코드
    """
    world = World(tmp_path)
    world.model_proposes(1, MONDAY)
    calls = []

    def child(argv, env, fds, deadline) -> ChildResult:
        calls.append(argv[3])
        if argv[3] != "run" or result == "exit":
            return ChildResult(2)
        world.attempt(json.loads(Path(argv[4]).read_text()), 0.1, "" if result == "gate1" else
                      argv[argv.index("--reason") + 1])
        folder = sorted(world.journal.glob("[0-9]*"))[-1]
        if result == "gate1":  # 지문이 없는 옛 성공과 같은 실험이고 그 값이 비어 있다
            (folder / "gate1_common.json").unlink()
            record = json.loads((folder / "proposal.json").read_text())
            record.update(settings_id="s", quarter="2027Q1")
            (folder / "proposal.json").write_text(json.dumps(record))
            return ChildResult(0, output=json.dumps({key: record[key] for key in (
                "experiment_id", "settings_id", "quarter")} | {"status": "succeeded"}))
        if result == "cut":
            (folder / "result.json").unlink()
            return ChildResult(-9, killed="memory")
        (folder / "result.json").write_text(json.dumps({"status": "failed"}))
        return ChildResult(1)

    for day in range(4):
        moment = MONDAY + dt.timedelta(days=day, hours=1)
        execute_once(world.paths, world.settings, world.places, executor_env={}, holidays={}, runner=child,
                     now=lambda moment=moment: moment)
    queue = ProposalQueue(world.paths)
    mark = queue.mark("model", 1)
    assert mark["state"] == ("started" if result == "cut" else "failed"), mark
    assert queue.week_usage(MONDAY).model_runs == queue.week_usage(MONDAY).runs == counted
    assert calls.count("run") == (3 if result in ("exit", "gate1") else 1)


def test_overlapping_rounds_write_the_random_proposals_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """같은 때에 세 번 겹쳐 불려도 무작위 제안은 하루 몫 셋뿐이다. 보기가 서로 달라도 그렇다.

    @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
    """
    from roboframework.agents import random_model

    world = World(tmp_path)
    monkeypatch.setattr(world, "settings", AgentSettings(model_agent=True))
    views = [write_model_view(world.paths, world.journal, confirmation_dir=world.ledger, now=MONDAY,
                              allowed=allowed_choices()) for _ in range(3)]
    for number, item in enumerate(views):
        item["missing"] = [str(number)]  # 보내는 글이 달라 씨앗도 다르다
    together, real = threading.Barrier(3), random_model.draw_proposals

    def slow(*args, **kwargs):
        try:
            together.wait(timeout=0.5)  # 잠금이 없으면 셋이 모두 여기까지 온다
        except threading.BrokenBarrierError:
            pass
        return real(*args, **kwargs)

    monkeypatch.setattr(random_model, "draw_proposals", slow)
    results: list[dict] = []
    threads = [threading.Thread(target=lambda item=item: results.append(random_model.propose_random(
        world.paths, world.settings, item, journal_dir=world.journal, confirmation_dir=world.ledger, now=MONDAY)))
        for item in views]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted((found["proposed"], str(found["reason"])) for found in results) == [
        (0, "no_room"), (0, "no_room"), (3, "None")]
    assert len(list(world.paths.proposals_dir("random").glob("??????.json"))) == 3


@pytest.mark.parametrize("folder", ["proposals/model", "proposals/random", "runs/execute", "runs/model", "cards"])
def test_the_weekly_message_goes_without_a_folder(tmp_path: Path, folder: str) -> None:
    """제안, 실행 기록, 카드의 폴더에 권한이 없어도 주간 요약이 멈춤 버튼과 함께 가고, 읽지 못했다고 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#157-주-1회-텔레그램-요약
    """
    from roboframework.agents.weekly import weekly_round

    world = World(tmp_path)
    world.round(MONDAY)
    world.night(MONDAY + dt.timedelta(hours=1))
    closed = world.paths.root / folder
    closed.mkdir(parents=True, exist_ok=True)
    closed.chmod(0)
    try:
        if os.access(closed, os.X_OK):
            pytest.skip("root ignores folder permissions")
        sent: list = []
        weekly_round(world.paths, now=MONDAY + dt.timedelta(days=7), deliver=sent.append)
    finally:
        closed.chmod(0o700)
    assert len(sent) == 1 and sent[0]["buttons"] and "읽지 못" in sent[0]["text"], sent
