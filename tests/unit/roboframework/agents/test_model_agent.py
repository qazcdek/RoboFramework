"""모델 에이전트(17.10)와 실행기의 몫·휴장일의 일(17.11)의 시험. 가짜 LLM, 가짜 시도 기록, 가짜 실험 명령만 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#1712-시험
"""

import dataclasses
import datetime as dt
import hashlib
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.errors import AgentRefused
from roboframework.agents.execute import (
    ChildResult,
    ExecutePlaces,
    execute_once,
    proposal_tag,
    reason_for,
)
from roboframework.agents.files import write_json
from roboframework.agents.model import (
    ARCHITECTURE_NAMES,
    FEATURE_NAMES,
    PLAN_FILE,
    PROBLEM_TEXTS,
    PROPOSE_CALLER,
    ProposalProblem,
    RoundState,
    allowed_choices,
    check_answer,
    check_proposal,
    classify,
    correlation_lookup,
    experiment_id_of,
    model_once,
    own_proposals,
    read_model_view,
    structure_distance,
)
from roboframework.agents.model_round import SKIPPED_FILE, model_round
from roboframework.agents.model_view import (
    GATE1_FILE,
    MODEL_VIEW_NAME,
    ModelViewInputs,
    build_model_view,
    model_history,
    read_attempts,
    shares_left,
)
from roboframework.agents.proposals import (
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
    week_of,
)
from roboframework.agents.weekly import summary_text, weekly_summary
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, LLMError, LLMFailure, LLMLimit, Usage
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 6, 20, 30, tzinfo=KST)  # 수요일, 계산 창 앞
RETURNS = [0.01 * ((day * 7) % 5 - 2) for day in range(30)]
OTHER = [0.01 * ((day * 3) % 7 - 3) for day in range(30)]
TOOL = "1" * 64
TOOL_FORMULA = "rank(volume)"
ALLOWED = {"architectures": {"boosted_trees": {
    "depth": {"type": "int", "minimum": 1, "maximum": 6, "choices": []},
    "learning_rate": {"type": "float", "minimum": 0.005, "maximum": 0.3, "choices": []}},
    "rank_linear": {}}, "features": {"momentum": {"days": {"type": "int", "minimum": 1, "maximum": 252,
                                                           "choices": []},
                                                  "skip_days": {"type": "int", "minimum": 0, "maximum": 60,
                                                                "choices": []}}},
    "horizons": [5, 20], "training_days": {"min": 252, "max": 1260}, "max_features": 16}


class PaidLLM(LLMClient):
    """정해 둔 답을 차례로 돌려주는 가짜 유료 LLM. 받은 메시지와 부른 이름을 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """

    model = "fake-paid"

    def __init__(self, answers: Sequence[Mapping[str, object] | str], tier: LLMTier = LLMTier.PAID) -> None:
        self.answers = list(answers)
        self.sent: list[list[str]] = []
        self._tier = tier

    @property
    def tier(self) -> LLMTier:
        return self._tier

    def _complete(self, messages, max_output_tokens, options):
        self.sent.append([message.content for message in messages])
        answer = self.answers.pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return Completion(text=text, usage=Usage(input_tokens=10, output_tokens=5), model=self.model,
                          cost_krw=Decimal(20), total_cost_krw=Decimal(20))


