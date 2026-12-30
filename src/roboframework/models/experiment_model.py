"""실험대로 학습한 예측 모델과 그 학습.

@doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
"""

import math
import statistics
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import cast

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    ExampleDay,
    FeatureDay,
    FeatureValue,
    FloatSequence,
    PartKind,
    Target,
    ToolColumn,
    TrainingExamples,
    calendar_days,
    compute_selected_features,
    find_part,
    risk_free_name,
)
from roboframework.features.future import compute_future_open_returns, compute_future_returns
from roboframework.market import AssetClass, BarInterval, Instrument, Market

from .architecture import (
    Architecture,
    FittedModel,
    choose_architecture_device,
    fit_architecture,
)
from ._time_blocks import split_time_blocks
from .base import PredictionModel
from .calibration import MIN_HORIZONS, Calibration, fit_market_share, fit_stock_share
from .devices import Device, DeviceUse
from .experiment import Experiment
from .fitted_features import FittedValues, add_fitted_columns, check_fitted, fit_fitted_features
from .manifest import (
    DataRequirement,
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Period,
)
from .rank_linear import UNMEASURED_CONFIDENCE
from .training import training_day_range
from .values import Observation, Prediction

_CPU = DeviceUse(device=Device.CPU)

type _Rows = Mapping[Instrument, Mapping[str, FeatureValue]]


class ExperimentModel(PredictionModel):
    """구조가 낸 예측을 수익률로 되돌리고 무위험 수익률을 빼는 예측 모델.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """

    def __init__(
        self,
        *,
        experiment: Experiment,
        fitted: FittedModel,
        manifest: ModelManifest,
        training_device: DeviceUse = _CPU,
        inference_device: DeviceUse = _CPU,
        calibration: Calibration | None = None,
        fitted_features: FittedValues | None = None,
    ) -> None:
        for value, expected, name in (
            (experiment, Experiment, "experiment"),
            (fitted, FittedModel, "fitted"),
            (manifest, ModelManifest, "manifest"),
            (training_device, DeviceUse, "training_device"),
            (inference_device, DeviceUse, "inference_device"),
        ):
            if not isinstance(value, expected):
                raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")
        for name, wanted in _manifest_fields(experiment, manifest.markets).items():
            if getattr(manifest, name) != wanted:
                raise ValueError(
                    f"manifest {name} must be {wanted!r} for this experiment, "
                    f"got {getattr(manifest, name)!r}"
                )
        if calibration is not None and not isinstance(calibration, Calibration):
            raise TypeError(f"calibration must be Calibration, got {type(calibration).__name__}")
        if (calibration is None) != (experiment.calibration is None):
            raise ValueError("calibration must be given exactly when the experiment asks for it")
        fitted_features = {} if fitted_features is None else fitted_features
        check_fitted(experiment, fitted_features)
        self._fitted_features = MappingProxyType(dict(fitted_features))
        self._calibration = calibration
        self._experiment = experiment
        self._fitted = fitted
        self._manifest = manifest
        self._training_device = training_device
        self._inference_device = inference_device
        self._columns = experiment.observed_columns
        self._target = cast(Target, find_part(PartKind.TARGET, experiment.target.name))

    @property
    def manifest(self) -> ModelManifest:
        """이 모델의 설명서."""
        return self._manifest

    @property
    def experiment(self) -> Experiment:
        """이 모델을 학습한 실험."""
        return self._experiment

    @property
    def fitted(self) -> FittedModel:
        """학습된 구조."""
        return self._fitted

    @property
    def training_device(self) -> DeviceUse:
        """학습한 장치."""
        return self._training_device

    @property
    def inference_device(self) -> DeviceUse:
        """이 객체가 예측하는 장치."""
        return self._inference_device

    @property
    def calibration(self) -> Calibration | None:
        """예측의 크기를 맞춘 값. 맞추지 않는 실험이면 None."""
        return self._calibration

    @property
    def fitted_features(self) -> FittedValues:
        """학습 자료로 맞춘 통계량의 열마다 맞춘 숫자. 없으면 비어 있다."""
        return self._fitted_features

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        instruments, day = _to_feature_day(self._columns, observation.features)
        # 저장한 숫자를 그대로 쓰고 예측할 때 다시 맞추지 않는다.
        day = add_fitted_columns(self._experiment, day, self._fitted_features)
        values: Sequence[float] = self._fitted.predict(day)
        if self._experiment.is_tradable:
            returns = self._target.to_returns(values, day, self._experiment.target.params)
            if self._calibration is None:
                rate = _shared(observation.features, risk_free_name(self._experiment.horizon_days))
                values = [value - rate for value in returns]
            else:
                # 시장의 몫을 구할 때 무위험 수익률을 이미 뺐다.
                values = self._calibration.apply(returns)
        if len(values) != len(instruments):
            raise ValueError(f"model gave {len(values)} predictions for {len(instruments)} rows")
        return {
            instrument: Prediction(value=value, confidence=UNMEASURED_CONFIDENCE)
            for instrument, value in zip(instruments, values, strict=True)
        }


