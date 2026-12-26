"""보기(5단계, 8.1): 카드의 목록과 일지, 원문, 실행 기록, 에이전트의 상태. 이미 있는 기록에서 모으고 아무것도
바꾸지 않는다(폴더도 만들지 않는다). 돌려주는 것은 JSON으로 쓸 수 있는 dict이고 명령줄과 엔진 API가 같은 것을 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
"""

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.agents.backlog import code_waiting_cards, formula_waiting_cards
from roboframework.agents.cards import Card, CardStatus, CardStore
from roboframework.agents.errors import AgentFileError
from roboframework.agents.fetch import paper_file, paper_record, read_start, read_state
from roboframework.agents.files import read_json, read_lines
from roboframework.agents.paths import AGENT_NAMES, AgentPaths, check_folders
from roboframework.agents.proposals import (
    PROPOSAL_MAX_BYTES,
    PROPOSING_AGENTS,
    ProposalKind,
    ProposalQueue,
    proposal_from_record,
)
from roboframework.agents.runner import given_up_items, revived_broken
from roboframework.agents.settings import AgentSettings

# 결정의 이력 파일의 끝(`control/decisions/<카드 ID>.log.jsonl`).
# @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
DECISION_LOG_SUFFIX = ".log.jsonl"
_RECORD_MAX_BYTES = 4 * 1024 * 1024
_RUN = re.compile(r"[0-9]{6}")
_PROPOSAL = re.compile(r"([0-9]{6})\.json")


def list_cards(paths: AgentPaths, *, status: str | None = None, since: dt.datetime | None = None) -> dict[str, Any]:
    """카드의 목록: 사람의 결정을 반영한 상태(`status`)와 파일의 상태(`stored_status`), 제목, 분류, 출처, 판정,
    지금 상태가 된 때. status를 주면 그 상태(결정을 반영한 것)만, since를 주면 그 뒤에 지금 상태가 된 것만이다.
    깨진 카드 파일은 `broken`에 이름만 담는다.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    if status is not None:
        CardStatus(status)
    scan = CardStore(paths).scan()
    rows = []
    for card in scan.cards:
        effective = scan.status_of(card)
        if status is not None and effective != status:
            continue
        if since is not None and card.since < since:
            continue
        record = card.record
        rows.append({"card_id": card.card_id, "status": str(effective), "stored_status": str(card.status),
                     "title": record.get("title"), "category": record.get("category"),
                     "source": _source_short(record), "since": card.since.isoformat(),
                     "created_at": card.history[0].at.isoformat(),
                     "feasibility": (record.get("feasibility") or {}).get("verdict"),
                     "overlap": (record.get("overlap") or {}).get("verdict")})
    return {"count": len(rows), "cards": rows, "broken": list(scan.broken),
            "broken_decisions": list(scan.broken_decisions)}


def card_journal(paths: AgentPaths, card_id: str) -> dict[str, Any] | None:
    """카드 하나의 일지(8.1): 출처, 식, 상태의 흐름, 사람의 결정과 그 이력, 그 카드를 적은 제안과 처리 상태,
    그 카드를 만든 실행과 쓴 비용. 없으면 None, 카드 파일이 깨졌으면 AgentFileError, ID가 틀리면 ValueError, 폴더가
    심볼릭 링크면 AgentRefused다.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    check_folders(paths)
    store = CardStore(paths)
    card = store.read(card_id)
    if card is None:
        return None
    record = card.record
    try:
        decision = store.decision(card_id)
        decision_view: Any = None if decision is None else {
            "choice": str(decision.choice), "at": decision.at.isoformat(), "note": decision.note}
        broken_decision = False
    except AgentFileError:
        decision, decision_view, broken_decision = None, None, True
    from roboframework.agents.cards import effective_status

    status = CardStatus.HELD if broken_decision else effective_status(card.status, decision)
    runs, cost = _card_runs(paths, card)
    return {
        "card_id": card.card_id, "status": str(status), "stored_status": str(card.status),
        "title": record.get("title"), "idea": record.get("idea"), "category": record.get("category"),
        "data_needed": record.get("data_needed"), "source": record.get("source"),
        "calculation": record.get("calculation"), "horizon_days": record.get("horizon_days"),
        "direction": record.get("direction"), "direction_written": record.get("direction_written"),
        "evidence": record.get("evidence"), "feasibility": record.get("feasibility"),
        "overlap": record.get("overlap"), "created_by": record.get("created_by"),
        "history": [{"at": entry.at.isoformat(), "status": str(entry.status), "by": entry.by,
                     "reason": _history_reason(card, index)} for index, entry in enumerate(card.history)],
        "decision": decision_view, "decision_broken": broken_decision,
        "decision_log": _decision_log(paths, card_id, decision_view),
        "proposals": _card_proposals(paths, card_id),
        "runs": runs, "cost": cost, "raw": _raw_place(paths, card),
    }


