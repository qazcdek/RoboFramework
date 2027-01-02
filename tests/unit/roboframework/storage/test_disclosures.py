"""DART 공시 목록·고유번호 목록 저장소와 날짜별 받은 기록 테스트.

@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리
"""

import dataclasses
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from roboframework.market import Market
from roboframework.storage import (
    CorpCodeRow,
    CorpCodeStore,
    DisclosureDay,
    DisclosureDayLog,
    DisclosureRow,
    DisclosureStore,
    StorageError,
)

KR = Market.KR
DAY = date(2026, 12, 23)
RECEIVED = datetime(2026, 12, 24, 6, 0, tzinfo=KR.timezone)


def disclosure(
    number: int,
    day: date = DAY,
    *,
    stock_code: str | None = "005930",
    remarks: str = "유",
    market: str = "KOSPI",
    received_at: datetime = RECEIVED,
) -> DisclosureRow:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return DisclosureRow(
        receipt_no=f"{day:%Y%m%d}{number:06d}",
        corp_code="00126380",
        stock_code=stock_code,
        corp_name="삼성전자",
        report_name="[기재정정]주요사항보고서",
        filer_name="삼성전자",
        receipt_date=day,
        remarks=remarks,
        market=market,
        available_at=datetime.combine(day + timedelta(days=1), datetime.min.time(), KR.timezone),
        received_at=received_at,
    )


