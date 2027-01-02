"""저장한 모의매매 상태의 읽기 전용 확인.

@doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
"""

import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import Market
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.trading import (
    AFTER_CLOSE_DELAY,
    APPROVAL_DAYS_ENV,
    DEADLINE_AFTER_OPEN,
    DEFAULT_APPROVAL_DAYS,
    ORDER_DELAY,
    TradingDays,
    TradingDayState,
    TradingStateError,
)
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalError, OrderJournal, other_account
from roboframework.trading.runner import RunStatus

_KST = Market.KR.timezone
_SAFE_SKIPS = {"auto_off", "paper_unpaid", "rejected", "expired", "feedback_skip", "halted"}
_ORDER_FAILURES = {
    "auto_off_unwritten": "auto_off_unwritten",
    "auto_request_unreadable": "auto_request_unreadable",
    "no approved copy": "no_approved_copy",
    "order_unconfirmed": "submission_unknown",
    "targets changed": "targets_changed",
    "targets_remade": "targets_remade",
}
_RUN_STATUSES = {state.value for state in RunStatus}
_EXIT = {"passed": 0, "failed": 1, "pending": 3, "skipped": 4}
_Check = dict[str, Any]


def run_cli(
    day: date, phase: str, trading_dir: Path, *, market_days: Path | None,
    approval_days: int | None, wait_seconds: int, as_json: bool, environ: Mapping[str, str],
    clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
) -> int:
    """판정과 종료 코드.

    @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
    """
    clock = time.monotonic if clock is None else clock
    sleep = time.sleep if sleep is None else sleep
    if market_days is None:
        market_days = Path(environ.get(HOLIDAYS_ENV, "").strip() or "deploy/market-days-kr.json")
    try:
        if approval_days is None:
            approval_days = int(environ.get(APPROVAL_DAYS_ENV, "").strip() or DEFAULT_APPROVAL_DAYS)
        if approval_days < 0 or wait_seconds < 0:
            raise ValueError
    except ValueError:
        print("승인 일수와 대기 한도는 0 이상의 정수여야 합니다.", file=sys.stderr)
        return 2

    try:
        paths = AccountPaths(trading_dir.resolve())
    except (OSError, RuntimeError):
        print("모의 계좌 폴더를 확인할 수 없습니다.", file=sys.stderr)
        return 2
    calendar = MarketCalendar(market_days)
    deadline = clock() + min(wait_seconds, sys.maxsize)
    interval, attempts, slept = 5, 0, 0.0
    while True:
        attempts += 1
        checks = _inspect(day, phase, paths, calendar, approval_days)
        status = next((status for status in ("failed", "pending", "skipped")
                       if any(check["status"] == status for check in checks.values())), "passed")
        remaining = deadline - clock()
        terminal = status in ("passed", "skipped") or checks.get("account", {}).get("reason") == "live_account"
        if terminal or remaining <= 0:
            break
        delay = min(interval, remaining)
        sleep(delay)
        slept += delay
        interval = min(interval * 2, 60)

    report = {
        "day": day.isoformat(), "phase": phase, "status": status, "checks": checks,
        "attempts": attempts, "waited_seconds": round(slept, 3),
        "wait_exhausted": not terminal and wait_seconds > 0,
    }
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        label = {"passed": "통과", "failed": "실패", "pending": "확인 대기", "skipped": "건너뜀"}[status]
        print(f"{day} 모의매매 {phase} 확인 · {label} · {attempts}회")
        for name, check in checks.items():
            print(f"  {name} · {check['status']} · {check['reason']}")
        if report["wait_exhausted"]:
            print("다시 확인할 시간 한도에 도달했습니다.")
    return _EXIT[status]


def _check(status: str, reason: str, **counts: Any) -> _Check:
    return {"status": status, "reason": reason, **counts}


