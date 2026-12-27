"""홀드아웃 구간의 잠금 평가와 시도 장부.

@doc: knowledge/semantic/design/Backtest.md#7-홀드아웃-잠금
"""

import copyreg
import dataclasses
import fcntl
import json
import multiprocessing
import os
import pickle
import re
import threading
from bisect import bisect_left
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from multiprocessing.connection import Connection
from pathlib import Path
from types import MappingProxyType

from roboframework.market import Market, require_aware
from roboframework.models import ExperimentModel, load_experiment_model
from roboframework.storage.files import StorageError, write_atomically

from .gate_measure import (
    NULL_SCALE_COUNT,
    GateMeasure,
    estimate_null_scale,
    future_returns,
    measure_table,
)
from .market_data import DailyMarketData, PastMarketData
from .metrics import PerformanceMetrics
from .predictions import PredictionTable, predict_days, refuse_tool_columns
from .research import ResearchSettings
from .runner import BacktestResult, run_tranches
from .splits import HoldoutSplit, quarter_of, require_length, split_holdout
from .validation import make_schedule, make_strategies, require_fitting_gap

_VERSION = 2
# 날마다의 수익 파일을 두는, 장부 폴더 안의 폴더 이름.
# @doc: knowledge/semantic/design/Backtest.md#74-관문의-값으로-판정하기
RETURNS_FOLDER = "returns"
# 날마다의 수익 파일의 형식 판.
_RETURNS_VERSION = 1
# 결과의 읽기 전용 매핑을 프로세스 사이로 넘기려면 dict로 바꿔 보내고 되돌려야 한다.


def _read_only(values: dict) -> MappingProxyType:
    return MappingProxyType(values)


copyreg.pickle(MappingProxyType, lambda mapping: (_read_only, (dict(mapping),)))
# 파일 경로로 쓰므로 형식을 검사한다.
_EXPERIMENT_ID = re.compile(r"[0-9a-f]{64}")


class HoldoutAlreadyUsedError(Exception):
    """이 분기에 이미 잠금 평가를 시도한 실험이다.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """


