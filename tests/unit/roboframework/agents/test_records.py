"""에이전트 공통 틀의 파일: 안전한 읽고 쓰기, 카드와 사람의 결정, 제안과 처리 표시, 밀림과 검사의 차례, 평가 보기.

@doc: knowledge/semantic/design/EngineAgents.md#139-시험
"""

import datetime as dt
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from roboframework.agents import (
    AgentFileError,
    AgentPaths,
    AgentSettings,
    CardStatus,
    CardStore,
    Choice,
    Decision,
    Proposal,
    ProposalKind,
    ProposalQueue,
    ProposalRunner,
    ScreeningCandidate,
    TransitionRefused,
    build_view,
    check_transition,
    collect_paused,
    convert_paused,
    effective_status,
    new_card_record,
    novelty,
    overdue_cards,
    prepare_folders,
    screening_order,
    write_view,
)
from roboframework.agents.cards import TRANSITIONS, card_from_record
from roboframework.agents.files import append_line, create_json, read_json, read_lines, write_json
from roboframework.agents.proposals import MarkState, proposal_from_record

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2027, 1, 6, 19, 0, tzinfo=KST)  # 수요일, 2027-W01
CARD = "c-3f2a9d0c1b7e4a55"


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험에 쓰는 것.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def _card(card_id: str = CARD, status: CardStatus = CardStatus.READY, at: dt.datetime = NOW,
          evidence: str = "korea_tested") -> dict:
    return new_card_record(card_id, status, at, "collect", {"title": "복권 성향", "evidence": evidence})


# ---- 파일


def test_safe_files(tmp_path: Path) -> None:
    """링크, 큰 파일, 겹친 키, NaN은 읽지 않는다. 없을 때만 만들기는 한 번만 이긴다. 쓰다 죽은 마지막 줄은 버린다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    path = tmp_path / "a.json"
    write_json(path, {"x": 1})
    assert read_json(path, 100) == {"x": 1} and path.stat().st_mode & 0o777 == 0o600
    assert read_json(tmp_path / "none.json", 100) is None
    (tmp_path / "link.json").symlink_to(path)
    for name, text in (("dup.json", '{"x": 1, "x": 2}'), ("nan.json", '{"x": NaN}'), ("big.json", "1" * 200)):
        (tmp_path / name).write_text(text)
    for name in ("link.json", "dup.json", "nan.json", "big.json"):
        with pytest.raises(AgentFileError):
            read_json(tmp_path / name, 100)
    assert create_json(tmp_path / "once.json", {"n": 1}) is True
    assert create_json(tmp_path / "once.json", {"n": 2}) is False
    assert read_json(tmp_path / "once.json", 100) == {"n": 1}
    assert not [name for name in os.listdir(tmp_path) if name.startswith(".tmp-")]
    lines = tmp_path / "items.jsonl"
    append_line(lines, {"a": 1})
    with lines.open("a") as stream:
        stream.write('{"a": 2')
    assert read_lines(lines, 1000) == ({"a": 1},)
    lines.write_text('{"a": 1}\nnot json\n{"a": 3}\n')
    with pytest.raises(AgentFileError):
        read_lines(lines, 1000)
    with pytest.raises(ValueError):
        append_line(lines, {"a": "x" * 70000})


# ---- 카드와 사람의 결정


def test_card_shape_and_create_once(paths: AgentPaths) -> None:
    """새 카드는 첫 상태가 정해진 것뿐이고, 같은 ID는 한 번만 생긴다. 틀린 카드는 읽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    assert store.create(_card()) is True
    assert store.create(_card()) is False
    card = store.read(CARD)
    assert card.status is CardStatus.READY and card.since == NOW and card.evidence == "korea_tested"
    for bad in ({"status": CardStatus.TAKEN}, {"status": CardStatus.APPROVED}):
        with pytest.raises(ValueError):
            new_card_record(CARD, bad["status"], NOW, "collect", {})
    with pytest.raises(ValueError):
        new_card_record("c-1", CardStatus.READY, NOW, "collect", {})
    with pytest.raises(ValueError):
        new_card_record(CARD, CardStatus.READY, NOW, "collect", {"status": "x"})
    record = _card()
    record["history"][-1]["status"] = "taken"
    with pytest.raises(ValueError):
        card_from_record(record)


