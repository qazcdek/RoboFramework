"""날짜와 종목마다의 예측을 다 적어 두는 표.

@doc: knowledge/semantic/design/Backtest.md#64-predictiontable
"""

import hashlib
import json
import math
from bisect import bisect_left
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from types import MappingProxyType

from roboframework.features import PartChoice, ToolColumn, risk_free_name
from roboframework.features.tool_columns import find_tool_column, is_tool_column
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import Experiment, ExperimentModel, Observation, compute_experiment_features

from .market_data import PastMarketData, require_day


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictionTable:
    """백테스트와 채점이 모델 대신 읽는 예측. 종목군이 없던 날은 빈 매핑이다.

    @doc: knowledge/semantic/design/Backtest.md#64-predictiontable
    """

    prediction_name: str
    days: Mapping[date, Mapping[Instrument, float]]
    order: Mapping[date, Mapping[Instrument, float]] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.prediction_name, str):
            raise TypeError(
                f"prediction_name must be str, got {type(self.prediction_name).__name__}"
            )
        if not self.prediction_name:
            raise ValueError("prediction_name must not be empty")
        if not isinstance(self.days, Mapping):
            raise TypeError(f"days must be a mapping, got {type(self.days).__name__}")
        copied = _copy_days(self.days)
        if any(later <= earlier for earlier, later in pairwise(copied)):
            raise ValueError("prediction days must be strictly increasing")
        object.__setattr__(self, "days", MappingProxyType(copied))
        if self.order is None:
            return
        if not isinstance(self.order, Mapping):
            raise TypeError(f"order must be a mapping, got {type(self.order).__name__}")
        order = _copy_days(self.order)
        if list(order) != list(copied) or any(
            order[day].keys() != values.keys() for day, values in copied.items()
        ):
            raise ValueError("order must have the same days and instruments as the predictions")
        object.__setattr__(self, "order", MappingProxyType(order))

    def __reduce__(self) -> tuple[object, ...]:
        """읽기 전용 매핑은 프로세스 사이로 넘길 수 없어 dict로 옮긴다."""
        days, order = (
            None if values is None else {day: dict(row) for day, row in values.items()}
            for values in (self.days, self.order)
        )
        return _rebuild, (self.prediction_name, days, order)

    @property
    def fingerprint(self) -> str:
        """이름과 모든 값의 SHA-256. 종목의 순서에는 달려 있지 않다."""
        digest = hashlib.sha256(self.prediction_name.encode("utf-8"))
        _add_days(digest, self.days)
        if self.order is not None:
            digest.update(b"order")
            _add_days(digest, self.order)
        return digest.hexdigest()

    def on(self, day: date) -> Mapping[Instrument, float]:
        """그날의 예측. 표에 없는 날이면 ValueError."""
        try:
            return self.days[day]
        except KeyError:
            raise ValueError(f"no prediction was made on {day}") from None

    def order_on(self, day: date) -> Mapping[Instrument, float]:
        """그날 고르는 순서를 정하는 값. 순서 점수가 없으면 예측이다."""
        predictions = self.on(day)
        return predictions if self.order is None else self.order[day]

    def shortlist(self, count: int) -> "PredictionTable":
        """순서 점수가 있으면 날마다 예측이 0보다 큰 종목을 그 순서로 count개만 남긴 표."""
        if self.order is None:
            return self
        days = {}
        for day, values in self.days.items():
            scores = self.order[day]
            positive = [item for item, value in values.items() if value > 0]
            positive.sort(key=lambda item: (-scores[item], -values[item], item.symbol))
            days[day] = {item: values[item] for item in positive[:count]}
        return PredictionTable(prediction_name=self.prediction_name, days=days)


def fingerprint_returns(returns: Mapping[date, Mapping[Instrument, float]]) -> str:
    """실제 수익률의 날, 종목, 값의 SHA-256. 종목이 없는 날은 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    digest = hashlib.sha256()
    _add_days(digest, {day: returns[day] for day in sorted(returns) if returns[day]})
    return digest.hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictedDay:
    """하루의 예측과, 그 예측에서 뺀 무위험 수익률. 빼지 않았으면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#64-predictiontable
    """

    predictions: Mapping[Instrument, float]
    risk_free: float | None


def refuse_tool_columns(experiment: Experiment, use: str) -> None:
    """에이전트의 코드가 계산한 열을 읽는 실험이면 ValueError. 매매, 확인, 잠근 시험이 시세를 읽기 앞에 부른다.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    if experiment.uses_tool_columns:
        raise ValueError(
            f"the experiment reads tool columns (values that an agent's code computed); it cannot be used {use}, "
            "only in research (run, compare-calibration, screen)"
        )


