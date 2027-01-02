"""공통 틀의 평가에서 돌려받은 고칠 점과 S69 기본값의 시험: 사람의 결정과 밀림, 깨진 표시, 출처마다의 상한,
제안 사이의 STOP, 카드 ID, 제안의 ID와 금지 칸, 심볼릭 링크 폴더와 같은 파일의 키 보관소, 뒤로 가는 시계,
계산 시간의 두 칸과 휴장일, 사람의 승인.

@doc: knowledge/semantic/design/EngineAgents.md#139-시험
"""

import datetime as dt
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from roboframework.agents import (
    AgentPaths,
    AgentRefused,
    AgentRunner,
    AgentSettings,
    CardStatus,
    CardStore,
    Choice,
    Decision,
    Proposal,
    ProposalKind,
    ProposalQueue,
    ProposalRunner,
    check_agent_key_store,
    collect_paused,
    new_card_record,
    overdue_cards,
    prepare_folders,
    waiting_cards,
)
from roboframework.agents.backlog import code_waiting_cards, formula_waiting_cards, takeable_cards
from roboframework.agents.compute import compute_hours, is_market_day, read_holidays
from roboframework.agents.proposals import MarkState, proposal_from_record, refusal

NOW = dt.datetime(2027, 1, 6, 19, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))  # 2027-W01 수요일
TOOL = "a" * 64


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """시험마다 새 에이전트 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    result = AgentPaths(tmp_path / "agents")
    prepare_folders(result)
    return result


def _ready(store: CardStore, number: int, at: dt.datetime = NOW) -> str:
    card_id = f"c-{number:016x}"
    store.create(new_card_record(card_id, CardStatus.READY, at, "collect", {"title": f"생각 {number}"}))
    return card_id


def _screening(alphas: int = 1, *, at: dt.datetime = NOW, **extra) -> Proposal:
    file = {"format": "roboframework.screening", "format_version": 1, "alphas": [{"n": n} for n in range(alphas)],
            "target": {}, "make_pairs": False, **extra}
    return Proposal(kind=ProposalKind.SCREENING, file=file, reason="검사", proposed_by="agent.convert",
                    submitted_at=at, tool_ids=(TOOL,))


def _experiment(**extra) -> Proposal:
    file = {"format": "x", "training_days": 504, "target": {"name": "forward_return", "params": {"horizon_days": 20}},
            **extra}
    return Proposal(kind=ProposalKind.EXPERIMENT, file=file, reason="실험",
                    proposed_by="agent.model", submitted_at=NOW)


def _keys(proposal: Proposal) -> int:
    return len(proposal.file.get("alphas", []))


def test_rejected_cards_do_not_block_collecting(paths: AgentPaths) -> None:
    """사람이 거절하거나 미룬 카드, 결정이 깨진 카드는 기다리는 카드가 아니다. 거절한 45개가 있어도 수집은 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    old = NOW - dt.timedelta(days=40)
    for number in range(45):
        store.write_decision(Decision(_ready(store, number, old), Choice.REJECT, NOW))
    store.write_decision(Decision(_ready(store, 100, old), Choice.HOLD, NOW))
    broken = _ready(store, 101, old)
    (paths.decisions_dir / f"{broken}.json").write_text("{broken")
    approved = _ready(store, 102, old)
    store.write_decision(Decision(approved, Choice.APPROVE, NOW))
    fresh = _ready(store, 103)
    scan = store.scan()
    assert scan.broken_decisions == (broken,)
    assert {card.card_id for card in waiting_cards(scan)} == {approved, fresh}
    assert not collect_paused(len(waiting_cards(scan)), AgentSettings(), paused=False)
    assert [card.card_id for card in overdue_cards(scan, NOW, AgentSettings())] == [approved]


