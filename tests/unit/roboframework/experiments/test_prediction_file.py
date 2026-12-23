"""예측 파일: 쓴 것과 읽은 것이 같음, 빈 날과 정답이 없는 날, 빠진 실제, 깨진 파일.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.backtest import PredictionTable
from roboframework.experiments.prediction_file import read_predictions, write_predictions
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import StorageError

A, B = (
    Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)
    for symbol in ("000010", "00104K")
)
FIRST, SECOND, THIRD = (date(2026, 1, day) for day in (5, 6, 7))


def test_file_gives_back_the_same_predictions(tmp_path: Path) -> None:
    """값이 한 자리도 바뀌지 않고, 빈 날과 정답이 없는 날도 남는다.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """
    table = PredictionTable(
        prediction_name="forward_risk_premium_5d",
        days={FIRST: {B: 0.1 + 0.2, A: -1e-17}, SECOND: {}, THIRD: {A: 1 / 3}},
    )
    path = tmp_path / "predictions.parquet"
    write_predictions(path, table, {FIRST: {A: 0.5, B: -0.1}, SECOND: {}})
    saved = read_predictions(path)
    assert saved.table == table
    assert list(saved.table.days) == [FIRST, SECOND, THIRD]
    assert saved.table.fingerprint == table.fingerprint
    assert saved.returns == {FIRST: {A: 0.5, B: -0.1}}
    assert [item.name for item in tmp_path.iterdir()] == ["predictions.parquet"]

    ordered = PredictionTable(
        prediction_name="x", days=table.days, order={**table.days, FIRST: {A: 0.5, B: -0.5}}
    )
    write_predictions(path, ordered, {})
    assert read_predictions(path).table == ordered

    empty = PredictionTable(prediction_name="x", days={FIRST: {}})
    write_predictions(path, empty, {})
    assert read_predictions(path).table == empty


@pytest.mark.parametrize("value", [None, float("nan"), float("inf")])
def test_missing_returns_are_not_taken_for_days_without_an_answer(
    tmp_path: Path, value: float | None
) -> None:
    """한 날의 일부 종목만 실제가 비었거나 수가 아니면 오류다.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """
    path = tmp_path / "predictions.parquet"
    table = PredictionTable(prediction_name="x", days={FIRST: {A: 1.0, B: 2.0}})
    write_predictions(path, table, {FIRST: {A: 0.5, B: -0.1}})
    content = pq.read_table(path)
    place = content.schema.get_field_index("actual_return")
    changed = pa.array([0.5, value], pa.float64())
    pq.write_table(content.set_column(place, "actual_return", changed), path)
    with pytest.raises(StorageError, match=r"predictions\.parquet.*actual return"):
        read_predictions(path)


def test_broken_file_is_named(tmp_path: Path) -> None:
    """읽을 수 없는 파일과 메타데이터가 없는 파일은 경로를 담은 오류다.

    @doc: knowledge/semantic/design/Experiments.md#31-예측-파일
    """
    path = tmp_path / "predictions.parquet"
    write_predictions(path, PredictionTable(prediction_name="x", days={FIRST: {A: 1.0}}), {})
    content = pq.read_table(path)
    for broken in (
        content.replace_schema_metadata(None),
        content.drop_columns(["actual_return"]),
        content.replace_schema_metadata({b"roboframework": b'{"format_version": 2}'}),
    ):
        pq.write_table(broken, path)
        with pytest.raises(StorageError, match=r"predictions\.parquet"):
            read_predictions(path)
    path.write_bytes(b"not parquet")
    with pytest.raises(StorageError, match=r"predictions\.parquet"):
        read_predictions(path)
