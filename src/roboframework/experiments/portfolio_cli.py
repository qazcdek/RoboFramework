"""2층의 확인(confirm-portfolio), 잠근 시험(holdout-portfolio), 탐색 자리(exploration)의 명령.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutLedger,
    HoldoutLimitError,
    ResearchSettings,
    StoredDailyMarketData,
    split_holdout,
)
from roboframework.backtest.predictions import refuse_tool_columns
from roboframework.market import Market
from roboframework.models import load_experiment_model
from roboframework.storage import StorageError, read_backfill_status

from .acceptance import PORTFOLIO_CRITERIA
from .agent_window import add_window_arguments, require_outside_window
from .choosing import DEFAULT_REFERENCE
from .cli_common import fail, print_json, read_environment
from .confirmation import (
    ConfirmationAlreadyUsedError,
    ConfirmationLedger,
    ConfirmationLimitError,
    PortfolioConfirmationAttempt,
    read_passed_portfolio,
)
from .confirmation_run import CONFIRMATION_FIRST_DAY, ConfirmationDataError, require_merged, require_not_confirmed
from .counted_run import ConfirmationRunError
from .exploration_run import (
    enter_candidate,
    leaving_now,
    max_similarity,
    open_slot,
    predictions_in_use,
    queue_passed,
    queue_tested,
    require_line,
    settle_candidate,
    used_names,
    withdraw_candidate,
)
from .exploration_slot import AccountDaysBook, ExplorationSlot
from .journal import ExperimentJournal
from .leak_ledger import report_leaks
from .locked_run import read_tested, require_not_tested
from .portfolio_choice import PortfolioChoice, read_choice
from .portfolio_confirmation import PortfolioConfirmationRunner, make_request, portfolio_candidate
from .portfolio_holdout import PortfolioHoldoutRunner
from .replay_inputs import capture_inputs, verify_inputs
from .trade_gate import refresh_from_ledgers
from .trading_days import MARKET_HOLIDAYS_VARIABLE, read_market_holidays

# 매일의 목표가 쓰는 운용 시도 번호의 환경 변수.
_ALLOCATION_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
# 이 파일의 명령들. cli의 main이 이것으로 갈라 부른다.
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
COMMANDS = ("confirm-portfolio", "holdout-portfolio", "exploration")
_KNOWN_ERRORS = (
    OSError,
    StorageError,
    ValueError,
    TypeError,
    ConfirmationDataError,
    ConfirmationRunError,
    ConfirmationAlreadyUsedError,
    ConfirmationLimitError,
    HoldoutAlreadyUsedError,
    HoldoutLimitError,
)


def add_portfolio_commands(commands: Any) -> None:
    """이 파일의 명령들의 인자를 더한다.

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
    confirm.add_argument("--holdout-dir", type=Path, required=True, help="the holdout ledger of all layers (read for the mark)")
    confirm.add_argument("--new-ledger", action="store_true", help="create the confirmation folder if it is missing")
    confirm.add_argument("--review", action="store_true", help="look again with new predictions (not counted)")
    add_window_arguments(confirm)
    locked = commands.add_parser(
        "holdout-portfolio",
        parents=[places],
        help="test one confirmed portfolio strategy on the holdout once and record it (layer 2, counted)",
    )
    locked.add_argument("model", type=Path, help="the saved model of the predictions in use")
    locked.add_argument("candidate", help="the candidate ID of the layer 2 confirmation")
    locked.add_argument("--settings", type=Path, required=True)
    locked.add_argument("--data-dir", type=Path, required=True)
    locked.add_argument("--confirmation-dir", type=Path, required=True, help="the layer 2 confirmation folder")
    locked.add_argument("--layer1-dir", type=Path, required=True, help="the layer 1 confirmation folder")
    locked.add_argument("--holdout-dir", type=Path, required=True, help="the holdout ledger of all layers")
    locked.add_argument("--new-ledger", action="store_true", help="use a holdout folder that has no record")
    add_window_arguments(locked)
    slot = commands.add_parser("exploration", parents=[places], help="show or change the exploration slot")
    slot.add_argument("action", choices=("show", "add", "enter", "settle", "withdraw"))
    slot.add_argument("candidate", nargs="?", help="the candidate ID of the layer 2 confirmation (add)")
    slot.add_argument("--confirmation-dir", type=Path, help="the layer 2 confirmation folder (add, enter)")
    slot.add_argument("--holdout-dir", type=Path, help="the holdout ledger (add, after a passed locked test)")
    slot.add_argument("--settings", type=Path)
    slot.add_argument("--data-dir", type=Path)
    slot.add_argument("--market-holidays", type=Path, help=f"default: ${MARKET_HOLIDAYS_VARIABLE}")
    slot.add_argument("--date", type=date.fromisoformat, help="the trading day to enter on (default: today)")
    slot.add_argument("--accept-provisional", action="store_true", help="enter a candidate that has not passed gates 4 and 5")
    slot.add_argument("--reason", help="why the candidate is withdrawn")
    slot.add_argument("--fallen", action="append", default=[], help="a portfolio that failed its review and does not come back")