def test_card_named_by_another_file_is_broken(paths: AgentPaths) -> None:
    """카드 파일의 card_id가 파일 이름과 다르면 깨진 것이고 scan이 건너뛴다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    card_id = _ready(store, 1)
    other = paths.cards_dir / "c-00000000000000ff.json"
    other.write_text((paths.cards_dir / f"{card_id}.json").read_text())
    scan = store.scan()
    assert [card.card_id for card in scan.cards] == [card_id] and scan.broken == (other.name,)


def test_broken_mark_closes_only_that_proposal(paths: AgentPaths) -> None:
    """깨진 표시는 그 제안만 돌리지 않고 broken_mark로 알린다. 다른 제안은 돌고, 깨진 표시도 이번 주 상한에 든다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings(weekly_new_candidates=10))
    first = queue.submit("convert", _screening(4))
    mark_file = paths.proposals_dir("convert") / f"{first:06d}.mark.json"
    mark_file.write_text('{"format": "x"}')
    os.utime(mark_file, (NOW.timestamp(), NOW.timestamp()))  # 표시를 고친 때가 이번 주
    second = queue.submit("convert", _screening(5))
    third = queue.submit("convert", _screening(3))
    ran: list[int] = []
    outcomes = runner.run_once(lambda proposal: ran.append(_keys(proposal)) or "ok", now=lambda: NOW,
                               new_keys=_keys)
    states = {item.number: (item.state, item.reason) for item in outcomes}
    assert states[first][0] == "broken_mark"
    assert states[second] == ("done", "ok") and states[third] == ("skipped", "weekly_cap")
    assert ran == [5] and mark_file.read_text() == '{"format": "x"}'
    assert queue.week_usage(NOW).new_candidates == 9
    changed = queue.mark("convert", second)
    changed["new_keys"] = "many"
    (paths.proposals_dir("convert") / f"{second:06d}.mark.json").write_text(json.dumps(changed))
    assert set(queue.broken_marks()) == {("convert", first), ("convert", second)}


def test_per_source_cap_is_enforced(paths: AgentPaths) -> None:
    """출처마다 한 주 10개를 넘는 검사는 per_source_cap으로 건너뛰고 다음 주에 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings())
    first = queue.submit("convert", _screening(8))
    second = queue.submit("convert", _screening(4))
    other = queue.submit("convert", _screening(4, at=NOW + dt.timedelta(seconds=1)))

    def source_of(proposal: Proposal) -> dict[str, int]:
        return {"paper-b": 4} if proposal.submitted_at > NOW else {"paper-a": _keys(proposal)}

    outcomes = runner.run_once(lambda proposal: "ok", now=lambda: NOW, new_keys=_keys, sources=source_of)
    assert [(item.number, item.state, item.reason) for item in outcomes] == [
        (first, "done", "ok"), (second, "skipped", "per_source_cap"), (other, "done", "ok")]
    assert queue.week_usage(NOW).per_source == {"paper-a": 8, "paper-b": 4}
    later = runner.run_once(lambda proposal: "ok", now=lambda: NOW + dt.timedelta(days=7), new_keys=_keys,
                            sources=source_of)
    assert [(item.number, item.state) for item in later] == [(second, "done")]


def test_stop_is_checked_before_every_proposal(paths: AgentPaths) -> None:
    """제안 사이에 STOP이 생기면 다음 제안을 돌리지 않는다. 이어서 하는 started 제안도 STOP 앞에서 멈춘다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings())
    first = queue.submit("convert", _screening())
    second = queue.submit("convert", _screening())

    def stop_after(proposal: Proposal) -> str:
        paths.stop_file.touch()
        return "ok"

    outcomes = runner.run_once(stop_after, now=lambda: NOW, new_keys=_keys)
    assert [(item.number, item.state) for item in outcomes] == [(first, "done")]
    queue.write_mark("convert", second, "started", at=NOW, kind="screening", new_keys=1)
    called: list[int] = []
    assert runner.run_once(lambda proposal: called.append(1) or "ok", now=lambda: NOW, new_keys=_keys) == ()
    assert called == [] and queue.mark("convert", second)["state"] == "started"
    paths.stop_file.unlink()
    assert [item.state for item in runner.run_once(lambda proposal: "ok", now=lambda: NOW,
                                                   new_keys=_keys)] == ["done"]


