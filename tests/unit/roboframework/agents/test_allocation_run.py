"""제안 실행기의 운용 시도(18.11) 시험: 가짜 `allocate` 명령을 쓰고, 진짜 명령은 S64의 표시를
보는 데까지만 부른다(학습의 바퀴는 돌리지 않는다).

@doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
"""

import datetime as dt
import fcntl
import importlib.util
import json
import os
import random
import subprocess
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.allocation_run import (
    ALLOCATION_RESULT_FIELDS,
    EXIT_PAUSED,
    RETRAIN_LOCK_NAME,
    round_seconds,
)
from roboframework.agents.errors import AgentFileError
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once
from roboframework.agents.proposals import (
    MAX_PAUSES,
    MarkState,
    Proposal,
    ProposalKind,
    ProposalQueue,
)
from roboframework.agents.trade_round import TRADE_GATE_FILE, child_dirs, gate_file

KST = dt.timezone(dt.timedelta(hours=9))
NIGHT = dt.datetime(2027, 1, 6, 21, 30, tzinfo=KST)  # 수요일, 개장일 밤의 창(01:00까지)
WINDOW_END = dt.datetime(2027, 1, 7, 1, 0, tzinfo=KST)


def _choice(strategy: str, slots: int | None = 20) -> dict:
    return {"format": "roboframework.portfolio-choice", "format_version": 1, "strategy": strategy,
            "parameters": {} if slots is None else {"slots": slots}, "settings": {}}


def _setting(rule: str = "inverse_volatility", values: Mapping[str, str] | None = None) -> dict:
    return {"format": "roboframework.allocation-setting", "format_version": 1, "rule": rule,
            "values": dict(values or ({"cash_share": "0"} if rule != "grpo" else {})),
            "portfolios": {"top": _choice("cost_aware_top_equal"), "low_volatility": _choice("low_volatility"),
                           "market_wide": _choice("market_wide", None)},
            "rebalance_days": 5, "settings_days": 20, "risk_aversion": 2.0, "seed": None}


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


@pytest.fixture
def places(tmp_path: Path) -> ExecutePlaces:
    """시세·기록·검사 기록·연구 설정의 자리와 숙제의 잠금 파일.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    for name in ("data", "research/journal", "research/screenings", "research/homework"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "research/homework/compute.lock").write_text("")
    (tmp_path / "settings.json").write_text("{}")
    return ExecutePlaces(tmp_path / "data", tmp_path / "research/journal", tmp_path / "research/screenings",
                         tmp_path / "settings.json")


class FakeAllocate:
    """`python -m roboframework.experiments allocate`를 흉내 낸다. 받은 인자를 남기고 운용 시도 기록에 적는다.
    `pause`면 결과 없이 EXIT_PAUSED로 멈추고, 같은 이유의 끝나지 않은 시도가 있으면 그것을 잇는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """

    def __init__(self, modes: Sequence[str] = ("ok",)) -> None:
        self.modes = list(modes)
        self.calls: list[list[str]] = []

    def __call__(self, argv, env, fds, deadline) -> ChildResult:
        argv = list(argv)
        self.calls.append(argv)
        assert argv[3] == "allocate"
        folder = Path(argv[argv.index("--allocation-dir") + 1])
        reason = argv[argv.index("--reason") + 1]
        setting = json.loads(Path(argv[5]).read_text())
        folder.mkdir(parents=True, exist_ok=True)
        entry = next((path for path in sorted(folder.iterdir())
                      if json.loads((path / "proposal.json").read_text())["reason"] == reason), None)
        if entry is None:
            entry = folder / f"{len(list(folder.iterdir())) + 1:06d}"
            entry.mkdir()
            (entry / "proposal.json").write_text(json.dumps({
                "reason": reason, "quarter": "2027Q1", "experiment_id": "a" * 64,
                "experiment": {"setting": setting, "predictions": {"number": int(argv[4])}}}))
        mode = self.modes.pop(0) if self.modes else "ok"
        if mode == "pause":
            return ChildResult(EXIT_PAUSED)
        (entry / "result.json").write_text(json.dumps({"status": "succeeded", "result": {"summary": {}}}))
        return ChildResult(0)


def _submit(paths: AgentPaths, setting: dict, prediction: int = 33) -> int:
    return ProposalQueue(paths).submit("trade", Proposal(
        kind=ProposalKind.ALLOCATION, file={"prediction": prediction, "setting": setting}, reason="near grpo",
        proposed_by="agent.trade", submitted_at=NIGHT - dt.timedelta(hours=1)))


def _execute(paths, places, runner, *, moment=NIGHT, on: bool = True, gate: Path | None = None):
    places = ExecutePlaces(places.data_dir, places.journal_dir, places.screening_dir, places.settings_file,
                           trade_gate_dir=gate)
    return execute_once(paths, AgentSettings(trade_agent=on), places, executor_env={"PATH": "/usr/bin"},
                        now=lambda: moment, holidays={}, runner=runner)


def test_off_leaves_allocation_proposals_as_before(paths: AgentPaths, places: ExecutePlaces) -> None:
    """설정 `[enable] trade_agent`가 꺼져 있으면 운용 시도 제안은 표시도 자식도 없이 그대로 남는다(앞과 같음).

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    number = _submit(paths, _setting())
    fake = FakeAllocate()
    report = _execute(paths, places, fake, on=False)
    assert report.reason == "idle" and fake.calls == [] and ProposalQueue(paths).mark("trade", number) is None