class HoldoutLimitError(Exception):
    """이 분기의 잠금 평가 횟수를 모두 썼다.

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

    experiment_id: str
    model_name: str
    model_version: str
    split: HoldoutSplit
    started_at: datetime
    passed: bool | None = None
    metrics: PerformanceMetrics | None = None
    error: str | None = None
    measures: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        for name in ("experiment_id", "model_name", "model_version"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be str, got {type(getattr(self, name)).__name__}")
        if not _EXPERIMENT_ID.fullmatch(self.experiment_id):
            raise ValueError(f"experiment_id must be 64 hex digits, got {self.experiment_id!r}")
        if not isinstance(self.split, HoldoutSplit):
            raise TypeError(f"split must be HoldoutSplit, got {type(self.split).__name__}")
        require_aware(self.started_at, "started_at")
        if self.passed is not None and not isinstance(self.passed, bool):
            raise TypeError(f"passed must be bool, got {type(self.passed).__name__}")
        if (self.passed is None) is not (self.metrics is None):
            raise ValueError("passed and metrics must be given together")
        if self.passed is not None and self.error is not None:
            raise ValueError("error must not be given with a result")
        if self.measures is not None:
            if self.passed is None:
                raise ValueError("measures must be given with a result")
            if not isinstance(self.measures, Mapping):
                raise TypeError(f"measures must be a mapping, got {type(self.measures).__name__}")
            json.dumps(dict(self.measures), allow_nan=False)

    @property
    def quarter(self) -> str:
        """시도를 시작한 한국 날짜의 분기. 이 분기의 상한에 든다."""
        return quarter_of(_korean_day(self.started_at))

    @property
    def is_finished(self) -> bool:
        """평가했거나 실패했으면 참."""
        return self.passed is not None or self.error is not None


class HoldoutLedger:
    """분기와 실험마다 파일 하나로 잠금 평가의 시도를 남긴다.

    @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
    """

    def __init__(self, directory: str | os.PathLike[str], *, limit: int) -> None:
        require_length(limit, "limit")
        self._directory = Path(directory)
        self._limit = limit

    def begin(self, attempt: HoldoutAttempt) -> None:
        """시도를 적는다. 이 분기에 같은 실험이 있거나 상한을 다 썼으면 거부한다."""
        if attempt.is_finished:
            raise ValueError("attempt must not have a result yet")
        path = self._path(attempt)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock():
            self._require_room(path, attempt)
            self._write(path, attempt)

    def require_open(self, attempt: HoldoutAttempt) -> None:
        """적지 않고, 지금 begin하면 거부될지만 본다. 오래 걸리는 준비 앞에서 쓴다.

        @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
        """
        path = self._path(attempt)
        if path.parent.is_dir():
            self._require_room(path, attempt)

    def _require_room(self, path: Path, attempt: HoldoutAttempt) -> None:
        if path.exists():
            raise HoldoutAlreadyUsedError(
                f"experiment {attempt.experiment_id} was already evaluated "
                f"on the holdout in {attempt.quarter}"
            )
        used = len(list(path.parent.glob("*.json")))
        if used >= self._limit:
            raise HoldoutLimitError(
                f"{used} holdout evaluations were already made in {attempt.quarter}, "
                f"the limit is {self._limit}"
            )

    def finish(self, attempt: HoldoutAttempt) -> None:
        """시작한 시도에 결과를 적는다."""
        if not attempt.is_finished:
            raise ValueError("attempt must have a result or an error")
        path = self._path(attempt)
        if not path.exists():
            raise ValueError(f"experiment {attempt.experiment_id} was not started")
        if _read(path).is_finished:
            raise ValueError(f"experiment {attempt.experiment_id} is already finished")
        self._write(path, attempt)

    def count(self) -> int:
        """실패하거나 멈춘 시도까지 넣은 전체 시도 횟수."""
        return len(self._files())

    def attempts(self) -> tuple[HoldoutAttempt, ...]:
        """모든 시도를 시작한 순서로 돌려준다."""
        return tuple(
            sorted((_read(path) for path in self._files()), key=lambda item: item.started_at)
        )

    def find(self, experiment_id: str) -> tuple[HoldoutAttempt, ...]:
        """이 ID의 모든 분기의 시도를 시작한 순서로 준다. 읽을 수 없으면 StorageError다.

        @doc: knowledge/semantic/design/Backtest.md#71-시도-장부
        """
        found = (_read(path) for path in self._directory.glob(f"*/{experiment_id}.json"))
        return tuple(sorted(found, key=lambda item: item.started_at))

    def readable_attempts(self) -> tuple[tuple[HoldoutAttempt, ...], int]:
        """읽을 수 있는 시도를 시작한 순서로, 읽을 수 없는 파일의 수와 함께 준다. 보기만 하는 쪽이 쓴다."""
        found = []
        broken = 0
        for path in self._files():
            try:
                found.append(_read(path))
            except Exception:  # noqa: BLE001 - 깨진 파일 하나가 나머지를 가리지 않게 세기만 한다
                broken += 1
        return tuple(sorted(found, key=lambda item: item.started_at)), broken

    @contextmanager
    def _lock(self) -> Iterator[None]:
        # 세기와 적기 사이에 다른 프로세스가 적으면 상한을 넘을 수 있다. 프로세스가 죽으면
        # 잠금은 저절로 풀린다.
        with (self._directory / ".lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _files(self) -> list[Path]:
        return sorted(self._directory.glob("*/*.json"))

    def returns_path(self, attempt: HoldoutAttempt) -> Path:
        """그 시도의 날마다의 수익 파일. 분기 폴더 안의 returns 폴더라 시도의 수에 들지 않는다.

        @doc: knowledge/semantic/design/Backtest.md#74-관문의-값으로-판정하기
        """
        return self._directory / attempt.quarter / RETURNS_FOLDER / f"{attempt.experiment_id}.json"

    def _path(self, attempt: HoldoutAttempt) -> Path:
        return self._directory / attempt.quarter / f"{attempt.experiment_id}.json"

    @staticmethod
    def _write(path: Path, attempt: HoldoutAttempt) -> None:
        text = _to_json(attempt)
        write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldoutVerdict:
    """진화가 받는 잠금 평가의 결과: 합격 여부, 요약 지표, 전체 시도 횟수.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    passed: bool
    metrics: PerformanceMetrics
    attempt_count: int


