"""묶음의 한 달: 모의 계좌가 한 묶음으로 온전한 한 달을 돌았는지 기록에서 다시 세고, 사람의 표시 둘과 끝난 달의 굳힌
결과만 적는다.

@doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
"""

import calendar as month_calendar
import enum
import fcntl
import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from roboframework.market import require_aware
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import require_reason
from roboframework.trading.journal import RECORD_KINDS, JournalError, OrderJournal
from roboframework.trading.results import EXIT_OK, EXIT_REJECTED
from roboframework.trading.runner import RunStatus

_SEOUL = ZoneInfo("Asia/Seoul")

# 사용자에게 묻는 셋(R79)의 지금 값. EngineEvolution.md 7.4의 표와 같아야 하고, 답이 다르면 그 표와 이 셋만 바꾼다.
# 1. 처음 실제 돈의 자격에 "시도 33을 바꾸는 조건"도 보는가. 거짓이면 합격만 본다.
# @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
FIRST_NEEDS_REPLACEMENT = True
# 2. 한 달의 순수익 견줌으로 정하는 바뀜(BundleChange의 값). 나머지는 탈 없이 도는지만 본다.
# @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
COMPARED_CHANGES = frozenset({"policy"})
# 3. 모의 계좌의 3층을 단순한 규칙으로 바꿔도 된다는 답을 받았는가. 받기 전에는 그런 묶음의 달이 시작되지 않는다.
# @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
PAPER_POLICY_MAY_CHANGE = False

# 한 달을 볼 만큼 매매했는지의 문턱. 다시 배우기의 판정(EngineRetrain.md 5.3)도 같은 것을 쓴다.
# @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
MIN_MONTH_DAYS = 15
# @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
MIN_TRADED_SHARE = (4, 5)

# 시도 33을 바꾸는 조건을 지나지 못했다는 까닭의 이름(Experiments.md 5.7.1). `<층>:<이름>`이다.
REPLACEMENT_REASON = "prediction:may_not_replace_33"
SIMPLE_RULE = "equal_weight"
_LOOK_BACK_DAYS = 31
# 이보다 앞의 해에 계좌를 받아들였다는 줄은 깨진 것이다. 이 틀이 쓰는 시세가 이 해부터다.
_FIRST_YEAR = 2020
# 조건 하나에 보이는 까닭의 수. 나머지는 `more:<수>`로 줄인다.
_SHOWN_REASONS = 5
_CLOSE_REASONS = ("declined", "lost")
# 굳히는 조건. 뒤에도 바뀔 수 있는 사람의 표시 둘(fills_reviewed, not_closed)은 굳히지 않는다.
_SETTLED_NAMES = ("one_bundle", "full_history", "qualified", "policy_allowed", "days", "problems", "net_return")
# 사람이 고르거나 다시 부른 것이라 기록의 문제가 아닌 상태.
_NOT_PROBLEMS = {RunStatus.DONE.value, RunStatus.AUTO_OFF.value, RunStatus.HALTED.value}


class BundleMonthError(Exception):
    """사람의 표시를 읽거나 적을 수 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """


class TradingDayCalendar(Protocol):
    """거래일을 아는 것. 그해를 모르면 예외를 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    def is_trading_day(self, day: date) -> bool: ...


class BundleChange(enum.StrEnum):
    """실전 묶음에서 바뀐 가장 아래층. 실전 묶음이 없으면 FIRST다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    FIRST = "first"
    PREDICTION = "prediction"
    PORTFOLIO = "portfolio"
    POLICY = "policy"
    NONE = "none"


class MonthStatus(enum.StrEnum):
    """한 달의 결과. MET만 "지켰음"이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    RUNNING = "running"
    MET = "met"
    TO_REVIEW = "to_review"
    NOT_MET = "not_met"
    LOST = "lost"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class Bundle:
    """묶음의 이름. 가중치, 지문, 배운 길이는 들지 않는다. 모르는 칸은 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    experiment_id: str
    rule: str
    trial: int
    # 포트폴리오마다의 전략과 값(이름을 정렬한 JSON 글). 이름표는 묶음을 가르지 않는다.
    choices: tuple[str, ...] | None = None
    # 3층의 규칙이나 정책의 설정(JSON 글). 운용 시도의 번호가 같으면 몰라도 같다.
    setting: str | None = None

    def to_document(self) -> dict[str, Any]:
        """닫힌 묶음의 줄과 명령이 내는 모양."""
        return {
            "experiment_id": self.experiment_id,
            "rule": self.rule,
            "trial": self.trial,
            "choices": None if self.choices is None else [json.loads(text) for text in self.choices],
            "setting": None if self.setting is None else json.loads(self.setting),
        }

    @classmethod
    def from_document(cls, value: object) -> "Bundle":
        """to_document의 모양에서 만든다. 틀리면 ValueError."""
        if not isinstance(value, dict) or set(value) != {"experiment_id", "rule", "trial", "choices", "setting"}:
            raise ValueError("a bundle has wrong fields")
        choices, setting = value["choices"], value["setting"]
        if choices is not None and not (isinstance(choices, list) and choices):
            raise ValueError("choices must be a list")
        return cls(
            experiment_id=_text(value["experiment_id"]),
            rule=_text(value["rule"]),
            trial=_number(value["trial"]),
            choices=None if choices is None else _sorted_choices(choices),
            setting=None if setting is None else _canonical(setting),
        )


def same_bundle(one: Bundle, other: Bundle) -> bool | None:
    """같은 묶음인지. 모르는 칸 때문에 정할 수 없으면 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    return _all([one.experiment_id == other.experiment_id, _same_choices(one, other), _same_policy(one, other)])


def bundle_change(live: Bundle | None, bundle: Bundle) -> BundleChange | None:
    """실전 묶음에서 무엇이 바뀌었는지. 모르면 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    if live is None:
        return BundleChange.FIRST
    if live.experiment_id != bundle.experiment_id:
        return BundleChange.PREDICTION
    for same, change in (
        (_same_choices(live, bundle), BundleChange.PORTFOLIO),
        (_same_policy(live, bundle), BundleChange.POLICY),
    ):
        if same is None:
            return None
        if not same:
            return change
    return BundleChange.NONE


def _same_choices(one: Bundle, other: Bundle) -> bool | None:
    return None if one.choices is None or other.choices is None else one.choices == other.choices


def _same_policy(one: Bundle, other: Bundle) -> bool | None:
    if one.rule != other.rule:
        return False
    if one.setting is not None and other.setting is not None:
        return one.setting == other.setting
    return True if one.trial == other.trial else None


def enough_days(traded: int, days: int) -> bool:
    """days거래일 가운데 traded날 매매했으면 한 달로 볼 만한지(15거래일, 5분의 4).

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    part, whole = MIN_TRADED_SHARE
    return days >= MIN_MONTH_DAYS and traded * whole >= days * part


@dataclass(frozen=True, slots=True, kw_only=True)
class Qualification:
    """그날 묶음의 자격. 모르면 is_qualified가 None이다. reasons는 뚜렷이 모자란 것, unknown은 읽지 못한 쪽이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    is_qualified: bool | None
    reasons: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthQuestion:
    """순수익을 견줄 것: 그달의 실전 묶음과, 새 묶음을 마지막으로 아는 날(그날의 묶음과 목표 파일). judged_on은 판정을 시작하는
    날(다음 달 첫 거래일)이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    month: str
    live: "Bundle"
    day: "BundleDay"
    judged_on: date


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthComparison:
    """순수익의 견줌의 답. is_larger가 None이면 모름이고 reason이 까닭의 이름이다. 수치는 사람에게만 보이고 저장하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    is_larger: bool | None
    # 모르는 까닭의 이름. 수치와 경로를 담지 않는다(조건의 까닭과 굳힌 줄에 든다).
    reason: str | None = None
    # 사람이 볼 까닭의 글.
    message: str | None = None
    # 실전 묶음과 새 묶음의 순수익, 뺀 것(새 묶음 - 실전 묶음), 우연의 폭, 견준 날 수.
    first_return: float | None = None
    second_return: float | None = None
    difference: float | None = None
    luck_width: float | None = None
    days: int | None = None
    # 셈에 쓴(답이 없으면 쓸) 시도 수.
    trial_count: int | None = None
    # 답이 없을 때 사람이 돌릴 명령.
    command: str | None = None


