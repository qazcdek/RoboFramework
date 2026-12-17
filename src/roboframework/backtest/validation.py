"""실험 하나를 워크포워드로 학습하고, 예측을 다 적은 뒤 백테스트하고 채점한다.

@doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
"""

import os
import tempfile
from bisect import bisect_left
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from roboframework.features.future import compute_future_returns
from roboframework.market import Instrument
from roboframework.models import (
    DeviceUse,
    Experiment,
    ExperimentModel,
    TopEqualWeightPolicy,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
)

from .comparison import adjusted_sharpe, run_benchmark
from .market_data import DailyMarketData, PastMarketData
from .metrics import daily_returns
from .model_strategy import ModelStrategy, find_choice_day
from .predictions import PredictedDay, PredictionTable, predict_days
from .references import References, run_references
from .research import ResearchSettings
from .runner import BacktestResult, run_backtest
from .scoring import PredictionScore, score_predictions
from .splits import HoldoutSplit, WalkForwardFold, split_holdout, walk_forward


@dataclass(frozen=True, slots=True, kw_only=True)
class PeriodResult:
    """구간을 이어 새 현금으로 한 번 실행한 결과.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    backtest: BacktestResult
    adjusted_sharpe: float
    references: References
    choice_count: int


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
    comparison: PeriodResult | None
    whole: PeriodResult | None


def run_walk_forward(
    *, data: DailyMarketData, as_of: date, experiment: Experiment, settings: ResearchSettings
) -> WalkForwardResult:
    """구간마다 학습과 예측을 마치고, 모든 예측이 끝난 뒤에 백테스트하고 채점한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    split, folds = _plan(data, as_of, experiment, settings)
    open_data = PastMarketData(data, split.open_end)
    with tempfile.TemporaryDirectory(prefix="roboframework-models-") as directory:
        folders = [Path(directory) / f"fold-{number}" for number in range(1, len(folds) + 1)]
        predicted: dict[date, PredictedDay] = {}
        # 구간 하나를 예측까지 마친 뒤에 다음을 학습해야, 뒤 구간의 학습 자료에 든 앞 구간의
        # 검증 기간을 모델이 기억했다가 쓰지 못한다.
        for number, (fold, folder) in enumerate(zip(folds, folders, strict=True), start=1):
            _train(open_data, experiment, fold, folder, f"0.0.{number}")
            days = _validation_days(open_data, fold, experiment, is_first=number == 1)
            predicted |= predict_days(load_experiment_model(folder), open_data, days)
        table = _to_table(experiment, predicted)
        comparison = whole = None
        if experiment.is_tradable:
            start = open_data.trading_days()[-settings.comparison_days]
            comparison = _run_period(open_data, table, experiment, settings, start)
            whole = _run_period(open_data, table, experiment, settings, folds[0].validation_start)
        # 정답이 열린 구간 안에서 나오는 날만 채점한다.
        answered = open_data.trading_days()[: -experiment.horizon_days]
        returns = _future_returns(
            open_data,
            {day: table.on(day).keys() for day in answered if day >= folds[0].validation_start},
            experiment.horizon_days,
        )
        results = tuple(
            _score_fold(
                open_data, experiment, settings, fold, folder, predicted, returns, whole
            )
            for fold, folder in zip(folds, folders, strict=True)
        )
    return WalkForwardResult(
        experiment=experiment,
        settings=settings,
        split=split,
        folds=results,
        predictions=table,
        comparison=comparison,
        whole=whole,
    )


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
    split, _ = _plan(data, as_of, experiment, settings)
    open_data = PastMarketData(data, split.open_end)
    start = open_data.trading_days()[-experiment.training_days]
    model = _fit(open_data, experiment, start, split.open_end, version)
    save_experiment_model(model, folder)


def make_strategy(
    predictions: PredictionTable, experiment: Experiment, settings: ResearchSettings
) -> ModelStrategy:
    """연구 설정의 고정된 정책으로, 예측 기간마다 다시 고르는 전략.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    horizon = experiment.horizon_days
    return ModelStrategy(
        predictions=predictions,
        policy=TopEqualWeightPolicy(count=settings.holding_count, horizon_days=horizon),
        rebalance_days=horizon,
    )


def require_fitting_gap(experiment: Experiment, settings: ResearchSettings) -> None:
    """통계량 창과 예측 기간이 고정된 간격에 들어가는지 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    needed = experiment.window + experiment.horizon_days
    if needed > settings.gap_days:
        raise ValueError(
            f"feature window and horizon need {needed} days, "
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
        gap_days=settings.gap_days,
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
) -> None:
    """학습해 저장한다. 모델 객체는 돌려주지 않아 함께 사라진다."""
    model = _fit(data, experiment, fold.training_start, fold.training_end, version)
    save_experiment_model(model, folder)


