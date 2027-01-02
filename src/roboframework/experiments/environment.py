"""시도마다 실제로 읽은 입력과 실행 조건을 남긴다.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import hashlib
import inspect
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

from roboframework.backtest import ResearchSettings, StoredDailyMarketData, required_external_inputs
from roboframework.features import PartChoice, PartKind, find_part
from roboframework.features.tool_columns import required_tool_columns
from roboframework.models import Architecture, DeviceError, experiment_from_json
from roboframework.models.architecture import choose_architecture_device
from roboframework.models.devices import DEVICE_VARIABLE
from roboframework.storage.files import write_atomically

from .journal import ENVIRONMENT_FILE, ExperimentJournal
from .replay_inputs import capture_inputs, verify_inputs
from .replay_runtime import capture_runtime, verify_runtime

ENVIRONMENT_FORMAT = "roboframework.experiment-environment"
ENVIRONMENT_VERSION = 1


@dataclass(frozen=True, slots=True)
class ExperimentEnvironment:
    """시도의 모델과 묶이는 실행 환경 및 그 환경으로 다시 묶은 시세 열기.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """

    document: Mapping[str, object]
    load_data: partial
    tool_columns: Path

    @property
    def source_journal(self) -> ExperimentJournal:
        """사본에 고정한 원래 예측의 장부."""
        return ExperimentJournal(self.tool_columns.parent / "journal")

    def bind(self, work: partial) -> partial:
        """시세와 열 파일을 고정한 사본에서 읽도록 계산을 묶는다."""
        keywords = dict(work.keywords)
        if "tool_columns_dir" in keywords:
            keywords["tool_columns_dir"] = str(self.tool_columns)
        task = partial(work.func, self.load_data, *work.args[1:], **keywords)
        device = next(iter(self.document["devices"].values()), None)
        return task if device is None else partial(_on_device, task, device)


def capture_environment(
    *,
    load_data: Any,
    journal: ExperimentJournal,
    settings: ResearchSettings,
    started_at: datetime,
    store: Path,
    tool_columns: Path,
    kind: str,
    devices: Mapping[str, str],
    sources: Sequence[int] = (),
    features: Sequence[PartChoice] = (),
    context: Mapping[str, object] | None = None,
) -> ExperimentEnvironment | None:
    """저장 시세 실행의 입력을 고정하고 명세를 만든다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    if not isinstance(load_data, partial) or load_data.func is not StoredDailyMarketData:
        return None
    arguments = inspect.signature(StoredDailyMarketData).bind(*load_data.args, **load_data.keywords)
    arguments.apply_defaults()
    source_dir = Path(arguments.arguments.pop("data_dir"))
    market_options = {
        name: value.isoformat() if isinstance(value, date) else value
        for name, value in arguments.arguments.items()
    }
    runtime = capture_runtime(devices)
    inputs = _source_files(journal, sources)
    for sha256 in required_tool_columns(features):
        name = f"{sha256}.jsonl"
        inputs[f"tool_columns/{name}"] = tool_columns / name
    snapshot = capture_inputs(store, source_dir, inputs, include_flows=bool(required_external_inputs(features)))
    document = {
        "format": ENVIRONMENT_FORMAT, "format_version": ENVIRONMENT_VERSION,
        "kind": kind, "started_at": started_at.isoformat(), "settings": json.loads(settings.to_json()),
        "runtime": runtime, "devices": dict(devices), "snapshot": snapshot, "inputs_store": str(store),
        "market_options": market_options, "sources": list(sources), "context": dict(context or {}),
    }
    return _restore(document)


def resume_environment(
    journal: ExperimentJournal, number: int, *, devices: Mapping[str, str],
) -> ExperimentEnvironment | None:
    """명세가 있는 중단 시도는 원래 환경과 사본을 검증하고 다시 연다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    document = journal.read_file(number, ENVIRONMENT_FILE)
    if document is None:
        return None
    if document.get("devices") != dict(devices):
        raise ValueError("cannot resume allocation: its recorded training device differs")
    verify_runtime(document["runtime"])
    return _restore(document)


def record_environment_outputs(
    journal: ExperimentJournal, number: int, summary: Mapping[str, object] | None,
) -> None:
    """끝난 계산이 재현되었는지 확인할 지문을 명세에 더한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    if summary is None:
        return
    document = journal.read_file(number, ENVIRONMENT_FILE)
    if document is None:
        return
    folder = journal.work_folder(number)
    outputs = {
        key: summary[key] for key in ("prediction_fingerprint", "return_fingerprint") if key in summary
    }
    lines = folder / "lines.jsonl"
    if lines.exists():
        with lines.open("rb") as stream:
            outputs["lines_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    document["outputs"] = outputs
    write_atomically(
        folder / ENVIRONMENT_FILE,
        lambda path: path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"),
    )


def _on_device(task: partial, device: str) -> object:
    """작업 프로세스가 다른 장치로 자동 전환하지 않도록 고정한다."""
    if "experiment" in task.keywords:
        experiment = experiment_from_json(task.keywords["experiment"])
        architecture = cast(Architecture, find_part(PartKind.ARCHITECTURE, experiment.architecture.name))
        if choose_architecture_device(architecture).device != device:
            raise DeviceError(f"the prediction worker did not select the recorded device {device}")
        outcome = task()
        if outcome.summary is not None:
            for fold in outcome.summary["folds"]:
                if any(fold[key]["device"] != device for key in ("training_device", "inference_device")):
                    raise DeviceError(f"the prediction worker did not use the recorded device {device}")
        return outcome
    previous = os.environ.get(DEVICE_VARIABLE)
    os.environ[DEVICE_VARIABLE] = device
    try:
        return task()
    finally:
        if previous is None:
            os.environ.pop(DEVICE_VARIABLE, None)
        else:
            os.environ[DEVICE_VARIABLE] = previous


def _restore(document: Mapping[str, Any]) -> ExperimentEnvironment:
    root = verify_inputs(Path(document["inputs_store"]), document["snapshot"])
    options = dict(document["market_options"])
    for name in ("start", "end"):
        options[name] = date.fromisoformat(options[name])
    return ExperimentEnvironment(
        document=document, load_data=partial(StoredDailyMarketData, root / "data", **options),
        tool_columns=root / "tool_columns",
    )


def _source_files(journal: ExperimentJournal, numbers: Sequence[int]) -> dict[str, Path]:
    artifacts: dict[str, Path] = {}
    # 합친 예측의 모형 날짜는 구성원의 원래 결과에도 들어 있다.
    members = [member for number in numbers for member in journal.read(number).members]
    for number in dict.fromkeys([*numbers, *members]):
        folder = journal.finished_folder(number)
        for name in ("proposal.json", "result.json", "predictions.parquet"):
            path = folder / name
            artifacts[f"journal/{folder.name}/{name}"] = path
    return artifacts
