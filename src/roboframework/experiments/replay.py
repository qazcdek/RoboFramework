"""보존한 실험 명세와 입력으로 열린 구간의 시도를 새 장부에서 다시 실행한다.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any, cast

from roboframework.backtest import ResearchSettings, StoredDailyMarketData, require_stored_indexes
from roboframework.backtest.external import require_stored_external
from roboframework.features import PartKind, find_part
from roboframework.market import require_aware
from roboframework.models import DeviceError, experiment_from_json
from roboframework.models.architecture import Architecture, choose_architecture_device
from roboframework.models.devices import Library, choose_device
from roboframework.storage import StorageError

from .allocation import AllocationSetting, is_allocation_document, is_research_allocation_document
from .cli_common import fail, print_json
from .environment import ENVIRONMENT_FORMAT, ENVIRONMENT_VERSION
from .journal import Attempt, AttemptStatus, ExperimentJournal, Proposal
from .portfolio_choice import PortfolioChoice, is_trial_document
from .replay_inputs import verify_inputs
from .replay_runtime import prepare_replay_code, replay_environment, verify_runtime
from .runner import ExperimentRunner
from .trade_gate import TRADE_GATE_DIR_VARIABLE, require_trade_gate

_KINDS = {"prediction", "calibration", "combination", "strategy", "allocation"}
_FIELDS = {
    "format", "format_version", "kind", "started_at", "settings", "proposal", "runtime",
    "devices", "snapshot", "inputs_store", "market_options", "sources", "context",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OUTPUT_KEYS = {"prediction_fingerprint", "return_fingerprint", "lines_sha256"}
_MARKET_DATES = {"start", "end"}
_MARKET_FLAGS = {"include_etf", "early_days", "accept_survivors_only"}


@dataclass(frozen=True, slots=True)
class _ReplaySpec:
    kind: str
    started_at: datetime
    settings: ResearchSettings
    proposal: dict[str, Any]
    runtime: dict[str, Any]
    devices: dict[str, str]
    snapshot: str
    inputs_store: Path
    market_options: dict[str, Any]
    sources: tuple[int, ...]
    context: dict[str, Any]
    outputs: dict[str, str]


def run_replay(options: argparse.Namespace) -> int:
    """명세를 검사하고 초기화하기 전의 환경을 맞춘 새 Python에서 실험을 재현한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    try:
        spec = _read_specification(options.specification)
        if options.output_dir.exists() or options.output_dir.is_symlink():
            raise FileExistsError(f"replay output directory already exists: {options.output_dir}")
        gate = None
        if spec.kind == "allocation" and spec.proposal["experiment"]["setting"]["rule"] == "grpo":
            gate = partial(
                require_trade_gate,
                options.trade_gate_dir or os.environ.get(TRADE_GATE_DIR_VARIABLE),
            )
            # 명세의 날짜는 연구의 범위만 고정한다. 관문은 지금 날짜로 확인한다.
            gate()
        if not options._worker:
            return _launch(options, spec.runtime)
        return _execute(options, spec, gate)
    except (OSError, RuntimeError, ValueError, TypeError, StorageError, DeviceError) as error:
        return fail(error)


def _read_specification(path: Path) -> _ReplaySpec:
    document = _mapping(json.loads(path.read_text(encoding="utf-8")), "specification")
    if not _FIELDS <= document.keys() or document.keys() - _FIELDS - {"outputs"}:
        raise ValueError("the experiment environment specification has unknown or missing fields")
    if (
        document["format"] != ENVIRONMENT_FORMAT or type(document["format_version"]) is not int
        or document["format_version"] != ENVIRONMENT_VERSION
    ):
        raise ValueError("unknown experiment environment specification format or version")
    kind = document["kind"]
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ValueError("only open prediction, calibration, combination, strategy or allocation trials can be replayed")
    started_at = require_aware(datetime.fromisoformat(document["started_at"]), "started_at")
    settings = ResearchSettings.from_json(json.dumps(_mapping(document["settings"], "settings")))
    proposal = _mapping(document["proposal"], "proposal")
    required_proposal = {"experiment", "reason", "proposed_by", "parent"}
    if not required_proposal <= proposal.keys() or proposal.keys() - required_proposal - {"early_data"}:
        raise ValueError("proposal has unknown or missing fields")
    if any(
        not isinstance(proposal[name], str) or not proposal[name].strip()
        for name in ("reason", "proposed_by")
    ):
        raise ValueError("proposal reason and proposer must be nonempty text")
    if proposal["parent"] is not None:
        _digest_string(proposal["parent"], "proposal.parent")
    if proposal.get("early_data") is not None:
        raise ValueError("replay only accepts open research without data before 2020")
    experiment = _mapping(proposal["experiment"], "proposal.experiment")
    sources = _numbers(document["sources"], "sources")
    _require_source_recipe(kind, experiment, sources)
    if kind in {"prediction", "calibration"}:
        experiment_from_json(json.dumps(experiment))
    elif kind == "allocation":
        AllocationSetting.from_document(experiment.get("setting"))
    elif kind == "strategy":
        PortfolioChoice.from_document(experiment.get("choice"))
    runtime = _mapping(document["runtime"], "runtime")
    devices = _mapping(document["devices"], "devices")
    if devices.keys() - {"prediction", "allocation"} or any(
        not isinstance(value, str) or value not in {"cpu", "cuda", "mps"} for value in devices.values()
    ):
        raise ValueError("unknown device in the experiment environment specification")
    if runtime.get("devices") != devices:
        raise ValueError("the specification and runtime devices differ")
    store = document["inputs_store"]
    if not isinstance(store, str) or not Path(store).is_absolute():
        raise ValueError("inputs_store must be an absolute path")
    outputs = _mapping(document.get("outputs", {}), "outputs")
    if outputs.keys() - _OUTPUT_KEYS:
        raise ValueError("unknown output fingerprint in the experiment environment specification")
    return _ReplaySpec(
        kind=kind,
        started_at=started_at,
        settings=settings,
        proposal=proposal,
        runtime=runtime,
        devices=devices,
        snapshot=_digest_string(document["snapshot"], "snapshot"),
        inputs_store=Path(store),
        market_options=_market_options(document["market_options"]),
        sources=sources,
        context=_context(document["context"]),
        outputs={name: _digest_string(value, name) for name, value in outputs.items()},
    )