def test_broken_card_is_skipped_and_listed(paths: AgentPaths) -> None:
    """깨진 카드는 건너뛰고 이름을 broken에 적는다(사라지지 않고 다시 고르지도 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    store.create(_card())
    (paths.cards_dir / "c-0000000000000000.json").write_text("{broken")
    scan = store.scan()
    assert [card.card_id for card in scan.cards] == [CARD]
    assert scan.broken == ("c-0000000000000000.json",)


def test_transitions_and_human_decisions(paths: AgentPaths) -> None:
    """정해진 차례만 되고, reject·hold는 모든 차례를 막으며, 승인이 필요하면 approve 없이 집지 못한다.
    expired는 사람만 다시 연다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    store.create(_card())
    with pytest.raises(TransitionRefused):
        store.change(CARD, CardStatus.SCREENED, at=NOW, by="execute")
    assert store.take(CARD, at=NOW, by="convert", approval_needed=True) is False
    store.write_decision(Decision(CARD, Choice.APPROVE, NOW))
    assert effective_status(store.read(CARD).status, store.decision(CARD)) is CardStatus.APPROVED
    assert store.take(CARD, at=NOW, by="convert", approval_needed=True) is True
    assert store.take(CARD, at=NOW, by="convert", approval_needed=True) is False
    store.change(CARD, CardStatus.CONVERTED, at=NOW, by="convert")
    store.write_decision(Decision(CARD, Choice.REJECT, NOW, "쓸모없음"))
    with pytest.raises(TransitionRefused):
        store.change(CARD, CardStatus.SCREENED, at=NOW, by="execute")
    assert effective_status(store.read(CARD).status, store.decision(CARD)) is CardStatus.REJECTED_BY_HUMAN
    other = "c-1111111111111111"
    store.create(_card(other))
    store.change(other, CardStatus.EXPIRED, at=NOW, by="convert")
    assert store.reopen(other, at=NOW + dt.timedelta(days=1)).since == NOW + dt.timedelta(days=1)
    with pytest.raises(TransitionRefused):
        store.reopen(other, at=NOW)
    (paths.decisions_dir / f"{other}.json").write_text('{"format": "x"}')
    with pytest.raises(AgentFileError):
        store.change(other, CardStatus.TAKEN, at=NOW, by="convert")


def test_state_changes_property_human_always_wins() -> None:
    """무작위 차례와 결정 2,000가지에서: reject·hold가 있으면 상태가 바뀌지 않고 보이는 상태는 그 결정이며,
    승인이 필요한 때 approve 없이는 taken이 되지 않고, 차례는 TRANSITIONS 안뿐이다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    rng = random.Random(11)
    statuses = list(CardStatus)
    for _ in range(2_000):
        card = card_from_record(_card(status=rng.choice([CardStatus.READY, CardStatus.NEEDS_DATA])))
        decision = rng.choice([None, *[Decision(CARD, choice, NOW) for choice in Choice]])
        needed = rng.random() < 0.5
        for step in range(6):
            to = rng.choice(statuses)
            before = card.status
            try:
                check_transition(card, to, decision, approval_needed=needed)
            except TransitionRefused:
                continue
            assert to in TRANSITIONS[before]
            assert decision is None or decision.choice is Choice.APPROVE
            if to is CardStatus.TAKEN and needed:
                assert decision is not None and decision.choice is Choice.APPROVE
            record = dict(card.record)
            record["status"] = str(to)
            record["history"] = [*record["history"], {"at": NOW.isoformat(), "status": str(to), "by": "convert"}]
            card = card_from_record(record)
        if decision is not None and decision.choice is Choice.REJECT:
            assert effective_status(card.status, decision) is CardStatus.REJECTED_BY_HUMAN
        if decision is not None and decision.choice is Choice.HOLD:
            assert effective_status(card.status, decision) is CardStatus.HELD


def test_two_processes_take_a_card_once(paths: AgentPaths) -> None:
    """여덟 프로세스가 같은 카드를 함께 집어도 하나만 집는다(카드 잠금).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    CardStore(paths).create(_card())
    code = ("import datetime as dt, sys; from pathlib import Path; "
            "from roboframework.agents import AgentPaths, CardStore; "
            "now = dt.datetime(2027, 1, 6, tzinfo=dt.timezone.utc); "
            "print(CardStore(AgentPaths(Path(sys.argv[1]))).take(sys.argv[2], at=now, by='convert', "
            "approval_needed=False))")
    workers = [subprocess.Popen([sys.executable, "-c", code, str(paths.root), CARD], stdout=subprocess.PIPE,
                                text=True) for _ in range(8)]
    answers = [worker.communicate(timeout=60)[0].strip() for worker in workers]
    assert sorted(answers) == ["False"] * 7 + ["True"]
    card = CardStore(paths).read(CARD)
    assert card.status is CardStatus.TAKEN and len(card.history) == 2


