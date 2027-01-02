"""실시간 호가·체결·지수 저장소와 그날 기록 테스트.

@doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
"""

from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from roboframework.market import Market
from roboframework.storage import (
    BookSnapshot,
    IndexValue,
    RealtimeDayLog,
    RealtimeDayRecord,
    RealtimeGap,
    RealtimeSelection,
    RealtimeStore,
    RealtimeValueError,
    StorageError,
    TradeTick,
    realtime,
)

KR = Market.KR
DAY = date(2026, 12, 24)


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour, minute, second), KR.timezone)


def book(symbol: str, second: int, price: str = "100") -> BookSnapshot:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    base = Decimal(price)
    return BookSnapshot(
        symbol=symbol,
        at=at(9, 0, second),
        received_at=at(9, 0, second),
        hour_class="0",
        asks=tuple((base + n, Decimal(10 * n)) for n in range(1, 11)),
        bids=tuple((base - n, Decimal(20 * n)) for n in range(1, 11)),
        total_ask_quantity=Decimal(550),
        total_bid_quantity=Decimal(1100),
    )


def trade(symbol: str, second: int, price: str = "100.5") -> TradeTick:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return TradeTick(
        symbol=symbol,
        at=at(9, 0, second),
        received_at=at(9, 0, second),
        price=Decimal(price),
        change=Decimal("-1.5"),
        volume=Decimal(3),
        cumulative_volume=Decimal(1000 + second),
        best_ask=Decimal(101),
        best_bid=Decimal(100),
        side="1",
    )


def tick(second: int) -> IndexValue:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return IndexValue(
        index="KOSPI",
        at=at(9, 0, second),
        received_at=at(9, 0, second),
        value=Decimal("5039.69"),
        change=Decimal("-12.01"),
        cumulative_volume=Decimal(123456),
        cumulative_amount=Decimal(9876543210),
    )


def day_folder(root: Path) -> Path:
    """@doc: knowledge/semantic/design/Data.md#131-폴더와-파일"""
    return root / "marketdata" / "realtime" / "KR" / "2026" / "2026-12-24"


def test_parts_are_read_in_order_and_merged_into_day_files(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#133-저장소"""
    store = RealtimeStore(tmp_path)
    first = [book("005930", 1), trade("005930", 1), book("000660", 2), tick(2)]
    second = [trade("000660", 3), book("005930", 4)]
    assert store.append(KR, DAY, first) == 4
    assert store.append(KR, DAY, second) == 2
    assert store.append(KR, DAY, []) == 0
    parts = sorted(path.name for path in (day_folder(tmp_path) / "parts").iterdir())
    assert parts == [
        "index-000001.parquet",
        "order_book-000001.parquet",
        "order_book-000002.parquet",
        "trade-000001.parquet",
        "trade-000002.parquet",
    ]
    books = (book("005930", 1), book("000660", 2), book("005930", 4))
    assert store.read_order_books(KR, DAY) == books
    assert store.read_order_books(KR, DAY, ["005930"]) == (books[0], books[2])
    assert store.read_order_books(KR, DAY, []) == ()

    store.merge_day(KR, DAY)
    assert not list((day_folder(tmp_path) / "parts").iterdir())
    assert store.read_order_books(KR, DAY) == books
    assert store.read_trades(KR, DAY) == (trade("005930", 1), trade("000660", 3))
    assert store.read_index_values(KR, DAY, ["KOSPI"]) == (tick(2),)
    assert store.days(KR) == (DAY,)

    # 합친 뒤에 더하면 이어지는 번호의 조각이 생기고 읽기와 다음 합치기가 덧붙인다.
    store.append(KR, DAY, [book("005930", 5)])
    assert (day_folder(tmp_path) / "parts" / "order_book-000003.parquet").exists()
    assert store.read_order_books(KR, DAY)[-1] == book("005930", 5)
    store.merge_day(KR, DAY)
    assert store.read_order_books(KR, DAY) == (*books, book("005930", 5))


def test_merge_interrupted_before_deleting_parts_is_repeated_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#131-폴더와-파일"""
    store = RealtimeStore(tmp_path)
    store.append(KR, DAY, [trade("005930", 1)])
    store.append(KR, DAY, [trade("005930", 2)])
    original = Path.unlink

    def stop(path: Path, missing_ok: bool = False) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "unlink", stop)
    with pytest.raises(KeyboardInterrupt):
        store.merge_day(KR, DAY)
    monkeypatch.setattr(Path, "unlink", original)
    # 하루 파일과 남은 조각을 함께 읽어도 겹치지 않는다.
    assert store.read_trades(KR, DAY) == (trade("005930", 1), trade("005930", 2))
    store.merge_day(KR, DAY)
    assert store.read_trades(KR, DAY) == (trade("005930", 1), trade("005930", 2))
    table = pq.read_table(day_folder(tmp_path) / "trade.parquet")
    assert table.column("part").to_pylist() == [1, 2]