def card_raw(paths: AgentPaths, card_id: str) -> dict[str, Any] | None:
    """카드의 받은 원문. arXiv 카드는 남긴 논문 파일의 제목과 요약, 공개 알파 목록의 카드는 원문이 저장소의 목록이라
    글 없이 그 자리만 준다. 원문에는 지시 흉내가 섞일 수 있으므로 화면과 텔레그램에 내보내지 않는다(명령줄만).
    카드가 없으면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    card = CardStore(paths).read(card_id)
    if card is None:
        return None
    place = _raw_place(paths, card)
    text = None
    if place["kind"] == "arxiv" and place["file"] is not None:
        try:
            record = paper_record(paths.root / place["file"])
            text = f"{record['title']}\n\n{record['summary']}"
        except (AgentFileError, KeyError, ValueError):
            text = None
    return {**place, "text": text}


def list_runs(paths: AgentPaths, agent: str) -> dict[str, Any]:
    """그 실행기의 실행 목록(번호 차례): 번호, 시작한 때, 끝난 까닭(없으면 멈춘 실행), 상태마다의 수, 걸린 초.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    rows = [_run_summary(paths, agent, number) for number in _run_numbers(paths, agent)]
    return {"agent": agent, "count": len(rows), "runs": rows}


def show_run(paths: AgentPaths, agent: str, number: int) -> dict[str, Any] | None:
    """실행 하나: 요약, 할 일마다의 줄(`items.jsonl`), 호출마다의 줄(`calls.jsonl`, 원문 없음). 없으면 None.

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    if number not in _run_numbers(paths, agent):
        return None
    folder = paths.runs_dir(agent) / f"{number:06d}"
    return {**_run_summary(paths, agent, number),
            "items": list(read_lines(folder / "items.jsonl", _RECORD_MAX_BYTES)),
            "calls": list(read_lines(folder / "calls.jsonl", _RECORD_MAX_BYTES))}


def agent_status(paths: AgentPaths, settings: AgentSettings, *, now: dt.datetime,
                 spent: Mapping[str, Any] | None = None, gate_dir: Path | None = None,
                 others: Sequence[Path] = ()) -> dict[str, Any]:
    """에이전트의 상태: `STOP`인지, 실행기마다 마지막 실행, 기다리는 카드의 수(식이 있는 것과 코드가 필요한 것을
    따로)와 밀림의 문턱, 이번 주 상한을
    쓴 양과 상한, arXiv 받기의 분류마다 상태(다음 기준, 이어 받을 자리, 이어 그친 수, 자리를 버린 수, 다음에 먼저
    받을 분류), 실행기마다 다시 고르지 않는 할 일(`given_up`, 할 일 ID와 실패 수, `revive`로 살림), 살린 기록이 깨진
    실행기(`revived_broken`), (spent를 주면) `agent.` 무리가 쓴 오늘과 이번 달의 원화(agent_spent), 운용 에이전트가 한
    일과 학습이 닫힌 까닭(`trade`, trade_status), 제안 실행기가 창을 열지 못한 날(`closed`, closed_summary).
    gate_dir와 others는 S64 표시의 폴더와 자식이 쓸 수 있는 폴더다(18.9).

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    scan = CardStore(paths).scan()
    usage = ProposalQueue(paths).week_usage(now)
    last = {}
    for agent in AGENT_NAMES:
        numbers = _run_numbers(paths, agent)
        last[agent] = _run_summary(paths, agent, numbers[-1]) if numbers else None
    return {
        "stopped": paths.stopped(), "now": now.isoformat(), "last_runs": last,
        "cards": {"count": len(scan.cards), "waiting": len(formula_waiting_cards(scan)),
                  "waiting_code": len(code_waiting_cards(scan)), "broken": len(scan.broken),
                  "stop_at": settings.cards_stop, "resume_at": settings.cards_resume},
        "week": {"new_candidates": usage.new_candidates, "runs": usage.runs, "allocations": usage.allocations,
                 "per_source": dict(usage.per_source),
                 "caps": {"new_candidates": settings.weekly_new_candidates, "runs": settings.weekly_runs,
                          "allocations": settings.weekly_allocations, "per_source": settings.weekly_per_source}},
        "arxiv": _arxiv_status(paths),
        "given_up": {agent: given_up_items(paths, agent) for agent in AGENT_NAMES},
        "revived_broken": [agent for agent in AGENT_NAMES if revived_broken(paths, agent)],
        "spent": None if spent is None else dict(spent),
        "trade": trade_status(paths, settings, now=now, gate_dir=gate_dir, others=others),
        "closed": closed_summary(paths, now=now),
    }