def test_simple_rule_runs_once_with_fixed_arguments(paths: AgentPaths, places: ExecutePlaces) -> None:
    """학습이 없는 운용 시도는 정해진 인자의 `allocate <예측 번호> <설정 파일>`로 한 번 돌고(`--stop-at` 없음),
    허락한 칸만 결과에 옮긴다. 다시 돌려도 자식을 다시 부르지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    number = _submit(paths, _setting())
    fake = FakeAllocate()
    _execute(paths, places, fake)
    argv = fake.calls[0]
    assert argv[3:5] == ["allocate", "33"] and "--stop-at" not in argv and "--early-start" not in argv
    assert argv[argv.index("--allocation-dir") + 1] == str(places.journal_dir.parent / "allocations")
    mark = ProposalQueue(paths).mark("trade", number)
    assert mark["state"] == MarkState.DONE and set(mark["result"]) == set(ALLOCATION_RESULT_FIELDS)
    assert mark["result"]["rule"] == "inverse_volatility" and "pauses" not in mark
    _execute(paths, places, fake)
    assert len(fake.calls) == 1


def test_training_is_refused_before_s64_and_too_long_is_refused(paths: AgentPaths, places: ExecutePlaces,
                                                               tmp_path: Path) -> None:
    """`grpo`는 S64의 때가 학습을 허락하지 않으면(표시 없음, 두 층 통과여도 표의 ID 전) 돌지 않고 `before_training`
    으로 닫힌다. 끝날 어림이 40시간을 넘으면 `too_long`이다. 둘 다 자식을 부르지 않고 한 주의 셈에 들지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    queue = ProposalQueue(paths)
    first = _submit(paths, _setting("grpo"))
    long = _submit(paths, _setting("grpo", {"rounds": "500"}))
    fake = FakeAllocate()
    _execute(paths, places, fake)
    gate_dir = tmp_path / "ledgers"
    gate_dir.mkdir()
    (gate_dir / TRADE_GATE_FILE).write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "checked_at": "2027-01-05T09:00:00+09:00",
        "layer1": {"passed": True, "evidence": "attempt 40"}, "layer2": {"passed": True, "evidence": "attempt 41"}}))
    third = _submit(paths, _setting("grpo", {"entropy": "0.02"}))
    _execute(paths, places, fake, gate=gate_dir)
    assert fake.calls == []
    assert [queue.mark("trade", n)["reason"] for n in (first, long, third)] == [
        "before_training", "too_long", "before_training"]
    assert queue.week_usage(NIGHT).allocations == 0