def _inspect(
    day: date, phase: str, paths: AccountPaths, calendar: MarketCalendar, approval_days: int,
) -> dict[str, _Check]:
    if os.path.lexists(paths.account_file):
        return {"account": _check("failed", "live_account")}
    days = TradingDays(paths.folder, account=AccountMode.PAPER.value)
    record_paths = [paths.journal_file, days.path(day)]
    if phase == "order":
        record_paths.extend((paths.service_targets_dir / f"{day}.json", paths.results_dir / f"{day}-daily.json"))
    if any(not _local_record(path, paths.folder) for path in record_paths):
        return {"state": _check("failed", "record_path_invalid")}
    try:
        if not calendar.is_trading_day(day):
            opening = None
        else:
            opening = datetime.combine(day, calendar.open_time(day), tzinfo=_KST)
    except (MarketCalendarError, TypeError, ValueError, RecursionError):
        return {"calendar": _check("pending", "calendar_unreadable")}
    try:
        records = OrderJournal(paths.folder).records()
    except JournalError:
        return {"journal": _check("pending", "journal_unreadable")}
    if other_account(records, AccountMode.PAPER) is not None:
        return {"account": _check("failed", "live_account")}
    day_text = day.isoformat()
    start_rows = [row for row in records if row["type"] == "run_started" and row.get("day") == day_text]
    run_ids = {row["run"] for row in start_rows if isinstance(row.get("run"), str)}
    rows = [row for row in records if (row["type"] == "run_started" and row.get("day") == day_text)
            or isinstance(row.get("run"), str) and (row["run"] in run_ids or row["run"].startswith(f"{day_text}-"))]
    if opening is None:
        return {"calendar": _check("failed", "holiday_round") if rows else _check("skipped", "market_closed")}
    try:
        state = days.read(day)
    except (TradingStateError, RecursionError):
        return {"state": _check("pending", "state_unreadable")}
    if phase == "close":
        return _close(state.after_close or {}, opening)
    try:
        if not _local_approvals(paths.service_days_dir, paths.folder, day):
            return {"approval": _check("failed", "record_path_invalid")}
        approved = days.approved_before(day)
    except (OSError, RecursionError):
        return {"approval": _check("pending", "approvals_unreadable")}
    return _order(state, paths, rows, opening, approved, approval_days)


def _local_record(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root) and (not path.exists() or path.is_file())
    except (OSError, RuntimeError):
        return False


def _local_approvals(folder: Path, root: Path, day: date) -> bool:
    for path in folder.glob("*.json"):
        try:
            previous = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if previous < day and not _local_record(path, root):
            return False
    return True


def _close(step: dict[str, Any], opening: datetime) -> dict[str, _Check]:
    state = step.get("status")
    final = state in ("done", "failed")
    settlement = {"done": "passed", "failed": "failed"}.get(state, "pending") if isinstance(state, str) else "pending"
    attempts = step.get("attempts")
    settlement_check = _check(settlement, "settlement_" + settlement)
    if type(attempts) is int and attempts >= 0:
        settlement_check["attempts"] = attempts
    if state == "done":
        at = _aware_at(step.get("at"))
        if at is None or at.astimezone(_KST).date() != opening.date() or at < opening + AFTER_CLOSE_DELAY:
            settlement_check |= _check("failed", "outside_settlement_window")
        elif type(attempts) is not int or attempts < 1:
            settlement_check |= _check("failed", "settlement_attempt_missing")
    checks = {"settlement": settlement_check}
    for name in ("fills", "sync"):
        value = step.get(name)
        if type(value) is int and value == 0:
            result = _check("passed", "exit_zero", exit_code=0)
        elif type(value) is int:
            result = _check("failed" if final else "pending", "exit_nonzero", exit_code=value)
        elif name == "sync" and value == "off":
            result = _check("failed" if final else "pending", "sync_off")
        elif name == "sync" and isinstance(value, str) and value.startswith("skipped: "):
            result = _check("failed" if final else "pending", "sync_skipped")
        elif name in step and value is None:
            result = _check("failed" if final else "pending", "command_timeout")
        else:
            result = _check("failed" if final else "pending", "result_missing")
        checks[name] = result
    return checks


