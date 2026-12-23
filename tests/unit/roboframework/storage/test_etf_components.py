"""ETF 구성 저장소 테스트.

@doc: knowledge/semantic/design/Data.md#122-저장
"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from roboframework.market import Market
from roboframework.storage import (
    EtfComponentStore,
    EtfHolding,
    EtfSnapshot,
    EtfStatus,
    StorageError,
)

KR = Market.KR
NOW = datetime(2026, 12, 17, 20, 40, tzinfo=KR.timezone)
DAY = NOW.date()
ETFS = {"091160": "KODEX 반도체", "381180": "TIGER 미국필라델피아반도체", "069500": "KODEX 200"}


def holding(symbol: str, weight: str) -> EtfHolding:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return EtfHolding(symbol=symbol, name=f"이름 {symbol}", weight=Decimal(weight))


def received(*holdings: EtfHolding, count: int = 2) -> EtfSnapshot:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return EtfSnapshot(received_at=NOW, component_count=count, holdings=holdings)


def failed(moment: datetime = NOW) -> EtfSnapshot:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return EtfSnapshot(received_at=moment, error="TRANSIENT")


@pytest.fixture
def store(tmp_path: Path) -> EtfComponentStore:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    made = EtfComponentStore(tmp_path)
    made.start_day(KR, DAY, ETFS)
    return made


CHIPS = received(holding("005930", "0.7"), holding("000660", "0.25"), count=3)


def test_the_three_outcomes_are_kept_apart(store: EtfComponentStore, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    outcomes = {"091160": CHIPS, "381180": received(count=31), "069500": failed()}
    store.add(KR, DAY, outcomes)
    assert store.read_day(KR, DAY) == outcomes
    assert [outcomes[name].status for name in ETFS] == [
        EtfStatus.RECEIVED,
        EtfStatus.WITHHELD,
        EtfStatus.FAILED,
    ]
    table = pq.read_table(tmp_path / "marketdata/etf_component/KR/2026/2026-12-17.parquet")
    assert table.column_names == ["etf", "symbol", "name", "weight"]
    log = json.loads(
        (tmp_path / "marketdata/etf_component_log/KR/2026/2026-12-17.json").read_text("utf-8")
    )
    assert log["etfs"]["091160"] == "KODEX 반도체"
    assert log["records"]["091160"] == {
        "status": "received",
        "received_at": "2026-12-17T11:40:00+00:00",
        "component_count": 3,
        "listed_count": 2,
        "error": None,
    }
    assert log["records"]["069500"]["component_count"] is None


def test_only_unfinished_etfs_are_pending(store: EtfComponentStore) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    assert store.pending(KR, DAY - timedelta(days=1)) is None
    store.add(KR, DAY, {"091160": CHIPS, "381180": failed()})
    assert store.pending(KR, DAY) == ("069500", "381180")
    store.add(KR, DAY, {"381180": received(count=31), "069500": received(count=201)})
    assert store.pending(KR, DAY) == ()
    assert store.read_day(KR, DAY)["091160"] == CHIPS


def test_received_etfs_never_change(store: EtfComponentStore) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    store.add(KR, DAY, {"091160": CHIPS})
    for outcome in (failed(), received(holding("005930", "1"))):
        with pytest.raises(ValueError, match="already stored"):
            store.add(KR, DAY, {"091160": outcome})
    with pytest.raises(ValueError, match="already listed"):
        store.start_day(KR, DAY, ETFS)
    assert store.read_day(KR, DAY) == {"091160": CHIPS}


def test_unlisted_etf_wrong_day_and_unstarted_day_are_rejected(store: EtfComponentStore) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    with pytest.raises(ValueError, match="not listed"):
        store.add(KR, DAY, {"000000": CHIPS})
    with pytest.raises(ValueError, match="not on"):
        store.add(KR, DAY, {"091160": failed(NOW + timedelta(hours=4))})
    with pytest.raises(ValueError, match="not started"):
        store.add(KR, DAY - timedelta(days=1), {"091160": CHIPS})
    with pytest.raises(ValueError, match="must not be empty"):
        store.start_day(KR, DAY - timedelta(days=1), {})


def test_rows_left_without_a_record_are_dropped(store: EtfComponentStore, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    log = tmp_path / "marketdata/etf_component_log/KR/2026/2026-12-17.json"
    before = log.read_bytes()
    store.add(KR, DAY, {"091160": CHIPS})
    # 구성만 쓰고 기록을 쓰기 전에 멈춘 모습이다.
    log.write_bytes(before)
    assert store.read_day(KR, DAY) == {}
    again = received(holding("005930", "1"))
    store.add(KR, DAY, {"091160": again})
    assert store.read_day(KR, DAY) == {"091160": again}


def test_missing_rows_and_broken_log_are_errors(store: EtfComponentStore, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    store.add(KR, DAY, {"091160": CHIPS})
    (tmp_path / "marketdata/etf_component/KR/2026/2026-12-17.parquet").unlink()
    with pytest.raises(StorageError):
        store.read_day(KR, DAY)
    (tmp_path / "marketdata/etf_component_log/KR/2026/2026-12-17.json").write_text("{")
    with pytest.raises(StorageError):
        store.pending(KR, DAY)


def test_stored_days_skip_strange_files(store: EtfComponentStore, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    folder = tmp_path / "marketdata/etf_component_log/KR/2026"
    (folder / "2026-12-17 copy.json").touch()
    (folder / "20261216.json").touch()
    assert store.stored_days(KR, date(2026, 1, 1), date(2026, 12, 31)) == {DAY}
    assert store.stored_days(KR, date(2026, 1, 1), date(2026, 12, 16)) == frozenset()


@pytest.mark.parametrize("weight", ["-0.1", "1.1", "0.1234567"])
def test_weights_that_do_not_fit_are_rejected(weight: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    with pytest.raises(ValueError, match="weight"):
        holding("005930", weight)


def test_snapshot_rules() -> None:
    """@doc: knowledge/semantic/design/Data.md#122-저장"""
    with pytest.raises(ValueError, match="repeat"):
        received(holding("005930", "0.5"), holding("005930", "0.4"))
    with pytest.raises(ValueError, match="failed"):
        EtfSnapshot(received_at=NOW, component_count=1, error="TRANSIENT")
    with pytest.raises(TypeError, match="component_count"):
        EtfSnapshot(received_at=NOW)
