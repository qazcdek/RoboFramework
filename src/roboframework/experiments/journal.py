"""실험의 시도를 학습 전부터 모두 남긴다.

@doc: knowledge/semantic/design/Experiments.md#3-시도-기록
"""

import enum
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from roboframework.backtest import (
    PredictionTable,
    ResearchSettings,
    chance_threshold,
    fingerprint_returns,
    quarter_of,
)
from roboframework.features import PartChoice, PartKind, find_part
from roboframework.features.tool_columns import is_tool_column
from roboframework.market import Market, require_aware
from roboframework.models import Device, Experiment, experiment_to_json
from roboframework.storage.files import StorageError, write_atomically

from .allocation import AllocationTrial, is_allocation_document, is_research_allocation_document
from .combination import Combination
from .portfolio_choice import PortfolioTrial, is_trial_document
from .prediction_file import DailyValues, SavedPredictions, read_predictions, write_predictions

_FORMAT_VERSION = 1
_PROPOSAL = "proposal.json"
ENVIRONMENT_FILE = "environment.json"
_RESULT = "result.json"
_PREDICTIONS = "predictions.parquet"
_LINES = "lines.jsonl"
_EXPERIMENT_ID = re.compile(r"[0-9a-f]{64}")


class AttemptStatus(enum.StrEnum):
    """시도가 어떻게 끝났는지. 도는 중이거나 멈췄으면 UNFINISHED다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNFINISHED = "unfinished"


@dataclass(frozen=True, slots=True, kw_only=True)
class Proposal:
    """해 볼 실험이나 예측 합치기, 전략 시도, 운용 시도와, 해 보는 이유.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    experiment: Experiment | Combination | PortfolioTrial | AllocationTrial
    reason: str
    proposed_by: str
    parent: str | None = None
    # 2020년 앞의 날을 쓰는 시도의 표시(Backtest.md 4.4.1). 시작할 때 적어 끊긴 시도에도 남긴다.
    early_data: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if self.early_data is not None and not isinstance(self.early_data, Mapping):
            raise TypeError(f"early_data must be a mapping, got {type(self.early_data).__name__}")
        if not isinstance(self.experiment, Experiment | Combination | PortfolioTrial | AllocationTrial):
            raise TypeError(
                "experiment must be Experiment, Combination, PortfolioTrial or AllocationTrial, "
                f"got {type(self.experiment).__name__}"
            )
        for name in ("reason", "proposed_by"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise TypeError(f"{name} must be str, got {type(value).__name__}")
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.parent is not None and not (
            isinstance(self.parent, str) and _EXPERIMENT_ID.fullmatch(self.parent)
        ):
            raise ValueError(f"parent must be an experiment id, got {self.parent!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    """시도 하나의 기록. experiment_id는 그때의 부품으로 계산한 값이다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    number: int
    experiment_id: str
    experiment: Mapping[str, object]
    reason: str
    proposed_by: str
    parent: str | None
    started_at: datetime
    settings_id: str
    quarter: str
    status: AttemptStatus
    finished_at: datetime | None = None
    seconds: float | None = None
    result: Mapping[str, object] | None = None
    error: str | None = None
    proposal_early_data: Mapping[str, object] | None = None

    @property
    def adjusted_sharpe(self) -> float | None:
        """비교 기간의 시장 영향을 뺀 성과. 성공하지 않았거나 매매할 수 없으면 None."""
        comparison = None if self.result is None else self.result["comparison"]
        return None if comparison is None else comparison["adjusted_sharpe"]

    @property
    def early_data(self) -> Mapping[str, object] | None:
        """2020년 앞의 날을 쓴 시도의 표시(Backtest.md 4.4.1). 시작할 때나 결과에 적은 것이고, 없으면 None."""
        found = None if self.result is None else self.result.get("early_data")
        return found or self.proposal_early_data or None

    @property
    def is_calibrated(self) -> bool | None:
        """예측의 크기를 맞춘 실험이면 참. 예측을 합친 시도, 전략 시도, 운용 시도면 None."""
        if self.members or self.is_portfolio_trial or self.is_allocation_trial:
            return None
        return self.experiment.get("calibration") is not None

    @property
    def is_portfolio_trial(self) -> bool:
        """같은 예측으로 포트폴리오 전략을 견준 시도이면 참."""
        return is_trial_document(self.experiment)

    @property
    def is_allocation_trial(self) -> bool:
        """같은 예측으로 포트폴리오 여럿에 돈을 나눈 운용 시도이면 참."""
        return is_allocation_document(self.experiment) or is_research_allocation_document(self.experiment)

    @property
    def members(self) -> tuple[int, ...]:
        """예측을 합친 시도들의 번호. 실험이면 비어 있다."""
        return tuple(member["number"] for member in self.experiment.get("members", ()))

    @property
    def training_devices(self) -> tuple[Device, ...]:
        """구간들의 모델을 학습한 장치. 성공하지 않았으면 비어 있다."""
        return _find_devices(self.result, "training_device")

    @property
    def inference_devices(self) -> tuple[Device, ...]:
        """구간들을 예측한 장치. 성공하지 않았으면 비어 있다."""
        return _find_devices(self.result, "inference_device")


@dataclass(frozen=True, slots=True, kw_only=True)
class Ranking:
    """서로 견줄 수 있는 시도의 순위와, 지금까지의 시도 수로 정한 우연의 기준.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    attempts: tuple[Attempt, ...]
    trial_count: int
    chance_threshold: float | None

    @property
    def devices_differ(self) -> bool:
        """순위에 든 시도들의 학습 장치나 예측 장치가 둘 이상이면 참."""
        training = {device for attempt in self.attempts for device in attempt.training_devices}
        inference = {device for attempt in self.attempts for device in attempt.inference_devices}
        return max(len(training), len(inference)) > 1


class ExperimentJournal:
    """시도마다 번호 폴더 하나를 두는 기록. 지우는 기능은 없다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    @property
    def directory(self) -> Path:
        """기록 폴더. 시도에 들지 않는 파일(탐색 자리, 통계량 상관)을 바로 아래에 둔다."""
        return self._directory

    def begin(
        self, proposal: Proposal, settings: ResearchSettings, started_at: datetime, *,
        environment: Mapping[str, object] | None = None,
    ) -> int:
        """학습하기 전에 시도를 적고 번호를 준다."""
        require_aware(started_at, "started_at")
        content = {
            "format_version": _FORMAT_VERSION,
            "experiment_id": proposal.experiment.id,
            "experiment": _to_document(proposal.experiment),
            "reason": proposal.reason,
            "parent": proposal.parent,
            "proposed_by": proposal.proposed_by,
            "started_at": started_at.astimezone(UTC).isoformat(),
            "settings_id": settings.id,
            "settings": json.loads(settings.to_json()),
            "quarter": quarter_at(started_at),
        }
        if proposal.early_data is not None:
            # 표시가 없는 시도의 파일은 전과 같다.
            content["early_data"] = dict(proposal.early_data)
        if isinstance(proposal.experiment, Experiment) and proposal.experiment.uses_tool_columns:
            # 열을 읽지 않는 시도의 파일은 전과 같다.
            content["tool_columns"] = column_hashes(proposal.experiment.features)
        number = self._make_folder()
        folder = self._folder(number)
        if environment is not None:
            keys = ("experiment", "reason", "proposed_by", "parent", "early_data")
            original = {key: content[key] for key in keys if key in content}
            _write(folder / ENVIRONMENT_FILE, dict(environment) | {"proposal": original})
        # 제안을 읽을 수 있는 시도에는 계산보다 앞서 적은 명세도 있다.
        _write(folder / _PROPOSAL, content)
        return number

    def tool_columns(self, number: int) -> dict[str, str]:
        """시도의 실험이 읽은, 에이전트의 코드가 계산한 열마다(열 이름) 그 파일의 SHA-256. 없으면 빈 사전이다.

        @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
        """
        return _read(self._folder(number) / _PROPOSAL, lambda content: dict(content.get("tool_columns", {})))

    def finish(
        self,
        number: int,
        *,
        finished_at: datetime,
        seconds: float,
        result: Mapping[str, object] | None = None,
        error: str | None = None,
    ) -> None:
        """시작한 시도에 결과나 오류를 적는다."""
        if (result is None) is (error is None):
            raise ValueError("give either a result or an error")
        folder = self._unfinished_folder(number)
        status = AttemptStatus.FAILED if result is None else AttemptStatus.SUCCEEDED
        content = {
            "format_version": _FORMAT_VERSION,
            "status": status.value,
            "finished_at": require_aware(finished_at, "finished_at").astimezone(UTC).isoformat(),
            "seconds": seconds,
            "result": None if result is None else dict(result),
            "error": error,
        }
        _write(folder / _RESULT, content)

    def save_predictions(
        self, number: int, predictions: PredictionTable, returns: DailyValues
    ) -> None:
        """시작한 시도에 예측과 실제를 적는다. 결과보다 먼저 적는다."""
        write_predictions(self._unfinished_folder(number) / _PREDICTIONS, predictions, returns)

    def save_lines(self, number: int, lines: Sequence[Mapping[str, object]]) -> None:
        """시작한 전략 시도에 날마다의 줄을 적는다. 결과보다 먼저 적는다."""
        path = self._unfinished_folder(number) / _LINES
        text = "".join(
            json.dumps(line, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
            for line in lines
        )
        write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))

    def read_lines(self, number: int) -> tuple[dict[str, object], ...]:
        """성공한 전략 시도의 날마다의 줄. 없으면 ValueError, 읽을 수 없으면 StorageError."""
        attempt = self.read(number)
        path = self._folder(number) / _LINES
        if attempt.result is None or not path.exists():
            raise ValueError(f"attempt {number} has no daily lines")
        try:
            text = path.read_text(encoding="utf-8")
            return tuple(json.loads(line) for line in text.splitlines() if line)
        except (OSError, ValueError) as error:
            raise StorageError(f"cannot read {path}: {error!r}") from error

    def read_predictions(self, number: int) -> SavedPredictions:
        """성공한 시도의 예측과 실제. 예측을 남기기 전의 시도면 ValueError."""
        attempt = self.read(number)
        path = self._folder(number) / _PREDICTIONS
        if attempt.result is None or not path.exists():
            raise ValueError(f"attempt {number} has no saved predictions")
        saved = read_predictions(path)
        if saved.table.fingerprint != attempt.result["prediction_fingerprint"]:
            raise StorageError(f"cannot read {path}: the predictions are not those of the result")
        # 실제 수익률의 지문을 적기 전의 시도는 확인할 수 없다.
        expected = attempt.result.get("return_fingerprint")
        if expected is not None and fingerprint_returns(saved.returns) != expected:
            raise StorageError(f"cannot read {path}: the returns are not those of the result")
        return saved

    def count(self) -> int:
        """실패하거나 멈추거나 읽을 수 없는 것까지 넣은 시도 횟수."""
        return len(self._numbers())

    def attempts(self) -> tuple[Attempt, ...]:
        """번호 순서의 모든 시도. 제안을 적다가 멈춘 것은 내용이 없어 뺀다."""
        return tuple(
            self.read(number)
            for number in self._numbers()
            if (self._folder(number) / _PROPOSAL).exists()
        )

    def read(self, number: int) -> Attempt:
        """번호의 시도. 읽을 수 없으면 그 파일의 경로를 담은 StorageError."""
        folder = self._folder(number)
        outcome = {"status": AttemptStatus.UNFINISHED}
        if (folder / _RESULT).exists():
            outcome = _read(folder / _RESULT, _parse_result)
        return Attempt(number=number, **_read(folder / _PROPOSAL, _parse_proposal), **outcome)

    def find_result(self, experiment_id: str, settings_id: str, quarter: str) -> Attempt | None:
        """같은 실험을 같은 조건으로 이미 성공한 시도. 없으면 None."""
        for attempt in self._comparable(settings_id, quarter):
            if attempt.experiment_id == experiment_id:
                return attempt
        return None

    def find_unfinished(self, experiment_id: str, settings_id: str, quarter: str) -> Attempt | None:
        """같은 실험을 같은 조건으로 시작해 끝나지 않은 가장 나중의 시도. 없으면 None."""
        found = [
            attempt
            for attempt in self.attempts()
            if attempt.status is AttemptStatus.UNFINISHED
            and (attempt.experiment_id, attempt.settings_id, attempt.quarter)
            == (experiment_id, settings_id, quarter)
        ]
        return found[-1] if found else None

    def work_folder(self, number: int) -> Path:
        """끝나지 않은 시도의 폴더. 시도가 더 적을 파일(학습의 진행 등)을 둔다. 아니면 ValueError."""
        return self._unfinished_folder(number)

    def finished_folder(self, number: int) -> Path:
        """끝난 시도의 폴더. 시도가 남긴 파일(학습한 정책 등)을 읽을 때 쓴다. 끝나지 않았으면 ValueError."""
        folder = self._folder(number)
        if not (folder / _RESULT).exists():
            raise ValueError(f"attempt {number} is not finished")
        return folder

    def add_file(self, number: int, name: str, document: Mapping[str, object]) -> bool:
        """시작했거나 성공한 시도의 폴더에 JSON 파일을 새로 더한다. 이미 있으면 고치지 않고 거짓을 돌려준다.

        다 쓴 뒤 이름을 붙이므로 쓰다가 죽어도 반쯤 쓴 파일이 남지 않는다. 앞에 적은 파일(제안, 결과, 예측)은
        이 이름으로 바꿀 수 없다.
        """
        path = self._folder(number) / name
        if not (self._folder(number) / _PROPOSAL).exists():
            raise ValueError(f"attempt {number} was not started")
        if self._folder(number).resolve() not in path.resolve().parents:
            raise ValueError(f"{name} is outside the folder of attempt {number}")
        if path.exists():
            return False
        _write(path, document)
        return True

    def read_file(self, number: int, name: str) -> dict[str, object] | None:
        """add_file로 더한 JSON 파일. 없으면 None, 읽을 수 없으면 StorageError."""
        path = self._folder(number) / name
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise StorageError(f"cannot read {path}: {error!r}") from error
        if not isinstance(content, dict):
            raise StorageError(f"cannot read {path}: not a JSON object")
        return content

    def ranking(self, settings_id: str, quarter: str) -> Ranking:
        """시장 영향을 뺀 성과가 좋은 순서. 기준은 조건이 다른 것까지 모든 시도를 센다."""
        scored = [
            (attempt.adjusted_sharpe, attempt)
            for attempt in self._comparable(settings_id, quarter)
            if attempt.adjusted_sharpe is not None
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        count = self.count()
        return Ranking(
            attempts=tuple(attempt for _, attempt in scored),
            trial_count=count,
            chance_threshold=chance_threshold(count, [score for score, _ in scored])
            if count
            else None,
        )

    def _comparable(self, settings_id: str, quarter: str) -> list[Attempt]:
        return [
            attempt
            for attempt in self.attempts()
            if attempt.status is AttemptStatus.SUCCEEDED
            and (attempt.settings_id, attempt.quarter) == (settings_id, quarter)
            # 2020년 앞의 날을 쓴 시도는 자료가 달라 견줄 수 없다.
            and attempt.early_data is None
        ]

    def _numbers(self) -> list[int]:
        if not self._directory.exists():
            return []
        return sorted(
            int(path.name)
            for path in self._directory.iterdir()
            if path.is_dir() and path.name.isdecimal()
        )

    def _folder(self, number: int) -> Path:
        return self._directory / f"{number:06d}"

    def _unfinished_folder(self, number: int) -> Path:
        folder = self._folder(number)
        if not (folder / _PROPOSAL).exists():
            raise ValueError(f"attempt {number} was not started")
        if (folder / _RESULT).exists():
            raise ValueError(f"attempt {number} is already finished")
        return folder

    def _make_folder(self) -> int:
        self._directory.mkdir(parents=True, exist_ok=True)
        number = max(self._numbers(), default=0) + 1
        while True:
            try:
                self._folder(number).mkdir()
                return number
            except FileExistsError:
                # 다른 프로세스가 같은 번호를 먼저 만들었다.
                number += 1


def column_hashes(features: Iterable[PartChoice]) -> dict[str, str]:
    """통계량이 읽는, 에이전트의 코드가 계산한 열마다(열 이름) 그 파일의 SHA-256. 이름순이고 이름이 겹치면 앞의 것이다.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    found: dict[str, str] = {}
    for choice in features:
        if is_tool_column(choice):
            name = find_part(PartKind.FEATURE, choice.name).column(choice.params)  # type: ignore[attr-defined]
            found.setdefault(name, str(choice.params["sha256"]))
    return dict(sorted(found.items()))


def refuse_early_data(attempt: Attempt, use: str) -> None:
    """2020년 앞의 날을 쓴 표시가 있는 시도면 ValueError. 표시가 다른 시도로 옮겨 가 사라지지 않게 한다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    if attempt.early_data is not None:
        raise ValueError(early_data_message(attempt, use))


def early_data_message(attempt: Attempt, use: str) -> str:
    """표시된 시도를 쓰지 않는 까닭.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    return (
        f"attempt {attempt.number} used days before 2020-01-02 (early_data); its data differs from the "
        f"standard data, so it cannot be used {use}; run the experiment again without --early-start"
    )


def quarter_at(moment: datetime) -> str:
    """한국 날짜로 본 분기. 이 분기가 홀드아웃 경계와 비교 기간을 정한다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    return quarter_of(moment.astimezone(Market.KR.timezone).date())


def _to_document(
    experiment: Experiment | Combination | PortfolioTrial | AllocationTrial,
) -> dict[str, object]:
    if isinstance(experiment, Combination | PortfolioTrial | AllocationTrial):
        return experiment.to_document()
    return json.loads(experiment_to_json(experiment))


def _parse_proposal(content: Mapping[str, object]) -> dict[str, object]:
    return {
        **{
            name: content[name]
            for name in (
                "experiment_id",
                "experiment",
                "reason",
                "proposed_by",
                "parent",
                "settings_id",
                "quarter",
            )
        },
        "started_at": datetime.fromisoformat(content["started_at"]),
        "proposal_early_data": content.get("early_data"),
    }


def _parse_result(content: Mapping[str, object]) -> dict[str, object]:
    result = content["result"]
    if result is not None and result["comparison"] is not None:
        # 순위를 매기다가 실패하면 어느 파일이 틀렸는지 알 수 없어 읽을 때 본다.
        float(result["comparison"]["adjusted_sharpe"])
    for name in ("training_device", "inference_device"):
        _find_devices(result, name)
    return {
        "status": AttemptStatus(content["status"]),
        "finished_at": datetime.fromisoformat(content["finished_at"]),
        "seconds": content["seconds"],
        "result": result,
        "error": content["error"],
    }


def _find_devices(result: Mapping[str, object] | None, name: str) -> tuple[Device, ...]:
    """구간들이나 합친 시도들이 쓴 장치를 이름 순으로 겹치지 않게 모은다."""
    if result is None:
        return ()
    # 장치를 적기 전의 결과에는 값이 없다. 그때의 구조는 모두 CPU로만 돌았다.
    used = {
        Device(fold[name]["device"]) if name in fold else Device.CPU for fold in result["folds"]
    }
    for member in result.get("members", ()):
        used.update(map(Device, member[f"{name}s"]))
    return tuple(sorted(used))


def _write(path: Path, content: Mapping[str, object]) -> None:
    text = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _read(
    path: Path, parse: Callable[[Mapping[str, object]], dict[str, object]]
) -> dict[str, object]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["format_version"] != _FORMAT_VERSION:
            raise ValueError(f"unknown version {content['format_version']}")
        return parse(content)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error
