"""1층의 잠근 시험(holdout-prediction)의 명령.

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
from datetime import datetime
from pathlib import Path
from typing import Any

from roboframework.backtest import HoldoutLedger, ResearchSettings, StoredDailyMarketData
from roboframework.market import Market
from roboframework.models import load_experiment_model

from .agent_window import add_window_arguments, require_outside_window
from .choosing import read_incumbent_id
from .cli_common import print_json
from .confirmation_run import confirmation_candidate
from .locked_run import require_not_tested
from .portfolio_cli import refresh_mark, run_with_mark
from .prediction_holdout import PredictionHoldoutRunner


def add_prediction_commands(commands: Any) -> None:
    """이 파일의 명령의 인자를 더한다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    locked = commands.add_parser(
        "holdout-prediction",
        help="test one confirmed prediction model on the holdout once and record it (layer 1, counted)",
    )
    locked.add_argument("model", type=Path, help="the saved model that was confirmed")
    locked.add_argument("--incumbent", type=Path, required=True, help="the saved model of attempt 33")
    locked.add_argument("--settings", type=Path, required=True)
    locked.add_argument("--data-dir", type=Path, required=True)
    locked.add_argument("--journal-dir", type=Path, required=True, help="the attempt journal that has attempt 33")
    locked.add_argument("--confirmation-dir", type=Path, required=True, help="the layer 1 confirmation folder")
    locked.add_argument(
        "--portfolio-confirmation-dir", type=Path, required=True, help="the layer 2 confirmation folder (read for the mark)"
    )
    locked.add_argument("--holdout-dir", type=Path, required=True, help="the holdout ledger of all layers")
    locked.add_argument("--new-ledger", action="store_true", help="use a holdout folder that has no record")
    add_window_arguments(locked)


def run_prediction_command(options: argparse.Namespace) -> int:
    """holdout-prediction을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    ledgers = (options.confirmation_dir, options.portfolio_confirmation_dir, options.holdout_dir)
    return run_with_mark(lambda: _holdout(options, ledgers), ledgers)


def _holdout(options: argparse.Namespace, ledgers: tuple[Path, Path, Path]) -> int:
    today = datetime.now(Market.KR.timezone).date()
    # 이미 시험한 후보면 설정과 자료가 틀려도, 계산 창이어도 먼저 그렇다고 답한다.
    candidate = confirmation_candidate([load_experiment_model(options.model).experiment.id])
    require_not_tested(HoldoutLedger(options.holdout_dir, limit=1), candidate)
    require_outside_window(options)
    verdict = PredictionHoldoutRunner(
        data=StoredDailyMarketData(options.data_dir, end=today),
        settings=ResearchSettings.from_json(options.settings.read_text(encoding="utf-8")),
        directory=options.holdout_dir,
        confirmation_directory=options.confirmation_dir,
        incumbent_id=read_incumbent_id(options.journal_dir),
        load_data=functools.partial(StoredDailyMarketData, options.data_dir, end=today),
        create_ledger=options.new_ledger,
    ).test(options.model, incumbent=options.incumbent)
    print_json(verdict.to_document() | {"trade_gate": refresh_mark(*ledgers)})
    return 0 if verdict.is_accepted else 1