def test_proposal_ids_and_forbidden_fields() -> None:
    """카드 ID는 c-와 16진수 16자, 툴 ID는 SHA-256, parent는 -로 시작하거나 ..를 담을 수 없다.
    파일에 early_start나 폴더·기록의 자리가 있으면 forbidden_field로 돌리지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    record = _screening().to_record()
    for name, value in (("card_ids", ["c-1"]), ("card_ids", ["../x"]), ("tool_ids", ["abc"]),
                        ("tool_ids", ["A" * 64]), ("parent", "-rf"), ("parent", "a..b"), ("parent", "a/b")):
        with pytest.raises(ValueError):
            proposal_from_record({**record, name: value})
    assert proposal_from_record({**record, "parent": "attempt-12", "card_ids": ["c-0123456789abcdef"]}).parent
    assert refusal(_screening()) is None
    for extra in ({"early_start": True}, {"settings": {"journal_dir": "/x"}}, {"data_path": "/x"},
                  {"target": {"holdout_ledger": "/x"}}, {"steps": [{"output_folder": "/x"}]},
                  {"EarlyStart": True}, {"early-start": "2020-01-01"}, {"holdout": {"days": 30}},
                  {"confirm": True}, {"runConfirmation": 1}, {"outDir": "x"}, {"datapath": "x"},
                  {"model": {"where": "/srv/journal"}}, {"model": {"where": "../../x"}},
                  {"model": {"where": "~/x"}}, {"model": {"where": "C:\\x"}}, {"policy_test": {}},
                  {"model": {"names": ["a/../../b"]}}):
        assert refusal(_experiment(**extra)) == "forbidden_field", extra
    assert refusal(_experiment(model={"days": 20, "direction": "higher", "name": "a/b"})) is None
    assert refusal(_screening(extra_key=1)) == "forbidden_field"


def test_symlinked_folders_are_refused(paths: AgentPaths, tmp_path: Path) -> None:
    """에이전트 폴더 아래 폴더가 심볼릭 링크면 실행기도 제안 실행기도 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    (paths.root / "cards").rmdir()
    (paths.root / "cards").symlink_to(outside)

    class Task:
        agent = "collect"
        prompt_sha256 = schema_sha256 = "x"

    with pytest.raises(AgentRefused, match="symbolic link"):
        AgentRunner(paths, AgentSettings(), None, clock=lambda: NOW).run(Task())
    with pytest.raises(AgentRefused, match="symbolic link"):
        prepare_folders(paths)
    (paths.root / "cards").unlink()
    (paths.root / "cards").mkdir()
    folder = paths.proposals_dir("convert")
    folder.parent.mkdir(exist_ok=True)
    if folder.exists():
        folder.rmdir()
    folder.symlink_to(outside)
    with pytest.raises(AgentRefused, match="symbolic link"):
        ProposalRunner(ProposalQueue(paths), AgentSettings()).run_once(lambda proposal: "ok", now=lambda: NOW,
                                                                       new_keys=_keys)


def test_hard_linked_key_store_is_refused(tmp_path: Path) -> None:
    """에이전트 키 보관소가 원래 보관소의 하드 링크(경로는 달라도 같은 inode)면 거부한다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    home = tmp_path / "home"
    main = home / ".local" / "share" / "roboframework" / "secrets.json"
    main.parent.mkdir(parents=True)
    main.write_text(json.dumps({"version": 1, "key_id": "main", "entries": {"A": {"nonce": "n", "ciphertext": "c"}}}))
    main.chmod(0o600)
    key = tmp_path / "agents.key"
    key.write_text("k")
    key.chmod(0o600)
    link = tmp_path / "elsewhere.json"
    os.link(main, link)
    environ = {"HOME": str(home), "XDG_DATA_HOME": str(home / ".local" / "share"),
               "XDG_CONFIG_HOME": str(home / ".config"), "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE": str(key),
               "ROBOFRAMEWORK_AGENTS_SECRETS_FILE": str(link)}
    with pytest.raises(AgentRefused, match="main secret store"):
        check_agent_key_store(environ, allowed_names={"A"})


def test_clock_going_back_does_not_reopen_a_week(paths: AgentPaths) -> None:
    """시계가 한 주 뒤로 가도 본 가장 늦은 시각의 주로 센다. 그래서 이번 주 상한을 다시 쓰지 못한다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings(weekly_runs=1))
    queue.submit("model", _experiment())
    queue.submit("model", _experiment())
    first = runner.run_once(lambda proposal: "ok", now=lambda: NOW, new_keys=_keys)
    assert [item.state for item in first] == ["done", "skipped"]
    back = runner.run_once(lambda proposal: "ok", now=lambda: NOW - dt.timedelta(hours=20), new_keys=_keys)
    assert [(item.state, item.reason) for item in back] == [("skipped", "weekly_cap")]
    # 하루 넘게 뒤로 가면 앞선 표시는 사람에게 남기되 지금의 주에 세어 상한을 다시 쓰지 못한다.
    far = runner.run_once(lambda proposal: "ok", now=lambda: NOW - dt.timedelta(days=7), new_keys=_keys)
    assert [(item.state, item.reason) for item in far] == [("broken_mark", "left for a person"),
                                                           ("skipped", "weekly_cap")]
    assert queue.mark("model", 1)["week"] == "2027-W01"


