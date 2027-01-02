"""학습이 없는 운용 설정의 보기와 회차(18.13)의 시험: 두 세계, 강화학습의 막음, 순위와 몫, 꺼짐. 가짜 기록, 가짜
장부, 가짜 유료 LLM만 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
@doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
"""

import dataclasses
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.errors import AgentRefused
from roboframework.agents.proposals import MarkState, Proposal, ProposalKind, ProposalQueue, week_of
from roboframework.agents.trade import (
    ProposalProblem,
    RoundState,
    build_messages,
    check_proposal,
    normal_setting,
    own_proposals,
    prediction_name,
    read_trade_view,
    trade_once,
    trial_name,
    view_text,
)
from roboframework.agents import model_round
from roboframework.agents.trade_round import SKIPPED_FILE, TRADE_GATE_DIR_ENV, TRADE_GATE_FILE, main, rules_round
from roboframework.agents.trade_view import (
    TRADE_LISTS_FORMAT,
    TRADE_LISTS_NAME,
    TradeListsError,
    build_trade_view,
    read_trade_lists,
    trial_values,
)
from roboframework.agents.weekly import summary_text, weekly_summary
from roboframework.llm.budget import Spent
from roboframework.llm.client import Completion, LLMClient, LLMError, LLMFailure, LLMLimit, Usage
from roboframework.llm.settings import LLMTier

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 13, 20, 30, tzinfo=KST)  # 수요일
LAST_WEEK = NIGHT - dt.timedelta(days=7)
SETTINGS = AgentSettings(trade_agent=True)
SENTINEL = 0.123456789
EXPERIMENT, OTHER_EXPERIMENT = "e" * 64, "f" * 64
P = prediction_name(EXPERIMENT)


def _choice(strategy: str, slots: int | None = 20) -> dict:
    return {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": strategy,
            "parameters": {} if slots is None else {"slots": slots}, "settings": {}}


CHOICES = {"top": _choice("cost_aware_top_equal"), "low_volatility": _choice("low_volatility"),
           "wide_top": _choice("cost_aware_top_equal", 40), "beta": _choice("low_beta")}


def _setting(cash: str = "0", rule: str = "inverse_volatility", names: Sequence[str] = ("top", "low_volatility")) -> dict:
    return {"format": "roboframework.allocation-setting", "format_version": 1, "rule": rule,
            "values": {"cash_share": cash} if rule != "grpo" else {}, "portfolios": {name: CHOICES[name] for name in names},
            "rebalance_days": 5, "settings_days": 20, "risk_aversion": 2.0, "seed": None}


def _json(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))