# ---- 제안과 처리 표시


def _proposal(kind: ProposalKind = ProposalKind.SCREENING, make_pairs: bool = False, at: dt.datetime = NOW,
              agent: str = "convert") -> Proposal:
    file = {"format": "roboframework.screening", "format_version": 1, "alphas": [], "target": {},
            "make_pairs": make_pairs} if kind is ProposalKind.SCREENING else {
        "format": "x", "training_days": 504, "target": {"name": "forward_return", "params": {"horizon_days": 20}}}
    return Proposal(kind=kind, file=file, reason="카드의 식을 검사한다", proposed_by=f"agent.{agent}",
                    submitted_at=at, card_ids=(CARD,))


def _known_card(paths: AgentPaths) -> None:
    # 제안이 적은 카드가 있어야 제안 실행기가 돌린다(없는 카드면 사람에게 남김).
    CardStore(paths).create(_card())


def test_proposal_shape() -> None:
    """종류는 셋뿐이고(확인·policy-test·배포·홀드아웃은 없음), 모양이 틀리면 읽지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    record = _proposal().to_record()
    assert proposal_from_record(record) == _proposal()
    for kind in ("confirmation", "policy_test", "deploy_policy", "holdout"):
        with pytest.raises(ValueError):
            proposal_from_record({**record, "kind": kind})
    with pytest.raises(ValueError):
        proposal_from_record({**record, "extra": 1})
    with pytest.raises(ValueError):
        proposal_from_record({**record, "proposed_by": "agent.collect"})
    with pytest.raises(ValueError):
        Proposal(kind=ProposalKind.SCREENING, file={"format": "other"}, reason="x", proposed_by="agent.convert",
                 submitted_at=NOW)


def _runner(paths: AgentPaths, settings: AgentSettings | None = None) -> tuple[ProposalQueue, ProposalRunner]:
    queue = ProposalQueue(paths)
    return queue, ProposalRunner(queue, settings or AgentSettings())


def test_make_pairs_and_weekly_cap(paths: AgentPaths) -> None:
    """make_pairs는 refused로 남고, 한 주 새 후보 30을 넘는 검사는 표시 없이 건너뛰어 다음 주에 돈다.
    run·allocate도 한 주 상한을 지킨다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    _known_card(paths)
    queue, runner = _runner(paths, AgentSettings(weekly_runs=1))
    pairs = queue.submit("convert", _proposal(make_pairs=True))
    first = queue.submit("convert", _proposal())
    second = queue.submit("convert", _proposal())
    run_a = queue.submit("model", _proposal(ProposalKind.EXPERIMENT, agent="model"))
    run_b = queue.submit("model", _proposal(ProposalKind.EXPERIMENT, agent="model"))
    ran: list[str] = []
    outcomes = runner.run_once(lambda proposal: ran.append(proposal.kind) or "attempt-1", now=lambda: NOW,
                               new_keys=lambda proposal: 20)
    states = {(item.agent, item.number): (item.state, item.reason) for item in outcomes}
    assert states[("convert", pairs)] == ("refused", "make_pairs")
    assert states[("convert", first)] == ("done", "attempt-1")
    assert states[("convert", second)] == ("skipped", "weekly_cap")
    assert states[("model", run_a)][0] == "done" and states[("model", run_b)] == ("skipped", "weekly_cap")
    assert queue.mark("convert", second) is None
    assert queue.week_usage(NOW).new_candidates == 20 and queue.week_usage(NOW).runs == 1
    next_week = NOW + dt.timedelta(days=7)
    later = runner.run_once(lambda proposal: "attempt-2", now=lambda: next_week, new_keys=lambda proposal: 20)
    assert {(item.agent, item.number, item.state) for item in later} == {("convert", second, "done"),
                                                                       ("model", run_b, "done")}