class ZeroSpend:
    """쓴 원화가 늘 0인 비용 기록.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


def _doc(*, depth: int = 3, rate: float = 0.05, training: int = 504, horizon: int = 20,
         features: Sequence[Mapping] = ({"name": "momentum", "params": {"days": 20, "skip_days": 0}},),
         architecture: Mapping | None = None) -> dict:
    return {"format": "roboframework.experiment", "format_version": 1,
            "periods": {"training_days": training, "validation_days": 126},
            "universe": {"name": "top_trading_value", "params": {"days": 5, "size": 20}},
            "features": [dict(item) for item in features],
            "target": {"name": "forward_return", "params": {"horizon_days": horizon}},
            "architecture": dict(architecture or {"name": "boosted_trees", "params": {
                "depth": depth, "feature_share": 0.8, "l2": 1.0, "learning_rate": rate, "max_trees": 100,
                "min_rows_per_leaf": 50, "row_share": 0.8}}),
            "seed": 0}


def _attempt(journal: Path, number: int, document: dict, *, m: float | None = 1.0, returns=RETURNS,
             status: str = "succeeded") -> str:
    experiment_id = experiment_id_of(document)
    folder = journal / f"{number:06d}"
    folder.mkdir(parents=True)
    (folder / "proposal.json").write_text(json.dumps({"experiment_id": experiment_id, "experiment": document,
                                                      "proposed_by": "agent.model"}))
    (folder / "result.json").write_text(json.dumps({"status": status, "result": {
        "comparison": {"start": "2025-01-02"}, "folds": [{"validation_start": "2021-03-02"}] * 6}}))
    if m is not None:
        (folder / GATE1_FILE).write_text(json.dumps({
            "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
            "last_day": "2026-12-24", "day_count": 504, "sharpe": 0.5, "t_ic": 1.0, "t_money": 1.0, "m": m,
            "annual_cost": 0.01, "excess_returns": list(returns)}))
    return experiment_id


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더(모델 에이전트를 켠 설정).

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    result.settings_file.write_text("[enable]\nmodel_agent = true\n")
    return result


def _ledger(paths: AgentPaths) -> Path:
    folder = paths.root.parent / "empty-ledger"
    folder.mkdir(exist_ok=True)
    return folder


def _settings(**values) -> AgentSettings:
    # 모델 에이전트만 본다. 무작위 제안기는 test_random_model에서 켠다.
    return AgentSettings(model_agent=True, weekly_random_runs=0, **values)


def _tool(paths: AgentPaths) -> None:
    from roboframework.agents.convert import screening_file

    write_json(paths.tools_dir / TOOL / "tool.json", {
        "kind": "formula", "part": {"name": "formula", "params": {"text": TOOL_FORMULA}}, "horizon_days": 20})
    queue = ProposalQueue(paths)
    number = queue.submit("convert", Proposal(kind=ProposalKind.SCREENING, file=screening_file(TOOL_FORMULA, 20),
                                              reason="r", proposed_by="agent.convert", submitted_at=NIGHT,
                                              tool_ids=(TOOL,)))
    queue.write_mark("convert", number, MarkState.DONE, at=NIGHT, result={"promising": True})


def _round(paths: AgentPaths, journal: Path, *, now: dt.datetime = NIGHT, confirmation: Path | None = None) -> str:
    calls: list = []
    result = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=confirmation or _ledger(paths), now=now,
                         child_env={"PATH": "/usr/bin"}, spawn=lambda argv, env: calls.append((argv, env)) or 0,
                         allowed=ALLOWED)
    assert "view_sha256" in result, result
    return result["view_sha256"]


def _change(op: str, **fields) -> dict:
    return {"op": op, **fields}


def _proposal(base: str, changes: list, kind: str = "near") -> dict:
    return {"kind": kind, "base": base, "changes": changes, "hypothesis": "가설"}


def test_checks_reject_bad_values_2020_same_id_and_fix_the_kind(paths: AgentPaths, tmp_path: Path) -> None:
    """범위 밖 값, 2020년에 검증이 시작할 수 있는 실험, 이미 돈 실험과 같은 ID를 버리고, 틀린 `kind`는 코드의 거리로
    고쳐 적는다. 버린 것이 있으면 고정한 글로 한 번만 다시 묻고(답의 원문은 넣지 않음), 계획에 까닭을 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    top = _attempt(journal, 1, _doc(), m=2.0)
    short = _attempt(journal, 2, _doc(training=200, depth=2), m=1.5)
    _attempt(journal, 3, _doc(rate=0.1), m=1.0)
    _tool(paths)
    sha = _round(paths, journal)
    first = {"proposals": [
        _proposal("f" * 64, [_change("set_param", name="depth", value=4)]),
        _proposal(top, [_change("set_param", name="depth", value=99)]),
        _proposal(short, [_change("set_param", name="depth", value=4)]),
        _proposal(top, [_change("set_param", name="learning_rate", value=0.1)]),
        _proposal(top, [_change("set_param", name="depth", value=4)], kind="far"),
    ], "notes": "SECRET-RAW-NOTE"}
    second = {"proposals": [_proposal(top, [_change("add_feature", feature={
        "name": "formula", "params": {"text": TOOL_FORMULA}})])], "notes": "배운 점"}
    client = PaidLLM([first, second])
    run = model_once(client, ZeroSpend(), paths, _settings(), view_sha256=sha, now=lambda: NIGHT)
    assert str(run.reason) == "idle" and len(client.sent) == 2
    repair = client.sent[1][-1]
    for code in ("unknown_base", "out_of_range", "before_open", "same_experiment"):
        assert PROBLEM_TEXTS[code] in repair
    assert "SECRET-RAW-NOTE" not in repair and "99" not in repair
    plan = [json.loads(line) for line in (paths.runs_dir("model") / "000001" / PLAN_FILE).read_text().splitlines()]
    proposals = [line for line in plan if line["type"] == "proposal"]
    assert [(line["kind"], line["llm_kind"], line["distance_own"]) for line in proposals] == [
        ("near", "far", 1), ("near", "near", 1)]
    assert proposals[1]["tool_ids"] == [TOOL] and plan[-1]["discarded"] == []
    by_number = {number: proposal for number, proposal, _ in own_proposals(paths)}
    stored = [by_number[line["number"]] for line in proposals]
    assert all(item.proposed_by == "agent.model" and item.parent == top for item in stored)
    assert stored[1].tool_ids == (TOOL,)
    calls = [json.loads(line) for line in (paths.runs_dir("model") / "000001" / "calls.jsonl").read_text()
             .splitlines()]
    assert {line["caller"] for line in calls} == {PROPOSE_CALLER}


