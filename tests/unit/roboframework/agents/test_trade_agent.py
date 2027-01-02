"""운용 에이전트(18절)의 시험: 가짜 유료 LLM과 가짜 보기만 쓴다. 운용 시도 기록과 진짜 명령은 쓰지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
"""

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.errors import AgentRefused
from roboframework.agents.proposals import ProposalKind, ProposalQueue
from roboframework.agents.trade import (
    GRPO_DEFAULTS,
    MAX_HOURS,
    PLAN_FILE,
    PROBLEM_TEXTS,
    TRADE_VIEW_FORMAT,
    ProposalProblem,
    RoundState,
    TradeTask,
    allowed_choices,
    check_answer,
    check_proposal,
    estimate_hours,
    normal_setting,
    setting_distance,
    table_settings,
    table_trial_id,
    trade_once,
    weekly_shares,
)
from roboframework.agents.env import TRUSTED_ONLY_ENV, child_environment
from roboframework.agents.trade_round import (
    SKIPPED_FILE,
    TABLE_IDS_READY,
    TRADE_GATE_DIR_ENV,
    TRADE_GATE_FILE,
    TRADE_ROUNDS_FILE,
    next_quarter_start,
    read_trade_gate,
    trade_phase,
    trade_round,
    training_allowed,
)
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, Usage
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 6, 20, 30, tzinfo=KST)


def _choice(strategy: str, slots: int | None = 20) -> dict:
    return {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": strategy,
            "parameters": {} if slots is None else {"slots": slots}, "settings": {}}


PORTFOLIOS = [
    {"name": "top", "choice": _choice("cost_aware_top_equal"), "current": True},
    {"name": "low_volatility", "choice": _choice("low_volatility"), "current": True},
    {"name": "market_wide", "choice": _choice("market_wide", None), "current": True},
    {"name": "wide_top", "choice": _choice("cost_aware_top_equal", 40), "current": False},
    {"name": "small_low", "choice": _choice("low_volatility", 10), "current": False},
]


def _setting(rule: str = "inverse_volatility", values: Mapping[str, str] | None = None,
             names: Sequence[str] = ("top", "low_volatility", "market_wide"), rebalance: int = 5) -> dict:
    offered = {item["name"]: item["choice"] for item in PORTFOLIOS}
    return {"format": "roboframework.allocation-setting", "format_version": 1, "rule": rule,
            "values": dict(values or ({"cash_share": "0"} if rule != "grpo" else {})),
            "portfolios": {name: offered[name] for name in names}, "rebalance_days": rebalance,
            "settings_days": 20, "risk_aversion": 2.0, "seed": None}


def _view(*, grpo_open: bool = False, trials: Sequence[Mapping] | None = None, remaining: Mapping | None = None,
          open_trials: Sequence = ()) -> dict:
    if trials is None:
        trials = [{"name": "t7", "line": "rules", "rank": 1, "prediction": "p33",
                   "setting": _setting(values={"cash_share": "0.1"}), "number": 7, "proposed_by": "agent.trade"}]
    for trial in trials:
        trial.setdefault("setting_id", normal_setting(trial["setting"])[1])
    return {"format": TRADE_VIEW_FORMAT, "format_version": 1, "trials": list(trials), "portfolios": PORTFOLIOS,
            "predictions": [{"name": "p33", "number": 33, "experiment_id": "e" * 64},
                            {"name": "p41", "number": 41, "experiment_id": "f" * 64}],
            "history": [], "state": {"remaining": dict(remaining or weekly_shares()), "trial_count": 4},
            "allowed": allowed_choices(grpo_open=grpo_open), "checks": {"open_trials": [list(pair) for pair in
                                                                                     open_trials]}}


def _proposal(base: str, changes: list[dict], *, prediction: str = "p33", kind: str = "near") -> dict:
    return {"kind": kind, "base": base, "prediction": prediction, "changes": changes, "hypothesis": "가설"}


