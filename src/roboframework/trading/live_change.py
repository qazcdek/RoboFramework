"""실전의 묶음을 바꾼다: 장부의 `planned` → 가리키는 파일 → 장부의 `entered`. 어디서 끊겨도 장부가 모름이 되어 주문하지 않는다.

증권사를 부르지 않고 허가, 정지, 스위치를 바꾸지 않는다. `live` 명령이 부를 때만 올린다.

@doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from roboframework.backtest import ResearchSettings
from roboframework.broker import AccountMode
from roboframework.experiments.full_history import FullHistory
from roboframework.experiments.journal import ExperimentJournal
from roboframework.experiments.live_allocation import policy_fingerprint
from roboframework.experiments.live_pointer import POLICIES_FOLDER, PREVIOUS_FOLDER, LivePointer, LivePolicy, LivePrediction, LiveRule
from roboframework.experiments.live_pointer_change import write_live_pointer
from roboframework.experiments.policy_pointer import (
    DeployedPolicy,
    PointerUnusable,
    WrongAccount,
    read_deployed_policy,
    read_policy_pointer,
)
from roboframework.experiments.targets import TargetsRefused, choose_policy
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.storage.files import StorageError
from roboframework.trading.accounts import AccountPaths, named_account
from roboframework.trading.bundle_month import SIMPLE_RULE, Bundle, check_entry
from roboframework.trading.bundle_sources import month_sources
from roboframework.trading.journal import JournalError, OrderJournal
from roboframework.trading.live_access import LEAVE_REQUEST_FILE, LEDGER_DIR_ENV, POINTER_DIR_ENV
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_ledger import (
    LEDGER_FILE_NAME,
    LiveChange,
    LiveLedger,
    LiveLedgerError,
    cancel_change,
    enter_change,
    plan_change,
    pointer_digest,
    read_ledger,
    repair_ledger,
)
from roboframework.trading.live_permit import permit_folder, read_account, read_own_file, read_permit, sync_folder, write_own_file

_REQUEST_FORMAT = {"format": "roboframework.live-leave-request", "format_version": 1}
_POINTER_FILE = "current.json"
_SEOUL = ZoneInfo("Asia/Seoul")
# 아침의 목표와 주문이 있는 동안. 이 사이에는 바꾸지 않는다(write_live_pointer와 같음).
_CLOSED_FROM, _CLOSED_TO = time(7), time(18)
_NO_HASH = "0" * 64
_LOOK_DAYS = 31
_LEFTOVER = re.compile(r"\.part-[a-z0-9_]{8}")
_RETRAIN_DIR_ENV = "ROBOFRAMEWORK_RETRAIN_DIR"
_DEPLOYED_MATCH_KEYS = ("policy", "month", "test_id", "setting_id", "training_end")


class NotChanged(Exception):
    """묶음을 바꾸지 못했거나 끝맺지 못했다. 글에 까닭과 다음에 할 일이 있다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """


class LeaveRequestLeft(NotChanged):
    """현금으로 바꿨고 물러나기의 요청 파일만 지우지 못했다. 파일이 남은 동안 매수는 거절된다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """


class LiveDeskBusy(NotChanged):
    """다른 명령이 실전의 묶음을 바꾸고 있다. 조금 뒤에 다시 하면 된다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """


class _CannotOpen(NotChanged):
    """가리키는 파일이 있는데 열 수 없다."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveDesk:
    """바꿀 자리들과 시계. 시계는 부를 때마다 지금을 낸다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """

    ledger: Path
    pointer: Path
    paths: AccountPaths
    environ: Mapping[str, str]
    clock: Callable[[], datetime]


def ledger_folder(environ: Mapping[str, str]) -> Path:
    """`live`인 환경의 실전 장부의 폴더. 정하지 않았거나 폴더가 아니면 NotChanged다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    if named_account(environ) is not AccountMode.LIVE:
        raise NotChanged("ROBOFRAMEWORK_ACCOUNT가 live일 때만 한다")
    return _folder(environ, LEDGER_DIR_ENV)


def open_desk(environ: Mapping[str, str], clock: Callable[[], datetime]) -> LiveDesk:
    """실전의 장부, 가리키는 파일, 계좌 폴더가 모두 있는지 본다. 하나라도 없으면 아무것도 만들지 않고 NotChanged다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    ledger = ledger_folder(environ)
    if not os.path.lexists(ledger / LEDGER_FILE_NAME):
        raise NotChanged("실전 장부가 열려 있지 않다. live open을 먼저 한다")
    pointer = _folder(environ, POINTER_DIR_ENV)
    if pointer.is_symlink():
        raise NotChanged(f"{POINTER_DIR_ENV}가 링크다")
    try:
        paths = AccountPaths.from_env(environ)
        account = read_account(paths.account_file)
    except (ValueError, LivePermitError) as error:
        raise NotChanged(f"실전의 계좌 폴더를 알 수 없다: {error}") from None
    if account is None:
        raise NotChanged("실전 계좌의 폴더가 아니다(account.json이 없다)")
    return LiveDesk(ledger=ledger, pointer=pointer, paths=paths, environ=environ, clock=clock)


