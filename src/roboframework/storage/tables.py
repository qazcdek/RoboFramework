"""저장소들이 함께 쓰는 Parquet 쓰기·읽기와 값 검사.

@doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
"""

from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Bar
from roboframework.storage.files import StorageError, write_atomically

PRICE_FIELDS = ("open", "high", "low", "close")
PRICE_TYPE = pa.decimal128(18, 4)
START_TYPE = pa.timestamp("us", tz="UTC")

_ROW_GROUP_SIZE = 50_000
_PRICE_STEP = Decimal("0.0001")
_PRICE_LIMIT = Decimal(10) ** 14
_VOLUME_LIMIT = Decimal(2) ** 63


def price_problem(price: Decimal) -> str | None:
    """가격을 값의 변화 없이 저장할 수 없으면 그 까닭을 돌려준다.

    @doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
    """
    if price >= _PRICE_LIMIT or price % _PRICE_STEP != 0:
        return f"{price} does not fit decimal(18, 4)"
    return None


def value_problem(bar: Bar) -> str | None:
    """봉의 가격과 거래량을 값의 변화 없이 저장할 수 없으면 그 까닭을 돌려준다.

    @doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
    """
    for name in PRICE_FIELDS:
        problem = price_problem(getattr(bar, name))
        if problem is not None:
            return f"{name} {problem}"
    if bar.volume >= _VOLUME_LIMIT or bar.volume % 1 != 0:
        return f"volume {bar.volume} does not fit int64"
    return None


def drop_symbols(table: pa.Table, symbols: Iterable[str]) -> pa.Table:
    """준 종목의 행을 뺀 표를 돌려준다.

    @doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
    """
    dropped = pc.is_in(table["symbol"], value_set=pa.array(sorted(symbols), pa.string()))
    return table.filter(pc.invert(dropped))


def write_table(path: Path, table: pa.Table) -> None:
    """종목과 시각 순서로 정렬해 바꿔치기로 쓴다.

    @doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
    """
    ordered = table.sort_by([("symbol", "ascending"), ("start", "ascending")])
    write_atomically(
        path,
        lambda temporary: pq.write_table(
            ordered, temporary, compression="zstd", row_group_size=_ROW_GROUP_SIZE
        ),
    )


def read_table(
    path: Path,
    schema: pa.Schema,
    *,
    columns: list[str] | None = None,
    filters: pc.Expression | None = None,
) -> pa.Table:
    """열이 schema와 같은 파일을 읽는다.

    @doc: knowledge/semantic/design/Data.md#31-함께-쓰는-parquet-처리
    """
    try:
        if not pq.read_schema(path).equals(schema):
            raise StorageError(f"{path} has unexpected columns")
        # 데이터 폴더 경로에 `이름=값` 꼴이 있어도 열로 읽지 않게 partitioning을 끈다.
        return pq.read_table(path, columns=columns, filters=filters, partitioning=None)
    except (pa.ArrowException, OSError) as error:
        raise StorageError(f"cannot read {path}: {error}") from error