class PaidLLM(LLMClient):
    """정해 둔 답을 차례로 돌려주는 가짜 LLM. 받은 메시지를 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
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
                          cost_krw=Decimal(5), total_cost_krw=Decimal(5))


class ZeroSpend:
    """쓴 원화가 늘 0인 비용 기록.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def test_changes_checks_and_rules_before_training(paths: AgentPaths) -> None:
    """바꿈의 적용과 검사: 없는 바탕·예측·포트폴리오, 범위 밖 값과 정수가 아닌 정수 값, 5개 묶음, 켜지기 전의
    `grpo`, 바탕 그대로, 보이는 성공한 시도와 같음, 몫을 넘음을 버린다. 모르는 칸은 버린다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    view = _view()
    same = normal_setting(_setting(values={"cash_share": "0.2"}))[1]
    view["checks"]["open_trials"] = [["p33", same]]

    def problem(item: dict, state: RoundState | None = None) -> str:
        with pytest.raises(ProposalProblem) as caught:
            check_proposal(item, view, state or RoundState(remaining=weekly_shares()))
        return caught.value.code

    cash = {"op": "set_value", "name": "cash_share", "value": "0.2"}
    assert problem(_proposal("t8", [cash])) == "unknown_base"
    assert problem(_proposal("t7", [cash], prediction="p99")) == "unknown_prediction"
    assert problem(_proposal("t7", [{"op": "add_portfolio", "name": "nope"}])) == "unknown_portfolio"
    assert problem(_proposal("t7", [{"op": "set_value", "name": "cash_share", "value": "0.95"}])) == "out_of_range"
    assert problem(_proposal("t7", [{"op": "set_cycle", "name": "rebalance_days", "value": 4.0}])) == "out_of_range"
    assert problem(_proposal("t7", [{"op": "add_portfolio", "name": "wide_top"},
                                   {"op": "add_portfolio", "name": "small_low"}])) == "portfolio_count"
    assert problem(_proposal("t7", [{"op": "set_rule", "rule": "grpo"}])) == "out_of_range"
    assert problem(_proposal("t7", [{"op": "set_value", "name": "cash_share", "value": 0.1}])) == "no_change"
    assert problem(_proposal("t7", [cash])) == "same_trial"
    assert problem(_proposal("t7", [{"op": "set_value", "name": "cash_share", "value": "0.3"}]),
                   RoundState(remaining={"near": 0, "far": 2})) == "quota"
    line = check_proposal(_proposal("rules", [{"op": "set_rule", "rule": "equal_weight"}], prediction="p41"),
                          view, RoundState(remaining=weekly_shares()))
    assert line["setting"]["rule"] == "equal_weight" and line["hours"] == "0.20"
    proposals, _ = check_answer(json.dumps({"proposals": [_proposal("t7", [
        {"op": "set_value", "name": "cash_share", "value": "0.3", "rule": "grpo", "evil": 1}])], "notes": ""}))
    assert proposals[0]["changes"] == [{"op": "set_value", "name": "cash_share", "value": "0.3"}]
    with pytest.raises(ValueError):
        check_answer(json.dumps({"proposals": [{**_proposal("t7", [cash]), "prediction": 33}], "notes": ""}))


def test_distance_kinds_shares_and_hours() -> None:
    """거리(값은 합쳐 2까지, 보상의 꼴 2, 포트폴리오 2, 단순 ↔ grpo 3, 예측 3), 몫(5에서 멀리 2), 끝날 어림과 40시간.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    grpo = _setting("grpo")
    assert setting_distance(grpo, _setting("grpo", {"entropy": "0.02", "kl": "0.05", "clip": "0.3"})) == 2
    assert setting_distance(grpo, _setting("grpo", {"reward_days": "20"})) == 2
    assert setting_distance(grpo, _setting("grpo", names=("top", "low_volatility"))) == 2
    assert setting_distance(_setting(), grpo) == 3
    assert setting_distance(_setting(), _setting("equal_weight")) == 2
    assert weekly_shares() == {"near": 3, "far": 2} and weekly_shares(far_refill=1)["far"] == 3
    assert estimate_hours(normal_setting(grpo)[0]) == Decimal("6.75")
    assert estimate_hours(normal_setting(_setting("grpo", {"reward_days": "20"}))[0]) == Decimal(27)
    view = _view(grpo_open=True)
    far = check_proposal(_proposal("t7", [{"op": "set_rule", "rule": "grpo"},
                                         {"op": "add_portfolio", "name": "wide_top"}], prediction="p41"),
                         view, RoundState(remaining=weekly_shares()))
    assert (far["kind"], far["distance_own"]) == ("far", 8)
    with pytest.raises(ProposalProblem) as caught:
        check_proposal(_proposal("t7", [{"op": "set_rule", "rule": "grpo"},
                                       {"op": "set_value", "name": "group_size", "value": 32},
                                       {"op": "set_value", "name": "reward_days", "value": 60},
                                       {"op": "set_cycle", "name": "rebalance_days", "value": 1}]),
                       view, RoundState(remaining=weekly_shares()))
    assert caught.value.code == "too_long" and MAX_HOURS == 40