class World:
    """한 벌의 폴더: 고정한 목록, 빌릴 예측 둘, 목록의 전략 시도, 지난주에 끝난 자기 제안 둘. shift는 모든 시도 번호를
    미는 수다.

    @doc: knowledge/semantic/design/EngineEvolution.md#33-프로세스의-벽과-시험
    """

    def __init__(self, root: Path, *, shift: int = 0) -> None:
        self.paths, self.root, self.shift = AgentPaths(root / "agents"), root, shift
        prepare_folders(self.paths)
        self.journal, self.allocations = root / "research/journal", root / "research/allocations"
        self.queue = ProposalQueue(self.paths)
        self.lists = {"format": TRADE_LISTS_FORMAT, "format_version": 1, "predictions": [33 + shift, 41 + shift],
                      "portfolios": [{"name": name, "choice": choice, "current": name in ("top", "low_volatility"),
                                      "attempt": 50 + shift if name == "wide_top" else None}
                                     for name, choice in CHOICES.items()]}
        self.write_lists()
        self.attempt(33 + shift, EXPERIMENT)
        self.attempt(41 + shift, OTHER_EXPERIMENT)
        folder = self.journal / f"{50 + shift:06d}"
        _json(folder / "proposal.json", {"experiment_id": "5" * 64, "experiment": {"choice": CHOICES["wide_top"]}})
        _json(folder / "result.json", {"status": "succeeded", "result": {"strategies": {"whole": {
            "start": "2023-06-28", "strategy": {"adjusted_sharpe": 0.7, "annual_cost": 0.02,
                                                "metrics": {"annual_return": 0.11, "max_drawdown": 0.2}}}}}})
        self.own(_setting("0.1"), t=2.0)
        self.own(_setting("0.2"), t=1.0, kind="far")

    def write_lists(self) -> None:
        _json(self.paths.root / TRADE_LISTS_NAME, self.lists)

    def attempt(self, number: int, experiment_id: str, *, start: str = "2023-06-28", quarter: str = "2027Q1",
                m: float = 0.6) -> None:
        folder = self.journal / f"{number:06d}"
        _json(folder / "proposal.json", {"experiment_id": experiment_id, "proposed_by": "human", "quarter": quarter,
                                         "experiment": {"architecture": {"name": "rank_linear"}, "features": []}})
        _json(folder / "result.json", {"status": "succeeded", "result": {"folds": [{"validation_start": start}]}})
        _json(folder / "gate1_common.json", {"format": "roboframework.gate1-common", "format_version": 1, "m": m,
                                             "first_day": "2025-01-02", "sharpe": 0.5, "note": SENTINEL})

    def allocation(self, number: int, setting: Mapping, *, t: float, by: str = "human", start: str = "2023-06-28",
                   returns: Sequence[float] = (0.01, -0.01, 0.02, 0.0), mark: float = 0.1) -> None:
        folder = self.allocations / f"{number:06d}"
        _json(folder / "proposal.json", {"proposed_by": by, "experiment": {"setting": setting}})
        _json(folder / "result.json", {"status": "succeeded", "result": {"allocation": {
            "rule": setting["rule"], "start": start, "end": "2024-07-08", "day_count": 252, "proposed_by": by,
            "net_return": {"mean": t * 0.0001, "error": 0.0001},
            "metrics": {"annual_return": mark, "information_ratio": 9.0, "sharpe": 0.8, "max_drawdown": 0.1,
                        "turnover": 0.05}}}})
        (folder / "lines.jsonl").write_text("".join(json.dumps({"day": f"2024-01-0{day}", "daily_return": value}) + "\n"
                                                    for day, value in enumerate(returns, start=2)))

    def own(self, setting: Mapping, *, t: float | None = None, kind: str = "near", at: dt.datetime = LAST_WEEK,
            state: MarkState | None = MarkState.DONE, reason: str | None = None, source: int = 33, name: str = "",
            **values) -> int:
        """자기 제안 하나와 그 처리 표시, 끝났으면 운용 시도의 기록. name은 까닭 글에 적는 예측의 이름이다."""
        number = self.queue.submit("trade", Proposal(
            kind=ProposalKind.ALLOCATION, file={"prediction": source + self.shift, "setting": dict(setting)},
            reason=" ".join(filter(None, (kind, kind, name, "[trade-view 0123456789abcdef]"))), proposed_by="agent.trade", submitted_at=at))
        if state is not None:
            entry = 60 + number + self.shift
            if t is not None:
                self.allocation(entry, setting, t=t, by="agent.trade", **values)
            self.queue.write_mark("trade", number, state, at=at, kind="allocation", week=week_of(at), reason=reason,
                                  result={"allocation": entry} if state is MarkState.DONE else None)
        return number

    def view(self, now: dt.datetime = NIGHT) -> dict:
        return build_trade_view(self.paths, self.journal, now=now, weekly=5)


class PaidLLM(LLMClient):
    """정해 둔 답을 차례로 돌려주는 가짜 유료 LLM. 받은 메시지를 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """

    model = "fake-paid"
    tier = LLMTier.PAID

    def __init__(self, answers: Sequence[Mapping[str, object]]) -> None:
        self.answers, self.sent = list(answers), []

    def _complete(self, messages, max_output_tokens, options):
        self.sent.append([message.content for message in messages])
        return Completion(text=json.dumps(self.answers.pop(0), ensure_ascii=False), model=self.model,
                          usage=Usage(input_tokens=10, output_tokens=5), cost_krw=Decimal(5), total_cost_krw=Decimal(5))


class ZeroSpend:
    """쓴 원화가 늘 0인 비용 기록.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """

    def spent_by_prefix(self, now, prefix):
        return Spent(day_krw=Decimal(0), month_krw=Decimal(0))


def _item(changes: list[dict], *, base: str = "rules", prediction: str = P, kind: str = "near") -> dict:
    return {"kind": kind, "base": base, "prediction": prediction, "changes": changes, "hypothesis": "가설"}


def _cash(value: str) -> dict:
    return {"op": "set_value", "name": "cash_share", "value": value}


TOP = trial_name(P, normal_setting(_setting("0.1"))[1])
ANSWERS = [_item([_cash("0.1")]), _item([_cash("0.3")], base=TOP), _item([{"op": "add_portfolio", "name": "beta"}]),
           _item([{"op": "set_rule", "rule": "grpo"}]), _item([_cash("0.25")], prediction="p-000000000000"),
           _item([_cash("0.35")], base="t-000000000000"),
           _item([{"op": "set_rule", "rule": "equal_weight"}, {"op": "add_portfolio", "name": "beta"},
                  {"op": "add_portfolio", "name": "wide_top"}], prediction=prediction_name(OTHER_EXPERIMENT), kind="far")]


def _checked(view: Mapping) -> list:
    state = RoundState(remaining=dict(view["state"]["remaining"]))
    found: list = []
    for item in ANSWERS:
        try:
            line = check_proposal(item, view, state)
            found.append({key: value for key, value in line.items() if key != "prediction"})
        except ProposalProblem as problem:
            found.append(problem.code)
    return [*found, state.remaining]


def _gate(folder: Path, one: bool, two: bool) -> Path:
    _json(folder / TRADE_GATE_FILE, {"format": "roboframework.trade-gate", "format_version": 1,
                                     "checked_at": "2027-01-05T09:00:00+09:00",
                                     "layer1": {"passed": one, "evidence": f"m {SENTINEL}"},
                                     "layer2": {"passed": two, "evidence": f"m {SENTINEL}"}})
    return folder


