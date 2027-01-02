"""두 층의 열린 심사를 잰 뒤 격리된 연구용 GRPO를 돌린다.

@doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
"""

import hashlib
import json
import math
import os
from argparse import Namespace
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from statistics import fmean

from roboframework.backtest import PastMarketData, ResearchSettings, StoredDailyMarketData, split_holdout
from roboframework.backtest.comparison import BENCHMARK_CASH
from roboframework.backtest.gate_measure import excess_mean
from roboframework.backtest.metrics import excess_correlation
from roboframework.backtest.model_strategy import strategy_feature_choices
from roboframework.market import Market
from roboframework.models import AllocationPolicy, InverseVolatilityRule, experiment_to_json
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE
from roboframework.storage import StorageError
from roboframework.storage.files import write_atomically, write_lock

from .acceptance import CRITERIA, PORTFOLIO_CRITERIA, added_t, combined_t, money_t, seed_sharpes
from .allocation import (
    AllocationSetting,
    is_allocation_document,
    is_research_allocation_document,
    read_setting,
    view_allocation,
)
from .choosing import ChoosingValues, measure_choosing
from .cli_common import fail, print_json
from .environment import capture_environment
from .grpo import POLICY_FOLDER, TESTS_FOLDER, fold_folder
from .journal import Attempt, AttemptStatus, ExperimentJournal, quarter_at
from .live_allocation import DEFAULT_RETRAIN_DAYS, policy_fingerprint
from .portfolio_confirmation import PortfolioMeter, adjusted_returns, portfolio_candidate
from .replay_inputs import verify_inputs
from .runner import TOOL_COLUMNS_FOLDER, ExperimentRunner, _Source, _load_source
from .trading_days import read_market_holidays

_GATE1_FILE = "gate1.json"
_STORE = "experiment-inputs"
_ALLOCATIONS = "allocations"
_PAPER_TARGETS = "paper-targets"
_PAPER_FORMAT = "roboframework.paper-research-targets"
_OWN = {_GATE1_FILE, _STORE, _ALLOCATIONS, _PAPER_TARGETS, ".lock"}
_OPERATING_PATHS = (
    "ROBOFRAMEWORK_ALLOCATION_DIR", "ROBOFRAMEWORK_CONFIRMATION_DIR", "ROBOFRAMEWORK_HOLDOUT_DIR",
    "ROBOFRAMEWORK_JOURNAL_DIR", "ROBOFRAMEWORK_POLICY_POINTER", "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_TARGETS_DIR", "ROBOFRAMEWORK_TRADE_GATE_DIR", "ROBOFRAMEWORK_TRADING_DIR",
)


def run_research_allocation(options: Namespace) -> int:
    """두 층의 열린 관문을 다시 계산하고 그 증거를 연구 장부에 연결한다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    try:
        attempt, count = _run(options)
    except (ArithmeticError, OSError, RuntimeError, StorageError, ValueError) as error:
        return fail(error)
    print_json({
        "status": attempt.status.value, "number": attempt.number, "error": attempt.error,
        "research_only": True, "gate1_evidence": attempt.experiment["gate1_evidence"],
        "allocation_count": count, "deflated": view_allocation(attempt, count),
    })
    return {AttemptStatus.SUCCEEDED: 0, AttemptStatus.FAILED: 1, AttemptStatus.UNFINISHED: 3}[attempt.status]


def verify_research_policy(allocations: ExperimentJournal, number: int) -> dict[str, object]:
    """격리 장부의 열린 심사와 실제 시험에 쓴 정책의 지문을 읽는다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    return _verify_research(allocations, number).proof


