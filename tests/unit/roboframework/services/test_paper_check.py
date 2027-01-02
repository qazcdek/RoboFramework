"""가짜 날짜·장부·마감 상태로 모의매매의 저장 결과를 확인한다.

@doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

from roboframework.services import cli, paper_check
from roboframework.services.trading import TradingDays, TradingDayState
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import OrderJournal

_DAY = date(2027, 1, 4)
_RUN = f"{_DAY}-daily"
_OPEN = datetime.fromisoformat("2027-01-04T10:00:00+09:00")
_START = _OPEN.replace(minute=1)
_END = _START.replace(second=2)
_CLOSED = _OPEN.replace(hour=17, minute=2)
_SOURCE = b'{"mock_targets": true}\n'


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.fixture
def paper(tmp_path: Path) -> tuple[Path, Path, TradingDayState]:
    folder = tmp_path / "paper"
    calendar = tmp_path / "calendar.json"
    calendar.write_text('{"2027": {"late_open": {"2027-01-04": "10:00"}}}')
    days = TradingDays(folder)
    for previous in (28, 29, 30):
        days.write(TradingDayState(day=date(2026, 12, previous), approval="approved"))
    target_copy = AccountPaths(folder).service_targets_dir / f"{_DAY}.json"
    target_copy.parent.mkdir(parents=True)
    target_copy.write_bytes(_SOURCE)
    state = TradingDayState(
        day=_DAY, approval_needed=False, confirmation={"kind": "order_list", "request_id": f"list-{_DAY}"},
        targets={"status": "done", "copy": f"/trading/service/targets/{_DAY}.json",
                 "sha256": hashlib.sha256(_SOURCE).hexdigest()},
        order={"status": "done", "exit_code": 0, "at": _END.isoformat()},
    )
    days.write(state)
    return folder, calendar, state


def _round(folder: Path, *, orders: int = 1, duplicate: bool = False, start: datetime = _START) -> None:
    journal = OrderJournal(folder)
    journal.append("run_started", at=start, day=_DAY.isoformat(), run=_RUN)
    receipts = []
    for number in range(orders):
        client_id = f"fake-client-{number if not duplicate else 0}"
        order_id = f"fake-broker-{number}"
        request = {"client_order_id": client_id, "instrument": {"symbol": "000001"}, "side": "buy", "quantity": "1"}
        journal.append("submitting", at=start, run=_RUN, request=request)
        journal.append("placed", at=start, run=_RUN, client_order_id=client_id,
                       order={"order_id": order_id, "request": request})
        receipts.append({"order_id": order_id, "client_order_id": client_id,
                         "symbol": "000001", "side": "buy", "quantity": "1.0"})
    journal.append("run_finished", at=start.replace(second=1), run=_RUN, status="done", placed=orders)
    _result(folder, receipts)


def _result(folder: Path, orders: list[dict[str, str]], **extra) -> Path:
    target = AccountPaths(folder).results_dir / f"{_RUN}.json"
    target.parent.mkdir(exist_ok=True)
    result = {"at": _END.isoformat(), "run_id": _RUN, "dry_run": False,
              "exit_code": 0, "status": "done", "orders": orders, **extra}
    target.write_text(json.dumps(result))
    return target


def _cli(paper: tuple[Path, Path, TradingDayState], phase: str = "order") -> int:
    folder, calendar, _ = paper
    return cli.main(["paper-check", "--day", _DAY.isoformat(), "--phase", phase, "--trading-dir", str(folder),
                     "--market-days", str(calendar), "--wait-seconds", "0", "--json"], environ={})


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_order_confirms_one_round_and_preserves_files(paper, capsys):
    folder, _, _ = paper
    _round(folder)
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    assert _cli(paper) == 0
    out = capsys.readouterr().out
    assert all(value not in out for value in ("fake-client", "fake-broker", "mock_targets", "/trading", str(folder)))
    checks = json.loads(out)["checks"]
    assert checks["approval"]["approved_before"] == 3
    assert checks["order"]["expected_at"] == _START.isoformat()
    assert checks["order"]["started_at"] == _START.isoformat()
    assert checks["receipts"]["submitted"] == checks["receipts"]["accepted"] == 1
    assert checks["result"]["reason"] == "result_receipts_match"
    assert {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()} == before


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.mark.parametrize(
    "orders,duplicate,start,exit_code,check,reason",
    [
        (0, False, _START, 0, "order", "completed_without_orders"),
        (2, True, _START, 1, "receipts", "duplicate_receipt"),
        (1, False, _OPEN, 1, "order", "outside_order_window"),
        (1, False, _OPEN.replace(minute=30), 1, "order", "outside_order_window"),
    ],
)
def test_round_count_duplicates_and_window(paper, capsys, orders, duplicate, start, exit_code, check, reason):
    _round(paper[0], orders=orders, duplicate=duplicate, start=start)
    assert _cli(paper) == exit_code
    assert json.loads(capsys.readouterr().out)["checks"][check]["reason"] == reason


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_same_id_second_start_is_not_collapsed(paper, capsys):
    _round(paper[0])
    OrderJournal(paper[0]).append("run_started", at=_START, day=_DAY.isoformat(), run=_RUN)
    assert _cli(paper) == 1
    assert json.loads(capsys.readouterr().out)["checks"]["order"]["reason"] == "multiple_round_records"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_unconfirmed_submission_is_failure_even_when_the_day_was_skipped(paper, capsys):
    folder, _, state = paper
    journal = OrderJournal(folder)
    journal.append("run_started", at=_START, day=_DAY.isoformat(), run=_RUN)
    journal.append("submitting", at=_START, run=_RUN, request={"client_order_id": "fake-unconfirmed"})
    TradingDays(folder).write(replace(state, order={"status": "skipped", "detail": "order_unconfirmed"}))
    assert _cli(paper) == 1
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["order"]["reason"] == "submission_unknown"
    assert checks["receipts"]["reason"] == "submission_not_matched"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_known_safety_skip_differs_from_normal_zero_orders(paper, capsys):
    folder, _, state = paper
    TradingDays(folder).write(replace(state, order={"status": "skipped", "detail": "auto_off"}))
    assert _cli(paper) == 4
    assert json.loads(capsys.readouterr().out)["checks"]["order"]["reason"] == "auto_off"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_only_the_canonical_target_copy_is_checked(paper, capsys):
    folder, _, state = paper
    _round(folder)
    days = TradingDays(folder)
    days.write(replace(state, targets={**state.targets, "copy": "/unrelated-location/file"}))
    copy = AccountPaths(folder).service_targets_dir / f"{_DAY}.json"
    copy.write_bytes(b"not the stated hash")
    assert _cli(paper) == 1
    assert json.loads(capsys.readouterr().out)["checks"]["targets"]["reason"] == "target_digest_mismatch"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_parent_symlink_cannot_redirect_an_account_record(paper, capsys):
    folder, _, _ = paper
    _round(folder)
    targets = AccountPaths(folder).service_targets_dir
    elsewhere = folder.parent / "other-account-targets"
    targets.rename(elsewhere)
    targets.symlink_to(elsewhere, target_is_directory=True)
    assert _cli(paper) == 1
    assert json.loads(capsys.readouterr().out)["checks"]["state"]["reason"] == "record_path_invalid"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_approval_history_must_match_automatic_flag(paper, capsys):
    folder, _, _ = paper
    _round(folder)
    TradingDays(folder).path(date(2026, 12, 28)).unlink()
    assert _cli(paper) == 1
    approval = json.loads(capsys.readouterr().out)["checks"]["approval"]
    assert approval["reason"] == "automatic_approval_not_confirmed"
    assert approval["approved_before"] == 2


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.mark.parametrize(
    "changes,reason",
    [({"dry_run": True}, "result_dry_run_or_failed"),
     ({"account": "live"}, "result_account_or_round_mismatch"),
     ({"at": _OPEN.isoformat()}, "result_time_mismatch"),
     ({}, "result_receipts_mismatch")],
)
def test_rejects_result_file_that_does_not_prove_the_same_round(paper, capsys, changes, reason):
    folder, _, _ = paper
    _round(folder)
    _result(folder, [{"order_id": "fake-other-broker", "client_order_id": "fake-client-0"}], **changes)
    assert _cli(paper) == 1
    assert json.loads(capsys.readouterr().out)["checks"]["result"]["reason"] == reason


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_restart_result_uses_original_journal_receipts(paper, capsys):
    folder, _, _ = paper
    _round(folder)
    _result(folder, [], status="already_ran")
    assert _cli(paper) == 0
    assert json.loads(capsys.readouterr().out)["checks"]["result"]["reason"] == "already_ran_with_one_journal_round"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_result_identifiers_are_not_enough_if_trade_details_changed(paper, capsys):
    folder, _, _ = paper
    _round(folder)
    _result(folder, [{"order_id": "fake-broker-0", "client_order_id": "fake-client-0",
                      "symbol": "000002", "side": "sell", "quantity": "1"}])
    assert _cli(paper) == 1
    assert json.loads(capsys.readouterr().out)["checks"]["result"]["reason"] == "result_receipts_mismatch"


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.mark.parametrize("cause", ["out_of_range", "placed_after_finish"])
def test_refuses_unusable_order_chronology(paper, capsys, cause):
    folder, _, _ = paper
    _round(folder)
    journal = OrderJournal(folder)
    rows = journal.records()
    if cause == "out_of_range":
        rows[0]["at"] = "0001-01-01T00:00:00+23:59"
    else:
        rows[2], rows[3] = rows[3], rows[2]
    journal.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert _cli(paper) == 1
    expected = "outside_order_window" if cause == "out_of_range" else "round_record_or_time_missing"
    assert json.loads(capsys.readouterr().out)["checks"]["order"]["reason"] == expected


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.mark.parametrize(
    "after,exit_code,sync_reason",
    [
        ({"status": "done", "attempts": 1, "fills": 0, "sync": 0}, 0, "exit_zero"),
        ({"status": "done", "attempts": 1, "fills": 0, "sync": "off"}, 1, "sync_off"),
        ({"status": "done", "attempts": 1, "fills": 0, "sync": "skipped: sign_in"}, 1, "sync_skipped"),
        ({"status": "pending", "attempts": 1, "fills": 1, "sync": None}, 3, "command_timeout"),
        ({"status": "failed", "attempts": 4, "fills": 0, "sync": 2}, 1, "exit_nonzero"),
        ({"status": "done", "attempts": 1, "fills": False, "sync": 0}, 1, "exit_zero"),
    ],
)
def test_close_reports_each_exit_independently(paper, capsys, after, exit_code, sync_reason):
    folder, _, state = paper
    TradingDays(folder).write(replace(state, after_close={**after, "at": _CLOSED.isoformat(),
                                                         "detail": "secret from the service"}))
    assert _cli(paper, phase="close") == exit_code
    out = capsys.readouterr().out
    assert "secret from the service" not in out
    checks = json.loads(out)["checks"]
    assert checks["settlement"]["attempts"] == after["attempts"]
    assert checks["sync"]["reason"] == sync_reason
    if after["fills"] is False:
        assert checks["fills"]["status"] == "failed"


class _Clock:
    def __init__(self, callback: Callable[[], None] | None = None) -> None:
        self.delays: list[float] = []
        self.callback = callback

    def now(self) -> float:
        return sum(self.delays)

    def sleep(self, seconds: float) -> None:
        self.delays.append(seconds)
        if self.callback:
            self.callback()


def _poll(paper, clock: _Clock, *, wait: int, phase: str = "order") -> int:
    folder, calendar, _ = paper
    return paper_check.run_cli(_DAY, phase, folder, market_days=calendar, approval_days=None, wait_seconds=wait,
                               as_json=True, environ={}, clock=clock.now, sleep=clock.sleep)


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_transient_read_retries_and_exits_on_recovery(paper, capsys):
    folder, _, _ = paper
    journal = OrderJournal(folder)
    journal.path.write_text('{"type": "cut')

    def recover() -> None:
        if len(clock.delays) == 3:
            journal.path.unlink()
            _round(folder)

    clock = _Clock(recover)
    assert _poll(paper, clock, wait=300) == 0
    report = json.loads(capsys.readouterr().out)
    assert clock.delays == [5, 10, 20]
    assert report["attempts"] == 4
    assert not report["wait_exhausted"]


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
@pytest.mark.parametrize("missing,exit_code", [(True, 3), (False, 1)])
def test_backoff_is_capped_and_preserves_last_result(paper, capsys, missing, exit_code):
    folder, _, state = paper
    days = TradingDays(folder)
    if missing:
        days.path(_DAY).unlink()
    else:
        days.write(replace(state, order={"status": "done", "exit_code": 1, "at": _END.isoformat()}))
    clock = _Clock()
    assert _poll(paper, clock, wait=215) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert clock.delays == [5, 10, 20, 40, 60, 60, 20]
    assert (report["attempts"], report["waited_seconds"], report["wait_exhausted"]) == (8, 215, True)


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_close_can_recover_after_service_retries(paper, capsys):
    folder, _, state = paper
    days = TradingDays(folder)
    days.write(replace(state, after_close={"status": "failed", "fills": 1, "sync": 1, "attempts": 1}))

    def recover() -> None:
        days.write(replace(state, after_close={"status": "done", "fills": 0, "sync": 0, "attempts": 2,
                                               "at": _CLOSED.isoformat()}))

    clock = _Clock(recover)
    assert _poll(paper, clock, wait=40, phase="close") == 0
    report = json.loads(capsys.readouterr().out)
    assert clock.delays == [5]
    assert report["checks"]["settlement"]["attempts"] == 2


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_refuses_a_live_account_without_waiting(paper, capsys):
    AccountPaths(paper[0]).account_file.write_text("private marker")
    clock = _Clock()
    assert _poll(paper, clock, wait=300) == 1
    out = capsys.readouterr().out
    assert "private marker" not in out
    assert json.loads(out)["checks"]["account"]["reason"] == "live_account"
    assert not clock.delays


# @doc: knowledge/semantic/design/Deploy.md#1381-모의매매-결과-확인
def test_holiday_looks_for_no_rounds(paper, capsys):
    _, calendar, _ = paper
    calendar.write_text('{"2027": ["2027-01-04"]}')
    assert _cli(paper) == 4
    assert json.loads(capsys.readouterr().out)["checks"]["calendar"]["reason"] == "market_closed"
