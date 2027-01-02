"""허가의 조건 가운데 기록에서 세는 것: 시험 회차 세 날, 묶음의 오늘의 자격, 승인해서 매매한 날의 수.

읽을 수 없으면 모름이고, 모름은 지나지 못한 것이다. 아무것도 쓰지 않는다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalError, OrderJournal, other_account
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_stop import LiveStop
from roboframework.trading.results import EXIT_OK, EXIT_REJECTED
from roboframework.trading.runner import RunStatus

# `ask`에 앞서 시험 회차를 마쳐야 하는 거래일의 수. 줄이지 않는다.
# @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
TRIAL_DAYS = 3
# `run`에 앞서 지금의 번호로 승인해 매매해야 하는 날의 수.
# @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
RELEASE_DAYS = 3
# `run`에 앞서 승인해서 탈 없이 매매해야 하는 날의 수(EngineLive.md 9절의 4). 사용자가 정하기 앞에는 None이고 `run`은 만들어지지 않는다.
# @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
APPROVED_DAYS: int | None = None
_SEOUL = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovedDays:
    """승인해서 탈 없이 매매한 날들과 그날의 주문 코드의 번호. 번호를 모르면 None이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """

    releases: Mapping[date, int | None]
    unreadable: tuple[str, ...] = ()


class _Unknown(Exception):
    pass


@dataclass(slots=True)
class _Run:
    started_at: datetime
    release: int | None
    status: str | None = None
    has_error: bool = False
    approved: int = 0
    rejected: int = 0


def trial_problem(environ: Mapping[str, str], now: datetime) -> str | None:
    """시험 회차를 마치고 목록을 보낸 거래일이 TRIAL_DAYS에 모자라거나 알 수 없으면 까닭.

    시험 회차는 주문 기록에 남지 않으므로 매매 서비스의 하루 상태 파일에서 센다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        paths = _live_paths(environ)
        states, unreadable = _states(paths)
        calendar = _calendar(environ)
        first = _first_day(environ)
        found = [day for day, state in states.items() if day >= first and _is_listed(day, state, now) and calendar.is_trading_day(day)]
    except (_Unknown, MarketCalendarError, RecursionError) as error:
        return f"시험 회차를 마친 날을 알 수 없다: {error}"
    if len(found) >= TRIAL_DAYS:
        return None
    return f"시험 회차를 마친 거래일이 {len(found)}일이다({TRIAL_DAYS}일이어야 한다){_lost(unreadable)}"


def approved_days(paths: AccountPaths, environ: Mapping[str, str], now: datetime) -> ApprovedDays:
    """승인해서 탈 없이 매매한 날들. 물러난 뒤 다시 넣은 묶음의 첫날부터, 사람이 마지막으로 잠금을 푼 뒤에 시작한 회차만 센다.

    알 수 없으면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        locked = LiveStop(paths).refusal()
        if locked is not None:
            raise _Unknown(locked)
        since, runs = _last_clear(paths), _runs(paths)
        states, unreadable = _states(paths)
        first = _first_day(environ)
    except _Unknown as error:
        raise LivePermitError(str(error)) from None
    found = {}
    for day, state in states.items():
        run = runs.get(day)
        if day < first or run is None or state.approval != "approved" or not (since is None or run.started_at > since) or run.started_at > now:
            continue
        order = state.order or {}
        is_told = order.get("status") == "done" and order.get("exit_code") in (EXIT_OK, EXIT_REJECTED)
        # 모두 거부된 날은 매매한 날이 아니다. 바꿀 것이 없어 주문이 없던 날은 매매한 날이다(묶음의 한 달과 같음).
        if is_told and run.status == RunStatus.DONE and not run.has_error and (run.approved or not run.rejected):
            found[day] = run.release
    return ApprovedDays(releases=found, unreadable=unreadable)


def approved_problem(environ: Mapping[str, str], now: datetime) -> str | None:
    """승인해서 탈 없이 매매한 날이 APPROVED_DAYS에 모자라거나, 그 수를 정하지 않았거나, 알 수 없으면 까닭.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        found = approved_days(_live_paths(environ), environ, now)
    except (_Unknown, LivePermitError) as error:
        return f"승인해서 매매한 날을 알 수 없다: {error}"
    count = len(found.releases)
    if APPROVED_DAYS is None:
        return f"며칠을 승인하며 매매할지 사용자가 아직 정하지 않았다(지금까지 {count}일)"
    if count >= APPROVED_DAYS:
        return None
    return f"승인해서 탈 없이 매매한 날이 {count}일이다({APPROVED_DAYS}일이어야 한다){_lost(found.unreadable)}"