def test_crash_after_started_resumes_without_double_count(paths: AgentPaths) -> None:
    """executor를 부르는 동안 죽어 started로 남은 제안은 다음 바퀴에 먼저 다시 부르고, 새 후보 수는 한 번만 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    _known_card(paths)
    queue, runner = _runner(paths)
    number = queue.submit("convert", _proposal())

    class Crash(BaseException):
        pass

    def crash(proposal: Proposal) -> str:
        raise Crash

    with pytest.raises(Crash):
        runner.run_once(crash, now=lambda: NOW, new_keys=lambda proposal: 12)
    assert queue.mark("convert", number)["state"] == "started"
    assert queue.week_usage(NOW).new_candidates == 12
    calls: list[int] = []
    outcomes = runner.run_once(lambda proposal: calls.append(1) or "attempt-7", now=lambda: NOW,
                               new_keys=lambda proposal: 99)
    assert [item.state for item in outcomes] == ["done"] and calls == [1]
    assert queue.week_usage(NOW).new_candidates == 12
    assert runner.run_once(lambda proposal: "again", now=lambda: NOW, new_keys=lambda proposal: 1) == ()


def test_executor_failures_close_after_three(paths: AgentPaths) -> None:
    """executor가 실패하면 started로 두어 다시 하고, 세 번째 실패에 failed로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    _known_card(paths)
    queue, runner = _runner(paths)
    number = queue.submit("convert", _proposal())

    def fail(proposal: Proposal) -> str:
        raise RuntimeError("screen failed")

    states = [runner.run_once(fail, now=lambda: NOW, new_keys=lambda proposal: 1)[0].state for _ in range(3)]
    assert states == ["started", "started", "failed"]
    assert queue.mark("convert", number)["attempts"] == 3
    assert runner.run_once(fail, now=lambda: NOW, new_keys=lambda proposal: 1) == ()


def test_broken_proposal_is_refused_not_lost(paths: AgentPaths) -> None:
    """깨진 제안은 돌리지 않고 refused 표시와 까닭을 남긴다. 두 번 쓴 번호는 겹치지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    _known_card(paths)
    queue, runner = _runner(paths)
    first = queue.submit("convert", _proposal())
    (paths.proposals_dir("convert") / f"{first + 1:06d}.json").write_text("{not json")
    third = queue.submit("convert", _proposal())
    assert third == first + 2
    outcomes = runner.run_once(lambda proposal: "ok", now=lambda: NOW, new_keys=lambda proposal: 1)
    assert [(item.number, item.state) for item in outcomes] == [(first, "done"), (first + 1, "refused"),
                                                                (third, "done")] or \
        sorted((item.number, item.state) for item in outcomes) == [(first, "done"), (first + 1, "refused"),
                                                                   (third, "done")]
    assert queue.mark("convert", first + 1)["reason"].startswith("broken")


def test_old_screening_proposals_expire(paths: AgentPaths) -> None:
    """표시가 없는 검사 제안 가운데 8주가 지난 것은 expired로 닫고 돌리지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    _known_card(paths)
    queue, runner = _runner(paths)
    old = queue.submit("convert", _proposal(at=NOW - dt.timedelta(days=57)))
    fresh = queue.submit("convert", _proposal(at=NOW - dt.timedelta(days=55)))
    assert [(item.number, item.state) for item in runner.expire(now=NOW)] == [(old, MarkState.EXPIRED)]
    outcomes = runner.run_once(lambda proposal: "ok", now=lambda: NOW, new_keys=lambda proposal: 1)
    assert [(item.number, item.state) for item in outcomes] == [(fresh, "done")]


# ---- 밀림과 검사의 차례


