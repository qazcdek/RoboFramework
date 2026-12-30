"""실험 하나를 워크포워드로 학습하고, 예측을 다 적은 뒤 백테스트하고 채점한다.

@doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
"""

import errno
import hashlib
import os
import tempfile
from bisect import bisect_left
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

from roboframework.features import ToolColumn
from roboframework.market import Currency, Instrument
from roboframework.models import (
    Calibration,
    DeviceUse,
    Experiment,
    ExperimentModel,
    ModelError,
    TargetWeights,
    TopEqualWeightPolicy,
    compute_experiment_future_returns,
    experiment_to_json,
    load_experiment_model,
    measure_slope,
    save_experiment_model,
    train_experiment,
)

from .base_universe import (
    MIN_UNIVERSE_SHARE,
    find_base_universes,
    measure_universe_share,
)
from .comparison import adjusted_sharpe, run_benchmark
from .fills import FillSpread, measure_spread
from .kelly import KellyReference, measure_kelly
from .market_data import DailyMarketData, PastMarketData
from .metrics import CostEffect, daily_returns, measure_costs
from .model_strategy import ModelStrategy, find_choice_day
from .predictions import (
    PredictedDay,
    PredictionTable,
    predict_days,
    predict_held_stocks,
    refuse_tool_columns,
    require_tool_columns,
)
from .references import References, run_references
from .research import ResearchSettings
from .runner import BacktestResult, run_tranches
from .scoring import PredictionScore, score_predictions
from .splits import HoldoutSplit, WalkForwardFold, split_holdout, walk_forward
from .tranches import TrancheSchedule


@dataclass(frozen=True, slots=True, kw_only=True)
class PeriodResult:
    """구간을 이어 새 현금으로 한 번 실행한 결과.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    backtest: BacktestResult
    adjusted_sharpe: float
    costs: CostEffect
    references: References
    choice_count: int
    fills: FillSpread | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldResult:
    """워크포워드 구간 하나의 채점. 수익률은 이어서 실행한 결과에서 잘라 낸 것이다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    fold: WalkForwardFold
    model_version: str
    training_day_count: int
    training: PredictionScore
    validation: PredictionScore
    total_return: float | None
    index_return: float | None
    training_device: DeviceUse
    inference_device: DeviceUse
    calibration: Calibration | None
    calibration_slope: float | None
    base_universe_share: float | None
    kelly: tuple[KellyReference, ...] | None

    @property
    def is_universe_changed(self) -> bool:
        """종목군이 기본 종목군과 2%를 넘게 다르면 참."""
        share = self.base_universe_share
        return share is not None and share < MIN_UNIVERSE_SHARE


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkForwardResult:
    """실험 하나의 예측 표와 비교 기간, 전체 기간, 구간마다의 결과.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    experiment: Experiment
    settings: ResearchSettings
    split: HoldoutSplit
    folds: tuple[FoldResult, ...]
    predictions: PredictionTable
    returns: Mapping[date, Mapping[Instrument, float]]
    comparison: PeriodResult | None
    whole: PeriodResult | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictionRun:
    """이미 적은 예측 표를 비교 기간과 검증 구간 전체에서 실행한 결과.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    split: HoldoutSplit
    comparison: PeriodResult
    whole: PeriodResult


