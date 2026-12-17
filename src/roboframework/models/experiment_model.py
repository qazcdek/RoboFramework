"""실험대로 학습한 예측 모델과 그 학습.

@doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
"""

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import cast

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    ExampleDay,
    FeatureDay,
    PartKind,
    Target,
    TrainingExamples,
    calendar_days,
    compute_selected_features,
    find_part,
    risk_free_name,
)
from roboframework.features.future import compute_future_returns
from roboframework.market import AssetClass, BarInterval, Instrument, Market

from .architecture import (
    Architecture,
    FittedModel,
    choose_architecture_device,
    fit_architecture,
)
from .base import PredictionModel
from .devices import Device, DeviceUse
from .experiment import Experiment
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

type _Rows = Mapping[Instrument, Mapping[str, float]]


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
        self._experiment = experiment
        self._fitted = fitted
        self._manifest = manifest
        self._training_device = training_device
        self._inference_device = inference_device
        self._columns = experiment.columns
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

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        instruments, day = _to_feature_day(self._columns, observation.features)
        values: Sequence[float] = self._fitted.predict(day)
        if self._experiment.is_tradable:
            returns = self._target.to_returns(values, day, self._experiment.target.params)
            rate = _shared(observation.features, risk_free_name(self._experiment.horizon_days))
            values = [value - rate for value in returns]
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
) -> dict[date, dict[Instrument, dict[str, float]]]:
    """실험의 종목군과 통계량. 매매할 수 있는 실험이면 무위험 수익률도 넣는다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if experiment.is_tradable and rates is None:
        raise ValueError("a tradable experiment needs rates")
    return _compute(
        experiment, trading_days, series, days, rates if experiment.is_tradable else None
    )


def train_experiment(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
    version: str,
    device: str | None = None,
) -> ExperimentModel:
    """학습 기간 안의 자료로 실험의 구조를 학습하고 설명서를 채운다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    architecture = cast(
        Architecture, find_part(PartKind.ARCHITECTURE, experiment.architecture.name)
    )
    # 장치를 쓸 수 없으면 오래 걸리는 통계량 계산 전에 알린다.
    use = choose_architecture_device(architecture, device)
    horizon = experiment.horizon_days
    days = training_day_range(trading_days, start, end, horizon)
    computed = _compute(experiment, trading_days, series, days, None)
    features = {day: rows for day, rows in computed.items() if rows}
    if not features:
        raise ValueError(f"no day from {start} to {end} has both a universe and an answer")
    returns = compute_future_returns(trading_days, series, features, horizon_days=horizon)
    columns = experiment.columns
    target = cast(Target, find_part(PartKind.TARGET, experiment.target.name))
    examples = []
    for day, rows in features.items():
        instruments, feature_day = _to_feature_day(columns, rows)
        row_returns = tuple(returns[day][instrument] for instrument in instruments)
        targets = tuple(target.label(row_returns, feature_day, experiment.target.params))
        if len(targets) != len(instruments) or not all(map(math.isfinite, targets)):
            raise ValueError(f"target {target.name} must give one finite value per row")
        examples.append(ExampleDay(features=feature_day, targets=targets))
    fitted = fit_architecture(
        architecture,
        TrainingExamples(columns=columns, horizon_days=horizon, days=tuple(examples)),
        experiment.architecture.params,
        experiment.seed,
        use.device,
    )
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
    )


def _compute(
    experiment: Experiment,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    rates: Mapping[date, Decimal] | None,
) -> dict[date, dict[Instrument, dict[str, float]]]:
    return compute_selected_features(
        trading_days,
        series,
        days,
        universe=experiment.universe,
        features=experiment.features,
        horizon_days=experiment.horizon_days,
        rates=rates,
    )


def _manifest_fields(experiment: Experiment, markets: frozenset[Market]) -> dict:
    """실험이 정하는 설명서의 값."""
    holding = timedelta(days=calendar_days(experiment.horizon_days))
    features = tuple(column.name for column in experiment.columns)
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
    # 값으로 정렬해 줄의 자리로 종목을 알 수 없게 한다.
    pairs = sorted(
        ((tuple(row[name] for name in names), instrument) for instrument, row in rows.items()),
        key=lambda pair: pair[0],
    )
    day = FeatureDay(
        columns=columns,
        stock_rows=tuple(values for values, _ in pairs),
        universe_values=tuple(
            _shared(rows, column.name) for column in columns if column.scope is ColumnScope.UNIVERSE
        ),
    )
    return [instrument for _, instrument in pairs], day


def _shared(rows: _Rows, name: str) -> float:
    """모든 종목에 같아야 하는 값."""
    values = {row[name] for row in rows.values()}
    if len(values) != 1:
        raise ValueError(f"{name} must be the same for every instrument")
    return values.pop()
