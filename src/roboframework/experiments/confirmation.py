"""1층과 2층 확인(2016~2019)의 시도를 돌리기 전에 적고 세는 확인 장부.

@doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
"""

import fcntl
import hashlib
import json
import math
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Self

from roboframework.backtest import quarter_of
from roboframework.market import Market, require_aware
from roboframework.storage.files import StorageError, write_atomically

from .acceptance import CRITERIA, AcceptanceCriteria

_FORMAT = "roboframework.confirmation"
_PORTFOLIO_FORMAT = "roboframework.portfolio-confirmation"
_FORMAT_VERSION = 1
# 파일 이름과 해시로 쓰므로 형식을 검사한다.
_HEX64 = re.compile(r"[0-9a-f]{64}")
_KEYS = frozenset(
    {
        "format",
        "format_version",
        "candidate_id",
        "settings_id",
        "criteria_version",
        "model_sha256",
        "early_data",
        "delisted_sha256",
        "started_at",
        "passed",
        "gates",
        "error",
    }
)
# 시도 33을 함께 잰 기록, 끝난 2층 확인이 있을 때의 기록에만 있다. 옛 기록은 이 키가 없다.
_OPTIONAL_KEYS = frozenset({"incumbent", "finished_portfolio_confirmations"})
# 2층 기록의 종류: 한도에 세는 확인과, 적기만 하는 다시 보기(Portfolio.md 12.6).
# @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
PORTFOLIO_KINDS = ("confirmation", "review")


class ConfirmationAlreadyUsedError(Exception):
    """이 후보는 이미 확인했다. 같은 후보는 한 번만 확인한다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """


class ConfirmationLimitError(Exception):
    """이 분기나 전체의 확인 횟수를 모두 썼다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """


# 두 층의 확인이 끝난 표시와, 믿는 회차가 적는 기록. 장부의 폴더에 함께 있지만 확인이 아니다.
# @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
TRADE_GATE_FILE = "trade_gate.json"
_TRADE_ROUNDS_FILE = "trade_rounds.jsonl"
# 확인이 새어 나간 횟수의 장부와 그 요약. 1층 장부의 폴더에 함께 있지만 확인이 아니다.
# @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
LEAKS_FILE = "leaks.jsonl"
# @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
LEAKS_SUMMARY_FILE = "leaks_summary.json"
# 두 파일은 언제든 다시 만들 수 있어, 쓰다가 죽어 남은 임시 파일도 확인을 막지 않는다.
_OTHER_FILES = frozenset(
    {
        ".lock",
        TRADE_GATE_FILE,
        _TRADE_ROUNDS_FILE,
        *(name for file in (LEAKS_FILE, LEAKS_SUMMARY_FILE) for name in (file, f".{file}.tmp")),
    }
)