# ---- 명령 --------------------------------------------------------------------------------


def enter(desk: LiveDesk, month: str, paper: Path, *, retrain: Path | None = None) -> LiveChange:
    """모의(paper 폴더)가 month에 지킨 묶음을 실전에 넣는다. 지금의 판으로 자격을 다시 보고, 하나라도 모르면 NotChanged다.

    배우지 않는 규칙(`equal_weight`)과 모의의 가리키는 파일(`retrain/live/`)에서 온 다시 배운 정책(`source: "deployed"`)을
    받는다. 다시 배운 정책은 retrain이 없으면 ROBOFRAMEWORK_RETRAIN_DIR을 읽는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    first_day = _first_day(desk.clock())
    with _alone(desk):
        ledger = _finished(desk)
        current = ledger.current
        live = None if current is None else current.bundle
        if live is None:
            _require_ready_account(desk)
        calendar = _calendar(desk.environ)
        source = _paper(desk, paper)
        try:
            sources = month_sources(source, calendar, desk.environ)
            last_day = _trading_day(calendar, first_day - timedelta(days=1), step=-1)
            found = check_entry(sources, month, live, today=desk.clock().astimezone(_SEOUL).date(), last_day=last_day)
        except (ValueError, MarketCalendarError) as error:
            raise NotChanged(f"모의의 기록을 볼 수 없다: {error}") from None
        if found.problems or found.file is None or found.bundle is None:
            raise NotChanged("실전에 넣을 수 없다: " + "; ".join(found.problems))
        records = _records(desk.environ)
        pointer = _pointer_from(found.file, records, desk.clock(), desk=desk, first_day=first_day, retrain=retrain)
        return _change(desk, found.bundle, pointer, by="command", month=month, records=records)


def enter_pilot(desk: LiveDesk, pilot_id: str, paper: Path, *, retrain: Path | None = None) -> LiveChange:
    """정식 후보의 모의 5거래일과 현재 자격을 확인한 뒤, 사람이 지정한 묶음을 장부에 적는다.

    @doc: knowledge/semantic/design/EngineLive.md#78-거래일-수로-보는-모의-검증
    """
    from roboframework.trading.paper_pilot import check_strict_entry

    at = desk.clock()
    first_day = _first_day(at)
    with _alone(desk):
        ledger = _finished(desk)
        current = ledger.current
        live = None if current is None else current.bundle
        if live is None:
            _require_ready_account(desk)
        calendar = _calendar(desk.environ)
        source = _paper(desk, paper)
        try:
            sources = month_sources(source, calendar, desk.environ)
            last_day = _trading_day(calendar, first_day - timedelta(days=1), step=-1)
            file, bundle = check_strict_entry(
                sources, calendar, pilot_id, live, today=at.astimezone(_SEOUL).date(), last_day=last_day,
            )
        except (AttributeError, OSError, ValueError, KeyError, TypeError, JournalError, LivePermitError, MarketCalendarError) as error:
            raise NotChanged(f"모의 검증으로 실전에 넣을 수 없다: {error}") from None
        records = _records(desk.environ)
        pointer = _pointer_from(file, records, desk.clock(), desk=desk, first_day=first_day, retrain=retrain)
        return _change(desk, bundle, pointer, by="pilot", pilot=pilot_id, records=records)


def enter_soft_pilot(desk: LiveDesk, pilot_id: str, paper: Path) -> LiveChange:
    """사람이 고른 모의 20거래일의 증거를 발행해 같은 후보로 가리키고 장부에 적는다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    from roboframework.experiments.live_pointer import SOFT_PILOTS_FOLDER, LivePilot
    from roboframework.trading.bundle_month import BundleMonthError
    from roboframework.trading.bundle_sources import read_target_bundle
    from roboframework.trading.live_permit import read_own_bytes, without_twins
    from roboframework.trading.paper_import import admitted_target
    from roboframework.trading.soft_live_evidence import export_soft_live_evidence

    at = desk.clock()
    _first_day(at)
    with _alone(desk):
        ledger = _finished(desk)
        current = ledger.current
        if current is None or current.bundle is None:
            _require_ready_account(desk)
        try:
            calendar = _calendar(desk.environ)
            source = _paper(desk, paper)
            evidence = export_soft_live_evidence(source, pilot_id, calendar, desk.pointer / SOFT_PILOTS_FOLDER, now=at)
            last = evidence.manifest["sessions"][-1]
            entered = admitted_target(source, pilot_id, date.fromisoformat(last["day"]))
            if entered is None or entered[1] != last["target_sha256"]:
                raise ValueError("the last reconciled paper target does not match the admitted file")
            path, digest = entered
            data = read_own_bytes(path.parent, path.name, 2 * 1024 * 1024)
            if data is None or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("the last reconciled paper target differs from its verified evidence")
            target = json.loads(data, object_pairs_hook=without_twins)
            bundle = read_target_bundle(target, source, calendar)
            candidate = evidence.manifest["candidate"]
            if (bundle.experiment_id, bundle.rule, bundle.trial) != (
                candidate["prediction_experiment_id"], "grpo", candidate["trial"],
            ):
                raise ValueError("the last reconciled paper bundle differs from the soft pilot evidence")
            records = _records(desk.environ)
            if candidate["settings_id"] != records["settings"].id:
                raise ValueError("the live research settings differ from those tested by the paper pilot")
            pointer = LivePointer(
                changed_at=at,
                prediction=LivePrediction(
                    attempt=candidate["prediction_attempt"], experiment_id=candidate["prediction_experiment_id"],
                    settings_id=candidate["settings_id"], roll_start=date.fromisoformat(candidate["roll_start"]),
                    full_history=False,
                ),
                pilot=LivePilot(evidence_id=evidence.id),
            )
        except (BundleMonthError, OSError, ValueError, KeyError, TypeError, JournalError, LivePermitError, MarketCalendarError) as error:
            raise NotChanged(f"완화 모의 검증으로 실전에 넣을 수 없다: {error}") from None
        return _change(desk, bundle, pointer, by="pilot", pilot=pilot_id, records=records)


