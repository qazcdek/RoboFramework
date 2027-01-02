"""실험을 돌리고 순위를 보는 명령.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    DEFAULT_HORIZONS,
    DEFAULT_PREMIUM_PER_DAY,
    EarlyDataError,
    HoldoutAlreadyUsedError,
    HoldoutLimitError,
    MissingIndexError,
    PastMarketData,
    ResearchSettings,
    StoredDailyMarketData,
    check_early_days,
    compare_predictions,
    require_stored_indexes,
    stored_trading_days,
    split_holdout,
)
from roboframework.backtest.external import require_stored_external
from roboframework.backtest.predictions import refuse_tool_columns
from roboframework.features import PartChoice, PartKind, StockFeature, find_part, read_tool_columns
from roboframework.market import Market
from roboframework.models import (
    DeviceError,
    experiment_from_json,
    load_experiment_model,
    read_experiment,
)
from roboframework.models.calibration import EVIDENCE
from roboframework.storage import IndexCloseStore, RawDailyBarStore, StorageError, read_backfill_status

from .agent_window import add_window_arguments, require_outside_window
from .allocation import read_setting, view_allocation
from .allocation_diagnosis import DiagnosisRequest, run_diagnosis, summarize_folder
from .bundle_returns import ComparisonRefused, ReturnSources, compare_bundles
from .candidates import CandidateSources, read_bundle, show_candidates
from .catalog import CatalogSources, current_models, list_attempts, show_attempt
from .choosing import DEFAULT_REFERENCE, choosing_report, read_incumbent_id
from .cli_common import fail as _fail
from .cli_common import print_json as _print
from .cli_common import read_environment as _environment
from .combination import load_members
from .confirmation import ConfirmationAlreadyUsedError
from .confirmation_run import (
    CONFIRMATION_FIRST_DAY,
    ConfirmationRunError,
    ConfirmationRunner,
    confirmation_candidate,
    require_merged,
    require_not_confirmed,
)
from .gate1 import (
    MORE_SEEDS,
    REMEASURES,
    feature_correlations,
    fill_gate1,
    journal_features,
    read_feature_correlations,
    remeasure,
    write_feature_correlations,
)
from .homework import (
    HomeworkBook,
    HomeworkPlan,
    ModelProposers,
    plan_week,
    review,
    run_week,
    summarize_week,
    week_of,
)
from .deploy_steps import REFUSALS, DeployPlan, StepFailed, is_out_of_memory
from .full_history import FULL_HISTORY_FIRST_DAY, FullHistory
from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at
from .live_allocation import DEFAULT_RETRAIN_DAYS, DEFAULT_ROLL_START, PolicyUnusable
from .policy_test import DEFAULT_SEED_COUNT, run_policy_command
from .portfolio_choice import read_choice, rules_version_of
from .portfolio_cli import COMMANDS as PORTFOLIO_COMMANDS
from .leak_ledger import report_leaks, update_leaks
from .portfolio_cli import add_portfolio_commands, finished_confirmations, refresh_mark, run_portfolio_command, run_with_mark
from .prediction_cli import add_prediction_commands, run_prediction_command
from .runner import TOOL_COLUMNS_FOLDER, ExperimentRunner
from .screening import (
    ScreeningAttempt,
    ScreeningJournal,
    experiment_keys,
    feature_key,
    judge,
    read_request,
)
from .shadow_targets import make_shadow_targets
from .summary import summarize_agreement
from .targets import ACCOUNTS, NO_LAYER1, RefusalReason, TargetsBook, TargetsRefused, make_daily_targets
from .trade_gate import TRADE_GATE_DIR_VARIABLE, require_trade_gate
from .trading_days import MARKET_HOLIDAYS_VARIABLE, MarketHolidays, read_market_holidays


# --stop-at으로 멈춘 운용 시도. 기록은 끝나지 않았고 같은 명령으로 이어진다.
_PAUSED = 3


def main(arguments: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    options = _parse(arguments)
    if options.command == "replay":
        from .replay import run_replay

        return run_replay(options)
    if options.command == "research-allocate":
        from .research_gate import run_research_allocation

        return run_research_allocation(options)
    if options.command == "research-paper-targets":
        from .research_gate import run_research_paper_targets

        return run_research_paper_targets(options)
    if options.command in ("run", "screen") and options.early_start is not None:
        # 시도로 세기 전에 거부한다. 2016~2019의 1층 성적은 확인 구간이라 고르기에서 보이면 안 된다.
        return _fail(ValueError(_EARLY_REFUSAL))
    if options.command == "summarize-diagnosis":
        return _summarize_diagnosis(options)
    if options.command == "catalog":
        return _catalog(options)
    if options.command == "confirm":
        return _confirm(options)
    if options.command == "leak-ledger":
        return _leak_ledger(options)
    if options.command in ("save-model", "holdout-prediction"):
        return run_prediction_command(options)
    if options.command in PORTFOLIO_COMMANDS:
        return run_portfolio_command(options)
    try:
        settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
        journal = ExperimentJournal(options.journal_dir)
        # 탐색 확률이 틀리면 검사를 돌리기 전에 알린다.
        rate = getattr(options, "explore_rate", 0.05)
        if not 0 <= rate <= 1:
            raise ValueError(f"--explore-rate must be in [0, 1], got {rate}")
        screenings = ScreeningJournal(
            options.screening_dir or options.journal_dir.parent / "screenings"
        )
        allocations = ExperimentJournal(
            getattr(options, "allocation_dir", None) or options.journal_dir.parent / "allocations"
        )
        if options.command == "allocations":
            count = allocations.count()
            _print(
                {
                    "allocation_count": count,
                    "attempts": [view_allocation(item, count) for item in allocations.attempts()],
                }
            )
            return 0
        if options.command == "diagnose-allocation":
            return _diagnose(options, settings, journal, allocations)
        if options.command in ("policy-test", "deploy-policy"):
            return _policy(options, settings, journal, allocations)
        if options.command == "homework":
            return _homework(options, settings, journal, screenings)
        if options.command == "targets":
            return _targets(options, settings, journal, allocations)
        if options.command == "compare-returns":
            return _compare_returns(options, settings, journal, allocations)
        if options.command == "shadow-targets":
            return _shadow_targets(options, settings, journal, allocations)
        if options.command == "ranking":
            _print(_ranking(journal, settings, screenings))
            return 0
        if options.command == "screenings":
            _print(_screenings(screenings, options.number, options.explore_rate))
            return 0
        if options.command == "choosing-values":
            return _choosing_values(options, settings, journal)
        if options.command == "gate1-common":
            return _gate1_common(options, settings, journal)
        if options.command == "remeasure":
            return _remeasure(options, settings, journal)
        if options.command == "compare-predictions":
            _print(_compare_predictions(journal, options.numbers, settings))
            return 0
        proposal = None
        choices = []
        request = None
        setting = None
        if options.command == "compare-strategies":
            choices = [read_choice(path) for path in options.choices]
        elif options.command == "allocate":
            setting = read_setting(options.setting)
        elif options.command == "screen":
            request = read_request(options.request)
            references = _screen_references(options)
        elif options.command not in ("combine", "allocate"):
            proposal = Proposal(
                experiment=read_experiment(options.experiment),
                reason=options.reason,
                proposed_by=options.proposed_by,
                parent=options.parent,
            )
    except (OSError, StorageError, ValueError) as error:
        return _fail(error)
    today = datetime.now(Market.KR.timezone).date()
    runner = ExperimentRunner(
        journal=journal,
        settings=settings,
        load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today),
        screenings=screenings,
        require_indexes=functools.partial(require_stored_indexes, options.data_dir, end=today),
        require_external=functools.partial(require_stored_external, options.data_dir),
        trading_days=functools.partial(stored_trading_days, options.data_dir, end=today),
        allocations=allocations,
        tool_columns_dir=getattr(options, "tool_columns_dir", None),
    )
    try:
        if options.command == "compare-calibration":
            return _compare_calibration(runner, proposal)
        if options.command == "screen":
            found = runner.screen(
                request, reason=options.reason, proposed_by=options.proposed_by, references=references
            )
            _print(_screening_json(found, screenings, options.explore_rate))
            return 0 if found.status is AttemptStatus.SUCCEEDED else 1
        if options.command == "allocate":
            attempt = runner.allocate(
                options.number,
                setting,
                reason=options.reason,
                proposed_by=options.proposed_by,
                stop_at=options.stop_at,
                before_training=_training_check(options),
            )
            count = allocations.count()
            _print(
                _to_json(attempt)
                | {"allocation_count": count, "deflated": view_allocation(attempt, count)}
            )
            if attempt.status is AttemptStatus.UNFINISHED:
                return _PAUSED
            return 0 if attempt.status is AttemptStatus.SUCCEEDED else 1
        if options.command == "compare-strategies":
            attempts = runner.compare_strategies(
                options.number, choices, reason=options.reason, proposed_by=options.proposed_by
            )
            _print({"attempts": [_to_json(attempt) for attempt in attempts]})
            succeeded = all(attempt.status is AttemptStatus.SUCCEEDED for attempt in attempts)
            return 0 if succeeded else 1
        if options.command == "combine":
            attempt = runner.combine(
                options.numbers, reason=options.reason, proposed_by=options.proposed_by
            )
        else:
            attempt = runner.run(proposal)
    except (DeviceError, MissingIndexError, StorageError, ValueError) as error:
        return _fail(error)
    _print(_to_json(attempt) | {"screening": _marks(attempt, screenings)})
    return 0 if attempt.status is AttemptStatus.SUCCEEDED else 1


def _compare_predictions(
    journal: ExperimentJournal, numbers: Sequence[int], settings: ResearchSettings
) -> dict[str, object]:
    members = load_members(journal, numbers, settings, quarter_at(datetime.now(UTC)))
    return summarize_agreement(
        compare_predictions(members.tables, members.returns),
        [attempt.number for attempt in members.attempts],
    )


def _compare_calibration(runner: ExperimentRunner, proposal: Proposal) -> int:
    try:
        # 크기를 맞출 수 없는 실험이면 아무것도 돌리기 전에 알린다.
        replace(proposal.experiment, calibration=EVIDENCE)
    except ValueError as error:
        return _fail(error)
    try:
        found = runner.compare_calibration(proposal)
    except DeviceError:
        raise
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    _print(
        {
            "t_value": found.t_value,
            "passes": found.passes,
            "plain_matches_record": found.plain_matches_record,
            "calibrated_matches_record": found.calibrated_matches_record,
            "plain": _to_json(found.plain),
            "calibrated": None if found.calibrated is None else _to_json(found.calibrated),
        }
    )
    return 1 if found.t_value is None else 0


def _training_check(options: argparse.Namespace) -> Callable[[], None]:
    return lambda: require_trade_gate(options.trade_gate_dir or os.environ.get(TRADE_GATE_DIR_VARIABLE))


def _trade_gate_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--trade-gate-dir",
        type=Path,
        help="the folder of trade_gate.json (the confirmation ledger); reinforcement learning is refused without a "
        f"pass of both layers up to gate 5 in it (default: {TRADE_GATE_DIR_VARIABLE})",
    )


def _aware_time(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError(f"the time needs an offset such as +09:00, got {text!r}")
    return value


def _tool_columns_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--tool-columns-dir",
        type=Path,
        help="the folder of the columns that agents' code computed (default: tool_columns beside the journal)",
    )


def _refuse_early(command: argparse.ArgumentParser) -> None:
    # 받기는 하되 main이 까닭과 함께 거부한다. 모르는 인자로 끝나면 까닭을 알 수 없다.
    command.add_argument("--early-start", type=date.fromisoformat, help="refused: the first layer may not use it")
    command.add_argument("--accept-survivors-only", action="store_true", help="refused with --early-start")


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.experiments")
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="replay an open model experiment from its environment specification")
    replay.add_argument("specification", type=Path)
    replay.add_argument("--output-dir", type=Path, required=True, help="a new output directory")
    replay.add_argument("--inputs-dir", type=Path, help="override the stored location of the verified input snapshots")
    replay.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    _trade_gate_argument(replay)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--journal-dir", type=Path, required=True)
    common.add_argument("--settings", type=Path, required=True)
    common.add_argument("--screening-dir", type=Path)
    attempt = argparse.ArgumentParser(add_help=False)
    attempt.add_argument("--data-dir", type=Path, required=True)
    attempt.add_argument("--reason", required=True)
    attempt.add_argument("--proposed-by", default="user")
    proposal = argparse.ArgumentParser(add_help=False, parents=[attempt])
    proposal.add_argument("experiment", type=Path)
    proposal.add_argument("--parent")
    numbers = argparse.ArgumentParser(add_help=False)
    numbers.add_argument("numbers", type=int, nargs="+", metavar="number")
    run = commands.add_parser("run", parents=[common, proposal], help="run one experiment file")
    _refuse_early(run)
    _tool_columns_argument(run)
    _tool_columns_argument(
        commands.add_parser(
            "compare-calibration",
            parents=[common, proposal],
            help="run one experiment file with and without calibration",
        )
    )
    commands.add_parser(
        "compare-predictions",
        parents=[common, numbers],
        help="show how alike the saved predictions of some attempts are",
    )
    commands.add_parser(
        "combine",
        parents=[common, attempt, numbers],
        help="evaluate the mean rank of some attempts' saved predictions as one attempt",
    )
    strategies = commands.add_parser(
        "compare-strategies",
        parents=[common, attempt],
        help="run the fixed policy and portfolio strategies on one attempt's saved predictions",
    )
    strategies.add_argument("number", type=int)
    strategies.add_argument("choices", type=Path, nargs="+", metavar="choice")
    screen = commands.add_parser(
        "screen",
        parents=[common, attempt],
        help="screen alphas before the comparison period and record it",
    )
    screen.add_argument("request", type=Path)
    screen.add_argument("--explore-rate", type=float, default=0.05)
    screen.add_argument(
        "--reference-request",
        type=Path,
        action="append",
        default=[],
        help="another screening file whose alphas are only compared with the candidates (repeatable)",
    )
    screen.add_argument(
        "--reference-experiment",
        type=Path,
        action="append",
        default=[],
        help="an experiment file whose per-stock features are only compared with the candidates (repeatable)",
    )
    _refuse_early(screen)
    _tool_columns_argument(screen)
    shown = commands.add_parser(
        "screenings", parents=[common], help="show the screenings and the number of candidates"
    )
    shown.add_argument("number", type=int, nargs="?")
    shown.add_argument("--explore-rate", type=float, default=0.05)
    homework = commands.add_parser(
        "homework", parents=[common], help="plan, run, summarize and review the weekly homework"
    )
    homework.add_argument("task", choices=["plan", "run", "summary", "review", "accept"])
    homework.add_argument("revision", type=int, nargs="?")
    homework.add_argument("--homework-dir", type=Path)
    homework.add_argument("--data-dir", type=Path)
    _tool_columns_argument(homework)
    homework.add_argument("--plan-file", type=Path)
    homework.add_argument("--week", help="a week like 2026-W52 or a booked round like 2026-W52-B1")
    allocation = argparse.ArgumentParser(add_help=False)
    allocation.add_argument("--allocation-dir", type=Path)
    allocate = commands.add_parser(
        "allocate",
        parents=[common, attempt, allocation],
        help="run an allocation rule over portfolios on one attempt's saved predictions",
    )
    allocate.add_argument("number", type=int)
    allocate.add_argument("setting", type=Path)
    _trade_gate_argument(allocate)
    allocate.add_argument(
        "--stop-at",
        type=_aware_time,
        help="stop a GRPO trial before a round or a test that would not end by this time (ISO 8601 with an "
        "offset); exit code 3, the same command continues it",
    )
    research = commands.add_parser(
        "research-allocate", parents=[common, attempt], help="train offline GRPO after both open gates pass",
    )
    research.add_argument("number", type=int)
    research.add_argument("setting", type=Path)
    research.add_argument("--research-dir", type=Path, required=True)
    research.add_argument("--baseline-allocation-dir", type=Path, required=True)
    research.add_argument("--baseline-allocation", type=int, required=True)
    research.add_argument("--candidate", required=True)
    research.add_argument("--stop-at", type=_aware_time)
    research_targets = commands.add_parser("research-paper-targets", help="write an isolated paper research preview")
    research_targets.add_argument("trial", type=int)
    research_targets.add_argument("--research-dir", type=Path, required=True)
    research_targets.add_argument("--settings", type=Path, required=True)
    research_targets.add_argument("--data-dir", type=Path, required=True)
    research_targets.add_argument("--date", type=date.fromisoformat, required=True)
    research_targets.add_argument("--roll-start", type=date.fromisoformat, required=True)
    research_targets.add_argument("--market-holidays", type=Path, required=True)
    commands.add_parser(
        "allocations",
        parents=[common, allocation],
        help="show the allocation attempts with means deflated by their count",
    )
    commands.add_parser("ranking", parents=[common], help="rank this quarter's experiments")
    diagnose = commands.add_parser(
        "diagnose-allocation",
        parents=[common, allocation],
        help="compare GRPO baselines with a frozen policy of one allocation attempt (not counted)",
    )
    diagnose.add_argument("number", type=int)
    diagnose.add_argument("--data-dir", type=Path, required=True)
    diagnose.add_argument("--diagnosis-dir", type=Path)
    diagnose.add_argument("--episodes", type=int, default=8)
    diagnose.add_argument("--horizons", default=",".join(map(str, DEFAULT_HORIZONS)))
    diagnose.add_argument("--discount", type=float, default=1.0)
    diagnose.add_argument("--premium-per-day", type=float, default=DEFAULT_PREMIUM_PER_DAY)
    diagnose.add_argument("--cash-range", help="low:high in won, drawn log-uniformly per episode")
    diagnose.add_argument("--episode-days", type=int, default=120)
    diagnose.add_argument("--seed", type=int, default=0)
    diagnose.add_argument("--workers", type=int, default=1)
    diagnose.add_argument("--rebalance-days", type=int, help="decision period (default: the setting's)")
    for name, help_text in (
        ("policy-test", "test one GRPO allocation attempt's policy in 2020 and in the holdout, apart"),
        ("deploy-policy", "learn the policy to trade from 2020 to the last day with the tested setting"),
    ):
        tested = commands.add_parser(name, parents=[common, allocation], help=help_text)
        tested.add_argument("number", type=int)
        tested.add_argument("--data-dir", type=Path, required=True)
        tested.add_argument("--holdout-dir", type=Path, required=True)
        _trade_gate_argument(tested)
        tested.add_argument("--policy-dir", type=Path)
        tested.add_argument("--seed-count", type=int, default=DEFAULT_SEED_COUNT)
        tested.add_argument("--early-start", type=date.fromisoformat)
        tested.add_argument("--accept-survivors-only", action="store_true")
        tested.add_argument("--models-dir", type=Path)
        if name == "deploy-policy":
            tested.add_argument("--rounds", type=int, required=True)
            tested.add_argument("--output-dir", type=Path, help="write here (default: deploy/ in the test's folder)")
            tested.add_argument("--data-end", type=date.fromisoformat, help="the last trading day to learn from")
            tested.add_argument("--trial-count", type=int, help="the number of attempts the policy is told")
            tested.add_argument(
                "--stop-at",
                type=_aware_time,
                help="stop before a step that would not end by this time and exit 3; the same command continues "
                "(needs --data-end and --trial-count)",
            )
            tested.add_argument("--parallel-seeds", type=int, default=1, help="learn up to this many seeds at once")
        else:
            tested.add_argument(
                "--early-only", action="store_true", help="run only the early test (the holdout is not used)"
            )
    chosen = commands.add_parser(
        "choosing-values",
        parents=[common, numbers],
        help="recompute the first gate and the excess return correlations of some attempts (not counted)",
    )
    chosen.add_argument("--data-dir", type=Path, required=True)
    chosen.add_argument("--reference", type=int, default=DEFAULT_REFERENCE, help="the attempt everyone is compared with")
    common_values = commands.add_parser(
        "gate1-common",
        parents=[common, numbers],
        help="write the common gate values (last 504 days) and feature correlations of finished attempts (not counted)",
    )
    common_values.add_argument("--data-dir", type=Path, required=True)
    _tool_columns_argument(common_values)
    again = commands.add_parser(
        "remeasure",
        parents=[common],
        help="measure one more thing about a finished attempt and add it to the attempt (not counted)",
    )
    again.add_argument("what", choices=REMEASURES)
    again.add_argument("number", type=int)
    again.add_argument("--data-dir", type=Path, required=True)
    again.add_argument("--seeds", type=int, default=MORE_SEEDS, help="how many new fill seeds fill_seeds runs")
    confirm = commands.add_parser(
        "confirm", help="confirm one saved model on 2016-2020 once and record it (gates 2 and 3, counted)"
    )
    confirm.add_argument("model", type=Path)
    confirm.add_argument("--settings", type=Path, required=True)
    confirm.add_argument("--data-dir", type=Path, required=True)
    confirm.add_argument("--confirmation-dir", type=Path, required=True)
    confirm.add_argument("--new-ledger", action="store_true", help="create the confirmation folder if it is missing")
    # 확인은 한 번뿐이라, 이때 시도 33과 견주지 않으면 자격을 얻을 길이 없다.
    confirm.add_argument(
        "--incumbent", type=Path, required=True, help="the saved model of attempt 33, run with the same policy"
    )
    confirm.add_argument("--journal-dir", type=Path, required=True, help="the attempt journal that has attempt 33")
    confirm.add_argument("--alpha-samples", type=Path, help="JSON: statistic column name -> [first, last] sample day")
    confirm.add_argument(
        "--portfolio-confirmation-dir",
        type=Path,
        help="the layer 2 confirmation folder: refresh the reinforcement learning mark afterwards (with --holdout-dir)",
    )
    confirm.add_argument(
        "--holdout-dir", type=Path, help="the holdout ledger of all layers (with --portfolio-confirmation-dir)"
    )
    add_window_arguments(confirm)
    leaks = commands.add_parser(
        "leak-ledger", help="count how often confirmations may have leaked, beside the layer 1 ledger"
    )
    leaks.add_argument("--layer1-dir", type=Path, required=True, help="the layer 1 confirmation folder")
    leaks.add_argument("--layer2-dir", type=Path, help="the layer 2 confirmation folder")
    leaks.add_argument("--holdout-dir", type=Path, help="the holdout ledger of all layers")
    leaks.add_argument("--journal-dir", type=Path)
    leaks.add_argument("--allocation-dir", type=Path, help="default: allocations beside the journal, if there is one")
    leaks.add_argument("--agents-dir", type=Path, help="the agent folder (what the model agent was shown)")
    add_prediction_commands(commands)
    add_portfolio_commands(commands)
    catalog = commands.add_parser("catalog", help="read the attempts for the model management screen (read only)")
    catalog.add_argument("view", choices=("list", "show", "current", "candidates"))
    catalog.add_argument("number", type=int, nargs="?")
    catalog.add_argument("--journal-dir", type=Path, required=True)
    catalog.add_argument("--allocations", action="store_true", help="read the allocation attempts")
    catalog.add_argument("--allocation-dir", type=Path)
    catalog.add_argument("--targets-dir", type=Path)
    catalog.add_argument("--holdout-dir", type=Path)
    catalog.add_argument("--settings", type=Path, help="candidates: the research settings file")
    catalog.add_argument("--confirmation-dir", type=Path, help="candidates: the layer 1 confirmation folder")
    catalog.add_argument("--portfolio-confirmation-dir", type=Path, help="candidates: the layer 2 confirmation folder")
    catalog.add_argument("--policy-dir", type=Path, help="candidates: the two-period test folder")
    summarized = commands.add_parser(
        "summarize-diagnosis", help="recompute the summary of one diagnosis folder from its episode files"
    )
    summarized.add_argument("folder", type=Path)
    summarized.add_argument("--premium-per-day", type=float)
    targets = commands.add_parser(
        "targets", parents=[common, allocation], help="make the target weights to trade on one day"
    )
    targets.add_argument("--date", type=date.fromisoformat, required=True)
    targets.add_argument("--data-dir", type=Path, required=True)
    targets.add_argument(
        "--attempt", type=_layer1, action=_Layer1Action,
        help="the attempt of the first layer (default: the top of the ranking), or none to hold only cash",
    )  # fmt: skip
    targets.add_argument("--close", type=date.fromisoformat)
    targets.add_argument("--targets-dir", type=Path)
    targets.add_argument("--paper-holdings-file", type=Path, help="a saved paper stock list for supplemental forecasts")
    targets.add_argument("--apply-paper-holdings", action="store_true", help="apply supplemental forecasts to a paper account's targets")
    targets.add_argument("--allocation", type=int)
    targets.add_argument(
        "--policy-pointer", type=Path,
        help="the live folder whose current.json fixes the first layer and the retrained policy (default: not used)",
    )  # fmt: skip
    targets.add_argument(
        "--live", type=Path,
        help="make the targets of the live account from the pointer in this folder (nothing else may choose them)",
    )  # fmt: skip
    targets.add_argument(
        "--account", choices=ACCOUNTS,
        help=f"the account that the targets are for (default: ${ACCOUNT_VARIABLE}, or not written)",
    )  # fmt: skip
    targets.add_argument("--roll-start", type=date.fromisoformat)
    targets.add_argument("--retrain-days", type=int, default=DEFAULT_RETRAIN_DAYS)
    targets.add_argument("--models-dir", type=Path)
    targets.add_argument(
        "--market-holidays", type=Path, help=f"the market holidays file (default: ${MARKET_HOLIDAYS_VARIABLE})"
    )
    targets.add_argument(
        "--full-history", action="store_true",
        help="train the accepted --attempt on every day since 2016 (needs --confirmation-dir and --holdout-dir)",
    )  # fmt: skip
    targets.add_argument("--confirmation-dir", type=Path, help="the layer 1 confirmation folder (with --full-history)")
    targets.add_argument("--holdout-dir", type=Path, help="the holdout ledger (with --full-history)")
    shadow = commands.add_parser(
        "shadow-targets", parents=[common, allocation],
        help="roll the model in use and retrained ones on the same day without orders; records weights only",
    )  # fmt: skip
    shadow.add_argument("--date", type=date.fromisoformat, required=True)
    shadow.add_argument("--policy-pointer", type=Path, required=True, help="the live folder of the model in use")
    shadow.add_argument(
        "--policy", nargs=2, action="append", default=[], metavar=("FOLDER", "FINGERPRINT"),
        help="another policy to roll (repeat for more)",
    )  # fmt: skip
    shadow.add_argument("--shadow-dir", type=Path, required=True, help="where <YYYY-MM>/<day>.json is written")
    shadow.add_argument("--models-dir", type=Path, required=True, help="first layer models, apart from the morning's")
    shadow.add_argument("--data-dir", type=Path, required=True)
    shadow.add_argument("--targets-dir", type=Path, help="the targets folder of the morning (never read or written)")
    shadow.add_argument("--retrain-days", type=int, default=DEFAULT_RETRAIN_DAYS)
    shadow.add_argument("--trial-count", type=int)
    shadow.add_argument(
        "--market-holidays", type=Path, help=f"the market holidays file (default: ${MARKET_HOLIDAYS_VARIABLE})"
    )
    shadow.add_argument("--full-history", action="store_true", help="the first layer learns from every day since 2016")
    shadow.add_argument("--confirmation-dir", type=Path, help="the layer 1 confirmation folder (full history)")
    shadow.add_argument("--holdout-dir", type=Path, help="the holdout ledger (full history)")
    returns = commands.add_parser(
        "compare-returns", parents=[common, allocation],
        help="compare the net returns of two bundles on the same days of one month (for people, never for the agents)",
    )  # fmt: skip
    for name in ("first", "second"):
        returns.add_argument(f"--{name}", type=Path, required=True, help="a daily targets file of the bundle")
        returns.add_argument(f"--{name}-policy", type=Path, help="the folder of the retrained policy (deploy.json) to use")
    returns.add_argument("--month", type=_month, required=True, help="YYYY-MM")
    returns.add_argument("--used-from", type=date.fromisoformat, help="the first day to compare in the month")
    returns.add_argument("--answers-dir", type=Path, required=True, help="the folder that keeps the answers")
    returns.add_argument("--data-dir", type=Path, required=True)
    returns.add_argument("--targets-dir", type=Path)
    returns.add_argument("--models-dir", type=Path, help="the models folder of the daily targets (never written)")
    returns.add_argument("--trial-count", type=int)
    returns.add_argument("--roll-start", type=date.fromisoformat)
    returns.add_argument("--retrain-days", type=int, default=DEFAULT_RETRAIN_DAYS)
    returns.add_argument(
        "--market-holidays", type=Path, help=f"the market holidays file (default: ${MARKET_HOLIDAYS_VARIABLE})"
    )
    returns.add_argument("--confirmation-dir", type=Path, help="the layer 1 confirmation folder (full history)")
    returns.add_argument("--holdout-dir", type=Path, help="the holdout ledger (full history)")
    return parser.parse_args(arguments)


# 목표를 내지 않은 까닭마다의 종료 코드. 시세가 갱신되지 않았으면 3, 쓸 시도가 없으면 4다.
_STALE_EXIT = 3
_EARLY_REFUSAL = (
    "the days before 2020-01-02 are the confirmation period of the first layer "
    "(Experiments.md 9.2); run and screen may not use --early-start"
)
_NO_TARGETS_EXIT = 4


# 목표 명령이 읽는 환경 변수. 명령줄 인자가 있으면 인자가 먼저다.
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
ALLOCATION_TRIAL_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
ROLL_START_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_START"
# 목표 서비스가 1층의 번호를 받는 변수. 목표 명령은 실전의 길에서 이것이 없는지만 본다.
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
FIRST_LAYER_VARIABLE = "ROBOFRAMEWORK_TARGETS_ATTEMPT"
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
MODELS_DIR_VARIABLE = "ROBOFRAMEWORK_TARGETS_MODELS_DIR"
# @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
ACCOUNT_VARIABLE = "ROBOFRAMEWORK_ACCOUNT"
# @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
LIVE_LEDGER_VARIABLE = "ROBOFRAMEWORK_LIVE_LEDGER_DIR"


def _diagnose(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    """기준값 진단을 돌리고(이어 가며) 요약을 출력한다. 정책을 쓸 수 없으면 4다."""
    try:
        low = high = None
        if options.cash_range is not None:
            parts = options.cash_range.split(":")
            if len(parts) != 2:
                raise ValueError(f"--cash-range must be low:high, got {options.cash_range!r}")
            low, high = Decimal(parts[0]), Decimal(parts[1])
        request = DiagnosisRequest(
            trial=options.number,
            episodes=options.episodes,
            horizons=tuple(int(item) for item in options.horizons.split(",") if item.strip()),
            discount=options.discount,
            premium_per_day=options.premium_per_day,
            cash_low=low,
            cash_high=high,
            episode_days=options.episode_days,
            seed=options.seed,
            rebalance_days=options.rebalance_days,
        )
        today = datetime.now(Market.KR.timezone).date()
        summary = run_diagnosis(
            allocations=allocations,
            journal=journal,
            settings=settings,
            load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today),
            request=request,
            folder=options.diagnosis_dir or options.journal_dir.parent / "diagnoses",
            workers=options.workers,
        )
    except PolicyUnusable as unusable:
        print(f"error: {unusable}", file=sys.stderr)
        return _NO_TARGETS_EXIT
    except (ArithmeticError, ValueError) as error:
        return _fail(error)
    _print(summary)
    return 0


def _policy(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    """두 구간 시험을 하거나 운용할 정책을 만들고 그 기록을 출력한다."""
    today = datetime.now(Market.KR.timezone).date()
    plan = DeployPlan()
    if options.command == "deploy-policy":
        plan = DeployPlan(
            output_dir=options.output_dir, data_end=options.data_end, trial_count=options.trial_count,
            stop_at=options.stop_at, parallel_seeds=options.parallel_seeds,
        )  # fmt: skip
    load_options: dict[str, object] = {}
    early_reason = "no --early-start was given"
    early_data = None
    if options.early_start is not None:
        accept = options.accept_survivors_only
        try:
            early_data = check_early_days(
                options.data_dir, options.early_start, accept_survivors_only=accept
            ).to_document()
        except (EarlyDataError, ValueError, StorageError) as error:
            # 앞쪽 자료를 쓸 수 없으면 시험이 학습과 장부 앞에서 이 까닭으로 멈춘다.
            early_reason = str(error)
        else:
            early_reason = None
            load_options = {"start": options.early_start, "early_days": True, "accept_survivors_only": accept}
    try:
        found = run_policy_command(
            allocations=allocations,
            journal=journal,
            settings=settings,
            load_data=functools.partial(
                StoredDailyMarketData, options.data_dir, end=min(today, plan.data_end or today), **load_options
            ),
            trial=options.number,
            seed_count=options.seed_count,
            holdout_dir=options.holdout_dir,
            folder=options.policy_dir or options.journal_dir.parent / "policy_tests",
            early_reason=early_reason,
            early_data=early_data,
            early_only=getattr(options, "early_only", False),
            models_dir=options.models_dir,
            deploy=options.command == "deploy-policy",
            rounds=getattr(options, "rounds", None),
            plan=plan,
            before_training=_training_check(options),
        )
    except (HoldoutAlreadyUsedError, HoldoutLimitError, StorageError, *REFUSALS) as error:
        return _no_memory(error) if is_out_of_memory(error) else _fail(error)
    except (MemoryError, OSError, StepFailed) as error:
        if options.command != "deploy-policy" and not isinstance(error, StepFailed):
            raise
        # 거절(2)이 아니다. 다시 부르면 마친 걸음부터 잇는다.
        print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    _print(found)
    return _PAUSED if "paused" in found else 0


def _choosing_values(options: argparse.Namespace, settings: ResearchSettings, journal: ExperimentJournal) -> int:
    today = datetime.now(Market.KR.timezone).date()
    try:
        data = StoredDailyMarketData(options.data_dir, end=today)
        open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end
        report = choosing_report(
            journal, options.numbers, data, settings, open_end=open_end, reference=options.reference
        )
    except (OSError, StorageError, ValueError) as error:
        return _fail(error)
    _print(report)
    return 0


def _open_data(options: argparse.Namespace, settings: ResearchSettings) -> tuple[StoredDailyMarketData, date]:
    today = datetime.now(Market.KR.timezone).date()
    data = StoredDailyMarketData(options.data_dir, end=today)
    return data, split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end


def _gate1_common(options: argparse.Namespace, settings: ResearchSettings, journal: ExperimentJournal) -> int:
    try:
        features = journal_features(journal)
        # 파일이 없거나 다르면 시세를 읽기 앞에 멈춘다.
        columns = read_tool_columns(options.tool_columns_dir or journal.directory.parent / TOOL_COLUMNS_FOLDER, features)
        data, open_end = _open_data(options, settings)
        written, missing, errors = [], [], []
        for number in options.numbers:
            try:
                found = fill_gate1(journal, number, data, settings, open_end=open_end)
            except (StorageError, ValueError) as error:
                errors.append({"number": number, "error": str(error)})
                continue
            (missing if found is None else written).append(number)
        document = feature_correlations(
            data=PastMarketData(data, open_end),
            features=features,
            known=read_feature_correlations(journal.directory),
            tool_columns=columns,
        )
        if document is not None:
            write_feature_correlations(journal.directory, document)
    except (OSError, StorageError, ValueError) as error:
        return _fail(error)
    pairs = 0 if document is None else len(document["pairs"])  # type: ignore[arg-type]
    _print({"available": written, "not_measurable": missing, "errors": errors, "correlation_pairs_written": pairs})
    return 1 if errors else 0


def _remeasure(options: argparse.Namespace, settings: ResearchSettings, journal: ExperimentJournal) -> int:
    try:
        data, open_end = _open_data(options, settings)
        found = remeasure(
            journal, options.number, options.what, data, settings, open_end=open_end, seed_count=options.seeds
        )
    except (OSError, StorageError, ValueError) as error:
        return _fail(error)
    _print(found)
    return 0


def _leak_ledger(options: argparse.Namespace) -> int:
    allocations = options.allocation_dir
    if allocations is None and options.journal_dir is not None and options.layer2_dir is not None:
        beside = options.journal_dir.parent / "allocations"
        allocations = beside if beside.is_dir() else None
    try:
        summary, added = update_leaks(
            options.layer1_dir,
            options.layer2_dir,
            holdout=options.holdout_dir,
            journal=options.journal_dir,
            allocations=allocations,
            agents=options.agents_dir,
        )
    except (OSError, StorageError, ValueError) as error:
        return _fail(error)
    if options.holdout_dir is None:
        print(
            "warning: without --holdout-dir, after_review may be too low: what a person made after a holdout test but "
            "before the first confirmation is not counted",
            file=sys.stderr,
        )
    _print({**summary, "added": added})
    return 0


def _confirm(options: argparse.Namespace) -> int:
    if (options.portfolio_confirmation_dir is None) != (options.holdout_dir is None):
        return _fail(ValueError("--portfolio-confirmation-dir and --holdout-dir must be given together"))
    ledgers = (options.confirmation_dir, options.portfolio_confirmation_dir, options.holdout_dir)
    return run_with_mark(lambda: _confirm_model(options), None if options.holdout_dir is None else ledgers)


def _confirm_model(options: argparse.Namespace) -> int:
    today = datetime.now(Market.KR.timezone).date()
    # 이미 확인한 후보면 설정과 자료가 틀려도 먼저 그렇다고 답한다.
    experiment = load_experiment_model(options.model).experiment
    refuse_tool_columns(experiment, "for the confirmation")
    try:
        require_not_confirmed(options.confirmation_dir, confirmation_candidate([experiment.id]))
    except ConfirmationAlreadyUsedError:
        report_leaks(options.confirmation_dir, options.portfolio_confirmation_dir)
        raise
    require_outside_window(options)
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    status = read_backfill_status(options.data_dir, Market.KR)
    require_merged(status, CONFIRMATION_FIRST_DAY)
    incumbent_id = read_incumbent_id(options.journal_dir)
    samples = None
    if options.alpha_samples is not None:
        content = json.loads(options.alpha_samples.read_text(encoding="utf-8"))
        if not isinstance(content, dict):
            raise ValueError("the alpha samples must be a JSON object")
        samples = {
            name: (date.fromisoformat(first), date.fromisoformat(last)) for name, (first, last) in content.items()
        }
    runner = ConfirmationRunner(
        data=StoredDailyMarketData(options.data_dir, end=today),
        settings=settings,
        directory=options.confirmation_dir,
        backfill_status=status,
        load_data=functools.partial(
            StoredDailyMarketData, options.data_dir, end=today, start=status.first_day, early_days=True
        ),
        alpha_samples=samples,
        incumbent_id=incumbent_id,
        create_ledger=options.new_ledger,
        finished_portfolio_confirmations=finished_confirmations(options.portfolio_confirmation_dir),
    )
    try:
        verdict = runner.confirm(options.model, incumbent=options.incumbent)
    except ConfirmationRunError:
        # 실패한 확인도 장부에 적혔다.
        report_leaks(options.confirmation_dir, options.portfolio_confirmation_dir)
        raise
    report_leaks(options.confirmation_dir, options.portfolio_confirmation_dir)
    document = verdict.to_document()
    if options.portfolio_confirmation_dir is not None:
        document["trade_gate"] = refresh_mark(
            options.confirmation_dir, options.portfolio_confirmation_dir, options.holdout_dir
        )
    _print(document)
    return 0 if verdict.outcome == "passed" else 1


def _catalog(options: argparse.Namespace) -> int:
    """모델 관리 화면이 읽을 자료를 출력한다. 읽기만 하고, 깨진 기록이 있어도 나머지를 낸다."""
    try:
        if options.view == "candidates":
            _print(show_candidates(_candidate_sources(options), now=datetime.now(UTC)))
            return 0
        if any((options.settings, options.confirmation_dir, options.portfolio_confirmation_dir, options.policy_dir)):
            raise ValueError(
                "--settings, --confirmation-dir, --portfolio-confirmation-dir and --policy-dir are only used by catalog candidates"
            )
        sources = CatalogSources(
            journal=options.journal_dir,
            allocations=options.allocation_dir or options.journal_dir.parent / "allocations",
            targets=options.targets_dir or options.journal_dir.parent / "targets",
            holdout=options.holdout_dir,
            allocation_trial=_environment(ALLOCATION_TRIAL_VARIABLE, int),
        )
        kind = "allocation" if options.allocations else "prediction"
        if options.view == "current":
            _print(current_models(sources))
            return 0
        if options.view == "list":
            _print(list_attempts(sources, kind=kind))
            return 0
        if options.number is None:
            raise ValueError("catalog show needs an attempt number")
        found = show_attempt(sources, options.number, kind=kind)
    except (OSError, ValueError) as error:
        return _fail(error)
    _print(found)
    return 2 if found.get("status") == "broken" else 0


def _candidate_sources(options: argparse.Namespace) -> CandidateSources:
    if options.number is not None or options.allocations:
        raise ValueError("catalog candidates takes no attempt number and no --allocations")
    root = options.journal_dir.parent
    return CandidateSources(
        journal=options.journal_dir,
        allocations=options.allocation_dir or root / "allocations",
        targets=options.targets_dir or root / "targets",
        policy_tests=options.policy_dir or root / "policy_tests",
        settings=options.settings,
        prediction_confirmations=options.confirmation_dir,
        portfolio_confirmations=options.portfolio_confirmation_dir,
        locked_tests=options.holdout_dir,
        allocation_trial=_environment(ALLOCATION_TRIAL_VARIABLE, int),
        live_ledger=_environment(LIVE_LEDGER_VARIABLE, Path),
    )


def _summarize_diagnosis(options: argparse.Namespace) -> int:
    """진단 폴더의 에피소드 파일로 요약만 다시 계산해 출력한다."""
    try:
        summary = summarize_folder(options.folder, premium_per_day=options.premium_per_day)
    except (OSError, KeyError, ValueError) as error:
        return _fail(error)
    _print(summary)
    return 0


def _layer1(text: str) -> int | str:
    """targets의 --attempt: 시도 번호나 none."""
    return text if text == NO_LAYER1 else int(text)


class _Layer1Action(argparse.Action):
    """번호와 none을 함께 준 것을 거절한다. 뒤의 것이 조용히 이기면 현금인지 아닌지 모르고 주문한다."""

    def __call__(self, parser: Any, namespace: argparse.Namespace, values: Any, option_string: str | None = None) -> None:
        before = getattr(namespace, self.dest)
        if before is not None and before != values and NO_LAYER1 in (before, values):
            parser.error(f"{option_string} takes a number or {NO_LAYER1}, not both")
        setattr(namespace, self.dest, values)


def _targets(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    book = TargetsBook(options.targets_dir or options.journal_dir.parent / "targets")
    account = os.environ.get(ACCOUNT_VARIABLE, "").strip() or None
    if options.account is not None:
        if account not in (None, options.account):
            return _fail(ValueError(f"--account {options.account} differs from {ACCOUNT_VARIABLE}={account}"))
        account = options.account
    if options.live is not None:
        try:
            _require_live_alone(options, account)
        except ValueError as error:
            return _fail(error)
        account = "live"
    try:
        allocation = options.allocation
        cash_only = options.attempt == NO_LAYER1
        roll_start = options.roll_start
        if options.live is not None:
            pass
        elif options.policy_pointer is not None:
            for name in (ALLOCATION_TRIAL_VARIABLE, ROLL_START_VARIABLE):
                if os.environ.get(name):
                    raise ValueError(f"--policy-pointer cannot be used with {name}; unset one of them")
        elif cash_only:
            # 늘 켜 두는 설정이라, 거절하면 1층만 바꾼 날에 보유를 팔지 못한다. 틀린 값도 막지 않게 풀지 않는다.
            unused = os.environ.get(ALLOCATION_TRIAL_VARIABLE)
            if allocation is None and unused:
                print(
                    f"warning: --attempt {NO_LAYER1} holds only cash; {ALLOCATION_TRIAL_VARIABLE}={unused} is not used",
                    file=sys.stderr,
                )
        else:
            if allocation is None:
                allocation = _environment(ALLOCATION_TRIAL_VARIABLE, int)
            roll_start = roll_start or _environment(ROLL_START_VARIABLE, date.fromisoformat)
        models_dir = options.models_dir or _environment(MODELS_DIR_VARIABLE, Path)
        if options.retrain_days < 1:
            raise ValueError(f"--retrain-days must be a positive integer, got {options.retrain_days}")
        calendar = None if options.close is not None else _market_holidays(options.market_holidays)
        document = make_daily_targets(
            journal=journal,
            settings=settings,
            book=book,
            day=options.date,
            load_data=functools.partial(_stored_quotes, options.data_dir),
            index_days=functools.partial(_kospi_days, options.data_dir),
            number=None if cash_only else options.attempt,
            cash_only=cash_only,
            close=options.close,
            allocations=allocations,
            allocation=allocation,
            roll_start=roll_start,
            retrain_days=options.retrain_days,
            models_dir=models_dir,
            calendar=calendar,
            full_history=_full_history(options),
            policy_pointer=options.policy_pointer,
            account=account,
            live_pointer=options.live,
            live_ledger=_environment(LIVE_LEDGER_VARIABLE, Path),
            paper_holdings_file=options.paper_holdings_file,
            apply_paper_holdings=options.apply_paper_holdings,
        )
    except TargetsRefused as refused:
        print(f"error: {refused}", file=sys.stderr)
        named = {} if account is None else {"account": account}
        _print({"targets": None, "reason": refused.reason.value, "message": str(refused), **named})
        return _STALE_EXIT if refused.reason.is_stale else _NO_TARGETS_EXIT
    except ValueError as error:
        return _fail(error)
    explored = (document.get("allocation") or {}).get("exploration")  # type: ignore[attr-defined]
    if explored is not None and not explored.get("days_saved"):
        print(
            f"warning: the days of the candidate {explored['trial']} were not saved, the targets are made: "
            f"{explored.get('days_problem')}",
            file=sys.stderr,
        )
    problem = (document.get("full_history") or {}).get("problem")  # type: ignore[attr-defined]
    if problem is not None:
        print(f"warning: the two training lengths were not compared, the targets are made: {problem}", file=sys.stderr)
    if document.get("ledger") == "unknown":
        print("warning: the live ledger cannot be read, the targets are made with the length used before", file=sys.stderr)
    _print(document)
    return 0


def _require_live_alone(options: argparse.Namespace, account: str | None) -> None:
    """실전의 길이 가리키는 파일 말고 다른 것을 받지 않는지 본다. 아니면 ValueError."""
    if account not in (None, "live"):
        raise ValueError(f"--live makes the targets of the live account, not of {account}")
    for name in (FIRST_LAYER_VARIABLE, ALLOCATION_TRIAL_VARIABLE, ROLL_START_VARIABLE):
        if os.environ.get(name, "").strip():
            raise ValueError(f"--live cannot be used with {name}; unset it")
    for name in ("attempt", "allocation", "roll_start", "policy_pointer", "close"):
        if getattr(options, name) is not None:
            raise ValueError(f"--live cannot be used with --{name.replace('_', '-')}; the live pointer fixes it")
    if options.full_history:
        raise ValueError("--live cannot be used with --full-history; the live pointer says it")
    for name in ("targets_dir", "models_dir"):
        # 기본값은 모의의 폴더다.
        if getattr(options, name) is None:
            raise ValueError(f"--live needs --{name.replace('_', '-')}, apart from the paper account's")
    if not os.environ.get(LIVE_LEDGER_VARIABLE):
        raise ValueError(f"--live needs the folder of the live ledger in {LIVE_LEDGER_VARIABLE}")


def _month(text: str) -> date:
    return datetime.strptime(text, "%Y-%m").date()


def _compare_returns(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    """두 목표 파일의 묶음을 같은 달에 굴려 견준 답을 출력한다. 셈할 수 없으면 까닭을 내고 4다."""
    try:
        if (options.confirmation_dir is None) != (options.holdout_dir is None):
            raise ValueError("--confirmation-dir and --holdout-dir must be given together")
        if options.retrain_days < 1 or (options.trial_count is not None and options.trial_count < 1):
            raise ValueError("--retrain-days and --trial-count must be positive integers")
        ledgers = [] if options.holdout_dir is None else [options.confirmation_dir, options.holdout_dir]
        models_dir = options.models_dir or _environment(MODELS_DIR_VARIABLE, Path)
        sources = ReturnSources(
            journal=journal,
            allocations=allocations,
            settings=settings,
            load_data=functools.partial(_stored_quotes, options.data_dir),
            provisional_days=functools.partial(_provisional_days, options.data_dir),
            calendar=_market_holidays(options.market_holidays),
            answers=options.answers_dir,
            apart=[
                options.targets_dir or options.journal_dir.parent / "targets",
                *([] if models_dir is None else [models_dir]),
                *ledgers,
            ],
            roll_start=options.roll_start or _environment(ROLL_START_VARIABLE, date.fromisoformat) or DEFAULT_ROLL_START,
            retrain_days=options.retrain_days,
            full_history=None if not ledgers else FullHistory(
                load_data=functools.partial(_stored_history, options.data_dir),
                confirmation_directory=options.confirmation_dir,
                holdout_directory=options.holdout_dir,
            ),
        )  # fmt: skip
        first, second = (
            read_bundle(json.loads(path.read_text(encoding="utf-8"))) for path in (options.first, options.second)
        )
        found = compare_bundles(
            sources, first, second, options.month, used_from=options.used_from, first_policy=options.first_policy,
            second_policy=options.second_policy, trial_count=options.trial_count,
        )  # fmt: skip
    except (ComparisonRefused, TargetsRefused) as refused:
        print(f"error: {refused}", file=sys.stderr)
        _print({"comparison": None, "reason": refused.reason.value, "message": str(refused)})
        return _NO_TARGETS_EXIT
    except (OSError, RecursionError, ValueError) as error:
        return _fail(error)
    _print(found.to_document())
    return 0


def _no_memory(error: Exception) -> int:
    """메모리 부족은 거절(2)이 아니다. 다시 부르면 될 수 있다."""
    print(f"error: out of memory: {type(error).__name__}: {error}", file=sys.stderr)
    return 1


def _shadow_targets(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    """쓰는 모델과 준 모델들을 함께 굴린 그날의 기록을 출력한다."""
    models = _environment(MODELS_DIR_VARIABLE, Path)
    morning = options.targets_dir or options.journal_dir.parent / "targets"
    apart = [morning, models, options.confirmation_dir, options.holdout_dir]
    try:
        record = make_shadow_targets(
            journal=journal,
            allocations=allocations,
            settings=settings,
            day=options.date,
            policy_pointer=options.policy_pointer,
            policies=[(Path(folder), fingerprint) for folder, fingerprint in options.policy],
            shadow_dir=options.shadow_dir,
            models_dir=options.models_dir,
            load_data=functools.partial(_stored_quotes, options.data_dir),
            index_days=functools.partial(_kospi_days, options.data_dir),
            calendar=_market_holidays(options.market_holidays),
            apart=[folder for folder in apart if folder is not None],
            retrain_days=options.retrain_days,
            trial_count=options.trial_count,
            full_history=_full_history(options),
        )
    except TargetsRefused as refused:
        print(f"error: {refused}", file=sys.stderr)
        _print({"shadow": None, "reason": refused.reason.value, "message": str(refused)})
        return _STALE_EXIT if refused.reason.is_stale else _NO_TARGETS_EXIT
    except REFUSALS as error:
        return _no_memory(error) if is_out_of_memory(error) else _fail(error)
    except (MemoryError, OSError, StepFailed, StorageError) as error:
        print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    _print(record)
    return 0


def _provisional_days(data_dir: Path, start: date, end: date) -> list[date]:
    """두 날 사이에서 원주가가 아직 임시인 날. 새 프로세스로 넘길 수 있게 모듈의 함수로 둔다."""
    return list(RawDailyBarStore(data_dir).provisional_days(Market.KR, start, end))


def _full_history(options: argparse.Namespace) -> FullHistory | None:
    """모든 날로 다시 배우는 설정. 켜지 않았으면 None이고, 인자가 맞지 않으면 ValueError."""
    folders = (options.confirmation_dir, options.holdout_dir)
    if getattr(options, "live", None) is not None:
        # 켤지는 실전의 가리키는 파일이 정한다. 두 장부는 켰을 때만 쓴다.
        if folders == (None, None):
            return None
        if None in folders:
            raise ValueError("--confirmation-dir and --holdout-dir must be given together")
    elif not options.full_history:
        if any(folder is not None for folder in folders):
            raise ValueError("--confirmation-dir and --holdout-dir are only used with --full-history")
        return None
    elif None in folders or (options.policy_pointer is None and options.attempt is None):
        raise ValueError("--full-history needs --attempt (or --policy-pointer), --confirmation-dir and --holdout-dir")
    return FullHistory(
        load_data=functools.partial(_stored_history, options.data_dir),
        confirmation_directory=options.confirmation_dir,
        holdout_directory=options.holdout_dir,
    )


def _stored_history(data_dir: Path, close_day: date) -> StoredDailyMarketData:
    """2016년부터 결정하는 날까지의 저장된 시세. 폐지 종목까지 합친 자료가 아니면 ConfirmationDataError."""
    require_merged(read_backfill_status(data_dir, Market.KR), FULL_HISTORY_FIRST_DAY)
    return StoredDailyMarketData(data_dir, end=close_day, start=FULL_HISTORY_FIRST_DAY, early_days=True)


def _market_holidays(path: Path | None) -> MarketHolidays:
    """목표의 직전 거래일을 구할 휴장일 파일. 없거나 읽을 수 없으면 짐작하지 않고 거부한다."""
    path = path or _environment(MARKET_HOLIDAYS_VARIABLE, Path)
    if path is None:
        raise TargetsRefused(
            RefusalReason.UNKNOWN_CALENDAR,
            f"no market holidays file is given (--market-holidays or {MARKET_HOLIDAYS_VARIABLE})",
        )
    try:
        return read_market_holidays(path)
    except ValueError as error:
        raise TargetsRefused(RefusalReason.UNKNOWN_CALENDAR, str(error)) from None


def _stored_quotes(data_dir: Path, close_day: date) -> StoredDailyMarketData:
    """결정하는 날까지의 저장된 시세. 새 프로세스로 넘길 수 있게 모듈의 함수로 둔다."""
    return StoredDailyMarketData(data_dir, end=close_day)


def _kospi_days(data_dir: Path, day: date) -> list[date]:
    """주문할 날 앞 한 달의 KOSPI 종가가 있는 날. 거래일 달력으로 쓴다."""
    return list(IndexCloseStore(data_dir).read(Market.KR, "KOSPI", day - timedelta(days=31), day))


def _ranking(
    journal: ExperimentJournal, settings: ResearchSettings, screenings: ScreeningJournal
) -> dict[str, object]:
    quarter = quarter_at(datetime.now(UTC))
    ranking = journal.ranking(settings.id, quarter)
    return {
        "quarter": quarter,
        "screening_tested_count": screenings.tested_count(),
        "trial_count": ranking.trial_count,
        "chance_threshold": ranking.chance_threshold,
        "devices_differ": ranking.devices_differ,
        "attempts": [
            {
                "number": attempt.number,
                "experiment_id": attempt.experiment_id,
                "adjusted_sharpe": attempt.adjusted_sharpe,
                "is_calibrated": attempt.is_calibrated,
                "members": attempt.members,
                "beats_chance": attempt.adjusted_sharpe > ranking.chance_threshold,
                "training_devices": attempt.training_devices,
                "inference_devices": attempt.inference_devices,
                "reason": attempt.reason,
                "rules_version": rules_version_of(attempt.experiment)
                if attempt.is_portfolio_trial
                else None,
                **{
                    name: value
                    for name, value in _marks(attempt, screenings).items()
                    if name in ("unscreened", "explored")
                },
            }
            for attempt in ranking.attempts
        ],
    }


def _homework(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
) -> int:
    """숙제의 일 하나. 틀린 입력은 ValueError로 올려 2로 끝난다."""
    book = HomeworkBook(options.homework_dir or options.journal_dir.parent / "homework")
    now = datetime.now(UTC)
    week = options.week or week_of(now)
    if options.task == "accept":
        if options.revision is None:
            raise ValueError("homework accept needs the plan revision to accept")
        _print(book.accept(options.revision).to_document())
        return 0
    if options.task == "review":
        found = review(book, catalog_left=_catalog_left(book, screenings))
        book.save_review(found["weeks"][-1], found)
        _print(found)
        return 0
    if options.task == "summary":
        summary = summarize_week(book, week, journal=journal, screenings=screenings)
        book.save_summary(week, summary)
        _print(summary)
        return 0
    if options.plan_file is not None and not book.revisions():
        book.save_plan(HomeworkPlan.from_json(options.plan_file.read_text(encoding="utf-8")))
    if week not in book.weeks():
        tasks = plan_week(
            book.plan(),
            journal=journal,
            screenings=screenings,
            settings=settings,
            week=week,
            quarter=quarter_at(now),
        )
        book.begin_week(week, tasks)
    if options.task == "plan":
        _print(book.week(week).tasks)
        return 0
    if options.data_dir is None:
        raise ValueError("homework run needs --data-dir")
    today = datetime.now(Market.KR.timezone).date()
    runner = ExperimentRunner(
        journal=journal,
        settings=settings,
        load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today),
        screenings=screenings,
        require_indexes=functools.partial(require_stored_indexes, options.data_dir, end=today),
        require_external=functools.partial(require_stored_external, options.data_dir),
        trading_days=functools.partial(stored_trading_days, options.data_dir, end=today),
        tool_columns_dir=options.tool_columns_dir,
    )
    done = run_week(
        runner, book, week, journal=journal, screenings=screenings, clock=lambda: datetime.now(UTC)
    )
    _print(done.summary)
    return 0


def _screen_references(options: argparse.Namespace) -> tuple[PartChoice, ...]:
    """screen의 --reference-request와 --reference-experiment가 가리키는 알파. 준 차례대로다."""
    found: list[PartChoice] = []
    for path in options.reference_request:
        found.extend(read_request(path).alphas)
    for path in options.reference_experiment:
        found.extend(
            choice
            for choice in read_experiment(path).computed_features
            if isinstance(find_part(PartKind.FEATURE, choice.name), StockFeature)
        )
    return tuple(found)


def _catalog_left(book: HomeworkBook, screenings: ScreeningJournal) -> int | None:
    """공개 목록에서 아직 검사하지 않은 식의 수. 카탈로그를 읽지 못하면 None."""
    try:
        catalog = ModelProposers().alpha_catalog()
        plan = book.plan()
    except (ImportError, AttributeError, ValueError):
        return None
    target = plan.target.normalized(PartKind.TARGET)
    horizon = find_part(PartKind.TARGET, target.name).horizon_days(target.params)  # type: ignore[union-attr]
    screened = screenings.screened_keys()
    return sum(1 for item in catalog if feature_key(item.choice, horizon) not in screened)


def _marks(attempt: Attempt, screenings: ScreeningJournal) -> dict[str, object]:
    """실험 결과 곁에 보일 M과, 성공한 검사를 거치지 않은 통계량의 열 이름."""
    tested = screenings.tested_count()
    if attempt.members or attempt.is_portfolio_trial:
        return {"tested_count": tested, "unscreened": None, "explored": None}
    screened = screenings.screened_keys()
    explored = screenings.explored_keys()
    keys = experiment_keys(_experiment_of(attempt.experiment))
    return {
        "tested_count": tested,
        "unscreened": sorted(name for name, key in keys.items() if key not in screened),
        "explored": sorted(name for name, key in keys.items() if key in explored),
    }


def _screenings(
    screenings: ScreeningJournal, number: int | None, rate: float
) -> dict[str, object]:
    tested = screenings.tested_count()
    if number is not None:
        return _screening_json(screenings.read(number), screenings, rate)
    return {
        "tested_count": tested,
        "pool": list(screenings.pool()),
        "screenings": [
            {
                "number": item.number,
                "status": item.status.value,
                "quarter": item.quarter,
                "candidate_count": len(item.candidates),
                "reference_count": len(item.references),
                "uncomputed_references": _uncomputed(screenings, item.number),
                "reason": item.reason,
            }
            for item in screenings.attempts()
        ],
    }


def _screening_json(
    attempt: ScreeningAttempt, screenings: ScreeningJournal, rate: float
) -> dict[str, object]:
    """검사 기록과 지금의 M으로 본 기준, 그리고 rate로 탐색해 기록한 후보."""
    content = {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in asdict(attempt).items()
    }
    exploration = None
    if attempt.result is not None:
        exploration = screenings.explore(attempt.number, rate, datetime.now(UTC))
    tested = screenings.tested_count()
    content["tested_count"] = tested
    content["judged"] = None if attempt.result is None else judge(attempt.result, tested)
    content["exploration"] = exploration
    content["strong"] = None if exploration is None else exploration["strong"]
    content["pool"] = None if exploration is None else exploration["pool"]
    content["explored"] = None if exploration is None else exploration["explored"]
    content["uncomputed_references"] = (
        None if exploration is None else exploration.get("uncomputed_references", [])
    )
    return content


def _uncomputed(screenings: ScreeningJournal, number: int) -> list[str] | None:
    """판정한 검사에서 계산할 수 없던 비교용 알파의 이름. 판정하지 않았으면 None."""
    records = screenings.explorations(number)
    return None if not records else list(records[0].get("uncomputed_references", []))


def _to_json(attempt: Attempt) -> dict[str, object]:
    return {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in asdict(attempt).items()
    }


def _experiment_of(document: object) -> object:
    """시도 기록에 적힌 실험의 값을 실험으로 되돌린다."""
    return experiment_from_json(json.dumps(document))