def compute_experiment_features(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    *,
    rates: Mapping[date, Decimal] | None = None,
    indexes: Mapping[str, Mapping[date, Decimal]] | None = None,
    tool_columns: Mapping[str, ToolColumn] | None = None,
    held_by_day: Mapping[date, Collection[Instrument]] | None = None,
) -> dict[date, dict[Instrument, dict[str, FeatureValue]]]:
    """실험의 종목군과 통계량. 매매할 수 있는 실험이면 무위험 수익률도 넣는다.

    지수 종가를 쓰는 통계량이 있으면 indexes에 그 지수의 날짜별 종가가 있어야 한다. 격리에서 계산한 열을
    쓰는 실험이면 tool_columns에 그 열이 있어야 한다.
    held_by_day를 주면 그날의 입력을 갖춘 보유 주식을 기본 종목군에 더한다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if experiment.is_tradable and rates is None:
        raise ValueError("a tradable experiment needs rates")
    return _compute(
        experiment,
        trading_days,
        series,
        days,
        rates if experiment.is_tradable else None,
        indexes,
        tool_columns,
        held_by_day=held_by_day,
    )


def compute_experiment_future_returns(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    universes: Mapping[date, Collection[Instrument]],
) -> dict[date, dict[Instrument, float]]:
    """실험의 예측 대상이 재는 방법으로 구한 앞으로의 수익률. 학습과 채점의 정답으로만 쓴다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    target = cast(Target, find_part(PartKind.TARGET, experiment.target.name))
    compute = compute_future_open_returns if target.buys_at_next_open else compute_future_returns
    return compute(trading_days, series, universes, horizon_days=experiment.horizon_days)