def run_walk_forward(
    *,
    data: DailyMarketData,
    as_of: date,
    experiment: Experiment,
    settings: ResearchSettings,
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> WalkForwardResult:
    """구간마다 학습과 예측을 마치고, 모든 예측이 끝난 뒤에 백테스트하고 채점한다.

    tool_columns는 실험이 읽는, 에이전트의 코드가 계산한 열이다. 빠뜨리면 ToolColumnError.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    if isinstance(experiment, Experiment):
        # 하나라도 빠뜨렸으면 시세를 읽기 앞에 멈춘다.
        require_tool_columns(experiment.features, tool_columns)
    split, folds = _plan(data, as_of, experiment, settings)
    open_data = PastMarketData(data, split.open_end)
    with tempfile.TemporaryDirectory(prefix="roboframework-models-") as directory:
        folders = [Path(directory) / f"fold-{number}" for number in range(1, len(folds) + 1)]
        predicted: dict[date, PredictedDay] = {}
        # 구간 하나를 예측까지 마친 뒤에 다음을 학습해야, 뒤 구간의 학습 자료에 든 앞 구간의
        # 검증 기간을 모델이 기억했다가 쓰지 못한다.
        for number, (fold, folder) in enumerate(zip(folds, folders, strict=True), start=1):
            _train(open_data, experiment, fold, folder, f"0.0.{number}", tool_columns)
            days = _validation_days(open_data, fold, experiment, settings, is_first=number == 1)
            predicted |= predict_days(
                load_experiment_model(folder), open_data, days, tool_columns=tool_columns
            )
        table = _to_table(experiment, predicted)
        comparison = whole = None
        if experiment.is_tradable:
            comparison, whole = _run_periods(
                open_data, table, experiment.horizon_days, settings, folds[0].validation_start
            )
        # 정답이 열린 구간 안에서 나오는 날만 채점한다.
        answered = open_data.trading_days()[: -experiment.answer_days]
        returns = _future_returns(
            open_data,
            {day: table.on(day).keys() for day in answered if day >= folds[0].validation_start},
            experiment,
        )
        base = find_base_universes(
            open_data, [day for day in table.days if day >= folds[0].validation_start]
        )
        results = tuple(
            _score_fold(
                open_data, experiment, settings, fold, folder, predicted, returns, whole, base,
                tool_columns,
            )  # fmt: skip
            for fold, folder in zip(folds, folders, strict=True)
        )
    return WalkForwardResult(
        experiment=experiment,
        settings=settings,
        split=split,
        folds=results,
        predictions=table,
        returns=returns,
        comparison=comparison,
        whole=whole,
    )


def run_predictions(
    *,
    data: DailyMarketData,
    as_of: date,
    predictions: PredictionTable,
    horizon_days: int,
    start: date,
    settings: ResearchSettings,
) -> PredictionRun:
    """학습 없이, 열린 구간 끝까지 적은 예측 표를 워크포워드와 똑같이 백테스트한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    split, open_data = open_prediction_period(data, as_of, predictions, start, settings)
    comparison, whole = _run_periods(open_data, predictions, horizon_days, settings, start)
    return PredictionRun(split=split, comparison=comparison, whole=whole)


def open_prediction_period(
    data: DailyMarketData,
    as_of: date,
    predictions: PredictionTable,
    start: date,
    settings: ResearchSettings,
) -> tuple[HoldoutSplit, PastMarketData]:
    """홀드아웃 경계와 열린 구간의 시세. 표가 열린 구간 끝까지 비교 기간을 덮지 않으면 ValueError.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    split = split_holdout(data.trading_days(), as_of=as_of, gap_days=settings.gap_days)
    open_data = PastMarketData(data, split.open_end)
    last_day = max(predictions.days, default=None)
    if last_day != split.open_end:
        raise ValueError(
            f"predictions must end on {split.open_end}, the end of the open period, got {last_day}"
        )
    trading_days = open_data.trading_days()
    if len(trading_days) - bisect_left(trading_days, start) < settings.comparison_days:
        raise ValueError(
            f"predictions from {start} do not cover the comparison period of "
            f"{settings.comparison_days} days"
        )
    return split, open_data


def train_final_model(
    *,
    data: DailyMarketData,
    as_of: date,
    experiment: Experiment,
    settings: ResearchSettings,
    folder: str | os.PathLike[str],
    version: str,
) -> None:
    """열린 구간의 마지막 학습 길이로 학습해 폴더에 저장한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    if isinstance(experiment, Experiment):
        refuse_tool_columns(experiment, "in a saved model")
    split, _ = _plan(data, as_of, experiment, settings)
    open_data = PastMarketData(data, split.open_end)
    start = open_data.trading_days()[-experiment.training_days]
    model = _fit(open_data, experiment, start, split.open_end, version)
    save_experiment_model(model, folder)


# 모의 매매의 목표 비중에서 버리는 자리. 몫의 평균이 끝없는 소수가 되어도 합이 1을 넘지 않게 한다.
_LIVE_STEP = Decimal("1E-12")
_LIVE_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingHistory:
    """학습에만 쓰는 긴 시세와 배우기 시작하는 날. 예측과 고르는 날은 따로 준 시세로 한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    data: DailyMarketData
    first_day: date


@dataclass(frozen=True, slots=True, kw_only=True)
class TrancheTarget:
    """몫 하나가 고른 날과 그 목표 비중.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    choice_day: date
    target: TargetWeights
    chooses_today: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveTargets:
    """결정하는 날 종가까지의 시세로 낸, 다음 거래일에 맞출 목표 비중.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    close_day: date
    experiment: Experiment
    predictions: PredictionTable
    tranches: tuple[TrancheTarget, ...]
    target: TargetWeights
    held_predictions: PredictedDay | None = None


def make_live_targets(
    *,
    data: DailyMarketData,
    close_day: date,
    experiment: Experiment,
    settings: ResearchSettings,
    history: TrainingHistory | None = None,
    held_stocks: Sequence[Instrument] = (),
) -> LiveTargets:
    """결정하는 날까지의 시세로 학습하고, 몫마다 고르는 날을 예측해 계좌의 목표 비중을 낸다.

    history를 주면 마지막 training_days일이 아니라 그 시세의 첫날부터 모두 배운다.
    held_stocks는 close_day의 분석용 예측에만 더한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    if not isinstance(settings, ResearchSettings):
        raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
    refuse_tool_columns(experiment, "for the day's targets")
    if not experiment.is_tradable:
        raise ValueError(f"{experiment.prediction_name} cannot be traded")
    past = PastMarketData(data, close_day)
    trading_days = past.trading_days()
    if not trading_days or trading_days[-1] != close_day:
        raise ValueError(f"{close_day} is not a trading day of the market data")
    needed = experiment.training_days + experiment.window - 1
    if len(trading_days) < needed:
        raise ValueError(
            f"training needs {needed} trading days up to {close_day}, got {len(trading_days)}"
        )
    schedule = make_schedule(experiment.horizon_days, settings)
    choice_days = sorted(set(schedule.choice_days(trading_days)))
    with tempfile.TemporaryDirectory(prefix="roboframework-models-") as directory:
        folder = Path(directory) / "live"
        if history is None:
            model = _fit(past, experiment, trading_days[-experiment.training_days], close_day, _LIVE_VERSION)
        else:
            model = _fit_all(history, experiment, _all_days(history, experiment, close_day), _LIVE_VERSION)
        save_experiment_model(model, folder)
        del model
        model = load_experiment_model(folder)
        table = _to_table(experiment, predict_days(model, past, choice_days))
        held_predictions = _held_prediction(model, past, close_day, held_stocks)
        del model
    strategies = make_strategies(table, experiment.horizon_days, settings)
    tranches = []
    # make_strategies는 일정의 차례대로 몫마다 전략 하나를 만든다.
    for offset, strategy in zip(schedule.offsets, strategies, strict=True):
        day = find_choice_day(trading_days, experiment.horizon_days, offset)
        tranches.append(
            TrancheTarget(
                choice_day=day, target=strategy.decide(past), chooses_today=day == close_day
            )
        )
    tranches.sort(key=lambda item: item.choice_day)
    return LiveTargets(
        close_day=close_day,
        experiment=experiment,
        predictions=table,
        tranches=tuple(tranches),
        target=_average(past, [item.target for item in tranches]),
        held_predictions=held_predictions,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ForwardPredictions:
    """홀드아웃 뒤의 날마다 워크포워드로 낸 예측과, 날마다 그 예측을 낸 모델의 학습 마지막 날.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    predictions: PredictionTable
    model_days: Mapping[date, date]
    held_predictions: PredictedDay | None = None
    expanded_close: PredictedDay | None = None


def predict_forward(
    *,
    data: DailyMarketData,
    experiment: Experiment,
    first: date,
    last: date,
    retrain_days: int = 20,
    models_dir: str | os.PathLike[str] | None = None,
    history: TrainingHistory | None = None,
    held_stocks: Sequence[Instrument] = (),
    apply_held_stocks: bool = False,
) -> ForwardPredictions:
    """first부터 last까지 날마다, 그날보다 정답까지의 날 이상 앞에서 끝난 학습으로 예측한다.

    history를 주면 구간마다 그 시세의 첫날부터 모두 배운다.
    held_stocks는 last의 분석용 예측에만 더한다. apply_held_stocks면 그 계산의 전체 종목 예측도 돌려준다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    refuse_tool_columns(experiment, "for walk-forward predictions after the holdout")
    if isinstance(retrain_days, bool) or not isinstance(retrain_days, int) or retrain_days < 1:
        raise ValueError(f"retrain_days must be a positive integer, got {retrain_days!r}")
    past = PastMarketData(data, last)
    trading_days = past.trading_days()
    start = bisect_left(trading_days, first)
    if start == len(trading_days):
        raise ValueError(f"no trading day from {first} to {last}")
    needed = experiment.training_days + experiment.window - 1
    if start - experiment.answer_days + 1 < needed:
        raise ValueError(
            f"the first model before {trading_days[start]} needs {needed} trading days of training"
        )
    predicted: dict[date, PredictedDay] = {}
    model_days: dict[date, date] = {}
    held_predictions = None
    expanded_close = None
    # 실험 ID는 씨앗을 빼므로, 모델 폴더는 씨앗까지 든 실험 파일의 내용으로 나눈다.
    key = hashlib.sha256(experiment_to_json(experiment).encode("utf-8")).hexdigest()[:16]
    with tempfile.TemporaryDirectory(prefix="roboframework-models-") as directory:
        for block in range(start, len(trading_days), retrain_days):
            # 구간의 첫날보다 A일 앞에서 끝난 학습이라, 구간의 모든 날이 배우지 않은 날이다.
            end = block - experiment.answer_days
            training = (
                (trading_days[end - experiment.training_days + 1], trading_days[end])
                if history is None
                else _all_days(history, experiment, trading_days[end])
            )
            name = f"{key}-{training[0].isoformat()}-{training[1].isoformat()}"
            folder = Path(models_dir if models_dir is not None else directory) / name
            if not folder.is_dir():
                if history is None:
                    model = _fit(past, experiment, *training, _LIVE_VERSION)
                else:
                    model = _fit_all(history, experiment, training, _LIVE_VERSION)
                save_experiment_model(model, folder)
                del model
            days = list(trading_days[block : block + retrain_days])
            model = load_experiment_model(folder)
            predicted |= predict_days(model, past, days)
            if days[-1] == last:
                if apply_held_stocks and held_stocks:
                    expanded_close = predict_days(model, past, (last,), held_by_day={last: held_stocks})[last]
                    held_predictions = PredictedDay(
                        predictions={
                            item: expanded_close.predictions[item]
                            for item in held_stocks
                            if item in expanded_close.predictions
                        },
                        risk_free=expanded_close.risk_free,
                    )
                else:
                    held_predictions = _held_prediction(model, past, last, held_stocks)
            del model
            model_days.update(dict.fromkeys(days, training[1]))
    return ForwardPredictions(
        predictions=_to_table(experiment, predicted),
        model_days=model_days,
        held_predictions=held_predictions,
        expanded_close=expanded_close,
    )


def _held_prediction(
    model: ExperimentModel, past: PastMarketData, day: date, held_stocks: Sequence[Instrument]
) -> PredictedDay | None:
    if not held_stocks:
        return None
    try:
        return predict_held_stocks(model, past, day, held_stocks)
    except (ArithmeticError, ModelError, OSError, ValueError) as error:
        # 모델 호출은 메모리 부족 같은 실행 오류도 ModelError에 원인으로 담는다.
        cause = error.__cause__ if isinstance(error, ModelError) else error
        if cause is not None and not isinstance(cause, (ArithmeticError, OSError, ValueError)):
            raise
        if isinstance(cause, OSError) and cause.errno == errno.ENOMEM:
            raise
        # 추가 분석이 실패해도 이미 계산한 기본 예측은 쓸 수 있다.
        return None


def _average(past: PastMarketData, targets: Sequence[TargetWeights]) -> TargetWeights:
    """몫의 목표를 같은 무게로 더한다. 버린 자리는 원화 현금에 둔다."""
    totals: dict[Instrument, Decimal] = {}
    for target in targets:
        for instrument, weight in target.weights.items():
            totals[instrument] = totals.get(instrument, Decimal(0)) + weight
    count = len(targets)
    weights = {
        instrument: (total / count).quantize(_LIVE_STEP, rounding=ROUND_FLOOR)
        for instrument, total in totals.items()
    }
    weights = {instrument: weight for instrument, weight in weights.items() if weight > 0}
    cash = 1 - sum(weights.values(), Decimal(0))
    return TargetWeights(as_of=past.as_of, weights=weights, cash={Currency.KRW: cash})


def make_schedule(horizon_days: int, settings: ResearchSettings) -> TrancheSchedule:
    """예측 기간과 연구 설정의 몫의 수로 정한 일정.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    return TrancheSchedule.at_least(horizon_days, settings.tranche_count)


def make_strategies(
    predictions: PredictionTable, horizon_days: int, settings: ResearchSettings
) -> list[ModelStrategy]:
    """연구 설정의 고정된 정책으로, 몫마다 다른 날에 다시 고르는 전략.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    schedule = make_schedule(horizon_days, settings)
    # 합친 예측은 고르는 순서가 값과 달라, 살 종목을 미리 그 순서로 추린다.
    shortlist = predictions.shortlist(settings.holding_count)
    policy = TopEqualWeightPolicy(count=settings.holding_count, horizon_days=horizon_days)
    return [
        ModelStrategy(
            predictions=shortlist,
            policy=policy,
            rebalance_days=horizon_days,
            offset=offset,
        )
        for offset in schedule.offsets
    ]


def require_fitting_gap(experiment: Experiment, settings: ResearchSettings) -> None:
    """통계량 창과 정답에 필요한 날이 고정된 간격에 들어가는지 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    needed = experiment.window + experiment.answer_days
    if needed > settings.gap_days:
        raise ValueError(
            f"feature window and days until the answer need {needed} days, "
            f"more than the gap of {settings.gap_days} days"
        )


def _plan(
    data: DailyMarketData, as_of: date, experiment: Experiment, settings: ResearchSettings
) -> tuple[HoldoutSplit, tuple[WalkForwardFold, ...]]:
    """학습은 오래 걸리므로 틀린 설정은 시세를 읽기 전에 알린다."""
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    if not isinstance(settings, ResearchSettings):
        raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
    require_fitting_gap(experiment, settings)
    split = split_holdout(data.trading_days(), as_of=as_of, gap_days=settings.gap_days)
    validation_days = experiment.validation_days
    folds = walk_forward(
        PastMarketData(data, split.open_end).trading_days(),
        training_days=experiment.training_days,
        validation_days=validation_days,
        # 학습의 정답과 겹치지 않고, 검증 첫날에 물려받을 종목도 학습 뒤에 고르게 하는 길이다.
        gap_days=experiment.answer_days,
    )
    if len(folds) * validation_days < settings.comparison_days:
        raise ValueError(
            f"{len(folds)} folds of {validation_days} days do not cover "
            f"the comparison period of {settings.comparison_days} days"
        )
    return split, folds


def _train(
    data: PastMarketData,
    experiment: Experiment,
    fold: WalkForwardFold,
    folder: Path,
    version: str,
    tool_columns: Mapping[str, ToolColumn] | None,
) -> None:
    """학습해 저장한다. 모델 객체는 돌려주지 않아 함께 사라진다."""
    model = _fit(
        data, experiment, fold.training_start, fold.training_end, version, tool_columns=tool_columns
    )
    save_experiment_model(model, folder)


def _all_days(history: TrainingHistory, experiment: Experiment, end: date) -> tuple[date, date]:
    """history의 첫날부터 통계량의 창이 찬 날과 end. 시험한 길이보다 짧거나 첫날의 자료가 없으면 ValueError."""
    days = PastMarketData(history.data, end).trading_days()
    first = bisect_left(days, history.first_day)
    if first == len(days) or days[first] != history.first_day or days[-1] != end:
        raise ValueError(f"the training history does not have both {history.first_day} and {end}")
    start = first + experiment.window - 1
    if len(days) - start < experiment.training_days:
        raise ValueError(
            f"the training history from {history.first_day} to {end} has fewer than the "
            f"{experiment.training_days} training days of the experiment"
        )
    return days[start], end


def _fit_all(
    history: TrainingHistory, experiment: Experiment, training: tuple[date, date], version: str
) -> ExperimentModel:
    past = PastMarketData(history.data, training[1])
    days = past.trading_days()
    return _fit(past, experiment, *training, version, day_count=len(days) - bisect_left(days, training[0]))


def _fit(
    data: PastMarketData,
    experiment: Experiment,
    start: date,
    end: date,
    version: str,
    *,
    day_count: int | None = None,
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> ExperimentModel:
    """day_count는 학습할 거래일 수. 주지 않으면 실험의 training_days다."""
    past = PastMarketData(data, end)
    length = (day_count or experiment.training_days) + experiment.window - 1
    return train_experiment(
        experiment,
        past.trading_days()[-length:],
        past.daily_series(
            length, full_bars=experiment.uses_full_bars, external=experiment.external_inputs
        ),
        start=start,
        end=end,
        version=version,
        rates=past.risk_free_rates(length),
        indexes=past.index_closes(experiment.indexes, length) if experiment.indexes else None,
        tool_columns=tool_columns,
    )


def _validation_days(
    data: PastMarketData,
    fold: WalkForwardFold,
    experiment: Experiment,
    settings: ResearchSettings,
    *,
    is_first: bool,
) -> list[date]:
    """검증 구간의 날. 첫 구간은 검증 첫날에 물려받을, 몫마다 고르는 날을 앞에 더한다."""
    trading_days = data.trading_days()
    start = bisect_left(trading_days, fold.validation_start)
    stop = start + experiment.validation_days
    days = list(trading_days[start:stop])
    if is_first:
        schedule = make_schedule(experiment.horizon_days, settings)
        days = schedule.choice_days(trading_days[:start]) + days
    return days


def _run_periods(
    data: PastMarketData,
    table: PredictionTable,
    horizon_days: int,
    settings: ResearchSettings,
    validation_start: date,
) -> tuple[PeriodResult, PeriodResult]:
    """비교 기간과 검증 구간 전체를 저마다 새 현금으로 실행한다."""
    comparison_start = data.trading_days()[-settings.comparison_days]
    return (
        _run_period(data, table, horizon_days, settings, comparison_start),
        _run_period(data, table, horizon_days, settings, validation_start),
    )


def _run_period(
    data: PastMarketData,
    table: PredictionTable,
    horizon_days: int,
    settings: ResearchSettings,
    start: date,
) -> PeriodResult:
    end = data.last_day
    schedule = make_schedule(horizon_days, settings)
    fills = settings.fills()
    benchmark = run_benchmark(data, start, end)
    # 체결 씨앗마다 돌린다. 첫 씨앗의 실행이 결과의 나머지 값을 낸다.
    backtests = [
        run_tranches(
            data=data,
            strategies=make_strategies(table, horizon_days, settings),
            start=start,
            end=end,
            initial_cash=settings.initial_cash,
            cost_model=settings.cost_model,
            skip_threshold=settings.skip_threshold,
            annualization=settings.annualization,
            fill=fill,
        )
        for fill in fills
    ]
    sharpes = [
        adjusted_sharpe(
            daily_returns(item.records, initial_equity=item.initial_equity),
            benchmark,
            annualization=settings.annualization,
        )
        for item in backtests
    ]
    costs = [
        measure_costs(
            item.records, item.costs, initial_equity=item.initial_equity, annualization=settings.annualization
        )
        for item in backtests
    ]
    spread = measure_spread(
        fills,
        {"adjusted_sharpe": sharpes, "total_return": [item.total_return for item in costs]},
    )
    backtest = backtests[0]
    days = data.trading_days()
    # 결정은 바로 전 거래일에 하므로, 쓴 고르는 날도 하루 앞에서 찾는다.
    first = bisect_left(days, start)
    choices = {
        day for stop in range(first, len(days)) for day in schedule.choice_days(days[:stop])
    }
    return PeriodResult(
        backtest=backtest,
        # 순위와 우연의 기준이 쓰는 값은 씨앗마다의 값의 평균이다.
        adjusted_sharpe=sharpes[0] if spread is None else spread.values["adjusted_sharpe"].mean,
        costs=costs[0],
        references=run_references(
            data,
            settings,
            backtest,
            schedule=schedule,
            benchmark=benchmark,
        ),
        choice_count=len(choices),
        fills=spread,
    )


def _future_returns(
    data: PastMarketData, universes: Mapping[date, Collection[Instrument]], experiment: Experiment
) -> Mapping[date, Mapping[Instrument, float]]:
    """날마다의 종목군의 앞으로의 수익률. 정답은 모두 data 안에서 나와야 한다."""
    days = data.trading_days()
    length = len(days) - bisect_left(days, min(universes))
    return compute_experiment_future_returns(
        experiment,
        days[-length:],
        data.daily_series(length, full_bars=experiment.uses_full_bars),
        universes,
    )


def _score_fold(
    data: PastMarketData,
    experiment: Experiment,
    settings: ResearchSettings,
    fold: WalkForwardFold,
    folder: Path,
    predicted: Mapping[date, PredictedDay],
    returns: Mapping[date, Mapping[Instrument, float]],
    whole: PeriodResult | None,
    base: Mapping[date, Collection[Instrument]],
    tool_columns: Mapping[str, ToolColumn] | None,
) -> FoldResult:
    model = load_experiment_model(folder)
    metrics = model.manifest.evaluations[0].metrics
    average = metrics["average_universe_return"]
    past = PastMarketData(data, fold.training_end)
    training_days = past.trading_days()[-experiment.training_days : -experiment.answer_days]
    training = predict_days(model, past, training_days, tool_columns=tool_columns)
    validation = {
        day: predicted[day]
        for day in returns
        if fold.validation_start <= day <= fold.validation_end
    }
    inside = {
        day: item
        for day, item in predicted.items()
        if fold.validation_start <= day <= fold.validation_end
    }
    picks = _find_picks(data, inside, experiment, settings)
    total_return, index_return = (None, None) if whole is None else _cut(whole.backtest, fold)
    return FoldResult(
        fold=fold,
        model_version=model.manifest.version,
        training_day_count=int(metrics["day_count"]),
        training=_score(
            training,
            _future_returns(
                past,
                {day: item.predictions.keys() for day, item in training.items()},
                experiment,
            ),
            average,
            _find_picks(data, training, experiment, settings),
        ),
        validation=_score(
            validation,
            returns,
            average,
            {day: weights for day, weights in picks.items() if day in validation},
        ),
        total_return=total_return,
        index_return=index_return,
        training_device=model.training_device,
        inference_device=model.inference_device,
        calibration=model.calibration,
        calibration_slope=measure_slope(
            {day: item.predictions for day, item in validation.items()},
            {day: returns[day] for day in validation},
        )
        if _has_stock_share(model.calibration)
        else None,
        base_universe_share=measure_universe_share(
            {day: item.predictions.keys() for day, item in inside.items()}, base
        ),
        # 크기를 맞추는 실험은 모두 매매할 수 있어 백테스트가 있다.
        kelly=None
        if model.calibration is None or whole is None
        else measure_kelly(
            data,
            picks,
            {day: item.predictions for day, item in inside.items()},
            model.calibration,
            horizon_days=experiment.horizon_days,
            stock_shares={
                record.day: float(1 - record.cash / record.equity)
                for record in whole.backtest.records
            },
        ),
    )


def _has_stock_share(calibration: Calibration | None) -> bool:
    """종목의 몫이 남아 있으면 참. 두 배율이 0이면 순서를 지키려고 뺀 아주 작은 차이뿐이다."""
    return calibration is not None and (
        calibration.stock.low_scale > 0 or calibration.stock.high_scale > 0
    )


def _score(
    days: Mapping[date, PredictedDay],
    returns: Mapping[date, Mapping[Instrument, float]],
    average_return: float,
    picks: Mapping[date, Collection[Instrument]],
) -> PredictionScore:
    risk_free = {day: item.risk_free for day, item in days.items() if item.risk_free is not None}
    return score_predictions(
        {day: item.predictions for day, item in days.items()},
        returns,
        risk_free=risk_free or None,
        average_return=average_return,
        picks=picks,
    )


def _find_picks(
    data: PastMarketData,
    days: Mapping[date, PredictedDay],
    experiment: Experiment,
    settings: ResearchSettings,
) -> Mapping[date, Mapping[Instrument, Decimal]]:
    """고르는 날마다 정책이 비중을 준 종목과 그 비중."""
    if not experiment.is_tradable:
        return {}
    strategies = make_strategies(_to_table(experiment, days), experiment.horizon_days, settings)
    picks = {}
    for day in days:
        market = PastMarketData(data, day)
        # 하루에 고르는 몫은 많아야 하나다.
        for strategy in strategies:
            if strategy.trades_after(market):
                weights = strategy.decide(market).weights
                picks[day] = {item: weight for item, weight in weights.items() if weight > 0}
    return picks


def _to_table(experiment: Experiment, days: Mapping[date, PredictedDay]) -> PredictionTable:
    return PredictionTable(
        prediction_name=experiment.prediction_name,
        days={day: item.predictions for day, item in days.items()},
    )


def _cut(backtest: BacktestResult, fold: WalkForwardFold) -> tuple[float, float]:
    """이어서 실행한 결과에서 이 구간만의 총수익률과 지수 수익률."""
    equity, index = backtest.initial_equity, backtest.initial_index
    last = backtest.records[0]
    for record in backtest.records:
        if record.day < fold.validation_start:
            equity, index = record.equity, record.index_value
        elif record.day <= fold.validation_end:
            last = record
    return float(last.equity / equity - 1), float(last.index_value / index - 1)