def roll_back(desk: LiveDesk) -> LiveChange:
    """장부의 바로 앞 묶음을 다시 넣는다. 앞이 현금이거나 이미 되돌렸으면 NotChanged다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    _first_day(desk.clock())
    with _alone(desk):
        return _go_back(desk, _finished(desk))


def _go_back(desk: LiveDesk, ledger: LiveLedger) -> LiveChange:
    current = ledger.current
    if current is None or current.bundle is None:
        raise NotChanged("지금 실전에 든 묶음이 없다")
    if current.by == "rollback":
        raise NotChanged("이미 되돌린 것이다. 바로 앞의 하나로만 돌아간다")
    before = ledger.entered[-2] if len(ledger.entered) > 1 else None
    if before is None or before.bundle is None:
        raise NotChanged("앞이 현금이다. 모두 팔려면 live leave를 친다")
    pointer = _kept_pointer(desk, before)
    return _change(
        desk, before.bundle, pointer, by="rollback", month=before.month, pilot=before.pilot,
        records=_records(desk.environ),
    )


def leave(desk: LiveDesk, reason: str) -> bool:
    """장부와 가리키는 파일을 현금으로 바꾼다. 바꾸지 않는 07:00~18:00이면 요청만 남기고 거짓이다. 이미 현금이면 그대로 참이다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    with _alone(desk):
        repair_ledger(desk.ledger)
        try:
            ledger = _settled(desk)
            current = None if ledger.pending is not None else ledger.current
            is_cash = current is not None and current.bundle is None and _is_placed(desk, current)
        except _CannotOpen as error:
            raise NotChanged(f"{error}. {_fix_pointer(desk)}") from None
        if ledger.pending is None and current is None:
            raise NotChanged("실전에 넣은 묶음이 없어 물러날 것이 없다")
        if is_cash:
            _forget_request(desk)
            return True
        if _is_closed(desk.clock()):
            document = {**_REQUEST_FORMAT, "at": desk.clock().isoformat(), "reason": reason}
            try:
                write_own_file(desk.ledger, LEAVE_REQUEST_FILE, document, is_replacing=True)
            except (LivePermitError, OSError) as error:
                raise NotChanged(
                    f"물러나기의 요청을 남기지 못했다({error}). 저녁에 저절로 끝맺지 않는다. 디스크가 찼는지 보고 다시 치거나, "
                    "18:00 뒤에 live leave를 친다. 지금 멈추려면 텔레그램으로 /halt를 보낸다"
                ) from None
            return False
        _go_to_cash(desk, reason)
        _forget_request(desk)
        return True