def release_problem(environ: Mapping[str, str], now: datetime, release: int) -> str | None:
    """그 가운데 띄울 이미지의 번호(release)로 매매한 날이 RELEASE_DAYS에 모자라거나 알 수 없으면 까닭.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        found = approved_days(_live_paths(environ), environ, now)
    except (_Unknown, LivePermitError) as error:
        return f"지금의 번호로 매매한 날을 알 수 없다: {error}"
    count = sum(value == release for value in found.releases.values())
    if count >= RELEASE_DAYS:
        return None
    return f"번호 {release}로 승인해 매매한 날이 {count}일이다({RELEASE_DAYS}일이어야 한다){_lost(found.unreadable)}"


def qualified_problem(environ: Mapping[str, str], now: datetime) -> str | None:
    """장부의 지금 묶음에 오늘의 판으로 자격이 없거나 모르면 까닭. 현금이거나 묶음이 없는 것도 까닭이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    from roboframework.experiments.live_pointer import PointerKind, read_live_pointer
    from roboframework.experiments.policy_pointer import WrongAccount
    from roboframework.trading.live_buttons import require_qualified
    from roboframework.trading.live_change import NotChanged, open_desk
    from roboframework.trading.live_ledger import LiveLedgerError, read_ledger

    try:
        desk = open_desk(environ, lambda: now)
        ledger = read_ledger(desk.ledger)
        current = ledger.current
        if current is None:
            return "실전 장부에 든 묶음이 없다"
        if current.bundle is None:
            return "실전 장부에 든 것이 현금이다"
        pointer = read_live_pointer(desk.pointer)
        if not current.is_pointer(pointer.to_document()):
            return "가리키는 파일이 실전 장부의 지금 것이 아니다"
        if pointer.kind is PointerKind.PILOT:
            from roboframework.trading.soft_live_guard import require_soft_live

            require_soft_live(desk.pointer, current, pointer)
            return None
        policy = None if pointer.policy is None else pointer.policy.fingerprint
        is_first = all(change.bundle is None for change in ledger.entered[:-1])
        today = now.astimezone(_SEOUL).date()
        require_qualified(desk, current.bundle, current.bundle.trial, policy, day=today, is_first=is_first)
    except (NotChanged, LiveLedgerError, WrongAccount, ValueError) as error:
        return str(error)
    return None


def _first_day(environ: Mapping[str, str]) -> date:
    """날을 세기 시작하는 날: 마지막으로 현금이 된 뒤 다시 넣은 묶음의 첫날. 물러난 적이 없으면 맨 처음부터다.

    지금 현금이거나, 물러나는 중이거나, 장부를 읽지 못하면 모름이다.
    """
    from roboframework.trading.live_access import LEDGER_DIR_ENV, leave_problem
    from roboframework.trading.live_ledger import LiveLedgerError, read_ledger

    leaving = leave_problem(environ)
    if leaving is not None:
        raise _Unknown(f"물러나기가 끝나지 않았거나 알 수 없다: {leaving}")
    try:
        ledger = read_ledger(Path(environ[LEDGER_DIR_ENV].strip()))
        current = ledger.current
    except (LiveLedgerError, OSError, ValueError) as error:
        raise _Unknown(f"언제 물러났는지 모른다: {error}") from None
    if current is not None and current.bundle is None:
        raise _Unknown("물러나 현금이다. 다시 넣은 묶음의 첫날부터 처음부터 센다")
    first = date.min
    for before, after in zip(ledger.entered, ledger.entered[1:], strict=False):
        if before.bundle is None:
            first = after.first_day
    return first


