"""주문 기록 파일, 잠금, 기록 읽기. 기록은 덧붙이기만 한다.

@doc: knowledge/semantic/design/EngineTrading.md#3-주문-기록
"""

import contextlib
import fcntl
import json
import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.trading.reconcile import KnownAccount, PendingOrder
from roboframework.trading.records import decode_request, decode_snapshot

# @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
TRADING_DIR_ENV = "ROBOFRAMEWORK_TRADING_DIR"
JOURNAL_FILE_NAME = "journal.jsonl"
LOCK_FILE_NAME = "lock"
_ZERO = Decimal(0)


class JournalError(Exception):
    """기록이 망가졌다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """


class JournalLockedError(Exception):
    """다른 프로세스가 기록을 잡고 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class JournalView:
    """기록을 처음부터 읽어 낸 상태.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """

    adopted: bool = False
    adopted_mode: str | None = None
    runs: Mapping[str, str | None] = field(default_factory=dict)
    unfinished: tuple[str, ...] = ()
    known: KnownAccount = field(default_factory=KnownAccount)
    baseline_equity: Decimal | None = None
    day_starts: Mapping[date, Decimal] = field(default_factory=dict)
    day_equities: Mapping[date, Decimal] = field(default_factory=dict)
    ordered: Mapping[date, tuple[Decimal, int]] = field(default_factory=dict)
    last_run: str | None = None
    last_error: str | None = None

    def day_start_equity(self, day: date) -> Decimal | None:
        """그날 처음 쓴 계좌 상태의 하루 시작 평가액에 그 뒤의 입출금을 더한 값.

        @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
        """
        return self.day_starts.get(day)

    def loss_base(self, day: date) -> Decimal | None:
        """그날의 회차가 하루 손실을 견줄 기준. 그날의 기록, 가장 가까운 앞 날의 평가액, 기준 평가액 순서다.

        @doc: knowledge/semantic/design/EngineTrading.md#51-기준-평가액과-하루-시작-평가액
        """
        before = max((past for past in self.day_equities if past < day), default=None)
        for value in (self.day_starts.get(day), None if before is None else self.day_equities[before]):
            if value is not None and value > 0:
                return value
        return self.baseline_equity

    def ordered_today(self, day: date) -> tuple[Decimal, int]:
        """그날 내려고 한 주문의 금액 합과 수. 결과를 모르는 주문도 센다.

        @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
        """
        return self.ordered.get(day, (_ZERO, 0))


class OrderJournal:
    """기록 폴더 하나. 폴더에 기록 파일과 잠금 파일이 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
    """

    def __init__(self, folder: Path) -> None:
        if not isinstance(folder, Path):
            raise TypeError(f"folder must be Path, got {type(folder).__name__}")
        if not folder.is_absolute():
            raise ValueError(f"journal folder must be absolute, got {folder}")
        self._folder = folder

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "OrderJournal":
        """환경 변수의 기록 폴더로 만든다. 없거나 상대 경로면 ValueError다.

        @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
        """
        value = environ.get(TRADING_DIR_ENV, "").strip()
        if not value:
            raise ValueError(f"{TRADING_DIR_ENV} is not set")
        return cls(Path(value))

    @property
    def path(self) -> Path:
        return self._folder / JOURNAL_FILE_NAME

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """배타 잠금을 건다. 이미 잡혀 있으면 JournalLockedError다.

        @doc: knowledge/semantic/design/EngineTrading.md#31-위치와-잠금
        """
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self._folder / LOCK_FILE_NAME, "a") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise JournalLockedError(f"journal {self._folder} is locked by another process") from None
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def append(self, kind: str, *, at: datetime, **values: Any) -> None:
        """줄 하나를 덧붙이고 디스크에 내린다.

        @doc: knowledge/semantic/design/EngineTrading.md#32-줄-형식
        """
        record = {"type": kind, "at": require_aware(at, "at").isoformat(), **values}
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())

    def records(self) -> list[dict[str, Any]]:
        """기록의 줄을 모두 읽는다. 망가졌으면 JournalError다.

        @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
        """
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as error:
            raise JournalError(f"cannot read journal {self.path}: {type(error).__name__}") from None
        if text and not text.endswith("\n"):
            raise JournalError(f"journal {self.path} ends with a cut line")
        records = []
        for number, line in enumerate(text.splitlines(), start=1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                raise JournalError(f"journal line {number} is not JSON") from None
            except RecursionError:
                raise JournalError(f"journal line {number} is nested too deeply") from None
            if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                raise JournalError(f"journal line {number} has no type")
            records.append(record)
        return records

    def view(self) -> JournalView:
        """기록 전체를 읽어 상태를 낸다.

        @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
        """
        builder = _ViewBuilder()
        for number, record in enumerate(self.records(), start=1):
            try:
                builder.add(record)
            except (KeyError, ValueError, TypeError, ArithmeticError) as error:
                raise JournalError(
                    f"journal line {number} ({record['type']}) is broken: {type(error).__name__}"
                ) from None
        return builder.build()


def view_records(records: Iterable[dict[str, Any]]) -> JournalView:
    """이미 읽은 기록 줄로 상태를 낸다. 잠그지 않고 읽는 쪽(엔진 API)이 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#34-기록-읽기
    """
    builder = _ViewBuilder()
    for number, record in enumerate(records, start=1):
        try:
            builder.add(record)
        except (KeyError, ValueError, TypeError, ArithmeticError) as error:
            raise JournalError(
                f"journal line {number} ({record.get('type')}) is broken: {type(error).__name__}"
            ) from None
    return builder.build()


def other_account(
    records: Iterable[dict[str, Any]], account: AccountMode, *, allow_unknown: bool = False
) -> str | None:
    """마지막 adopted 줄이 account의 것이 아니면 까닭. 다른 줄은 보지 않아 망가진 줄이 있어도 듣는다.

    종류를 읽을 수 없으면 모의는 앞처럼 지나가고 실전은 까닭을 준다. allow_unknown이면 실전도 지나간다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    """
    last = None
    for record in records:
        if record.get("type") == "adopted":
            last = record
    if last is None:
        return None
    snapshot = last.get("snapshot")
    mode = snapshot.get("mode") if isinstance(snapshot, dict) else None
    other = AccountMode.LIVE if account is AccountMode.PAPER else AccountMode.PAPER
    if mode == account.value or ((account is AccountMode.PAPER or allow_unknown) and mode != other.value):
        return None
    return f"the journal belongs to {f'a {mode}' if mode else 'an unknown'} account, not {account.value}"


def _equity(text: Any) -> Decimal:
    value = Decimal(text)
    if not value.is_finite() or value < 0:
        raise ValueError("equity must be finite and not negative")
    return value


class _ViewBuilder:
    def __init__(self) -> None:
        self.adopted = False
        self.adopted_mode: str | None = None
        self.runs: dict[str, str | None] = {}
        self.run_days: dict[str, date] = {}
        self.settled: set[str] = set()
        self.baseline: Decimal | None = None
        self.transfers = _ZERO
        # 받아들여도 지우지 않는 입출금의 합. 어느 줄 뒤의 입출금만 셀 때 그 줄 때의 값을 뺀다.
        self.moved = _ZERO
        self.positions: dict = {}
        self.open_pending: list[PendingOrder] = []
        self.submitted: list[PendingOrder] = []
        self.client_ids: set[str] = set()
        # 날마다 첫 계좌 상태의 값에서 그때까지의 입출금을 뺀 것.
        self.day_starts: dict[date, Decimal] = {}
        self.day_equities: dict[date, Decimal] = {}
        self.ordered: dict[date, tuple[Decimal, int]] = {}
        self.last_run: str | None = None
        self.errors: dict[str, str] = {}

    def add(self, record: dict[str, Any]) -> None:
        kind = record["type"]
        handler = getattr(self, f"_on_{kind}", None)
        if handler is None:
            raise ValueError(f"unknown record type {kind}")
        handler(record)

    def _take_snapshot(self, record: dict[str, Any]) -> None:
        snapshot = decode_snapshot(record)
        self.positions = {p.instrument: p.quantity for p in snapshot.positions}
        self.open_pending = [
            PendingOrder(
                client_order_id=order.request.client_order_id,
                instrument=order.request.instrument,
                side=order.request.side,
                quantity=order.remaining_quantity,
            )
            for order in snapshot.open_orders
        ]
        self.client_ids.update(p.client_order_id for p in self.open_pending)
        self.submitted = []

    def _on_adopted(self, record: dict[str, Any]) -> None:
        self._take_snapshot(record["snapshot"])
        self.adopted = True
        self.adopted_mode = record["snapshot"]["mode"]
        self.baseline = Decimal(record["baseline_equity"])
        self.transfers = _ZERO
        self.settled.update(run for run, status in self.runs.items() if status is None)

    def _on_transfer(self, record: dict[str, Any]) -> None:
        amount = Decimal(record["amount"])
        self.transfers += amount
        self.moved += amount

    def _on_run_started(self, record: dict[str, Any]) -> None:
        self.runs[record["run"]] = None
        self.last_run = record["run"]
        self.run_days[record["run"]] = date.fromisoformat(record["day"])

    def _on_snapshot(self, record: dict[str, Any]) -> None:
        self._take_snapshot(record["snapshot"])

    def _on_account_state(self, record: dict[str, Any]) -> None:
        day = self.run_days[record["run"]]
        state = record["state"]
        self.day_starts.setdefault(day, _equity(state["day_start_equity"]) - self.moved)
        self.day_equities.setdefault(day, _equity(state["equity"]) - self.moved)

    def _on_submitting(self, record: dict[str, Any]) -> None:
        request = decode_request(record["request"])
        self.submitted.append(
            PendingOrder(
                client_order_id=request.client_order_id,
                instrument=request.instrument,
                side=request.side,
                quantity=request.quantity,
            )
        )
        self.client_ids.add(request.client_order_id)
        day = self.run_days[record["run"]]
        value, count = self.ordered.get(day, (_ZERO, 0))
        self.ordered[day] = (value + Decimal(record["value"]), count + 1)

    def _on_run_finished(self, record: dict[str, Any]) -> None:
        status = record["status"]
        if not isinstance(status, str):
            raise TypeError("status must be str")
        self.runs[record["run"]] = status

    def _ignore(self, record: dict[str, Any]) -> None:
        # 이 줄들은 상태를 바꾸지 않는다. 회차에 속하는지만 본다.
        if not isinstance(record.get("run"), str):
            raise ValueError("record has no run")

    def _on_fill(self, record: dict[str, Any]) -> None:
        # 체결 내역 줄은 회차 밖의 줄이고 맞춰 보기와 위험 관리의 값을 바꾸지 않는다.
        if not isinstance(record.get("order_id"), str):
            raise ValueError("fill record has no order_id")

    def _on_error(self, record: dict[str, Any]) -> None:
        self._ignore(record)
        self.errors[record["run"]] = str(record["error"])

    _on_reconciled = _on_allocation = _on_adjusted = _on_decision = _ignore
    _on_placed = _on_place_failed = _ignore

    def build(self) -> JournalView:
        unfinished = tuple(
            run for run, status in self.runs.items() if status is None and run not in self.settled
        )
        baseline = None if self.baseline is None else self.baseline + self.transfers
        return JournalView(
            adopted=self.adopted,
            adopted_mode=self.adopted_mode,
            runs=MappingProxyType(dict(self.runs)),
            unfinished=unfinished,
            known=KnownAccount(
                positions=self.positions,
                pending=(*self.open_pending, *self.submitted),
                client_order_ids=frozenset(self.client_ids),
            ),
            baseline_equity=baseline,
            day_starts=MappingProxyType({day: value + self.moved for day, value in self.day_starts.items()}),
            day_equities=MappingProxyType({day: value + self.moved for day, value in self.day_equities.items()}),
            ordered=MappingProxyType(dict(self.ordered)),
            last_run=self.last_run,
            last_error=None if self.last_run is None else self.errors.get(self.last_run),
        )


# 기록이 아는 줄의 종류. 읽기만 하는 쪽이 모르는 종류를 가려내는 데 쓴다.
# @doc: knowledge/semantic/design/EngineTrading.md#33-기록-종류
RECORD_KINDS = frozenset(name.removeprefix("_on_") for name in vars(_ViewBuilder) if name.startswith("_on_"))
