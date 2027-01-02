"""운용할 정책을 밤에 나눠 배우기: 선택, 이어도 되는지의 기록, 묶음마다 남기는 예측, 씨앗마다의 프로세스.

@doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
"""

import ctypes
import hashlib
import json
import multiprocessing
import os
import signal
import sys
import threading
from bisect import bisect_left
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib import metadata
from multiprocessing.connection import Connection, wait
from pathlib import Path
from time import monotonic
from typing import Any

from roboframework.backtest import (
    DailyMarketData,
    EARLY_TEST_START,
    EarlyDataError,
    ForwardPredictions,
    MissingIndexError,
    MissingMarketDataError,
    PastMarketData,
    PredictionTable,
    TrainingRound,
    predict_forward,
)
from roboframework.backtest.allocation_state import DEFAULT_MARKET_INDEX
from roboframework.backtest.market_data import require_day
from roboframework.market import require_aware
from roboframework.models.devices import DeviceError
from roboframework.storage.files import StorageError, write_atomically

from .grpo import LATEST_FOLDER, POLICY_FOLDER, TrainingPaused, _Window, read_rounds
from .prediction_file import read_predictions, write_predictions

# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
PROGRESS_FILE = "progress.json"
SEEDS_FOLDER = "seeds"
RETRAIN_DAYS = 20
_PREDICTIONS_FOLDER = "predictions"
_FORMAT = "roboframework.deploy-progress"
# 배운 결과를 바꾸는 코드. 실험 패키지에서는 배우기, 예측, 명세를 만드는 모듈만 본다.
_CODE_PACKAGES = ("allocation", "backtest", "features", "models", "storage")
_CODE_MODULES = (
    "allocation", "deploy_steps", "exploration", "grpo", "policy_test", "portfolio_choice", "prediction_file", "runner",
)  # fmt: skip
_PR_SET_PDEATHSIG = 1
# 메모리를 얻지 못했을 때 PyTorch(CPU, GPU), XGBoost(C++), 운영체제가 내는 글.
_NO_MEMORY = ("bad_alloc", "out of memory", "not enough memory", "can't allocate memory", "cannot allocate memory")
# 폴더의 파일이 없거나 깨진 것. 디스크나 메모리가 모자란 것 같은 다른 OSError는 거절이 아니다.
BROKEN_FILE = (
    FileNotFoundError, IsADirectoryError, KeyError, NotADirectoryError, RecursionError, TypeError, ValueError,
)  # fmt: skip
# 사람이 고치기 앞에는 다시 불러도 같은 까닭으로 멈추는 예외: 틀린 값, 쓸 수 없는 장치, 사본에 없는 자료.
# @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
REFUSALS = (ValueError, DeviceError, EarlyDataError, MissingIndexError, MissingMarketDataError)
_LIBRARIES = ("numpy", "pyarrow", "roboframework-native", "safetensors", "torch", "xgboost")
_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class DeployPlan:
    """운용할 정책을 밤에 나눠 배우는 선택. 하나도 주지 않으면 한 번에 시세의 마지막 날까지 배운다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    output_dir: str | Path | None = None
    data_end: date | None = None
    trial_count: int | None = None
    stop_at: datetime | None = None
    parallel_seeds: int = 1

    def __post_init__(self) -> None:
        if self.data_end is not None:
            require_day(self.data_end, "data_end")
        for value, name, least in ((self.trial_count, "trial_count", 0), (self.parallel_seeds, "parallel_seeds", 1)):
            if value is None and name == "trial_count":
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < least:
                raise ValueError(f"{name} must be an integer of at least {least}, got {value!r}")
        if self.stop_at is None:
            return
        require_aware(self.stop_at, "stop_at")
        if self.data_end is None or self.trial_count is None:
            raise ValueError(
                "stopping at a time needs the end of the data and the number of trials (--data-end, --trial-count); "
                "without them the next night would learn from something else"
            )

    def require_time(self) -> None:
        """멈출 시각이 이미 지났으면 TrainingPaused."""
        if self.stop_at is not None and datetime.now(UTC) >= self.stop_at:
            raise TrainingPaused(f"the time to stop {self.stop_at.isoformat()} has passed")


@dataclass(frozen=True, slots=True)
class EndingData:
    """data_end까지만 보이는 시세를 여는 함수. 다른 프로세스로 넘길 수 있다. 그 날이 거래일이 아니면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """

    load: Callable[[], DailyMarketData]
    data_end: date

    def __call__(self) -> DailyMarketData:
        data = PastMarketData(self.load(), self.data_end)
        days = data.trading_days()
        if not days or days[-1] != self.data_end:
            last = days[-1] if days else None
            raise ValueError(f"the data has no trading day {self.data_end} (the last one before it is {last})")
        return data


def open_progress(
    folder: Path, key: Mapping[str, Any], *, finished_file: str, is_nightly: bool
) -> dict[str, Any] | None:
    """이 폴더에서 배우기를 시작하거나 이어도 되는지 본다. 다 배웠으면 그 기록을, 아니면 None을 낸다. 쓰지 않는다.

    is_nightly는 이 부름이 밤에 나눠 배우는 것(--stop-at)인지다. 아니면 한 번에 만든 폴더를 다시 배워도 된다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    path = folder / PROGRESS_FILE
    done = folder / finished_file
    if not path.exists():
        if (folder / _PREDICTIONS_FOLDER).exists() or any((folder / SEEDS_FOLDER).glob(f"*/{LATEST_FOLDER}")):
            raise ValueError(f"{folder} holds a part of a run but no {PROGRESS_FILE}, so it cannot be continued; clear it")
        if is_nightly and (done.exists() or (folder / SEEDS_FOLDER).exists()):
            raise ValueError(f"{folder} already holds a policy made without --stop-at; give another --output-dir")
        return None
    found = _read(path)
    kept, finished = found["key"], found["finished"] if done.exists() else None
    names = {*key, *kept} - (set() if finished is None else {"code", "device"})
    other = sorted(name for name in names if kept.get(name) != key.get(name))
    if other:
        raise ValueError(
            f"{folder} holds a run with other {', '.join(other)}; it cannot be continued with these arguments"
        )
    if finished is None:
        return None
    if finished != _finished_marks(folder, finished_file, key["seeds"]):
        raise ValueError(f"the policies or {done} changed after they were made; clear {folder} to learn again")
    return json.loads(done.read_text(encoding="utf-8"))