def _live_paths(environ: Mapping[str, str]) -> AccountPaths:
    try:
        paths = AccountPaths.from_env(environ)
        wrong = other_account(OrderJournal(paths.folder).records(), AccountMode.LIVE)
    except (JournalError, ValueError) as error:
        raise _Unknown(str(error)) from None
    if wrong is not None:
        raise _Unknown(wrong)
    return paths


def _calendar(environ: Mapping[str, str]) -> MarketCalendar:
    holidays = environ.get(HOLIDAYS_ENV, "").strip()
    if not holidays:
        raise _Unknown(f"{HOLIDAYS_ENV} is not set")
    return MarketCalendar(Path(holidays))


def _states(paths: AccountPaths) -> tuple[dict[date, Any], tuple[str, ...]]:
    """실전 서비스의 하루 상태들과 읽지 못한 파일의 이름. 읽지 못한 날은 세지 않는다."""
    from roboframework.services.trading import TradingDays, TradingStateError

    days = TradingDays(paths.folder, AccountMode.LIVE.value)
    found, unreadable = {}, []
    try:
        names = sorted(os.listdir(paths.service_days_dir))
    except FileNotFoundError:
        return {}, ()
    except OSError as error:
        raise _Unknown(f"the days of the trading service cannot be read: {type(error).__name__}") from None
    for name in names:
        if name.startswith("."):
            continue  # 쓰는 중인 임시 파일
        try:
            day = date.fromisoformat(name.removesuffix(".json"))
            if name != f"{day.isoformat()}.json":
                raise ValueError(name)
            found[day] = days.read(day)
        except (ValueError, TradingStateError, RecursionError):
            unreadable.append(name)
    return found, tuple(unreadable)


def _is_listed(day: date, state: Any, now: datetime) -> bool:
    """그날 아침에 실전의 시험 회차가 끝까지 돌아 주문 목록과 승인의 물음을 보냈는지."""
    sent = state.confirmation or {}
    asked = sent.get("request_id")
    if "status" in sent or not isinstance(asked, str) or not asked.startswith(f"live-trade-{day.isoformat()}-"):
        return False
    try:
        at = require_aware(datetime.fromisoformat(sent["sent_at"]), "sent_at")
    except (KeyError, TypeError, ValueError):
        return False
    return at <= now and at.astimezone(_SEOUL).date() == day


def _runs(paths: AccountPaths) -> dict[date, _Run]:
    """실전 기록의 날마다의 회차. 실전은 하루 한 회차다. 둘이면 모름이다."""
    found: dict[date, _Run] = {}
    names: dict[str, _Run] = {}
    try:
        for record in OrderJournal(paths.folder).records():
            kind = record["type"]
            if kind == "run_started":
                day, release = date.fromisoformat(record["day"]), record.get("release")
                if day in found:
                    raise _Unknown(f"{day} has two runs")
                at = require_aware(datetime.fromisoformat(record["at"]), "at")
                run = _Run(started_at=at, release=release if type(release) is int else None)
                found[day] = names[record["run"]] = run
            elif kind == "decision":
                run = names[record["run"]]
                if record["approved"] is True:
                    run.approved += 1
                else:
                    run.rejected += 1
            elif kind == "error":
                names[record["run"]].has_error = True
            elif kind == "run_finished":
                names[record["run"]].status = record["status"]
    except (JournalError, KeyError, TypeError, ValueError) as error:
        raise _Unknown(f"the order journal cannot be read: {type(error).__name__}") from None
    return found


def _last_clear(paths: AccountPaths) -> datetime | None:
    """사람이 마지막으로 잠금을 푼 때. 푼 적이 없으면 None이고, 한 줄이라도 읽지 못하면 모름이다."""
    path = paths.live_clears_file
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            text = stream.read().decode("utf-8")
        if text and not text.endswith("\n"):
            raise ValueError("the last line is cut")
        times = [require_aware(datetime.fromisoformat(json.loads(line)["at"]), "at") for line in text.split("\n")[:-1]]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise _Unknown(f"{path.name} cannot be read: {type(error).__name__}") from None
    return max(times, default=None)


def _lost(unreadable: tuple[str, ...]) -> str:
    return f". 읽을 수 없어 세지 않은 날의 파일이 {len(unreadable)}개 있다" if unreadable else ""