def test_compute_hours_follow_market_days(tmp_path: Path) -> None:
    """개장일 밤은 4시간, 휴장일(주말과 휴장일 파일의 날)은 12시간. 그해를 모르면 짧은 쪽이다. 휴장일 파일은
    매매·목표 서비스가 읽는 것과 같게 읽는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    path = tmp_path / "holidays.json"
    path.write_text(json.dumps({"_note": "지어낸 휴장일", "2027": {"holidays": ["2027-01-01", "2027-02-08"]},
                                "2026": ["2026-12-31"]}))
    holidays = read_holidays(path)
    from roboframework.experiments.trading_days import read_market_holidays

    assert dict(read_market_holidays(path).years) == dict(holidays)
    settings = AgentSettings()
    assert compute_hours(dt.date(2027, 1, 6), holidays, settings) == 4.0
    assert compute_hours(dt.date(2027, 1, 1), holidays, settings) == 12.0
    assert compute_hours(dt.date(2027, 1, 9), holidays, settings) == 12.0
    assert is_market_day(dt.date(2030, 1, 7), holidays) is None
    assert compute_hours(dt.date(2030, 1, 7), holidays, settings) == 4.0
    for text in ("[]", '{"27": []}', '{"2027": ["2026-01-01"]}', '{"2027": ["x"]}'):
        path.write_text(text)
        with pytest.raises(ValueError):
            read_holidays(path)


def test_cards_are_automatic_but_people_still_win(paths: AgentPaths) -> None:
    """처음 값은 사람의 승인 없이 변환이 집는다. 그래도 거절과 보류는 언제든 듣는다. first_weeks는 4주 동안만.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    settings = AgentSettings()
    assert settings.approval_needed(NOW, NOW) is False
    store = CardStore(paths)
    free = _ready(store, 1)
    assert store.take(free, at=NOW, by="convert", approval_needed=settings.approval_needed(NOW, NOW))
    rejected = _ready(store, 2)
    store.write_decision(Decision(rejected, Choice.REJECT, NOW))
    assert not store.take(rejected, at=NOW, by="convert", approval_needed=False)
    weeks = AgentSettings(human_approval="first_weeks")
    assert weeks.approval_needed(NOW, NOW + dt.timedelta(weeks=3)) is True
    assert weeks.approval_needed(NOW, NOW + dt.timedelta(weeks=4)) is False
    assert AgentSettings(human_approval="always").approval_needed(NOW, NOW + dt.timedelta(weeks=99)) is True