def test_distance_counts_correlated_features_as_zero_and_caps_params(tmp_path: Path) -> None:
    """바탕의 통계량과 순위 상관 0.7 이상인 통계량을 넣고 빼면 0, 설정값과 학습 길이는 합쳐 2까지, 구조는 3을 더하고
    예측 기간은 3. 자기 바탕에서 2 이하는 가까이, 상위 다섯 모두에서 4 이상은 멀리, 그 밖은 가까이로 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    momentum = {"name": "momentum", "params": {"days": 20, "skip_days": 0}}
    longer = {"name": "momentum", "params": {"days": 60, "skip_days": 0}}
    similar = correlation_lookup([{"first": momentum, "second": longer, "rank_correlation": 0.8}])
    none = correlation_lookup([])
    base = _doc()
    swapped = _doc(features=[longer])
    assert structure_distance(base, swapped, similar) == 0
    assert structure_distance(base, swapped, none) == 2
    assert structure_distance(base, _doc(depth=5, rate=0.2, training=756), none) == 2
    linear = _doc(architecture={"name": "rank_linear", "params": {}})
    assert structure_distance(base, linear, none) == 3
    assert structure_distance(base, _doc(architecture={"name": "rank_linear", "params": {}}, training=756),
                              none) == 4
    assert structure_distance(base, _doc(horizon=5), none) == 3
    assert classify(_doc(depth=4), base, [base], none)[:2] == ("near", "near")
    assert classify(_doc(horizon=5), base, [base], none)[:2] == ("near", "between")
    assert classify(_doc(horizon=5, architecture={"name": "rank_linear", "params": {}}), base, [base, _doc(depth=6)],
                    none)[:2] == ("far", "far")


def test_far_share_quota_and_refill_after_high_correlation(paths: AgentPaths, tmp_path: Path) -> None:
    """한 주 25개면 멀리 8개로 정해져 나뉘고, 멀리 몫이 없으면 멀리를 버린다. 돌린 멀리가 바탕과 상관 0.9 이상이면
    멀리 몫에서 빼고 다음 주에 그만큼 채우며, 상관이 0.7 미만이면 새것으로 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    base = _attempt(journal, 1, _doc(), m=2.0)
    far_doc = _doc(horizon=5, architecture={"name": "rank_linear", "params": {}})
    _attempt(journal, 2, far_doc, m=1.0, returns=[value * 1.01 for value in RETURNS])  # 바탕과 같은 쪽
    _attempt(journal, 3, _doc(depth=6, horizon=5, architecture={"name": "rank_linear", "params": {}},
                              features=[{"name": "momentum", "params": {"days": 5, "skip_days": 0}}]),
             m=0.9, returns=OTHER)
    last_week = NIGHT - dt.timedelta(days=7)
    queue = ProposalQueue(paths)
    run = paths.runs_dir("model") / "000001"
    run.mkdir(parents=True)
    lines = []
    for attempt, kind in ((2, "far"), (3, "far")):
        number = queue.submit("model", Proposal(kind=ProposalKind.EXPERIMENT, file=far_doc, reason="far far",
                                                proposed_by="agent.model", submitted_at=last_week, parent=base))
        queue.write_mark("model", number, MarkState.DONE, at=last_week, kind="experiment", week=week_of(last_week),
                         result={"attempt": attempt})
        lines.append({"type": "proposal", "number": number, "kind": kind, "base": base, "changes": [],
                      "view_sha256": "s", "low_base": False, "uses_tool": False})
    (run / PLAN_FILE).write_text("".join(json.dumps(line) + "\n" for line in lines))
    history, used = model_history(paths, read_attempts(journal), frozenset(), NIGHT)
    assert history[0]["result"]["far_removed"] is True and history[0]["result"]["new"] is False
    assert history[1]["result"]["far_removed"] is False and history[1]["result"]["new"] is True
    assert used["far_refill"] == 1 and used["used_far"] == 0
    plain = build_model_view(ModelViewInputs(attempts=read_attempts(journal)), created_at=NIGHT)
    assert plain["state"]["remaining"]["far"] == 8 and plain["state"]["remaining"]["near"] == 17
    refilled = build_model_view(ModelViewInputs(attempts=read_attempts(journal), far_refill=1), created_at=NIGHT)
    assert refilled["state"]["remaining"]["far"] == 9 and refilled["state"]["remaining"]["near"] == 16
    view = {**refilled, "allowed": ALLOWED, "bases": [item for item in refilled["bases"]
                                                      if item["experiment_id"] == base]}
    far = _proposal(base, [_change("set_horizon", days=5), _change("set_architecture", name="rank_linear", params={}),
                           _change("set_training_days", days=756)])
    state = RoundState(remaining={"near": 3, "far": 0, "near_low": 0, "far_tool": 0})
    with pytest.raises(ProposalProblem) as caught:
        check_proposal(far, view, state)
    assert caught.value.code == "quota"
    state = RoundState(remaining={"near": 3, "far": 1, "near_low": 0, "far_tool": 0})
    assert check_proposal(far, view, state)["kind"] == "far" and state.remaining["far"] == 0


def test_confirmed_settings_leave_without_a_reason_and_results_stay(paths: AgentPaths, tmp_path: Path) -> None:
    """확인 장부에 적힌 설정은 결과와 관계없이 `bases`에서 빠지고 까닭이 어디에도 없다. 지난
    제안의 결과는 처음 잰 값으로 굳어, 뒤에 확인 장부에 적혀도 바뀌거나 사라지지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal, ledger = tmp_path / "journal", tmp_path / "ledger"
    ledger.mkdir()
    base = _attempt(journal, 1, _doc(), m=2.0)
    chosen_doc = _doc(depth=4)
    queue = ProposalQueue(paths)
    number = queue.submit("model", Proposal(kind=ProposalKind.EXPERIMENT, file=chosen_doc, reason="near near",
                                            proposed_by="agent.model", submitted_at=NIGHT, parent=base))
    chosen = _attempt(journal, 2, chosen_doc, m=2.5, returns=OTHER)
    queue.write_mark("model", number, MarkState.DONE, at=NIGHT, kind="experiment", week=week_of(NIGHT),
                     result={"attempt": 2})
    run = paths.runs_dir("model") / "000001"
    run.mkdir(parents=True)
    (run / PLAN_FILE).write_text(json.dumps({"type": "proposal", "number": number, "kind": "near", "base": base,
                                             "changes": [], "view_sha256": "s"}) + "\n")
    _round(paths, journal, confirmation=ledger)
    before = json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())
    assert before["bases"][0]["experiment_id"] == chosen
    (ledger / f"{chosen}.json").write_text("{}")
    _round(paths, journal, confirmation=ledger)
    after = json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())
    assert [item["experiment_id"] for item in after["bases"]] == [base]
    assert chosen in after["checks"]["open_ids"]  # 자기가 돌린 실험이라 숨겨져도 검사의 답은 그대로다
    assert after["history"] == before["history"] and after["history"][0]["result"]["m"] == 2.5
    text = json.dumps(after)
    for word in ("confirm", "ledger", "holdout", "deploy"):
        assert word not in text, word


def test_sent_text_has_no_confirmation_holdout_or_deploy_fields(paths: AgentPaths, tmp_path: Path) -> None:
    """LLM에게 보내는 글에는 확인·홀드아웃·배포의 칸과 `checks`(이미 돈 ID, 열린 날 수), 바탕의 실험 파일이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    document = _doc()
    document["holdout_note"] = "hidden"
    _attempt(journal, 1, _doc(), m=2.0)
    folder = journal / "000001"
    proposal = json.loads((folder / "proposal.json").read_text())
    proposal["experiment"]["deploy_tag"] = "hidden"
    (folder / "proposal.json").write_text(json.dumps(proposal))
    result = json.loads((folder / "result.json").read_text())
    result["result"]["holdout"] = {"passed": True}
    result["result"]["confirmation"] = {"passed": True}
    (folder / "result.json").write_text(json.dumps(result))
    sha = _round(paths, journal)
    client = PaidLLM([{"proposals": [], "notes": ""}])
    model_once(client, ZeroSpend(), paths, _settings(calls_per_item=1), view_sha256=sha, now=lambda: NIGHT)
    sent = "\n".join(client.sent[0])
    for word in ("holdout", "confirm", "deploy", "open_ids", "open_days", "periods", "current_models"):
        assert word not in sent, word