def finish_leave(environ: Mapping[str, str], clock: Callable[[], datetime]) -> bool:
    """낮에 남긴 물러나기의 요청이 있으면 현금으로 바꾸고 참이다. 없으면 거짓이다. 터미널 없이 저녁에 실전 매매 서비스가 부른다. 못 하면
    NotChanged이고 요청이 남아 다음에 다시 한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    desk = open_desk(environ, clock)
    try:
        found = read_own_file(desk.ledger, LEAVE_REQUEST_FILE)
    except LivePermitError as error:
        raise NotChanged(f"물러나기의 요청을 읽을 수 없다. live leave를 다시 친다: {error}") from None
    if found is None:
        return False
    if set(found) != {*_REQUEST_FORMAT, "at", "reason"} or not isinstance(found["reason"], str) or not found["reason"].strip():
        raise NotChanged(f"{LEAVE_REQUEST_FILE}의 모양이 틀렸다. live leave를 다시 친다")
    _first_day(clock())
    try:
        return leave(desk, found["reason"])
    except (LiveLedgerError, LivePermitError) as error:
        raise NotChanged(f"물러나기를 마치지 못했다: {error}") from None


def repair(desk: LiveDesk) -> str:
    """쓰다 끊긴 줄을 맞추고 끝맺지 않은 바꾸기를 끝맺는다. 한 일을 말하는 글을 돌려준다. 현금은 앞으로만 끝맺는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    with _alone(desk):
        done = ["쓰다 끊긴 줄을 맞췄다"] if repair_ledger(desk.ledger) else []
        is_mended = bool(done)
        try:
            pending = read_ledger(desk.ledger).pending
            ledger = _settled(desk)
            if ledger.pending is not None:
                _go_to_cash(desk, ledger.pending.reason or "live repair")
                return "; ".join([*done, "현금을 다시 넣어 물러나기를 끝맺었다"])
            current = ledger.current
            is_placed = current is None or _is_placed(desk, current)
        except (NotChanged, LiveLedgerError) as error:
            raise NotChanged("; ".join([*done, str(error)])) from None
        if pending is not None:
            is_entered = current is not None and current.number == pending.number
            done.append("끊긴 바꾸기를 끝맺었다(entered)" if is_entered else "바꾸지 못한 것을 그만두었다(cancelled)")
        if is_mended:
            done.append(_held(current))
        if not is_placed:
            raise NotChanged(
                "; ".join([*done, "가리키는 파일이 장부의 지금 것이 아니다. 백업에서 셋을 함께 되살리거나 live leave를 친다"])
            )
        return "; ".join(done or ["고칠 것이 없다"])


# ---- 바꾸기 --------------------------------------------------------------------------------


def _change(
    desk: LiveDesk,
    bundle: Bundle | None,
    pointer: LivePointer | None,
    *,
    by: str,
    month: str | None = None,
    reason: str | None = None,
    pilot: str | None = None,
    records: Mapping[str, Any] | None = None,
) -> LiveChange:
    """planned → 가리키는 파일 → entered. pointer가 None이면 현금이다. 사이에 죽으면 planned가 남아 모름이 된다."""
    at = desk.clock()
    first_day = _first_day(at)
    try:
        first_day = _trading_day(_calendar(desk.environ), first_day)
    except (NotChanged, MarketCalendarError) as error:
        if bundle is not None:
            raise NotChanged(f"첫 거래일을 알 수 없다: {error}") from None
        # 물러나기는 달력을 몰라도 막지 않는다.
    new = LivePointer(changed_at=at) if pointer is None else replace(pointer, changed_at=at, planned=None)
    planned = plan_change(
        desk.ledger, bundle=bundle, first_day=first_day, pointer=pointer_digest(new.to_document()),
        by=by, at=at, month=month, reason=reason, pilot=pilot,
    )  # fmt: skip
    _put_pointer(desk, new, planned, records)
    return planned


def _put_pointer(
    desk: LiveDesk, new: LivePointer, planned: LiveChange, records: Mapping[str, Any] | None = None
) -> None:
    try:
        write_live_pointer(desk.pointer, replace(new, planned=planned.sha256), clock=desk.clock, **(records or {}))
    except Exception as error:  # noqa: BLE001 - 무엇이 틀렸든 장부를 끝맺거나 모름으로 두어야 한다
        _give_up(desk, planned, error)
    enter_change(desk.ledger, planned.number, at=desk.clock())


