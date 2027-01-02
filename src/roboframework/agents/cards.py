"""전략 카드와 사람의 결정: 파일의 모양, 상태를 바꾸는 차례, 사람의 결정이 먼저인 규칙.

@doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
"""

import contextlib
import datetime as dt
import enum
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from roboframework.agents.errors import AgentFileError, TransitionRefused
from roboframework.agents.files import create_json, file_lock, read_json, write_json
from roboframework.agents.paths import AgentPaths, keep_control

# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
CARD_FORMAT = "roboframework.strategy-card"
# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
DECISION_FORMAT = "roboframework.card-decision"
# 카드 하나와 결정 하나의 크기 한도.
# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
CARD_MAX_BYTES = 64 * 1024
# 근거의 정도(3.2). 앞일수록 강하다(3.4.2의 검사 차례).
# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
EVIDENCE_LEVELS = ("korea_tested", "other_market_tested", "none_stated")
_CARD_ID = re.compile(r"c-[0-9a-f]{16}")
_ACTOR = re.compile(r"[a-z][a-z_]{0,31}")
_NOTE_LIMIT = 400


class CardStatus(enum.StrEnum):
    """카드의 상태(3.2). approved·held·rejected_by_human은 파일에 적지 않고 사람의 결정에서 나온다(effective_status).

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    READY = "ready"
    NEEDS_DATA = "needs_data"
    NEEDS_OPERATOR = "needs_operator"
    NOT_DAILY = "not_daily"
    OVER_WINDOW = "over_window"
    DUPLICATE = "duplicate"
    VARIANT = "variant"
    APPROVED = "approved"
    HELD = "held"
    REJECTED_BY_HUMAN = "rejected_by_human"
    TAKEN = "taken"
    CONVERTED = "converted"
    SCREENED = "screened"
    IN_EXPERIMENT = "in_experiment"
    FAILED = "failed"
    GIVEN_UP = "given_up"
    EXPIRED = "expired"


_S = CardStatus
# 수집이 카드를 처음 쓸 때의 상태.
# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
FIRST_STATUSES = frozenset({_S.READY, _S.NEEDS_DATA, _S.NEEDS_OPERATOR, _S.NOT_DAILY, _S.OVER_WINDOW,
                            _S.DUPLICATE, _S.VARIANT, _S.FAILED})
# 실행기가 바꿀 수 있는 차례. 사람의 결정에서 나오는 셋과 닫힌 상태에서는 나가는 길이 없다(expired만 사람이 다시 엶).
# @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
TRANSITIONS: Mapping[CardStatus, frozenset[CardStatus]] = {
    _S.READY: frozenset({_S.TAKEN, _S.EXPIRED}),
    _S.NEEDS_DATA: frozenset({_S.READY}),
    _S.NEEDS_OPERATOR: frozenset({_S.READY}),
    _S.NOT_DAILY: frozenset({_S.READY}),
    _S.OVER_WINDOW: frozenset({_S.READY}),
    _S.TAKEN: frozenset({_S.CONVERTED, _S.FAILED, _S.GIVEN_UP}),
    _S.CONVERTED: frozenset({_S.SCREENED, _S.EXPIRED, _S.FAILED}),
    _S.SCREENED: frozenset({_S.IN_EXPERIMENT}),
}
_STORED = frozenset(CardStatus) - {_S.APPROVED, _S.HELD, _S.REJECTED_BY_HUMAN}


class Choice(enum.StrEnum):
    """사람의 결정(8절의 `cards approve|hold|reject`).

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    APPROVE = "approve"
    HOLD = "hold"
    REJECT = "reject"


@dataclass(frozen=True)
class HistoryEntry:
    """상태를 바꾼 한 번: 시각, 새 상태, 바꾼 쪽.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    at: dt.datetime
    status: CardStatus
    by: str


@dataclass(frozen=True)
class Card:
    """전략 카드 하나. record는 파일의 내용 전부이고, 나머지는 틀이 쓰는 칸을 검사해 꺼낸 것이다.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    card_id: str
    status: CardStatus
    history: tuple[HistoryEntry, ...]
    evidence: str | None
    record: Mapping[str, Any]

    @property
    def since(self) -> dt.datetime:
        """지금 상태가 된 때(밀린 날을 세는 기준)."""
        return self.history[-1].at