def test_round_writes_a_fresh_view_or_skips_and_the_agent_refuses_old_views(paths: AgentPaths,
                                                                            tmp_path: Path) -> None:
    """회차는 부르기 바로 앞에 보기를 새로 쓰고 그 지문을 넘기며, 모델 에이전트에게는 넘겨받은 허락 목록의 환경만
    준다. 보기를 쓰지 못하면 옛 보기를 지우고 부르지 않으며 까닭을 남긴다. 꺼짐과 주말도 건너뛴다. 에이전트는
    지문이 다른 보기로 돌지 않고, 유료가 아닌 클라이언트와 꺼진 설정을 거절한다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    _attempt(journal, 1, _doc(), m=2.0)
    calls: list = []
    spawn = lambda argv, env: calls.append((list(argv), dict(env))) or 0
    result = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths), now=NIGHT,
                         child_env={"PATH": "/usr/bin"}, spawn=spawn, allowed=ALLOWED)
    argv, env = calls[0]
    assert argv[-2:] == ["--view-sha256", result["view_sha256"]] and env == {"PATH": "/usr/bin"}
    broken = tmp_path / "not-a-folder"
    broken.write_text("x")
    skipped = model_round(paths, _settings(), journal_dir=broken, confirmation_dir=_ledger(paths), now=NIGHT,
                          child_env={}, spawn=spawn, allowed=ALLOWED)
    assert skipped["skipped"].startswith("view_failed") and len(calls) == 1
    assert not (paths.views_dir / f"{MODEL_VIEW_NAME}.json").exists()
    off = model_round(paths, AgentSettings(), journal_dir=journal, confirmation_dir=_ledger(paths), now=NIGHT, child_env={},
                      spawn=spawn, allowed=ALLOWED)
    saturday = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths),
                           now=dt.datetime(2027, 1, 9, 9, 30, tzinfo=KST), child_env={}, spawn=spawn, allowed=ALLOWED)
    assert off == {"skipped": "off"} and saturday == {"skipped": "weekend"} and len(calls) == 1
    reasons = [json.loads(line)["reason"] for line in
               (paths.runs_dir("model") / SKIPPED_FILE).read_text().splitlines()]
    assert reasons[2:] == ["off", "weekend"] and reasons[1].startswith("view_failed")
    assert reasons[0] == result["problem"] == "no_answer: not_started"  # 가짜 자식이 실행 기록을 남기지 않았다.
    sha = _round(paths, journal)
    with pytest.raises(AgentRefused):
        read_model_view(paths, "0" * 64)
    with pytest.raises(AgentRefused):
        model_once(PaidLLM([], tier=LLMTier.FREE), ZeroSpend(), paths, _settings(), view_sha256=sha)
    with pytest.raises(AgentRefused):
        model_once(PaidLLM([]), ZeroSpend(), paths, AgentSettings(), view_sha256=sha)


class FakeRun:
    """`python -m roboframework.experiments run`을 흉내 내는 가짜 자식. 이유의 지문으로 기록 폴더에 시도를 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """

    def __init__(self, places: ExecutePlaces) -> None:
        self.places = places
        self.calls: list[dict] = []

    def __call__(self, argv, env, fds, deadline) -> ChildResult:
        argv = list(argv)
        if argv[3] == "gate1-common":  # 통계량 상관을 채움(시도로 세지 않음)
            return ChildResult(0, output='{"correlation_pairs_written": 0}')
        file = json.loads(Path(argv[4]).read_text())
        self.calls.append(file)
        reason = argv[argv.index("--reason") + 1]
        _journal_entry(self.places.journal_dir, reason)
        return ChildResult(0)


def _journal_entry(folder: Path, reason: str) -> int:
    number = len(list(folder.iterdir())) + 1
    entry = folder / f"{number:06d}"
    entry.mkdir(parents=True)
    (entry / "proposal.json").write_text(json.dumps({"reason": reason, "quarter": "2027Q1",
                                                     "experiment_id": f"{number:064x}"}))
    (entry / "result.json").write_text(json.dumps({"status": "succeeded", "result": {
        "comparison": {"adjusted_sharpe": 0.3}}}))
    return number


@pytest.fixture
def places(tmp_path: Path) -> ExecutePlaces:
    """시험의 시세·기록·검사 기록·연구 설정의 자리와 숙제의 잠금 파일.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    for name in ("data", "research/journal", "research/screenings", "research/homework"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "research/homework/compute.lock").write_text("")
    (tmp_path / "settings.json").write_text("{}")
    return ExecutePlaces(tmp_path / "data", tmp_path / "research/journal", tmp_path / "research/screenings",
                         tmp_path / "settings.json")


def _experiment_proposal(queue: ProposalQueue, agent: str, document: dict, at: dt.datetime) -> int:
    return queue.submit(agent, Proposal(kind=ProposalKind.EXPERIMENT, file=document, reason=f"{agent} 실험",
                                        proposed_by=f"agent.{agent}", submitted_at=at))


def _execute(paths, places, runner, moment, settings=None):
    return execute_once(paths, settings or _settings(), places, executor_env={"PATH": "/usr/bin"},
                        now=lambda: moment, holidays={2027: frozenset({dt.date(2027, 2, 8)})}, runner=runner)