class HoldoutEvaluator:
    """열린 구간의 시세와, 실험마다 분기에 한 번뿐인 잠금 평가를 준다.

    @doc: knowledge/semantic/design/Backtest.md#72-잠금-평가
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        judge: Callable[[PerformanceMetrics], bool],
        report: Callable[[HoldoutAttempt, BacktestResult], None],
        clock: Callable[[], datetime] | None = None,
        load_data: Callable[[], DailyMarketData] | None = None,
        judge_measure: Callable[[GateMeasure], tuple[bool, Mapping[str, object]]] | None = None,
    ) -> None:
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if not callable(judge):
            raise TypeError("judge must be callable")
        if not callable(report):
            raise TypeError("report must be callable")
        if judge_measure is not None and not callable(judge_measure):
            raise TypeError("judge_measure must be callable")
        self._judge_measure = judge_measure
        if load_data is not None:
            if not callable(load_data):
                raise TypeError("load_data must be callable")
            # 새 프로세스로 넘기지 못하면 시도를 적은 뒤에야 알게 되어 기회 하나를 잃는다.
            try:
                pickle.dumps(load_data)
            except Exception as error:
                raise TypeError(f"load_data must be picklable: {error}") from error
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))
        # 부르는 쪽이 지난 분기의 경계를 주어 그 분기의 상한을 피하지 못하게 직접 정한다.
        today = _korean_day(require_aware(self._clock(), "clock"))
        self._quarter = quarter_of(today)
        self._split = split_holdout(
            data.trading_days(), as_of=today, gap_days=settings.gap_days
        )
        self._data = data
        self._settings = settings
        self._ledger = HoldoutLedger(directory, limit=settings.holdout_limit)
        self._open_data = PastMarketData(data, self._split.open_end)
        self._judge = judge
        self._report = report

    @property
    def open_data(self) -> PastMarketData:
        """진화가 볼 수 있는 구간의 시세."""
        return self._open_data

    def evaluate(self, folder: str | os.PathLike[str]) -> HoldoutVerdict:
        """저장한 실험 모델을 홀드아웃에서 한 번 실행해 합격 여부와 요약 지표만 돌려준다."""
        # 폴더나 모델이 틀려 실패하면 한 번뿐인 기회를 잃으므로 시도를 적기 전에 검사한다.
        model = load_experiment_model(folder)
        self._require_usable(model)
        started = HoldoutAttempt(
            experiment_id=model.experiment.id,
            model_name=model.manifest.name,
            model_version=model.manifest.version,
            split=self._split,
            started_at=self._clock(),
        )
        if self._load_data is not None:
            # 새 프로세스에서 다시 읽으므로 이 프로세스에는 모델을 남기지 않는다.
            del model
        if started.quarter != self._quarter:
            raise ValueError(f"the holdout of {self._quarter} is over; make a new evaluator")
        # 실행하다 멈춰도 다시 평가하지 못하게 시도를 먼저 적는다.
        self._ledger.begin(started)
        outcome: tuple[BacktestResult, bool] | None = None
        values: Mapping[str, object] | None = None
        interrupted = False
        measuring = self._judge_measure is not None
        try:
            found = (
                self._backtest_in_process(folder, measuring)
                if self._load_data is not None
                else _backtest(self._data, self._settings, self._split, model, measuring)
            )
            if isinstance(found, GateMeasure):
                values = self._decide_measure(found)
                # 판정의 값을 장부에 적기 전에 날마다의 수익을 남긴다. 그 사이에 죽으면 장부의 시도는
                # 끝나지 않은 채 남고(한 번으로 센다), 관문 5는 이 파일로만 잰다.
                write_returns(self._ledger.returns_path(started), found)
                outcome = found.backtest, bool(values["passed"])
            else:
                outcome = found, self._decide(found)
        except KeyboardInterrupt:
            interrupted = True
        except _ProcessFailure as error:
            failure = error.text
        except BaseException as error:
            # 모델은 SystemExit 같은 예외에도 잠긴 시세를 담아 낼 수 있다.
            failure = _describe(error)
        # except 밖에서 내야 원래 예외가 __context__로 따라가지 않는다.
        if interrupted:
            raise KeyboardInterrupt
        if outcome is None:
            self._ledger.finish(dataclasses.replace(started, error=failure))
            raise HoldoutEvaluationError(
                f"holdout evaluation of {started.experiment_id} failed; see the ledger"
            )
        result, passed = outcome
        measures = None if values is None else values["measures"]
        finished = dataclasses.replace(started, passed=passed, metrics=result.metrics, measures=measures)
        self._ledger.finish(finished)
        self._report(finished, result)
        return HoldoutVerdict(
            passed=passed, metrics=result.metrics, attempt_count=self._ledger.count()
        )

    def _require_usable(self, model: ExperimentModel) -> None:
        refuse_tool_columns(model.experiment, "for the locked test")
        if not model.experiment.is_tradable:
            raise ValueError("the experiment predicts something that cannot be traded")
        require_fitting_gap(model.experiment, self._settings)
        self._settings.require_calibration_choice(model.experiment)
        period = model.manifest.training_period
        if period is None:
            raise ValueError("the model does not say when it was trained")
        # 설명서의 기간은 끝을 포함하지 않으므로 마지막 학습일은 하루 앞이다.
        last_day = _korean_day(period.end) - timedelta(days=1)
        if last_day > self._split.open_end:
            raise ValueError(
                f"the model was trained until {last_day}, after the open period "
                f"ends on {self._split.open_end}"
            )

    def _decide_measure(self, measure: GateMeasure) -> dict[str, object]:
        judge = self._judge_measure
        assert judge is not None
        passed, measures = judge(measure)
        if not isinstance(passed, bool):
            raise TypeError(f"judge_measure must return bool first, got {type(passed).__name__}")
        if not isinstance(measures, Mapping):
            raise TypeError("judge_measure must return a mapping of values second")
        return {"passed": passed, "measures": dict(measures)}

    def _decide(self, result: BacktestResult) -> bool:
        passed = self._judge(result.metrics)
        if not isinstance(passed, bool):
            raise TypeError(f"judge must return bool, got {type(passed).__name__}")
        return passed

    def _backtest_in_process(self, folder: str | os.PathLike[str], measuring: bool) -> BacktestResult | GateMeasure:
        """새 프로세스에서 시세와 모델을 읽어 백테스트한다. 오류나 죽음은 _ProcessFailure다."""
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(
            target=_evaluate_in_process,
            args=(sender, self._load_data, self._settings.to_json(), self._split, os.fspath(folder), measuring),
        )
        try:
            process.start()
            # 이쪽의 것을 닫아야, 프로세스가 말없이 죽었을 때 기다리지 않고 끝을 안다.
            sender.close()
            try:
                kind, value = receiver.recv()
            except EOFError:
                process.join()
                raise _ProcessFailure(
                    f"the evaluation process ended without a result, exit code {process.exitcode}"
                ) from None
            process.join()
        except KeyboardInterrupt:
            process.terminate()
            raise
        finally:
            receiver.close()
        if kind != "result":
            raise _ProcessFailure(value)
        return value


class _ProcessFailure(Exception):
    """새 프로세스의 평가가 오류를 냈거나 죽었다. 글은 그 프로세스가 적은 것이다."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def _evaluate_in_process(
    sender: Connection,
    load_data: Callable[[], DailyMarketData],
    settings: str,
    split: HoldoutSplit,
    folder: str,
    measuring: bool = False,
) -> None:
    """새 프로세스에서 시세와 모델을 읽어 홀드아웃을 백테스트하고 결과나 오류의 글을 보낸다."""
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        model = load_experiment_model(folder)
        result = _backtest(load_data(), ResearchSettings.from_json(settings), split, model, measuring)
        message: tuple[str, object] = ("result", result)
    except BaseException as error:
        # 모델은 SystemExit 같은 예외에도 잠긴 시세를 담아 낼 수 있어 글로만 보낸다.
        message = ("error", _describe(error))
    sender.send(message)


