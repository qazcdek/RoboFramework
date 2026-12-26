"""탐색 자리의 장부: 기다리는 줄, 들어오고 나가는 일, 두 계좌의 날마다 차이와 판단, 그 파일들.

@doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
"""

import fcntl
import json
import os
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.backtest import AccountLine
from roboframework.models import WaitingCandidate, judge, least_allocated, next_entry
from roboframework.models.exploration_slot import FLOOR_DAYS
from roboframework.storage.files import write_atomically

from .allocation import AllocationSetting
from .exploration import BEFORE_LOCKED_TEST, MAX_PORTFOLIOS, Exploration, PortfolioLine, read_day
from .portfolio_choice import PortfolioChoice

SLOT_FORMAT = "roboframework.exploration-slot"
DAYS_FORMAT = "roboframework.exploration-days"
_FORMAT_VERSION = 1
# 60거래일 동안 바란 금액의 이만큼도 담지 못하면 시험되지 못한 것이다(Portfolio.md 12.8의 4).
_LEAST_HELD = Decimal("0.5")
_EVENTS = ("queued", "removed", "entered", "untested", "kept", "dropped", "withdrawn", "accepted", "rejected")


@dataclass(frozen=True, slots=True, kw_only=True)
class QueuedPortfolio:
    """기다리는 줄의 후보 하나. 차례는 queued_on으로 정하고, 시험되지 못해 다시 서면 retried가 참이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    name: str
    portfolio: PortfolioChoice
    line: PortfolioLine
    queued_on: date
    retried: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(f"name must be a non-empty str, got {self.name!r}")
        if self.line.entered_on is not None:
            raise ValueError(f"{self.name} is waiting, so it has no entered_on")
        if not isinstance(self.retried, bool):
            raise ValueError(f"retried must be true or false, got {self.retried!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class SlotEvent:
    """줄과 자리에서 일어난 일 하나와 까닭.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    day: date
    name: str
    kind: str
    reason: str

    def __post_init__(self) -> None:
        if self.kind not in _EVENTS:
            raise ValueError(f"kind must be one of {_EVENTS}, got {self.kind!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountDays:
    """들어온 날부터 두 계좌의 날마다 수익률과, 후보가 바란 금액과 사지 못한 금액(배분하지 않은 날은 None).

    left는 후보 때문에 나간 포트폴리오이고 left_shares는 뺀 쪽 계좌가 날마다 그것에 맡긴 비중이다. 나간 것이 없으면
    None과 빈 값이다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    trial: str
    entered_on: date
    days: tuple[date, ...]
    with_trial: tuple[float, ...]
    without_trial: tuple[float, ...]
    watched: tuple[tuple[Decimal, Decimal] | None, ...]
    left: str | None = None
    left_shares: tuple[Decimal, ...] = ()

    def __post_init__(self) -> None:
        if len(self.left_shares) != (0 if self.left is None else len(self.days)):
            raise ValueError("left_shares must have one value for each day when a portfolio left")
        if not len(self.days) == len(self.with_trial) == len(self.without_trial) == len(self.watched):
            raise ValueError("the days and the values of the two accounts must have the same length")
        if list(self.days) != sorted(set(self.days)):
            raise ValueError("days must be in order without repeats")
        # 거래일이 아닌 날에 들어왔으면 그 뒤 첫 거래일부터 있다.
        if self.days and self.days[0] < self.entered_on:
            raise ValueError(f"the days must not start before {self.entered_on}, got {self.days[0]}")

    @property
    def differences(self) -> tuple[float, ...]:
        """날마다 넣은 쪽 − 뺀 쪽 수익률."""
        return tuple(a - b for a, b in zip(self.with_trial, self.without_trial, strict=True))

    @property
    def held_share(self) -> Decimal | None:
        """처음 FLOOR_DAYS일에 바란 금액 가운데 담은 몫. 날이 모자라면 None, 바란 것이 없으면 0이다."""
        if len(self.days) < FLOOR_DAYS:
            return None
        found = [item for item in self.watched[:FLOOR_DAYS] if item is not None]
        wanted = sum((item[0] for item in found), Decimal(0))
        missing = sum((item[1] for item in found), Decimal(0))
        return Decimal(0) if wanted <= 0 else 1 - missing / wanted

    def to_document(self) -> dict[str, object]:
        """날마다의 파일에 적는 JSON 값."""
        return {
            "format": DAYS_FORMAT,
            "format_version": _FORMAT_VERSION,
            "trial": self.trial,
            "entered_on": self.entered_on.isoformat(),
            "days": [day.isoformat() for day in self.days],
            "with_trial": list(self.with_trial),
            "without_trial": list(self.without_trial),
            "watched": [None if item is None else [str(item[0]), str(item[1])] for item in self.watched],
            "left": self.left,
            "left_shares": [str(value) for value in self.left_shares],
        }

    @classmethod
    def from_document(cls, document: object) -> "AccountDays":
        """JSON 값에서 만든다. 틀리면 ValueError."""
        _require_document(
            document,
            {"trial", "entered_on", "days", "with_trial", "without_trial", "watched", "left", "left_shares"},
            DAYS_FORMAT,
        )
        assert isinstance(document, Mapping)
        try:
            return cls(
                trial=document["trial"],
                entered_on=read_day(document["entered_on"], "entered_on"),
                days=tuple(read_day(day, "day") for day in document["days"]),
                with_trial=tuple(float(value) for value in document["with_trial"]),
                without_trial=tuple(float(value) for value in document["without_trial"]),
                watched=tuple(
                    None if item is None else (Decimal(item[0]), Decimal(item[1]))
                    for item in document["watched"]
                ),
                left=document["left"],
                left_shares=tuple(Decimal(value) for value in document["left_shares"]),
            )
        except (TypeError, IndexError, InvalidOperation) as error:
            raise ValueError(f"broken exploration days: {error!r}") from error


def compare_accounts(
    with_lines: Sequence[AccountLine],
    without_lines: Sequence[AccountLine],
    *,
    trial: str,
    entered_on: date,
    trading_days: Sequence[date],
    left: str | None = None,
) -> AccountDays:
    """두 계좌의 줄에서 들어온 날부터의 값을 모은다. 두 계좌의 날이 거래일과 하나라도 다르면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    ours = [line for line in with_lines if line.day >= entered_on]
    theirs = [line for line in without_lines if line.day >= entered_on]
    days = [line.day for line in ours]
    if days != [line.day for line in theirs]:
        raise ValueError("the two accounts do not have the same trading days")
    if days:
        expected = [day for day in trading_days if entered_on <= day <= days[-1]]
        if days != expected:
            raise ValueError(f"the accounts miss trading days from {entered_on} to {days[-1]}")
    return AccountDays(
        trial=trial,
        entered_on=entered_on,
        days=tuple(days),
        with_trial=tuple(line.daily_return for line in ours),
        without_trial=tuple(line.daily_return for line in theirs),
        watched=tuple(line.watched for line in ours),
        left=left,
        left_shares=() if left is None else tuple(line.weights.get(left, Decimal(0)) for line in theirs),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ExplorationSlot:
    """탐색 자리의 지금: 배포된 운용 시도의 설정(base), 지금 쓰는 설정(running), 기다리는 줄, 일어난 일.

    고치는 메서드는 모두 새 값을 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    base: AllocationSetting
    running: AllocationSetting
    queue: tuple[QueuedPortfolio, ...] = ()
    events: tuple[SlotEvent, ...] = ()

    def __post_init__(self) -> None:
        if replace(self.running, portfolios=self.base.portfolios, exploration=self.base.exploration) != self.base:
            raise ValueError("running may differ from base only in its portfolios")
        names = [item.name for item in self.queue]
        if len(set(names)) != len(names):
            raise ValueError(f"the queue must not repeat names, got {names}")
        taken = set(names) & set(self.running.run_portfolios)
        if taken:
            raise ValueError(f"{sorted(taken)} are already in the running setting")

    def add(self, candidate: QueuedPortfolio, today: date, reason: str = "passed gate 5") -> "ExplorationSlot":
        """합격한 후보를 기다리는 줄에 세운다."""
        return replace(
            self,
            queue=(*self.queue, candidate),
            events=(*self.events, SlotEvent(day=today, name=candidate.name, kind="queued", reason=reason)),
        )

    @property
    def waiting(self) -> tuple[QueuedPortfolio, ...]:
        """들어올 차례로 놓은 줄. 관문 4·5를 지난 것이 앞이고, 그 안에서 줄에 선 날(같으면 이름)의 순이다."""
        return tuple(
            sorted(self.queue, key=lambda item: (item.line.is_before_locked_test, item.queued_on, item.name))
        )

    def accept(self, name: str, day: date, provisional: str | None) -> "ExplorationSlot":
        """관문 4·5를 지났다고 적는다. 줄에 있으면 2층 합격으로 바꾸고 합격한 날의 차례에 세운다."""
        queue = tuple(
            replace(
                item,
                line=replace(item.line, passed_on=max(item.line.passed_on, day), provisional=provisional),
                queued_on=max(item.queued_on, day),
            )
            if item.name == name
            else item
            for item in self.queue
        )
        event = SlotEvent(day=day, name=name, kind="accepted", reason="passed gates 4 and 5")
        return replace(self, queue=queue, events=(*self.events, event))

    def reject(self, name: str, day: date, reason: str) -> "ExplorationSlot":
        """관문 4나 5를 지나지 못한 후보를 줄에서 빼고 까닭을 적는다. 이미 들어와 있으면 까닭만 적는다."""
        return replace(
            self,
            queue=tuple(item for item in self.queue if item.name != name),
            events=(*self.events, SlotEvent(day=day, name=name, kind="rejected", reason=reason)),
        )

    def last_event(self, name: str, *kinds: str) -> SlotEvent | None:
        """그 이름의 마지막 일. kinds를 주면 그 종류 가운데서다. 없으면 None이다."""
        found = [item for item in self.events if item.name == name and (not kinds or item.kind in kinds)]
        return found[-1] if found else None

    def rejection(self, name: str) -> str | None:
        """관문 4나 5를 지나지 못했다고 적힌 까닭. 없으면 None이다."""
        found = self.last_event(name, "rejected")
        return None if found is None else found.reason

    def enter(
        self,
        today: date,
        correlate: Callable[[QueuedPortfolio], float],
        *,
        shares: Mapping[str, Sequence[Decimal | None]] | None = None,
        fallback: Mapping[str, Sequence[Decimal]] | None = None,
    ) -> "ExplorationSlot":
        """시험 중인 후보가 없으면 줄의 첫 후보(waiting의 차례)를 들인다. 너무 닮은 후보는 지우고 까닭을 남긴다.

        correlate는 차례가 온 후보에만 부른다. 포트폴리오가 한도(4개)면 shares에서 가장 적게 맡긴 것이 나간다.
        """
        if self.running.trial is not None or not self.queue:
            return self
        waiting = {item.name: item for item in self.queue}
        removed: list[WaitingCandidate] = []
        entering = None
        # next_entry는 줄에 선 날로만 차례를 정한다. 두 무리의 차례(waiting)를 지키고 앞에서 지운 것을 잃지 않게 하나씩 묻는다.
        for item in self.waiting:
            measured = WaitingCandidate(name=item.name, passed_on=item.queued_on, correlation=correlate(item))
            entry = next_entry([measured], testing=False)
            removed.extend(entry.removed)
            entering = entry.entering
            if entering is not None:
                break
        events = [
            SlotEvent(
                day=today,
                name=item.name,
                kind="removed",
                reason=f"correlation {item.correlation:.4f} with a running portfolio",
            )
            for item in removed
        ]
        gone = {item.name for item in removed}
        running = self.running
        if entering is not None:
            chosen = waiting[entering.name]
            gone.add(chosen.name)
            running, left = self._entered(chosen, today, shares, fallback)
            events.append(
                SlotEvent(
                    day=today,
                    name=chosen.name,
                    kind="entered",
                    reason="first in the queue" if left is None else f"first in the queue, {left} left",
                )
            )
        return replace(
            self,
            running=running,
            queue=tuple(item for item in self.queue if item.name not in gone),
            events=(*self.events, *events),
        )

    def _entered(
        self,
        chosen: QueuedPortfolio,
        today: date,
        shares: Mapping[str, Sequence[Decimal | None]] | None,
        fallback: Mapping[str, Sequence[Decimal]] | None,
    ) -> tuple[AllocationSetting, str | None]:
        portfolios = dict(self.running.portfolios)
        lines = {} if self.running.exploration is None else dict(self.running.exploration.lines)
        left = None
        if len(portfolios) >= MAX_PORTFOLIOS:
            left = leaving_portfolio(self.running, shares, fallback)
        lines[chosen.name] = replace(chosen.line, entered_on=today)
        left_portfolio = None if left is None else portfolios.pop(left)
        portfolios[chosen.name] = chosen.portfolio
        exploration = Exploration(lines=lines, trial=chosen.name, left=left, left_portfolio=left_portfolio)
        return replace(self.running, portfolios=portfolios, exploration=exploration), left

    def settle(self, accounts: AccountDays, *, fallen: Collection[str] = ()) -> "ExplorationSlot":
        """두 계좌의 값으로 시험되지 못함(60일)과 남길지(252일)를 정한다. 아직이면 그대로다.

        fallen은 그동안 다시 보기에서 떨어져 되돌리지 않을 포트폴리오다. 관문 4나 5를 지나지 못한 후보는 남기지도 다시
        세우지도 않게 ValueError다. 사람이 거둔다.
        """
        exploration = self.running.exploration
        if exploration is None or exploration.trial is None:
            raise ValueError("no candidate is being tested")
        if (accounts.trial, accounts.entered_on) != (exploration.trial, exploration.entered_on):
            raise ValueError(f"the accounts are of {accounts.trial}, not of {exploration.trial}")
        rejected = self.rejection(exploration.trial)
        if rejected is not None:
            raise ValueError(
                f"{exploration.trial} did not pass its locked test ({rejected}); withdraw it (exploration withdraw)"
            )
        held = accounts.held_share
        if held is not None and held < _LEAST_HELD:
            return self._untested(accounts.days[FLOOR_DAYS - 1], held, fallen)
        found = judge(accounts.differences)
        if found is None:
            return self
        day = accounts.days[found.days - 1]
        reason = f"t {found.t:.4f} over {found.days} days"
        if not found.keep:
            return self._remove("dropped", day, reason, fallen)
        lines = {name: line for name, line in exploration.lines.items() if name != exploration.left}
        return replace(
            self,
            running=replace(self.running, exploration=Exploration(lines=lines)),
            events=(*self.events, SlotEvent(day=day, name=exploration.trial, kind="kept", reason=reason)),
        )

    def withdraw(self, today: date, reason: str, *, fallen: Collection[str] = ()) -> "ExplorationSlot":
        """시험 중인 후보를 도중에 거둔다. 판단하지 않고 줄에도 다시 서지 않는다."""
        if self.running.trial is None:
            raise ValueError("no candidate is being tested")
        return self._remove("withdrawn", today, reason, fallen)

    def _untested(self, day: date, held: Decimal, fallen: Collection[str]) -> "ExplorationSlot":
        exploration = self.running.exploration
        assert exploration is not None and exploration.trial is not None
        name = exploration.trial
        # 이미 한 번 다시 섰으면 이번에는 줄에도 서지 않는다.
        first = not any(item.kind == "untested" and item.name == name for item in self._since_queued(name))
        accepted = self.last_event(name, "accepted")
        ending = "waits at the end of the queue" if first else "removed for the second time"
        found = self._remove("untested", day, f"held {held:.4f} of what it wanted, {ending}", fallen)
        if not first:
            return found
        line = replace(exploration.lines[name], entered_on=None)
        if accepted is not None and line.is_before_locked_test:
            line = replace(line.marked(BEFORE_LOCKED_TEST, False), passed_on=max(line.passed_on, accepted.day))
        candidate = QueuedPortfolio(
            name=name,
            portfolio=self.running.portfolios[name],
            line=line,
            queued_on=max([day, *(item.queued_on for item in self.queue)]),
            retried=True,
        )
        return replace(found, queue=(*found.queue, candidate))

    def _since_queued(self, name: str) -> list[SlotEvent]:
        """그 후보가 마지막으로 새로 줄에 선 뒤의 일."""
        last = max(
            (number for number, item in enumerate(self.events) if item.name == name and item.kind == "queued"),
            default=0,
        )
        return list(self.events[last:])

    def _remove(self, kind: str, day: date, reason: str, fallen: Collection[str]) -> "ExplorationSlot":
        name = self.running.trial
        assert name is not None
        running = self.running.without_trial()
        gone = set(fallen) & set(running.portfolios)
        if gone:
            lines = {} if running.exploration is None else dict(running.exploration.lines)
            lines = {key: line for key, line in lines.items() if key not in gone}
            running = replace(
                running,
                portfolios={key: item for key, item in running.portfolios.items() if key not in gone},
                exploration=Exploration(lines=lines) if lines else None,
            )
        return replace(
            self, running=running, events=(*self.events, SlotEvent(day=day, name=name, kind=kind, reason=reason))
        )

    def to_document(self) -> dict[str, object]:
        """장부 파일의 JSON 값."""
        return {
            "format": SLOT_FORMAT,
            "format_version": _FORMAT_VERSION,
            "base": self.base.to_document(),
            "running": self.running.to_document(),
            "queue": [
                {
                    "name": item.name,
                    "portfolio": item.portfolio.to_document(),
                    "line": item.line.to_document(),
                    "queued_on": item.queued_on.isoformat(),
                    "retried": item.retried,
                }
                for item in self.queue
            ],
            "events": [
                {"day": item.day.isoformat(), "name": item.name, "kind": item.kind, "reason": item.reason}
                for item in self.events
            ],
        }

    @classmethod
    def from_document(cls, document: object) -> "ExplorationSlot":
        """JSON 값에서 만든다. 틀리면 ValueError."""
        _require_document(document, {"base", "running", "queue", "events"}, SLOT_FORMAT)
        assert isinstance(document, Mapping)
        try:
            return cls(
                base=AllocationSetting.from_document(document["base"]),
                running=AllocationSetting.from_document(document["running"]),
                queue=tuple(
                    QueuedPortfolio(
                        name=item["name"],
                        portfolio=PortfolioChoice.from_document(item["portfolio"]),
                        line=PortfolioLine.from_document(item["line"]),
                        queued_on=read_day(item["queued_on"], "queued_on"),
                        retried=item["retried"],
                    )
                    for item in document["queue"]
                ),
                events=tuple(
                    SlotEvent(
                        day=read_day(item["day"], "day"),
                        name=item["name"],
                        kind=item["kind"],
                        reason=item["reason"],
                    )
                    for item in document["events"]
                ),
            )
        except (KeyError, TypeError) as error:
            raise ValueError(f"broken exploration slot: {error!r}") from error


def leaving_portfolio(
    setting: AllocationSetting,
    shares: Mapping[str, Sequence[Decimal | None]] | None,
    fallback: Mapping[str, Sequence[Decimal]] | None = None,
) -> str:
    """포트폴리오가 한도일 때 새 후보 대신 나갈 것: 최근에 가장 적게 맡긴 것, 같으면 먼저 들어온 것.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    if shares is None or set(shares) != set(setting.portfolios):
        raise ValueError(f"shares of exactly {sorted(setting.portfolios)} are needed to choose who leaves")
    lines = {} if setting.exploration is None else setting.exploration.lines
    order = sorted(setting.portfolios, key=lambda name: (_entered_on(lines.get(name)), name))
    return least_allocated(shares, order, fallback)


class ExplorationBook:
    """운용 시도 기록 폴더 안의 탐색 자리 장부(exploration.json). 고칠 때는 lock으로 묶어 읽고 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.slot_path = Path(directory) / "exploration.json"

    @contextmanager
    def lock(self) -> Iterator[None]:
        """읽고 고쳐 쓰는 사이에 다른 프로세스가 고치지 못하게 한다. 프로세스가 죽으면 저절로 풀린다."""
        self.slot_path.parent.mkdir(parents=True, exist_ok=True)
        with (self.slot_path.parent / ".exploration.lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def read(self) -> ExplorationSlot | None:
        """장부. 파일이 없으면 None(탐색 자리를 쓰지 않음)이고, 읽을 수 없으면 ValueError."""
        document = _read(self.slot_path)
        return None if document is None else ExplorationSlot.from_document(document)

    @property
    def written_paths(self) -> tuple[Path, ...]:
        """고칠 때 쓸 수 있어야 하는 폴더와, 이미 있으면 잠금 파일."""
        folder = self.slot_path.parent
        lock = folder / ".exploration.lock"
        return (folder, lock) if lock.exists() else (folder,)

    @staticmethod
    def require_writable(slot: ExplorationSlot) -> None:
        """이 장부를 쓰고 다시 읽을 수 있는지 본다. 아니면 ValueError(UTF-8로 쓸 수 없는 글 포함). 쓰지 않는다."""
        try:
            content = _text(slot.to_document()).encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError("the exploration slot would have text that UTF-8 cannot carry") from error
        ExplorationSlot.from_document(json.loads(content))

    def write(self, slot: ExplorationSlot) -> None:
        """장부를 바꿔치기로 쓴다."""
        _write(self.slot_path, slot.to_document())


class AccountDaysBook:
    """목표 폴더 안의 두 계좌의 날들(exploration_days.json). 그날의 목표를 만들 때마다 새로 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.path = Path(directory) / "exploration_days.json"

    def read(self) -> AccountDays | None:
        """두 계좌의 날들. 파일이 없으면 None이고, 읽을 수 없으면 ValueError."""
        document = _read(self.path)
        return None if document is None else AccountDays.from_document(document)

    def write(self, accounts: AccountDays) -> None:
        """바꿔치기로 쓴다. 더 늦은 날까지 있는 같은 후보의 파일과 더 늦게 들어온 후보의 파일은 덮지 않는다."""
        try:
            saved = self.read()
        except ValueError:
            # 깨진 파일은 들어온 날부터 새로 셈한 것으로 바꾼다.
            saved = None
        if saved is not None and _is_newer(saved, accounts):
            return
        _write(self.path, accounts.to_document())


def _is_newer(saved: AccountDays, accounts: AccountDays) -> bool:
    if saved.entered_on != accounts.entered_on:
        return saved.entered_on > accounts.entered_on
    if saved.trial != accounts.trial or not saved.days:
        return False
    return not accounts.days or saved.days[-1] > accounts.days[-1]


def _entered_on(line: PortfolioLine | None) -> date:
    return date.min if line is None or line.entered_on is None else line.entered_on


def _require_document(document: object, keys: set[str], name: str) -> None:
    expected = keys | {"format", "format_version"}
    if not isinstance(document, Mapping) or set(document) != expected:
        raise ValueError(f"{name} must have keys {sorted(expected)}")
    if (document["format"], document["format_version"]) != (name, _FORMAT_VERSION):
        raise ValueError(f"unknown format {document['format']!r} version {document['format_version']!r}")


def _read(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ValueError(f"{path} is not JSON: {error}") from error


def _text(document: Mapping[str, object]) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write(path: Path, document: Mapping[str, object]) -> None:
    text = _text(document)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