def require_same_data(folder: Path, key: Mapping[str, Any], mark: str) -> None:
    """자료의 지문이 처음 부를 때와 다르면 ValueError. 처음이면 이 배우기의 기록을 만든다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    path = folder / PROGRESS_FILE
    if not path.exists():
        _write(
            path, {"format": _FORMAT, "format_version": _FORMAT_VERSION, "key": dict(key), "data": mark, "finished": None}
        )
    elif _read(path)["data"] != mark:
        raise ValueError(f"the market data changed since the run in {folder} started; it cannot be continued")


def finish_progress(folder: Path, *, finished_file: str) -> None:
    """다 배웠다고, 그 기록과 씨앗마다의 정책 파일의 지문을 적는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    path = folder / PROGRESS_FILE
    found = _read(path)
    _write(path, found | {"finished": _finished_marks(folder, finished_file, found["key"]["seeds"])})


def _finished_marks(folder: Path, finished_file: str, seeds: Sequence[int]) -> dict[str, str]:
    places = [folder / finished_file]
    for seed in seeds:
        places += sorted((folder / SEEDS_FOLDER / str(seed) / POLICY_FOLDER).glob("[!.]*"))
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in places
        if path.is_file()
    }


def data_mark(data: DailyMarketData, benchmark: Mapping[date, float], indexes: Collection[str]) -> str:
    """거래일, 바구니 수익률, 비교 지수와 indexes의 종가, 금리의 지문. 다른 종목의 시세는 덮지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    trading = data.trading_days()
    digest = hashlib.sha256()
    for day in trading:
        digest.update(f"{day}:{benchmark.get(day)!r}:{data.index_close(day)}:{data.risk_free_rate(day)}\n".encode())
    for name in sorted({DEFAULT_MARKET_INDEX, *indexes}):
        closes = data.named_index_closes(name, trading[0], trading[-1])
        digest.update("".join(f"{name}:{day}:{closes[day]}\n" for day in sorted(closes)).encode())
    return digest.hexdigest()


def code_mark(root: Path = Path(__file__).parents[1]) -> str:
    """배운 결과를 바꾸는 모듈의 내용과 라이브러리의 판의 지문. root는 roboframework 패키지의 폴더다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    paths = [path for name in _CODE_PACKAGES for path in (root / name).rglob("*.py")]
    paths += [root / "market.py", *root.glob("_native*.py")]
    paths += [root / "experiments" / f"{name}.py" for name in _CODE_MODULES]
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(f"{path.relative_to(root).as_posix()}:{hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    for name in _LIBRARIES:
        try:
            version = metadata.version(name)
        except metadata.PackageNotFoundError:
            version = None
        digest.update(f"{name}:{version}\n".encode())
    return digest.hexdigest()


def deploy_progress(folder: str | Path) -> dict[str, Any]:
    """어디까지 했는지: 예측을 남긴 마지막 날과 씨앗마다 마친 바퀴 수. 보상은 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    kept = sorted((Path(folder) / _PREDICTIONS_FOLDER).glob("*.parquet"))
    seeds = Path(folder) / SEEDS_FOLDER
    found = [item for item in seeds.glob("*") if item.is_dir() and item.name.isdigit()]
    places = sorted(found, key=lambda item: int(item.name))
    return {
        "predicted_to": kept[-1].stem.split("_")[1] if kept else None,
        "rounds_done": {place.name: len(kept_rounds(place)) for place in places},
    }


def kept_rounds(folder: Path) -> tuple[TrainingRound, ...]:
    """씨앗 폴더에 남은 바퀴들. 깨졌으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    try:
        return read_rounds(folder)
    except BROKEN_FILE as error:
        raise ValueError(f"the learning in {folder} cannot be continued: {error!r}") from error


def first_prediction(trading: Sequence[date], experiment: Any) -> int:
    """운용할 정책이 배울 예측의 첫날의 번호: 2020-01-02의 horizon_days거래일 앞이나, 배울 날이 차는 첫날.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    needed = experiment.training_days + experiment.window - 1 + experiment.answer_days - 1
    # 2020-01-02부터 굴릴 수 있게 그 앞 horizon_days거래일부터 낸다.
    start = max(needed, bisect_left(trading, EARLY_TEST_START) - experiment.horizon_days)
    if start >= len(trading):
        raise ValueError(f"no trading day to predict from; {needed} trading days are needed first")
    return start


def keep_predictions(
    *,
    data: DailyMarketData,
    experiment: Any,
    folder: str | Path,
    models_dir: str | Path | None = None,
    stop_at: datetime | None = None,
) -> None:
    """남기지 않은 묶음(20거래일)마다 예측해 파일로 남긴다. 시각 안에 끝나지 않을 것 같으면 TrainingPaused.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    trading = data.trading_days()
    # 묶음마다 시세를 처음부터 다시 읽지 않게 한 번만 감싼다.
    past = PastMarketData(data, trading[-1])
    window = _Window(stop_at)
    for first, last in _blocks(trading, experiment):
        if _kept(Path(folder), first, last) is not None:
            continue
        window.before_test()
        began = monotonic()
        found = predict_forward(
            data=past, experiment=experiment, first=first, last=last, retrain_days=RETRAIN_DAYS, models_dir=models_dir
        )
        (trained,) = set(found.model_days.values())
        name = f"{first.isoformat()}_{last.isoformat()}_{trained.isoformat()}.parquet"
        place = Path(folder) / _PREDICTIONS_FOLDER
        place.mkdir(parents=True, exist_ok=True)
        write_predictions(place / name, found.predictions, {})
        window.tested(monotonic() - began)


def read_kept_predictions(folder: str | Path, trading: Sequence[date], experiment: Any) -> ForwardPredictions | None:
    """남긴 예측을 모두 이은 것. 빠진 묶음이 있으면 None이다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    paths = [(_kept(Path(folder), first, last), first, last) for first, last in _blocks(trading, experiment)]
    if any(path is None for path, _, _ in paths):
        return None
    days: dict[date, Any] = {}
    model_days: dict[date, date] = {}
    for path, first, last in paths:
        assert path is not None
        try:
            table = read_predictions(path).table
        except StorageError as error:
            # 깨진 파일의 오류에는 errno가 없다. 있으면 디스크나 권한의 문제라 거절이 아니다.
            cause = error.__cause__
            if is_out_of_memory(error) or (isinstance(cause, OSError) and cause.errno is not None):
                raise StepFailed(str(error)) from error
            raise ValueError(f"{error}; clear the folder to learn again") from error
        if list(table.days) != [day for day in trading if first <= day <= last]:
            raise ValueError(f"{path} does not hold the trading days from {first} to {last}")
        days |= table.days
        model_days.update(dict.fromkeys(table.days, date.fromisoformat(path.stem.split("_")[2])))
    return ForwardPredictions(
        predictions=PredictionTable(prediction_name=experiment.prediction_name, days=days), model_days=model_days
    )


def _blocks(trading: Sequence[date], experiment: Any) -> list[tuple[date, date]]:
    start = first_prediction(trading, experiment)
    return [
        (trading[number], trading[min(number + RETRAIN_DAYS, len(trading)) - 1])
        for number in range(start, len(trading), RETRAIN_DAYS)
    ]


def _kept(folder: Path, first: date, last: date) -> Path | None:
    found = sorted((folder / _PREDICTIONS_FOLDER).glob(f"{first.isoformat()}_{last.isoformat()}_*.parquet"))
    return found[0] if found else None


def is_out_of_memory(error: BaseException) -> bool:
    """메모리를 얻지 못해 난 예외인지. PyTorch와 XGBoost는 MemoryError가 아닌 예외로 내므로 글과 까닭의 예외까지 본다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    seen: set[int] = set()
    found: BaseException | None = error
    while found is not None and id(found) not in seen:
        if isinstance(found, MemoryError) or any(text in str(found).lower() for text in _NO_MEMORY):
            return True
        seen.add(id(found))
        found = found.__cause__ or found.__context__
    return False


class StepFailed(RuntimeError):
    """걸음을 하던 프로세스가 죽었거나 뜻밖의 예외를 냈다. 거절(ValueError)과 달리 다시 부르면 될 수 있다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """


def run_in_processes(works: Sequence[Callable[[], Any]], limit: int, *, name: str) -> list[Any]:
    """일마다 새 프로세스(spawn)에서, 많아야 limit개를 함께 돌리고 준 차례대로 결과를 낸다.

    하나가 실패하면 나머지를 끝낸다. 일이 낸 거절(REFUSALS)은 ValueError로, 죽음과 다른 예외는 StepFailed로 낸다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    context = multiprocessing.get_context("spawn")
    waiting = list(enumerate(works))
    running: dict[Connection, tuple[int, Any]] = {}
    found: dict[int, Any] = {}
    try:
        while waiting or running:
            while waiting and len(running) < limit:
                number, work = waiting.pop(0)
                receiver, sender = context.Pipe(duplex=False)
                process = context.Process(target=_answer, args=(sender, work))
                running[receiver] = (number, process)
                process.start()
                sender.close()
            for receiver in wait(list(running)):
                number, process = running[receiver]  # type: ignore[index]
                try:
                    kind, outcome = receiver.recv()  # type: ignore[union-attr]
                except (EOFError, OSError):
                    # 답을 보내는 가운데에 죽었으면 OSError다.
                    process.join()
                    raise StepFailed(
                        f"the {name} process ended without a result, exit code {process.exitcode}"
                    ) from None
                if kind != "done":
                    error = ValueError if kind == "refused" else StepFailed
                    raise error(f"the {name} process failed: {outcome}")
                process.join()
                receiver.close()  # type: ignore[union-attr]
                del running[receiver]  # type: ignore[arg-type]
                found[number] = outcome
    finally:
        for receiver, (_, process) in running.items():
            if process.pid is not None:
                # 정지된 프로세스는 SIGTERM을 받지 않는다. 파일은 다 쓴 뒤 이름을 바꾸므로 바로 죽여도 된다.
                process.kill()
                process.join()
            receiver.close()
    return [found[number] for number in range(len(works))]


def _answer(sender: Connection, work: Callable[[], Any]) -> None:
    """새 프로세스에서 일을 하고 결과나 까닭을 보낸다."""
    from .runner import _describe, _exit_with_parent  # runner가 무거워 여기서 가져온다.

    _die_with_parent()
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        answer = ("done", work())
    except REFUSALS as error:
        answer = ("failed" if is_out_of_memory(error) else "refused", _describe(error))
    except Exception as error:
        answer = ("failed", _describe(error))
    sender.send(answer)


def _die_with_parent() -> None:
    """부모가 어떻게 끝나든 커널이 이 프로세스를 SIGKILL로 끝내게 한다(Linux에서만)."""
    if sys.platform != "linux":
        return
    ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    parent = multiprocessing.parent_process()
    if parent is not None and os.getppid() != parent.pid:
        # 이 약속을 하기 앞에 부모가 이미 끝났다.
        os._exit(1)


def _read(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if (document["format"], document["format_version"]) != (_FORMAT, _FORMAT_VERSION):
            raise ValueError("unknown format")
        if not isinstance(document["key"], dict) or not isinstance(document["data"], str):
            raise ValueError("a value is missing")
        if not isinstance(document["finished"], dict | None) or not isinstance(document["key"]["seeds"], list):
            raise ValueError("a value is broken")
    except BROKEN_FILE as error:
        raise ValueError(f"cannot read {path}, so the run cannot be continued: {error!r}") from error
    return document


def _write(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