def test_marks_from_the_future_are_left_for_a_person(paths: AgentPaths) -> None:
    """지금보다 하루 넘게 앞선 표시는 본 가장 늦은 시각에 넣지 않고 사람에게 남긴다. 시계가 한 달 앞으로 튀었다
    돌아와도 다른 제안은 지금의 주로 돈다. 하루 안의 앞섬은 믿는다(본 가장 늦은 시각).

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings(weekly_runs=3))
    for _ in range(3):
        queue.submit("model", _experiment())
    jumped = NOW + dt.timedelta(days=30)
    first = runner.run_once(lambda proposal: "ok", now=lambda: jumped, new_keys=_keys, limit=1)
    assert [item.state for item in first] == ["done"]
    assert queue.latest_at(NOW) is None and queue.latest_at() == jumped
    assert queue.broken_marks(NOW) == (("model", 1),) and queue.broken_marks() == ()
    back = runner.run_once(lambda proposal: "ok", now=lambda: NOW, new_keys=_keys)
    assert [(item.state, item.reason) for item in back] == [("broken_mark", "left for a person"), ("done", "ok"),
                                                            ("done", "ok")]
    assert queue.mark("model", 2)["week"] == "2027-W01" and queue.mark("model", 2)["at"] == NOW.isoformat()
    assert queue.week_usage(NOW).runs == 3  # 앞선 표시도 지금의 주에 셈
    # 표시의 시각이 하루 안에서 앞서면 그 시각을 믿어 그보다 앞으로 세지 않는다.
    queue.submit("model", _experiment())
    queue.write_mark("model", 4, MarkState.REFUSED, at=NOW + dt.timedelta(hours=10), reason="x")
    assert queue.latest_at(NOW) == NOW + dt.timedelta(hours=10) and queue.broken_marks(NOW) == (("model", 1),)


def test_late_human_decisions_close_or_hold_proposals(paths: AgentPaths) -> None:
    """제안을 낸 뒤에 사람이 카드를 거절하면 돌리기 전에 refused(rejected_by_human)로 닫고, 보류하면 표시 없이
    미룬다. started로 남은 것도 같다. started 뒤에 닫은 것은 돌았을 수 있어 한 주의 셈에 남는다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    rejected, held, kept = _ready(store, 1), _ready(store, 2), _ready(store, 3)
    queue = ProposalQueue(paths)
    runner = ProposalRunner(queue, AgentSettings())
    for card_id in (rejected, held, kept):
        queue.submit("convert", replace(_screening(), card_ids=(card_id,)))
    store.write_decision(Decision(rejected, Choice.REJECT, NOW))
    store.write_decision(Decision(held, Choice.HOLD, NOW))
    ran: list[tuple[str, ...]] = []
    outcomes = runner.run_once(lambda proposal: ran.append(proposal.card_ids), now=lambda: NOW, new_keys=_keys)
    assert [(item.number, item.state, item.reason) for item in outcomes] == [
        (1, "refused", "rejected_by_human"), (2, "skipped", "held_by_human"), (3, "done", None)]
    assert ran == [(kept,)] and queue.mark("convert", 2) is None
    assert queue.mark("convert", 1)["was_started"] is False
    # started로 남은 제안(앞 실행이 죽음)의 카드를 사람이 거절하면 이어 하지 않는다.
    later = _ready(store, 4)
    queue.submit("convert", replace(_screening(), card_ids=(later,)))
    queue.write_mark("convert", 4, MarkState.STARTED, at=NOW, kind="screening", new_keys=1)
    store.write_decision(Decision(later, Choice.HOLD, NOW))
    again = runner.run_once(lambda proposal: ran.append(proposal.card_ids), now=lambda: NOW, new_keys=_keys)
    assert [(item.number, item.reason) for item in again] == [(4, "held_by_human"), (2, "held_by_human")]
    assert queue.mark("convert", 4)["state"] == "started"
    store.write_decision(Decision(later, Choice.REJECT, NOW))
    last = runner.run_once(lambda proposal: ran.append(proposal.card_ids), now=lambda: NOW, new_keys=_keys)
    assert (last[0].number, last[0].state, last[0].reason) == (4, "refused", "rejected_by_human")
    assert queue.mark("convert", 4)["was_started"] is True and ran == [(kept,)]
    assert queue.week_usage(NOW).new_candidates == 2


def test_code_cards_wait_outside_the_backlog(paths: AgentPaths) -> None:
    """식이 없는 ready 카드(code_needed)는 8단계 전에는 변환이 집지 않고, 수집의 밀림 40에 들지 않고 따로 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    for number in range(45):
        store.create(new_card_record(f"c-{number:016x}", CardStatus.READY, NOW, "collect",
                                     {"title": f"코드 {number}", "calculation": {"kind": "code_needed"}}))
    formula = _ready(store, 100)
    scan = store.scan()
    assert len(waiting_cards(scan)) == 46 and [card.card_id for card in formula_waiting_cards(scan)] == [formula]
    assert len(code_waiting_cards(scan)) == 45
    assert [card.card_id for card in takeable_cards(scan)] == [formula]
    assert len(takeable_cards(scan, code_tools=True)) == 46
    assert not collect_paused(len(formula_waiting_cards(scan)), AgentSettings(), paused=False)


def test_proposals_naming_unknown_cards_are_left_for_a_person(paths: AgentPaths) -> None:
    """없는 카드나 깨진 카드를 적은 제안은 돌리지 않고 표시 없이 사람에게 남긴다.

    @doc: knowledge/semantic/design/EngineAgents.md#139-시험
    """
    store = CardStore(paths)
    known = _ready(store, 1)
    broken = "c-" + "e" * 16
    (paths.cards_dir / f"{broken}.json").write_text("{")
    queue = ProposalQueue(paths)
    for card_id in ("c-" + "f" * 16, broken, known):
        queue.submit("convert", replace(_screening(), card_ids=(card_id,)))
    ran: list[tuple[str, ...]] = []
    outcomes = ProposalRunner(queue, AgentSettings()).run_once(
        lambda proposal: ran.append(proposal.card_ids), now=lambda: NOW, new_keys=_keys)
    assert [(item.number, item.state, item.reason) for item in outcomes] == [
        (1, "left_for_person", "unknown_card"), (2, "left_for_person", "broken_card"), (3, "done", None)]
    assert queue.mark("convert", 1) is None and queue.mark("convert", 2) is None and ran == [(known,)]