def _hidden_trials(world: World) -> None:
    # 표의 둘째 묶음, 합격한 전략을 넣어 사람이 돌린 것(자기 제안과 같은 설정 포함), 숨긴 예측 시도.
    world.allocation(90, _setting(rule="grpo", names=("top", "beta")), t=9.0, by="table", mark=SENTINEL)
    world.allocation(91, _setting("0.15", names=("top", "beta")), t=8.0, mark=SENTINEL)
    world.allocation(92, _setting("0.1"), t=7.0, mark=SENTINEL)
    world.attempt(95, "9" * 64, m=SENTINEL)
    (world.journal / "000096").mkdir()
    (world.journal / "000096" / "proposal.json").write_text("{broken")


def _confirmations(world: World, passed: bool) -> None:
    for name in ("confirmation", "confirmation-portfolio", "holdout"):
        _json(world.root / name / f"{EXPERIMENT}.json", {"passed": passed, "m": SENTINEL})
    _json(world.allocations / "000061" / "policy_test.json", {"later": SENTINEL, "passed": passed})


def _exploration(world: World) -> None:
    running = _setting(names=("top", "low_volatility", "beta"))
    _json(world.allocations / "exploration.json", {"base": _setting(), "running": running, "note": SENTINEL})
    _json(world.root / "targets" / "exploration_days.json", {"days": [SENTINEL]})
    _json(world.allocations / "deploy.json", {"trial": 91, "note": SENTINEL})


CHANGES = {
    "hidden": _hidden_trials,
    "confirmed": lambda world: _confirmations(world, True),
    "failed_confirmation": lambda world: _confirmations(world, False),
    "exploration": _exploration,
    "gate_one": lambda world: _gate(world.root / "gate", True, False),
    "gate_open": lambda world: _gate(world.root / "gate", True, True),
    "gate_broken": lambda world: _json(world.root / "gate" / TRADE_GATE_FILE, {}),
    "all": lambda world: (_hidden_trials(world), _confirmations(world, True), _exploration(world),
                          _gate(world.root / "gate", True, True)),
}


def _round(world: World, now: dt.datetime = NIGHT, answers: Sequence[Mapping] | None = None) -> tuple[dict, PaidLLM]:
    """진짜 회차와 할 일을 가짜 LLM으로 한 번 돈다."""
    llm = PaidLLM(answers or [{"proposals": ANSWERS[:5], "notes": "메모"}, {"proposals": ANSWERS[5:], "notes": ""}])

    def spawn(argv, env) -> int:
        digest = argv[-1]
        assert argv[1:4] == ["-m", "roboframework.agents.trade", "--view-sha256"] and env == {"PATH": "/bin"}
        trade_once(llm, ZeroSpend(), world.paths, SETTINGS, read_trade_view(world.paths, digest), digest, now=lambda: now)
        return 0

    result = rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=now, child_env={"PATH": "/bin"},
                         spawn=spawn)
    return result, llm


def _without_boundary(sent: list[list[str]]) -> list[list[str]]:
    return [[text if "<<<" not in text else text.split("\n")[2] for text in messages] for messages in sent]