def test_add_and_read_round_trip(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    items = [disclosure(2), disclosure(1, stock_code=None, market="OTHER")]
    assert store.add(KR, items) == 2
    read = store.read(KR, DAY, DAY)
    assert read == tuple(sorted(items, key=lambda d: d.receipt_no))
    assert read[0].available_at == datetime(2026, 12, 24, tzinfo=KR.timezone)
    path = tmp_path / "marketdata/disclosure/KR/2026/2026-12-23.parquet"
    assert pq.ParquetFile(path).metadata.row_group(0).column(0).compression == "ZSTD"
    assert store.days(KR) == (DAY,)


def test_same_receipt_no_is_kept_once_and_first_row_wins(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    assert store.add(KR, [disclosure(1), disclosure(1, remarks="유정")]) == 1
    later = RECEIVED + timedelta(days=30)
    again = [disclosure(1, remarks="유정", received_at=later), disclosure(2, received_at=later)]
    assert store.add(KR, again) == 1
    assert store.add(KR, again) == 0
    read = store.read(KR, DAY, DAY)
    assert [item.remarks for item in read] == ["유", "유"]
    assert [item.received_at for item in read] == [RECEIVED, later]


def test_add_splits_by_receipt_date(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    other = DAY + timedelta(days=1)
    store.add(KR, [disclosure(1), disclosure(1, other)])
    assert store.days(KR) == (DAY, other)
    assert len(store.read(KR, other, other)) == 1
    assert len(store.read(KR, DAY, other)) == 2
    assert store.read(KR, DAY - timedelta(days=5), DAY - timedelta(days=1)) == ()


def test_read_filters_by_available_at_and_stock(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    nxt = DAY + timedelta(days=1)
    store.add(KR, [disclosure(1), disclosure(2, stock_code="000660"), disclosure(1, nxt)])
    morning = datetime(2026, 12, 24, 7, 30, tzinfo=KR.timezone)
    seen = store.read(KR, DAY, nxt, available_by=morning)
    assert {item.receipt_date for item in seen} == {DAY}
    just_before = datetime(2026, 12, 23, 23, 59, tzinfo=KR.timezone).astimezone(UTC)
    assert store.read(KR, DAY, nxt, available_by=just_before) == ()
    only = store.read(KR, DAY, nxt, stock_codes=["000660"])
    assert [item.stock_code for item in only] == ["000660"]


def test_add_rejects_bad_input(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    with pytest.raises(ValueError):
        disclosure(1, received_at=datetime(2026, 12, 24))
    with pytest.raises(ValueError):
        disclosure(1, market="Y")
    with pytest.raises(TypeError):
        store.add(KR, ["x"])  # type: ignore[list-item]


def test_broken_file_is_storage_error(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    store.add(KR, [disclosure(1)])
    path = tmp_path / "marketdata/disclosure/KR/2026/2026-12-23.parquet"
    path.write_bytes(b"broken")
    with pytest.raises(StorageError):
        store.read(KR, DAY, DAY)
    with pytest.raises(StorageError):
        store.add(KR, [disclosure(2)])


def test_day_log(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    log = DisclosureDayLog(tmp_path)
    assert log.read(KR) == {} and log.last_day(KR) is None
    first = DisclosureDay(day=DAY, received=3, added=3, received_at=RECEIVED)
    empty = DisclosureDay(day=DAY + timedelta(days=1), received=0, added=0, received_at=RECEIVED)
    log.put(KR, [empty, first])
    assert log.read(KR) == {first.day: first, empty.day: empty}
    assert log.last_day(KR) == empty.day
    again = DisclosureDay(day=DAY, received=3, added=0, received_at=RECEIVED)
    log.put(KR, [again])
    assert log.read(KR)[DAY] == again
    (tmp_path / "marketdata/disclosure_log/KR/days.json").write_text("{", encoding="utf-8")
    with pytest.raises(StorageError):
        log.read(KR)


@pytest.mark.parametrize(
    ("received", "added", "error"),
    [(-1, 0, ValueError), (1, 2, ValueError), (True, 0, TypeError), (1.0, 0, TypeError)],
)
def test_day_record_rules(received: object, added: int, error: type[Exception]) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    with pytest.raises(error):
        DisclosureDay(day=DAY, received=received, added=added, received_at=RECEIVED)  # type: ignore[arg-type]


def corp(code: str, stock: str | None = None, modified: date = DAY) -> CorpCodeRow:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return CorpCodeRow(
        corp_code=code,
        corp_name=f"회사{code}",
        english_name=None if stock is None else f"Company {code}",
        stock_code=stock,
        modify_date=modified,
    )


def test_corp_code_store(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = CorpCodeStore(tmp_path)
    assert store.latest(KR) is None and store.read(KR, DAY) is None
    first = (corp("00000002"), corp("00000001", "005930"))
    store.write(KR, DAY, first)
    later = DAY + timedelta(days=7)
    store.write(KR, later, (corp("00000001", "005930"),))
    assert store.read(KR, DAY) == tuple(sorted(first, key=lambda c: c.corp_code))
    assert store.days(KR) == (DAY, later)
    assert store.latest(KR) == (later, (corp("00000001", "005930"),))
    latest = store.latest(KR, on_or_before=later - timedelta(days=1))
    assert latest is not None and latest[0] == DAY
    assert store.latest(KR, on_or_before=DAY - timedelta(days=1)) is None


def test_corp_code_store_rejects_bad_lists(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = CorpCodeStore(tmp_path)
    with pytest.raises(ValueError):
        store.write(KR, DAY, ())
    with pytest.raises(ValueError):
        store.write(KR, DAY, (corp("00000001"), corp("00000001")))
    with pytest.raises(TypeError):
        store.write(KR, DAY, ("00000001",))  # type: ignore[arg-type]
    store.write(KR, DAY, (corp("00000001"),))
    (tmp_path / "marketdata/dart_corp_code/KR/2026/2026-12-23.parquet").write_bytes(b"x")
    with pytest.raises(StorageError):
        store.read(KR, DAY)


def test_read_can_keep_only_names_that_match(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#143-저장과-중복-처리"""
    store = DisclosureStore(tmp_path)
    periodic = dataclasses.replace(disclosure(2), report_name="[기재정정]분기보고서 (2026.09)")
    store.add(KR, [disclosure(1), periodic])
    read = store.read(KR, DAY, DAY, name_pattern="(사업|반기|분기)보고서")
    assert read == (periodic,)
    assert len(store.read(KR, DAY, DAY)) == 2
