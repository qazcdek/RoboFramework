"""Chronos-2를 구간마다 LoRA로 추가학습해 지수 예측의 재는 틀로 잰다.

구간마다 그 앞의 종가(사이를 gap일 띄움)로만 학습하고, 설정은 학습 자료 안의 검증으로만 고른다.
명령은 `python -m roboframework.models.index_finetune`이다.

@doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
"""

import argparse
import contextlib
import datetime
import hashlib
import importlib
import json
import math
import struct
import sys
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .index_forecast import (
    BASELINES,
    HORIZONS,
    IndexForecast,
    IndexForecaster,
    PeekingError,
    evaluate_forecasters,
    format_table,
    baselines,
    read_closes,
    require_before_holdout,
    score_horizon,
)
from .index_foundation import ChronosForecaster, MissingPackageError

_DEFAULT_STEPS = (200, 1000)
_DEFAULT_RATES = (1e-5, 1e-4)
_DEFAULT_DATA = ("index", "stocks")
_FOLD_DAYS = 252
_VALIDATION_DAYS = 126
_TRAIN_BATCH = 256
# 때 나누기의 규칙. 결과를 보기 전에 정했다.
# @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
REGIME_WINDOW = 20
# @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
REGIME_LOOKBACK = 252
_REGIMES = ("calm", "volatile")


