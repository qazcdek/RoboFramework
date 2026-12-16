"""홀드아웃 구간의 잠금 평가와 시도 장부.

@doc: knowledge/semantic/design/Backtest.md#7-홀드아웃-잠금
"""

import dataclasses
import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from roboframework.allocation import CostModel
from roboframework.market import require_aware
from roboframework.storage.files import StorageError, write_atomically

from .market_data import DailyMarketData, PastMarketData
from .metrics import PerformanceMetrics
from .runner import BacktestResult, Strategy, require_run_settings, run_backtest
from .splits import HoldoutSplit

_VERSION = 1
# 투자 모델 설명서의 이름·버전과 같은 형식이다. 파일 경로로 쓰므로 여기서도 검사한다.
_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
_NUMBER = r"(0|[1-9][0-9]*)"
_VERSION_PATTERN = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}")


class HoldoutAlreadyUsedError(Exception):
    """이미 잠금 평가를 시도한 모델 버전이다.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """


class HoldoutEvaluationError(Exception):
    """잠금 평가가 실패했다. 잠긴 시세가 새지 않게 원래 오류를 담지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldoutAttempt:
    """잠금 평가 시도 하나의 기록.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """

    model_name: str
    model_version: str
    split: HoldoutSplit
    started_at: datetime
    passed: bool | None = None
    metrics: PerformanceMetrics | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        _require_model(self.model_name, self.model_version)
        if not isinstance(self.split, HoldoutSplit):
            raise TypeError(f"split must be HoldoutSplit, got {type(self.split).__name__}")
        require_aware(self.started_at, "started_at")
        if self.passed is not None and not isinstance(self.passed, bool):
            raise TypeError(f"passed must be bool, got {type(self.passed).__name__}")
        if (self.passed is None) is not (self.metrics is None):
            raise ValueError("passed and metrics must be given together")
        if self.passed is not None and self.error is not None:
            raise ValueError("error must not be given with a result")

    @property
    def is_finished(self) -> bool:
        """평가했거나 실패했으면 참."""
        return self.passed is not None or self.error is not None


class HoldoutLedger:
    """모델 버전마다 파일 하나로 잠금 평가의 시도를 남긴다.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    def begin(
        self, model_name: str, model_version: str, split: HoldoutSplit, started_at: datetime
    ) -> None:
        """시도를 적는다. 같은 모델 버전이 이미 있으면 HoldoutAlreadyUsedError."""
        attempt = HoldoutAttempt(
            model_name=model_name, model_version=model_version, split=split, started_at=started_at
        )
        path = self._path(model_name, model_version)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # 확인과 만들기를 한 번에 해야 두 프로세스가 같은 버전을 함께 시작하지 못한다.
            with path.open("x", encoding="utf-8") as handle:
                handle.write(_to_json(attempt))
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            raise HoldoutAlreadyUsedError(
                f"{model_name} {model_version} was already evaluated on the holdout"
            ) from None

    def finish(self, attempt: HoldoutAttempt) -> None:
        """시작한 시도에 결과를 적는다."""
        if not attempt.is_finished:
            raise ValueError("attempt must have a result or an error")
        path = self._path(attempt.model_name, attempt.model_version)
        if not path.exists():
            raise ValueError(f"{attempt.model_name} {attempt.model_version} was not started")
        if _read(path).is_finished:
            raise ValueError(f"{attempt.model_name} {attempt.model_version} is already finished")
        text = _to_json(attempt)
        write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))

    def count(self) -> int:
        """실패하거나 멈춘 시도까지 넣은 전체 시도 횟수."""
        return len(self._files())

    def attempts(self) -> tuple[HoldoutAttempt, ...]:
        """모든 시도를 시작한 순서로 돌려준다."""
        return tuple(
            sorted((_read(path) for path in self._files()), key=lambda item: item.started_at)
        )

    def _files(self) -> list[Path]:
        return sorted(self._directory.glob("*/*.json"))

    def _path(self, model_name: str, model_version: str) -> Path:
        return self._directory / model_name / f"{model_version}.json"


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldoutVerdict:
    """진화가 받는 잠금 평가의 결과: 합격 여부, 요약 지표, 전체 시도 횟수.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    passed: bool
    metrics: PerformanceMetrics
    attempt_count: int


class HoldoutEvaluator:
    """열린 구간의 시세와, 모델 버전마다 한 번뿐인 잠금 평가를 준다.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        split: HoldoutSplit,
        ledger: HoldoutLedger,
        initial_cash: Decimal,
        cost_model: CostModel,
        judge: Callable[[PerformanceMetrics], bool],
        report: Callable[[HoldoutAttempt, BacktestResult], None],
        skip_threshold: Decimal = Decimal("0.005"),
        annualization: int = 252,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(split, HoldoutSplit):
            raise TypeError(f"split must be HoldoutSplit, got {type(split).__name__}")
        if not isinstance(ledger, HoldoutLedger):
            raise TypeError(f"ledger must be HoldoutLedger, got {type(ledger).__name__}")
        if not callable(judge):
            raise TypeError("judge must be callable")
        if not callable(report):
            raise TypeError("report must be callable")
        # 설정이 틀려 실패하면 모델이 한 번뿐인 기회를 잃으므로 시도를 적기 전에 검사한다.
        require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
        days = PastMarketData(data, split.holdout_end).trading_days()
        if not {split.open_start, split.open_end, split.holdout_start, split.holdout_end} <= {
            *days
        }:
            raise ValueError("split days must be trading days of data")
        self._open_data = PastMarketData(data, split.open_end)
        self._data = data
        self._split = split
        self._ledger = ledger
        self._judge = judge
        self._settings = {
            "initial_cash": initial_cash,
            "cost_model": cost_model,
            "skip_threshold": skip_threshold,
            "annualization": annualization,
        }
        self._report = report
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def open_data(self) -> PastMarketData:
        """진화가 볼 수 있는 구간의 시세."""
        return self._open_data

    def evaluate(self, model_name: str, model_version: str, strategy: Strategy) -> HoldoutVerdict:
        """홀드아웃 구간을 한 번 실행해 합격 여부와 요약 지표만 돌려준다."""
        if not isinstance(strategy, Strategy):
            raise TypeError(f"strategy must be Strategy, got {type(strategy).__name__}")
        started = HoldoutAttempt(
            model_name=model_name,
            model_version=model_version,
            split=self._split,
            started_at=self._clock(),
        )
        # 실행하다 멈춰도 다시 평가하지 못하게 시도를 먼저 적는다.
        self._ledger.begin(model_name, model_version, self._split, started.started_at)
        outcome: tuple[BacktestResult, bool] | None = None
        interrupted = False
        try:
            outcome = self._run(strategy)
        except KeyboardInterrupt:
            interrupted = True
        except BaseException as error:
            # 전략은 SystemExit 같은 예외에도 잠긴 시세를 담아 낼 수 있다.
            failure = _describe(error)
        # except 밖에서 내야 원래 예외가 __context__로 따라가지 않는다.
        if interrupted:
            raise KeyboardInterrupt
        if outcome is None:
            self._ledger.finish(dataclasses.replace(started, error=failure))
            raise HoldoutEvaluationError(
                f"holdout evaluation of {model_name} {model_version} failed; see the ledger"
            )
        result, passed = outcome
        finished = dataclasses.replace(started, passed=passed, metrics=result.metrics)
        self._ledger.finish(finished)
        self._report(finished, result)
        return HoldoutVerdict(
            passed=passed, metrics=result.metrics, attempt_count=self._ledger.count()
        )

    def _run(self, strategy: Strategy) -> tuple[BacktestResult, bool]:
        result = run_backtest(
            data=self._data,
            strategy=strategy,
            start=self._split.holdout_start,
            end=self._split.holdout_end,
            **self._settings,
        )
        passed = self._judge(result.metrics)
        if not isinstance(passed, bool):
            raise TypeError(f"judge must return bool, got {type(passed).__name__}")
        return result, passed


