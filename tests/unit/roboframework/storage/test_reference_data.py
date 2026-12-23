"""증권그룹과 지수 종가 저장소 테스트.

@doc: knowledge/semantic/design/Data.md#7-증권그룹과-지수-종가
"""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.market import Market
from roboframework.storage import IndexCloseStore, SecurityGroupStore, StorageError

KR = Market.KR
FIRST, SECOND, THIRD = date(2025, 12, 30), date(2026, 1, 2), date(2026, 1, 5)


def test_groups_merge_by_symbol(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#71-증권그룹"""
    store = SecurityGroupStore(tmp_path)
    assert store.read(KR) == {}
    store.update(KR, {"330590": "RT", "005930": "ST"})
    store.update(KR, {"330590": "IF", "0000D0": "EF"})
    store.update(KR, {})
    assert SecurityGroupStore(tmp_path).read(KR) == {
        "005930": "ST",
        "330590": "IF",
        "0000D0": "EF",
    }
    assert store.read(Market.US) == {}


@pytest.mark.parametrize("group", ["S", "STK", "st", "", "S "])
def test_wrong_group_is_rejected_before_writing(tmp_path: Path, group: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#71-증권그룹"""
    store = SecurityGroupStore(tmp_path)
    with pytest.raises(ValueError):
        store.update(KR, {"005930": "ST", "330590": group})
    with pytest.raises(TypeError):
        store.update(KR, {"005930": None})
    assert store.read(KR) == {}


@pytest.mark.parametrize(
    "text", ["{", '{"version": 2, "groups": {}}', '{"version": 1, "groups": {"005930": "X"}}', "[]"]
)
def test_broken_group_file_is_not_overwritten(tmp_path: Path, text: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#71-증권그룹"""
    store = SecurityGroupStore(tmp_path)
    store.update(KR, {"005930": "ST"})
    path = tmp_path / "marketdata/security_group/KR/groups.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(StorageError, match="groups.json"):
        store.read(KR)
    with pytest.raises(StorageError):
        store.update(KR, {"000660": "ST"})
    assert path.read_text(encoding="utf-8") == text


def test_closes_merge_by_day_in_order(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#72-지수-종가"""
    store = IndexCloseStore(tmp_path)
    assert store.read(KR, "KOSPI", FIRST, THIRD) == {}
    store.update(KR, "KOSPI", {THIRD: Decimal("5039.69"), FIRST: Decimal("2175.17")})
    store.update(KR, "KOSPI", {SECOND: Decimal("3000"), THIRD: Decimal("5040.01")})
    store.update(KR, "KOSPI", {})
    assert list(IndexCloseStore(tmp_path).read(KR, "KOSPI", FIRST, THIRD).items()) == [
        (FIRST, Decimal("2175.17")),
        (SECOND, Decimal("3000")),
        (THIRD, Decimal("5040.01")),
    ]
    assert store.read(KR, "KOSPI", SECOND, SECOND) == {SECOND: Decimal("3000")}
    assert store.read(KR, "KOSDAQ", FIRST, THIRD) == {}


@pytest.mark.parametrize(
    ("close", "error"),
    [
        (Decimal(0), ValueError),
        (Decimal("-1"), ValueError),
        (Decimal("1.00001"), ValueError),
        (Decimal("NaN"), ValueError),
        (2175.17, TypeError),
    ],
)
def test_unstorable_close_is_rejected(
    tmp_path: Path, close: object, error: type[Exception]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#72-지수-종가"""
    store = IndexCloseStore(tmp_path)
    with pytest.raises(error):
        store.update(KR, "KOSPI", {FIRST: Decimal(1), SECOND: close})
    assert store.read(KR, "KOSPI", FIRST, THIRD) == {}


def test_wrong_index_arguments_are_rejected(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#72-지수-종가"""
    store = IndexCloseStore(tmp_path)
    for index in ("../KOSPI", "kospi", ""):
        with pytest.raises(ValueError):
            store.read(KR, index, FIRST, THIRD)
    with pytest.raises(ValueError):
        store.read(KR, "KOSPI", THIRD, FIRST)
    with pytest.raises(TypeError):
        store.update(KR, "KOSPI", {datetime(2026, 1, 2): Decimal(1)})


def test_broken_index_file_is_an_error(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#72-지수-종가"""
    store = IndexCloseStore(tmp_path)
    store.update(KR, "KOSPI", {FIRST: Decimal(1)})
    path = tmp_path / "marketdata/index_daily/KR/KOSPI.parquet"
    pq.write_table(pa.table({"day": [FIRST], "close": [1.5]}), path)
    with pytest.raises(StorageError, match="unexpected columns"):
        store.read(KR, "KOSPI", FIRST, THIRD)
    path.write_bytes(b"broken")
    with pytest.raises(StorageError):
        store.update(KR, "KOSPI", {SECOND: Decimal(1)})
    assert path.read_bytes() == b"broken"