def _not_known(*_: object) -> None:
    return None


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthSources:
    """한 달을 셀 자료. 밖에서 받을 셋(choices, qualify, compare)은 이어지기 전까지 "모름"이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    paths: AccountPaths
    calendar: TradingDayCalendar
    # 목표 파일 → 실제 돈의 후보 쪽 포트폴리오의 이름마다 전략과 값.
    choices: Callable[[Mapping[str, Any]], Mapping[str, object] | None] = _not_known
    # 목표 파일 → 3층의 규칙이나 정책의 설정.
    setting: Callable[[Mapping[str, Any]], object | None] = _not_known
    # 날마다의 목표 파일 → 날마다의 자격. 장부를 한 번만 읽도록 달의 날들을 함께 묻는다. 빠진 날은 모름이다.
    qualify: Callable[[Mapping[date, Mapping[str, Any]]], Mapping[date, Qualification] | None] = _not_known
    # 견줄 것 → 순수익이 더 컸는지. 두 계좌를 굴리지 않고 남은 답만 읽는다.
    compare: Callable[[MonthQuestion], MonthComparison | None] = _not_known
    # 달 → 그달의 실전 묶음. 없었으면 None이고, 모르면 예외를 낸다. 지난달을 다시 셀 때도 그때의 것이어야 한다.
    live: Callable[[str], Bundle | None] = _not_known


@dataclass(frozen=True, slots=True, kw_only=True)
class BundleDay:
    """거래일 하루. is_traded가 None이면 매매했는지 모른다. targets는 known, none, cash, no_policy, unknown이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    day: date
    is_traded: bool | None
    # 상태 파일은 주문을 마쳤다는데 주문 기록에 끝난 회차가 없는 날. 기록이 잘렸거나 지워졌다.
    has_gap: bool = False
    # 매매하지 않은 까닭의 이름.
    missed: str | None = None
    rejected_orders: int = 0
    # 주문 조정 파일(9.10)로 매수를 줄인 날.
    is_adjusted: bool = False
    targets: str = "none"
    bundle: Bundle | None = None
    # 배운 길이(full, tested). 모든 날로 다시 배운 것이 아니면 None이다.
    length: str | None = None
    fingerprint: str | None = None
    # 목표 파일의 내용. known일 때만 있다.
    file: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordProblem:
    """매매 기록의 문제 하나. 다음 달의 첫 거래일까지 풀렸으면 is_resolved가 참이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    day: date
    run: str
    kind: str
    is_resolved: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Condition:
    """7.4의 조건 하나. is_met이 None이면 아직 모르거나 끝나지 않았다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    name: str
    is_met: bool | None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthReport:
    """묶음의 한 달을 센 것. 굳힌 달이면 굳힌 결과이고, 날과 문제는 다시 센 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    month: str
    status: MonthStatus
    bundle: Bundle | None
    change: BundleChange | None
    # 지난 거래일. 달력을 모르면 비어 있고 trading_days가 None이다.
    days: tuple[BundleDay, ...]
    trading_days: int | None
    problems: tuple[RecordProblem, ...]
    conditions: tuple[Condition, ...]
    # 새로 세기 시작할 수 있는 가장 이른 달. 새로 셀 까닭이 없으면 None이다.
    recount_from: str | None
    # 이 달이나 앞의 달에 견줌에서 졌다고 확인된 묶음인지.
    has_lost: bool
    # 굳힌 줄. 굳히지 않은 달이면 None이다.
    settled: "SettledMonth | None" = None
    # 굳힌 것과 지금 다시 센 것이 다른 조건의 이름(묶음이 다르면 bundle, 바뀐 층이 다르면 change).
    differs: tuple[str, ...] = ()
    # 순수익의 견줌. 묻지 않은 달이면 None이다. 굳힌 달이어도 지금 읽은 답이다.
    comparison: MonthComparison | None = None

    def to_document(self) -> dict[str, Any]:
        """명령이 내는 JSON 값."""
        traded = [item.is_traded for item in self.days]
        return {
            "month": self.month,
            "status": self.status.value,
            "bundle": None if self.bundle is None else self.bundle.to_document(),
            "change": None if self.change is None else self.change.value,
            "trading_days": self.trading_days,
            "traded_days": None if None in traded else traded.count(True),
            "missed_days": None if None in traded else traded.count(False),
            "adjusted_days": sum(item.is_adjusted for item in self.days),
            "days": [
                {
                    "day": item.day.isoformat(),
                    "is_traded": item.is_traded,
                    "missed": item.missed,
                    "rejected_orders": item.rejected_orders,
                    "is_adjusted": item.is_adjusted,
                    "targets": item.targets,
                    "length": item.length,
                }
                for item in self.days
            ],
            "problems": [
                {"day": item.day.isoformat(), "run": item.run, "kind": item.kind, "is_resolved": item.is_resolved}
                for item in self.problems
            ],
            "conditions": [
                {"name": item.name, "is_met": item.is_met, "reasons": list(item.reasons)} for item in self.conditions
            ],
            "recount_from": self.recount_from,
            "has_lost": self.has_lost,
            "comparison": None if self.comparison is None else asdict(self.comparison),
            "settled": None
            if self.settled is None
            else {
                "at": self.settled.at,
                "outcome": self.settled.outcome.value,
                "never_qualified": self.settled.never_qualified,
                "note": self.settled.note,
                "differs": list(self.differs),
            },
        }


# ---- 사람의 표시 둘과 굳힌 달 ----------------------------------------------------------------


class MonthOutcome(enum.StrEnum):
    """굳힌 달에 그 묶음이 견줌에서 졌는지. UNKNOWN은 사람이 끝내 알 수 없다고 정한 달이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    LOST = "lost"
    NOT_LOST = "not_lost"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class SettledMonth:
    """굳힌 한 달. 그때의 묶음과 조건이고 뒤에 판이나 문턱이 바뀌어도 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    month: str
    at: str
    bundle: Bundle | None
    change: BundleChange | None
    conditions: tuple[Condition, ...]
    note: str | None = None

    @property
    def never_qualified(self) -> bool:
        """이기지 못했고 모자란 것이 자격뿐인데, 사람이 그때도 자격이 없었다고 정해 진 것이 아니게 굳힌 달인지."""
        return _lacks_only_qualification(self.conditions)

    @property
    def outcome(self) -> MonthOutcome:
        """조건에서 낸다. 따로 적은 값을 믿지 않는다."""
        if not _is_certain(self.conditions):
            return MonthOutcome.UNKNOWN
        return MonthOutcome.LOST if _is_lost(self.conditions) else MonthOutcome.NOT_LOST

    def to_document(self) -> dict[str, Any]:
        """굳힌 줄의 모양(type과 at은 따로 붙는다)."""
        return {
            "month": self.month,
            "outcome": self.outcome.value,
            "bundle": None if self.bundle is None else self.bundle.to_document(),
            "change": None if self.change is None else self.change.value,
            "conditions": [
                {"name": item.name, "is_met": item.is_met, "reasons": list(item.reasons)} for item in self.conditions
            ],
            "note": self.note,
        }

    @classmethod
    def from_document(cls, value: Mapping[str, Any]) -> "SettledMonth":
        """굳힌 줄에서 만든다. 틀리거나, 해시가 내용과 다르거나, 적힌 결과가 조건과 어긋나면 ValueError, KeyError, TypeError."""
        if value["sha256"] != _digest(value):
            raise ValueError("a settled line was changed")
        conditions = []
        for item in value["conditions"]:
            if item["is_met"] is not None and not isinstance(item["is_met"], bool):
                raise ValueError("is_met must be true, false or null")
            if not isinstance(item["reasons"], list):
                raise ValueError("reasons must be a list")
            conditions.append(
                Condition(name=item["name"], is_met=item["is_met"], reasons=tuple(_text(text) for text in item["reasons"]))
            )
        if tuple(item.name for item in conditions) != _SETTLED_NAMES:
            raise ValueError("a settled month has wrong conditions")
        found = cls(
            month=_month_text(value["month"]),
            at=value["at"],
            bundle=None if value["bundle"] is None else Bundle.from_document(value["bundle"]),
            change=None if value["change"] is None else BundleChange(value["change"]),
            conditions=tuple(conditions),
            note=require_reason(value["note"]),
        )
        if found.outcome != value["outcome"] or (found.bundle is None and found.outcome is MonthOutcome.LOST):
            raise ValueError("the outcome does not follow from the conditions")
        return found


@dataclass(frozen=True, slots=True, kw_only=True)
class BundleMarks:
    """사람이 닫은 묶음들, 체결의 견줌을 본 달들, 굳힌 달들.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """

    closed: tuple[Bundle, ...] = ()
    reviewed: frozenset[str] = field(default=frozenset())
    settled: tuple[SettledMonth, ...] = ()

    def settled_month(self, month: str) -> SettledMonth | None:
        """굳힌 달. 굳히지 않았으면 None이다."""
        return next((item for item in self.settled if item.month == month), None)

    def is_closed(self, bundle: Bundle) -> bool | None:
        """이 묶음이 닫혔는지. 닫힌 것과 같은지 정할 수 없으면 None이다."""
        found = [same_bundle(bundle, item) for item in self.closed]
        return True if True in found else None if None in found else False


def read_marks(paths: AccountPaths) -> BundleMarks:
    """표시 파일을 읽는다. 없으면 빈 것, 한 줄이라도 깨졌으면 BundleMonthError다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    path = paths.bundle_month_file
    try:
        # 링크는 따라가지 않는다. 끊긴 링크가 "닫힌 묶음 없음"으로 보이지 않게 한다.
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8", newline="") as stream:
            text = stream.read()
    except FileNotFoundError:
        return BundleMarks()
    except (OSError, UnicodeDecodeError) as error:
        raise BundleMonthError(f"{path.name} cannot be read: {type(error).__name__}") from None
    if text and not text.endswith("\n"):
        raise BundleMonthError(f"{path.name} ends with a cut line")
    closed, reviewed, settled = [], set(), {}
    # 까닭의 글에 든 줄 나눔 글자(U+2028 따위)로 나누지 않도록 "\n"으로만 나눈다.
    for number, line in enumerate(text.split("\n")[:-1], start=1):
        try:
            record = json.loads(line)
            require_aware(datetime.fromisoformat(record["at"]), "at")
            if record["type"] == "closed":
                if record["reason"] not in _CLOSE_REASONS:
                    raise ValueError("unknown reason")
                closed.append(Bundle.from_document(record["bundle"]))
            elif record["type"] == "fills_reviewed":
                reviewed.add(_month_text(record["month"]))
            elif record["type"] == "settled":
                found = SettledMonth.from_document(record)
                if found.month in settled:
                    raise ValueError("a month is settled twice")
                settled[found.month] = found
            else:
                raise ValueError("unknown type")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise BundleMonthError(f"{path.name} line {number} is broken") from None
    return BundleMarks(closed=tuple(closed), reviewed=frozenset(reviewed), settled=tuple(settled.values()))


