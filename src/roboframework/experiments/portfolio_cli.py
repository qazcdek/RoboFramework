"""2층의 확인(confirm-portfolio)과 탐색 자리(exploration)의 명령.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from roboframework.backtest import ResearchSettings, StoredDailyMarketData, split_holdout
from roboframework.market import Market
from roboframework.models import load_experiment_model
from roboframework.storage import StorageError, read_backfill_status

from .choosing import DEFAULT_REFERENCE
from .cli_common import fail, print_json, read_environment
from .confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationLedger,
    ConfirmationLimitError,
    PortfolioConfirmationAttempt,
)
from .confirmation_run import CONFIRMATION_FIRST_DAY, ConfirmationDataError, require_merged, require_not_confirmed
from .counted_run import ConfirmationRunError
from .exploration_run import (
    enter_candidate,
    leaving_now,
    max_similarity,
    open_slot,
    queue_passed,
    settle_candidate,
    used_names,
    withdraw_candidate,
)
from .exploration_slot import AccountDaysBook, ExplorationSlot
from .journal import ExperimentJournal
from .portfolio_choice import PortfolioChoice, read_choice
from .portfolio_confirmation import PortfolioConfirmationRunner, make_request, portfolio_candidate
from .trade_gate import refresh_from_ledgers
from .trading_days import MARKET_HOLIDAYS_VARIABLE, read_market_holidays

# 매일의 목표가 쓰는 운용 시도 번호의 환경 변수.
_ALLOCATION_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
# 이 파일의 명령들. cli의 main이 이것으로 갈라 부른다.
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
COMMANDS = ("confirm-portfolio", "exploration")


def add_portfolio_commands(commands: Any) -> None:
    """두 명령의 인자를 더한다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    places = argparse.ArgumentParser(add_help=False)
    places.add_argument("--journal-dir", type=Path, required=True)
    places.add_argument("--allocation", type=int, help=f"the allocation attempt of the daily targets (default: ${_ALLOCATION_VARIABLE})")
    places.add_argument("--allocation-dir", type=Path)
    places.add_argument("--targets-dir", type=Path)
    confirm = commands.add_parser(
        "confirm-portfolio",
        parents=[places],
        help="confirm one portfolio strategy on 2016-2020 once and record it (layer 2, counted)",
    )
    confirm.add_argument("model", type=Path, help="the saved model of attempt 33 (with --review, of the new predictions)")
    confirm.add_argument("choice", type=Path, help="the strategy file")
    confirm.add_argument("--name", required=True, help="the name the portfolio will have in the allocation setting")
    confirm.add_argument("--chosen-on", type=date.fromisoformat, required=True, help="the day it passed the first gate")
    confirm.add_argument("--settings", type=Path, required=True)
    confirm.add_argument("--data-dir", type=Path, required=True)
    confirm.add_argument("--confirmation-dir", type=Path, required=True, help="the layer 2 confirmation folder")
    confirm.add_argument("--layer1-dir", type=Path, required=True, help="the layer 1 confirmation folder")
    confirm.add_argument("--new-ledger", action="store_true", help="create the confirmation folder if it is missing")
    confirm.add_argument("--review", action="store_true", help="look again with new predictions (not counted)")
    slot = commands.add_parser("exploration", parents=[places], help="show or change the exploration slot")
    slot.add_argument("action", choices=("show", "add", "enter", "settle", "withdraw"))
    slot.add_argument("candidate", nargs="?", help="the candidate ID of the layer 2 confirmation (add)")
    slot.add_argument("--confirmation-dir", type=Path, help="the layer 2 confirmation folder (add)")
    slot.add_argument("--settings", type=Path)
    slot.add_argument("--data-dir", type=Path)
    slot.add_argument("--market-holidays", type=Path, help=f"default: ${MARKET_HOLIDAYS_VARIABLE}")
    slot.add_argument("--date", type=date.fromisoformat, help="the trading day to enter on (default: today)")
    slot.add_argument("--accept-provisional", action="store_true", help="enter a candidate that is still provisional")
    slot.add_argument("--reason", help="why the candidate is withdrawn")
    slot.add_argument("--fallen", action="append", default=[], help="a portfolio that failed its review and does not come back")