def _require(module: str, install: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as error:
        raise MissingPackageError(f"{module} is needed: install {install} ({error})") from error


@dataclass(frozen=True, slots=True, kw_only=True)
class FinetuneSetting:
    """추가학습의 후보 하나. data가 base이면 추가학습하지 않은 원래 모델이다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    data: str
    steps: int = 0
    learning_rate: float = 0.0

    def __post_init__(self) -> None:
        if self.data not in ("base", "index", "stocks"):
            raise ValueError(f"data must be base, index or stocks, got {self.data!r}")
        if self.data != "base" and not (self.steps >= 1 and self.learning_rate > 0):
            raise ValueError("a finetuning setting needs steps >= 1 and a positive learning rate")

    @property
    def label(self) -> str:
        """JSON과 표에 쓰는 이름."""
        return "base" if self.data == "base" else f"{self.data}/steps={self.steps}/lr={self.learning_rate:g}"


def settings_grid(
    data: Sequence[str] = _DEFAULT_DATA,
    steps: Sequence[int] = _DEFAULT_STEPS,
    learning_rates: Sequence[float] = _DEFAULT_RATES,
) -> tuple[FinetuneSetting, ...]:
    """원래 모델을 맨 앞에 두고 학습 자료 × 단계 수 × 학습률의 후보를 만든다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    grid = [FinetuneSetting(data="base")]
    for kind in data:
        for count in steps:
            for rate in learning_rates:
                grid.append(FinetuneSetting(data=kind, steps=count, learning_rate=rate))
    return tuple(grid)


def fold_starts(chosen: Sequence[int], fold_days: int = _FOLD_DAYS) -> tuple[int, ...]:
    """예측하는 날의 자리를 앞에서부터 fold_days거래일씩 나눈 구간의 첫 자리들.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    if isinstance(fold_days, bool) or not isinstance(fold_days, int) or fold_days < 1:
        raise ValueError(f"fold_days must be a positive int, got {fold_days!r}")
    starts: list[int] = []
    for index in chosen:
        # 거래일(자리)로 센다. --every로 띄워도 구간은 fold_days거래일이다.
        if not starts or index - starts[-1] >= fold_days:
            starts.append(index)
    return tuple(starts)


def evaluation_mode(pipeline: Any) -> Any:
    """파이프라인의 모델을 평가 상태(eval())로 바꿔 돌려준다. 드롭아웃이 켜진 채 예측하지 않게 한다.

    Chronos2Pipeline.fit은 학습 상태의 모델을 돌려주고 predict도 상태를 바꾸지 않는다. model 속성이 없거나
    eval()이 없으면 ValueError로 멈춘다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    model = getattr(pipeline, "model", None)
    switch = getattr(model, "eval", None)
    if model is None or not callable(switch):
        # 패키지가 바뀌어 모델을 찾지 못하면 평가 상태를 보장할 수 없으므로 말없이 지나가지 않는다.
        raise ValueError(f"{type(pipeline).__name__} has no model with eval(); cannot make forecasts deterministic")
    switch()
    if getattr(model, "training", False):
        raise ValueError("the finetuned model is still in training mode; dropout would make forecasts random")
    return pipeline


# fit이 바꾸고 다 되돌리지 않는 행렬 곱의 정밀도 설정(맨 앞의 전체 설정부터). E1054.
_PRECISION_SETTINGS = (
    ("backends",),
    ("backends", "cuda", "matmul"),
    ("backends", "cudnn"),
)


@contextlib.contextmanager
def kept_precision(torch: Any) -> Iterator[None]:
    """안에서 바뀐 torch의 fp32_precision 설정 셋을 끝날 때(예외가 나도) 앞의 값으로 되돌린다.

    Chronos2Pipeline.fit은 학습 중 셋을 tf32로 바꾸고 뒤의 둘만 되돌려, 원래 모델의 예측이 조금(약 3e-6)
    달라진다. 속성이 없는 옛 torch나 torch가 없을 때는 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    saved: list[tuple[Any, Any]] = []
    for path in _PRECISION_SETTINGS:
        holder = torch
        for name in path:
            holder = getattr(holder, name, None)
            if holder is None:
                break
        if holder is not None and hasattr(holder, "fp32_precision"):
            saved.append((holder, holder.fp32_precision))
    try:
        yield
    finally:
        for holder, value in saved:
            holder.fp32_precision = value


def _digest(values: Sequence[float]) -> str:
    return hashlib.sha256(struct.pack(f"{len(values)}d", *values)).hexdigest()


def _validation_score(forecaster: IndexForecaster, prefix: Sequence[float], origins: Sequence[int], gap: int) -> float:
    """기간마다 MSE(후보) ÷ MSE(늘 0%)의 평균. 정답은 모두 prefix 안에 있다."""
    histories = [list(prefix[: origin + 1]) for origin in origins]
    horizons = tuple(h for h in HORIZONS if h <= gap)
    predicted = forecaster.forecast_many(histories, horizons)
    ratios = []
    for horizon in horizons:
        actuals = [math.log(prefix[origin + horizon] / prefix[origin]) for origin in origins]
        zero = math.fsum(value * value for value in actuals)
        if zero <= 0:
            continue
        model = math.fsum(
            (actual - forecast[horizon].mean) ** 2 for actual, forecast in zip(actuals, predicted, strict=True)
        )
        ratios.append(model / zero)
    return math.fsum(ratios) / len(ratios) if ratios else math.inf


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldChoice:
    """한 구간에서 고른 설정, 후보마다의 검증 점수, 학습 자료의 끝 날과 자리.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    fold: int
    train_end: int
    train_end_day: datetime.date | None
    chosen: FinetuneSetting
    scores: tuple[tuple[str, float], ...]
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        """JSON에 쓸 값."""
        return {
            "fold": self.fold,
            "train_end": self.train_end,
            "train_end_day": None if self.train_end_day is None else self.train_end_day.isoformat(),
            "chosen": self.chosen.label,
            "scores": [{"setting": label, "score": None if math.isinf(v) else v} for label, v in self.scores],
            "note": self.note,
        }


def choose_setting(
    fit: Any,
    prefix: Sequence[float],
    grid: Sequence[FinetuneSetting],
    *,
    gap: int,
    validation_days: int,
    train_first: int = 0,
) -> tuple[FinetuneSetting, tuple[tuple[str, float], ...], str]:
    """학습 자료(prefix) 안의 검증만으로 후보를 고른다. fit(series_end, setting)은 예측 모델을 돌려준다.

    검증 예측일은 e − gap − V + 1 ~ e − gap(e는 prefix의 끝 자리)이고, 후보는 학습 시작 자리 train_first부터
    검증 첫날 − gap까지로 학습한다. 점수가 같으면 앞의 후보다. 검증 학습 자료가 2 × gap일보다 짧으면
    원래 모델을 고르고 그 까닭을 돌려준다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    end = len(prefix) - 1
    first = end - gap - validation_days + 1
    inner_end = first - gap
    base = grid[0]
    if validation_days < 1 or inner_end - train_first + 1 < 2 * gap:
        return base, (), f"too short for validation ({len(prefix) - train_first} days); using {base.label}"
    origins = list(range(first, end - gap + 1))
    scores = []
    for setting in grid:
        forecaster = fit(inner_end, setting)
        scores.append((setting.label, _validation_score(forecaster, prefix, origins, gap)))
    best = min(range(len(grid)), key=lambda number: (scores[number][1], number))
    return grid[best], tuple(scores), ""


class ChronosLoraForecaster(IndexForecaster):
    """구간마다 그 앞의 종가로 LoRA 추가학습한 Chronos-2로 하루씩 예측한다.

    pipeline은 원래 Chronos-2 파이프라인(fit과 predict_df가 있음)이다. 학습 자료는 넘겨받은 그날까지의
    종가의 앞부분(자리 a_f − gap까지)에서만 자르고, 국내 종목은 그 날짜까지 자른다. train_start가 있으면
    지수와 종목 모두 그날 이후만 학습에 쓴다(예측에 넣는 종가는 그대로다).

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def __init__(
        self,
        pipeline: Any,
        *,
        starts: Sequence[int],
        days: Sequence[datetime.date] = (),
        stocks: Mapping[str, Sequence[tuple[datetime.date, float]]] | None = None,
        grid: Sequence[FinetuneSetting] | None = None,
        gap: int = max(HORIZONS),
        validation_days: int = _VALIDATION_DAYS,
        work_dir: Path | None = None,
        seed: int = 0,
        train_batch: int = _TRAIN_BATCH,
        keep_models: int = 2,
        name: str = "chronos-2-lora",
        train_start: datetime.date | None = None,
    ) -> None:
        if not starts or list(starts) != sorted(set(starts)):
            raise ValueError("starts must be increasing and not empty")
        if train_start is not None and not days:
            raise ValueError("days are needed to start the training data at a date")
        self.name = name
        self.pipeline = pipeline
        self.starts = tuple(starts)
        self.days = tuple(days)
        self.stocks = dict(stocks or {})
        self.grid = tuple(grid) if grid is not None else settings_grid()
        if not self.grid or self.grid[0].data != "base":
            raise ValueError("the grid must start with the base model")
        if any(setting.data == "stocks" for setting in self.grid) and not self.stocks:
            raise ValueError("the grid uses stocks but no stock closes were given")
        self.gap = gap
        self.validation_days = validation_days
        self.work_dir = Path(work_dir) if work_dir is not None else None
        self.seed = seed
        self.train_batch = train_batch
        self.keep_models = keep_models
        self.train_start = train_start
        # 학습 자료의 첫 자리: train_start 이후의 첫 날. 없으면 처음부터.
        self.first = 0 if train_start is None else next(
            (index for index, day in enumerate(self.days) if day >= train_start), len(self.days)
        )
        self._choices: dict[tuple[int, str], FoldChoice] = {}
        self._models: OrderedDict[tuple[int, str], IndexForecaster] = OrderedDict()
        self.fits = 0

    def _fold(self, origin: int) -> int:
        if origin < self.starts[0]:
            raise ValueError(f"day {origin} is before the first fold starting at {self.starts[0]}")
        return max(number for number, start in enumerate(self.starts) if start <= origin)

    def _series(self, prefix: Sequence[float], end: int, setting: FinetuneSetting) -> list[list[float]]:
        """학습 자료: 지수의 자리 end까지와, stocks이면 그 날짜까지 자른 종목들(2 × gap일 이상)."""
        series = [[math.log(value) for value in prefix[self.first : end + 1]]]
        if len(series[0]) < 2 * self.gap:
            raise ValueError(f"training data from {self.train_start} to position {end} is shorter than {2 * self.gap} days")
        if setting.data == "stocks":
            if end >= len(self.days):
                raise ValueError("days must cover the index closes to cut the stocks")
            last_day = self.days[end]
            for symbol in sorted(self.stocks):
                kept = [
                    math.log(close)
                    for day, close in self.stocks[symbol]
                    if day <= last_day and (self.train_start is None or day >= self.train_start)
                ]
                if len(kept) >= 2 * self.gap:
                    series.append(kept)
        return series

    def _fit(self, prefix: Sequence[float], end: int, setting: FinetuneSetting, label: str) -> IndexForecaster:
        if setting.data == "base":
            return ChronosForecaster(self.name, evaluation_mode(self.pipeline), batch_size=1)
        numpy = _require("numpy", "chronos-forecasting>=3.0")
        _require("peft", "peft (fit silently falls back to full finetuning without it)")
        numpy.random.seed(self.seed)
        torch = sys.modules.get("torch")
        if torch is not None and hasattr(torch, "manual_seed"):
            torch.manual_seed(self.seed)
        output = None if self.work_dir is None else self.work_dir / label
        with kept_precision(sys.modules.get("torch")):
            fitted = self._call_fit(prefix, end, setting, output)
        self.fits += 1
        # 검증 점수와 예측 모두 평가 상태로 잰다.
        return ChronosForecaster(self.name, evaluation_mode(fitted), batch_size=1)

    def _call_fit(self, prefix: Sequence[float], end: int, setting: FinetuneSetting, output: Path | None) -> Any:
        numpy = _require("numpy", "chronos-forecasting>=3.0")
        return self.pipeline.fit(
            [numpy.asarray(values, dtype="float64") for values in self._series(prefix, end, setting)],
            prediction_length=self.gap,
            finetune_mode="lora",
            learning_rate=setting.learning_rate,
            num_steps=setting.steps,
            batch_size=self.train_batch,
            output_dir=None if output is None else str(output),
            remove_printer_callback=True,
            seed=self.seed,
            data_seed=self.seed,
        )

    def _model(self, history: Sequence[float]) -> IndexForecaster:
        fold = self._fold(len(history) - 1)
        end = self.starts[fold] - self.gap
        if end < 1:
            raise ValueError(f"fold {fold} has no training days before it")
        prefix = list(history[: end + 1])
        key = (fold, _digest(prefix))
        if key in self._models:
            self._models.move_to_end(key)
            return self._models[key]
        choice = self._choices.get(key)
        if choice is None:
            chosen, scores, note = choose_setting(
                lambda inner_end, setting: self._fit(prefix, inner_end, setting, f"fold{fold}-inner-{setting.label}"),
                prefix,
                self.grid,
                gap=self.gap,
                validation_days=self.validation_days,
                train_first=self.first,
            )
            if chosen.data != "base" and end - self.first + 1 < 2 * self.gap:
                chosen, note = self.grid[0], f"too short to train ({end - self.first + 1} days); using base"
            choice = FoldChoice(
                fold=fold,
                train_end=end,
                train_end_day=self.days[end] if end < len(self.days) else None,
                chosen=chosen,
                scores=scores,
                note=note,
            )
            self._choices[key] = choice
        model = self._fit(prefix, end, choice.chosen, f"fold{fold}-final")
        self._models[key] = model
        while len(self._models) > max(1, self.keep_models):
            self._models.popitem(last=False)
        return model

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        results = []
        for history in histories:
            (result,) = self._model(history).forecast_many([history], horizons)
            results.append(result)
        return results

    def report(self) -> dict[str, Any]:
        """JSON의 finetune 묶음. 고른 횟수는 고른 구간 수 × 후보 수다."""
        choices = sorted(self._choices.values(), key=lambda item: (item.fold, item.train_end))
        tried = sum(len(item.scores) for item in choices)
        return {
            "grid": [setting.label for setting in self.grid],
            "gap": self.gap,
            "validation_days": self.validation_days,
            "train_start": None if self.train_start is None else self.train_start.isoformat(),
            "train_first_day": self.days[self.first].isoformat() if self.first < len(self.days) else None,
            "fold_starts": list(self.starts),
            "seed": self.seed,
            "train_batch": self.train_batch,
            "selection_trials": tried,
            "fits": self.fits,
            "folds": [item.to_json() for item in choices],
        }


def _spread(values: Sequence[float]) -> float:
    mean = math.fsum(values) / len(values)
    return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))