def _describe(error: BaseException) -> str:
    try:
        text = f"{type(error).__name__}: {error}"
    except BaseException:
        # 전략이 만든 예외는 글로 바꾸다가 또 실패할 수 있다.
        text = type(error).__name__
    # UTF-8로 쓸 수 없는 글자가 있으면 장부를 쓰다가 메시지가 밖으로 나간다.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _require_model(model_name: object, model_version: object) -> None:
    for value, name, pattern in (
        (model_name, "model_name", _NAME_PATTERN),
        (model_version, "model_version", _VERSION_PATTERN),
    ):
        if not isinstance(value, str):
            raise TypeError(f"{name} must be str, got {type(value).__name__}")
        if not pattern.fullmatch(value):
            raise ValueError(f"{name} must match {pattern.pattern}, got {value!r}")


def _to_json(attempt: HoldoutAttempt) -> str:
    split = dataclasses.asdict(attempt.split)
    content = {
        "version": _VERSION,
        "model_name": attempt.model_name,
        "model_version": attempt.model_version,
        "split": {
            name: value.isoformat() if isinstance(value, date) else value
            for name, value in split.items()
        },
        "started_at": attempt.started_at.astimezone(UTC).isoformat(),
        "passed": attempt.passed,
        "metrics": None if attempt.metrics is None else dataclasses.asdict(attempt.metrics),
        "error": attempt.error,
    }
    return json.dumps(content, ensure_ascii=False, indent=1)


def _read(path: Path) -> HoldoutAttempt:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["version"] != _VERSION:
            raise ValueError(f"unknown version {content['version']}")
        metrics = content["metrics"]
        return HoldoutAttempt(
            model_name=content["model_name"],
            model_version=content["model_version"],
            split=_split_from_json(content["split"]),
            started_at=datetime.fromisoformat(content["started_at"]),
            passed=content["passed"],
            metrics=None if metrics is None else PerformanceMetrics(**metrics),
            error=content["error"],
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def _split_from_json(item: Mapping[str, object]) -> HoldoutSplit:
    return HoldoutSplit(
        **{
            name: value if name == "gap_days" else date.fromisoformat(value)
            for name, value in item.items()
        }
    )
