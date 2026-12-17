"""실험을 돌리고 순위를 보는 명령.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from roboframework.backtest import ResearchSettings, StoredDailyMarketData
from roboframework.market import Market
from roboframework.models import DeviceError, read_experiment
from roboframework.storage import StorageError

from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal, quarter_at
from .runner import ExperimentRunner


def main(arguments: Sequence[str] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    options = _parse(arguments)
    try:
        settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
        journal = ExperimentJournal(options.journal_dir)
        if options.command == "ranking":
            _print(_ranking(journal, settings))
            return 0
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
    )
    try:
        attempt = runner.run(proposal)
    except (DeviceError, StorageError) as error:
        return _fail(error)
    _print(_to_json(attempt))
    return 0 if attempt.status is AttemptStatus.SUCCEEDED else 1


def _fail(error: Exception) -> int:
    print(f"error: {error}", file=sys.stderr)
    return 2


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.experiments")
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--journal-dir", type=Path, required=True)
    common.add_argument("--settings", type=Path, required=True)
    run = commands.add_parser("run", parents=[common], help="run one experiment file")
    run.add_argument("experiment", type=Path)
    run.add_argument("--data-dir", type=Path, required=True)
    run.add_argument("--reason", required=True)
    run.add_argument("--parent")
    run.add_argument("--proposed-by", default="user")
    commands.add_parser("ranking", parents=[common], help="rank this quarter's experiments")
    return parser.parse_args(arguments)


def _ranking(journal: ExperimentJournal, settings: ResearchSettings) -> dict[str, object]:
    quarter = quarter_at(datetime.now(UTC))
    ranking = journal.ranking(settings.id, quarter)
    return {
        "quarter": quarter,
        "trial_count": ranking.trial_count,
        "chance_threshold": ranking.chance_threshold,
        "devices_differ": ranking.devices_differ,
        "attempts": [
            {
                "number": attempt.number,
                "experiment_id": attempt.experiment_id,
                "adjusted_sharpe": attempt.adjusted_sharpe,
                "beats_chance": attempt.adjusted_sharpe > ranking.chance_threshold,
                "training_devices": attempt.training_devices,
                "inference_devices": attempt.inference_devices,
                "reason": attempt.reason,
            }
            for attempt in ranking.attempts
        ],
    }


def _to_json(attempt: Attempt) -> dict[str, object]:
    return {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in asdict(attempt).items()
    }


def _print(content: object) -> None:
    print(json.dumps(content, ensure_ascii=False, indent=2))