@pytest.mark.parametrize("change", CHANGES)
def test_two_worlds_send_the_same_bytes(tmp_path: Path, change: str) -> None:
    """숨긴 시도, 확인과 홀드아웃의 통과와 떨어짐, 탐색 자리와 배포, S64의 표시가 있으나 없으나 보기, 보내는 글, 고정한
    답을 검사한 결과, 다시 묻는 글, 낸 제안, 다음 주의 보기까지 같다. 심은 숫자는 어디에도 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    plain, other = World(tmp_path / "a"), World(tmp_path / "b")
    CHANGES[change](other)
    assert plain.view() == other.view()
    assert _checked(plain.view()) == _checked(other.view())
    results = []
    for world in (plain, other):
        result, llm = _round(world)
        assert result["exit_code"] == 0 and len(llm.sent) == 2
        again, _ = _round(world)
        later = NIGHT + dt.timedelta(days=7)
        files = [json.dumps(dict(item.proposal.file)) for item in world.queue.pending(NIGHT)]
        results.append((result, _without_boundary(llm.sent), again, view_text(world.view(later)), files))
        assert str(SENTINEL) not in json.dumps(results[-1])
    assert results[0] == results[1]
    assert results[0][2] == {"skipped": "weekly_calls"}
    assert all(json.loads(file)["setting"]["rule"] != "grpo" for file in results[0][4]) and results[0][4]


def test_view_has_only_the_listed_columns_and_no_numbers(tmp_path: Path) -> None:
    """보기의 칸은 3.2의 운용 에이전트 표에 적은 것뿐이다(없는 칸이 생기면 떨어진다). 모든 시도 번호를 밀어도 보내는
    글이 바이트까지 같고, 글에는 번호, n, 낸 사람, 실험과 설정의 ID가 없다.

    @doc: knowledge/semantic/design/EngineEvolution.md#32-새는-길마다-막는-법
    """
    world = World(tmp_path / "a")
    view = world.view()
    assert set(view) == {"format", "format_version", "created_at", "trials", "portfolios", "predictions", "history",
                         "state", "allowed", "checks"}
    assert set(view["trials"][0]) == {"name", "line", "rank", "prediction", "setting", "values"}
    assert set(view["portfolios"][0]) == {"name", "choice", "current", "uses_prediction", "open"}
    assert set(view["predictions"][0]) == {"name", "number", "gate1"}
    assert set(view["history"][0]) == {"kind", "group", "prediction", "base", "changes", "notes", "result"}
    assert set(view["state"]) == {"remaining"} and set(view["checks"]) == {"open_trials"}
    text = view_text(view)
    assert text == view_text(World(tmp_path / "b", shift=300).view())
    sent = json.loads(text)
    assert set(sent) == {"trials", "portfolios", "predictions", "history", "state", "allowed"}
    assert sent["predictions"][0] == {"name": P, "gate1": {"m": 0.6, "sharpe": 0.5}}
    assert sent["portfolios"][2]["open"]["adjusted_sharpe"] == 0.7 and sent["portfolios"][0]["open"] is None
    assert [item["uses_prediction"] for item in sent["portfolios"]] == [True, False, True, False]
    for hidden in ("number", "attempt", "proposed_by", "agent.trade", "trial_count", EXPERIMENT, "created_at", "seed",
                   normal_setting(_setting("0.1"))[1], str(SENTINEL)):
        assert hidden not in text
    messages = build_messages({**view, "secret": SENTINEL, "state": {**view["state"], "n": SENTINEL}})
    assert str(SENTINEL) not in messages[1].content


def test_training_stays_closed_in_the_open_world(tmp_path: Path) -> None:
    """두 층이 통과한 표시가 있어도 보기에 `grpo`가 없고, `grpo`로 바꾸거나 그 값을 고치는 제안은 버려진다. 회차의 함수는
    표시의 폴더를 받을 길이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    CHANGES["gate_open"](world)
    view = world.view()
    assert view["allowed"]["rules"] == ["equal_weight", "inverse_volatility"] and "grpo" not in view_text(view)
    assert set(view["allowed"]["values"]) == {"cash_share"}
    for changes in ([{"op": "set_rule", "rule": "grpo"}], [{"op": "set_value", "name": "entropy", "value": "0.02"}]):
        with pytest.raises(ProposalProblem) as caught:
            check_proposal(_item(changes), view, RoundState(remaining={"near": 3, "far": 2}))
        assert caught.value.code == "out_of_range"
    with pytest.raises(AgentRefused):
        trade_once(PaidLLM([]), ZeroSpend(), world.paths, SETTINGS,
                   {**view, "allowed": {**view["allowed"], "rules": ["grpo"]}}, "a" * 64)
    world.own(_setting(rule="grpo"), t=9.0)  # 옛 기록에 있어도 바탕이 되지 않는다.
    assert [trial["setting"]["rule"] for trial in world.view()["trials"]] == ["inverse_volatility"] * 2


