"""시도 하나의 예측 표와 실제 수익률을 담은 Parquet 파일.

@doc: knowledge/semantic/design/Experiments.md#31-예측-파일
"""

import json
import math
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
# 고르는 순서가 예측값과 다른 표에만 있는 열.
_ORDER_COLUMN = ("order_score", pa.float64())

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
    columns = _COLUMNS if table.order is None else (*_COLUMNS, _ORDER_COLUMN)
    rows = [
        (
            day,
            item.market.value,
            item.asset_class.value,
            item.symbol,
            value,
            returns[day][item] if day in returns else None,
            *(() if table.order is None else (table.order[day][item],)),
        )
        for day, values in table.days.items()
        for item, value in values.items()
    ]
    metadata = {
        "format_version": _FORMAT_VERSION,
        "prediction_name": table.prediction_name,
        "empty_days": [day.isoformat() for day, values in table.days.items() if not values],
    }
    schema = pa.schema(columns, metadata={_METADATA: json.dumps(metadata).encode("utf-8")})
    values = zip(*rows, strict=True) if rows else [()] * len(columns)
    content = pa.table(
        [pa.array(column, kind) for column, (_, kind) in zip(values, columns, strict=True)],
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
    has_order = content.schema.equals(pa.schema((*_COLUMNS, _ORDER_COLUMN)))
    if not has_order and not content.schema.equals(pa.schema(_COLUMNS)):
        raise ValueError(f"unexpected columns {content.schema.names}")
    days: dict[date, dict[Instrument, float]] = {
        date.fromisoformat(day): {} for day in metadata["empty_days"]
    }
    returns: dict[date, dict[Instrument, float]] = {}
    order: dict[date, dict[Instrument, float]] = {day: {} for day in days}
    known: dict[tuple[str, str, str], Instrument] = {}
    for day, market, asset_class, symbol, prediction, actual, *score in zip(
        *(column.to_pylist() for column in content.columns), strict=True
    ):
        name = (market, asset_class, symbol)
        if name not in known:
            known[name] = Instrument(
                market=Market(market), asset_class=AssetClass(asset_class), symbol=symbol
            )
        days.setdefault(day, {})[known[name]] = prediction
        if has_order:
            order.setdefault(day, {})[known[name]] = score[0]
        if actual is not None:
            if not math.isfinite(actual):
                raise ValueError(f"the actual return of {symbol} on {day} is {actual}")
            returns.setdefault(day, {})[known[name]] = actual
    for day, actual in returns.items():
        # 정답이 없는 날은 모든 종목이 비어 있다. 일부만 비었으면 빠진 것이다.
        if len(actual) != len(days[day]):
            raise ValueError(f"actual returns are missing on {day}")
    return SavedPredictions(
        table=PredictionTable(
            prediction_name=metadata["prediction_name"],
            days={day: days[day] for day in sorted(days)},
            order={day: order[day] for day in sorted(order)} if has_order else None,
        ),
        returns={day: returns[day] for day in sorted(returns)},
    )