def _order(
    state: TradingDayState, paths: AccountPaths, rows: list[dict[str, Any]], opening: datetime,
    approved: int, required: int,
) -> dict[str, _Check]:
    order = state.order or {}
    confirmation = state.confirmation or {}
    target = state.targets or {}
    receipts = _receipts(rows, in_progress=order.get("status") in ("started", None))
    checks = {"receipts": receipts}
    started, ended = ([row for row in rows if row["type"] == kind] for kind in ("run_started", "run_finished"))
    run_id = f"{state.day}-daily"
    skip = order.get("detail")
    start_at = _aware_at(started[0].get("at")) if started else None
    run_status = ended[0].get("status") if len(ended) == 1 else None
    if not rows:
        if order.get("status") == "skipped" and isinstance(skip, str) and skip in _SAFE_SKIPS:
            checks["order"] = _check("skipped", skip)
            return checks
        if not order and confirmation.get("status") == "failed" and confirmation.get("detail") == "paper_unpaid":
            checks["order"] = _check("skipped", "paper_unpaid")
            return checks

    approval_kwargs = {"approved_before": approved, "required_days": required}
    if state.approval_needed is None:
        checks["approval"] = _check("pending", "approval_not_recorded", **approval_kwargs)
    elif (state.approval_needed or approved < required or state.approval is not None or state.requests
          or (state.asked_id is not None and not state.asked_id.startswith(("list-", "relist-")))):
        checks["approval"] = _check("failed", "automatic_approval_not_confirmed", **approval_kwargs)
    else:
        checks["approval"] = _check("passed", "no_new_approval", **approval_kwargs)
    checks["targets"] = _targets(target, paths.service_targets_dir / f"{state.day}.json")

    finished_at = _aware_at(ended[0].get("at")) if len(ended) == 1 else None
    reported_at = _aware_at(order.get("at")) if order.get("status") == "done" else None
    milestones = [row for row in rows if row["type"] in ("run_started", "submitting", "placed", "run_finished")]
    moments = [_aware_at(row.get("at")) for row in milestones]
    valid_end = (start_at is not None and finished_at is not None and reported_at is not None
                 and finished_at.astimezone(_KST).date() == state.day
                 and reported_at.astimezone(_KST).date() == state.day and start_at <= finished_at <= reported_at
                 and milestones[0] is started[0] and milestones[-1] is ended[0]
                 and all(left is not None and right is not None and left <= right
                         for left, right in zip(moments, moments[1:])))
    if len(started) > 1 or len(ended) > 1:
        result = _check("failed", "multiple_round_records", starts=len(started), finishes=len(ended))
    elif any(row.get("run") != run_id for row in rows):
        result = _check("failed", "unexpected_round")
    elif started and (start_at is None or started[0].get("day") != state.day.isoformat()
                      or not opening + ORDER_DELAY <= start_at < opening + DEADLINE_AFTER_OPEN):
        result = _check("failed", "outside_order_window")
    elif order.get("status") == "skipped":
        reason = _ORDER_FAILURES.get(skip, "order_skipped") if isinstance(skip, str) else "order_skipped"
        result = _check("failed", reason)
    elif confirmation.get("status") == "failed":
        result = _check("failed", "confirmation_failed")
    elif order.get("status") != "done" and "late" in state.notices:
        result = _check("failed", "order_window_missed")
    elif order.get("status") != "done":
        result = _check("pending", "round_in_progress" if started or order else "round_not_started")
    else:
        if valid_end and receipts["submitted"] == receipts["accepted"] == 0:
            skip = _completed_skip(order, ended[0])
            if skip is not None:
                checks["order"] = _check("skipped", skip)
                return checks
        result = _completed_order(order, ended, receipts, valid_end)
    if start_at is not None:
        result["started_at"] = start_at.astimezone(_KST).isoformat()
    if isinstance(run_status, str) and run_status in _RUN_STATUSES:
        result["run_status"] = run_status
    result["expected_at"] = (opening + ORDER_DELAY).isoformat()
    checks["order"] = result
    if result["status"] == "passed":
        checks["result"] = _result_file(paths, run_id, rows, finished_at, reported_at)
    return checks


def _completed_skip(order: dict[str, Any], end: dict[str, Any]) -> str | None:
    if type(order.get("exit_code")) is not int or type(end.get("placed")) is not int or end["placed"] != 0:
        return None
    status, detail, code = end.get("status"), order.get("detail"), order["exit_code"]
    if status == "halted" and code == 1:
        return "halted"
    if status == "auto_off" and detail == "auto_off" and code == 4:
        return "auto_off"
    if status == "done" and detail == "paper_unpaid" and code in (0, 3):
        return "paper_unpaid"
    if status == "done" and code == 3:
        return "risk_rejected"
    return None


def _completed_order(order: dict[str, Any], ended: list[dict[str, Any]], receipts: _Check, valid_end: bool) -> _Check:
    if type(order.get("exit_code")) is not int or order["exit_code"] != 0:
        result = _check("failed", "order_failed")
        if type(order.get("exit_code")) is int:
            result["exit_code"] = order["exit_code"]
        return result
    if not ended or not valid_end:
        return _check("failed", "round_record_or_time_missing")
    if (ended[0].get("status") != "done" or type(ended[0].get("placed")) is not int
            or ended[0]["placed"] != receipts["accepted"]):
        return _check("failed", "round_result_mismatch")
    return _check("passed", "one_round" if receipts["accepted"] else "completed_without_orders")