def test_ranking_quarter_end_and_open_days(tmp_path: Path) -> None:
    """순위는 현금과 지수보다의 t값 가운데 작은 것의 차례다. 2021-01-04 앞의 날이 든 시도는 값이 없다. 지난 분기에 끝난
    것의 맨 위 하나는 다음 분기에 빠지고, 실패는 `failed`, 돌지 않고 닫힌 것은 까닭 없이 `closed`다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    assert [trial["values"]["t_cash"] for trial in world.view()["trials"]] == pytest.approx([2.0, 1.0])
    assert world.view()["trials"][0]["name"] == TOP
    world.own(_setting("0.4"), t=5.0, start="2020-12-30")
    world.own(_setting("0.5"), state=MarkState.REFUSED, reason="before_training")
    world.own(_setting("0.6"), state=MarkState.FAILED, reason="allocation 9 failed")
    view = world.view()
    assert len(view["trials"]) == 2 and [line["result"]["status"] for line in view["history"]] == [
        "done", "done", "done", "refused", "failed"]
    sent = json.loads(view_text(view))["history"]
    assert sent[2]["result"] == {"status": "done", "values": None} and sent[3]["result"] == {"status": "closed"}
    assert sent[4]["result"]["status"] == "failed" and "before_training" not in view_text(view)
    old = dt.datetime(2026, 12, 20, 22, tzinfo=KST)
    best = world.own(_setting("0.7"), t=8.0, at=old)
    second = world.own(_setting("0.8"), t=6.0, at=old + dt.timedelta(days=1))
    assert best < second
    assert [trial["values"]["t_cash"] for trial in world.view()["trials"]] == pytest.approx([6.0, 2.0, 1.0])
    world.attempt(33, EXPERIMENT, quarter="2026Q4")
    assert world.view(old + dt.timedelta(days=2))["trials"][0]["values"]["t_cash"] == pytest.approx(8.0)
    result = {"allocation": {"start": "2023-01-02", "day_count": 63, "net_return": {"mean": 0.001, "error": 0.0},
                             "metrics": {"information_ratio": 2.0}}}
    assert trial_values(result)["t_index"] == pytest.approx(1.0) and trial_values(result)["t_cash"] is None
    assert trial_values({**result, "early_data": {"start": "2016-01-04"}}) is None and trial_values(None) is None


def test_weekly_share_refill_and_one_answer_a_week(tmp_path: Path) -> None:
    """한 주 5(가까이 3, 멀리 2)에서 이번 주에 돈 것과 낸 것을 빼고, 지난주의 멀리가 가장 좋은 시도와 계좌가 거의 같으면
    하나를 채운다. 한 주에 답은 한 번이고, 답을 받지 못한 날은 그 주에 다시 부른다. 몫이 없으면 `no_share`다. 운용 시도의
    한 주 상한이 5보다 작으면 그 수까지다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    assert world.view()["state"]["remaining"] == {"near": 2, "far": 3}  # 멀리 하나가 1위와 같은 계좌라 채움
    world.own(_setting("0.2", names=("top", "beta")), t=0.5, kind="far", returns=(0.01, 0.02, -0.01, 0.03))
    assert world.view()["state"]["remaining"] == {"near": 2, "far": 3}  # 계좌가 다른 멀리는 채우지 않는다.
    world.own(_setting("0.31"), state=None, at=NIGHT)
    world.own(_setting("0.32"), t=1.0, at=NIGHT)
    assert world.view()["state"]["remaining"] == {"near": 0, "far": 3}
    assert build_trade_view(world.paths, world.journal, now=NIGHT, weekly=3)["state"]["remaining"] == {"near": 0,
                                                                                                  "far": 1}

    def spawn(argv, env) -> int:
        return 7

    def round_(settings: AgentSettings = SETTINGS, now: dt.datetime = NIGHT) -> dict:
        return rules_round(world.paths, settings, journal_dir=world.journal, now=now, child_env={}, spawn=spawn)

    assert round_()["exit_code"] == round_()["exit_code"] == 7  # 답이 없었으므로 다시 부른다.
    assert round_(dataclasses.replace(SETTINGS, weekly_allocations=1)) == {"skipped": "no_share"}
    run = world.paths.runs_dir("trade") / "000001"
    _json(run / "calls.jsonl", {})
    (run / "calls.jsonl").write_text(json.dumps({"at": NIGHT.isoformat(), "outcome": "llm:network"}) + "\n")
    assert "exit_code" in round_()
    (run / "calls.jsonl").write_text(json.dumps({"at": NIGHT.isoformat(), "outcome": "ok"}) + "\n")
    assert round_() == {"skipped": "weekly_calls"}
    assert "exit_code" in round_(now=NIGHT + dt.timedelta(days=7))