def test_backlog_rules(paths: AgentPaths) -> None:
    """툴 60을 넘으면 변환이 멈추고 30 아래에서 다시, 카드 40을 넘으면 수집이 멈추고 20 아래에서 다시 돈다.
    4주보다 오래 기다린 카드는 닫을 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    settings = AgentSettings()
    assert [convert_paused(n, settings, paused=False) for n in (60, 61)] == [False, True]
    assert [convert_paused(n, settings, paused=True) for n in (30, 29)] == [True, False]
    assert [collect_paused(n, settings, paused=False) for n in (40, 41)] == [False, True]
    assert [collect_paused(n, settings, paused=True) for n in (20, 19)] == [True, False]
    store = CardStore(paths)
    store.create(_card("c-0000000000000001", at=NOW - dt.timedelta(days=29)))
    store.create(_card("c-0000000000000002", at=NOW - dt.timedelta(days=27)))
    store.create(_card("c-0000000000000003", CardStatus.NEEDS_DATA, at=NOW - dt.timedelta(days=90)))
    assert [card.card_id for card in overdue_cards(store.scan(), NOW, settings)] == ["c-0000000000000001"]


def _candidate(tool: str, evidence: str, formula: str, source: str, days: int) -> ScreeningCandidate:
    return ScreeningCandidate("convert", int(tool[1:]), tool, evidence, formula, source, NOW - dt.timedelta(days=days))


def test_screening_order() -> None:
    """근거의 질, 새로움, 기다린 날, 툴 ID의 차례이고 출처마다 한도를 넘는 것은 뒤로 미룬다. 같은 입력은 늘 같다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    screened = [frozenset({"ts_max", "close", "delay"})]
    assert novelty(frozenset({"ts_max", "close", "delay"}), screened) == 0.0
    assert novelty(frozenset({"volume"}), screened) == 1.0
    candidates = [
        _candidate("t1", "none_stated", "rank(volume)", "paper-a", 30),
        _candidate("t2", "korea_tested", "-ts_max(close / delay(close, 1) - 1, 20)", "list", 1),
        _candidate("t3", "korea_tested", "rank(volume / ts_mean(volume, 20))", "list", 2),
        _candidate("t4", "korea_tested", "rank(open - close)", "list", 9),
        _candidate("t5", "other_market_tested", "rank(high - low)", "paper-b", 5),
    ]
    order = screening_order(candidates, screened, per_source=2)
    assert [pick.candidate.tool_id for pick in order] == ["t3", "t4", "t5", "t1", "t2"]
    assert order[-1].deferred == "per_source" and order[0].deferred is None
    for _ in range(20):
        shuffled = random.sample(candidates, len(candidates))
        assert screening_order(shuffled, screened, per_source=2) == order
    used = screening_order(candidates, screened, per_source=2, source_used={"list": 2})
    assert [pick.candidate.tool_id for pick in used if pick.deferred] == ["t3", "t4", "t2"]


# ---- 평가 보기


def test_view_leaves_out_holdout_and_deployment(paths: AgentPaths) -> None:
    """홀드아웃·확인 장부·current_models·운용 시도 번호·policy_test.json·deploy.json의 이름과 값이 보기에 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    attempt = {
        "number": 7, "kind": "experiment", "status": "succeeded", "validation": {"adjusted_sharpe": 0.8},
        "holdout_seen": True, "holdout": {"evaluated": {"passed": True, "metrics": {"x": 424242}}},
        "multiple_testing": {"trial_count": 300, "confirmation": {"passed": True}},
        "current_models": {"prediction": {"number": 7}}, "configured_allocation": 31337,
        "folds": [{"total_return": 0.1, "deploy": {"setting_id": "deadbeefcafe"}}],
        "ROBOFRAMEWORK_ALLOCATION_TRIAL": "31337", "policy_test.json": {"id": "x"},
    }
    screening = {"request_id": "r1", "candidates": [{"name": "a"}], "holdout_note": "h", "secret": 1}
    view = build_view(attempts=[attempt], screenings=[screening], links={CARD: ["t1"], "deploy": ["x"]},
                      created_at=NOW)
    text = json.dumps(view)
    for needle in ("holdout", "confirmation", "current_models", "configured_allocation", "ALLOCATION_TRIAL",
                   "policy_test", "deploy", "424242", "31337", "deadbeefcafe", "secret"):
        assert needle not in text
    assert view["attempts"][0]["validation"] == {"adjusted_sharpe": 0.8}
    assert view["attempts"][0]["multiple_testing"] == {"trial_count": 300}
    assert view["screenings"][0] == {"request_id": "r1", "candidates": [{"name": "a"}]}
    write_view(paths, "latest", view)
    assert json.loads((paths.views_dir / "latest.json").read_text())["format"] == "roboframework.agent-view"
    for name in ("deploy", "holdout_view", "../x"):
        with pytest.raises(ValueError):
            write_view(paths, name, view)
