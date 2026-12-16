"""설명서를 JSON 파일로 쓰고 읽는다.

@doc: knowledge/semantic/design/Models.md#7-설명서-파일
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import AssetClass, BarInterval, Currency, Market

from .manifest import (
    DataRequirement,
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Period,
)

FORMAT = "roboframework.model-manifest"
FORMAT_VERSION = 2

_MANIFEST_KEYS = (
    "format",
    "format_version",
    "name",
    "version",
    "kind",
    "description",
    "features",
    "prediction_name",
    "base_currency",
    "markets",
    "asset_classes",
    "holding_period",
    "data",
    "training_period",
    "evaluations",
)


class ManifestFormatError(ValueError):
    """설명서 JSON의 내용이 형식에 맞지 않음.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """


def manifest_to_json(manifest: ModelManifest) -> str:
    """설명서를 정해진 키 순서의 JSON 문자열로 바꾼다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """
    if not isinstance(manifest, ModelManifest):
        raise TypeError(f"manifest must be ModelManifest, got {type(manifest).__name__}")
    document = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "name": manifest.name,
        "version": manifest.version,
        "kind": manifest.kind.value,
        "description": manifest.description,
        "features": list(manifest.features),
        "prediction_name": manifest.prediction_name,
        "base_currency": (
            None if manifest.base_currency is None else manifest.base_currency.value
        ),
        "markets": sorted(market.value for market in manifest.markets),
        "asset_classes": sorted(asset.value for asset in manifest.asset_classes),
        "holding_period": {
            "minimum_seconds": _seconds(manifest.holding_period.minimum),
            "maximum_seconds": _seconds(manifest.holding_period.maximum),
        },
        "data": [
            {"market": item.market.value, "interval": item.interval.value, "lookback": item.lookback}
            for item in manifest.data
        ],
        "training_period": (
            None if manifest.training_period is None else _period_to_dict(manifest.training_period)
        ),
        "evaluations": [
            {
                "split": evaluation.split.value,
                "period": _period_to_dict(evaluation.period),
                "metrics": dict(evaluation.metrics),
            }
            for evaluation in manifest.evaluations
        ],
    }
    return json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def manifest_from_json(text: str) -> ModelManifest:
    """JSON 문자열에서 설명서를 만든다. 형식이 틀리면 ManifestFormatError를 낸다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ManifestFormatError(f"not valid JSON: {error}") from error
    _require_keys(document, _MANIFEST_KEYS, "manifest")
    if document["format"] != FORMAT:
        raise ManifestFormatError(f"format must be {FORMAT!r}, got {document['format']!r}")
    if not _is_int(document["format_version"]) or document["format_version"] != FORMAT_VERSION:
        raise ManifestFormatError(
            f"format_version must be {FORMAT_VERSION}, got {document['format_version']!r}"
        )
    try:
        return _manifest_from_dict(document)
    except (TypeError, ValueError) as error:
        if isinstance(error, ManifestFormatError):
            raise
        raise ManifestFormatError(f"invalid manifest: {error}") from error


def write_manifest(manifest: ModelManifest, path: str | os.PathLike[str]) -> None:
    """설명서를 UTF-8 JSON 파일로 쓴다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """
    text = manifest_to_json(manifest)
    Path(path).write_text(text, encoding="utf-8")


def read_manifest(path: str | os.PathLike[str]) -> ModelManifest:
    """UTF-8 JSON 파일에서 설명서를 읽는다.

    @doc: knowledge/semantic/design/Models.md#72-함수
    """
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ManifestFormatError(f"manifest file is not UTF-8: {error}") from error
    return manifest_from_json(text)


def _seconds(value: timedelta) -> int:
    return value.days * 86400 + value.seconds


def _period_to_dict(period: Period) -> dict[str, str]:
    return {"start": period.start.isoformat(), "end": period.end.isoformat()}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_keys(value: object, keys: tuple[str, ...], name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestFormatError(f"{name} must be a JSON object, got {type(value).__name__}")
    missing = [key for key in keys if key not in value]
    if missing:
        raise ManifestFormatError(f"{name} is missing keys {missing}")
    unknown = sorted(set(value) - set(keys))
    if unknown:
        raise ManifestFormatError(f"{name} has unknown keys {unknown}")
    return value


def _require_int(value: object, name: str) -> int:
    if not _is_int(value):
        raise ManifestFormatError(f"{name} must be an integer, got {value!r}")
    return value


def _require_list(value: object, name: str) -> list:
    if not isinstance(value, list):
        raise ManifestFormatError(f"{name} must be a JSON array, got {type(value).__name__}")
    return value


def _datetime_from_json(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise ManifestFormatError(f"{name} must be a string, got {type(value).__name__}")
    return datetime.fromisoformat(value)


def _period_from_json(value: object, name: str) -> Period:
    document = _require_keys(value, ("start", "end"), name)
    return Period(
        start=_datetime_from_json(document["start"], f"{name}.start"),
        end=_datetime_from_json(document["end"], f"{name}.end"),
    )


def _holding_period_from_json(value: object) -> HoldingPeriod:
    document = _require_keys(value, ("minimum_seconds", "maximum_seconds"), "holding_period")
    return HoldingPeriod(
        minimum=timedelta(seconds=_require_int(document["minimum_seconds"], "minimum_seconds")),
        maximum=timedelta(seconds=_require_int(document["maximum_seconds"], "maximum_seconds")),
    )


def _data_from_json(value: object) -> DataRequirement:
    document = _require_keys(value, ("market", "interval", "lookback"), "data item")
    return DataRequirement(
        market=Market(document["market"]),
        interval=BarInterval(document["interval"]),
        lookback=_require_int(document["lookback"], "lookback"),
    )


def _evaluation_from_json(value: object) -> Evaluation:
    document = _require_keys(value, ("split", "period", "metrics"), "evaluation")
    metrics = document["metrics"]
    if not isinstance(metrics, dict):
        raise ManifestFormatError(f"metrics must be a JSON object, got {type(metrics).__name__}")
    return Evaluation(
        split=EvaluationSplit(document["split"]),
        period=_period_from_json(document["period"], "evaluation period"),
        metrics=metrics,
    )


def _manifest_from_dict(document: dict[str, Any]) -> ModelManifest:
    training = document["training_period"]
    base_currency = document["base_currency"]
    return ModelManifest(
        name=document["name"],
        version=document["version"],
        kind=ModelKind(document["kind"]),
        description=document["description"],
        features=_require_list(document["features"], "features"),
        prediction_name=document["prediction_name"],
        base_currency=None if base_currency is None else Currency(base_currency),
        markets=[Market(m) for m in _require_list(document["markets"], "markets")],
        asset_classes=[
            AssetClass(a) for a in _require_list(document["asset_classes"], "asset_classes")
        ],
        holding_period=_holding_period_from_json(document["holding_period"]),
        data=[_data_from_json(item) for item in _require_list(document["data"], "data")],
        training_period=(
            None if training is None else _period_from_json(training, "training_period")
        ),
        evaluations=[
            _evaluation_from_json(item)
            for item in _require_list(document["evaluations"], "evaluations")
        ],
    )