def test_off_and_broken_lists_call_nobody(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """꺼져 있으면 기록도 목록도 열지 않고 보기를 쓰지 않으며 자식을 부르지 않는다. 명령은 키 보관소 없이도 `off`만 적고,
    표시의 폴더가 환경에 있어도 같다. `--check`는 아무것도 쓰지 않는다. 목록이 없거나 깨졌거나 이번 분기의 예측이 없으면
    까닭을 적고 쉰다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": str(world.journal),
           TRADE_GATE_DIR_ENV: str(_gate(tmp_path / "gate", True, True)), "HOME": str(tmp_path / "home")}

    def files() -> dict[str, bytes]:
        return {str(path): path.read_bytes() for path in sorted(tmp_path.rglob("*")) if path.is_file()}

    before = files()
    assert main(["--check"], environ=env) in (0, 1) and files() == before
    capsys.readouterr()
    assert main([], environ=env) == 0
    assert json.loads(capsys.readouterr().out) == {"skipped": "off"}
    added = set(files()) - set(before)
    assert [os.path.basename(name) for name in added] == [SKIPPED_FILE] and before.items() <= files().items()

    def nobody(argv, env) -> int:
        raise AssertionError("no child may start")

    def reason() -> str:
        return rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT, child_env={},
                           spawn=nobody)["skipped"]

    good = json.loads(json.dumps(world.lists))
    assert len(read_trade_lists(world.paths).portfolios) == 4
    for change in ({"predictions": []}, {"predictions": [33, 33]}, {"predictions": [True]}, {"extra": 1},
                   {"portfolios": [{**item, "current": False} for item in good["portfolios"]]},
                   {"portfolios": [good["portfolios"][0]] * 2}, {"portfolios": 3},
                   {"portfolios": [{**good["portfolios"][0], "choice": {}}]},
                   {"portfolios": [{**good["portfolios"][0], "name": "Bad name"}]}):
        world.lists = {**good, **change}
        world.write_lists()
        assert reason() == "lists_broken", change
    world.lists = good
    world.write_lists()
    for values in ({"quarter": "2026Q4"}, {"start": "2020-06-01"}):
        for number, experiment in ((33, EXPERIMENT), (41, OTHER_EXPERIMENT)):
            world.attempt(number, experiment, **values)
        assert reason() == "no_predictions"
    (world.paths.root / TRADE_LISTS_NAME).unlink()
    assert reason() == "lists_missing"
    with pytest.raises(TradeListsError):
        world.view()


def _child(world: World, digest: str, llm: LLMClient, now: dt.datetime) -> None:
    trade_once(llm, ZeroSpend(), world.paths, SETTINGS, read_trade_view(world.paths, digest), digest, now=lambda: now)


FRESH = [_item([_cash(value)]) for value in ("0.41", "0.42", "0.43")] + [
    _item([{"op": "set_rule", "rule": "equal_weight"}, {"op": "add_portfolio", "name": "beta"},
           {"op": "add_portfolio", "name": "wide_top"}, _cash(value)], prediction=prediction_name(OTHER_EXPERIMENT),
          kind="far") for value in ("0.44", "0.45")]
MORE = [_item([_cash(value)]) for value in ("0.51", "0.52", "0.53")]


def test_overlapping_round_rests_and_leaves_the_view(tmp_path: Path) -> None:
    """앞 회차의 자식이 도는 동안 부른 둘째 회차는 `busy`로 쉬고, 보기를 바꾸거나 자식을 부르지 않는다. 앞 회차가 끝나면
    잠금이 풀린다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    view_file = world.paths.views_dir / "trade.json"
    seen = []

    def nobody(argv, env) -> int:
        raise AssertionError("no child may start")

    def spawn(argv, env) -> int:
        before = view_file.read_bytes()
        seen.append(rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT + dt.timedelta(minutes=1),
                                child_env={}, spawn=nobody))
        assert view_file.read_bytes() == before
        return 0

    for _ in range(2):
        assert rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT, child_env={},
                           spawn=spawn)["exit_code"] == 0
    assert seen == [{"skipped": "busy"}] * 2


@pytest.mark.parametrize("forgotten", [False, True])
def test_child_left_by_a_dead_round_still_answers_once(tmp_path: Path, forgotten: bool) -> None:
    """앞 회차가 죽고 그 자식이 답을 기다리는 사이 둘째 회차가 보기를 쓰고, 앞 자식이 끝난 직후 둘째 자식이 시작하는
    차례다. 둘째 자식은 묻지 않고 끝난다. 앞 자식의 부름 기록이 사라졌어도(forgotten) 제안은 한 주의 몫을 넘지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    digests: list[str] = []

    def keep(argv, env) -> int:
        digests.append(argv[-1])
        return -9  # 회차는 여기서 끝나고(잠금이 풀림) 자식은 아래에서 따로 돈다.

    def round_(minute: int) -> dict:
        return rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT + dt.timedelta(minutes=minute),
                           child_env={}, spawn=keep)

    class Waiting(PaidLLM):
        def _complete(self, messages, max_output_tokens, options):
            assert "exit_code" in round_(1)  # 답을 기다리는 사이 둘째 회차가 보기를 쓴다.
            return super()._complete(messages, max_output_tokens, options)

    round_(0)
    first, second = Waiting([{"proposals": FRESH, "notes": ""}] * 2), PaidLLM([{"proposals": MORE, "notes": ""}] * 2)
    room = sum(world.view()["state"]["remaining"].values())
    before = len(own_proposals(world.paths))
    trade_once(first, ZeroSpend(), world.paths, dataclasses.replace(SETTINGS, calls_per_item=1),
               read_trade_view(world.paths, digests[0]), digests[0], now=lambda: NIGHT + dt.timedelta(minutes=2))
    made = len(own_proposals(world.paths)) - before
    assert len(digests) == 2 and digests[0] != digests[1] and len(first.sent) == 1 and made >= room - 1
    if forgotten:
        for file in world.paths.runs_dir("trade").glob("*/calls.jsonl"):
            file.unlink()
    _child(world, digests[1], second, NIGHT + dt.timedelta(minutes=3))
    assert len(own_proposals(world.paths)) - before <= room
    if not forgotten:
        assert second.sent == [] and len(own_proposals(world.paths)) - before == made
        assert round_(4) == {"skipped": "weekly_calls"}


def test_killed_round_leaves_no_lock(tmp_path: Path) -> None:
    """회차의 프로세스가 자식을 기다리다 `SIGKILL`로 죽으면 잠금이 풀려 다음 회차가 돈다. 살아 있는 동안은 `busy`다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    code = f"""
import datetime as dt, pathlib, time
from roboframework.agents import AgentPaths, AgentSettings
from roboframework.agents.trade_round import rules_round
def spawn(argv, env):
    print("waiting", flush=True)
    time.sleep(600)
rules_round(AgentPaths(pathlib.Path({str(world.paths.root)!r})), AgentSettings(trade_agent=True),
            journal_dir=pathlib.Path({str(world.journal)!r}), now=dt.datetime.fromisoformat({NIGHT.isoformat()!r}),
            child_env={{}}, spawn=spawn)
"""

    def round_() -> dict:
        return rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT, child_env={},
                           spawn=lambda argv, env: 0)

    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as process:
        try:
            assert process.stdout is not None and process.stdout.readline() == "waiting\n"
            assert round_() == {"skipped": "busy"}
        finally:
            process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
    assert round_()["exit_code"] == 0