def run_portfolio_command(options: argparse.Namespace) -> int:
    """confirm-portfolio나 exploration을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    try:
        return _confirm(options) if options.command == "confirm-portfolio" else _exploration(options)
    except (
        OSError,
        StorageError,
        ValueError,
        TypeError,
        ConfirmationDataError,
        ConfirmationRunError,
        ConfirmationAlreadyUsedError,
        ConfirmationLimitError,
    ) as error:
        return fail(error)


def refresh_mark(layer1: Path, layer2: Path) -> bool | None:
    """두 장부로 강화학습의 표시를 새로 한다. 못 하면 까닭을 표준 오류로 알리고 None이다. 확인의 결과는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    try:
        return refresh_from_ledgers(layer1, layer2, checked_at=datetime.now(UTC))
    except (OSError, StorageError, ValueError) as error:
        print(f"warning: the mark for reinforcement learning was not refreshed: {error}", file=sys.stderr)
        return None


def finished_confirmations(directory: Path | None) -> int:
    """2층 장부에서 끝난 확인의 수(다시 보기는 빼고). 폴더를 주지 않았거나 없으면 0이다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    if directory is None or not directory.is_dir():
        return 0
    ledger = ConfirmationLedger(directory, record=PortfolioConfirmationAttempt)
    return sum(item.is_finished and item.is_counted for item in ledger.attempts())


def _confirm(options: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    today = now.astimezone(Market.KR.timezone).date()
    experiment = load_experiment_model(options.model).experiment
    choice = read_choice(options.choice)
    candidate = portfolio_candidate(
        choice, horizon_days=experiment.horizon_days, experiment_id=experiment.id, review=options.review
    )
    try:
        require_not_confirmed(options.confirmation_dir, candidate, record=PortfolioConfirmationAttempt)
    except ConfirmationAlreadyUsedError:
        # 적은 뒤 표시와 줄 세우기 앞에 죽었을 수 있어, 그 둘만 다시 한다. 다시 재지 않는다.
        _after_confirmation(options, candidate, today)
        raise
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    status = read_backfill_status(options.data_dir, Market.KR)
    require_merged(status, CONFIRMATION_FIRST_DAY)
    journal = ExperimentJournal(options.journal_dir)
    if DEFAULT_REFERENCE not in {item.number for item in journal.attempts()}:
        raise ValueError(f"the journal has no attempt {DEFAULT_REFERENCE}")
    reference = journal.read(DEFAULT_REFERENCE)
    allocations, number, targets = _places(options)
    slot = open_slot(allocations, number)
    resolved = choice.resolved()
    # 다시 보는 전략이 운용 설정에 있으면 그것을 뺀 나머지가 E라 나갈 것을 정하지 않는다.
    is_running = any(item.resolved() == resolved for item in slot.running.portfolios.values())
    request = make_request(
        slot.running,
        choice,
        name=options.name,
        chosen_on=options.chosen_on,
        allocation_trial=number,
        trial_count=journal.count(),
        left=None if is_running else leaving_now(slot.running, targets),
        taken=used_names(slot),
        review=options.review,
    )
    runner = PortfolioConfirmationRunner(
        data=StoredDailyMarketData(options.data_dir, end=today),
        settings=settings,
        directory=options.confirmation_dir,
        layer1_directory=options.layer1_dir,
        backfill_status=status,
        reference=(reference.experiment_id, reference.settings_id),
        load_data=functools.partial(
            StoredDailyMarketData, options.data_dir, end=today, start=status.first_day, early_days=True
        ),
        create_ledger=options.new_ledger,
    )
    verdict = runner.confirm(options.model, request)
    document = verdict.to_document() | _after_confirmation(options, candidate, today)
    print_json(document)
    return 0 if verdict.outcome == "passed" else 1


def _after_confirmation(options: argparse.Namespace, candidate: str, today: date) -> dict[str, object]:
    """강화학습의 표시를 새로 하고, 통과한 확인이면 줄에 세운다. 실패는 알리기만 한다."""
    done: dict[str, object] = {"trade_gate": refresh_mark(options.layer1_dir, options.confirmation_dir), "queued": False}
    try:
        ledger = ConfirmationLedger(options.confirmation_dir, record=PortfolioConfirmationAttempt)
        record = next(item for item in ledger.attempts() if item.candidate_id == candidate)
        if record.passed and record.is_counted:
            allocations, number, _ = _places(options)
            done["queued"] = queue_passed(allocations, number, options.confirmation_dir, candidate, today=today)
    except (OSError, StorageError, ValueError) as error:
        done["queued"] = None
        print(
            f"warning: {candidate} was not queued, run the same command again or exploration add: {error}",
            file=sys.stderr,
        )
    return done


def _exploration(options: argparse.Namespace) -> int:
    today = datetime.now(Market.KR.timezone).date()
    allocations, number, targets = _places(options)
    changed = True
    if options.action == "show":
        slot, changed = open_slot(allocations, number), False
    elif options.action == "add":
        if options.candidate is None or options.confirmation_dir is None:
            raise ValueError("add needs the candidate ID and --confirmation-dir")
        queue_passed(allocations, number, options.confirmation_dir, options.candidate, today=today, again=True)
        slot = open_slot(allocations, number)
    elif options.action == "enter":
        slot = _enter(options, allocations, number, targets, today)
    elif options.action == "settle":
        slot, changed = settle_candidate(allocations, number, targets=targets, fallen=options.fallen)
    else:
        if options.reason is None:
            raise ValueError("withdraw needs --reason")
        slot = withdraw_candidate(allocations, number, today=today, reason=options.reason, fallen=options.fallen)
    print_json(_view(slot, number, targets, changed))
    return 0


def _enter(
    options: argparse.Namespace, allocations: ExperimentJournal, number: int, targets: Path, today: date
) -> ExplorationSlot:
    holidays = options.market_holidays or read_environment(MARKET_HOLIDAYS_VARIABLE, Path)
    if options.settings is None or options.data_dir is None or holidays is None:
        raise ValueError(f"enter needs --settings, --data-dir and --market-holidays (or {MARKET_HOLIDAYS_VARIABLE})")
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    journal = ExperimentJournal(options.journal_dir)

    def correlate(choice: PortfolioChoice, existing: Mapping[str, PortfolioChoice]) -> float:
        data = StoredDailyMarketData(options.data_dir, end=today)
        open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end
        return max_similarity(
            journal, data, settings, choice, existing, open_end=open_end, reference=DEFAULT_REFERENCE
        )

    return enter_candidate(
        allocations,
        number,
        day=options.date or today,
        today=today,
        calendar=read_market_holidays(holidays),
        correlate=correlate,
        targets=targets,
        accept_provisional=options.accept_provisional,
    )


def _places(options: argparse.Namespace) -> tuple[ExperimentJournal, int, Path]:
    """운용 시도 기록, 운용 시도 번호, 목표 폴더."""
    number = options.allocation
    if number is None:
        number = read_environment(_ALLOCATION_VARIABLE, int)
    if number is None:
        raise ValueError(f"no allocation attempt is given (--allocation or {_ALLOCATION_VARIABLE})")
    root = options.journal_dir.parent
    return ExperimentJournal(options.allocation_dir or root / "allocations"), number, options.targets_dir or root / "targets"


def _view(slot: ExplorationSlot, number: int, targets: Path, changed: bool) -> dict[str, object]:
    """탐색 자리의 지금. 수익은 넣지 않고 두 계좌의 날 수만 보인다."""
    exploration = slot.running.exploration
    trial = slot.running.trial
    days = None
    if trial is not None:
        try:
            saved = AccountDaysBook(targets).read()
        except ValueError:
            saved = None
        if saved is not None and exploration is not None and (saved.trial, saved.entered_on) == (trial, exploration.entered_on):
            days = len(saved.days)
        else:
            days = 0
    return {
        "allocation": number,
        "changed": changed,
        "portfolios": sorted(slot.running.portfolios),
        "trial": trial,
        "entered_on": None if exploration is None or exploration.entered_on is None else exploration.entered_on.isoformat(),
        "left": None if exploration is None else exploration.left,
        "day_count": days,
        "queue": [
            {"name": item.name, "queued_on": item.queued_on.isoformat(), "provisional": item.line.provisional}
            for item in slot.queue
        ],
        "events": [
            {"day": item.day.isoformat(), "name": item.name, "kind": item.kind, "reason": item.reason}
            for item in slot.events
        ],
    }