def test_grpo_pauses_at_the_window_end_and_resumes_next_window(paths: AgentPaths, places: ExecutePlaces,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """(학습을 허락한 것으로 바꿔) GRPO 시도는 `--stop-at <창의 끝>`으로 불리고, EXIT_PAUSED로 멈추면 표시가 started로
    남고 시도 수는 늘지 않으며 멈춘 수가 하나다. 다음 창에 같은 명령으로 이어 끝내고, 기록은 하나뿐이다. 한 걸음의
    어림은 한 바퀴다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    number = _submit(paths, _setting("grpo"))
    proposal = ProposalQueue(paths).pending(NIGHT)[0].proposal
    assert round_seconds(proposal) == pytest.approx(6.75 * 3600 / 150)
    fake = FakeAllocate(["pause", "ok"])
    _execute(paths, places, fake)
    argv = fake.calls[0]
    assert argv[argv.index("--stop-at") + 1] == WINDOW_END.isoformat()
    mark = ProposalQueue(paths).mark("trade", number)
    assert mark["state"] == MarkState.STARTED and mark["attempts"] == 0 and mark["pauses"] == 1
    assert mark["reason"].startswith("paused: window_end")
    _execute(paths, places, fake, moment=NIGHT + dt.timedelta(days=1))
    mark = ProposalQueue(paths).mark("trade", number)
    assert mark["state"] == MarkState.DONE and len(fake.calls) == 2 and mark["pauses"] == 1
    assert len(list((places.journal_dir.parent / "allocations").iterdir())) == 1
    assert ProposalQueue(paths).week_usage(NIGHT).allocations == 1


def _retrain_held(lock_path: Path) -> bool:
    probe = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(probe)
    return False


def test_retrain_lock_and_pause_cap(paths: AgentPaths, places: ExecutePlaces, monkeypatch: pytest.MonkeyPatch) -> None:
    """월 재학습이 잠금(`<기록 폴더>/../retrain/retrain.lock`)을 쥐고 있으면 새 운용 시도는 시작하지 않고(표시 없음),
    멈춰 둔 것은 자식을 부르지 않은 채 멈춘 수를 늘리지 않는다. 멈춘 수가 MAX_PAUSES에 이르면 다음에는 부르지 않고
    `failed`다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    lock_path = places.journal_dir.parent / "retrain" / RETRAIN_LOCK_NAME
    lock_path.parent.mkdir()
    lock_path.touch()
    held = os.open(lock_path, os.O_RDWR)
    fcntl.flock(held, fcntl.LOCK_EX)
    queue = ProposalQueue(paths)
    fresh = _submit(paths, _setting())
    paused = _submit(paths, _setting("grpo"))
    queue.write_mark("trade", paused, MarkState.STARTED, at=NIGHT, kind="allocation", pauses=MAX_PAUSES - 1)
    fake = FakeAllocate(["pause"])
    _execute(paths, places, fake)
    assert fake.calls == [] and queue.mark("trade", fresh) is None
    assert queue.mark("trade", paused)["pauses"] == MAX_PAUSES - 1 and queue.mark("trade", paused)["state"] == "started"
    os.close(held)
    _execute(paths, places, fake)  # 멈춘 것이 다시 멈추고, 새 제안(fresh)이 끝난다.
    assert len(fake.calls) == 2 and queue.mark("trade", paused)["pauses"] == MAX_PAUSES
    assert queue.mark("trade", paused)["state"] == "started" and queue.mark("trade", fresh)["state"] == "done"
    _execute(paths, places, fake, moment=NIGHT + dt.timedelta(days=1))
    assert len(fake.calls) == 2  # MAX_PAUSES에 이른 것은 부르지 않는다.
    assert queue.mark("trade", paused)["state"] == MarkState.FAILED
    assert queue.mark("trade", paused)["reason"] == "too_many_pauses"


def test_pause_is_counted_even_if_the_executor_dies(paths: AgentPaths, places: ExecutePlaces,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """운용 시도는 부르기 전에 멈춘 수를 미리 센다. 실행기가 자식을 도는 중에 죽어도 그 수가 남아, 죽음이 되풀이돼도
    MAX_PAUSES를 넘겨 돌지 않는다. 재학습의 잠금은 자식이 도는 동안에만 쥐고, 고르기만 하거나 끝난 뒤에는 쥐지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    lock_path = places.journal_dir.parent / "retrain" / RETRAIN_LOCK_NAME
    queue = ProposalQueue(paths)
    number = _submit(paths, _setting("grpo"))
    seen: list[bool] = []

    def dies(argv, env, fds, deadline):
        seen.append(_retrain_held(lock_path))
        raise KeyboardInterrupt  # 실행기가 죽음(예외로 잡히지 않음)

    for _ in range(MAX_PAUSES):
        with pytest.raises(KeyboardInterrupt):
            _execute(paths, places, dies)
        assert not _retrain_held(lock_path)
    assert seen == [True] * MAX_PAUSES
    assert queue.mark("trade", number)["pauses"] == MAX_PAUSES
    _execute(paths, places, dies)
    assert len(seen) == MAX_PAUSES and queue.mark("trade", number)["reason"] == "too_many_pauses"

    simple = _submit(paths, _setting(), prediction=34)
    fake = FakeAllocate()
    _execute(paths, places, fake)
    assert queue.mark("trade", simple)["state"] == MarkState.DONE and "pauses" not in queue.mark("trade", simple)
    assert not _retrain_held(lock_path)


def test_gate_folder_that_children_can_write_is_missing(tmp_path: Path) -> None:
    """표시의 폴더가 자식에게 준 폴더나 `TMPDIR`과 겹치면(그 안이거나 그것을 품음) 없는 것으로 본다. `HOME` 아래인
    것만으로는 막지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    agents = tmp_path / "agents"
    journal = tmp_path / "research" / "journal"
    temporary = tmp_path / "tmp"
    for folder in (agents, journal / "gate", temporary / "gate", tmp_path / "ledgers"):
        folder.mkdir(parents=True)
    environ = {"ROBOFRAMEWORK_JOURNAL_DIR": str(journal), "TMPDIR": str(temporary), "HOME": str(tmp_path),
               "ROBOFRAMEWORK_TRADE_GATE_DIR": str(tmp_path / "ledgers")}
    others = child_dirs(environ)
    assert journal in others and temporary in others and tmp_path not in others
    assert gate_file(journal / "gate", agents, others) is None
    assert gate_file(temporary / "gate", agents, others) is None
    assert gate_file(tmp_path / "research", agents, others) is None
    assert gate_file(tmp_path / "ledgers", agents, others) == tmp_path / "ledgers" / TRADE_GATE_FILE


def test_status_shows_what_the_trade_agent_did(paths: AgentPaths, places: ExecutePlaces, tmp_path: Path) -> None:
    """`agent_status`의 `trade`는 운용 시도 제안의 수와 상태, 거절의 까닭, 학습이 닫힌 까닭(층 관문은 통과 여부만,
    확인의 근거는 넣지 않음)을 보이고, `closed`는 창을 열지 못한 날을 까닭마다 모은다. 앞 칸은 그대로다. API의 자식은
    요청에 담긴 표시의 폴더를 쓰고, 자식이 쓸 수 있는 폴더와 겹치면 없는 것으로 본다.

    @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
    """
    from roboframework.agents.execute import CLOSED_FILE
    from roboframework.agents.journal import agent_status
    from roboframework.api.agents_worker import run_worker

    settings = AgentSettings(trade_agent=True)
    shown = agent_status(paths, settings, now=NIGHT)
    assert {"stopped", "cards", "week", "arxiv", "given_up", "spent"} <= set(shown)
    assert shown["trade"] == {"enabled": True, "training": {"open": False, "reason": "gate_missing",
                                                            "layer1": "unknown", "layer2": "unknown"},
                              "proposals": {"total": 0, "waiting": 0, "running": 0, "paused": 0,
                                            "left_for_person": 0, "pauses": 0, "done": 0, "broken": 0,
                                            "refused": {},
                                            "failed": {}, "expired": {}}}
    assert shown["closed"] == {}
    assert agent_status(paths, AgentSettings(), now=NIGHT)["trade"]["training"]["reason"] == "trade_agent_off"

    _submit(paths, _setting("grpo"))
    _submit(paths, _setting())
    _submit(paths, _setting("grpo", {"rounds": "500"}))
    gate_dir = tmp_path / "ledgers"
    gate_dir.mkdir()
    (gate_dir / TRADE_GATE_FILE).write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "checked_at": "2027-01-05T09:00:00+09:00",
        "layer1": {"passed": True, "evidence": "attempt 40, excess 0.031"},
        "layer2": {"passed": False, "evidence": "attempt 41"}}))
    _execute(paths, places, FakeAllocate(), gate=gate_dir)
    _submit(paths, _setting(), prediction=34)
    closed = paths.runs_dir("execute") / CLOSED_FILE
    closed.write_text("".join(json.dumps({"at": at, "reason": reason}) + "\n" for at, reason in (
        ("2027-01-04T22:00:00+09:00", "homework_wanted"), ("2027-01-05T22:00:00+09:00", "homework_wanted"),
        ("2027-01-05T23:00:00+09:00", "homework_wanted"), ("2026-12-01T22:00:00+09:00", "homework_lock_missing"),
        ("2027-01-03T22:00:00+09:00", "Traceback /home/x"), ("2027-01-04T21:00:00+09:00", None))))

    shown = agent_status(paths, settings, now=NIGHT, gate_dir=gate_dir)
    trade = shown["trade"]
    assert trade["proposals"] == {"total": 4, "waiting": 1, "running": 0, "paused": 0, "left_for_person": 0,
                                  "pauses": 0, "done": 1, "broken": 0, "refused": {"before_training": 1, "too_long": 1},
                                  "failed": {}, "expired": {}}
    assert trade["training"] == {"open": False, "reason": "layers_not_passed", "layer1": "passed",
                                 "layer2": "not_passed"}
    assert "evidence" not in json.dumps(trade) and "0.031" not in json.dumps(trade)
    assert shown["closed"] == {"homework_wanted": {"days": 2, "last_at": "2027-01-05T23:00:00+09:00"},
                               "other": {"days": 2, "last_at": "2027-01-04T21:00:00+09:00"}}

    # 자식은 지금 시계로 읽으므로 앞날의 `checked_at`을 깨진 것으로 본다. 지난 시각으로 다시 쓴다.
    gate = json.loads((gate_dir / TRADE_GATE_FILE).read_text())
    (gate_dir / TRADE_GATE_FILE).write_text(json.dumps({**gate, "checked_at": "2020-01-01T09:00:00+09:00"}))
    request = {"view": "status", "root": str(paths.root), "check_env": {}, "gate_dir": str(gate_dir)}
    result = run_worker(request)
    # 설정 파일이 없어 꺼짐이 기본이다. 층 관문은 그래도 읽어 보인다.
    assert result["ok"] is True and result["result"]["trade"]["training"] == {
        "open": False, "reason": "trade_agent_off", "layer1": "passed", "layer2": "not_passed"}
    hidden = run_worker({**request, "child_dirs": {"ROBOFRAMEWORK_JOURNAL_DIR": str(tmp_path)}})
    assert hidden["result"]["trade"]["training"]["layer1"] == "unknown"


