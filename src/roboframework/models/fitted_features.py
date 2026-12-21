"""실험의 학습 자료로 맞추는 통계량을 맞추고, 하루의 표에 그 열을 붙이고, 파일로 쓰고 읽는다.

@doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
"""

import json
import math
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import cast

from roboframework.features import (
    ColumnScope,
    FeatureDay,
    FittedFeature,
    PartKind,
    TrainingExamples,
    find_part,
)

from .experiment import Experiment

FILE_NAME = "fitted_features.json"
_FORMAT = "roboframework.fitted_features"
_FORMAT_VERSION = 1

type FittedValues = Mapping[str, Mapping[str, float]]


def fit_fitted_features(experiment: Experiment, examples: TrainingExamples) -> FittedValues:
    """학습 구간의 날(부모의 열과 정답)로 열 이름마다 맞춘 숫자를 구한다.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    result: dict[str, Mapping[str, float]] = {}
    for choice in experiment.fitted_features:
        feature = cast(FittedFeature, find_part(PartKind.FEATURE, choice.name))
        column = feature.column(choice.params)
        result[column] = _checked(column, feature.fit(examples, choice.params))
    return MappingProxyType(result)


def add_fitted_columns(
    experiment: Experiment, day: FeatureDay, fitted: FittedValues
) -> FeatureDay:
    """부모까지만 든 하루의 표에 맞춘 열을 붙여 experiment.columns의 순서로 만든다.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    if not experiment.fitted_features:
        return day
    values: dict[str, list[float]] = {}
    for choice in experiment.fitted_features:
        feature = cast(FittedFeature, find_part(PartKind.FEATURE, choice.name))
        column = feature.column(choice.params)
        if column not in fitted:
            raise ValueError(f"no fitted values for {column}")
        rows = [float(value) for value in feature.apply(day, fitted[column], choice.params)]
        if len(rows) != len(day.stock_rows) or not all(map(math.isfinite, rows)):
            raise ValueError(f"{column} must give one finite value per row")
        values[column] = rows
    known = [column.name for column in day.columns if column.scope is ColumnScope.STOCK]
    names = [column.name for column in experiment.columns if column.scope is ColumnScope.STOCK]
    stock_rows = tuple(
        tuple(
            values[name][number] if name in values else row[known.index(name)] for name in names
        )
        for number, row in enumerate(day.stock_rows)
    )
    return replace(day, columns=experiment.columns, stock_rows=stock_rows)


def fitted_to_bytes(fitted: FittedValues) -> bytes:
    """`fitted_features.json`의 내용.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    document = {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "features": {column: dict(sorted(fitted[column].items())) for column in sorted(fitted)},
    }
    text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return text.encode("utf-8")


def fitted_from_bytes(content: bytes, experiment: Experiment) -> FittedValues:
    """`fitted_features.json`을 읽는다. 실험의 맞추는 통계량과 열이 다르거나 틀리면 ValueError.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    document = json.loads(content.decode("utf-8"))
    if not isinstance(document, dict) or set(document) != {"format", "format_version", "features"}:
        raise ValueError(f"{FILE_NAME} must have format, format_version and features")
    if document["format"] != _FORMAT or document["format_version"] != _FORMAT_VERSION:
        raise ValueError(f"{FILE_NAME} must be {_FORMAT} version {_FORMAT_VERSION}")
    features = document["features"]
    if not isinstance(features, dict):
        raise ValueError(f"{FILE_NAME} features must be a JSON object")
    result = {
        column: _checked(column, values) for column, values in features.items()
    }
    check_fitted(experiment, result)
    return MappingProxyType(result)


def check_fitted(experiment: Experiment, fitted: object) -> None:
    """맞춘 숫자의 열이 실험의 맞추는 통계량과 꼭 같은지 본다. 다르면 ValueError.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    if not isinstance(fitted, Mapping):
        raise TypeError(f"fitted_features must be a mapping, got {type(fitted).__name__}")
    expected = {
        cast(FittedFeature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)
        for choice in experiment.fitted_features
    }
    if set(fitted) != expected:
        raise ValueError(f"fitted_features must have {sorted(expected)}, got {sorted(fitted)}")


def _checked(column: str, values: object) -> Mapping[str, float]:
    if not isinstance(values, Mapping) or not values:
        raise ValueError(f"{column}: fitted values must be a non-empty mapping")
    checked: dict[str, float] = {}
    for name, value in values.items():
        if not isinstance(name, str):
            raise ValueError(f"{column}: fitted names must be text")
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{column}.{name} must be a number, got {value!r}")
        if not math.isfinite(value):
            raise ValueError(f"{column}.{name} must be finite, got {value}")
        checked[name] = float(value)
    return MappingProxyType(checked)