def _mapping(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return value


def _numbers(value: object, name: str) -> tuple[int, ...]:
    if not isinstance(value, list) or any(type(item) is not int or item < 1 for item in value):
        raise ValueError(f"{name} must contain positive attempt numbers")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} contains repeated attempt numbers")
    return tuple(value)


def _digest_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be a SHA-256 hexadecimal digest")
    return value


def _market_options(value: object) -> dict[str, Any]:
    options = _mapping(value, "market_options")
    if "end" not in options or options.keys() - _MARKET_DATES - _MARKET_FLAGS:
        raise ValueError("unknown or missing market data loading options")
    if any(type(options[name]) is not bool for name in _MARKET_FLAGS & options.keys()):
        raise ValueError("market data flags must be booleans")
    dates = {name: date.fromisoformat(options[name]) for name in _MARKET_DATES & options.keys()}
    if options.get("early_days") or dates.get("start", date(2020, 1, 1)) < date(2020, 1, 1):
        raise ValueError("replay only accepts open research without data before 2020")
    return options | dates


def _context(value: object) -> dict[str, Any]:
    context = _mapping(value, "context")
    if context.keys() - {"trial_count", "chosen_on"}:
        raise ValueError("unknown replay context field")
    count = context.get("trial_count", 0)
    if type(count) is not int or count < 0:
        raise ValueError("the recorded trial count must be a nonnegative integer")
    for trial, chosen in _mapping(context.get("chosen_on", {}), "chosen_on").items():
        _digest_string(trial, "strategy trial")
        date.fromisoformat(chosen)
    return context


def _require_source_recipe(kind: str, experiment: dict[str, Any], sources: tuple[int, ...]) -> None:
    if is_research_allocation_document(experiment):
        raise ValueError("research-only allocations must be re-run with research-allocate")
    if kind in {"prediction", "calibration"}:
        if sources:
            raise ValueError("a prediction or calibration does not take a saved source attempt")
    elif kind == "combination":
        definitions = experiment.get("members")
        if not isinstance(definitions, list):
            raise ValueError("combination members must be a list")
        numbers = [_mapping(item, "member").get("number") for item in definitions]
        if len(numbers) < 2 or set(_numbers(numbers, "combination members")) != set(sources):
            raise ValueError("saved sources do not match the combination members")
    else:
        matches_kind = is_allocation_document(experiment) if kind == "allocation" else is_trial_document(experiment)
        predictions = _mapping(experiment.get("predictions"), "predictions")
        if not matches_kind or type(predictions.get("number")) is not int or predictions["number"] not in sources:
            raise ValueError("saved sources do not include the prediction used by the trial")


def _launch(options: argparse.Namespace, runtime: Mapping[str, Any]) -> int:
    arguments = [
        sys.executable, "-m", "roboframework.experiments", "replay", str(options.specification.resolve()),
        "--output-dir", str(options.output_dir.resolve()), "--_worker",
    ]
    if options.inputs_dir is not None:
        arguments.extend(("--inputs-dir", str(options.inputs_dir.resolve())))
    gate_dir = options.trade_gate_dir or os.environ.get(TRADE_GATE_DIR_VARIABLE)
    if gate_dir:
        arguments.extend(("--trade-gate-dir", str(Path(gate_dir).absolute())))
    with TemporaryDirectory(prefix="roboframework-replay-") as directory:
        archived = prepare_replay_code(runtime, Path(directory))
        return subprocess.run(
            arguments, env=replay_environment(runtime) | archived,
            cwd=directory if archived else None, check=False,
        ).returncode