# 운용 시도의 학습이 닫힌 까닭을 쉬운 칸으로(18.12). 때(phase)와 표시의 까닭을 옮긴다.
# @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
TRAINING_REASONS: Mapping[str, str] = {"off": "trade_agent_off", "gate_missing": "gate_missing",
                                       "gate_broken": "gate_broken", "rules_only": "layers_not_passed",
                                       "table": "table_ids_not_ready", "rest": "resting"}
# 창을 열지 못한 날을 모으는 기간(일).
# @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
CLOSED_SUMMARY_DAYS = 7
# 창을 열지 못한 까닭으로 그대로 보이는 것. 그 밖의 글은 `other`로 모은다.
# @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
CLOSED_REASONS = frozenset({"homework_lock_missing", "homework_lock_unusable", "homework_wanted"})


def trade_status(paths: AgentPaths, settings: AgentSettings, *, now: dt.datetime, gate_dir: Path | None = None,
                 others: Sequence[Path] = ()) -> dict[str, Any]:
    """운용 에이전트가 한 일과 학습이 닫힌 까닭. `enabled`(설정 `[enable] trade_agent`), `proposals`(운용 시도 제안의
    수: `total`, `waiting`(표시 없음), `running`(started), `paused`·`left_for_person`(started 가운데 멈춘 것과 사람에게
    남긴 것), `pauses`(멈춘 수의 합), `done`, `broken`(표시가 깨졌거나 앞날로 튀어 사람이 볼 것), `refused`·`failed`·
    `expired`(까닭의 앞 낱말마다 수)), `training`(`open`, `reason`(TRAINING_REASONS의 값, 열렸으면 null), `layer1`·`layer2`(`passed`, `not_passed`, `unknown`)). 확인 결과의 수치와 근거는 넣지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
    """
    from roboframework.agents.trade import own_proposals
    from roboframework.agents.trade_round import (
        GateProblem,
        gate_file,
        read_trade_gate,
        trade_phase,
        training_allowed,
    )

    counts: dict[str, Any] = {"total": 0, "waiting": 0, "running": 0, "paused": 0, "left_for_person": 0,
                              "pauses": 0, "done": 0, "broken": 0,
                              "refused": {}, "failed": {}, "expired": {}}
    broken = {number for agent, number in ProposalQueue(paths).broken_marks(now) if agent == "trade"}
    counts["broken"] = counts["total"] = sum(_is_allocation(paths, number) for number in broken)
    for number, proposal, mark in own_proposals(paths):
        if number in broken or proposal.kind is not ProposalKind.ALLOCATION:
            continue
        counts["total"] += 1
        if mark is None:
            counts["waiting"] += 1
            continue
        state = str(mark.get("state"))
        counts["pauses"] += int(mark.get("pauses", 0) or 0)
        if state == "started":
            counts["running"] += 1
            started = str(mark.get("reason") or "")
            counts["paused"] += started.startswith("paused")
            counts["left_for_person"] += started.startswith("left_for_person")
        elif state == "done":
            counts["done"] += 1
        elif state in ("refused", "failed", "expired"):
            reason = _reason_code(mark.get("reason"))
            counts[state][reason] = counts[state].get(reason, 0) + 1
    path = gate_file(gate_dir, paths.root, others)
    phase, skip = trade_phase(enabled=settings.trade_agent, gate_path=path, table_finished_on=None, now=now)
    layers = {"layer1": "unknown", "layer2": "unknown"}
    try:
        one, two = read_trade_gate(path, now=now)
        layers = {"layer1": "passed" if one else "not_passed", "layer2": "passed" if two else "not_passed"}
    except GateProblem:
        pass
    is_open = phase != "skip" and training_allowed(phase)
    reason = None if is_open else TRAINING_REASONS.get(skip or phase, "closed")
    return {"enabled": settings.trade_agent, "proposals": counts,
            "training": {"open": is_open, "reason": reason, **layers}}