def test_grpo_defaults_follow_the_real_setting() -> None:
    """`grpo`의 기본값의 표가 experiments의 것과 이름과 값까지 같다(새 값이 생기면 떨어진다). 시작 금액과 계좌 크기의
    뽑기(`cash_low`·`cash_high`·`equity_low`·`equity_high`)는 강화학습이 열린 보기에서도 고칠 수 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    from roboframework.experiments import allocation

    assert dict(GRPO_DEFAULTS) == {**allocation._GRPO_DEFAULTS, **allocation._LONG_DEFAULTS}
    view = _view(grpo_open=True)
    for name in ("cash_low", "cash_high", "equity_low", "equity_high"):
        with pytest.raises(ProposalProblem) as caught:
            check_proposal(_proposal("t7", [{"op": "set_rule", "rule": "grpo"},
                                            {"op": "set_value", "name": name, "value": "7000000"}]),
                           view, RoundState(remaining=weekly_shares()))
        assert caught.value.code == "out_of_range"


def test_first_quarter_table_ids_and_hours() -> None:
    """첫 분기의 표: 넷 × 묶음 둘, 둘째 묶음은 숨김, 표의 ID는 설정 ID와 달라 에이전트가 같은 값을 내도 거절되지
    않는다. 어림은 지금 묶음 넷이 약 47시간, 넷을 넣은 묶음 넷이 약 63시간이다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    rows = table_settings(_setting("grpo"), ("wide_top", _choice("cost_aware_top_equal", 40)))
    assert len(rows) == 8 and [row["hidden"] for row in rows] == [False] * 4 + [True] * 4
    assert all(row["table_id"] == table_trial_id(row["setting_id"]) != row["setting_id"] for row in rows)
    assert sum(Decimal(row["hours"]) for row in rows[:4]) == Decimal("47.25")
    assert sum(Decimal(row["hours"]) for row in rows[4:]) == Decimal("63.00")
    view = _view(grpo_open=True, trials=[{"name": "t9", "line": "grpo", "rank": 1, "prediction": "p33",
                                         "setting": rows[0]["setting"]}])
    hidden = rows[5]
    line = check_proposal(_proposal("t9", [{"op": "set_value", "name": "entropy", "value": "0.02"},
                                          {"op": "add_portfolio", "name": "wide_top"}]),
                          view, RoundState(remaining=weekly_shares()))
    assert line["setting_id"] == hidden["setting_id"]


