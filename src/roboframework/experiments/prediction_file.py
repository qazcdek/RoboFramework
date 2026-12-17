"""시도 하나의 예측 표와 실제 수익률을 담은 Parquet 파일.

@doc: knowledge/semantic/design/Experiments.md#31-예측-파일
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from roboframework.backtest import PredictionTable
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage.files import StorageError, write_atomically

_FORMAT_VERSION = 1
_METADATA = b"roboframework"
_COLUMNS = (
    ("day", pa.date32()),
    ("market", pa.string()),
    ("asset_class", pa.string()),
    ("symbol", pa.string()),
    ("prediction", pa.float64()),
    ("actual_return", pa.float64()),
)

type DailyValues = Mapping[date, Mapping[Instrument, float]]


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedPredictions:
    """시도의 예측 표와, 정답이 나온 날의 실제 수익률. 종목군이 없던 날의 실제는 없다.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """

    table: PredictionTable
    returns: DailyValues


def write_predictions(path: Path, table: PredictionTable, returns: DailyValues) -> None:
    """예측과 실제를 한 파일에 적는다.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """
    rows = [
        (
            day,
            item.market.value,
            item.asset_class.value,
            item.symbol,
            value,
            returns[day][item] if day in returns else None,
        )
        for day, values in table.days.items()
        for item, value in values.items()
    ]
    metadata = {
        "format_version": _FORMAT_VERSION,
        "prediction_name": table.prediction_name,
        "empty_days": [day.isoformat() for day, values in table.days.items() if not values],
    }
    schema = pa.schema(_COLUMNS, metadata={_METADATA: json.dumps(metadata).encode("utf-8")})
    columns = zip(*rows, strict=True) if rows else [()] * len(_COLUMNS)
    content = pa.table(
        [pa.array(column, kind) for column, (_, kind) in zip(columns, _COLUMNS, strict=True)],
        schema=schema,
    )
    write_atomically(path, lambda temporary: pq.write_table(content, temporary))


def read_predictions(path: Path) -> SavedPredictions:
    """파일에서 읽는다. 읽을 수 없으면 경로를 담은 StorageError.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """
    try:
        return _parse(pq.read_table(path))
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def _parse(content: pa.Table) -> SavedPredictions:
    metadata = json.loads(content.schema.metadata[_METADATA])
    if metadata["format_version"] != _FORMAT_VERSION:
        raise ValueError(f"unknown version {metadata['format_version']}")
    if not content.schema.equals(pa.schema(_COLUMNS)):
        raise ValueError(f"unexpected columns {content.schema.names}")
    days: dict[date, dict[Instrument, float]] = {
        date.fromisoformat(day): {} for day in metadata["empty_days"]
    }
    returns: dict[date, dict[Instrument, float]] = {}
    known: dict[tuple[str, str, str], Instrument] = {}
    for day, *key, prediction, actual in zip(
        *(column.to_pylist() for column in content.columns), strict=True
    ):
        name = tuple(key)
        if name not in known:
            market, asset_class, symbol = name
            known[name] = Instrument(
                market=Market(market), asset_class=AssetClass(asset_class), symbol=symbol
            )
        days.setdefault(day, {})[known[name]] = prediction
        if actual is not None:
            returns.setdefault(day, {})[known[name]] = actual
    return SavedPredictions(
        table=PredictionTable(
            prediction_name=metadata["prediction_name"],
            days={day: days[day] for day in sorted(days)},
        ),
        returns={day: returns[day] for day in sorted(returns)},
    )