def require_tool_columns(
    features: Iterable[PartChoice], tool_columns: Mapping[str, ToolColumn] | None
) -> None:
    """통계량이 읽는 열을 하나라도 넘기지 않았거나 다른 열이면 ToolColumnError.

    @doc: knowledge/semantic/design/Backtest.md#619-에이전트의-코드가-계산한-열
    """
    for choice in features:
        if is_tool_column(choice):
            find_tool_column(tool_columns, choice)


def predict_days(
    model: ExperimentModel,
    data: PastMarketData,
    days: Sequence[date],
    *,
    tool_columns: Mapping[str, ToolColumn] | None = None,
    held_by_day: Mapping[date, Collection[Instrument]] | None = None,
) -> dict[date, PredictedDay]:
    """정한 날을 이른 날부터 한 번씩 예측한다. 마지막 날 뒤의 시세는 읽지 않는다.

    tool_columns는 실험이 읽는, 에이전트의 코드가 계산한 열이다. 빠뜨리면 ToolColumnError.
    held_by_day를 주면 그날의 기본 종목과 입력을 갖춘 보유 주식을 함께 평가한다.

    @doc: knowledge/semantic/design/Backtest.md#64-predictiontable
    """
    if any(later <= earlier for earlier, later in pairwise(days)):
        raise ValueError("days must be strictly increasing")
    experiment = model.experiment
    past = PastMarketData(data, days[-1])
    trading_days = past.trading_days()
    length = len(trading_days) - bisect_left(trading_days, days[0]) + experiment.window - 1
    features = compute_experiment_features(
        experiment,
        trading_days[-length:],
        past.daily_series(
            length, full_bars=experiment.uses_full_bars, external=experiment.external_inputs
        ),
        days,
        rates=past.risk_free_rates(length),
        # 지수를 쓰지 않는 실험은 예전과 똑같이 부른다.
        indexes=past.index_closes(experiment.indexes, length) if experiment.indexes else None,
        tool_columns=tool_columns,
        held_by_day=held_by_day,
    )
    name = risk_free_name(experiment.horizon_days)
    predicted = {}
    for day in days:
        rows = features[day]
        values: dict[Instrument, float] = {}
        risk_free = None
        if rows:
            forecast = model.predict(
                Observation(as_of=PastMarketData(past, day).as_of, features=rows)
            )
            values = {item: one.value for item, one in forecast.predictions.items()}
            # 일부만 예측하면 남은 종목끼리 순위를 매겨, 오류 없이 다른 전략이 된다.
            if len(values) != len(rows):
                raise ValueError(f"model must predict the whole universe on {day}")
            risk_free = next(iter(rows.values())).get(name)
        predicted[day] = PredictedDay(predictions=values, risk_free=risk_free)
    return predicted


def predict_held_stocks(
    model: ExperimentModel,
    data: PastMarketData,
    day: date,
    held_stocks: Sequence[Instrument],
) -> PredictedDay:
    """그날의 기본 종목군에 국내 보유 주식을 더해 평가하고 보유 주식의 예측만 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    requested = frozenset(
        item for item in held_stocks if item.market is Market.KR and item.asset_class is AssetClass.STOCK
    )
    scored = predict_days(model, data, (day,), held_by_day={day: requested})[day]
    return PredictedDay(
        predictions={item: score for item, score in scored.predictions.items() if item in requested},
        risk_free=scored.risk_free,
    )


def _rebuild(
    prediction_name: str,
    days: Mapping[date, Mapping[Instrument, float]],
    order: Mapping[date, Mapping[Instrument, float]] | None,
) -> PredictionTable:
    return PredictionTable(prediction_name=prediction_name, days=days, order=order)


def _add_days(digest: "hashlib._Hash", days: Mapping[date, Mapping[Instrument, float]]) -> None:
    for day, values in days.items():
        # repr은 실수를 하나로 되돌릴 수 있게 적으므로 값이 다르면 글도 다르다.
        rows = sorted(
            (item.market.value, item.asset_class.value, item.symbol, repr(value))
            for item, value in values.items()
        )
        digest.update(json.dumps([day.isoformat(), rows]).encode("utf-8"))


def _copy_days(days: Mapping[date, object]) -> dict[date, Mapping[Instrument, float]]:
    return {
        require_day(day, "prediction day"): _copy_day(day, values) for day, values in days.items()
    }


def _copy_day(day: date, values: object) -> Mapping[Instrument, float]:
    if not isinstance(values, Mapping):
        raise TypeError(f"predictions on {day} must be a mapping, got {type(values).__name__}")
    for instrument, value in values.items():
        if not isinstance(instrument, Instrument):
            raise TypeError(
                f"prediction keys must be Instrument, got {type(instrument).__name__}"
            )
        if not isinstance(value, float):
            raise TypeError(f"predictions must be float, got {type(value).__name__}")
        if not math.isfinite(value):
            raise ValueError(f"predictions must be finite, got {value} on {day}")
    return MappingProxyType(dict(values))
