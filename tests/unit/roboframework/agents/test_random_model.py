"""무작위 제안기와 두 팔의 차례(평가·진화 순환의 단계 3). 가짜 시도 기록과 가짜 실험 명령만 쓴다.

@doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
"""

import datetime as dt
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.errors import AgentRefused
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once, main, next_arm, run_child
from roboframework.agents.model import (
    PROMPT_SHA256,
    PROMPT_VERSION,
    SCHEMA_SHA256,
    ProposalProblem,
    RoundState,
    allowed_choices,
    experiment_id_of,
)
from roboframework.agents.model_round import SKIPPED_FILE, model_round
from roboframework.agents.model_view import reason_parts
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, week_of
from roboframework.agents.random_model import RANDOM_VERSION, _Draw, draw_item, draw_proposals, draw_value, random_seed
from roboframework.agents.scores import read_scores
from roboframework.agents.settings import load_settings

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
# 바꾸면 PROMPT_VERSION이나 RANDOM_VERSION을 올리고 줄을 더한다.
PROMPTS = {1: ("965603baab3392fe6a7299d35b23117bcf1afc941cbdf2a60cca5829ee34cc47", "4b49f187ab7840a3eb1bb92fbeb2a6bcaf92b501533919510869dedcf7bc2f34")}
DRAWS = {1: "23af0897719e53fc1c00a0ace195349f46c28ad4d1729af793e09bea1d7b50d1"}


def test_a_changed_prompt_or_draw_needs_a_new_version() -> None:
    """프롬프트나 답의 꼴, 무작위로 뽑는 법이 바뀌었는데 판 번호가 그대로면 떨어진다.

    @doc: knowledge/semantic/design/EngineEvolution.md#21-성적표
    """
    assert max(PROMPTS) == PROMPT_VERSION and PROMPTS[PROMPT_VERSION] == (PROMPT_SHA256, SCHEMA_SHA256)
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
            drawn.append(draw_item(fixed, "far" if number % 2 else "near", draw))
        except ProposalProblem as problem:
            drawn.append(problem.code)
    found = hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()
    assert max(DRAWS) == RANDOM_VERSION and DRAWS[RANDOM_VERSION] == found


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
    assert all(reason_parts(record["reason"])[0] in ("near", "far") and "[random-1 " in record["reason"]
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
    assert Counter(line["arm"] for line in read_scores(world.paths)) == {"model:1": 5, "random:1": 12}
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