def _held(current: LiveChange | None) -> str:
    """쓰다 끊긴 줄을 맞춘 뒤 지금 실전에 든 것. 버린 줄이 무엇이었는지는 모르므로 묶음이면 물러나던 때의 할 일도 말한다."""
    if current is None:
        return "지금 실전에 든 묶음은 없다"
    if current.bundle is None:
        return "지금 실전에 든 것은 현금이다"
    return (
        f"지금 실전에 든 것은 {current.first_day}부터의 묶음(1층 {current.bundle.experiment_id[:12]})이다. "
        "물러나던 중이었으면 live leave를 다시 친다"
    )


def _fix_pointer(desk: LiveDesk) -> str:
    return (
        f"가리키는 파일({desk.pointer / _POINTER_FILE})을 먼저 고치고(링크인지, 읽고 쓸 수 있는지, 디스크가 찼는지 본다) "
        "live leave를 다시 친다. 지금 멈추려면 텔레그램으로 /halt를 보낸다"
    )


def _give_up(desk: LiveDesk, planned: LiveChange, error: Exception) -> NoReturn:
    told = f"가리키는 파일을 바꾸지 못했다({type(error).__name__}: {error})"
    if planned.bundle is None:
        after = "18:00 뒤에 live leave를 다시 친다" if _is_closed(desk.clock()) else _fix_pointer(desk)
        raise NotChanged(f"{told}. 물러나기가 끝나지 않아 주문하지 않는다. {after}") from error
    if _is_placed(desk, planned):
        raise NotChanged(f"{told}. 새 파일이 남아 있어 끝맺지 않았다. live repair를 친다") from error
    cancel_change(desk.ledger, planned.number, reason=f"the pointer was not changed: {type(error).__name__}", at=desk.clock())
    raise NotChanged(f"{told}. 바꾸기를 그만두었고 앞의 것이 그대로다") from error


def _go_to_cash(desk: LiveDesk, reason: str) -> None:
    pending = read_ledger(desk.ledger).pending
    if pending is None or not _can_go_on(desk, pending):
        _change(desk, None, None, by="leave", reason=reason)
        return
    # 같은 밤에 다시 하는 것이면 앞의 줄을 그대로 이어, 못 할 때마다 장부가 늘지 않게 한다.
    _put_pointer(desk, LivePointer(changed_at=pending.at), pending)


def _can_go_on(desk: LiveDesk, pending: LiveChange) -> bool:
    """끝맺지 않은 현금의 줄이 적어 둔 파일을 지금 그대로 쓸 수 있는가(쓰일 첫날이 같은 밤)."""
    if pending.bundle is not None or _is_closed(pending.at) or _first_day(pending.at) != _first_day(desk.clock()):
        return False
    return pointer_digest(LivePointer(changed_at=pending.at).to_document()) == pending.pointer


def _settled(desk: LiveDesk) -> LiveLedger:
    """끝맺지 않은 것을 가리키는 파일을 보고 끝맺거나 그만둔다. 파일을 바꾸지 못한 현금만 끝맺지 않은 채 남긴다."""
    ledger = read_ledger(desk.ledger)
    pending = ledger.pending
    if pending is None:
        return ledger
    if _is_placed(desk, pending):
        enter_change(desk.ledger, pending.number, at=desk.clock())
    elif pending.bundle is not None:
        cancel_change(desk.ledger, pending.number, reason="the pointer was not changed", at=desk.clock())
    else:
        return ledger
    return read_ledger(desk.ledger)


def _finished(desk: LiveDesk) -> LiveLedger:
    if os.path.lexists(desk.ledger / LEAVE_REQUEST_FILE):
        raise NotChanged(f"물러나기의 요청({LEAVE_REQUEST_FILE})이 있다. 그것을 마치거나 지운 뒤에 한다")
    try:
        ledger = read_ledger(desk.ledger)
        _ = ledger.current
    except LiveLedgerError as error:
        raise NotChanged(f"실전 장부를 모른다. live repair를 친다: {error}") from None
    return ledger


def _forget_request(desk: LiveDesk) -> None:
    try:
        os.unlink(desk.ledger / LEAVE_REQUEST_FILE)
        sync_folder(desk.ledger)
    except FileNotFoundError:
        pass
    except OSError as error:
        raise LeaveRequestLeft(f"현금으로 바꿨지만 {LEAVE_REQUEST_FILE}을 지우지 못했다: {type(error).__name__}") from None


# ---- 가리키는 파일 ---------------------------------------------------------------------------


def _is_placed(desk: LiveDesk, change: LiveChange) -> bool:
    """가리키는 파일이 이 줄이 넣은 것인지. 없거나 깨졌으면 거짓이고, 열지 못하면 모르는 것이라 NotChanged다."""
    path = desk.pointer / _POINTER_FILE
    try:
        document = _read_pointer(path)
    except OSError as error:
        raise _CannotOpen(f"가리키는 파일을 열 수 없어 끝맺지 못한다: {type(error).__name__}") from None
    return document is not None and change.is_pointer(document)