def regime_labels(
    values: Sequence[float],
    chosen: Sequence[int],
    *,
    window: int = REGIME_WINDOW,
    lookback: int = REGIME_LOOKBACK,
) -> list[str]:
    """예측하는 날마다 calm, volatile, unknown. 그날까지의 종가만 쓴다.

    그날의 변동성은 최근 window거래일 로그 수익률의 표본 표준편차이고, 그 앞 lookback거래일의 변동성의
    중앙값보다 크면 volatile이다. 과거가 window + lookback거래일보다 짧으면 unknown이다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    returns = [math.log(later / earlier) for earlier, later in zip(values, values[1:], strict=False)]
    cache: dict[int, float] = {}

    def spread_at(index: int) -> float:
        # index날까지의 수익률은 returns[:index]이다.
        if index not in cache:
            cache[index] = _spread(returns[index - window : index])
        return cache[index]

    labels = []
    for index in chosen:
        if index < window + lookback or index >= len(values):
            labels.append("unknown")
            continue
        past = sorted(spread_at(place) for place in range(index - lookback, index))
        middle = len(past) // 2
        median = past[middle] if len(past) % 2 else (past[middle - 1] + past[middle]) / 2
        labels.append("volatile" if spread_at(index) > median else "calm")
    return labels


class RecordingForecaster(IndexForecaster):
    """다른 모델의 예측을 그대로 내고 (날 수, 그날 종가)마다 기록한다. 때마다의 성적이 다시 예측하지 않게 한다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def __init__(self, inner: IndexForecaster) -> None:
        self.inner = inner
        self.name = inner.name
        self.seen: dict[tuple[int, float], dict[int, IndexForecast]] = {}

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        results = self.inner.forecast_many(histories, horizons)
        for history, result in zip(histories, results, strict=True):
            self.seen[(len(history), history[-1])] = result
        return results