@pytest.mark.parametrize("broken", [False, True])
def test_lost_source_attempt_changes_nothing(tmp_path: Path, broken: bool) -> None:
    """자기 제안이 빌린 예측의 시도 기록이 지워지거나 깨져도 보기, 보내는 글, 몫, 되풀이 검사의 답이 그대로다. 이름을 끝내
    모르는 제안과 설정을 읽지 못하는 제안도 몫에 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    worlds = World(tmp_path / "a"), World(tmp_path / "b")
    for world in worlds:
        world.attempt(20, EXPERIMENT)  # 목록에 없는 번호로 낸 같은 실험
        world.own(_setting("0.6"), t=3.0, source=20, name=P)
        world.own(_setting("0.3"), state=None, at=NIGHT, source=20, name=P)
    folder = worlds[1].journal / "000020"
    if broken:
        (folder / "proposal.json").write_text("{broken")
    else:
        shutil.rmtree(folder)
    plain, lost = (world.view() for world in worlds)
    assert plain == lost and view_text(plain) == view_text(lost) and _checked(plain) == _checked(lost)
    assert lost["trials"][0]["name"] == trial_name(P, normal_setting(_setting("0.6"))[1])
    with pytest.raises(ProposalProblem) as caught:
        check_proposal(_item([_cash("0.3")]), lost, RoundState(remaining={"near": 3, "far": 2}))
    assert caught.value.code == "same_trial"

    world, left = worlds[1], lost["state"]["remaining"]
    world.own(_setting("0.33"), state=None, at=NIGHT, source=21)
    world.own(_setting("0.34"), t=9.0, source=21)
    view = world.view()
    assert view["state"]["remaining"] == {**left, "near": left["near"] - 1}
    assert view["trials"] == lost["trials"]  # 이름을 모르면 값이 있어도 세우지 않는다.
    with pytest.raises(ProposalProblem) as caught:
        check_proposal(_item([_cash("0.33")]), view, RoundState(remaining={"near": 3, "far": 2}))
    assert caught.value.code == "same_trial"
    world.own({"format": "gone"}, state=None, at=NIGHT, kind="far", name=P)
    after = world.view()
    assert after["state"]["remaining"] == {**view["state"]["remaining"], "far": view["state"]["remaining"]["far"] - 1}
    assert view_text(after)


def test_written_proposals_name_their_prediction(tmp_path: Path) -> None:
    """코드가 쓴 제안의 까닭 글에 빌린 예측의 이름이 있다. 그래서 시도 기록이 없어도 다음 보기가 그 이름을 안다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    _round(world)
    made = [proposal for _, proposal, _ in own_proposals(world.paths)][2:]
    assert made and all(proposal.reason.split()[2] in (P, prediction_name(OTHER_EXPERIMENT)) for proposal in made)