def test_crash_and_restart_never_runs_or_counts_an_attempt_twice(paths: AgentPaths, places: ExecutePlaces,
                                                                 tmp_path: Path) -> None:
    """모델 에이전트가 제안을 쓰고 끝을 적기 전에 죽으면 다음 실행은 같은 보기로 LLM을 다시 부르지 않고 제안을 다시
    쓰지 않는다. 실행기가 자식이 시도를 적은 뒤 죽으면 다음 실행은 자식을 다시 부르지 않고 그 결과로 닫으며, 한 주의
    셈은 하나다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    top = _attempt(journal, 1, _doc(), m=2.0)
    sha = _round(paths, journal)
    answer = {"proposals": [_proposal(top, [_change("set_param", name="depth", value=4)])], "notes": ""}
    model_once(PaidLLM([answer]), ZeroSpend(), paths, _settings(), view_sha256=sha, now=lambda: NIGHT)
    (paths.runs_dir("model") / "000001" / "items.jsonl").unlink()  # 끝을 적기 전에 죽음
    again = PaidLLM([])
    model_once(again, ZeroSpend(), paths, _settings(), view_sha256=sha, now=lambda: NIGHT)
    assert again.sent == [] and len(list(paths.proposals_dir("model").glob("[0-9]*.json"))) == 1
    queue = ProposalQueue(paths)
    proposal = own_proposals(paths)[0][1]
    moment = dt.datetime(2027, 1, 6, 21, 30, tzinfo=KST)
    queue.write_mark("model", 1, MarkState.STARTED, at=moment, kind="experiment", new_keys=0, sources={},
                     attempts=0, week=week_of(moment))
    _journal_entry(places.journal_dir, reason_for(proposal))  # 자식이 적고 실행기가 죽음
    fake = FakeRun(places)
    _execute(paths, places, fake, moment)
    assert fake.calls == [] and queue.mark("model", 1)["state"] == "done"
    _execute(paths, places, fake, moment)
    usage = queue.week_usage(moment)
    assert fake.calls == [] and usage.runs == 1 and usage.model_runs == 1
    assert proposal_tag(proposal) in reason_for(proposal)


def test_executor_order_open_day_check_expiry_and_model_cap(paths: AgentPaths, places: ExecutePlaces) -> None:
    """실행기는 변환의 실험을 모델의 것보다 먼저 돌리고, 첫 검증일이 2021-01-04 앞일 수 있는 실험은 돌리지 않으며
    (`before_open`), 표시 없이 7일 지난 모델 제안을 닫고, 한 주 `weekly_model_runs`를 `run` 35와 함께 지킨다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    queue = ProposalQueue(paths)
    moment = dt.datetime(2027, 1, 6, 21, 30, tzinfo=KST)
    old = _experiment_proposal(queue, "model", _doc(depth=1), moment - dt.timedelta(days=8))
    model_a = _experiment_proposal(queue, "model", _doc(depth=2), moment)
    model_b = _experiment_proposal(queue, "model", _doc(depth=3), moment)
    early = _experiment_proposal(queue, "model", _doc(training=200), moment)
    convert = _experiment_proposal(queue, "convert", _doc(depth=5), moment)
    fake = FakeRun(places)
    report = _execute(paths, places, fake, moment, settings=_settings(weekly_model_runs=1))
    states = {(item.agent, item.number): (str(item.state), item.reason) for item in report.outcomes}
    assert states[("model", old)] == ("expired", "backlog")
    assert states[("model", early)] == ("refused", "before_open")
    assert [call["architecture"]["params"]["depth"] for call in fake.calls] == [5, 2]
    assert states[("model", model_b)] == ("skipped", "model_weekly_cap")
    assert queue.mark("model", model_a)["state"] == "done" and queue.mark("model", model_b) is None
    assert queue.mark("convert", convert)["state"] == "done"


def test_weekend_skips_model_runs_and_holiday_jobs_are_not_attempts(paths: AgentPaths, places: ExecutePlaces,
                                                                    tmp_path: Path) -> None:
    """주말 창에서는 모델의 실험을 돌리지 않고(표시 없음), 돌릴 제안이 없으면 `bases` 앞 다섯에 다시 재는 명령을 한 번씩
    부른다. 같은 날은 실패한 것도 다시 하지 않고, 값이 바뀌지 않는 둘은 끝냈으면 다음 날에도 하지 않는다. 처리 표시를 쓰지
    않아 시도와 한 주 상한에 들지 않는다. 꺼져 있으면 부르지 않는다. 주간 요약에 수가 나온다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    _attempt(journal, 1, _doc(), m=2.0)
    _round(paths, journal)
    queue = ProposalQueue(paths)
    saturday = dt.datetime(2027, 1, 9, 11, 0, tzinfo=KST)
    number = _experiment_proposal(queue, "model", _doc(depth=2), saturday)
    calls: list = []

    def child(argv, env, fds, deadline) -> ChildResult:
        assert argv[2:4] == ["roboframework.experiments", "remeasure"] and argv[5] == "1"
        assert env["ROBOFRAMEWORK_DEVICE"] == "cpu" and len(fds) == 2
        calls.append(argv[4])
        return ChildResult(2) if argv[4] == "yearly_m" else ChildResult(0, output='{"what": "x", "probability": 0.4}')

    assert _execute(paths, places, child, saturday, settings=AgentSettings()).holiday == [] and calls == []
    report = _execute(paths, places, child, saturday)
    assert queue.mark("model", number) is None and calls == ["fill_seeds", "yearly_m", "cscv"]
    assert [row["state"] for row in report.holiday] == ["done", "failed", "done"]
    assert report.holiday[1]["result"] == {"error": "exit:2"} and report.holiday[2]["result"]["probability"] == 0.4
    assert _execute(paths, places, child, saturday).holiday == [] and len(calls) == 3
    _execute(paths, places, child, saturday + dt.timedelta(days=1))
    assert calls[3:] == ["yearly_m", "cscv"]
    usage = queue.week_usage(saturday)
    assert usage.runs == 0 and usage.model_runs == 0
    text = summary_text(weekly_summary(paths, now=saturday + dt.timedelta(days=3)))
    assert "휴장일에 다시 잰 것: 3개, 재지 못한 것 2개" in text


def test_remeasuring_gives_way_and_one_failure_is_only_its_own(paths: AgentPaths, places: ExecutePlaces, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """다시 재는 동안 들어온 제안은 다음 일보다 먼저 돈다. 자식을 띄우지 못한 것, `NaN`이나 끝없는 수가 든 값, 빈 값은 그 일의
    실패로만 적고, 일마다 `holiday.json`을 새로 써 도중에 죽어도 앞의 값이 남는다. 한 번에 돌릴 수를 다 쓰면 다시 재지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    for number in (1, 2):
        _attempt(journal, number, _doc(depth=number), m=2.0)
    _round(paths, journal)
    queue = ProposalQueue(paths)
    broken = queue.submit("convert", Proposal(kind=ProposalKind.EXPERIMENT, file=_doc(depth=6), reason="r",
                                              proposed_by="agent.convert", submitted_at=NIGHT))
    (paths.proposals_dir("convert") / f"{broken:06d}.mark.json").write_text("{broken")
    sunday = dt.datetime(2027, 1, 10, 11, 0, tzinfo=KST)
    calls: list = []
    outputs = iter(['{"probability": 0.4}', OSError("no memory"), '{"probability": NaN}', '{"probability": 1e999}',
                    '{"probability": "\\ud800"}'])
    file = paths.runs_dir("execute") / "000001" / "holiday.json"

    def child(argv, env, fds, deadline) -> ChildResult:
        calls.append(argv[3])
        if argv[3] != "remeasure":
            return ChildResult(2)
        if calls == ["remeasure"]:
            _experiment_proposal(queue, "convert", _doc(depth=3), sunday)
        elif len(calls) > 2:
            assert json.loads(file.read_text())["jobs"][0]["result"] == {"probability": 0.4}
        found = next(outputs, None)
        if isinstance(found, OSError):
            raise found
        if found is None:
            raise KeyboardInterrupt
        return ChildResult(0, output=found)

    with pytest.raises(KeyboardInterrupt):
        _execute(paths, places, child, sunday)
    assert calls[0] == "remeasure" and calls[1] == "run" and set(calls[calls.index("remeasure", 1):]) == {"remeasure"}
    rows = json.loads(file.read_text())["jobs"]
    assert [row["state"] for row in rows] == ["done", "failed", "failed", "failed", "failed"]
    assert [row["result"].get("error") for row in rows[1:]] == ["launch:OSError"] + ["unreadable_output"] * 3
    done = paths.runs_dir("execute") / "holiday_done.jsonl"
    assert len(done.read_text().splitlines()) == 5
    settings = dataclasses.replace(_settings(), items_per_run={**_settings().items_per_run, "execute": 1})
    _experiment_proposal(queue, "convert", _doc(depth=4), sunday)
    monkeypatch.setattr("roboframework.agents.execute.HOLIDAY_JOBS", ("other",))  # 아직 하지 않은 일
    before = len(calls)
    _execute(paths, places, child, sunday, settings=settings)
    assert calls[before:] == ["run"]
    again: list = []

    def fine(argv, env, fds, deadline) -> ChildResult:
        again.append(argv[3])
        return ChildResult(0, output='{"x": 1}')

    report = _execute(paths, places, fine, sunday)
    assert len(report.holiday) == 2 and again[-2:] == ["remeasure"] * 2
    # 깨진 표시의 알림은 제안을 돌린 바퀴마다 한 번이고, 다시 재는 일마다 늘지 않는다.
    assert sum(item.state == "broken_mark" for item in report.outcomes) == again.count("run") + 1
    # 사람에게 남긴 제안의 알림도 그렇다.
    from roboframework.agents.convert import screening_file

    queue.submit("convert", Proposal(
        kind=ProposalKind.SCREENING, file=screening_file("rank(volume)", 20), reason="r", proposed_by="agent.convert",
        submitted_at=sunday, card_ids=("c-0123456789abcdef",)))
    monkeypatch.setattr("roboframework.agents.execute.HOLIDAY_JOBS", ("third",))
    report = _execute(paths, places, fine, sunday)
    assert len(report.holiday) == 2
    assert sum(item.state == "left_for_person" for item in report.outcomes) == 1


