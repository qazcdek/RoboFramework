"""1층의 명령: 확인할 저장 모델 만들기(save-model)와 잠근 시험(holdout-prediction).

@doc: knowledge/semantic/design/Experiments.md#6-명령줄
"""

import argparse
import functools
from datetime import date, datetime
from pathlib import Path
from typing import Any

from roboframework.backtest import HoldoutLedger, ResearchSettings, StoredDailyMarketData, split_holdout, train_final_model
from roboframework.backtest.predictions import refuse_tool_columns
from roboframework.market import Market
from roboframework.models import load_experiment_model

from .agent_window import add_window_arguments, require_outside_window
from .choosing import read_incumbent_id
from .cli_common import print_json
from .confirmation_run import confirmation_candidate, folder_sha256, require_open_model
from .journal import ExperimentJournal
from .locked_run import require_not_tested
from .portfolio_cli import refresh_mark, run_with_mark
from .prediction_holdout import PredictionHoldoutRunner
from .targets import TargetsRefused, choose_attempt


def add_prediction_commands(commands: Any) -> None:
    """이 파일의 명령의 인자를 더한다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    saved = commands.add_parser(
        "save-model",
        help="train one attempt on the end of the open period and save the model that the confirmation commands take",
    )
    saved.add_argument("number", type=int, help="the attempt (attempt 33 or a candidate)")
    saved.add_argument("folder", type=Path, help="the new model folder; an existing folder is never changed")
    saved.add_argument("--settings", type=Path, required=True)
    saved.add_argument("--data-dir", type=Path, required=True)
    saved.add_argument("--journal-dir", type=Path, required=True)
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
    """save-model과 holdout-prediction을 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    if options.command == "save-model":
        # 장부를 보거나 고치지 않으므로 강화학습의 표시도 건드리지 않는다.
        return run_with_mark(lambda: _save_model(options), None)
    ledgers = (options.confirmation_dir, options.portfolio_confirmation_dir, options.holdout_dir)
    return run_with_mark(lambda: _holdout(options, ledgers), ledgers)


def _today() -> date:
    return datetime.now(Market.KR.timezone).date()


def _save_model(options: argparse.Namespace) -> int:
    """시도의 실험을 열린 구간의 마지막 training_days일로 배워 저장한다. 성적을 재지 않으므로 시도로 세지 않는다."""
    if options.folder.exists() or options.folder.is_symlink():
        raise ValueError(f"{options.folder} already exists; a saved model is never replaced")
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    today = _today()
    try:
        chosen = choose_attempt(ExperimentJournal(options.journal_dir), settings, today, options.number)
    except TargetsRefused as refused:
        raise ValueError(str(refused)) from None
    experiment = chosen.experiment
    if experiment.id != chosen.attempt.experiment_id:
        raise ValueError(
            f"attempt {options.number} was experiment {chosen.attempt.experiment_id}, but its parts changed and it is "
            f"{experiment.id} now; run it again"
        )
    settings.require_calibration_choice(experiment)
    data = StoredDailyMarketData(options.data_dir, end=today)
    train_final_model(
        data=data, as_of=today, experiment=experiment, settings=settings, folder=options.folder, version="1.0.0"
    )
    open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end
    first, last = require_open_model(load_experiment_model(options.folder), settings, open_end)
    print_json(
        {
            "number": options.number, "experiment_id": experiment.id,
            "candidate_id": confirmation_candidate([experiment.id]), "folder": str(options.folder),
            "model_sha256": folder_sha256(options.folder), "training_start": first.isoformat(),
            "training_end": last.isoformat(),
        }  # fmt: skip
    )
    return 0


def _holdout(options: argparse.Namespace, ledgers: tuple[Path, Path, Path]) -> int:
    today = _today()
    # 이미 시험한 후보면 설정과 자료가 틀려도, 계산 창이어도 먼저 그렇다고 답한다.
    experiment = load_experiment_model(options.model).experiment
    refuse_tool_columns(experiment, "for the locked test")
    candidate = confirmation_candidate([experiment.id])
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