@dataclass(frozen=True)
class Decision:
    """사람의 결정 하나(`control/decisions/<카드 ID>.json`). 에이전트는 읽기만 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    card_id: str
    choice: Choice
    at: dt.datetime
    note: str = ""

    def __post_init__(self) -> None:
        _card_id(self.card_id)
        Choice(self.choice)
        _aware(self.at, "at")
        if not isinstance(self.note, str) or len(self.note) > _NOTE_LIMIT:
            raise ValueError(f"note must be text of at most {_NOTE_LIMIT} characters")


def effective_status(status: CardStatus, decision: Decision | None) -> CardStatus:
    """사람의 결정이 카드의 상태보다 먼저다: reject면 rejected_by_human, hold면 held, approve면 ready인 카드만 approved.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
    if decision is None:
        return CardStatus(status)
    if decision.choice is Choice.REJECT:
        return CardStatus.REJECTED_BY_HUMAN
    if decision.choice is Choice.HOLD:
        return CardStatus.HELD
    return CardStatus.APPROVED if status is CardStatus.READY else CardStatus(status)


def check_transition(card: Card, to: CardStatus, decision: Decision | None, *, approval_needed: bool) -> None:
    """실행기가 카드를 to로 바꿔도 되는지. 안 되면 TransitionRefused.

    TRANSITIONS에 없는 차례, reject나 hold의 결정이 있는 카드(어떤 차례도 안 됨), 사람의 승인이 필요한 때
    approve 없이 taken으로 가는 것을 막는다.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
    to = CardStatus(to)
    if to not in TRANSITIONS.get(card.status, frozenset()):
        raise TransitionRefused(f"card {card.card_id} cannot go from {card.status} to {to}")
    if decision is not None and decision.choice in (Choice.REJECT, Choice.HOLD):
        raise TransitionRefused(f"card {card.card_id} is {decision.choice} by a person")
    if to is CardStatus.TAKEN and approval_needed and (decision is None or decision.choice is not Choice.APPROVE):
        raise TransitionRefused(f"card {card.card_id} needs a person's approval first")


def card_from_record(record: Mapping[str, Any]) -> Card:
    """파일의 내용을 검사해 Card로. 판·모양·ID·상태·이력이 틀리면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
    if not isinstance(record, Mapping):
        raise ValueError("a card must be an object")
    if record.get("format") != CARD_FORMAT or record.get("format_version") != 1:
        raise ValueError("not a strategy card of version 1")
    card_id = _card_id(record.get("card_id"))
    status = CardStatus(record.get("status"))
    if status not in _STORED:
        raise ValueError(f"status {status} is not written to a card")
    raw_history = record.get("history")
    if not isinstance(raw_history, list) or not raw_history:
        raise ValueError("history must be a non-empty list")
    history = tuple(_history(item) for item in raw_history)
    if history[-1].status is not status:
        raise ValueError("the last history entry must be the status")
    evidence = record.get("evidence")
    if evidence is not None and evidence not in EVIDENCE_LEVELS:
        raise ValueError(f"evidence must be one of {EVIDENCE_LEVELS}")
    return Card(card_id, status, history, evidence, dict(record))


def new_card_record(card_id: str, status: CardStatus, at: dt.datetime, by: str,
                    fields: Mapping[str, Any]) -> dict[str, Any]:
    """새 카드의 내용: fields(3.2의 칸)에 판, ID, 상태, 첫 이력을 붙인다. 상태는 FIRST_STATUSES의 하나.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
    status = CardStatus(status)
    if status not in FIRST_STATUSES:
        raise ValueError(f"a new card cannot start as {status}")
    reserved = {"format", "format_version", "card_id", "status", "history"} & set(fields)
    if reserved:
        raise ValueError(f"fields must not set {sorted(reserved)}")
    record = {**fields, "format": CARD_FORMAT, "format_version": 1, "card_id": _card_id(card_id),
              "status": str(status), "history": [_entry(at, status, by)]}
    card_from_record(record)
    return record


@dataclass(frozen=True)
class CardScan:
    """카드 폴더를 훑은 것: 읽은 카드와 깨진 파일의 이름.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    cards: tuple[Card, ...]
    broken: tuple[str, ...]
    # 읽은 카드마다의 사람의 결정(있는 것만)과, 결정 파일이 깨진 카드의 ID.
    decisions: Mapping[str, Decision] = field(default_factory=dict)
    broken_decisions: tuple[str, ...] = ()

    def status_of(self, card: Card) -> CardStatus:
        """사람의 결정을 반영한 상태(effective_status). 결정 파일이 깨진 카드는 held로 본다(바꾸지 않고 사람이 봄)."""
        if card.card_id in self.broken_decisions:
            return CardStatus.HELD
        return effective_status(card.status, self.decisions.get(card.card_id))