def test_allowed_choices_come_from_the_real_parts_and_answers_are_cleaned(paths: AgentPaths, tmp_path: Path) -> None:
    """`allowed_choices()`가 실제 부품 목록에서 모든 구조와 통계량을 찾는다(회차가 `view_failed`로 건너뛰지 않음).
    바꿈의 모르는 칸은 계획에 적기 전에 버리고, 정수 설정값에 4.0 같은 소수는 받지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    allowed = allowed_choices()
    assert set(allowed["architectures"]) == set(ARCHITECTURE_NAMES)
    assert set(allowed["features"]) == set(FEATURE_NAMES) and "return_path" not in allowed["features"]
    journal = tmp_path / "journal"
    top = _attempt(journal, 1, _doc(), m=2.0)
    result = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths), now=NIGHT, child_env={},
                         spawn=lambda argv, env: 0)
    assert "view_sha256" in result
    proposals, _ = check_answer(json.dumps({"proposals": [_proposal(top, [
        {"op": "set_param", "name": "depth", "value": 4, "note": "IGNORE-ME", "feature": {"name": "x"}}])],
        "notes": ""}))
    assert proposals[0]["changes"] == [{"op": "set_param", "name": "depth", "value": 4}]
    view = json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())
    with pytest.raises(ProposalProblem) as caught:
        check_proposal(_proposal(top, [_change("set_param", name="depth", value=4.0)]), view,
                       RoundState(remaining={"near": 5, "far": 5}))
    assert caught.value.code == "out_of_range"


def test_waiting_proposals_of_this_week_use_the_share(paths: AgentPaths, tmp_path: Path) -> None:
    """이번 주에 내고 아직 돌지 않은(표시 없음) 자기 제안도 이번 주의 몫을 쓴 것으로 센다. 그래서 돈 것과 기다리는
    것을 합쳐 몫을 넘게 내지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    base = _attempt(journal, 1, _doc(), m=2.0)
    queue = ProposalQueue(paths)
    run = paths.runs_dir("model") / "000001"
    run.mkdir(parents=True)
    lines = []
    for index, (kind, ran) in enumerate((("far", True), ("far", True), ("far", True), ("far", True),
                                         ("far", False))):
        number = queue.submit("model", Proposal(kind=ProposalKind.EXPERIMENT, file=_doc(depth=index + 1),
                                                reason="far far", proposed_by="agent.model", submitted_at=NIGHT,
                                                parent=base))
        if ran:
            queue.write_mark("model", number, MarkState.DONE, at=NIGHT, kind="experiment", week=week_of(NIGHT),
                             result={"attempt": 99})
        lines.append({"type": "proposal", "number": number, "kind": kind, "base": base, "changes": [],
                      "view_sha256": "s", "at": NIGHT.isoformat(), "low_base": False, "uses_tool": index == 0})
    (run / PLAN_FILE).write_text("".join(json.dumps(line) + "\n" for line in lines))
    _, used = model_history(paths, read_attempts(journal), frozenset(), NIGHT)
    assert used["used_far"] == 5 and used["used_far_tool"] == 1
    view = build_model_view(ModelViewInputs(attempts=read_attempts(journal), **used), created_at=NIGHT)
    assert view["state"]["remaining"]["far"] == 3 and view["state"]["remaining"]["far_tool"] == 3