def _read_pointer(path: Path) -> dict[str, Any] | None:
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            found = json.loads(stream.read())
        return LivePointer.from_document(found).to_document()
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _kept_pointer(desk: LiveDesk, change: LiveChange) -> LivePointer:
    """change를 넣었던 파일. 바꿀 때마다 남긴 것 가운데서 찾는다."""
    try:
        for path in sorted((desk.pointer / PREVIOUS_FOLDER).iterdir(), reverse=True):
            document = _read_pointer(path) if path.suffix == ".json" else None
            if document is not None and change.is_pointer(document):
                return LivePointer.from_document(document)
    except OSError as error:
        raise NotChanged(f"남겨 둔 앞 파일을 읽을 수 없다: {type(error).__name__}") from None
    raise NotChanged("앞 묶음의 가리키는 파일이 남아 있지 않다")


def place_policy(desk: LiveDesk, source: Path, found: DeployedPolicy, *, name: str, fingerprint: str) -> None:
    """정책의 `deploy.json`과 정책 파일만 실전의 `policies/<name>/`에 링크 없이 원자적으로 옮겨 적는다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    if source.is_symlink() or not source.is_dir():
        raise NotChanged("원본 정책 폴더가 링크이거나 폴더가 아니다")
    try:
        for parent, folders, files in os.walk(source):
            for entry in (*folders, *files):
                if (Path(parent) / entry).is_symlink():
                    raise NotChanged("원본 정책 폴더 안에 링크가 있다")
    except OSError as error:
        raise NotChanged(f"원본 정책 폴더를 확인할 수 없다: {type(error).__name__}") from None
    folder = desk.pointer / POLICIES_FOLDER
    target = folder / name
    try:
        for item in desk.pointer.iterdir():  # 앞서 끊긴 우리의 임시 폴더
            if _LEFTOVER.fullmatch(item.name) and item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
        if not os.path.lexists(target):
            folder.mkdir(mode=0o700, exist_ok=True)
            inside = PurePosixPath(found.document["policy"])
            files = {"deploy.json": (source / "deploy.json").read_bytes(),
                     **{str(inside / item): content for item, content in found.files.items()}}  # fmt: skip
            part = Path(tempfile.mkdtemp(prefix=".part-", dir=desk.pointer))
            try:
                for item, content in files.items():
                    (part / item).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with (part / item).open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                os.rename(part, target)
            finally:
                shutil.rmtree(part, ignore_errors=True)
            sync_folder(folder)
        if target.is_symlink() or policy_fingerprint(read_deployed_policy(target).files) != fingerprint:
            raise NotChanged(f"실전의 정책 폴더 {name}에 다른 내용이 있다")
    except (OSError, ValueError) as error:
        raise NotChanged(f"정책을 실전의 폴더에 옮기지 못했다: {type(error).__name__}") from None


def _pointer_from(
    file: Mapping[str, Any],
    records: Mapping[str, Any],
    at: datetime,
    *,
    desk: LiveDesk | None = None,
    first_day: date | None = None,
    retrain: Path | None = None,
) -> LivePointer:
    """모의의 목표 파일이 쓴 1층과 3층의 규칙 또는 가리키는 파일의 정책을 실전의 가리키는 내용으로 만든다."""
    allocation = file["allocation"]
    if allocation.get("holdout_warm_start", False) is not False:
        raise NotChanged("홀드아웃으로 예열한 모의 목표는 실전에 넣을 수 없다")
    if allocation["rule"] == SIMPLE_RULE:
        try:
            policy = choose_policy(records["allocations"], allocation["trial"], journal=records["journal"], allows_equal_weight=True)
            return LivePointer(
                changed_at=at,
                prediction=LivePrediction(
                    attempt=file["attempt"], experiment_id=file["experiment_id"], settings_id=file["settings_id"],
                    roll_start=date.fromisoformat(allocation["roll_start"]), full_history=True,
                ),
                rule=LiveRule(allocation_trial=policy.trial, setting_id=policy.setting.id),
            )  # fmt: skip
        except (OSError, KeyError, TypeError, ValueError, TargetsRefused, StorageError) as error:
            raise NotChanged(f"모의의 목표 파일로 가리키는 파일을 만들 수 없다: {type(error).__name__}: {error}") from None
    assert desk is not None and first_day is not None
    return _policy_pointer_from(desk, file, records, at, first_day=first_day, retrain=retrain)


def _policy_pointer_from(
    desk: LiveDesk,
    file: Mapping[str, Any],
    records: Mapping[str, Any],
    at: datetime,
    *,
    first_day: date,
    retrain: Path | None = None,
) -> LivePointer:
    """모의의 가리키는 파일(retrain/live/)에서 다시 배운 정책을 검증해 실전 정책 폴더에 옮겨 적는다."""
    allocation = file["allocation"]
    deployed_info = allocation.get("deployed")
    if allocation.get("source") != "deployed" or not isinstance(deployed_info, Mapping) or not isinstance(allocation.get("fingerprint"), str):
        raise NotChanged(f"지금은 {SIMPLE_RULE} 규칙이나 모의의 가리키는 파일에서 온 다시 배운 정책(source=deployed)만 넣을 수 있다")
    root = _retrain_folder(desk.environ, retrain)
    paper_live = root / "live"
    if paper_live.is_symlink() or not paper_live.is_dir():
        raise NotChanged("모의의 가리키는 폴더(live/)가 링크이거나 없다")
    try:
        pointed = read_policy_pointer(paper_live, records["allocations"], first_day, account="paper")
        if pointed.holdout_warm_start:
            raise NotChanged("홀드아웃으로 예열한 모의 정책은 실전에 넣을 수 없다")
        target_first = (file["attempt"], file["experiment_id"], file["settings_id"], date.fromisoformat(allocation["roll_start"]))
        pointed_first = (pointed.attempt, pointed.experiment_id, pointed.settings_id, pointed.roll_start)
        if target_first != pointed_first:
            raise NotChanged("모의의 가리키는 파일과 목표 파일의 1층이나 굴리기 첫날이 다르다")
        if allocation["fingerprint"] != pointed.fingerprint:
            raise NotChanged("모의의 가리키는 파일의 정책 지문이 그달에 돈 목표 파일의 지문과 다르다")
        if deployed_info.get("account") != "paper":
            raise NotChanged("모의 목표 파일의 deployed.account가 paper가 아니다")
        differing = [key for key in _DEPLOYED_MATCH_KEYS if deployed_info.get(key) != pointed.shown[key]]
        if differing:
            raise NotChanged(f"모의의 가리키는 파일과 목표 파일의 deployed 칸이 다르다: {', '.join(differing)}")
        name = pointed.shown["policy"]
        source = paper_live / POLICIES_FOLDER / name
        found = read_deployed_policy(source)
        if policy_fingerprint(found.files) != pointed.fingerprint:
            raise NotChanged("모의 정책 폴더의 내용이 가리키는 파일의 지문과 다르다")
        place_policy(desk, source, found, name=name, fingerprint=pointed.fingerprint)
        return LivePointer(
            changed_at=at,
            prediction=LivePrediction(
                attempt=pointed.attempt, experiment_id=pointed.experiment_id, settings_id=pointed.settings_id,
                roll_start=pointed.roll_start, full_history=True,
            ),
            policy=LivePolicy(
                name=name,
                fingerprint=pointed.fingerprint,
                test_id=pointed.shown["test_id"],
                setting_id=pointed.shown["setting_id"],
                training_end=date.fromisoformat(pointed.shown["training_end"]),
                month=pointed.shown["month"],
            ),
        )  # fmt: skip
    except NotChanged:
        raise
    except (OSError, KeyError, TypeError, ValueError, PointerUnusable, WrongAccount, StorageError) as error:
        raise NotChanged(f"모의의 가리키는 파일로 실전 정책을 만들 수 없다: {type(error).__name__}: {error}") from None


def _retrain_folder(environ: Mapping[str, str], given: Path | None) -> Path:
    if given is not None:
        folder = given
    else:
        raw = environ.get(_RETRAIN_DIR_ENV, "").strip()
        if not raw:
            raise NotChanged(f"다시 배운 정책을 넣으려면 --retrain-dir이나 {_RETRAIN_DIR_ENV}가 필요하다")
        folder = Path(raw)
    if not folder.is_absolute() or folder.is_symlink() or not folder.is_dir():
        raise NotChanged("--retrain-dir은 링크가 아닌 있는 폴더의 절대 경로다")
    return folder


# ---- 볼 것 --------------------------------------------------------------------------------


def _require_ready_account(desk: LiveDesk) -> None:
    """처음 묶음은 첫 받아들이기와 오늘 쓸 수 있는 허가가 있어야 한다."""
    now = desk.clock()
    try:
        if OrderJournal(desk.paths.folder).view().adopted_mode != AccountMode.LIVE.value:
            raise NotChanged("첫 받아들이기를 마치지 않았다")
        permit = read_permit(permit_folder(desk.environ), now=now).permit
    except (JournalError, LivePermitError) as error:
        raise NotChanged(f"쓸 수 있는 허가와 받아들인 계좌가 있어야 한다: {error}") from None
    if permit.level is PermitLevel.SELL or not permit.first <= now.astimezone(_SEOUL).date() <= permit.until:
        raise NotChanged("오늘 쓸 수 있는 허가가 없다. live permit을 먼저 한다")


def _paper(desk: LiveDesk, folder: Path) -> AccountPaths:
    if not folder.is_absolute() or not folder.is_dir():
        raise NotChanged("--paper-trading-dir은 모의의 계좌 폴더의 절대 경로다")
    paths = AccountPaths(folder)
    if folder.resolve() == desk.paths.folder.resolve() or os.path.lexists(paths.account_file):
        raise NotChanged("--paper-trading-dir이 실전 계좌의 폴더다")
    return paths


def _records(environ: Mapping[str, str]) -> Mapping[str, Any]:
    """write_live_pointer가 짝을 볼 기록들. 폴더가 빠졌으면 NotChanged다."""
    journal = _folder(environ, "ROBOFRAMEWORK_JOURNAL_DIR")
    has_allocations = environ.get("ROBOFRAMEWORK_ALLOCATION_DIR", "").strip()
    allocations = _folder(environ, "ROBOFRAMEWORK_ALLOCATION_DIR") if has_allocations else journal.parent / "allocations"
    settings = environ.get("ROBOFRAMEWORK_RESEARCH_SETTINGS", "").strip()
    try:
        found = ResearchSettings.from_json(Path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise NotChanged(f"ROBOFRAMEWORK_RESEARCH_SETTINGS를 읽을 수 없다: {type(error).__name__}") from None
    return {
        "journal": ExperimentJournal(journal),
        "allocations": ExperimentJournal(allocations),
        "settings": found,
        "full_history": FullHistory(
            load_data=_no_data,
            confirmation_directory=_folder(environ, "ROBOFRAMEWORK_CONFIRMATION_DIR"),
            holdout_directory=_folder(environ, "ROBOFRAMEWORK_HOLDOUT_DIR"),
        ),
    }


def _no_data(_: date) -> NoReturn:
    raise RuntimeError("changing the live bundle does not learn")


def _folder(environ: Mapping[str, str], name: str) -> Path:
    value = environ.get(name, "").strip()
    if not value:
        raise NotChanged(f"{name}가 없다")
    folder = Path(value)
    if not folder.is_absolute() or not folder.is_dir():
        raise NotChanged(f"{name}는 있는 폴더의 절대 경로다")
    return folder


# ---- 때와 잠금 ------------------------------------------------------------------------------


def _is_closed(now: datetime) -> bool:
    return _CLOSED_FROM <= now.astimezone(_SEOUL).time() < _CLOSED_TO


def _first_day(now: datetime) -> date:
    """지금 바꾸면 쓰일 수 있는 첫날(거래일인지는 보지 않음). 바꾸지 않는 때면 NotChanged다."""
    if _is_closed(now):
        raise NotChanged("07:00~18:00에는 바꾸지 않는다. 18:00 뒤에 다시 친다")
    moment = now.astimezone(_SEOUL)
    return moment.date() if moment.time() < _CLOSED_FROM else moment.date() + timedelta(days=1)


def _calendar(environ: Mapping[str, str]) -> MarketCalendar:
    holidays = environ.get(HOLIDAYS_ENV, "").strip()
    if not holidays:
        raise NotChanged(f"{HOLIDAYS_ENV}가 없다")
    return MarketCalendar(Path(holidays))


def _trading_day(calendar: MarketCalendar, day: date, *, step: int = 1) -> date:
    """day부터 step 쪽으로 가장 가까운 거래일(day도 듦)."""
    for ahead in range(_LOOK_DAYS):
        found = day + timedelta(days=ahead * step)
        if calendar.is_trading_day(found):
            return found
    raise NotChanged(f"{day}에 가까운 거래일이 없다")


@contextmanager
def _alone(desk: LiveDesk) -> Iterator[None]:
    """장부의 폴더를 잠근다. 잠금 파일을 만들지 않고, 다른 명령이 쥐고 있으면 기다리지 않는다."""
    try:
        descriptor = os.open(desk.ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise NotChanged(f"실전 장부의 폴더를 열 수 없다: {type(error).__name__}") from None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise LiveDeskBusy("다른 명령이 실전의 묶음을 바꾸고 있다") from None
        yield
    finally:
        os.close(descriptor)