@contextlib.contextmanager
def card_lock(paths: AgentPaths) -> Iterator[None]:
    """카드의 상태와 사람의 결정을 바꾸는 동안 쥐는 잠금(`control/cards.lock`).

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
    keep_control(paths)
    with file_lock(paths.lock_file("cards")):
        yield


class CardStore:
    """카드와 결정의 폴더. 상태 바꾸기는 `control/cards.lock`을 쥔 채 읽고 검사하고 쓴다.

    그래서 두 실행기가 같은 카드를 함께 바꿔도 한쪽의 변경이 사라지지 않고, 같은 카드를 두 번 집지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """

    def __init__(self, paths: AgentPaths) -> None:
        self._paths = paths

    def create(self, record: Mapping[str, Any]) -> bool:
        """새 카드를 없을 때만 쓴다. 같은 ID가 있으면 False(ID가 내용의 열쇠에서 나오므로 같은 생각이다).

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        card = card_from_record(record)
        return create_json(self._card_file(card.card_id), card.record)

    def read(self, card_id: str) -> Card | None:
        """카드 하나. 없으면 None, 깨졌으면 AgentFileError.

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        content = read_json(self._card_file(_card_id(card_id)), CARD_MAX_BYTES)
        if content is None:
            return None
        try:
            card = card_from_record(content)
        except ValueError as error:
            raise AgentFileError(f"card {card_id} is broken: {error}") from None
        if card.card_id != card_id:
            raise AgentFileError(f"card {card_id} names another card")
        return card

    def scan(self) -> CardScan:
        """모든 카드와 그 사람의 결정. 깨진 파일(파일 이름과 다른 `card_id` 포함)은 건너뛰고 이름을 broken에,
        결정 파일이 깨진 카드는 broken_decisions에 적는다(그 카드는 다시 고르지 않음).

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        cards, broken = [], []
        for name in sorted(_names(self._paths.cards_dir)):
            try:
                card = self.read(name[:-5])
            except (AgentFileError, ValueError):
                broken.append(name)
                continue
            if card is not None:
                cards.append(card)
        decisions: dict[str, Decision] = {}
        broken_decisions = []
        for card in cards:
            try:
                decision = self.decision(card.card_id)
            except AgentFileError:
                broken_decisions.append(card.card_id)
                continue
            if decision is not None:
                decisions[card.card_id] = decision
        return CardScan(tuple(cards), tuple(broken), decisions, tuple(broken_decisions))

    def decision(self, card_id: str) -> Decision | None:
        """그 카드의 사람의 결정. 없으면 None, 깨졌으면 AgentFileError(그 카드는 바꾸지 않는다).

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        content = read_json(self._decision_file(_card_id(card_id)), CARD_MAX_BYTES)
        if content is None:
            return None
        try:
            if not isinstance(content, dict) or content.get("format") != DECISION_FORMAT \
                    or content.get("format_version") != 1 or set(content) - _DECISION_KEYS:
                raise ValueError("not a card decision of version 1")
            decision = Decision(content["card_id"], Choice(content["choice"]), _time(content["at"]),
                                content.get("note", ""))
        except (KeyError, TypeError, ValueError) as error:
            raise AgentFileError(f"decision {card_id} is broken: {type(error).__name__}") from None
        if decision.card_id != card_id:
            raise AgentFileError(f"decision {card_id} names another card")
        return decision

    def write_decision(self, decision: Decision) -> None:
        """사람의 결정을 쓴다(명령줄만 부른다). 뒤의 결정이 앞의 것을 바꾼다.

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        write_json(self._decision_file(decision.card_id), {
            "format": DECISION_FORMAT, "format_version": 1, "card_id": decision.card_id,
            "choice": str(decision.choice), "at": decision.at.isoformat(), "note": decision.note,
        })

    def change(self, card_id: str, to: CardStatus, *, at: dt.datetime, by: str,
               approval_needed: bool = False, expect: CardStatus | None = None) -> Card:
        """잠금 안에서 카드를 to로 바꾸고 이력에 덧붙인다. expect를 주면 지금 상태가 그것이어야 한다.
        없거나 깨졌거나 check_transition이 막으면 TransitionRefused나 AgentFileError.

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        with card_lock(self._paths):
            card = self.read(card_id)
            if card is None:
                raise TransitionRefused(f"card {card_id} does not exist")
            if expect is not None and card.status is not expect:
                raise TransitionRefused(f"card {card_id} is {card.status}, not {expect}")
            check_transition(card, to, self.decision(card_id), approval_needed=approval_needed)
            return self._write_status(card, to, at, by)

    def take(self, card_id: str, *, at: dt.datetime, by: str, approval_needed: bool) -> bool:
        """ready인 카드를 taken으로 집는다. 집었으면 True, 이미 누가 집었거나 결정이 막으면 False.

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        try:
            self.change(card_id, CardStatus.TAKEN, at=at, by=by, approval_needed=approval_needed,
                        expect=CardStatus.READY)
        except TransitionRefused:
            return False
        return True

    def reopen(self, card_id: str, *, at: dt.datetime) -> Card:
        """사람이 expired인 카드를 ready로 다시 연다(밀린 날을 새로 센다). expired가 아니면 TransitionRefused.

        @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
        """
        with card_lock(self._paths):
            card = self.read(card_id)
            if card is None or card.status is not CardStatus.EXPIRED:
                raise TransitionRefused(f"card {card_id} is not expired")
            return self._write_status(card, CardStatus.READY, at, "person")

    def _write_status(self, card: Card, to: CardStatus, at: dt.datetime, by: str) -> Card:
        record = dict(card.record)
        record["status"] = str(to)
        record["history"] = [*card.record["history"], _entry(at, to, by)]
        updated = card_from_record(record)
        write_json(self._card_file(card.card_id), record)
        return updated

    def _card_file(self, card_id: str):
        return self._paths.cards_dir / f"{card_id}.json"

    def _decision_file(self, card_id: str):
        return self._paths.decisions_dir / f"{card_id}.json"