def regime_scores(
    recorders: Sequence[RecordingForecaster],
    values: Sequence[float],
    chosen: Sequence[int],
    *,
    horizons: Sequence[int] = HORIZONS,
    every: int = 1,
) -> dict[str, Any]:
    """잔잔한 때와 출렁인 때로 나눈 모델과 기간별 성적(참고용, 판정과 Holm 보정에 쓰지 않음).

    예측은 recorders가 재는 틀에서 기록한 것을 쓴다. 견줄 대상 셋도 recorders에 있어야 한다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    labels = regime_labels(values, chosen)
    by_name = {recorder.name: recorder for recorder in recorders}
    missing = [name for name in BASELINES if name not in by_name]
    if missing:
        raise ValueError(f"regime scores need the baselines too: {missing}")

    def forecast(name: str, index: int, horizon: int) -> IndexForecast:
        found = by_name[name].seen.get((index + 1, float(values[index])))
        if found is None:
            raise ValueError(f"{name} has no recorded forecast for day {index}")
        return found[horizon]

    models: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for recorder in recorders:
        per_regime: dict[str, list[dict[str, Any]]] = {}
        for regime in _REGIMES:
            scores = []
            for horizon in horizons:
                rows = [
                    index
                    for index, label in zip(chosen, labels, strict=True)
                    if label == regime and index + horizon < len(values)
                ]
                actuals = [math.log(values[index + horizon] / values[index]) for index in rows]
                score = score_horizon(
                    recorder.name,
                    horizon,
                    [forecast(recorder.name, index, horizon) for index in rows],
                    actuals,
                    {name: [forecast(name, index, horizon) for index in rows] for name in BASELINES},
                    every=every,
                )
                # 나눈 성적은 판정에 쓰지 않으므로 Holm 값과 합격 여부는 싣지 않는다.
                scores.append({key: value for key, value in score.to_json().items() if key not in ("holm_p", "passes")})
            per_regime[regime] = scores
        models[recorder.name] = per_regime
    return {
        "window": REGIME_WINDOW,
        "lookback": REGIME_LOOKBACK,
        "note": "reference only; verdicts and Holm use the whole period",
        "days": {label: labels.count(label) for label in (*_REGIMES, "unknown")},
        "models": models,
    }


def _format_regimes(regimes: Mapping[str, Any]) -> str:
    lines = ["regime\tmodel\th\tn\trmse\tr2_vs_zero\tr2_vs_recent_mean_5\thit_rate"]
    for model, per_regime in regimes["models"].items():
        for regime in _REGIMES:
            for score in per_regime[regime]:
                numbers = [
                    "-" if score.get(key) is None else f"{score[key]:.4g}"
                    for key in ("rmse", "r2_vs_zero", "r2_vs_recent_mean_5", "hit_rate")
                ]
                lines.append("\t".join([regime, model, str(score["horizon"]), str(score["count"]), *numbers]))
    days = regimes["days"]
    lines.append(f"regime_days calm={days['calm']} volatile={days['volatile']} unknown={days['unknown']}")
    return "\n".join(lines)


def read_stocks(path: Path) -> dict[str, list[tuple[datetime.date, float]]]:
    """열이 day, symbol, close인 Parquet을 종목마다 날짜 순으로 읽는다. 양수가 아닌 종가는 ValueError.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    import pyarrow.parquet as pq

    table = pq.read_table(path, columns=["day", "symbol", "close"])
    stocks: dict[str, list[tuple[datetime.date, float]]] = {}
    for day, symbol, close in zip(
        table.column("day").to_pylist(), table.column("symbol").to_pylist(), table.column("close").to_pylist(),
        strict=True,
    ):
        if isinstance(day, datetime.datetime):
            day = day.date()
        if close is None or not math.isfinite(float(close)) or float(close) <= 0:
            raise ValueError(f"close of {symbol} on {day} must be a positive number, got {close!r}")
        stocks.setdefault(str(symbol), []).append((day, float(close)))
    for rows in stocks.values():
        rows.sort()
    return stocks