def _is_allocation(paths: AgentPaths, number: int) -> bool:
    # 표시가 깨진 제안의 종류. 제안 파일도 깨졌으면 종류를 모르므로 세지 않는다.
    try:
        record = read_json(paths.proposals_dir("trade") / f"{number:06d}.json", PROPOSAL_MAX_BYTES)
        return proposal_from_record(record).kind is ProposalKind.ALLOCATION
    except (AgentFileError, ValueError, TypeError, AttributeError):
        return False


def _reason_code(reason: object) -> str:
    # 까닭의 앞 낱말만(`refused: before_training`이면 `before_training`). 실패의 긴 글은 보이지 않는다.
    text = str(reason or "").strip()
    if text.startswith("refused:"):
        text = text[len("refused:"):].strip()
    code = re.split(r"[\s:]", text, maxsplit=1)[0][:60]
    return code if re.fullmatch(r"[A-Za-z0-9_.\-]+", code) else "other"


def closed_summary(paths: AgentPaths, *, now: dt.datetime) -> dict[str, Any]:
    """제안 실행기가 숙제 때문에 창을 열지 못한 것(`runs/execute/closed.jsonl`)의 지난 CLOSED_SUMMARY_DAYS일 요약:
    까닭(CLOSED_REASONS, 그 밖은 `other`)마다 `{"days": 날(KST) 수, "last_at": 마지막 시각}`. 기록이 깨졌으면 `{"broken": true}`.

    @doc: knowledge/semantic/design/EngineAgents.md#1812-사용자가-보는-운용-에이전트의-상태
    """
    from roboframework.agents.execute import CLOSED_FILE

    try:
        lines = read_lines(paths.runs_dir("execute") / CLOSED_FILE, _RECORD_MAX_BYTES)
    except AgentFileError:
        return {"broken": True}
    kst = dt.timezone(dt.timedelta(hours=9))
    since = now - dt.timedelta(days=CLOSED_SUMMARY_DAYS)
    found: dict[str, dict[str, Any]] = {}
    for line in lines:
        try:
            at = dt.datetime.fromisoformat(str(line.get("at")))
        except ValueError:
            continue
        if at.utcoffset() is None or not since <= at <= now:
            continue
        reason = str(line.get("reason"))
        entry = found.setdefault(reason if reason in CLOSED_REASONS else "other", {"days": set(), "last_at": at})
        entry["days"].add(at.astimezone(kst).date())
        entry["last_at"] = max(entry["last_at"], at)
    return {reason: {"days": len(entry["days"]), "last_at": entry["last_at"].isoformat()}
            for reason, entry in sorted(found.items())}


def agent_spent(now: dt.datetime, environ: Mapping[str, str]) -> dict[str, Any]:
    """`agent.` 무리가 오늘과 이번 달(KST)에 쓴 원화와 무료의 그림자 값(llm의 `open_spend_source`로 읽기만 함).
    비용 기록을 열 수 없으면 `{"error": 종류}`다(보기는 멈추지 않는다).

    @doc: knowledge/semantic/design/EngineAgents.md#153-카드의-일지와-보기
    """
    from roboframework.llm import LLMError, open_spend_source

    try:
        spent = open_spend_source(environ).spent_by_prefix(now, "agent.")
    except (LLMError, OSError, ValueError) as error:  # 비용 기록을 못 읽어도 상태는 보인다.
        return {"error": type(error).__name__}
    return {"today_krw": str(spent.day_krw), "month_krw": str(spent.month_krw),
            "free_shadow_today_krw": str(spent.free_shadow_day_krw)}