def test_rounds_without_an_answer_are_shown_in_the_weekly_summary(tmp_path: Path,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    """답을 받지 못한 회차(부름의 실패, 돈의 한도, 종료 코드, 실행 기록 없음, STOP), 만들지 못한 잠금 파일, 거절로 끝난
    명령의 까닭을 `skipped.jsonl`에 적고 주간 요약에 보인다. 답을 받은 회차에는 적지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    skipped = world.paths.runs_dir("trade") / SKIPPED_FILE

    class Failing(PaidLLM):
        error = LLMError("no answer", kind=LLMFailure.SERVER)

        def _complete(self, messages, max_output_tokens, options):
            raise self.error

    class NoMoney(Failing):
        error = LLMError("no money", kind=LLMFailure.BUDGET, limit=LLMLimit.MONEY)

    def round_(day: int, client: LLMClient | None = None, code: int = 0) -> str | None:
        now = NIGHT + dt.timedelta(days=day)

        def spawn(argv, env) -> int:
            if client is not None:
                _child(world, argv[-1], client, now)
            return code

        result = rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=now, child_env={}, spawn=spawn)
        assert result.get("exit_code", 0) == code
        return result.get("problem") or result.get("skipped")

    assert round_(-2, Failing([])) == "no_answer: failed"
    assert round_(-1, NoMoney([])) == "no_answer: money"
    assert round_(-1) == "no_answer: not_started" and round_(0, code=2) == "child_failed: exit 2"
    lock = world.paths.lock_file("trade-round")
    lock.unlink()
    lock.mkdir()
    assert round_(0) == "lock_failed: IsADirectoryError"
    lock.rmdir()
    world.paths.stop_file.touch()
    assert round_(0) == "stopped"
    world.paths.stop_file.unlink()
    summary = weekly_summary(world.paths, now=NIGHT + dt.timedelta(days=7))
    assert summary["skipped"] == {"trade": {"no_answer": 3, "child_failed": 1, "lock_failed": 1, "stopped": 1}}
    text = summary_text(summary)
    assert "건너뛴 trade 회차: 멈춰 둠 1번\n" in text
    assert "답을 받지 못했거나 실패한 trade 회차: 에이전트가 오류로 끝남 1번, 잠금 파일을 만들지 못함 1번, " \
           "LLM의 답을 받지 못함 3번" in text
    lines = skipped.read_text()
    assert round_(0, PaidLLM([{"proposals": ANSWERS[:1], "notes": ""}] * 2)) is None and skipped.read_text() == lines

    # 켜진 명령이 자식의 환경을 만들지 못해 거절되면 남는다. 꺼져 있으면 `off`뿐이다.
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": "relative", "HOME": str(tmp_path)}
    assert main([], environ=env) == 2 and skipped.read_text() == lines
    world.paths.settings_file.write_text("[enable]\ntrade_agent = true\n")
    env["ROBOFRAMEWORK_JOURNAL_DIR"] = str(world.journal)
    assert main([], environ=env) == 2
    assert json.loads(skipped.read_text().splitlines()[-1])["reason"].startswith("refused: ")
    capsys.readouterr()


@pytest.mark.parametrize(("error", "problem"), [
    (LLMError("lost", kind=LLMFailure.SERVER), "failed_after_answer: failed"),
    (LLMError("no money", kind=LLMFailure.BUDGET, limit=LLMLimit.MONEY), "failed_after_answer: money"),
    (LLMError("day", kind=LLMFailure.RATE_LIMIT, limit=LLMLimit.DAY), "failed_after_answer: day"),
    (RuntimeError("bug"), "failed_after_answer: failed"),
])
def test_a_failed_second_question_keeps_the_first_answer(tmp_path: Path, error: Exception, problem: str) -> None:
    """다시 묻는 호출이 실패하거나 뜻밖의 예외가 나도 첫 답에서 받아들인 제안은 낸다. 그 회차는 `failed_after_answer`로
    남고, 답을 받은 주이므로 다시 부르지 않는다. 받아들인 제안은 다시 묻기가 잘된 회차의 첫 답의 것과 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    first = {"proposals": ANSWERS[:5], "notes": "메모"}

    class Broken(PaidLLM):
        def _complete(self, messages, max_output_tokens, options):
            if self.sent:
                self.sent.append([])
                raise error
            return super()._complete(messages, max_output_tokens, options)

    def run(root: Path, client: PaidLLM) -> tuple[World, dict, list]:
        world = World(root)

        def spawn(argv, env) -> int:
            _child(world, argv[-1], client, NIGHT)
            return 0

        found = rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT, child_env={}, spawn=spawn)
        return world, found, [proposal.file for number, proposal, _ in own_proposals(world.paths) if number > 2]

    _, fine, wanted = run(tmp_path / "a", PaidLLM([first, {"proposals": [], "notes": ""}]))
    client = Broken([first])
    world, found, kept = run(tmp_path / "b", client)
    assert "problem" not in fine and wanted and kept == wanted and len(client.sent) >= 2
    assert found["problem"] == problem and found["exit_code"] == 0
    assert "실패한 trade 회차: 답을 받은 뒤 실패함 1번" in summary_text(weekly_summary(world.paths, now=NIGHT + dt.timedelta(days=7)))
    again = rules_round(world.paths, SETTINGS, journal_dir=world.journal, now=NIGHT, child_env={}, spawn=lambda *_: 0)
    assert again["skipped"] == "weekly_calls"


def test_a_round_that_cannot_lock_ends_with_an_error_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    """켜진 명령이 잠금 파일을 만들지 못하면 까닭을 한 줄 적고 2로 끝난다. 그 밖의 쉼은 0이다. 모델 회차의 명령도 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차
    """
    world = World(tmp_path)
    world.paths.settings_file.write_text("[enable]\ntrade_agent = true\nmodel_agent = true\n")
    monkeypatch.setattr("roboframework.agents.env.child_environment", lambda agent, environ, **_: {})
    env = {"ROBOFRAMEWORK_AGENTS_DIR": str(world.paths.root), "ROBOFRAMEWORK_JOURNAL_DIR": str(world.journal),
           "HOME": str(tmp_path)}
    world.paths.lock_file("trade-round").mkdir(parents=True)
    assert main([], environ=env) == 2
    lines = (world.paths.runs_dir("trade") / SKIPPED_FILE).read_text().splitlines()
    assert [json.loads(line)["reason"] for line in lines] == ["lock_failed: IsADirectoryError"]
    for reason, code in (("lock_failed: PermissionError", 2), ("busy", 0)):
        monkeypatch.setattr(model_round, "model_round", lambda *_, **__: {"skipped": reason})
        assert model_round.main([], environ=env) == code
    capsys.readouterr()