def _exit_with_parent() -> None:
    """부른 쪽이 끝나면 이 프로세스도 끝낸다."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _backtest(
    data: DailyMarketData,
    settings: ResearchSettings,
    split: HoldoutSplit,
    model: ExperimentModel,
    measuring: bool = False,
) -> BacktestResult | GateMeasure:
    """홀드아웃의 날을 다 예측해 표에 적은 뒤 그 표로 백테스트한다. measuring이면 관문의 값을 잰다."""
    experiment = model.experiment
    visible = PastMarketData(data, split.holdout_end)
    trading_days = visible.trading_days()
    start = bisect_left(trading_days, split.holdout_start)
    days = [
        *make_schedule(experiment.horizon_days, settings).choice_days(
            trading_days[:start]
        ),
        *trading_days[start:],
    ]
    table = PredictionTable(
        prediction_name=experiment.prediction_name,
        days={
            day: item.predictions
            for day, item in predict_days(model, visible, days).items()
        },
    )
    if measuring:
        # 정답도 홀드아웃의 마지막 날 안에서만 잰다. 그 뒤(이번 분기)는 아무도 보지 않은 날이다.
        returns = future_returns(
            visible, experiment, table, start=split.holdout_start, end=split.holdout_end, answer_end=split.holdout_end
        )
        return measure_table(
            visible,
            table,
            horizon_days=experiment.horizon_days,
            settings=settings,
            start=split.holdout_start,
            end=split.holdout_end,
            returns=returns,
            null_scale=estimate_null_scale(table, returns, lag=2 * experiment.answer_days, count=NULL_SCALE_COUNT),
        )
    return run_tranches(
        data=visible,
        strategies=make_strategies(table, experiment.horizon_days, settings),
        start=split.holdout_start,
        end=split.holdout_end,
        initial_cash=settings.initial_cash,
        cost_model=settings.cost_model,
        skip_threshold=settings.skip_threshold,
        annualization=settings.annualization,
        fill=settings.fills()[0],
    )


def _korean_day(moment: datetime) -> date:
    return moment.astimezone(Market.KR.timezone).date()


def _describe(error: BaseException) -> str:
    try:
        text = f"{type(error).__name__}: {error}"
    except BaseException:
        # 모델이 만든 예외는 글로 바꾸다가 또 실패할 수 있다.
        text = type(error).__name__
    # UTF-8로 쓸 수 없는 글자가 있으면 장부를 쓰다가 메시지가 밖으로 나간다.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _to_json(attempt: HoldoutAttempt) -> str:
    split = dataclasses.asdict(attempt.split)
    content = {
        "version": _VERSION,
        "experiment_id": attempt.experiment_id,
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
    # 관문의 값이 없는 시도는 앞과 바이트까지 같게 쓴다.
    if attempt.measures is not None:
        content["measures"] = dict(attempt.measures)
    return json.dumps(content, ensure_ascii=False, indent=1)


def _read(path: Path) -> HoldoutAttempt:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["version"] != _VERSION:
            raise ValueError(f"unknown version {content['version']}")
        metrics = content["metrics"]
        return HoldoutAttempt(
            experiment_id=content["experiment_id"],
            model_name=content["model_name"],
            model_version=content["model_version"],
            split=_split_from_json(content["split"]),
            started_at=datetime.fromisoformat(content["started_at"]),
            passed=content["passed"],
            metrics=None if metrics is None else PerformanceMetrics(**metrics),
            error=content["error"],
            measures=content.get("measures"),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def _split_from_json(item: Mapping[str, object]) -> HoldoutSplit:
    return HoldoutSplit(
        **{
            name: value if name == "gap_days" else date.fromisoformat(value)
            for name, value in item.items()
        }
    )


def write_returns(path: Path, measure: GateMeasure) -> None:
    """관문의 값을 잰 실행의 날마다의 수익을 원자적으로 적는다. 있으면 거부한다(다시 쓰지 않음).

    @doc: knowledge/semantic/design/Backtest.md#74-관문의-값으로-판정하기
    """
    if path.exists():
        raise ValueError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"version": _RETURNS_VERSION, **measure.returns_document()}, allow_nan=False)
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def read_returns(path: Path) -> dict[str, object] | None:
    """write_returns의 파일을 읽는다. 없으면 None, 깨졌으면 StorageError다.

    @doc: knowledge/semantic/design/Backtest.md#74-관문의-값으로-판정하기
    """
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error
    try:
        if content["version"] != _RETURNS_VERSION:
            raise ValueError(f"unknown version {content['version']}")
        seeds = [{date.fromisoformat(day): float(value) for day, value in seed.items()} for seed in content["seed_returns"]]
        benchmark = {date.fromisoformat(day): float(value) for day, value in content["benchmark"].items()}
        costs = [float(value) for value in content["annual_costs"]]
        if not seeds or len(costs) != len(seeds) or any(seed.keys() != benchmark.keys() for seed in seeds):
            raise ValueError("seeds, costs and benchmark do not match")
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error
    return {
        "start": content["start"],
        "end": content["end"],
        "seed_returns": seeds,
        "benchmark": benchmark,
        "annual_costs": costs,
    }