def close_bundle(paths: AccountPaths, bundle: Bundle, *, reason: str, note: str | None, at: datetime) -> bool:
    """묶음을 닫는다. 이미 닫혔으면 적지 않고 False다. 포트폴리오를 모르는 묶음은 닫지 못한다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    if reason not in _CLOSE_REASONS:
        raise ValueError(f"reason must be one of {', '.join(_CLOSE_REASONS)}")
    require_reason(note)
    if bundle.choices is None:
        raise BundleMonthError("the portfolios of the bundle are not known, so it cannot be closed")
    return _append(
        paths,
        lambda marks: marks.is_closed(bundle) is not True,
        {"type": "closed", "reason": reason, "note": note, "bundle": bundle.to_document()},
        at,
    )


def mark_fills_reviewed(sources: MonthSources, month: str, *, at: datetime) -> bool:
    """그달의 체결 견줌을 사람이 보았다고 적는다. 달이 끝나기 앞이거나 그달의 모의 매매 기록이 없으면 BundleMonthError, 이미 적었으면 False다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    days = _month_days(sources.calendar, _month_text(month))
    if days is None:
        raise BundleMonthError("the trading days of the month are not known")
    if not _has_ended(days, require_aware(at, "at").astimezone(_SEOUL).date(), month):
        raise BundleMonthError(f"{month} is not over yet")
    journal = _read_journal(sources.paths)
    if journal is None or not any(run.day in days for run in journal.runs.values()):
        raise BundleMonthError(f"there is no paper trading record of {month} to review")
    record = {"type": "fills_reviewed", "month": month}
    return _append(sources.paths, lambda marks: month not in marks.reviewed, record, at)


