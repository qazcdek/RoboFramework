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

from roboframework.backtest import (
    DEFAULT_HORIZONS,
    DEFAULT_PREMIUM_PER_DAY,
    EarlyDataError,
    HoldoutAlreadyUsedError,
    HoldoutLimitError,
    MissingIndexError,
    ResearchSettings,
    StoredDailyMarketData,
    check_early_days,
    compare_predictions,
    require_stored_indexes,
)
from roboframework.features import PartKind, find_part
from roboframework.market import Market
from roboframework.models import DeviceError, experiment_from_json, read_experiment
from roboframework.models.calibration import EVIDENCE
from roboframework.storage import IndexCloseStore, StorageError

from .allocation import read_setting, view_allocation
from .allocation_diagnosis import DiagnosisRequest, run_diagnosis, summarize_folder
from .catalog import CatalogSources, current_models, list_attempts, show_attempt
from .combination import load_members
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
from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at
from .live_allocation import DEFAULT_RETRAIN_DAYS, DEFAULT_ROLL_START, PolicyUnusable
from .policy_test import DEFAULT_SEED_COUNT, run_policy_command
from .portfolio_choice import read_choice, rules_version_of
from .runner import ExperimentRunner
from .screening import (
    ScreeningAttempt,
    ScreeningJournal,
    experiment_keys,
    feature_key,
    judge,
    read_request,
)
from .summary import summarize_agreement
from .targets import RefusalReason, TargetsBook, TargetsRefused, make_daily_targets
from .trading_days import MARKET_HOLIDAYS_VARIABLE, MarketHolidays, read_market_holidays


def main(arguments: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    options = _parse(arguments)
    if options.command == "summarize-diagnosis":
        return _summarize_diagnosis(options)
    if options.command == "catalog":
        return _catalog(options)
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
        if options.command == "ranking":
            _print(_ranking(journal, settings, screenings))
            return 0
        if options.command == "screenings":
            _print(_screenings(screenings, options.number, options.explore_rate))
            return 0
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
    early_start = getattr(options, "early_start", None)
    load_options: dict[str, object] = {}
    early_data = None
    if early_start is not None:
        accept = options.accept_survivors_only
        try:
            # 시도로 세기 전에 채우기 표시를 본다.
            early_data = check_early_days(options.data_dir, early_start, accept_survivors_only=accept).to_document()
        except (EarlyDataError, ValueError, StorageError) as error:
            return _fail(error)
        load_options = {"start": early_start, "early_days": True, "accept_survivors_only": accept}
    runner = ExperimentRunner(
        journal=journal,
        settings=settings,
        early_data=early_data,
        load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today, **load_options),
        screenings=screenings,
        # 앞쪽 날을 켜면 지수도 그 첫날부터 본다.
        require_indexes=functools.partial(
            require_stored_indexes, options.data_dir, end=today, **({} if early_start is None else {"start": early_start})
        ),
        allocations=allocations,
    )
    try:
        if options.command == "compare-calibration":
            return _compare_calibration(runner, proposal)
        if options.command == "screen":
            found = runner.screen(request, reason=options.reason, proposed_by=options.proposed_by)
            _print(_screening_json(found, screenings, options.explore_rate))
            return 0 if found.status is AttemptStatus.SUCCEEDED else 1
        if options.command == "allocate":
            attempt = runner.allocate(
                options.number, setting, reason=options.reason, proposed_by=options.proposed_by
            )
            count = allocations.count()
            _print(
                _to_json(attempt)
                | {"allocation_count": count, "deflated": view_allocation(attempt, count)}
            )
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