def run_portfolio_command(options: argparse.Namespace) -> int:
    """이 파일의 명령을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    if options.command == "exploration":
        return run_with_mark(lambda: _exploration(options), None)
    run = {"confirm-portfolio": _confirm, "holdout-portfolio": _holdout}[options.command]
    return run_with_mark(lambda: run(options), (options.layer1_dir, options.confirmation_dir, options.holdout_dir))


def run_with_mark(run: Callable[[], int], ledgers: tuple[Path, Path, Path] | None) -> int:
    """run을 하고, 어떤 예외로 끝나도 강화학습의 표시를 새로 한다. 아는 오류는 알리고 2, 나머지는 그대로 낸다.

    ledgers는 1층과 2층의 확인 장부, 홀드아웃 장부의 폴더다. None이면 표시를 건드리지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    try:
        return run()
    except BaseException as error:
        if ledgers is not None:
            # 적은 뒤 표시를 새로 하기 앞에 죽었거나, 장부가 깨져 거절한 것일 수 있다.
            refresh_mark(*ledgers)
        if isinstance(error, _KNOWN_ERRORS):
            return fail(error)
        raise


def refresh_mark(layer1: Path, layer2: Path, holdout: Path) -> bool | None:
    """세 장부로 강화학습의 표시를 새로 한다. 못 하면 까닭을 표준 오류로 알리고 None이다. 확인이나 시험의 결과는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    for folder, name, result in (
        (layer1, "layer 1 confirmation", "layer 1 has no pass"),
        (layer2, "layer 2 confirmation", "layer 2 has no pass"),
        (holdout, "holdout", "no layer has passed gate 5"),
    ):
        if not folder.is_dir():
            # 없는 폴더는 빈 장부와 같아 표시가 지워진다. 잘못 친 경로를 알아채게 한다.
            print(f"warning: the {name} folder {folder} does not exist, so {result}", file=sys.stderr)
    try:
        return refresh_from_ledgers(layer1, layer2, holdout, checked_at=datetime.now(UTC))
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
    refuse_tool_columns(experiment, "for the confirmation")
    choice = read_choice(options.choice)
    candidate = portfolio_candidate(
        choice, horizon_days=experiment.horizon_days, experiment_id=experiment.id, review=options.review
    )
    try:
        require_not_confirmed(options.confirmation_dir, candidate, record=PortfolioConfirmationAttempt)
    except ConfirmationAlreadyUsedError:
        # 적은 뒤 줄 세우기 앞에 죽었을 수 있어 다시 한다. 다시 재지 않는다. 표시는 거절할 때 늘 새로 한다.
        _after_confirmation(options, candidate, today)
        raise
    require_outside_window(options)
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
    # 원본을 다시 열어 씨앗마다 다른 정정분을 읽지 않도록 확인 하나의 사본을 쓴다.
    with TemporaryDirectory(prefix="roboframework-portfolio-confirmation-") as temporary:
        store = Path(temporary)
        snapshot = capture_inputs(store, options.data_dir, {})
        fixed = verify_inputs(store, snapshot) / "data"
        status = require_merged(read_backfill_status(fixed, Market.KR), CONFIRMATION_FIRST_DAY)
        runner = PortfolioConfirmationRunner(
            data=StoredDailyMarketData(fixed, end=today),
            settings=settings,
            directory=options.confirmation_dir,
            layer1_directory=options.layer1_dir,
            backfill_status=status,
            reference=(reference.experiment_id, reference.settings_id),
            load_data=functools.partial(
                StoredDailyMarketData, fixed, end=today, start=status.first_day, early_days=True
            ),
            create_ledger=options.new_ledger,
        )
        try:
            verdict = runner.confirm(options.model, request)
        except ConfirmationRunError:
            # 실패한 확인도 장부에 적혔다.
            report_leaks(options.layer1_dir, options.confirmation_dir)
            raise
    mark = refresh_mark(options.layer1_dir, options.confirmation_dir, options.holdout_dir)
    document = verdict.to_document() | {"trade_gate": mark, "queued": _after_confirmation(options, candidate, today)}
    print_json(document)
    return 0 if verdict.outcome == "passed" else 1


def _after_confirmation(options: argparse.Namespace, candidate: str, today: date) -> bool | None:
    """새어 나간 횟수를 적고, 통과한 확인이면 줄에 세워 참을 돌려준다. 실패는 알리기만 하고 None이다."""
    report_leaks(options.layer1_dir, options.confirmation_dir)
    try:
        ledger = ConfirmationLedger(options.confirmation_dir, record=PortfolioConfirmationAttempt)
        record = next(item for item in ledger.attempts() if item.candidate_id == candidate)
        if record.passed and record.is_counted:
            allocations, number, _ = _places(options)
            return queue_passed(allocations, number, options.confirmation_dir, candidate, today=today)
    except (OSError, StorageError, ValueError) as error:
        print(
            f"warning: {candidate} was not queued, run the same command again or exploration add: {error}",
            file=sys.stderr,
        )
        return None
    return False


def _holdout(options: argparse.Namespace) -> int:
    today = datetime.now(Market.KR.timezone).date()
    allocations, number, _ = _places(options)
    # 운용 시도의 번호가 틀리면 재기 앞에 거절한다.
    open_slot(allocations, number)
    found = read_passed_portfolio(options.confirmation_dir, options.candidate, criteria=PORTFOLIO_CRITERIA)
    name = str(found.portfolio.get("name"))
    try:
        require_not_tested(HoldoutLedger(options.holdout_dir, limit=1), options.candidate)
        # 끝난 뒤 탐색 자리에 옮기지 못할 것이면 세기 앞에 거절한다.
        require_line(allocations, number, options.confirmation_dir, options.candidate)
        require_outside_window(options)
        refuse_tool_columns(load_experiment_model(options.model).experiment, "for the locked test")
        verdict = PortfolioHoldoutRunner(
            data=StoredDailyMarketData(options.data_dir, end=today),
            settings=ResearchSettings.from_json(options.settings.read_text(encoding="utf-8")),
            directory=options.holdout_dir,
            confirmation_directory=options.confirmation_dir,
            layer1_directory=options.layer1_dir,
            predictions=predictions_in_use(allocations, number),
            load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today),
            create_ledger=options.new_ledger,
        ).test(options.model, options.candidate)
    except (HoldoutAlreadyUsedError, ConfirmationRunError):
        # 적은 뒤 줄을 고치기 앞에 죽었거나 실패했다. 다시 재지 않고 줄만 고친다.
        _after_holdout(options, name, allocations, number)
        raise
    mark = refresh_mark(options.layer1_dir, options.confirmation_dir, options.holdout_dir)
    place = _after_holdout(options, name, allocations, number)
    print_json(verdict.to_document() | {"trade_gate": mark, "slot": place})
    if place is None:
        # 셌지만 탐색 자리에 옮기지 못했다. 같은 명령을 다시 불러야 한다.
        return 2
    return 0 if verdict.is_accepted else 1


def _after_holdout(
    options: argparse.Namespace, name: str, allocations: ExperimentJournal, number: int
) -> str | None:
    """장부에 적힌 결과를 탐색 자리에 옮긴다. 실패는 알리기만 하고 None이다."""
    try:
        tested = read_tested(options.holdout_dir, options.candidate)
        if tested is None:
            return None
        place = queue_tested(allocations, number, options.confirmation_dir, options.candidate, tested)
    except (OSError, StorageError, ValueError) as error:
        print(
            f"warning: the exploration slot was not changed, run the same command again: {error}", file=sys.stderr
        )
        return None
    if tested.failure is not None and place in ("testing", "kept"):
        # 남기로 한 뒤에는 시험 중인 후보가 없어 withdraw로 뺄 수 없다.
        way = "withdraw it (exploration withdraw)" if place == "testing" else "take it out with a new allocation attempt"
        print(f"warning: {name} is running but {tested.failure}; {way}", file=sys.stderr)
    return place


def _exploration(options: argparse.Namespace) -> int:
    today = datetime.now(Market.KR.timezone).date()
    allocations, number, targets = _places(options)
    changed = True
    if options.action == "show":
        slot, changed = open_slot(allocations, number), False
    elif options.action == "add":
        if options.candidate is None or options.confirmation_dir is None:
            raise ValueError("add needs the candidate ID and --confirmation-dir")
        tested = None if options.holdout_dir is None else read_tested(options.holdout_dir, options.candidate)
        queue_passed(
            allocations, number, options.confirmation_dir, options.candidate, today=today, again=True, tested=tested
        )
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
    if None in (options.settings, options.data_dir, options.confirmation_dir, holidays):
        raise ValueError(
            "enter needs --settings, --data-dir, --confirmation-dir and --market-holidays "
            f"(or {MARKET_HOLIDAYS_VARIABLE})"
        )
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
        confirmations=options.confirmation_dir,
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
        # 관문 4나 5를 지나지 못했는데 아직 운용에 있는 것. 사람이 빼야 한다.
        "rejected": {
            name: slot.rejection(name) for name in sorted(slot.running.portfolios) if slot.rejection(name) is not None
        },
        "queue": [
            {"name": item.name, "queued_on": item.queued_on.isoformat(), "provisional": item.line.provisional}
            for item in slot.waiting
        ],
        "events": [
            {"day": item.day.isoformat(), "name": item.name, "kind": item.kind, "reason": item.reason}
            for item in slot.events
        ],
    }