def candidate_id(experiment_ids: Sequence[str]) -> str:
    """후보 ID: 실험 하나면 그 ID, 여럿이면 이름순으로 줄바꿈으로 이은 것의 SHA-256.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    if isinstance(experiment_ids, str) or not isinstance(experiment_ids, Sequence):
        raise TypeError("experiment_ids must be a sequence of str")
    if not experiment_ids:
        raise ValueError("experiment_ids must not be empty")
    for item in experiment_ids:
        _require_hex(item, "experiment_ids")
    if len(set(experiment_ids)) != len(experiment_ids):
        raise ValueError("experiment_ids must not repeat")
    if len(experiment_ids) == 1:
        return experiment_ids[0]
    return hashlib.sha256("\n".join(sorted(experiment_ids)).encode()).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfirmationAttempt:
    """확인 하나의 기록. 돌리기 전에 앞의 값을 적고, 끝나면 결과를 적는다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    format_name: ClassVar[str] = _FORMAT
    required_keys: ClassVar[frozenset[str]] = _KEYS

    candidate_id: str
    settings_id: str
    criteria_version: int
    model_sha256: str
    early_data: Any
    delisted_sha256: str | None
    started_at: datetime
    passed: bool | None = None
    gates: Any = None
    error: str | None = None
    incumbent: Any = None
    finished_portfolio_confirmations: int | None = None

    def __post_init__(self) -> None:
        _require_hex(self.candidate_id, "candidate_id")
        _require_hex(self.model_sha256, "model_sha256")
        if self.delisted_sha256 is not None:
            _require_hex(self.delisted_sha256, "delisted_sha256")
        if not isinstance(self.settings_id, str) or not self.settings_id:
            raise TypeError("settings_id must be a non-empty str")
        if not isinstance(self.criteria_version, int) or isinstance(self.criteria_version, bool):
            raise TypeError(f"criteria_version must be int, got {type(self.criteria_version).__name__}")
        if self.criteria_version < 1:
            raise ValueError(f"criteria_version must be at least 1, got {self.criteria_version}")
        require_aware(self.started_at, "started_at")
        _require_json(self.early_data, "early_data")
        _require_json(self.gates, "gates")
        _require_json(self.incumbent, "incumbent")
        if self.passed is not None and not isinstance(self.passed, bool):
            raise TypeError(f"passed must be bool, got {type(self.passed).__name__}")
        if self.error is not None and not isinstance(self.error, str):
            raise TypeError(f"error must be str, got {type(self.error).__name__}")
        if (self.passed is None) is not (self.gates is None):
            raise ValueError("passed and gates must be given together")
        if self.passed is not None and self.error is not None:
            raise ValueError("error must not be given with a result")
        seen = self.finished_portfolio_confirmations
        if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int) or seen < 1):
            raise ValueError(f"finished_portfolio_confirmations must be a positive integer, got {seen!r}")

    @property
    def is_counted(self) -> bool:
        """확인의 한도와 횟수에 드는지. 1층의 기록은 늘 든다."""
        return True

    @property
    def quarter(self) -> str:
        """시작한 한국 날짜의 분기. 분기의 상한에 든다."""
        return quarter_of(self.started_at.astimezone(Market.KR.timezone).date())

    @property
    def is_finished(self) -> bool:
        """결과나 오류가 있으면 참."""
        return self.passed is not None or self.error is not None

    def to_document(self) -> dict[str, object]:
        """파일에 적는 JSON 값. 시도 33이 없으면 incumbent 키를 넣지 않는다(옛 기록과 같은 모양)."""
        document: dict[str, object] = {
            "format": self.format_name,
            "format_version": _FORMAT_VERSION,
            "candidate_id": self.candidate_id,
            "settings_id": self.settings_id,
            "criteria_version": self.criteria_version,
            "model_sha256": self.model_sha256,
            "early_data": self.early_data,
            "delisted_sha256": self.delisted_sha256,
            "started_at": self.started_at.isoformat(),
            "passed": self.passed,
            "gates": self.gates,
            "error": self.error,
        }
        if self.incumbent is not None:
            document["incumbent"] = self.incumbent
        if self.finished_portfolio_confirmations is not None:
            document["finished_portfolio_confirmations"] = self.finished_portfolio_confirmations
        return document

    @classmethod
    def from_document(cls, document: object) -> Self:
        """to_document의 값을 되돌린다. 모르는 키, 빠진 키, 틀린 값은 ValueError나 TypeError다."""
        known = cls.required_keys
        if not isinstance(document, dict) or not known <= document.keys() <= known | _OPTIONAL_KEYS:
            raise ValueError("confirmation record must have exactly the known keys")
        if document["format"] != cls.format_name or document["format_version"] != _FORMAT_VERSION:
            raise ValueError("unknown confirmation record format")
        started = document["started_at"]
        if not isinstance(started, str):
            raise TypeError("started_at must be text")
        return cls(
            candidate_id=document["candidate_id"],
            settings_id=document["settings_id"],
            criteria_version=document["criteria_version"],
            model_sha256=document["model_sha256"],
            early_data=document["early_data"],
            delisted_sha256=document["delisted_sha256"],
            started_at=datetime.fromisoformat(started),
            passed=document["passed"],
            gates=document["gates"],
            error=document["error"],
            incumbent=document.get("incumbent"),
            finished_portfolio_confirmations=document.get("finished_portfolio_confirmations"),
            **{name: document[name] for name in known - _KEYS},
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioConfirmationAttempt(ConfirmationAttempt):
    """2층 확인 하나의 기록. portfolio에 무엇을 신청했는지(종류, 이름, 전략, E 등)를 적는다.

    형식 이름이 달라, 두 층의 장부가 섞이면 읽을 수 없는 장부로 거절된다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    format_name: ClassVar[str] = _PORTFOLIO_FORMAT
    required_keys: ClassVar[frozenset[str]] = _KEYS | {"portfolio"}

    portfolio: Any = None

    def __post_init__(self) -> None:
        # slots를 쓰는 dataclass에서는 인자 없는 super()를 쓸 수 없다.
        ConfirmationAttempt.__post_init__(self)
        if not isinstance(self.portfolio, Mapping):
            raise TypeError(f"portfolio must be a mapping, got {type(self.portfolio).__name__}")
        _require_json(self.portfolio, "portfolio")
        if self.portfolio.get("kind") not in PORTFOLIO_KINDS:
            raise ValueError(f"portfolio kind must be one of {PORTFOLIO_KINDS}, got {self.portfolio.get('kind')!r}")

    @property
    def is_counted(self) -> bool:
        """확인이면 참, 12.6의 다시 보기면 거짓이다."""
        return self.portfolio["kind"] == "confirmation"

    def to_document(self) -> dict[str, object]:
        """파일에 적는 JSON 값."""
        return {**ConfirmationAttempt.to_document(self), "portfolio": dict(self.portfolio)}


class ConfirmationLedger:
    """후보마다 파일 하나로 확인을 적고 센다. 지우는 기능은 없다.

    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """

    def __init__(
        self,
        directory: str | os.PathLike[str],
        *,
        criteria: AcceptanceCriteria = CRITERIA,
        record: type[ConfirmationAttempt] = ConfirmationAttempt,
    ) -> None:
        if not isinstance(criteria, AcceptanceCriteria):
            raise TypeError(f"criteria must be AcceptanceCriteria, got {type(criteria).__name__}")
        self._directory = Path(directory)
        self._criteria = criteria
        self._record = record

    @property
    def directory(self) -> Path:
        """장부의 폴더."""
        return self._directory

    def begin(self, attempt: ConfirmationAttempt) -> None:
        """돌리기 전에 적는다. 같은 후보가 있거나 한도를 다 썼거나 장부가 깨졌으면 거부한다."""
        self._require_record(attempt)
        if attempt.is_finished:
            raise ValueError("attempt must not have a result yet")
        self._directory.mkdir(parents=True, exist_ok=True)
        with self.lock():
            self._require_room(attempt)
            self._write(attempt)

    def require_open(self, attempt: ConfirmationAttempt) -> None:
        """적지 않고, 지금 begin하면 거부될지만 본다. 오래 걸리는 준비 앞에서 쓴다."""
        if self._directory.is_dir():
            self._require_room(attempt)

    def require_known_files(self) -> None:
        """폴더에 장부의 기록, 믿는 쪽이 함께 두는 파일, 수익 폴더(안에는 기록 이름의 JSON만) 밖의 것이 있으면 ValueError."""
        if not self._directory.is_dir():
            return
        for path in self._directory.iterdir():
            if path.name in _OTHER_FILES and path.is_file():
                continue
            if path.name == "returns" and path.is_dir():
                for item in path.iterdir():
                    if not (item.is_file() and _is_record_name(item.name)):
                        raise ValueError(_unknown_file(item))
                continue
            if not (path.is_file() and _is_record_name(path.name)):
                raise ValueError(_unknown_file(path))

    def finish(self, attempt: ConfirmationAttempt) -> None:
        """시작한 기록에 결과를 적는다. 결과가 아닌 값은 시작할 때와 같아야 한다."""
        self._require_record(attempt)
        if not attempt.is_finished:
            raise ValueError("attempt must have a result or an error")
        path = self._path(attempt.candidate_id)
        with self.lock():
            if not path.exists():
                raise ValueError(f"candidate {attempt.candidate_id} was not started")
            started = self._read(path)
            if started.is_finished:
                raise ValueError(f"candidate {attempt.candidate_id} is already finished")
            if replace(attempt, passed=None, gates=None, error=None) != started:
                raise ValueError("only the result may change when finishing")
            self._write(attempt)

    def count(self) -> int:
        """읽을 수 없는 파일과 멈춘 확인까지 넣은 전체 횟수. 세지 않는 기록(다시 보기)만 뺀다."""
        return sum(self._counts(path) for path in self._files())

    @property
    def is_empty(self) -> bool:
        """기록 파일이 하나도 없으면 참."""
        return not self._files()

    def attempts(self) -> tuple[ConfirmationAttempt, ...]:
        """모든 확인을 시작한 순서로 돌려준다. 읽을 수 없는 파일이 있으면 StorageError다."""
        return tuple(sorted((self._read(path) for path in self._files()), key=lambda item: item.started_at))

    def _require_room(self, attempt: ConfirmationAttempt) -> None:
        # 깨진 파일을 건너뛰고 세면 한도를 넘을 수 있다. 장부 전체를 거절한다.
        found = self.attempts()
        if any(item.candidate_id == attempt.candidate_id for item in found):
            raise ConfirmationAlreadyUsedError(f"candidate {attempt.candidate_id} was already confirmed")
        if not attempt.is_counted:
            return
        found = tuple(item for item in found if item.is_counted)
        if len(found) >= self._criteria.confirmations_total:
            raise ConfirmationLimitError(
                f"{len(found)} confirmations were already made, the limit is {self._criteria.confirmations_total}"
            )
        in_quarter = sum(item.quarter == attempt.quarter for item in found)
        if in_quarter >= self._criteria.confirmations_per_quarter:
            raise ConfirmationLimitError(
                f"{in_quarter} confirmations were already made in {attempt.quarter}, "
                f"the limit is {self._criteria.confirmations_per_quarter}"
            )

    @contextmanager
    def lock(self) -> Iterator[None]:
        """세기와 적기 사이에 다른 프로세스가 적지 못하게 한다. 프로세스가 죽으면 저절로 풀린다."""
        with (self._directory / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _files(self) -> list[Path]:
        return sorted(path for path in self._directory.glob("*.json") if path.name not in _OTHER_FILES)

    def _path(self, candidate: str) -> Path:
        return self._directory / f"{candidate}.json"

    def _write(self, attempt: ConfirmationAttempt) -> None:
        text = json.dumps(attempt.to_document(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        path = self._path(attempt.candidate_id)
        write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))

    def _require_record(self, attempt: object) -> None:
        if type(attempt) is not self._record:
            raise TypeError(f"attempt must be {self._record.__name__}, got {type(attempt).__name__}")

    def _counts(self, path: Path) -> bool:
        try:
            return self._read(path).is_counted
        except StorageError:
            return True

    def _read(self, path: Path) -> ConfirmationAttempt:
        try:
            attempt = self._record.from_document(json.loads(path.read_text(encoding="utf-8")))
        # 너무 깊게 겹친 JSON은 RecursionError로 끝나므로 깨진 파일로 센다.
        except (OSError, ValueError, TypeError, RecursionError) as error:
            raise StorageError(f"cannot read the confirmation record {path}: {error}") from error
        if path.stem != attempt.candidate_id:
            raise StorageError(f"the confirmation record {path} names another candidate")
        return attempt


def read_passed_portfolio(
    directory: str | os.PathLike[str], candidate: str, *, criteria: AcceptanceCriteria
) -> PortfolioConfirmationAttempt:
    """2층 확인 장부에서 지금 판으로 통과한 확인을 읽는다. 없거나 통과하지 못했거나 다시 보기거나 옛 판이면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    found = _read_passed(directory, candidate, criteria=criteria, record=PortfolioConfirmationAttempt, layer=2)
    assert isinstance(found, PortfolioConfirmationAttempt)
    return found


def read_passed_prediction(
    directory: str | os.PathLike[str], candidate: str, *, criteria: AcceptanceCriteria
) -> ConfirmationAttempt:
    """1층 확인 장부에서 지금 판으로 통과한 확인을 읽는다. 없거나 통과하지 못했거나 옛 판이면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    return _read_passed(directory, candidate, criteria=criteria, record=ConfirmationAttempt, layer=1)


def _read_passed(
    directory: str | os.PathLike[str],
    candidate: str,
    *,
    criteria: AcceptanceCriteria,
    record: type[ConfirmationAttempt],
    layer: int,
) -> ConfirmationAttempt:
    records = ConfirmationLedger(directory, record=record).attempts()
    found = next((item for item in records if item.candidate_id == candidate), None)
    if found is None:
        raise ValueError(f"the layer {layer} confirmation ledger has no candidate {candidate}")
    if not found.passed or not found.is_counted:
        raise ValueError(f"candidate {candidate} did not pass its confirmation")
    if found.criteria_version != criteria.version:
        raise ValueError(
            f"candidate {candidate} passed criteria version {found.criteria_version}, not {criteria.version}"
        )
    return found


def _unknown_file(path: Path) -> str:
    if path.name.endswith(".tmp"):
        return (
            f"a write in the confirmation folder was interrupted and left {path}; make sure no confirm is "
            "running, then delete it (never rename it into a record)"
        )
    return f"unknown file in the confirmation folder: {path}"


def _is_record_name(name: str) -> bool:
    return name.endswith(".json") and _HEX64.fullmatch(name[: -len(".json")]) is not None


def _require_hex(value: object, name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not _HEX64.fullmatch(value):
        raise ValueError(f"{name} must be 64 hex digits, got {value!r}")


def _require_json(value: object, name: str) -> None:
    if value is None or isinstance(value, bool | str):
        return
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{name} must hold finite numbers")
        return
    if isinstance(value, list):
        for item in value:
            _require_json(item, name)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{name} keys must be str")
            _require_json(item, name)
        return
    raise TypeError(f"{name} must be a JSON value, got {type(value).__name__}")