def run_research_paper_targets(options: Namespace) -> int:
    """연구 정책의 확인된 파일로 계좌와 분리된 모의용 목표를 만든다.

    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    from roboframework.trading.live_permit import LivePermitError

    from .targets import TargetsRefused

    try:
        result = _paper_targets(options)
    except (ArithmeticError, LivePermitError, OSError, RuntimeError, StorageError, TargetsRefused, ValueError) as error:
        return fail(error)
    print_json(result)
    return 0


def _paper_targets(options: Namespace) -> dict[str, object]:
    from roboframework.trading.live_permit import read_own_bytes, write_own_file

    from . import targets as target
    from .cli import ACCOUNT_VARIABLE, _kospi_days, _stored_quotes

    if os.environ.get(ACCOUNT_VARIABLE, "paper").strip() not in ("", "paper"):
        raise ValueError("research paper targets require the paper account mode")
    root = options.research_dir.resolve()
    if options.research_dir.is_symlink() or not root.is_dir():
        raise ValueError("research paper targets require an existing local research directory")
    _require_own_files(root)
    _require_separate(root, (options.data_dir, options.settings, options.market_holidays))
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    day = options.date
    calendar = read_market_holidays(options.market_holidays)
    with write_lock(root, timeout=0):
        _require_own_files(root)
        saved = _verify_research(ExperimentJournal(root / _ALLOCATIONS), options.trial)
        proof = saved.proof
        if proof["settings_id"] != settings.id:
            raise ValueError("research paper targets need the recorded research settings")
        chosen = target.choose_attempt(saved.journal, settings, day, proof["prediction_attempt"])
        target._require_after_holdout(chosen.attempt, options.roll_start)
        place = root / _PAPER_TARGETS
        path = place / f"{day}.json"
        if os.path.lexists(path):
            raise ValueError("research paper targets for this day already exist")
        place.mkdir(mode=0o700, exist_ok=True)
        # Validate the owner and mode even when the new date file does not yet exist.
        read_own_bytes(place, path.name, 0)
        data = options.data_dir.resolve()
        close = target._calendar_close(day, _kospi_days(data, day), None, calendar)
        candidate = target.ChosenPolicy(
            trial=options.trial, setting=saved.setting, fold=saved.fold, files=saved.files,
            fingerprint=proof["policy_fingerprint"], learned_on={
                "attempt": proof["prediction_attempt"], "experiment_id": proof["prediction_experiment_id"],
                "settings_id": proof["settings_id"],
            },
        )
        run = partial(
            target._allocate_in_process, partial(_stored_quotes, data), day, close,
            experiment_to_json(chosen.experiment), settings.to_json(), json.dumps(saved.setting.to_document()),
            saved.files, experiment_id=chosen.attempt.experiment_id, roll_start=options.roll_start,
            retrain_days=DEFAULT_RETRAIN_DAYS, trial_count=saved.journal.count(), models_dir=None,
        )
        outcome = target._run_process(run)
        if isinstance(outcome, target.TargetsRefused):
            raise outcome
        if not isinstance(outcome, dict):
            raise ValueError(f"cannot calculate research paper targets: {getattr(outcome, 'error', outcome)}")
        outcome["allocation"] = {
            **outcome["allocation"], "trial": candidate.trial, "rule": saved.setting.rule, "fold": saved.fold,
            "fingerprint": candidate.fingerprint, "learned_on": candidate.learned_on,
            "rule_setting": target._rule_setting(candidate), "choices": saved.setting.choices(),
            "paper_research_gate": proof["gate1_evidence"], "research_allocation_id": proof["allocation_id"],
        }
        document = target._document(day, chosen, settings, outcome, datetime.now(UTC)) | {
            "format": _PAPER_FORMAT, "format_version": 1, "account": "paper",
        }
        write_own_file(place, path.name, document, is_replacing=False)
        sha256 = hashlib.sha256(_local_read(root, path)).hexdigest()
    return {"path": str(path), "sha256": sha256, "day": day.isoformat(), "account": "paper",
            "policy_fingerprint": proof["policy_fingerprint"], "gate1_evidence": proof["gate1_evidence"]}


@dataclass(frozen=True, slots=True)
class _VerifiedResearch:
    proof: dict[str, object]
    files: dict[str, bytes]
    journal: ExperimentJournal
    setting: AllocationSetting
    fold: int


def _verify_research(allocations: ExperimentJournal, number: int) -> _VerifiedResearch:
    directory = allocations.directory
    root = directory.resolve().parent
    if directory.is_symlink() or directory.name != _ALLOCATIONS:
        raise ValueError("research allocation must be read from its own allocations folder")
    _require_own_files(root)
    allocations = ExperimentJournal(root / _ALLOCATIONS)
    attempt = allocations.read(number)
    definition = attempt.experiment
    if attempt.status is not AttemptStatus.SUCCEEDED or not is_research_allocation_document(definition):
        raise ValueError("the research allocation is not a completed open-window run")
    evidence = _local_read(root, root / _GATE1_FILE)
    evidence_digest = hashlib.sha256(evidence).hexdigest()
    if definition.get("gate1_evidence") != evidence_digest:
        raise ValueError("the research allocation has different Gate1 evidence")
    report = json.loads(evidence)
    setting, prediction, journal = _verified_gate1(root, attempt, report)
    try:
        fold = attempt.result["allocation"]["folds"][-1]["number"]
        if type(fold) is not int or fold < 1:
            raise ValueError("invalid research policy fold")
        place = fold_folder(allocations.finished_folder(number), fold)
        tested = json.loads(_local_read(root, place / TESTS_FOLDER / "0-grpo.json"))
        files = {name: _local_read(root, place / POLICY_FOLDER / name) for name in (POLICY_FILE, WEIGHTS_FILE)}
        if tested["key"]["policy"] != hashlib.sha256(files[WEIGHTS_FILE]).hexdigest():
            raise ValueError("research policy weights differ from the evaluated policy")
        if AllocationPolicy.from_files(files, device="cpu").settings != setting.grpo_settings():
            raise ValueError("research policy settings differ from the evaluated allocation")
    except (IndexError, KeyError, TypeError) as error:
        raise ValueError("research policy does not have a recorded open-window test") from error
    proof = {
        "trial": number, "allocation_id": attempt.experiment_id,
        "prediction_attempt": prediction, "prediction_experiment_id": definition["predictions"]["experiment_id"],
        "settings_id": attempt.settings_id, "allocation_setting_id": setting.id,
        "gate1_evidence": evidence_digest, "policy_fingerprint": policy_fingerprint(files),
    }
    return _VerifiedResearch(proof, files, journal, setting, fold)


def _verified_gate1(root: Path, attempt: Attempt, report: dict) -> tuple[AllocationSetting, int, ExperimentJournal]:
    definition = attempt.experiment
    setting = AllocationSetting.from_document(definition["setting"])
    try:
        first, second = report["layer1"], report["layer2"]
        number = definition["predictions"]["number"]
        if (
            report["format"] != "roboframework.research-gate1"
            or type(report["format_version"]) is not int or report["format_version"] != 1
            or report["criteria"] != {"layer1": CRITERIA.version, "layer2": PORTFOLIO_CRITERIA.version}
            or report["settings_id"] != attempt.settings_id or report["quarter"] != attempt.quarter
            or report["allocation"] != setting.to_document() or setting.rule != "grpo"
            or first["passed"] is not True or first["number"] != number
            or first["experiment_id"] != definition["predictions"]["experiment_id"]
            or set(second["checks"]) != {"positive_sharpe", "combined_m", "distinct"}
            or any(passed is not True for passed in second["checks"].values())
        ):
            raise ValueError("research Gate1 evidence does not qualify the actual prediction and portfolio")
        source = verify_inputs(root / _STORE, report["snapshot"])
        journal = ExperimentJournal(source / "journal")
        prediction = journal.read(number)
        if (prediction.experiment_id, prediction.settings_id, prediction.quarter) != (
            first["experiment_id"], attempt.settings_id, attempt.quarter,
        ):
            raise ValueError("research Gate1 prediction disagrees with the frozen journal")
        with (journal.finished_folder(number) / "predictions.parquet").open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != report["prediction_sha256"]:
                raise ValueError("research Gate1 prediction file digest differs")
        if second["candidate_id"] != portfolio_candidate(
            setting.portfolios[second["name"]], horizon_days=first["horizon_days"],
            experiment_id=prediction.experiment_id,
        ):
            raise ValueError("research Gate1 portfolio differs from the allocation")
    except (KeyError, TypeError) as error:
        raise ValueError("research Gate1 evidence is incomplete") from error
    return setting, number, journal


def _local_read(root: Path, path: Path) -> bytes:
    cursor = path
    while cursor != root:
        if not cursor.is_relative_to(root) or cursor.is_symlink():
            raise ValueError("research evidence must be local and cannot use symbolic links")
        cursor = cursor.parent
    return path.read_bytes()


def _run(options: Namespace) -> tuple[Attempt, int]:
    root = _isolated_root(options)
    settings = ResearchSettings.from_json(options.settings.read_text(encoding="utf-8"))
    chosen = read_setting(options.setting)
    baseline, existing = _baseline(options, chosen, settings)
    journal = ExperimentJournal(options.journal_dir.resolve())
    allocations = ExperimentJournal(root / _ALLOCATIONS)
    now = datetime.now(UTC)
    today = now.astimezone(Market.KR.timezone).date()
    source = _load_source(journal, options.number, settings, quarter_at(now))
    features = [
        feature for choice in chosen.portfolios.values()
        for feature in strategy_feature_choices(choice.build(source.horizon_days).manifest.features)
    ]
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    with write_lock(root, timeout=0):
        _require_own_files(root)
        snapshot = capture_environment(
            load_data=partial(StoredDailyMarketData, options.data_dir.resolve(), end=today),
            journal=journal, settings=settings, started_at=now, store=root / _STORE,
            tool_columns=journal.directory.parent / TOOL_COLUMNS_FOLDER, kind="allocation",
            devices={}, sources=(options.number,), features=features,
        )
        assert snapshot is not None
        saved = snapshot.source_journal
        source = _load_source(saved, options.number, settings, quarter_at(now))
        data = snapshot.load_data()
        open_end = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days).open_end
        first = measure_choosing(saved, options.number, data, settings, open_end=open_end)
        second = None
        if first.passed:
            second = _measure_portfolio(data, settings, source, first, chosen, existing, options.candidate, open_end)
        with (saved.finished_folder(options.number) / "predictions.parquet").open("rb") as stream:
            prediction_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        report = {
            "format": "roboframework.research-gate1", "format_version": 1,
            "settings_id": settings.id, "quarter": source.attempt.quarter, "open_end": open_end.isoformat(),
            "prediction_sha256": prediction_sha, "snapshot": snapshot.document["snapshot"],
            "criteria": {"layer1": CRITERIA.version, "layer2": PORTFOLIO_CRITERIA.version},
            "baseline": {"number": baseline.number, "id": baseline.experiment_id},
            "allocation": chosen.to_document(), "layer1": first.to_document(), "layer2": second,
        }
        evidence = _record_evidence(root, allocations, report)
        if not first.passed:
            raise ValueError(f"the research prediction did not pass gate 1: {', '.join(first.failures)}")
        if second is None or not all(second["checks"].values()):
            failures = [] if second is None else [key for key, passed in second["checks"].items() if not passed]
            raise ValueError(f"the research portfolio did not pass gate 1: {', '.join(failures)}")
        for attempt in allocations.attempts():
            if not is_research_allocation_document(attempt.experiment) or attempt.experiment.get("gate1_evidence") != evidence:
                raise ValueError("research directory contains an allocation from another case")
        runner = ExperimentRunner(
            journal=saved, settings=settings, load_data=snapshot.load_data,
            allocations=allocations, clock=lambda: now, tool_columns_dir=snapshot.tool_columns,
            environment_store=root / _STORE, replay_context={"trial_count": journal.count()},
        )
        result = runner.allocate(
            options.number, chosen, reason=options.reason, proposed_by=options.proposed_by, stop_at=options.stop_at,
            research_evidence=evidence,
        )
        return result, allocations.count()


def _isolated_root(options: Namespace) -> Path:
    path = options.research_dir
    if path.is_symlink():
        raise ValueError("research directory must not be a symbolic link")
    root = path.resolve()
    _require_separate(root, (options.journal_dir, options.baseline_allocation_dir, options.data_dir,
                             options.settings, options.setting))
    if root.exists():
        _require_own_files(root)
    return root


def _require_separate(root: Path, inputs: tuple[Path, ...]) -> None:
    operating = (Path(value) for name in _OPERATING_PATHS if (value := os.environ.get(name)))
    for other in (item.resolve() for item in (*inputs, *operating)):
        if root.is_relative_to(other) or other.is_relative_to(root):
            raise ValueError("research directory overlaps input or operating paths")


def _require_own_files(root: Path) -> None:
    if root.is_symlink() or not root.is_dir() or any(
        item.name not in _OWN or item.is_symlink() for item in root.iterdir()
    ):
        raise ValueError("research directory must be isolated and contain only its own files")


def _baseline(options: Namespace, chosen: AllocationSetting, research: ResearchSettings) -> tuple[Attempt, AllocationSetting]:
    directory = ExperimentJournal(options.baseline_allocation_dir)
    attempt = directory.read(options.baseline_allocation)
    if not is_allocation_document(attempt.experiment) or attempt.status is not AttemptStatus.SUCCEEDED:
        raise ValueError("baseline must be a successful standard allocation attempt")
    if attempt.settings_id != research.id:
        raise ValueError("baseline was run with different research settings")
    baseline = AllocationSetting.from_document(attempt.experiment["setting"])
    name = options.candidate
    if chosen.rule != "grpo" or chosen.exploration is not None or baseline.exploration is not None:
        raise ValueError("research needs a GRPO setting and a baseline with fixed portfolios")
    if name not in chosen.portfolios or name in baseline.portfolios or (
        {key: value.resolved() for key, value in chosen.portfolios.items() if key != name}
        != {key: value.resolved() for key, value in baseline.portfolios.items()}
    ):
        raise ValueError("research setting must add exactly the named candidate to the baseline portfolios")
    if chosen.rebalance_days != baseline.rebalance_days:
        raise ValueError("research setting and baseline must have the same rebalance period")
    candidate = chosen.portfolios[name].resolved()
    if candidate in (choice.resolved() for choice in baseline.portfolios.values()):
        raise ValueError("research candidate is already in the baseline under another name")
    return attempt, baseline


def _measure_portfolio(
    data: StoredDailyMarketData, research: ResearchSettings, source: _Source, first: ChoosingValues,
    chosen: AllocationSetting, baseline: AllocationSetting, name: str, open_end: date,
) -> dict:
    visible = PastMarketData(data, open_end)
    days = [day for day in visible.trading_days() if first.start <= day <= first.end][-research.comparison_days:]
    if len(days) != research.comparison_days:
        raise ValueError("not enough comparison days for the second layer")
    first_day, last_day = days[0], days[-1]
    meter = PortfolioMeter(
        data=visible, settings=research,
        portfolio={"rebalance_days": baseline.rebalance_days, "trial_count": 1},
        experiment_id=source.attempt.experiment_id, horizon_days=source.horizon_days,
        answer_days=source.answer_days, is_calibrated=source.is_calibrated,
    )
    candidate = chosen.portfolios[name]
    window = (source.predictions, first_day, last_day)
    alone = meter.alone(candidate, *window)
    existing = meter.account(baseline.portfolios, InverseVolatilityRule(), *window)
    required = set(days)
    measured = excess_mean(alone)
    added_returns = adjusted_returns(alone)
    existing_returns = adjusted_returns(existing)
    if any(values.keys() != required for values in (measured, added_returns, existing_returns)):
        raise ValueError("the candidate and baseline accounts must cover the same comparison days")
    correlations = {}
    for key, choice in baseline.portfolios.items():
        costs = {"initial_cash": BENCHMARK_CASH, "skip_threshold": Decimal(0)} if choice.strategy == "market_wide" else {}
        reference = meter.alone(choice, *window, **costs)
        excess = excess_mean(reference)
        if excess.keys() != required:
            raise ValueError(f"the baseline portfolio {key} does not cover the same comparison days")
        correlations[key] = excess_correlation(measured, excess)
    sharpe = seed_sharpes(alone.seed_returns, alone.benchmark).mean
    added = added_t(added_returns, existing_returns)
    score = combined_t(added, money_t(sharpe, len(alone.benchmark)))
    return {
        "candidate_id": portfolio_candidate(candidate, horizon_days=source.horizon_days,
                                            experiment_id=source.attempt.experiment_id),
        "name": name, "start": first_day.isoformat(), "end": last_day.isoformat(), "days": len(days),
        "adjusted_sharpe": sharpe, "combined_m": score, "correlations": correlations,
        "annual_cost": fmean(alone.annual_costs),
        "checks": {
            "positive_sharpe": math.isfinite(sharpe) and sharpe > 0,
            "combined_m": math.isfinite(score) and score >= PORTFOLIO_CRITERIA.choosing_m,
            "distinct": all(value is not None and math.isfinite(value) and value < 0.9 for value in correlations.values()),
        },
    }


def _record_evidence(root: Path, allocations: ExperimentJournal, report: dict) -> str:
    path = root / _GATE1_FILE
    encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()
    if path.exists():
        if path.read_bytes() != encoded:
            raise ValueError("research directory contains different Gate1 evidence")
    elif allocations.directory.exists():
        raise ValueError("research allocation journal is missing its Gate1 evidence")
    else:
        write_atomically(path, lambda temp: temp.write_bytes(encoded))
    return hashlib.sha256(encoded).hexdigest()
