"""밀림 막기와 검사에 올리는 차례(3.4.2): 뒤 단계가 앞 단계를 멈추는 규칙, 오래 밀린 것 닫기, 코드로 정한 순서.

모두 순수 함수다. 열린 구간의 결과는 받지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
"""

import datetime as dt
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from roboframework.agents.cards import EVIDENCE_LEVELS, Card, CardScan, CardStatus
from roboframework.agents.settings import AgentSettings

_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def should_pause(waiting: int, *, stop_above: int, resume_below: int, paused: bool) -> bool:
    """밀린 수로 멈출지: stop_above를 넘으면 멈추고, 멈춘 뒤에는 resume_below 아래로 내려가야 다시 돈다.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    for value, name in ((waiting, "waiting"), (stop_above, "stop_above"), (resume_below, "resume_below")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if resume_below > stop_above:
        raise ValueError("resume_below must not be above stop_above")
    return waiting >= resume_below if paused else waiting > stop_above


def convert_paused(waiting_tools: int, settings: AgentSettings, *, paused: bool) -> bool:
    """검사를 기다리는 툴이 tools_stop(60)을 넘으면 변환이 새 카드를 집지 않는다. tools_resume(30) 아래에서 다시.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return should_pause(waiting_tools, stop_above=settings.tools_stop, resume_below=settings.tools_resume,
                        paused=paused)


def collect_paused(waiting_cards: int, settings: AgentSettings, *, paused: bool) -> bool:
    """변환을 기다리는 카드가 cards_stop(40)을 넘으면 수집이 시작하지 않는다. cards_resume(20) 아래에서 다시.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return should_pause(waiting_cards, stop_above=settings.cards_stop, resume_below=settings.cards_resume,
                        paused=paused)


def waiting_cards(scan: CardScan) -> tuple[Card, ...]:
    """변환을 기다리는 카드: 사람의 결정을 반영한 상태(CardScan.status_of)가 ready나 approved인 것.
    사람이 거절하거나 미룬 카드, 결정 파일이 깨진 카드는 기다리는 것으로 세지 않는다(그것이 쌓여 수집이 멈추지 않게).

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return tuple(card for card in scan.cards if scan.status_of(card) in (CardStatus.READY, CardStatus.APPROVED))


def needs_code(card: Card) -> bool:
    """식이 아니라 코드가 필요한 카드(`calculation.kind`가 `code_needed`)인가.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    calculation = card.record.get("calculation")
    return isinstance(calculation, Mapping) and calculation.get("kind") == "code_needed"


def formula_waiting_cards(scan: CardScan) -> tuple[Card, ...]:
    """기다리는 카드 가운데 식이 있는 것. 수집의 밀림(카드 40/20)은 이것으로 센다. 코드가 필요한 카드는 8단계(격리 안의
    코드 툴) 전에는 변환이 집지 않고 기다리므로 밀림에 넣지 않고 code_waiting_cards로 따로 센다.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return tuple(card for card in waiting_cards(scan) if not needs_code(card))


def code_waiting_cards(scan: CardScan) -> tuple[Card, ...]:
    """기다리는 카드 가운데 코드가 필요한 것(8단계까지 기다림).

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return tuple(card for card in waiting_cards(scan) if needs_code(card))


def takeable_cards(scan: CardScan, *, code_tools: bool = False) -> tuple[Card, ...]:
    """변환이 집어도 되는 카드: 기다리는 카드 가운데 식이 있는 것, code_tools(8단계의 코드 툴이 있음)가 참이면
    코드가 필요한 것도.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return waiting_cards(scan) if code_tools else formula_waiting_cards(scan)


def overdue(since: dt.datetime, now: dt.datetime, days: int) -> bool:
    """since부터 days일이 지났는가(오래 밀린 것을 닫는 기준).

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return now - since > dt.timedelta(days=days)


def overdue_cards(scan: CardScan, now: dt.datetime, settings: AgentSettings) -> tuple[Card, ...]:
    """변환을 card_expire_days(4주)보다 오래 기다린 카드(waiting_cards 가운데, expired로 닫을 것).

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    return tuple(card for card in waiting_cards(scan) if overdue(card.since, now, settings.card_expire_days))


def formula_symbols(canonical: str) -> frozenset[str]:
    """맞춘 식(`canonical_formula`의 글)에 쓰인 연산자와 자료 칸의 이름.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    if not isinstance(canonical, str) or not canonical.strip():
        raise ValueError("canonical must be a non-empty formula text")
    return frozenset(_SYMBOL.findall(canonical))


def novelty(symbols: frozenset[str], screened: Iterable[frozenset[str]]) -> float:
    """1 − (이미 검사한 후보들과의 자카드 닮음 가운데 가장 큰 값)을 0.1 단위로 내림한 것. 검사한 것이 없으면 1.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    best = 0.0
    for other in screened:
        union = symbols | other
        if union:
            best = max(best, len(symbols & other) / len(union))
    return math.floor(round((1.0 - best) * 10, 9)) / 10


@dataclass(frozen=True)
class ScreeningCandidate:
    """검사를 기다리는 툴 하나: 제안의 자리, 툴, 근거, 맞춘 식, 출처의 묶음, 기다리기 시작한 때.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """

    agent: str
    number: int
    tool_id: str
    evidence: str
    canonical: str
    source: str
    since: dt.datetime
    new_keys: int = 1

    def __post_init__(self) -> None:
        if self.evidence not in EVIDENCE_LEVELS:
            raise ValueError(f"evidence must be one of {EVIDENCE_LEVELS}")
        if isinstance(self.new_keys, bool) or not isinstance(self.new_keys, int) or self.new_keys < 0:
            raise ValueError("new_keys must be a non-negative integer")


@dataclass(frozen=True)
class ScreeningPick:
    """차례를 정한 툴 하나와 그 까닭의 값(처리 표시에 적어 사람이 본다).

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """

    candidate: ScreeningCandidate
    evidence_rank: int
    novelty: float
    deferred: str | None = None


def screening_order(
    candidates: Sequence[ScreeningCandidate],
    screened: Iterable[frozenset[str]],
    *,
    per_source: int,
    source_used: Mapping[str, int] | None = None,
) -> tuple[ScreeningPick, ...]:
    """검사에 올리는 차례(3.4.2): 근거의 질, 새로움(큰 것 먼저), 오래 기다린 것, 툴 ID. 같은 출처는 이번 주에
    per_source개(source_used는 이번 주에 이미 쓴 수)까지이고, 넘는 것은 맨 뒤에 `deferred="per_source"`로 둔다.
    입력이 같으면 늘 같은 차례다.

    @doc: knowledge/semantic/design/EngineAgents.md#136-밀림과-검사의-차례
    """
    sets = tuple(screened)
    scored = [ScreeningPick(item, EVIDENCE_LEVELS.index(item.evidence),
                            novelty(formula_symbols(item.canonical), sets)) for item in candidates]
    scored.sort(key=lambda pick: (pick.evidence_rank, -pick.novelty, pick.candidate.since, pick.candidate.tool_id))
    used = dict(source_used or {})
    chosen, deferred = [], []
    for pick in scored:
        source = pick.candidate.source
        if used.get(source, 0) + pick.candidate.new_keys > per_source:
            deferred.append(ScreeningPick(pick.candidate, pick.evidence_rank, pick.novelty, "per_source"))
            continue
        used[source] = used.get(source, 0) + pick.candidate.new_keys
        chosen.append(pick)
    return tuple(chosen + deferred)