def _file_record(path: Path | None) -> dict[str, str] | None:
    """파일의 이름과 SHA-256. 없으면 None."""
    if path is None:
        return None
    return {"name": Path(path).name, "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def _numbers(text: str, kind: type) -> tuple[Any, ...]:
    return tuple(kind(part) for part in text.split(",") if part.strip())


def _date(text: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not a date: {text}") from error


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.models.index_finetune")
    parser.add_argument("--closes", type=Path, required=True)
    parser.add_argument("--end", type=_date, required=True)
    parser.add_argument("--models-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--stocks", type=Path, default=None)
    parser.add_argument("--start", type=_date, default=None)
    parser.add_argument("--train-start", type=_date, default=None)
    parser.add_argument("--skip", type=int, default=252)
    parser.add_argument("--every", type=int, default=1)
    parser.add_argument("--fold-days", type=int, default=_FOLD_DAYS)
    parser.add_argument("--validation-days", type=int, default=_VALIDATION_DAYS)
    parser.add_argument("--steps", default=",".join(str(v) for v in _DEFAULT_STEPS))
    parser.add_argument("--learning-rates", default=",".join(f"{v:g}" for v in _DEFAULT_RATES))
    parser.add_argument("--data", default=",".join(_DEFAULT_DATA))
    parser.add_argument("--train-batch", type=int, default=_TRAIN_BATCH)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--keep-models", type=int, default=2)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """명령. 입력이 틀리거나 패키지가 없으면 2, 엿보기 검사에 걸리면 3으로 끝낸다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    options = _parse(arguments)
    from . import index_foundation

    try:
        require_before_holdout(options.end)
        data = tuple(part.strip() for part in options.data.split(",") if part.strip())
        if "stocks" in data and options.stocks is None:
            data = tuple(kind for kind in data if kind != "stocks")
        grid = settings_grid(data, _numbers(options.steps, int), _numbers(options.learning_rates, float))
        _require("peft", "peft (fit silently falls back to full finetuning without it)")
        base = index_foundation.build("chronos-2", models_dir=options.models_dir, device=options.device)
        if not isinstance(base, ChronosForecaster):
            raise ValueError("chronos-2 did not build a Chronos forecaster")
        days, closes = read_closes(options.closes)
        kept = [day for day in days if day <= options.end]
        chosen = [
            index
            for index in range(options.skip, len(kept))
            if options.start is None or kept[index] >= options.start
        ][:: options.every]
        if not chosen:
            raise ValueError("no forecast days in the chosen range")
        stocks = read_stocks(options.stocks) if options.stocks is not None else None
        lora = ChronosLoraForecaster(
            base.pipeline,
            starts=fold_starts(chosen, options.fold_days),
            days=kept,
            stocks=stocks,
            grid=grid,
            validation_days=options.validation_days,
            work_dir=options.work_dir,
            seed=options.seed,
            train_batch=options.train_batch,
            keep_models=options.keep_models,
            train_start=options.train_start,
        )
        spec = index_foundation.FOUNDATION_MODELS["chronos-2"].to_json()
        recorders = [RecordingForecaster(item) for item in (*baselines(), base, lora)]
        evaluation = evaluate_forecasters(
            days,
            closes,
            recorders,
            end=options.end,
            start=options.start,
            skip=options.skip,
            every=options.every,
            specs={"chronos-2": spec, lora.name: {**spec, "finetune": "lora"}},
        )
        values = [close for day, close in zip(days, closes, strict=True) if day <= options.end]
        regimes = regime_scores(recorders, values, chosen, every=options.every)
    except PeekingError as error:
        print(f"error: {error}", file=sys.stderr)
        return 3
    except (ValueError, TypeError, ImportError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(format_table(evaluation))
    print(_format_regimes(regimes))
    print(f"selection_trials={lora.report()['selection_trials']} fits={lora.fits}")
    if options.output is not None:
        document = evaluation.to_json()
        document["finetune"] = {
            **lora.report(),
            "fold_days": options.fold_days,
            "inputs": {"closes": _file_record(options.closes), "stocks": _file_record(options.stocks)},
        }
        document["regimes"] = regimes
        options.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