def test_gate_blocks_llm_and_training(paths: AgentPaths, tmp_path: Path) -> None:
    """S64: 꺼짐, 표시 없음, 깨진 표시(미래의 `checked_at` 포함)는 LLM도 학습도 시작하지 않고 까닭을 남긴다. 표시는
    에이전트 폴더 밖의 표시 폴더에서만 읽고, 에이전트 폴더 안이나 링크의 가짜 표시는 `gate_missing`이다. 한 층만
    통과면 학습이 없는 때, 둘 다면 표(LLM 없음, 표의 ID가 들기 전에는 학습도 없음), 표가 끝나면 다음 분기 첫날까지
    쉼, 그 뒤 열림이다. `skipped.jsonl`에는 때를 적지 않고 때는 표시 폴더의 기록에만 있다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    ledger = tmp_path / "ledgers"
    ledger.mkdir()
    gate = ledger / TRADE_GATE_FILE
    called: list[str] = []

    def round_(**changes) -> dict:
        values = {"enabled": True, "gate_dir": ledger, "table_finished_on": None, "now": NIGHT,
                  "calls_this_week": 0, "call_agent": lambda phase: called.append(phase) or "ran"}
        values.update(changes)
        return trade_round(paths, **values)

    def write(one: bool, two: bool, *, evidence: str = "attempt 40", at: str = "2027-01-05T09:00:00+09:00",
              path: Path = gate) -> None:
        path.write_text(json.dumps({"format": "roboframework.trade-gate", "format_version": 1, "checked_at": at,
                                    "layer1": {"passed": one, "evidence": evidence},
                                    "layer2": {"passed": two, "evidence": evidence}}))

    assert round_(enabled=False)["skipped"] == "off"
    assert round_()["skipped"] == "gate_missing"
    write(True, True, path=paths.root / TRADE_GATE_FILE)
    assert round_(gate_dir=paths.root)["skipped"] == "gate_missing"
    inside = paths.root / "fake"
    inside.mkdir()
    write(True, True, path=inside / TRADE_GATE_FILE)
    assert round_(gate_dir=inside)["skipped"] == "gate_missing"
    link = tmp_path / "link"
    link.symlink_to(inside)
    assert round_(gate_dir=link)["skipped"] == "gate_missing" and round_(gate_dir=None)["skipped"] == "gate_missing"
    for broken in ("{", json.dumps({"format": "roboframework.trade-gate"})):
        gate.write_text(broken)
        assert round_()["skipped"] == "gate_broken"
    write(True, True, at="2027-01-05T00:00:00")
    assert round_()["skipped"] == "gate_broken"
    write(True, True, at="2027-01-07T09:00:00+09:00")
    result = round_()
    assert result["skipped"] == "gate_broken" and result["training"] is False
    assert called == []

    write(True, False)
    assert read_trade_gate(gate) == (True, False)
    assert round_() == {"phase": "rules_only", "training": False, "result": "ran"}
    assert round_(calls_this_week=1)["skipped"] == "weekly_calls"
    write(True, True, evidence=" ")
    assert trade_phase(enabled=True, gate_path=gate, table_finished_on=None, now=NIGHT)[0] == "rules_only"
    write(True, True)
    assert round_() == {"skipped": "not_due", "phase": "table", "training": False}
    assert not training_allowed("table") and not TABLE_IDS_READY
    assert round_(table_finished_on=dt.date(2027, 1, 4))["skipped"] == "not_due"
    assert next_quarter_start(dt.date(2026, 11, 30)) == dt.date(2027, 1, 1)
    assert round_(table_finished_on=dt.date(2026, 12, 20), calls_this_week=1)["phase"] == "open"
    assert called == ["rules_only", "open"]
    assert not training_allowed("rules_only") and training_allowed("open")
    skipped = [json.loads(line) for line in (paths.runs_dir("trade") / SKIPPED_FILE).read_text().splitlines()]
    assert all(set(line) == {"at", "reason"} for line in skipped)
    assert {line["reason"] for line in skipped} == {"off", "gate_missing", "gate_broken", "weekly_calls", "not_due"}
    rounds = [json.loads(line) for line in (ledger / TRADE_ROUNDS_FILE).read_text().splitlines()]
    assert [line["phase"] for line in rounds][-3:] == ["table", "rest", "open"]
    assert not (paths.root / TRADE_ROUNDS_FILE).exists()
    assert not any(path.name == TRADE_ROUNDS_FILE for path in paths.root.rglob("*"))


def test_gate_folder_is_never_passed_to_children() -> None:
    """표시의 폴더와 확인 장부의 이름 폴더는 어떤 자식의 환경에도 들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    environ = {"PATH": "/bin", TRADE_GATE_DIR_ENV: "/ledgers", "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR": "/names",
               "ROBOFRAMEWORK_RETRAIN_DIR": "/retrain", "ROBOFRAMEWORK_RETRAIN_SWAP": "off", "ROBOFRAMEWORK_AGENTS_DIR": "/agents"}
    for agent in ("execute",):
        child = child_environment(agent, environ)
        assert not set(TRUSTED_ONLY_ENV) & set(child)
    assert set(TRUSTED_ONLY_ENV) == {
        TRADE_GATE_DIR_ENV, "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR", "ROBOFRAMEWORK_RETRAIN_DIR", "ROBOFRAMEWORK_RETRAIN_SWAP"}
    with pytest.raises(AgentRefused, match="ROBOFRAMEWORK_POLICY_POINTER"):
        child_environment("execute", {**environ, "ROBOFRAMEWORK_POLICY_POINTER": "/live"})