def settle_month(
    sources: MonthSources,
    month: str,
    *,
    at: datetime,
    never_qualified: bool = False,
    give_up: bool = False,
    note: str | None = None,
) -> bool:
    """끝난 달의 결과를 한 줄로 굳힌다. 이미 굳혔으면 다시 세지 않고 False다. 다음 달 첫 거래일이 지나지 않았거나 결과가 아직
    모름이면 BundleMonthError다. 견줌에서 이기지 못했는데 모자란 것이 자격뿐인 달은 옛 판으로는 자격이 있었을 수 있으므로,
    사람이 처음부터 자격이 없었음을 확인한 never_qualified가 있어야 한다. give_up은 끝내 알 수 없는 달을 까닭(note)과 함께 모름으로 굳힌다(결과를 아는 달에는 쓰지 못함).

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    today = require_aware(at, "at").astimezone(_SEOUL).date()
    require_reason(note)
    if give_up and never_qualified:
        raise ValueError("a month is settled either as unknown or as never qualified")
    if (give_up or never_qualified) and not (note and note.strip()):
        raise ValueError("a reason is needed for what a person decides")
    if read_marks(sources.paths).settled_month(_month_text(month)) is not None:
        return False
    trading_days = _month_days(sources.calendar, month)
    until = _first_after(sources.calendar, trading_days) if trading_days else None
    if until is None:
        raise BundleMonthError("the trading days of the month and after it are not known")
    if today <= until:
        raise BundleMonthError(f"{month} can be settled after {until.isoformat()}")
    journal = _read_journal(sources.paths)
    if journal is None:
        raise BundleMonthError("the paper trading record cannot be read")
    counted = _count_alone(sources, journal, None, month, today)
    conditions = tuple(
        replace(item, reasons=_shortened(item.reasons)) for item in counted.conditions if item.name in _SETTLED_NAMES
    )
    is_certain = _is_certain(conditions)
    if not is_certain and not give_up:
        waiting = ", ".join(
            f"{item.name} ({item.reasons[0]})" if item.name == "net_return" else item.name
            for item in conditions
            if item.is_met is None
        )
        raise BundleMonthError(f"the result of {month} is not known yet: {waiting}")
    if is_certain and give_up:
        raise BundleMonthError(f"the result of {month} is known; settle it without --unknown")
    is_doubtful = _lacks_only_qualification(conditions)
    if is_doubtful and not never_qualified:
        raise BundleMonthError(
            f"the bundle of {month} did not win and only lacks qualification, which may have been lost to a newer "
            "version: close the bundle, or settle with --never-qualified"
        )
    if never_qualified and not is_doubtful:
        raise BundleMonthError(f"{month} does not need --never-qualified")
    found = SettledMonth(
        month=month,
        at=at.isoformat(),
        bundle=counted.bundle,
        change=counted.change,
        conditions=conditions,
        note=note,
    )
    limits = {
        "min_month_days": MIN_MONTH_DAYS,
        "min_traded_share": list(MIN_TRADED_SHARE),
        "compared_changes": sorted(COMPARED_CHANGES),
        "first_needs_replacement": FIRST_NEEDS_REPLACEMENT,
        "paper_policy_may_change": PAPER_POLICY_MAY_CHANGE,
    }
    record = {"type": "settled", "at": found.at, **found.to_document(), "limits": limits}
    record["sha256"] = _digest(record)
    return _append(sources.paths, lambda marks: marks.settled_month(month) is None, record, at)


def _append(
    paths: AccountPaths, is_new: Callable[[BundleMarks], bool], record: dict[str, Any], at: datetime
) -> bool:
    line = json.dumps({**record, "at": require_aware(at, "at").isoformat()}, ensure_ascii=False, sort_keys=True)
    path = paths.bundle_month_file
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            # 깨진 파일에는 덧붙이지 않는다(read_marks가 멈춤).
            if not is_new(read_marks(paths)):
                return False
            stream.write(line + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as error:
        raise BundleMonthError(f"{path.name} cannot be written: {type(error).__name__}") from None
    return True


# ---- 매매 기록과 그날의 목표 -----------------------------------------------------------------


@dataclass(slots=True)
class _Run:
    name: str
    day: date
    status: str | None = None
    placed: int = 0
    approved: int = 0
    rejected: int = 0
    has_error: bool = False
    is_adjusted: bool = False
    finished_at: int = 0
    # 기록의 마지막 줄이 이 회차의 것인지. 아니면 뒤에 기록이 이어졌으므로 여기서 잘린 것이 아니다.
    is_tail: bool = False


@dataclass(frozen=True, slots=True)
class _Journal:
    runs: dict[str, _Run]
    # 문제를 푸는 것: 계좌 받아들이기와 탈 없이 끝난 회차의 (줄 번호, 날).
    cures: tuple[tuple[int, date], ...]
    # 계좌를 처음 받아들인 날.
    adopted_on: date


def _read_journal(paths: AccountPaths) -> _Journal | None:
    """매매 기록의 회차들. 없거나 깨졌거나 모의 계좌의 것이 아니면 None(모름)이다."""
    try:
        records = OrderJournal(paths.folder).records()
        mode, runs, cures, adopted_on, record = None, {}, [], None, {}
        for number, record in enumerate(records):
            kind = record["type"]
            if kind not in RECORD_KINDS:
                return None
            if kind == "adopted":
                mode = record["snapshot"]["mode"]
                day = datetime.fromisoformat(record["at"]).astimezone(_SEOUL).date()
                cures.append((number, day))
                adopted_on = adopted_on or day
            elif kind == "run_started":
                run = _Run(record["run"], date.fromisoformat(record["day"]), finished_at=number)
                runs[run.name] = run
            elif kind == "decision":
                run = runs[record["run"]]
                if record["approved"]:
                    run.approved += 1
                else:
                    run.rejected += 1
            elif kind == "adjusted":
                runs[record["run"]].is_adjusted = True
            elif kind == "error":
                runs[record["run"]].has_error = True
            elif kind == "run_finished":
                run = runs[record["run"]]
                run.status, run.placed, run.finished_at = _text(record["status"]), int(record["placed"]), number
                if run.status == RunStatus.DONE and not run.has_error:
                    cures.append((number, run.day))
        if record.get("run") in runs:
            runs[record["run"]].is_tail = True
    except (JournalError, KeyError, TypeError, ValueError):
        return None
    if mode != "paper" or adopted_on is None or adopted_on.year < _FIRST_YEAR:
        return None
    return _Journal(runs, tuple(cures), adopted_on)


def _problems(journal: _Journal, days: Sequence[date], until: date | None) -> tuple[RecordProblem, ...]:
    found = []
    limit = days[-1] if until is None else until
    for run in journal.runs.values():
        if run.day not in days or (run.status in _NOT_PROBLEMS and not run.has_error):
            continue
        # 상태가 done인데 오류 줄이 있으면 주문 뒤의 계좌 조회가 실패한 것이다.
        kind = "unfinished" if run.status is None else "error" if run.status in _NOT_PROBLEMS else run.status
        resolved = any(number > run.finished_at and day <= limit for number, day in journal.cures)
        found.append(RecordProblem(day=run.day, run=run.name, kind=kind, is_resolved=resolved))
    return tuple(found)


def _read_day(sources: MonthSources, journal: _Journal | None, day: date) -> BundleDay:
    run = None if journal is None else journal.runs.get(f"{day.isoformat()}-daily")
    try:
        state = _read_object(sources.paths.service_days_dir / f"{day.isoformat()}.json")
        targets = state.get("targets")
        failed = None if targets is None else targets["status"] == "failed"
    except FileNotFoundError:
        state, failed = None, None
    except (OSError, ValueError, KeyError, TypeError):
        state, failed = {}, False
    missed = None
    if journal is None:
        is_traded = None
    else:
        missed = None if _has_gap(run, state) else _missed(run, state, failed)
        is_traded = None if _has_gap(run, state) else missed is None
    copy = sources.paths.service_targets_dir / f"{day.isoformat()}.json"
    common = {
        "day": day,
        "is_traded": is_traded,
        "has_gap": journal is not None and _has_gap(run, state),
        "missed": missed,
        "rejected_orders": 0 if run is None else run.rejected,
        "is_adjusted": run is not None and run.is_adjusted,
    }
    if failed and run is not None:
        # 목표를 만들지 못했다는데 회차가 있다. 무엇으로 주문했는지 모른다.
        return BundleDay(**common, targets="unknown")
    if not failed and (failed is False or run is not None or journal is None or copy.exists()):
        return _with_targets(sources, common, state, copy)
    # 목표가 없던 날: 만들지 못했거나, 아무 기록도 없고 기록에도 회차가 없다.
    return BundleDay(**common)


def _has_gap(run: _Run | None, state: Mapping[str, Any] | None) -> bool:
    """매매 서비스가 주문 회차가 끝까지 돌았다고(종료 0, 일부 거부의 3) 적었는데 주문 기록에는 그 회차가 없거나, 끝난
    줄 없이 기록이 그 회차에서 끝나는지. 끝난 줄이 없어도 뒤에 다른 줄이 있으면 주문 가운데 죽었다 다시 켜진 날(already_ran, 종료 0)이다.
    """
    order = (state or {}).get("order")
    if not isinstance(order, dict) or order.get("status") != "done" or order.get("exit_code") not in (EXIT_OK, EXIT_REJECTED):
        return False
    return run is None or (run.status is None and run.is_tail)


def _gap_after(sources: MonthSources, journal: _Journal, until: date, today: date) -> date | None:
    """until 뒤의 빈틈 가운데 그달까지 닿을 수 있는 것의 날. until이나 그 뒤의 줄이 먼저 있으면 그달의 기록은 온전하므로 None이다."""
    seen = {run.day for run in journal.runs.values()} | {day for _, day in journal.cures}
    day = until
    while day <= today:
        try:
            state = _read_object(sources.paths.service_days_dir / f"{day.isoformat()}.json")
        except (OSError, ValueError):
            state = None
        if _has_gap(journal.runs.get(f"{day.isoformat()}-daily"), state):
            return day
        if day in seen:
            return None
        day += timedelta(days=1)
    return None


def _missed(run: _Run | None, state: Mapping[str, Any] | None, failed: bool | None) -> str | None:
    """매매하지 않은 까닭의 이름. 매매했으면 None이다. 바꿀 것이 없어 주문이 없던 날은 매매한 날이다."""
    if run is not None:
        if run.status is None:
            return "unfinished"
        if run.status != RunStatus.DONE:
            return run.status
        return "all_rejected" if run.rejected and not run.approved else None
    if failed:
        return "no_targets"
    approval = (state or {}).get("approval")
    return approval if approval in ("rejected", "expired", "skipped") else "no_run"


def _with_targets(
    sources: MonthSources, common: Mapping[str, Any], state: Mapping[str, Any] | None, copy: Path
) -> BundleDay:
    """그날 주문에 쓴 목표의 사본에서 묶음을 읽는다. 상태 파일의 해시와 다르면 모름이다."""
    try:
        content = copy.read_bytes()
        if state is None or hashlib.sha256(content).hexdigest() != state["targets"]["sha256"]:
            return BundleDay(**common, targets="unknown")
        file = json.loads(content)
        if file["day"] != common["day"].isoformat():
            return BundleDay(**common, targets="unknown")
        if file["experiment_id"] is None:
            return BundleDay(**common, targets="cash" if file.get("chosen_by") == "none" else "unknown")
        if file.get("allocation") is None:
            return BundleDay(**common, targets="no_policy")
        length = None if file.get("full_history") is None else file["full_history"]["used"]
        if length not in (None, "full", "tested"):
            raise ValueError("unknown length")
        fingerprint = file["allocation"].get("fingerprint")
        return BundleDay(
            **common,
            targets="known",
            bundle=read_bundle(file, sources),
            length=length,
            fingerprint=None if fingerprint is None else _text(fingerprint),
            file=file,
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return BundleDay(**common, targets="unknown")


def read_bundle(file: Mapping[str, Any], sources: MonthSources) -> Bundle:
    """목표 파일에서 묶음의 이름을 얻는 한곳. 틀린 모양이면 ValueError, KeyError, TypeError다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    allocation = file["allocation"]
    choices, setting = _ask(sources.choices, file), _ask(sources.setting, file)
    return Bundle(
        experiment_id=_text(file["experiment_id"]),
        rule=_text(allocation["rule"]),
        trial=_number(allocation["trial"]),
        choices=_sorted_choices(choices.values()) if choices else None,
        setting=None if setting is None else _canonical(setting),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class EntryCheck:
    """실전에 넣을 묶음과 그 목표 파일. problems가 비어야 넣을 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """

    file: Mapping[str, Any] | None
    bundle: Bundle | None
    problems: tuple[str, ...]


def check_entry(sources: MonthSources, month: str, live: Bundle | None, *, today: date, last_day: date) -> EntryCheck:
    """month에 지킨 모의의 묶음을 지금 실전에 넣어도 되는지. live는 지금 실전의 묶음, last_day는 가장 최근 거래일이다.

    모르는 것도 problems에 든다. 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    problems = []
    if _next_month(_month_text(month)) != today.isoformat()[:7]:
        problems.append(f"{month}은 가장 최근에 끝난 달이 아니다")
    report = count_month(sources, month, today=today)
    if report.status is not MonthStatus.MET:
        failed = [item.name for item in report.conditions if item.is_met is not True]
        problems.append(f"{month}의 결과가 {report.status.value}다({', '.join(failed)})")
    if report.differs:
        problems.append(f"굳힌 달과 지금 다시 센 것이 다르다({', '.join(report.differs)})")
    if unsettled := _unsettled(sources, month):
        problems.append(f"굳히지 않은 달이 있다({', '.join(unsettled)})")
    day = _read_day(sources, _read_journal(sources.paths), last_day)
    if day.bundle is None or day.bundle.choices is None or day.bundle.setting is None:
        problems.append(f"모의가 {last_day}에 쓴 묶음을 모른다")
        return EntryCheck(file=None, bundle=None, problems=tuple(problems))
    if report.bundle is None or same_bundle(day.bundle, report.bundle) is not True:
        problems.append(f"모의가 {last_day}에 쓴 묶음이 {month}의 묶음과 같지 않다")
    if day.length != "full":
        problems.append(f"모의의 {last_day} 목표가 모든 날로 배운 것이 아니다")
    change = bundle_change(live, day.bundle)
    if change is BundleChange.NONE:
        problems.append("이미 실전에 든 묶음이다")
    elif change is None or change is not report.change:
        problems.append(f"지금 실전에서 바뀌는 층이 {month}에 센 것과 다르다")
    qualified = _qualified(sources, [day], report.change)
    if qualified.is_met is not True:
        problems.append(f"지금의 판으로 자격이 없거나 모른다({', '.join(_shortened(qualified.reasons))})")
    return EntryCheck(file=day.file, bundle=day.bundle, problems=tuple(problems))


def _unsettled(sources: MonthSources, month: str) -> list[str]:
    """모의가 받아들인 달부터 month까지 가운데 굳히지 않은 달. 알 수 없으면 month다."""
    journal = _read_journal(sources.paths)
    try:
        marks = read_marks(sources.paths)
    except BundleMonthError:
        return [month]
    if journal is None:
        return [month]
    found, at = [], min(journal.adopted_on.isoformat()[:7], month)
    while at <= month:
        if marks.settled_month(at) is None:
            found.append(at)
        at = _next_month(at)
    return found


# ---- 한 달 -------------------------------------------------------------------------------


def count_month(sources: MonthSources, month: str, *, today: date) -> MonthReport:
    """month(YYYY-MM)를 기록에서 다시 센다. 굳힌 달이면 굳힌 조건을 쓰고 다시 센 것과 다른 곳을 differs에 낸다. 아무것도 쓰지
    않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    journal = _read_journal(sources.paths)
    try:
        marks = read_marks(sources.paths)
    except BundleMonthError:
        marks = None
    counted = _count_alone(sources, journal, marks, _month_text(month), today)
    settled = None if marks is None else marks.settled_month(month)
    differs: tuple[str, ...] = ()
    if settled is not None:
        counted, differs = _with_settled(counted, settled, _reviewed(marks, month, True))
    bundle = counted.bundle
    is_closed = None if marks is None or bundle is None else marks.is_closed(bundle)
    lost = _lost_before(sources, journal, marks, month, bundle, today)
    if settled is not None and settled.outcome is MonthOutcome.UNKNOWN and bundle is not None:
        lost.append((f"gave_up:{month}", True))
    reasons = (*(("closed",) if is_closed else ()), *(reason for reason, answer in lost if answer))
    unknown = (*(("unknown",) if is_closed is None else ()), *(reason for reason, answer in lost if answer is None))
    is_open = False if reasons else None if unknown else True
    shown = tuple(reason for reason, answer in lost if answer is False)
    conditions = tuple(
        replace(item, reasons=_shortened(item.reasons))
        for item in (*counted.conditions, Condition(name="not_closed", is_met=is_open, reasons=(*(reasons or unknown), *shown)))
    )
    # 달력을 모르면 끝났는지도 모르므로 도는 중으로 보이지 않는다.
    status = _status(conditions, counted.has_ended or counted.trading_days is None)
    return MonthReport(
        month=month,
        status=status,
        bundle=bundle,
        change=counted.change,
        days=counted.days,
        trading_days=None if counted.trading_days is None else len(counted.trading_days),
        problems=counted.problems,
        conditions=conditions,
        recount_from=_next_month(month) if status is MonthStatus.NOT_MET else None,
        has_lost=_is_lost(counted.conditions) is True or any(reason.startswith("lost:") for reason, _ in lost),
        settled=settled,
        differs=differs,
        comparison=counted.comparison,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Counted:
    """앞의 달들과 표시를 보지 않고 센 한 달. 조건에 not_closed가 없다."""

    bundle: Bundle | None
    change: BundleChange | None
    days: tuple[BundleDay, ...]
    trading_days: tuple[date, ...] | None
    has_ended: bool
    problems: tuple[RecordProblem, ...]
    conditions: tuple[Condition, ...]
    comparison: MonthComparison | None


def _count_alone(
    sources: MonthSources, journal: _Journal | None, marks: BundleMarks | None, month: str, today: date
) -> _Counted:
    trading_days = _month_days(sources.calendar, month)
    past = [
        day
        for day in trading_days or ()
        if day < today or (day == today and _is_finished(journal, day))
    ]  # fmt: skip
    days = [_read_day(sources, journal, day) for day in past]
    known = [item for item in days if item.bundle is not None]
    bundle = known[-1].bundle if known else None
    is_live_known, live = _live(sources, month)
    if not is_live_known:
        change = None
    elif live is None:
        change = BundleChange.FIRST
    else:
        change = None if bundle is None else bundle_change(live, bundle)
    has_ended = trading_days is not None and _has_ended(trading_days, today, month)
    until = _first_after(sources.calendar, trading_days) if trading_days else None
    problems = () if journal is None or not trading_days else _problems(journal, trading_days, until)
    gaps = tuple(f"no_record:{item.day.isoformat()}" for item in days if item.has_gap)
    if until is not None and until <= today and _read_day(sources, journal, until).has_gap:
        gaps += (f"no_record:{until.isoformat()}",)  # 문제를 푼 회차가 사라졌을 수 있다
    elif until is not None and journal is not None and (later := _gap_after(sources, journal, until, today)):
        gaps += (f"no_record:{later.isoformat()}",)
    enough = _days_enough(days, trading_days)
    if gaps and enough.is_met is False:
        enough = Condition(name="days", is_met=None, reasons=gaps)  # 회차가 없는 다른 날도 잘린 것일 수 있다
    # 지난달 마지막 날의 원주가는 다음 달 첫 거래일에 확정되므로 그날이 지나야 견준다.
    judged_on = until if until is not None and until < today else None
    net_return, comparison = _compared(sources, live, known[-1] if known else None, change, month, judged_on)
    conditions = (
        _one_bundle(sources, journal, days, _odd_runs(journal, trading_days, month)),
        _all_days(days),
        _qualified(sources, days, change),
        _policy_allowed(bundle),
        enough,
        # 기록에 빈틈이 있으면 남은 문제도, 풀린 문제도 믿을 수 없다.
        Condition(name="problems", is_met=None, reasons=gaps)
        if gaps
        else _problems_resolved(journal, problems, has_ended, until, today),
        _reviewed(marks, month, has_ended),
        net_return,
    )
    return _Counted(
        bundle=bundle,
        change=change,
        days=tuple(days),
        trading_days=None if trading_days is None else tuple(trading_days),
        has_ended=has_ended,
        problems=problems,
        conditions=conditions,
        comparison=comparison,
    )


def _live(sources: MonthSources, month: str) -> tuple[bool, Bundle | None]:
    """그달의 실전 묶음을 아는지와 그 묶음. 없으면 (True, None)이다."""
    try:
        return True, sources.live(month)
    except Exception:  # noqa: BLE001 - 답을 얻지 못한 것은 "실전이 없음"이 아니라 모름이다
        return False, None


def _is_lost(conditions: Sequence[Condition]) -> bool | None:
    """견줌에서 진 달인지. 채우지 못한 달은 진 것이 아니다. 체결의 견줌을 보았는지는 묻지 않는다(잊어도 진 것이다)."""
    met = {item.name: item.is_met for item in conditions}
    others = _all(value for name, value in met.items() if name not in ("net_return", "fills_reviewed", "not_closed"))
    return _all([others, None if met["net_return"] is None else not met["net_return"]])


def _is_certain(conditions: Sequence[Condition]) -> bool:
    """더 기다려도 결과가 바뀌지 않는지: 견줌이 아닌 조건 하나가 거짓이거나(채우지 못한 달) 모두 안다."""
    return any(item.is_met is False and item.name != "net_return" for item in conditions) or all(
        item.is_met is not None for item in conditions
    )


def _lacks_only_qualification(conditions: Sequence[Condition]) -> bool:
    """견줌에서 이기지 못했거나 견줌을 모르는데 모자란 것이 자격뿐인지. 옛 판으로는 자격이 있어 진 달일 수 있다."""
    met = {item.name: item.is_met for item in conditions}
    lacking = {name for name, value in met.items() if value is False and name != "net_return"}
    return lacking == {"qualified"} and met["net_return"] is not True


def _digest(record: Mapping[str, Any]) -> str:
    """굳힌 줄의 내용의 해시. sha256 칸은 뺀다."""
    content = {name: value for name, value in record.items() if name != "sha256"}
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()


def _month_bundle(sources: MonthSources, journal: _Journal, month: str) -> Bundle | None:
    """그달의 마지막으로 아는 묶음. 자격과 견줌은 묻지 않는다."""
    for day in reversed(_month_days(sources.calendar, month) or ()):
        found = _read_day(sources, journal, day).bundle
        if found is not None:
            return found
    return None


def _with_settled(counted: _Counted, settled: SettledMonth, reviewed: Condition) -> tuple[_Counted, tuple[str, ...]]:
    """다시 센 달에 굳힌 조건을 넣은 것과, 둘이 다른 곳의 이름."""
    kept = {item.name: item for item in settled.conditions} | {reviewed.name: reviewed}
    differs = [
        item.name for item in counted.conditions if item.name != reviewed.name and item.is_met is not kept[item.name].is_met
    ]
    if counted.bundle != settled.bundle and (
        counted.bundle is None or settled.bundle is None or same_bundle(counted.bundle, settled.bundle) is not True
    ):
        differs.append("bundle")
    if counted.change is not settled.change:
        differs.append("change")
    conditions = tuple(kept[item.name] for item in counted.conditions)
    return replace(
        counted, bundle=settled.bundle, change=settled.change, has_ended=True, conditions=conditions
    ), tuple(differs)


def _with_qualified(conditions: Sequence[Condition], is_met: bool | None) -> list[Condition]:
    return [replace(item, is_met=is_met) if item.name == "qualified" else item for item in conditions]


def _lost_before(
    sources: MonthSources,
    journal: _Journal | None,
    marks: BundleMarks | None,
    month: str,
    bundle: Bundle | None,
    today: date,
) -> list[tuple[str, bool | None]]:
    """month 앞의 달 가운데 이 묶음이 견줌에서 진 달(참), 졌는지 모르는 달(None), 막지 않고 드러내기만 할 것(거짓)의 까닭. 사람이
    닫기를 잊어도 막는다.

    굳힌 달은 굳힌 줄로 안다. 굳히지 않은 달은 다시 센다. 그 자격은 지금의 판으로 다시 본 것이라, 거짓이어도 그때도 없었다는
    뜻이 아니다. 앞달의 자격 없음은 모름으로 센다.
    """
    if journal is None:
        return [(f"unknown:{month}", None)]
    found: list[tuple[str, bool | None]] = []
    settled = {} if marks is None else {item.month: item for item in marks.settled if item.month < month}
    for item in sorted(settled.values(), key=lambda item: item.month):
        if item.bundle is None:
            if item.outcome is MonthOutcome.UNKNOWN:
                # 어느 묶음의 달이었는지도 모른 채 굳힌 앞달은 아무 묶음도 막지 않는다.
                found.append((f"gave_up:{item.month}", False))
            continue
        # 굳힌 이름이 다시 읽은 이름과 뚜렷이 다르면 줄이나 사본이 바뀌었거나 이름을 읽는 법이 바뀐 것이다.
        now = _month_bundle(sources, journal, item.month)
        is_changed = now is not None and same_bundle(now, item.bundle) is False
        if item.outcome is MonthOutcome.NOT_LOST:
            if item.never_qualified and bundle is not None and same_bundle(bundle, item.bundle) is not False:
                found.append((f"never_qualified:{item.month}", False))
            if is_changed:
                found.append((f"bundle_differs:{item.month}", False))
            continue
        is_same = None if bundle is None else same_bundle(bundle, item.bundle)
        if item.outcome is MonthOutcome.UNKNOWN and is_same is None and bundle is not None and bundle.choices is not None:
            is_same = True  # 굳힌 묶음의 모르는 칸은 끝내 모른다. 다르다고 할 수 없으면 막는다.
        if is_same is not False:
            kind = "unknown" if is_same is None else "lost" if item.outcome is MonthOutcome.LOST else "gave_up"
            found.append((f"{kind}:{item.month}", is_same))
        if is_changed:
            # 다시 읽은 이름으로는 이 묶음의 달일 수 있으면 졌는지 모른다.
            may_be_this = is_same is False and (bundle is None or same_bundle(bundle, now) is not False)
            found.append((f"bundle_differs:{item.month}", None if may_be_this else False))
    earlier = journal.adopted_on.isoformat()[:7]
    # 받아들이기 앞에는 회차가 있을 수 없다. 있으면 언제부터 셀지 모르는 기록이다.
    started = {run.day.isoformat()[:7] for run in journal.runs.values()}
    found += [(f"unknown:{day}", None) for day in sorted(started) if day < min(earlier, month) and day not in settled]
    while earlier < month:
        if earlier not in settled and _live(sources, earlier) != (True, None):  # 실전 묶음이 없던 달에는 질 수 없다
            counted = _count_alone(sources, journal, marks, earlier, today)
            is_same = None if bundle is None or counted.bundle is None else same_bundle(bundle, counted.bundle)
            has_qualified = all(item.is_met is True for item in counted.conditions if item.name == "qualified")
            conditions = counted.conditions if has_qualified else _with_qualified(counted.conditions, None)
            answer = _all([_is_lost(conditions), is_same])
            # 자격만 있었으면 진 달이다. 사람이 무엇을 볼지 알도록 다른 모름과 가른다.
            is_beaten = is_same is True and _is_lost(_with_qualified(counted.conditions, True)) is True
            if answer is not False:
                kind = "lost" if answer else "lost_unqualified" if is_beaten else "unknown"
                found.append((f"{kind}:{earlier}", answer))
        earlier = _next_month(earlier)
    return found


def _status(conditions: Sequence[Condition], has_ended: bool) -> MonthStatus:
    met = {item.name: item.is_met for item in conditions}
    if met["not_closed"] is False:
        return MonthStatus.CLOSED
    if _is_lost(conditions):
        return MonthStatus.LOST
    # 견줌에서 졌어도 다른 조건이 모자라거나 모름이면 진 것으로 정하지 않는다.
    if any(value is False for name, value in met.items() if name != "net_return"):
        return MonthStatus.NOT_MET
    if not has_ended:
        return MonthStatus.RUNNING
    waiting = {name for name, value in met.items() if not value}
    if not waiting:
        return MonthStatus.MET
    is_unmarked = any(item.reasons == ("not_reviewed",) for item in conditions)
    return MonthStatus.TO_REVIEW if waiting == {"fills_reviewed"} and is_unmarked else MonthStatus.UNKNOWN


def _odd_runs(journal: _Journal | None, trading_days: Sequence[date] | None, month: str) -> list[str]:
    """그달의 회차 가운데 아침의 회차가 아니거나 거래일이 아닌 날의 것. 무엇으로 주문했는지 기록에서 알 수 없다."""
    found = []
    for run in () if journal is None else journal.runs.values():
        day = run.day.isoformat()
        if run.name.endswith("-daily") and run.name != f"{day}-daily" and month in (day[:7], run.name[:7]):
            # 이름의 날과 적힌 날이 다르다. 어느 날의 주문인지 모르므로 두 달 모두 모름이다.
            found.append(f"wrong_day:{run.name.removesuffix('-daily')[:10]}")
            continue
        if day[:7] != month:
            continue
        if run.name != f"{day}-daily":
            found.append(f"other_run:{day}")
        if trading_days is not None and run.day not in trading_days:
            found.append(f"not_trading_day:{day}")
    return found


def _one_bundle(
    sources: MonthSources, journal: _Journal | None, days: Sequence[BundleDay], odd: Sequence[str]
) -> Condition:
    """첫 거래일부터 한 묶음(배운 길이와 정책의 지문까지)이었는가. 목표가 없던 날은 건너뛴다."""
    name = "one_bundle"
    if not days:
        return Condition(name=name, is_met=None, reasons=("no_days",))
    seen = [item for item in days if item.targets != "none"]
    if days[0].targets == "none":
        # 첫 거래일에 목표가 없었으면 그 앞의 마지막 목표가 이미 이 묶음이어야 첫날부터 센다.
        before = _last_before(sources, journal, days[0].day)
        if before is None:
            return Condition(name=name, is_met=None, reasons=("unknown_start",))
        seen.insert(0, before)
    for item in seen:
        if item.targets in ("cash", "no_policy"):
            return Condition(name=name, is_met=False, reasons=(f"{item.targets}:{item.day.isoformat()}",))
    known = [item for item in seen if item.bundle is not None]
    unknown = [f"unknown:{item.day.isoformat()}" for item in seen if item.bundle is None]
    for one, other in zip(known, known[1:], strict=False):
        same = same_bundle(one.bundle, other.bundle)  # type: ignore[arg-type]
        if same is False:
            return Condition(name=name, is_met=False, reasons=(f"changed:{other.day.isoformat()}",))
        if (one.length, one.fingerprint) != (other.length, other.fingerprint):
            return Condition(name=name, is_met=False, reasons=(f"model_changed:{other.day.isoformat()}",))
        if same is None:
            unknown.append(f"unknown:{other.day.isoformat()}")
    # 포트폴리오를 모르면 하루뿐이어도 무엇이 돌았는지 모른다.
    unknown += [f"unknown:{item.day.isoformat()}" for item in known if item.bundle.choices is None]  # type: ignore[union-attr]
    # 강화학습인데 지문이 없으면 가운데서 정책이 바뀌었는지 모른다.
    unknown += [
        f"no_fingerprint:{item.day.isoformat()}"
        for item in known
        if item.fingerprint is None and item.bundle.rule != SIMPLE_RULE  # type: ignore[union-attr]
    ]
    unknown += odd
    return Condition(name=name, is_met=None if unknown else True, reasons=tuple(sorted(set(unknown))))


def _last_before(sources: MonthSources, journal: _Journal | None, day: date) -> BundleDay | None:
    for back in range(1, _LOOK_BACK_DAYS + 1):
        earlier = day - timedelta(days=back)
        is_trading = _is_trading_day(sources.calendar, earlier)
        if is_trading is None:
            return None
        if is_trading:
            found = _read_day(sources, journal, earlier)
            if found.targets != "none":
                return None if found.targets == "unknown" else found
    return None


def _all_days(days: Sequence[BundleDay]) -> Condition:
    """날마다 모든 날로 다시 배운 1층의 목표였는가. 시험한 길이로 돌아간 뒤의 것도 든다."""
    known = [item for item in days if item.bundle is not None]
    missing = tuple(item.day.isoformat() for item in known if item.length is None)
    is_known = bool(known) and all(item.targets != "unknown" for item in days)
    return Condition(
        name="full_history", is_met=False if missing else True if is_known else None, reasons=missing[:1]
    )


def _qualified(sources: MonthSources, days: Sequence[BundleDay], change: BundleChange | None) -> Condition:
    name = "qualified"
    needs_replacement = FIRST_NEEDS_REPLACEMENT or change is not BundleChange.FIRST
    known = [item for item in days if item.bundle is not None]
    unknown = [f"day:{item.day.isoformat()}" for item in days if item.targets == "unknown"]
    answers = (_ask(sources.qualify, {item.day: item.file for item in known}) or {}) if known else {}
    for item in known:
        found = answers.get(item.day)
        if found is None:
            unknown.append(f"day:{item.day.isoformat()}")
            continue
        if not needs_replacement:
            found = without_replacement(found)
        reasons, is_qualified = tuple(found.reasons), found.is_qualified
        if is_qualified is False:
            return Condition(name=name, is_met=False, reasons=(f"day:{item.day.isoformat()}", *reasons))
        if is_qualified is not True:
            unknown += found.unknown or (f"day:{item.day.isoformat()}",)
    if not known:
        unknown.append("no_bundle")
    return Condition(name=name, is_met=None if unknown else True, reasons=tuple(dict.fromkeys(unknown)))


def without_replacement(found: Qualification) -> Qualification:
    """시도 33을 바꾸는 조건을 보지 않는 때(FIRST_NEEDS_REPLACEMENT가 거짓인 첫 묶음)의 자격.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    if found.is_qualified is not False or REPLACEMENT_REASON not in found.reasons:
        return found
    reasons = tuple(reason for reason in found.reasons if reason != REPLACEMENT_REASON)
    # 그것만 모자랐어도 읽지 못한 쪽이 있으면 자격이 있는 것이 아니라 모름이다.
    return replace(found, reasons=reasons, is_qualified=False if reasons else None if found.unknown else True)


def _policy_allowed(bundle: Bundle | None) -> Condition:
    if bundle is None:
        return Condition(name="policy_allowed", is_met=None, reasons=("unknown",))
    is_waiting = bundle.rule == SIMPLE_RULE and not PAPER_POLICY_MAY_CHANGE
    return Condition(
        name="policy_allowed", is_met=not is_waiting, reasons=("waiting_for_answer",) if is_waiting else ()
    )


def _days_enough(days: Sequence[BundleDay], trading_days: Sequence[date] | None) -> Condition:
    if trading_days is None:
        return Condition(name="days", is_met=None, reasons=("no_calendar",))
    traded = sum(item.is_traded is True for item in days)
    missed = sum(item.is_traded is False for item in days)
    total = len(trading_days)
    # 남은 날과 모르는 날을 모두 매매했다고 보아도 모자라면 이미 채울 수 없다.
    if not enough_days(total - missed, total):
        return Condition(name="days", is_met=False, reasons=("too_few",))
    is_known = traded + missed == total
    return Condition(name="days", is_met=True if is_known else None, reasons=() if is_known else ("not_all_days",))


def _problems_resolved(
    journal: _Journal | None,
    problems: Sequence[RecordProblem],
    has_ended: bool,
    until: date | None,
    today: date,
) -> Condition:
    if journal is None:
        return Condition(name="problems", is_met=None, reasons=("unknown",))
    if has_ended and until is None:
        # 다음 달의 첫 거래일(다음 해의 휴장일)을 모르면 언제까지 풀어야 하는지 모른다.
        return Condition(name="problems", is_met=None, reasons=("no_calendar",))
    left = tuple(f"{item.kind}:{item.day.isoformat()}" for item in problems if not item.is_resolved)
    if left:
        return Condition(name="problems", is_met=False if until is not None and today > until else None, reasons=left)
    return Condition(
        name="problems", is_met=True if has_ended else None, reasons=() if has_ended else ("not_over",)
    )


def _reviewed(marks: BundleMarks | None, month: str, has_ended: bool) -> Condition:
    is_marked = marks is not None and month in marks.reviewed
    reason = "unknown" if marks is None else "not_reviewed" if has_ended else "not_over"
    is_met = True if is_marked and has_ended else None
    return Condition(name="fills_reviewed", is_met=is_met, reasons=() if is_met else (reason,))


def _compared(
    sources: MonthSources,
    live: Bundle | None,
    day: BundleDay | None,
    change: BundleChange | None,
    month: str,
    judged_on: date | None,
) -> tuple[Condition, MonthComparison | None]:
    """순수익의 조건과 견줌의 답. 1층이나 2층이 바뀐 달에는 답을 보이기만 한다."""
    name = "net_return"
    if change is None:
        return Condition(name=name, is_met=None, reasons=("unknown",)), None
    found = None
    if judged_on is not None and live is not None and day is not None and change is not BundleChange.NONE:
        found = _ask(sources.compare, MonthQuestion(month=month, live=live, day=day, judged_on=judged_on))
        if not isinstance(found, MonthComparison) or not isinstance(found.is_larger, bool | None):
            found = MonthComparison(is_larger=None, reason="unknown", message="the comparison gave no answer")
    if change.value not in COMPARED_CHANGES:
        return Condition(name=name, is_met=True, reasons=("shown_only",)), found
    if found is None:
        return Condition(name=name, is_met=None, reasons=("not_over",)), None
    won = found.is_larger
    reasons = (found.reason or "unknown",) if won is None else () if won else ("not_better",)
    return Condition(name=name, is_met=won, reasons=reasons), found


# ---- 작은 것들 -----------------------------------------------------------------------------


def _ask(function: Callable[..., Any], *args: Any) -> Any:
    """밖에서 받은 함수를 부른다. 실패하면 모름이다."""
    try:
        return function(*args)
    except Exception:  # noqa: BLE001 - 답을 얻지 못한 것은 아니요가 아니라 모름이다
        return None


def _shortened(reasons: tuple[str, ...]) -> tuple[str, ...]:
    rest = len(reasons) - _SHOWN_REASONS
    return reasons if rest <= 0 else (*reasons[:_SHOWN_REASONS], f"more:{rest}")


def _all(values: Iterable[bool | None]) -> bool | None:
    found = list(values)
    return False if False in found else None if None in found else True


def _is_finished(journal: _Journal | None, day: date) -> bool:
    run = None if journal is None else journal.runs.get(f"{day.isoformat()}-daily")
    return run is not None and run.status is not None


def _is_trading_day(calendar: TradingDayCalendar, day: date) -> bool | None:
    return _ask(calendar.is_trading_day, day)


def _month_days(calendar: TradingDayCalendar, month: str) -> list[date] | None:
    year, number = int(month[:4]), int(month[5:])
    days = [date(year, number, day + 1) for day in range(month_calendar.monthrange(year, number)[1])]
    found = [_is_trading_day(calendar, day) for day in days]
    return None if None in found else [day for day, is_open in zip(days, found, strict=True) if is_open]


def _first_after(calendar: TradingDayCalendar, trading_days: Sequence[date]) -> date | None:
    """그달 뒤의 첫 거래일. 달력을 모르면 None이다."""
    for ahead in range(1, _LOOK_BACK_DAYS + 1):
        day = trading_days[-1] + timedelta(days=ahead)
        is_trading = _is_trading_day(calendar, day)
        if is_trading is None:
            return None
        if is_trading:
            return day
    return None


def _has_ended(trading_days: Sequence[date], today: date, month: str) -> bool:
    return today > trading_days[-1] if trading_days else today.isoformat()[:7] > month


def _next_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:])
    return f"{year + number // 12:04d}-{number % 12 + 1:02d}"


def _month_text(value: object) -> str:
    if not isinstance(value, str) or len(value) != 7:
        raise ValueError(f"month must be YYYY-MM, got {value!r}")
    try:
        date.fromisoformat(f"{value}-01")
    except ValueError:
        raise ValueError(f"month must be YYYY-MM, got {value!r}") from None
    return value


def _read_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} is not an object")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"expected a name, got {value!r}")
    return value


def _number(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"expected a number, got {value!r}")
    return value


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sorted_choices(values: Iterable[object]) -> tuple[str, ...]:
    return tuple(sorted(_canonical(value) for value in values))