def _fail(error: Exception) -> int:
    print(f"error: {error}", file=sys.stderr)
    return 2


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.experiments")
    commands = parser.add_subparsers(dest="command", required=True)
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
    run.add_argument(
        "--early-start", type=date.fromisoformat, help="open the market data from this day before 2020-01-02"
    )
    run.add_argument(
        "--accept-survivors-only",
        action="store_true",
        help="use the days before 2020 even if their stocks are only the survivors (marked in the result)",
    )
    commands.add_parser(
        "compare-calibration",
        parents=[common, proposal],
        help="run one experiment file with and without calibration",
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
        tested.add_argument("--policy-dir", type=Path)
        tested.add_argument("--seed-count", type=int, default=DEFAULT_SEED_COUNT)
        tested.add_argument("--early-start", type=date.fromisoformat)
        tested.add_argument("--accept-survivors-only", action="store_true")
        tested.add_argument("--models-dir", type=Path)
        if name == "deploy-policy":
            tested.add_argument("--rounds", type=int, required=True)
        else:
            tested.add_argument(
                "--early-only", action="store_true", help="run only the early test (the holdout is not used)"
            )
    catalog = commands.add_parser("catalog", help="read the attempts for the model management screen (read only)")
    catalog.add_argument("view", choices=("list", "show", "current"))
    catalog.add_argument("number", type=int, nargs="?")
    catalog.add_argument("--journal-dir", type=Path, required=True)
    catalog.add_argument("--allocations", action="store_true", help="read the allocation attempts")
    catalog.add_argument("--allocation-dir", type=Path)
    catalog.add_argument("--targets-dir", type=Path)
    catalog.add_argument("--holdout-dir", type=Path)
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
    targets.add_argument("--attempt", type=int)
    targets.add_argument("--close", type=date.fromisoformat)
    targets.add_argument("--targets-dir", type=Path)
    targets.add_argument("--allocation", type=int)
    targets.add_argument("--roll-start", type=date.fromisoformat)
    targets.add_argument("--retrain-days", type=int, default=DEFAULT_RETRAIN_DAYS)
    targets.add_argument("--models-dir", type=Path)
    targets.add_argument(
        "--market-holidays", type=Path, help=f"the market holidays file (default: ${MARKET_HOLIDAYS_VARIABLE})"
    )
    return parser.parse_args(arguments)


# 목표를 내지 않은 까닭마다의 종료 코드. 시세가 갱신되지 않았으면 3, 쓸 시도가 없으면 4다.
_STALE_EXIT = 3
_NO_TARGETS_EXIT = 4


# 목표 명령이 읽는 환경 변수. 명령줄 인자가 있으면 인자가 먼저다.
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
ALLOCATION_TRIAL_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_TRIAL"
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
ROLL_START_VARIABLE = "ROBOFRAMEWORK_ALLOCATION_START"
# @doc: knowledge/semantic/design/Experiments.md#6-명령줄
MODELS_DIR_VARIABLE = "ROBOFRAMEWORK_TARGETS_MODELS_DIR"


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
            load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today, **load_options),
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
        )
    except (HoldoutAlreadyUsedError, HoldoutLimitError, StorageError, ValueError) as error:
        return _fail(error)
    _print(found)
    return 0


def _catalog(options: argparse.Namespace) -> int:
    """모델 관리 화면이 읽을 자료를 출력한다. 읽기만 하고, 깨진 기록이 있어도 나머지를 낸다."""
    try:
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


def _summarize_diagnosis(options: argparse.Namespace) -> int:
    """진단 폴더의 에피소드 파일로 요약만 다시 계산해 출력한다."""
    try:
        summary = summarize_folder(options.folder, premium_per_day=options.premium_per_day)
    except (OSError, KeyError, ValueError) as error:
        return _fail(error)
    _print(summary)
    return 0


def _targets(
    options: argparse.Namespace,
    settings: ResearchSettings,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
) -> int:
    book = TargetsBook(options.targets_dir or options.journal_dir.parent / "targets")
    try:
        allocation = options.allocation
        if allocation is None:
            allocation = _environment(ALLOCATION_TRIAL_VARIABLE, int)
        roll_start = options.roll_start or _environment(ROLL_START_VARIABLE, date.fromisoformat)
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
            number=options.attempt,
            close=options.close,
            allocations=allocations,
            allocation=allocation,
            roll_start=roll_start or DEFAULT_ROLL_START,
            retrain_days=options.retrain_days,
            models_dir=models_dir,
            calendar=calendar,
        )
    except TargetsRefused as refused:
        print(f"error: {refused}", file=sys.stderr)
        _print({"targets": None, "reason": refused.reason.value, "message": str(refused)})
        return _STALE_EXIT if refused.reason.is_stale else _NO_TARGETS_EXIT
    except ValueError as error:
        return _fail(error)
    _print(document)
    return 0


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


def _environment[T](name: str, convert: Callable[[str], T]) -> T | None:
    """비었으면 None. 값이 틀리면 변수 이름을 담은 ValueError."""
    text = os.environ.get(name, "").strip()
    if not text:
        return None
    try:
        return convert(text)
    except ValueError as error:
        raise ValueError(f"{name}={text!r} is not valid: {error}") from None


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
    )
    done = run_week(
        runner, book, week, journal=journal, screenings=screenings, clock=lambda: datetime.now(UTC)
    )
    _print(done.summary)
    return 0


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


def _print(content: object) -> None:
    print(json.dumps(content, ensure_ascii=False, indent=2))


def _experiment_of(document: object) -> object:
    """시도 기록에 적힌 실험의 값을 실험으로 되돌린다."""
    return experiment_from_json(json.dumps(document))