def _execute(
    options: argparse.Namespace,
    spec: _ReplaySpec,
    gate: Callable[[], None] | None,
) -> int:
    verify_runtime(spec.runtime)
    _verify_devices(spec)
    store = (options.inputs_dir or spec.inputs_store).resolve()
    snapshot = verify_inputs(store, spec.snapshot)
    options.output_dir.mkdir(parents=True, exist_ok=False)
    output = options.output_dir.resolve()
    journal = ExperimentJournal(output / "journal")
    allocations = ExperimentJournal(output / "allocations")
    _stage_sources(snapshot / "journal", journal, spec.sources)
    _verify_sources(journal, spec)
    data_dir = snapshot / "data"
    runner = ExperimentRunner(
        journal=journal,
        allocations=allocations,
        settings=spec.settings,
        load_data=partial(StoredDailyMarketData, data_dir, **spec.market_options),
        clock=lambda: spec.started_at,
        require_indexes=partial(
            require_stored_indexes, data_dir,
            **{name: day for name, day in spec.market_options.items() if name in _MARKET_DATES},
        ),
        require_external=partial(require_stored_external, data_dir),
        tool_columns_dir=snapshot / "tool_columns",
        replay_context=spec.context,
        environment_store=store,
    )
    attempt = _run_trial(runner, spec, gate)
    destination = allocations if spec.kind == "allocation" else journal
    result = destination.finished_folder(attempt.number)
    return _report(spec, attempt, result)


def _verify_devices(spec: _ReplaySpec) -> None:
    raw = spec.proposal["experiment"]
    found: dict[str, str] = {}
    if spec.kind in {"prediction", "calibration"}:
        experiment = experiment_from_json(json.dumps(raw))
        architecture = find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
        found["prediction"] = str(choose_architecture_device(cast(Architecture, architecture)).device)
    elif spec.kind == "allocation" and raw["setting"]["rule"] == "grpo":
        found["allocation"] = str(choose_device(Library.TORCH).device)
    if spec.devices != found:
        raise ValueError(f"the selected devices {found} differ from the recorded devices {spec.devices}")


def _stage_sources(source: Path, journal: ExperimentJournal, numbers: tuple[int, ...]) -> None:
    archived_journal = ExperimentJournal(source)
    members = (member for number in numbers for member in archived_journal.read(number).members)
    required = dict.fromkeys((*numbers, *members))
    for number in required:
        name = f"{number:06d}"
        archived = source / name
        destination = journal.directory / name
        destination.mkdir(parents=True)
        for file in ("proposal.json", "result.json", "predictions.parquet"):
            path = archived / file
            if file == "predictions.parquet" and not path.is_file():
                continue
            shutil.copyfile(path, destination / file)


def _verify_sources(journal: ExperimentJournal, spec: _ReplaySpec) -> None:
    experiment = spec.proposal["experiment"]
    if spec.kind == "combination":
        references = experiment["members"]
    elif spec.kind in {"strategy", "allocation"}:
        references = [experiment["predictions"]]
    else:
        return
    for reference in references:
        attempt = journal.read(reference["number"])
        if not isinstance(reference.get("experiment_id"), str) or attempt.experiment_id != reference["experiment_id"]:
            raise ValueError(f"source attempt {attempt.number} is not the recorded experiment")


def _run_trial(
    runner: ExperimentRunner, spec: _ReplaySpec, gate: Callable[[], None] | None
) -> Attempt:
    document = spec.proposal
    raw = document["experiment"]
    description = {"reason": document["reason"], "proposed_by": document["proposed_by"]}
    if spec.kind == "combination":
        return runner.combine(spec.sources, **description)
    if spec.kind == "strategy":
        return runner.compare_strategies(
            raw["predictions"]["number"], [PortfolioChoice.from_document(raw["choice"])], **description,
        )[0]
    if spec.kind == "allocation":
        return runner.allocate(
            raw["predictions"]["number"], AllocationSetting.from_document(raw["setting"]),
            before_training=gate, **description,
        )
    proposal = Proposal(
        experiment=experiment_from_json(json.dumps(raw)),
        parent=document["parent"],
        **description,
    )
    if spec.kind == "calibration":
        # 보정 비교의 대조군은 연구 설정의 일반 예측과 보정 여부가 다를 수 있다.
        return runner._record_or_repeat(proposal, spec.started_at)[0]
    return runner.run(proposal)


def _report(spec: _ReplaySpec, attempt: Attempt, folder: Path) -> int:
    report: dict[str, object] = {
        "number": attempt.number, "experiment_id": attempt.experiment_id,
        "attempt_dir": str(folder), "status": attempt.status.value, "error": attempt.error,
    }
    if attempt.status is not AttemptStatus.SUCCEEDED or attempt.result is None:
        print_json(report)
        return 1
    observed = {name: attempt.result.get(name) for name in spec.outputs}
    if "lines_sha256" in spec.outputs:
        with (folder / "lines.jsonl").open("rb") as lines:
            observed["lines_sha256"] = hashlib.file_digest(lines, "sha256").hexdigest()
    comparisons = {
        name: {"expected": expected, "actual": observed[name], "matches": expected == observed[name]}
        for name, expected in spec.outputs.items()
    }
    matched = all(item["matches"] for item in comparisons.values()) if comparisons else None
    print_json(report | {"matches_recorded_outputs": matched, "outputs": comparisons})
    return 1 if matched is False else 0