def test_task_is_paid_only_and_writes_allocation_proposals(paths: AgentPaths) -> None:
    """무료 클라이언트, 꺼진 설정, `grpo`가 열린 보기를 받지 않는다. 버린 것이 있으면 고정한 글로 한 번만 다시 묻고, 받은 것은 운용 시도 제안
    (`allocation`, `agent.trade`)과 계획의 줄이 된다. 같은 보기로 다시 돌면 LLM을 부르지 않는다. 보내는 글에
    `checks`, 설정 ID, 시도 번호가 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1810-운용-에이전트의-시험
    """
    view = _view()
    with pytest.raises(AgentRefused):
        TradeTask(PaidLLM([], tier=LLMTier.FREE), view, "a" * 64)
    first = {"proposals": [_proposal("t8", [{"op": "set_rule", "rule": "equal_weight"}]),
                           _proposal("t7", [{"op": "set_value", "name": "cash_share", "value": "0.3"}])],
             "notes": "RAW-NOTE"}
    second = {"proposals": [_proposal("rules", [{"op": "set_rule", "rule": "equal_weight"}], prediction="p41")],
              "notes": "배운 점"}
    client = PaidLLM([first, second])
    with pytest.raises(AgentRefused):
        trade_once(client, ZeroSpend(), paths, AgentSettings(), view, "a" * 64, now=lambda: NIGHT)
    with pytest.raises(AgentRefused):
        TradeTask(client, _view(grpo_open=True), "a" * 64)
    run = trade_once(client, ZeroSpend(), paths, AgentSettings(trade_agent=True), view, "a" * 64, now=lambda: NIGHT)
    assert str(run.reason) == "idle" and len(client.sent) == 2
    assert PROBLEM_TEXTS["unknown_base"] in client.sent[1][-1] and "RAW-NOTE" not in client.sent[1][-1]
    assert "open_trials" not in client.sent[0][1] and "number" not in client.sent[0][1] and view["trials"][0]["setting_id"] not in client.sent[0][1]
    queue = ProposalQueue(paths)
    pending = [item for item in queue.pending(NIGHT) if item.agent == "trade"]
    assert [(item.proposal.kind, item.proposal.proposed_by) for item in pending] == [
        (ProposalKind.ALLOCATION, "agent.trade")] * 2
    plan = [json.loads(line) for line in (paths.runs_dir("trade") / "000001" / PLAN_FILE).read_text().splitlines()]
    assert [line["kind"] for line in plan if line["type"] == "proposal"] == ["near", "near"]
    again = trade_once(PaidLLM([]), ZeroSpend(), paths, AgentSettings(trade_agent=True), view, "a" * 64, now=lambda: NIGHT)
    assert str(again.reason) == "idle"