def train_experiment(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
    version: str,
    device: str | None = None,
    rates: Mapping[date, Decimal] | None = None,
    indexes: Mapping[str, Mapping[date, Decimal]] | None = None,
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> ExperimentModel:
    """학습 기간 안의 자료로 실험의 구조를 학습하고 설명서를 채운다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    is_calibrated = experiment.calibration is not None
    if is_calibrated and rates is None:
        raise ValueError("an experiment with calibration needs rates of the training days")
    architecture = cast(
        Architecture, find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    )
    # 장치를 쓸 수 없으면 오래 걸리는 통계량 계산 전에 알린다.
    use = choose_architecture_device(architecture, device)
    horizon = experiment.horizon_days
    days = training_day_range(trading_days, start, end, experiment.answer_days)
    computed = _compute(
        experiment,
        trading_days,
        series,
        days,
        rates if is_calibrated else None,
        indexes,
        tool_columns,
    )
    features = {day: rows for day, rows in computed.items() if rows}
    if not features:
        raise ValueError(f"no day from {start} to {end} has both a universe and an answer")
    returns = compute_experiment_future_returns(experiment, trading_days, series, features)
    columns = experiment.observed_columns
    target = cast(Target, find_part(PartKind.TARGET, experiment.target.name))
    examples = []
    actual = []
    for day, rows in features.items():
        instruments, feature_day = _to_feature_day(columns, rows)
        row_returns = tuple(returns[day][instrument] for instrument in instruments)
        actual.append(row_returns)
        if is_calibrated:
            # 시장의 몫은 따로 정하므로 구조는 종목의 몫만 배운다.
            average = statistics.fmean(row_returns)
            row_returns = tuple(value - average for value in row_returns)
        targets = tuple(target.label(row_returns, feature_day, experiment.target.params))
        if len(targets) != len(instruments) or not all(map(math.isfinite, targets)):
            raise ValueError(f"target {target.name} must give one finite value per row")
        examples.append(ExampleDay(features=feature_day, targets=targets))
    # 맞추는 통계량은 이 구간의 학습 자료로만 맞추고, 그 열을 붙여 구조에 넘긴다.
    fitted_features = fit_fitted_features(
        experiment,
        TrainingExamples(
            columns=columns,
            horizon_days=horizon,
            answer_days=experiment.answer_days,
            days=tuple(examples),
        ),
    )
    examples = [
        ExampleDay(
            features=add_fitted_columns(experiment, example.features, fitted_features),
            targets=example.targets,
        )
        for example in examples
    ]
    columns = experiment.columns

    def fit(chosen: Sequence[ExampleDay]) -> FittedModel:
        return fit_architecture(
            architecture,
            TrainingExamples(
                columns=columns,
                horizon_days=horizon,
                answer_days=experiment.answer_days,
                days=tuple(chosen),
            ),
            experiment.architecture.params,
            experiment.seed,
            use.device,
        )

    calibration = None
    if is_calibrated:
        name = risk_free_name(horizon)
        excess = [
            statistics.fmean(values) - _shared(rows, name)
            for values, rows in zip(actual, features.values(), strict=True)
        ]
        calibration = Calibration(
            market=fit_market_share(excess, horizon),
            stock=fit_stock_share(
                _predict_unlearned_days(fit, examples, target, experiment), actual, horizon
            ),
        )
    fitted = fit(examples)
    market = next(iter(series)).market
    period = _training_period(market, start, end)
    manifest = ModelManifest(
        version=version,
        training_period=period,
        evaluations=(
            Evaluation(
                split=EvaluationSplit.TRAINING,
                period=period,
                metrics={
                    "day_count": len(features),
                    "average_universe_return": statistics.fmean(
                        statistics.fmean(returns[day].values()) for day in features
                    ),
                },
            ),
        ),
        description=f"실험 {experiment.id}의 {architecture.name}. 학습한 장치: {use.device}",
        **_manifest_fields(experiment, frozenset({market})),
    )
    return ExperimentModel(
        experiment=experiment,
        fitted=fitted,
        manifest=manifest,
        training_device=use,
        inference_device=use,
        calibration=calibration,
        fitted_features=fitted_features,
    )


def _predict_unlearned_days(
    fit: Callable[[Sequence[ExampleDay]], FittedModel],
    examples: Sequence[ExampleDay],
    target: Target,
    experiment: Experiment,
) -> list[Sequence[float]]:
    """네 토막을 하나씩 빼고 배워, 날마다 그날을 배우지 않은 모델의 예상 수익률을 구한다."""
    needed = MIN_HORIZONS * experiment.answer_days
    if len(examples) < needed:
        raise ValueError(
            f"calibration needs at least {needed} training days with answers, "
            f"got {len(examples)}; use longer training_days"
        )
    predictions: list[Sequence[float]] = []
    for block in split_time_blocks(len(examples), experiment.answer_days):
        fitted = fit([examples[number] for number in block.learning])
        for number in block.stopping:
            day = examples[number].features
            values = target.to_returns(fitted.predict(day), day, experiment.target.params)
            if len(values) != len(day.stock_rows) or not all(map(math.isfinite, values)):
                raise ValueError("the architecture must give one finite value per row")
            predictions.append(values)
    return predictions


def _compute(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    rates: Mapping[date, Decimal] | None,
    indexes: Mapping[str, Mapping[date, Decimal]] | None = None,
    tool_columns: Mapping[str, ToolColumn] | None = None,
    *,
    held_by_day: Mapping[date, Collection[Instrument]] | None = None,
) -> dict[date, dict[Instrument, dict[str, FeatureValue]]]:
    return compute_selected_features(
        trading_days,
        series,
        days,
        universe=experiment.universe,
        features=experiment.computed_features,
        horizon_days=experiment.horizon_days,
        rates=rates,
        indexes=indexes,
        tool_columns=tool_columns,
        held_by_day=held_by_day,
    )


def _manifest_fields(experiment: Experiment, markets: frozenset[Market]) -> dict:
    """실험이 정하는 설명서의 값."""
    holding = timedelta(days=calendar_days(experiment.horizon_days))
    # 맞추는 통계량은 모델 안에서 계산하므로 설명서와 Observation에는 부모까지만 든다.
    features = tuple(column.name for column in experiment.observed_columns)
    if experiment.is_tradable:
        features += (risk_free_name(experiment.horizon_days),)
    return {
        "name": f"exp-{experiment.id[:12]}",
        "kind": ModelKind.PREDICTION,
        "features": features,
        "prediction_name": experiment.prediction_name,
        "markets": markets,
        "asset_classes": frozenset({AssetClass.STOCK}),
        "holding_period": HoldingPeriod(minimum=holding, maximum=holding),
        "data": tuple(
            DataRequirement(market=market, interval=BarInterval.DAY, lookback=experiment.window)
            for market in sorted(markets)
        ),
    }


def _training_period(market: Market, start: date, end: date) -> Period:
    return Period(
        start=datetime.combine(start, time(0), tzinfo=market.timezone),
        end=datetime.combine(end + timedelta(days=1), time(0), tzinfo=market.timezone),
    )


def _to_feature_day(
    columns: tuple[Column, ...], rows: _Rows
) -> tuple[list[Instrument], FeatureDay]:
    """종목 코드를 떼고 열 값의 순서로 정렬한 줄과, 그 순서의 종목."""
    names = [column.name for column in columns if column.scope is ColumnScope.STOCK]
    paths = [column for column in columns if column.scope is ColumnScope.SEQUENCE]
    # 값으로 정렬해 줄의 자리로 종목을 알 수 없게 한다.
    lines = sorted(
        (
            (
                tuple(cast(float, row[name]) for name in names),
                tuple(_require_path(row[column.name], column) for column in paths),
                instrument,
            )
            for instrument, row in rows.items()
        ),
        key=lambda line: (line[0], [path.to_bytes() for path in line[1]]),
    )
    day = FeatureDay(
        columns=columns,
        stock_rows=tuple(values for values, _, _ in lines),
        universe_values=tuple(
            _shared(rows, column.name) for column in columns if column.scope is ColumnScope.UNIVERSE
        ),
        sequences=tuple(sequences for _, sequences, _ in lines) if paths else (),
    )
    return [instrument for _, _, instrument in lines], day


def _require_path(value: FeatureValue, column: Column) -> FloatSequence:
    if not isinstance(value, FloatSequence) or len(value) != column.length:
        raise ValueError(f"{column.name} must be a sequence of {column.length} values")
    return value


def _shared(rows: _Rows, name: str) -> float:
    """모든 종목에 같아야 하는 값."""
    values = {cast(float, row[name]) for row in rows.values()}
    if len(values) != 1:
        raise ValueError(f"{name} must be the same for every instrument")
    return values.pop()