def _arxiv_status(paths: AgentPaths) -> dict[str, Any]:
    try:
        state, start = read_state(paths), read_start(paths)
    except AgentFileError:
        return {"broken": True}
    categories = {}
    for category, entry in state.items():
        resume = entry["resume"]
        categories[category] = {
            "since": None if entry["since"] is None else entry["since"].isoformat(),
            "resume_start": None if resume is None else resume["next_start"],
            "stalls": entry.get("stalls", 0), "restarts": entry.get("restarts", 0),
            "repeats": entry.get("repeats", 0), "skipped": list(entry.get("skipped", []))}
    # 건너뛴 자리(같은 자리에서 다시 받기가 되풀이됨)는 사람이 볼 것이다(15.1).
    needs_person = [{"category": category, **item} for category, entry in state.items()
                    for item in entry.get("skipped", [])]
    return {"broken": False, "start_with": start, "categories": categories, "needs_person": needs_person}


def _source_short(record: Mapping[str, Any]) -> dict[str, Any]:
    source = record.get("source") or {}
    return {"kind": source.get("kind"), "id": source.get("id"), "url": source.get("url")}


def _history_reason(card: Card, index: int) -> str | None:
    # 이력 줄의 까닭(카드 판 2, 9단계). 판 1의 카드는 첫 줄에만 판정의 까닭을 보인다.
    entry = card.record["history"][index]
    if isinstance(entry, Mapping) and isinstance(entry.get("reason"), str):
        return entry["reason"]
    if index == 0:
        reasons = list((card.record.get("feasibility") or {}).get("reasons") or [])
        overlap = (card.record.get("overlap") or {}).get("verdict")
        if overlap in ("duplicate", "variant"):
            reasons.insert(0, f"overlap:{overlap}")
        return ",".join(reasons) or None
    return None