def _fit(
    data: PastMarketData, experiment: Experiment, start: date, end: date, version: str
) -> ExperimentModel:
    past = PastMarketData(data, end)
    length = experiment.training_days + experiment.window - 1
    return train_experiment(
        experiment,
        past.trading_days()[-length:],
        past.daily_series(length, full_bars=experiment.uses_full_bars),
        start=start,
        end=end,
        version=version,
    )


def _validation_days(
    data: PastMarketData, fold: WalkForwardFold, experiment: Experiment, *, is_first: bool
) -> list[date]:
    """검증 구간의 날. 첫 구간은 검증 첫날에 물려받을 고르는 날을 앞에 더한다."""
    trading_days = data.trading_days()
    start = bisect_left(trading_days, fold.validation_start)
    stop = start + experiment.validation_days
    days = list(trading_days[start:stop])
    if is_first:
        days.insert(0, find_choice_day(trading_days[:start], experiment.horizon_days))
    return days


def _run_period(
    data: PastMarketData,
    table: PredictionTable,
    experiment: Experiment,
    settings: ResearchSettings,
    start: date,
) -> PeriodResult:
    end = data.last_day
    backtest = run_backtest(
        data=data,
        strategy=make_strategy(table, experiment, settings),
        start=start,
        end=end,
        initial_cash=settings.initial_cash,
        cost_model=settings.cost_model,
        skip_threshold=settings.skip_threshold,
        annualization=settings.annualization,
    )
    days = data.trading_days()
    # 결정은 바로 전 거래일에 하므로, 쓴 고르는 날도 하루 앞에서 찾는다.
    first = bisect_left(days, start)
    choices = {
        find_choice_day(days[:stop], experiment.horizon_days) for stop in range(first, len(days))
    }
    benchmark = run_benchmark(data, start, end)
    return PeriodResult(
        backtest=backtest,
        adjusted_sharpe=adjusted_sharpe(
            daily_returns(backtest.records, initial_equity=backtest.initial_equity),
            benchmark,
            annualization=settings.annualization,
        ),
        references=run_references(
            data,
            settings,
            backtest,
            rebalance_days=experiment.horizon_days,
            benchmark=benchmark,
        ),
        choice_count=len(choices),
    )


def _future_returns(
    data: PastMarketData, universes: Mapping[date, Collection[Instrument]], horizon_days: int
) -> Mapping[date, Mapping[Instrument, float]]:
    """날마다의 종목군의 앞으로의 수익률. 정답은 모두 data 안에서 나와야 한다."""
    days = data.trading_days()
    length = len(days) - bisect_left(days, min(universes))
    return compute_future_returns(
        days[-length:], data.daily_series(length), universes, horizon_days=horizon_days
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
) -> FoldResult:
    model = load_experiment_model(folder)
    metrics = model.manifest.evaluations[0].metrics
    average = metrics["average_universe_return"]
    past = PastMarketData(data, fold.training_end)
    training_days = past.trading_days()[-experiment.training_days : -experiment.horizon_days]
    training = predict_days(model, past, training_days)
    validation = {
        day: predicted[day]
        for day in returns
        if fold.validation_start <= day <= fold.validation_end
    }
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
                experiment.horizon_days,
            ),
            average,
            _find_picks(data, training, experiment, settings),
        ),
        validation=_score(
            validation, returns, average, _find_picks(data, validation, experiment, settings)
        ),
        total_return=total_return,
        index_return=index_return,
        training_device=model.training_device,
        inference_device=model.inference_device,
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
) -> Mapping[date, Collection[Instrument]]:
    """고르는 날마다 정책이 비중을 준 종목."""
    if not experiment.is_tradable:
        return {}
    strategy = make_strategy(_to_table(experiment, days), experiment, settings)
    picks = {}
    for day in days:
        market = PastMarketData(data, day)
        if strategy.trades_after(market):
            weights = strategy.decide(market).weights
            picks[day] = [instrument for instrument, weight in weights.items() if weight > 0]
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