_DECISION_KEYS = {"format", "format_version", "card_id", "choice", "at", "note"}


def _names(folder) -> list[str]:
    try:
        return [name for name in os.listdir(folder) if name.endswith(".json") and _CARD_ID.fullmatch(name[:-5])]
    except FileNotFoundError:
        return []


def _card_id(value: object) -> str:
    if not isinstance(value, str) or not _CARD_ID.fullmatch(value):
        raise ValueError("card_id must be c- and 16 hex digits")
    return value


def _aware(value: object, name: str) -> dt.datetime:
    if not isinstance(value, dt.datetime) or value.utcoffset() is None:
        raise ValueError(f"{name} must be an aware datetime")
    return value


def _time(value: object) -> dt.datetime:
    if not isinstance(value, str):
        raise ValueError("a time must be ISO 8601 text")
    return _aware(dt.datetime.fromisoformat(value), "time")


def _entry(at: dt.datetime, status: CardStatus, by: str) -> dict[str, str]:
    _aware(at, "at")
    if not isinstance(by, str) or not _ACTOR.fullmatch(by):
        raise ValueError("by must be a short lower-case name")
    return {"at": at.isoformat(), "status": str(status), "by": by}


def _history(item: object) -> HistoryEntry:
    if not isinstance(item, dict) or set(item) != {"at", "status", "by"}:
        raise ValueError("a history entry must have at, status and by")
    by = item["by"]
    if not isinstance(by, str) or not _ACTOR.fullmatch(by):
        raise ValueError("history by must be a short lower-case name")
    return HistoryEntry(_time(item["at"]), CardStatus(item["status"]), by)