def _decision_log(paths: AgentPaths, card_id: str, current: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    # 이력은 결정 파일보다 먼저 쓴다(15.4). 그래서 마지막 줄이 결정 파일과 다르면 쓰다 죽어 들지 않은 결정이다.
    try:
        lines = [dict(line) for line in read_lines(paths.decisions_dir / f"{card_id}{DECISION_LOG_SUFFIX}",
                                                   _RECORD_MAX_BYTES)]
    except AgentFileError:
        return [{"broken": True}]
    # 다음 decide가 덧붙인 표시 줄(`unapplied`)은 그 앞의 들지 않은 줄을 가리킨다(15.4). 표시 줄은 보이지 않고
    # 가리킨 줄에 `applied` 거짓을 붙인다.
    unapplied = {(line.get("at"), line.get("choice")) for line in lines if line.get("unapplied") is True}
    lines = [line for line in lines if line.get("unapplied") is not True]
    for line in lines:
        if (line.get("at"), line.get("choice")) in unapplied:
            line["applied"] = False
    if lines and "applied" not in lines[-1]:
        last = lines[-1]
        applied = current is not None and (last.get("at"), last.get("choice")) == (current["at"], current["choice"])
        last["applied"] = applied
    return lines


def _card_proposals(paths: AgentPaths, card_id: str) -> list[dict[str, Any]]:
    queue = ProposalQueue(paths)
    found = []
    for agent in PROPOSING_AGENTS:
        folder = paths.proposals_dir(agent)
        try:
            names = sorted(path.name for path in folder.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue
        for name in names:
            match = _PROPOSAL.fullmatch(name)
            if match is None:
                continue
            number = int(match.group(1))
            try:
                proposal = proposal_from_record(read_json(folder / name, PROPOSAL_MAX_BYTES))
            except (AgentFileError, ValueError, TypeError, AttributeError):
                continue
            if card_id not in proposal.card_ids:
                continue
            try:
                mark = queue.mark(agent, number)
                state = None if mark is None else {"state": mark["state"], "reason": mark.get("reason"),
                                                   "at": mark.get("at"), "result": mark.get("result")}
            except AgentFileError:
                state = {"state": "broken_mark", "reason": None, "at": None}
            found.append({"agent": agent, "number": number, "kind": str(proposal.kind),
                          "submitted_at": proposal.submitted_at.isoformat(), "tool_ids": list(proposal.tool_ids),
                          "mark": state})
    return found


def _card_runs(paths: AgentPaths, card: Card) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """그 카드를 낳은 수집 할 일과 바꾼 변환 할 일(할 일의 `outputs`에 카드 ID가 있음), 그 호출들. 한 할 일이 카드
    여럿을 낳았으면 원화를 카드 수로 나눈다."""
    runs = []
    total = Decimal(0)
    shared = False
    for agent, number in [(name, value) for name in ("collect", "convert") for value in _run_numbers(paths, name)]:
        folder = paths.runs_dir(agent) / f"{number:06d}"
        try:
            items = read_lines(folder / "items.jsonl", _RECORD_MAX_BYTES)
        except AgentFileError:
            continue
        for item in items:
            outputs = item.get("outputs") or []
            if card.card_id not in outputs:
                continue
            try:
                calls = [call for call in read_lines(folder / "calls.jsonl", _RECORD_MAX_BYTES)
                         if call.get("item_id") == item.get("item_id")]
            except AgentFileError:
                calls = []
            cost = sum((_decimal(call.get("cost_krw")) for call in calls), Decimal(0))
            share = cost / len(outputs)
            shared = shared or len(outputs) > 1
            total += share
            runs.append({"agent": agent, "run": number, "item_id": item.get("item_id"),
                         "status": item.get("status"), "at": item.get("at"), "calls": len(calls),
                         "input_tokens": sum(int(call.get("input_tokens") or 0) for call in calls),
                         "output_tokens": sum(int(call.get("output_tokens") or 0) for call in calls),
                         "cost_krw": str(cost), "cards_from_item": len(outputs), "share_krw": str(share)})
    return runs, {"cost_krw": str(total), "shared": shared}


def _raw_place(paths: AgentPaths, card: Card) -> dict[str, Any]:
    source = card.record.get("source") or {}
    kind, source_id = source.get("kind"), source.get("id")
    place: dict[str, Any] = {"kind": kind, "id": source_id, "text_sha256": source.get("text_sha256"), "file": None}
    url = source.get("url") or ""
    match = re.fullmatch(r"https://arxiv\.org/abs/(.+)v([0-9]{1,4})", url)
    if kind == "arxiv" and match is not None:
        try:
            file = paper_file(paths, match.group(1), int(match.group(2)))
        except ValueError:
            return place
        if file.is_file() and not file.is_symlink():
            place["file"] = str(file.relative_to(paths.root))
    return place


def _run_numbers(paths: AgentPaths, agent: str) -> list[int]:
    folder = paths.runs_dir(agent)
    try:
        return sorted(int(path.name) for path in folder.iterdir() if _RUN.fullmatch(path.name) and path.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def _run_summary(paths: AgentPaths, agent: str, number: int) -> dict[str, Any]:
    folder: Path = paths.runs_dir(agent) / f"{number:06d}"
    try:
        started = read_json(folder / "run.json", _RECORD_MAX_BYTES) or {}
        finished = read_json(folder / "result.json", _RECORD_MAX_BYTES)
    except AgentFileError:
        return {"run": number, "broken": True}
    return {"run": number, "started_at": started.get("started_at"),
            "reason": None if finished is None else finished.get("reason"),
            "finished_at": None if finished is None else finished.get("finished_at"),
            "counts": None if finished is None else finished.get("counts"),
            "seconds": None if finished is None else finished.get("seconds"),
            "spent": None if finished is None else finished.get("spent"),
            "limit": None if finished is None else finished.get("limit"),
            "calls": None if finished is None else finished.get("calls")}


def _decimal(value: object) -> Decimal:
    try:
        return Decimal(str(value)) if value is not None else Decimal(0)
    except InvalidOperation:
        return Decimal(0)