def _aware_at(value: object) -> datetime | None:
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
        return at.astimezone(_KST) if at is not None and at.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _result_file(
    paths: AccountPaths, run_id: str, rows: list[dict[str, Any]],
    finished_at: datetime | None, reported_at: datetime | None,
) -> _Check:
    path = paths.results_dir / f"{run_id}.json"
    try:
        if path.is_symlink():
            return _check("failed", "result_file_is_link")
        result = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _check("pending", "result_file_missing")
    except (OSError, ValueError, RecursionError):
        return _check("pending", "result_file_unreadable")
    if not isinstance(result, dict) or result.get("run_id") != run_id or result.get("account") not in (None, "paper"):
        return _check("failed", "result_account_or_round_mismatch")
    if result.get("dry_run") is not False or type(result.get("exit_code")) is not int or result["exit_code"] != 0:
        return _check("failed", "result_dry_run_or_failed")
    at = _aware_at(result.get("at"))
    if at is None or finished_at is None or reported_at is None or not finished_at <= at <= reported_at:
        return _check("failed", "result_time_mismatch")
    orders = result.get("orders")
    if not isinstance(orders, list):
        return _check("failed", "result_orders_missing")
    if result.get("status") == "already_ran" and not orders:
        return _check("passed", "already_ran_with_one_journal_round")
    placed = [(_id(row, "client_order_id"), _id(row.get("order"), "order_id"),
               _request_details(_field(row.get("order"), "request"), nested=True))
              for row in rows if row["type"] == "placed"]
    saved = [(_id(row, "client_order_id"), _id(row, "order_id"), _request_details(row, nested=False)) for row in orders]
    if result.get("status") != "done" or any(details is None for _, _, details in placed + saved) or Counter(placed) != Counter(saved):
        return _check("failed", "result_receipts_mismatch")
    return _check("passed", "result_receipts_match")


def _targets(target: dict[str, Any], path: Path) -> _Check:
    if target.get("status") == "failed":
        return _check("failed", "targets_failed")
    if target.get("status") != "done":
        return _check("pending", "targets_not_ready")
    digest = target.get("sha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        return _check("failed", "target_digest_missing")
    try:
        if path.is_symlink() or not path.is_file():
            return _check("failed", "target_copy_missing")
        with path.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
    except OSError:
        return _check("pending", "target_copy_unreadable")
    if actual != digest:
        return _check("failed", "target_digest_mismatch")
    return _check("passed", "target_digest_matches")


def _receipts(rows: list[dict[str, Any]], *, in_progress: bool) -> _Check:
    submits = [row for row in rows if row["type"] == "submitting"]
    placed = [row for row in rows if row["type"] == "placed"]
    counts = {"submitted": len(submits), "accepted": len(placed)}
    submitted_ids = [_id(row.get("request"), "client_order_id") for row in submits]
    accepted_ids = [_id(row, "client_order_id") for row in placed]
    broker_ids = [_id(row.get("order"), "order_id") for row in placed]
    identifiers = (submitted_ids, accepted_ids, broker_ids)
    if any(None in group for group in identifiers):
        return _check("failed", "receipt_id_missing", **counts)
    if any(len(group) != len(set(group)) for group in identifiers):
        return _check("failed", "duplicate_receipt", **counts)
    observed: dict[str | None, tuple[str, str, Decimal] | None] = {}
    for row in rows:
        if row["type"] == "submitting":
            request = row["request"]
            observed[_id(request, "client_order_id")] = _request_details(request, nested=True)
        elif row["type"] == "placed":
            request = _field(row["order"], "request")
            details = _request_details(request, nested=True)
            client_id = row["client_order_id"]
            if details is None or client_id != _id(request, "client_order_id") or observed.get(client_id) != details:
                return _check("failed", "receipt_without_matching_submission", **counts)
    if Counter(submitted_ids) != Counter(accepted_ids):
        return _check("pending" if in_progress else "failed", "submission_not_matched", **counts)
    return _check("passed", "receipts_match", **counts)


def _id(row: object, key: str) -> str | None:
    value = _field(row, key)
    return value if isinstance(value, str) and value.strip() else None


def _field(row: object, key: str) -> object:
    return row.get(key) if isinstance(row, dict) else None


def _request_details(row: object, *, nested: bool) -> tuple[str, str, Decimal] | None:
    symbol = _id(_field(row, "instrument") if nested else row, "symbol")
    side = _id(row, "side")
    value = _field(row, "quantity")
    if not symbol or side not in ("buy", "sell") or type(value) not in (str, int):
        return None
    try:
        quantity = Decimal(value)
    except InvalidOperation:
        return None
    if not quantity.is_finite() or quantity <= 0:
        return None
    return symbol, side, quantity