def test_status_counts_broken_marks(paths: AgentPaths) -> None:
    """표시가 깨진 운용 시도 제안(음수 `pauses`, 읽을 수 없는 JSON, 앞날로 튄 시각)은 `broken`에만 세고 `total`에 든다.
    제안 파일까지 깨졌으면 세지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
    """
    from roboframework.agents.journal import agent_status

    queue = ProposalQueue(paths)
    negative, garbled, future, lost, good = (_submit(paths, _setting(), prediction=30 + item) for item in range(5))
    queue.write_mark("trade", negative, MarkState.STARTED, at=NIGHT, kind="allocation", pauses=-1)
    queue.write_mark("trade", future, MarkState.DONE, at=NIGHT + dt.timedelta(days=30), kind="allocation")
    queue.write_mark("trade", good, MarkState.STARTED, at=NIGHT, kind="allocation", pauses=2)
    folder = paths.proposals_dir("trade")
    (folder / f"{garbled:06d}.mark.json").write_text("{")
    (folder / f"{lost:06d}.mark.json").write_text("{")
    (folder / f"{lost:06d}.json").write_text("{")
    with pytest.raises(AgentFileError):
        queue.mark("trade", negative)

    counts = agent_status(paths, AgentSettings(trade_agent=True), now=NIGHT)["trade"]["proposals"]
    assert counts == {"total": 4, "waiting": 0, "running": 1, "paused": 0, "left_for_person": 0, "pauses": 2,
                      "done": 0, "broken": 3, "refused": {}, "failed": {}, "expired": {}}