def test_proposal_written_before_its_plan_line_still_uses_the_share(paths: AgentPaths, tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """제안을 쓰고 계획의 줄을 적기 전에 죽어도, 다시 켠 다음 회차의 남은 몫에서 그 제안이 빠진다(제안 파일로 셈).
    줄이 있는 제안은 두 번 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    import roboframework.agents.model as model_module

    journal = tmp_path / "journal"
    top = _attempt(journal, 1, _doc(), m=2.0)
    sha = _round(paths, journal)
    before = json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())["state"]["remaining"]["near"]

    def dies(path, row):
        raise KeyboardInterrupt("killed between the proposal and its plan line")

    monkeypatch.setattr(model_module, "append_line", dies)
    answer = {"proposals": [_proposal(top, [_change("set_param", name="depth", value=4)])], "notes": ""}
    with pytest.raises(KeyboardInterrupt):
        model_once(PaidLLM([answer]), ZeroSpend(), paths, _settings(), view_sha256=sha, now=lambda: NIGHT)
    monkeypatch.undo()
    assert len(own_proposals(paths)) == 1
    _, used = model_history(paths, read_attempts(journal), frozenset(), NIGHT)
    assert used["used_near"] == 1
    _round(paths, journal)
    after = json.loads((paths.views_dir / f"{MODEL_VIEW_NAME}.json").read_text())["state"]["remaining"]["near"]
    assert after == before - 1


def test_random_rounds_with_deaths_never_exceed_the_far_share(paths: AgentPaths, tmp_path: Path) -> None:
    """죽음(계획의 줄 없음)을 섞은 무작위 회차에서도 한 주의 멀리 제안이 몫(25에서 8)을 넘지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    import random

    journal = tmp_path / "journal"
    base = _attempt(journal, 1, _doc(), m=2.0)
    queue = ProposalQueue(paths)
    chance = random.Random(7)
    far_total = 0
    for round_number in range(1, 31):
        _, used = model_history(paths, read_attempts(journal), frozenset(), NIGHT)
        view = build_model_view(ModelViewInputs(attempts=read_attempts(journal), **used), created_at=NIGHT)
        want = min(view["state"]["remaining"]["far"], chance.randint(0, 3))
        run = paths.runs_dir("model") / f"{round_number:06d}"
        run.mkdir(parents=True)
        for _ in range(want):
            far_total += 1
            number = queue.submit("model", Proposal(
                kind=ProposalKind.EXPERIMENT, file=_doc(depth=1 + far_total % 6, rate=0.01 * far_total),
                reason="far far [model-view 0123456789abcdef]", proposed_by="agent.model", submitted_at=NIGHT,
                parent=base))
            if chance.random() < 0.3:
                queue.write_mark("model", number, MarkState.DONE, at=NIGHT, kind="experiment",
                                 week=week_of(NIGHT), result={"attempt": 99})
            if chance.random() < 0.4:
                break  # 줄을 적기 전에 죽음
            with (run / PLAN_FILE).open("a") as plan:
                plan.write(json.dumps({"type": "proposal", "number": number, "kind": "far", "base": base,
                                       "changes": [], "view_sha256": "s", "at": NIGHT.isoformat(),
                                       "low_base": False, "uses_tool": False}) + "\n")
    assert far_total == 8


def test_handle_counts_only_bases_after_the_top_five_as_low(paths: AgentPaths, tmp_path: Path) -> None:
    """`handle`까지 가서: 위 다섯의 바탕은 상관이 낮은 바탕이 아니고(제안의 까닭에 `low`가 없음), 남은 `near`가
    `near_low` 이하이면 위 다섯에서 낸 가까이는 거절되며, 여섯째(상관이 낮은 바탕)에서 낸 가까이는 받는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    import hashlib

    journal = tmp_path / "journal"
    tops = [_attempt(journal, index + 1, _doc(depth=index + 2), m=2.0 - index / 10) for index in range(5)]
    low = _attempt(journal, 6, _doc(rate=0.02), m=1.0, returns=OTHER)
    _round(paths, journal)
    view_file = paths.views_dir / f"{MODEL_VIEW_NAME}.json"
    view = json.loads(view_file.read_text())
    assert [base["experiment_id"] for base in view["bases"]] == [*tops, low]
    view["state"]["remaining"].update({"near": 2, "near_low": 1, "far": 0, "far_tool": 0})
    raw = json.dumps(view, ensure_ascii=False).encode("utf-8")
    view_file.write_bytes(raw)
    answer = {"proposals": [_proposal(tops[0], [_change("set_param", name="learning_rate", value=0.04)]),
                            _proposal(tops[1], [_change("set_param", name="learning_rate", value=0.04)]),
                            _proposal(low, [_change("set_param", name="learning_rate", value=0.03)])],
              "notes": ""}
    client = PaidLLM([answer, {"proposals": [], "notes": ""}])
    model_once(client, ZeroSpend(), paths, _settings(), view_sha256=hashlib.sha256(raw).hexdigest(),
               now=lambda: NIGHT)
    made = {proposal.parent: proposal.reason for _, proposal, _ in own_proposals(paths)}
    assert set(made) == {tops[0], low}
    assert " low " not in made[tops[0]] and made[tops[0]].startswith("near ")
    assert made[low].split()[2] == "low"


def test_overlapping_rounds_do_not_pass_the_share(paths: AgentPaths, tmp_path: Path) -> None:
    """앞 회차가 도는 동안의 둘째 회차는 `busy`이고 보기를 지우지 않는다. 보기를 쓴 뒤에 다른 자식이 낸 제안은 남은 몫에서
    빠져, 몫이 하나 남은 보기로는 묻지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    base = _attempt(journal, 1, _doc())
    view_file = paths.views_dir / f"{MODEL_VIEW_NAME}.json"
    seen: list = []

    def round_(spawn, minute: int = 0) -> dict:
        return model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths),
                           now=NIGHT + dt.timedelta(minutes=minute), child_env={}, spawn=spawn, allowed=ALLOWED)

    def spawn(argv, env) -> int:
        before = view_file.read_bytes()
        seen.append(round_(lambda argv, env: seen.append("child") or 0, 1))
        assert view_file.read_bytes() == before
        return 0

    round_(spawn)
    assert seen == [{"skipped": "busy"}]
    assert "exit_code" in round_(lambda argv, env: 0)  # 잠금이 풀렸다.

    # 몫이 하나 남은 보기를 쓴 뒤, 죽은 회차의 자식이 그 하나를 냈다.
    view = json.loads(view_file.read_text())
    view["state"]["remaining"] = {"near": 1, "far": 0, "near_low": 1, "far_tool": 0}
    view_file.write_text(json.dumps(view))
    digest = hashlib.sha256(view_file.read_bytes()).hexdigest()
    ProposalQueue(paths).submit("model", Proposal(
        kind=ProposalKind.EXPERIMENT, file=_doc(depth=5), reason="near near low [model-view 0123456789abcdef]",
        proposed_by="agent.model", submitted_at=NIGHT + dt.timedelta(minutes=2), parent=base))
    assert shares_left(view, own_proposals(paths)) == {"near": 0, "far": 0, "near_low": 0, "far_tool": 0}
    client = PaidLLM([])
    model_once(client, ZeroSpend(), paths, _settings(), view_sha256=digest, now=lambda: NIGHT + dt.timedelta(minutes=5))
    assert client.sent == [] and len(own_proposals(paths)) == 1