def test_values_that_cannot_be_stored_are_rejected(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#132-열"""
    with pytest.raises(RealtimeValueError):
        trade("005930", 1).__class__(**{**_fields(trade("005930", 1)), "volume": Decimal("1.5")})
    with pytest.raises(RealtimeValueError):
        trade("005930", 1).__class__(**{**_fields(trade("005930", 1)), "price": Decimal("0.00001")})
    with pytest.raises(RealtimeValueError):
        BookSnapshot(**{**_fields(book("005930", 1)), "asks": ()})
    with pytest.raises(TypeError):
        trade("005930", 1).__class__(**{**_fields(trade("005930", 1)), "price": 100})
    with pytest.raises(ValueError):
        trade("005930", 1).__class__(**{**_fields(trade("005930", 1)), "at": datetime(2026, 1, 1)})
    store = RealtimeStore(tmp_path)
    other_day = TradeTick(**{**_fields(trade("005930", 1)), "at": at(9, day=date(2026, 12, 23))})
    with pytest.raises(RealtimeValueError):
        store.append(KR, DAY, [trade("005930", 1), other_day])
    with pytest.raises(TypeError):
        store.append(KR, DAY, ["trade"])
    assert store.days(KR) == ()


def test_broken_files_are_errors(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#133-저장소"""
    store = RealtimeStore(tmp_path)
    store.append(KR, DAY, [trade("005930", 1)])
    (day_folder(tmp_path) / "parts" / "trade-000001.parquet").write_bytes(b"broken")
    with pytest.raises(StorageError):
        store.read_trades(KR, DAY)
    with pytest.raises(StorageError):
        store.merge_day(KR, DAY)


def test_day_record_round_trip(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#133-저장소"""
    log = RealtimeDayLog(tmp_path)
    assert log.read(KR, DAY) is None
    record = RealtimeDayRecord(
        day=DAY,
        selections=(
            RealtimeSelection(session="LIVE", channel="index", key="KOSPI", reason="index"),
            RealtimeSelection(session="PAPER", channel="trade", key="005930", reason="turnover"),
        ),
        gaps=(
            RealtimeGap(session="LIVE", start=at(10), end=at(10, 1), reason="disconnected"),
            RealtimeGap(session="PAPER", start=at(11), end=None, reason="TRANSIENT"),
        ),
        started_at=at(8, 30),
        finished_at=None,
        saved_at=at(12),
        rows={"trade": 3},
        errors={"MALFORMED": 1},
    )
    log.write(KR, record)
    assert log.read(KR, DAY) == record
    path = tmp_path / "marketdata" / "realtime_log" / "KR" / "2026" / "2026-12-24.json"
    path.write_text('{"version": 1, "day": 3}', encoding="utf-8")
    with pytest.raises(StorageError):
        log.read(KR, DAY)
    with pytest.raises(ValueError):
        RealtimeSelection(session="LIVE", channel="quote", key="005930", reason="x")
    with pytest.raises(ValueError):
        RealtimeGap(session="LIVE", start=at(10), end=at(9), reason="x")
    with pytest.raises(ValueError):
        RealtimeDayRecord(day=DAY, rows={"trade": -1})


def test_module_keeps_parts_under_the_day_folder() -> None:
    """@doc: knowledge/semantic/design/Data.md#131-폴더와-파일"""
    assert realtime.KINDS == ("order_book", "trade", "index")


def _fields(item: object) -> dict[str, object]:
    return {name: getattr(item, name) for name in item.__slots__}