def _small_market(folder: Path) -> None:
    from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
    from roboframework.storage import (
        AdjustedDailyBarStore,
        AdjustedDay,
        IndexCloseStore,
        RawDailyBarStore,
        SecurityGroupStore,
    )

    market = Market.KR
    generator = random.Random(1)
    days = [dt.date(2024, 1, 2) + dt.timedelta(days=offset) for offset in range(280)]
    items = [Instrument(market=market, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(10)]
    series: dict[Instrument, list[Bar]] = {}
    for item in items:
        price, series[item] = 100_000, []
        for day in days:
            price = round(price * (1 + generator.gauss(0, 0.02)))
            series[item].append(Bar(
                instrument=item, interval=BarInterval.DAY,
                start=dt.datetime.combine(day, dt.time(0), tzinfo=market.timezone), open=Decimal(price),
                high=Decimal(price), low=Decimal(price), close=Decimal(price), volume=Decimal(1000)))
    raw = RawDailyBarStore(folder)
    for offset, day in enumerate(days):
        raw.replace_day(market, day, [series[item][offset] for item in items], [],
                        listed_shares=dict.fromkeys(items, 1000))
    AdjustedDailyBarStore(folder).replace(market, {
        item: [AdjustedDay(day=day, bar=bar) for day, bar in zip(days, bars, strict=True)]
        for item, bars in series.items()})
    index = IndexCloseStore(folder)
    index.update(market, "KOSPI", dict.fromkeys(days, Decimal(2600)))
    index.update(market, "CD91", dict.fromkeys(days, Decimal("3.5")))
    SecurityGroupStore(folder).update(market, {item.symbol: "ST" for item in items})


def _tree_env() -> dict[str, str]:
    # 진짜 명령의 자식이 설치된 판이 아니라 지금 시험하는 나무의 코드를 쓰게 한다.
    import roboframework

    return {"PATH": "/usr/bin", "PYTHONPATH": str(Path(roboframework.__file__).parents[1])}


def _prediction(places: ExecutePlaces, folder: Path) -> None:
    # 진짜 `run`으로 작은 예측 시도 1을 만든다.
    from roboframework.allocation import RateCostModel
    from roboframework.backtest import ResearchSettings
    from roboframework.features import PartChoice
    from roboframework.models import Experiment, write_experiment

    zero = Decimal(0)
    places.settings_file.write_text(ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(100_000_000), gap_days=35, comparison_days=40, holding_count=3, tranche_count=2,
        calibrated_architectures=()).to_json(), encoding="utf-8")
    write_experiment(Experiment(
        training_days=30, validation_days=30, universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
        features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
        target=PartChoice("forward_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False})), folder / "experiment.json")
    subprocess.run([sys.executable, "-m", "roboframework.experiments", "run", str(folder / "experiment.json"),
                    "--data-dir", str(places.data_dir), "--journal-dir", str(places.journal_dir), "--settings",
                    str(places.settings_file), "--reason", "base", "--proposed-by", "user"],
                   env=_tree_env(), check=True, capture_output=True)


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_real_allocate_sees_the_gate_the_executor_passes(paths: AgentPaths, places: ExecutePlaces, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """(표의 ID가 든 것으로 바꿔) 실행기의 명령을 진짜 `allocate`에 준다. 표시가 있으면 S64의 검사를 지나 운용 시도를
    적고, 창이 지난 것으로 했으므로 바퀴 앞에서 3으로 멈춘다. 부르기 바로 앞에 표시가 사라지면 2로 끝나고 제안은 `refused`다:
    시도 수 0, 새것은 한 주의 셈에 들지 않고 멈춘 기록이 있던 것은 셈에 남는다. 표시의 폴더는 환경으로 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "TABLE_IDS_READY", True)
    _small_market(places.data_dir)
    _prediction(places, tmp_path)
    # 자식은 진짜 시계로 분기를 정하므로 같은 분기의 첫 수요일 밤을 쓴다.
    today = dt.datetime.now(KST)
    night = today.replace(month=(today.month - 1) // 3 * 3 + 1, day=1, hour=21, minute=30, second=0, microsecond=0)
    night += dt.timedelta(days=(2 - night.weekday()) % 7)
    gate_dir = tmp_path / "ledgers"
    gate_dir.mkdir()
    gate = gate_dir / TRADE_GATE_FILE
    layer = {"passed": True, "evidence": "x"}
    text = json.dumps({"format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
                       "checked_at": "2020-01-05T09:00:00+09:00"})
    codes: list[int] = []

    def real(argv, env, fds, deadline, *, lose_gate: bool = False) -> ChildResult:
        assert "ROBOFRAMEWORK_TRADE_GATE_DIR" not in env
        if lose_gate:
            gate.unlink()
        argv = list(argv)
        argv[argv.index("--stop-at") + 1] = "2020-01-01T00:00:00+09:00"  # 창이 지난 것으로 해 바퀴 앞에서 멈춘다.
        done = subprocess.run(argv, env={**env, **_tree_env()}, pass_fds=fds, capture_output=True, text=True)
        codes.append(done.returncode)
        assert done.returncode != 2 or "S64" in done.stderr, done.stderr
        return ChildResult(done.returncode, output=done.stdout)

    def losing(argv, env, fds, deadline) -> ChildResult:
        return real(argv, env, fds, deadline, lose_gate=True)

    def submit(entropy: str) -> int:
        values = {"group_size": "2", "rounds": "2", "episode_days": "10", "validation_days": "5",
                  "validation_starts": "1", "folds": "2", "entropy": entropy}
        return ProposalQueue(paths).submit("trade", Proposal(
            kind=ProposalKind.ALLOCATION, file={"prediction": 1, "setting": _setting("grpo", values)},
            reason="real", proposed_by="agent.trade", submitted_at=night - dt.timedelta(hours=1)))

    queue = ProposalQueue(paths)
    records = places.journal_dir.parent / "allocations"
    fresh = submit("0.01")
    gate.write_text(text)
    _execute(paths, places, losing, moment=night, gate=gate_dir)
    mark = queue.mark("trade", fresh)
    assert codes == [2] and (mark["state"], mark["reason"], mark["attempts"]) == ("refused", "before_training", 0)
    assert queue.week_usage(night).allocations == 0 and not list(records.glob("0*"))

    gate.write_text(text)
    paused = submit("0.02")
    _execute(paths, places, real, moment=night, gate=gate_dir)
    mark = queue.mark("trade", paused)
    assert codes == [2, EXIT_PAUSED] and (mark["state"], mark["attempts"], mark["pauses"]) == ("started", 0, 1)
    assert len(list(records.glob("0*"))) == 1

    _execute(paths, places, losing, moment=night + dt.timedelta(hours=1), gate=gate_dir)
    mark = queue.mark("trade", paused)
    assert codes[2:] == [2] and (mark["state"], mark["reason"], mark["attempts"]) == ("refused", "before_training", 0)
    assert queue.week_usage(night).allocations == 1


@pytest.mark.parametrize("problem", ["missing", "broken", "unreadable"])
def test_paused_training_without_a_readable_gate(paths: AgentPaths, places: ExecutePlaces, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch, problem: str) -> None:
    """멈춰 둔 `grpo`를 이을 때 표시가 없으면 자식 없이 `refused`다(시도 수 그대로, 한 주의 셈에 남음). 표시가 깨졌거나
    읽을 권한이 없으면 새것도 멈춘 것도 닫지 않고 쉬며 `gate_broken`으로 알리고, 학습이 없는 시도는 돌며, 표시가 돌아오면
    다시 잇는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round
    from roboframework.agents.journal import agent_status

    if problem == "unreadable" and os.geteuid() == 0:
        pytest.skip("root reads everything")
    monkeypatch.setattr(trade_round, "TABLE_IDS_READY", True)
    gate_dir = tmp_path / "ledgers"
    gate_dir.mkdir()
    gate = gate_dir / TRADE_GATE_FILE
    layer = {"passed": True, "evidence": "x"}
    text = json.dumps({"format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
                       "checked_at": "2027-01-05T09:00:00+09:00"})
    gate.write_text(text)
    queue = ProposalQueue(paths)
    paused = _submit(paths, _setting("grpo"))
    fake = FakeAllocate(["pause"])
    _execute(paths, places, fake, gate=gate_dir)
    assert queue.mark("trade", paused)["pauses"] == 1 and len(fake.calls) == 1

    fresh = _submit(paths, _setting("grpo", {"entropy": "0.02"}))
    simple = _submit(paths, _setting())
    later = NIGHT + dt.timedelta(hours=1)
    if problem == "missing":
        gate.unlink()
    elif problem == "broken":
        gate.write_text("{")
    else:
        gate_dir.chmod(0)
    try:
        report = _execute(paths, places, fake, moment=later, gate=gate_dir)
        shown = agent_status(paths, AgentSettings(trade_agent=True), now=later, gate_dir=gate_dir)["trade"]
    finally:
        gate_dir.chmod(0o700)
    mark = queue.mark("trade", paused)
    assert len(fake.calls) == 2 and queue.mark("trade", simple)["state"] == MarkState.DONE
    assert (mark["attempts"], mark["pauses"]) == (0, 1) and queue.week_usage(NIGHT).allocations == 2
    if problem == "missing":
        assert (mark["state"], mark["reason"]) == ("refused", "before_training")
        assert queue.mark("trade", fresh)["state"] == MarkState.REFUSED
        return
    assert (mark["state"], mark["reason"]) == ("started", "paused: gate_broken")
    assert queue.mark("trade", fresh) is None and shown["training"]["reason"] == "gate_broken"
    assert ("skipped", "gate_broken") in {(item.state, item.reason) for item in report.outcomes if item.number == fresh}
    gate.write_text(text)
    _execute(paths, places, fake, moment=later, gate=gate_dir)
    assert {queue.mark("trade", number)["state"] for number in (paused, fresh)} == {"done"}


@pytest.mark.parametrize("code", [1, 2])
def test_failure_after_a_pause_is_counted_once_a_run(paths: AgentPaths, places: ExecutePlaces,
                                                     monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """멈춘 `grpo`가 표시와 관계없는 1이나 2로 끝나면 실행 한 번에 자식을 한 번만 부르고 시도 수를 세어, 세 번째에
    `failed`로 닫는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    queue = ProposalQueue(paths)
    number = _submit(paths, _setting("grpo"))
    _execute(paths, places, FakeAllocate(["pause"]))
    calls = []

    def fails(argv, env, fds, deadline) -> ChildResult:
        calls.append(argv)
        return ChildResult(code)

    for run in range(1, 5):
        _execute(paths, places, fails, moment=NIGHT + dt.timedelta(hours=run / 2))
        mark = queue.mark("trade", number)
        assert (len(calls), mark["attempts"], mark["pauses"]) == (min(run, 3), min(run, 3), 1)
        assert mark["state"] == ("started" if run < 3 else "failed")
    assert queue.week_usage(NIGHT).allocations == 1  # 멈춘 적이 있어 닫혀도 셈에 남는다.


@pytest.mark.parametrize("changed", ["settings_changed", "quarter_changed"])
def test_paused_training_that_cannot_continue_is_closed(paths: AgentPaths, places: ExecutePlaces,
                                                        monkeypatch: pytest.MonkeyPatch, changed: str) -> None:
    """멈춘 사이 연구 설정이나 분기가 바뀌면 `allocate`가 그 기록을 잇지 못하므로 자식 없이 까닭과 함께 `failed`다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round
    from roboframework.allocation import RateCostModel
    from roboframework.backtest import ResearchSettings

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    number = _submit(paths, _setting("grpo"))
    fake = FakeAllocate(["pause"])
    _execute(paths, places, fake)
    moment = NIGHT + dt.timedelta(hours=1)
    if changed == "settings_changed":
        zero = Decimal(0)
        places.settings_file.write_text(ResearchSettings(
            cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
            initial_cash=Decimal(100_000_000), calibrated_architectures=()).to_json(), encoding="utf-8")
        record = places.journal_dir.parent / "allocations" / "000001" / "proposal.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "settings_id": "b" * 64}))
    else:
        moment = dt.datetime(2027, 4, 7, 21, 30, tzinfo=KST)
    _execute(paths, places, fake, moment=moment)
    mark = ProposalQueue(paths).mark("trade", number)
    assert len(fake.calls) == 1 and (mark["state"], mark["reason"]) == ("failed", changed)


def test_continuing_a_closed_proposals_record_is_a_pause(paths: AgentPaths, places: ExecutePlaces,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """`allocate`가 닫힌 제안의 멈춘 기록을 이으면 새 제안의 지문은 기록에 없다. 그래도 3은 실패가 아니라 멈춤이고,
    그 뒤 표시가 없어 닫히면 한 주의 셈에 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1811-운용-시도의-실행단계-3
    """
    from roboframework.agents import trade_round

    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: True)
    queue = ProposalQueue(paths)
    number = _submit(paths, _setting("grpo"))
    calls = []

    def pauses(argv, env, fds, deadline) -> ChildResult:
        calls.append(argv)
        return ChildResult(EXIT_PAUSED)

    for run in range(1, 5):
        _execute(paths, places, pauses, moment=NIGHT + dt.timedelta(hours=run / 2))
        mark = queue.mark("trade", number)
        assert (len(calls), mark["state"], mark["attempts"], mark["pauses"]) == (run, "started", 0, run)
    monkeypatch.setattr(trade_round, "training_allowed", lambda phase: False)
    _execute(paths, places, pauses, moment=NIGHT + dt.timedelta(hours=3))
    assert len(calls) == 4 and queue.mark("trade", number)["state"] == "refused"
    assert queue.week_usage(NIGHT).allocations == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("mode", [0o000, 0o500])
def test_round_survives_a_gate_folder_without_permission(paths: AgentPaths, tmp_path: Path, mode: int) -> None:
    """표시의 폴더를 보거나 쓸 권한이 없으면 트레이딩 회차는 죽지 않고 `gate_broken`으로 건너뛴다(LLM도 학습도 없음).
    상태도 같게 보이고, 꺼져 있으면 `off`가 먼저다.

    @doc: knowledge/semantic/design/EngineAgents.md#189-운용-에이전트의-코드
    """
    from roboframework.agents.journal import agent_status
    from roboframework.agents.trade_round import SKIPPED_FILE, trade_round

    gate_dir = tmp_path / "ledgers"
    gate_dir.mkdir()
    layer = {"passed": False, "evidence": ""}
    (gate_dir / TRADE_GATE_FILE).write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
        "checked_at": "2027-01-05T09:00:00+09:00"}))
    gate_dir.chmod(mode)
    try:
        found = trade_round(paths, enabled=True, gate_dir=gate_dir, table_finished_on=None, now=NIGHT,
                            calls_this_week=0, call_agent=lambda phase: pytest.fail("called"))
        off = trade_round(paths, enabled=False, gate_dir=gate_dir, table_finished_on=None, now=NIGHT,
                          calls_this_week=0, call_agent=lambda phase: pytest.fail("called"))
        shown = [agent_status(paths, AgentSettings(trade_agent=on), now=NIGHT, gate_dir=gate_dir)["trade"]
                 for on in (True, False)]
    finally:
        gate_dir.chmod(0o700)
    assert found == {"skipped": "gate_broken", "phase": "skip", "training": False}
    assert [item["training"]["reason"] for item in shown] == ["gate_broken", "trade_agent_off"]
    assert off["skipped"] == "off"
    assert "gate_broken" in (paths.runs_dir("trade") / SKIPPED_FILE).read_text()