def test_round_notes_why_no_answer_came_but_not_a_normal_rest(paths: AgentPaths, tmp_path: Path) -> None:
    """자식이 답을 받지 못한 까닭과 만들지 못한 잠금 파일은 `skipped.jsonl`에 남는다. 답을 받은 회차와 물을 것이 없던
    회차(밀림, 남은 몫 없음)는 남기지 않는다. 앞에 있던 실행 기록은 이번 회차의 것으로 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    _attempt(journal, 1, _doc(), m=2.0)
    runs = paths.runs_dir("model")

    def round_(result: dict | None = None, outcome: str | None = None, code: int = 0) -> str | None:
        def spawn(argv, env) -> int:
            if result is not None:
                folder = runs / f"{len(list(runs.glob('0*'))) + 1:06d}"
                folder.mkdir(parents=True)
                (folder / "result.json").write_text(json.dumps(result))
                if outcome is not None:
                    (folder / "calls.jsonl").write_text(json.dumps({"outcome": outcome}) + "\n")
            return code

        found = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths), now=NIGHT,
                            child_env={}, spawn=spawn, allowed=ALLOWED)
        return found.get("problem") or found.get("skipped")

    quiet = {"reason": "idle", "counts": {}, "limit": None}
    assert round_(quiet, "ok") is None and round_(quiet) is None and round_({**quiet, "reason": "backlog"}) is None
    assert round_({**quiet, "counts": {"failed": 1}}, "llm:server") == "no_answer: failed"
    assert round_({**quiet, "reason": "llm"}, "llm:server") == "no_answer: llm"
    assert round_({**quiet, "reason": "budget", "limit": "money"}, "limit:money") == "no_answer: money"
    assert round_({**quiet, "reason": "stopped"}) == "stopped"
    assert round_() == "no_answer: not_started" and round_(quiet, "ok", code=1) == "child_failed: exit 1"
    assert round_({**quiet, "counts": {"failed": 1}}, "ok") == "failed_after_answer: failed"
    assert round_({**quiet, "reason": "budget", "limit": "day"}, "ok") == "failed_after_answer: day"
    assert round_({**quiet, "counts": {"no_usable_proposal": 1}}, "ok") is None
    lock = paths.lock_file("model-round")
    lock.unlink()
    lock.mkdir()
    assert round_() == "lock_failed: IsADirectoryError"
    lines = (runs / SKIPPED_FILE).read_text().splitlines()
    assert [json.loads(line)["reason"] for line in lines] == [
        "no_answer: failed", "no_answer: llm", "no_answer: money", "stopped", "no_answer: not_started",
        "child_failed: exit 1", "failed_after_answer: failed", "failed_after_answer: day", "lock_failed: IsADirectoryError"]


@pytest.mark.parametrize("error", [LLMError("lost", kind=LLMFailure.SERVER), RuntimeError("bug"),
                                   LLMError("no money", kind=LLMFailure.BUDGET, limit=LLMLimit.MONEY)])
def test_a_failed_second_question_keeps_the_first_answer(paths: AgentPaths, tmp_path: Path, error: Exception) -> None:
    """다시 묻는 호출이 실패하거나 뜻밖의 예외가 나도 첫 답에서 받아들인 제안은 낸다. 그 회차는 `failed_after_answer`로
    남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    journal = tmp_path / "journal"
    top = _attempt(journal, 1, _doc(), m=2.0)
    first = {"proposals": [_proposal(top, [_change("set_param", name="depth", value=4)]),
                           _proposal(top, [_change("set_param", name="depth", value=99)])], "notes": ""}

    class Broken(PaidLLM):
        def _complete(self, *args, **kwargs):
            if self.sent:
                raise error
            return super()._complete(*args, **kwargs)

    def spawn(argv, env) -> int:
        model_once(Broken([first]), ZeroSpend(), paths, _settings(), view_sha256=argv[-1], now=lambda: NIGHT)
        return 0

    found = model_round(paths, _settings(), journal_dir=journal, confirmation_dir=_ledger(paths), now=NIGHT,
                        child_env={}, spawn=spawn, allowed=ALLOWED)
    assert found["problem"].startswith("failed_after_answer: ") and found["exit_code"] == 0
    assert [proposal.parent for _, proposal, _ in own_proposals(paths)] == [top]
    plan = [json.loads(line) for line in (paths.runs_dir("model") / "000001" / PLAN_FILE).read_text().splitlines()]
    assert [line["type"] for line in plan] == ["proposal", "notes"] and plan[-1]["discarded"] == ["out_of_range"]
