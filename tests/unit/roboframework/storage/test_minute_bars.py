"""1분봉 저장소 테스트.

@doc: knowledge/semantic/design/Data.md#4-1분봉-저장소
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import MinuteBarError, MinuteBarStore, StorageError

DAY = date(2026, 12, 15)
KST = Market.KR.timezone
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
KODEX = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)
FUTURE = Instrument(
    market=Market.KR,
    symbol="101S12",
    asset_class=AssetClass.FUTURE,
    underlying="KOSPI200",
    expiry=date(2026, 12, 10),
)


def bar(instrument: Instrument, minute: int, close: str = "100", day: date = DAY) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    price = Decimal(close)
    return Bar(
        instrument=instrument,
        interval=BarInterval.MINUTE_1,
        start=datetime(day.year, day.month, day.day, 9, minute, tzinfo=KST),
        open=price,
        high=price + 1,
        low=price - 1,
        close=price,
        volume=Decimal(10),
    )


def file_of(root: Path, day: date = DAY) -> Path:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    return root / "marketdata" / "minute" / "KR" / str(day.year) / f"{day}.parquet"


def test_round_trip_returns_the_same_bars_in_market_time(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    bars = {KODEX: (bar(KODEX, 0, "35000.1234"),), SAMSUNG: (bar(SAMSUNG, 0), bar(SAMSUNG, 1))}
    store.replace(Market.KR, DAY, bars)
    stored = store.read_day(Market.KR, DAY)
    assert stored == bars
    assert stored[SAMSUNG][0].start.tzinfo == KST
    assert store.stored_symbols(Market.KR, DAY) == {"005930", "069500"}


def test_file_has_the_documented_columns(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#41-열"""
    MinuteBarStore(tmp_path).replace(
        Market.KR, DAY, {KODEX: (bar(KODEX, 0),), SAMSUNG: (bar(SAMSUNG, 0),)}
    )
    table = pq.read_table(file_of(tmp_path))
    price = pa.decimal128(18, 4)
    assert dict(zip(table.schema.names, table.schema.types, strict=True)) == {
        "symbol": pa.string(),
        "asset_class": pa.string(),
        "start": pa.timestamp("us", tz="UTC"),
        "open": price,
        "high": price,
        "low": price,
        "close": price,
        "volume": pa.int64(),
    }
    assert table["symbol"].to_pylist() == ["005930", "069500"]
    assert table["start"][0].as_py() == datetime(2026, 12, 15, 0, 0, tzinfo=UTC)


def test_replace_changes_only_the_given_instruments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    store.replace(
        Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 0), bar(SAMSUNG, 1)), KODEX: (bar(KODEX, 0),)}
    )
    store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 2, "200"),)})
    assert store.read_day(Market.KR, DAY) == {
        SAMSUNG: (bar(SAMSUNG, 2, "200"),),
        KODEX: (bar(KODEX, 0),),
    }
    store.replace(Market.KR, DAY, {SAMSUNG: ()})
    assert store.stored_symbols(Market.KR, DAY) == {"069500"}


def test_nothing_to_store_makes_no_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    store.replace(Market.KR, DAY, {SAMSUNG: ()})
    assert list(tmp_path.iterdir()) == []
    assert store.read_day(Market.KR, DAY) == {}
    assert store.stored_symbols(Market.KR, DAY) == frozenset()


def test_read_day_selects_symbols(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 0),), KODEX: (bar(KODEX, 0),)})
    assert set(store.read_day(Market.KR, DAY, ["069500", "999999"])) == {KODEX}
    assert store.read_day(Market.KR, DAY, []) == {}


def test_path_that_looks_like_a_partition_adds_no_column(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path / "symbol=x")
    store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 0),)})
    assert set(store.read_day(Market.KR, DAY)) == {SAMSUNG}


def test_read_bars_spans_days_and_excludes_the_end(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    next_day = DAY + timedelta(days=2)
    store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 0), bar(SAMSUNG, 1))})
    store.replace(
        Market.KR,
        next_day,
        {SAMSUNG: (bar(SAMSUNG, 0, day=next_day), bar(SAMSUNG, 1, day=next_day))},
    )
    # UTC로 물어도 시장 날짜의 파일을 찾는다.
    start = bar(SAMSUNG, 1).start.astimezone(UTC)
    end = bar(SAMSUNG, 1, day=next_day).start.astimezone(UTC)
    assert store.read_bars(SAMSUNG, start, end) == (
        bar(SAMSUNG, 1),
        bar(SAMSUNG, 0, day=next_day),
    )
    with pytest.raises(ValueError):
        store.read_bars(SAMSUNG, end, start)


@pytest.mark.parametrize(
    "bars",
    [
        pytest.param((bar(KODEX, 0),), id="other instrument"),
        pytest.param((bar(SAMSUNG, 0, day=DAY - timedelta(days=1)),), id="other day"),
        pytest.param((bar(SAMSUNG, 1), bar(SAMSUNG, 0)), id="out of order"),
        pytest.param((bar(SAMSUNG, 0), bar(SAMSUNG, 0)), id="same minute twice"),
        pytest.param((bar(SAMSUNG, 0, "1.00001"),), id="too many decimal places"),
        pytest.param((bar(SAMSUNG, 0, "1E14"),), id="price too large"),
        pytest.param((replace(bar(SAMSUNG, 0), volume=Decimal("0.5")),), id="fractional volume"),
        pytest.param((replace(bar(SAMSUNG, 0), volume=Decimal(2**63)),), id="volume too large"),
        pytest.param((replace(bar(SAMSUNG, 0), interval=BarInterval.MINUTE_5),), id="interval"),
    ],
)
def test_unstorable_bars_leave_the_file_unchanged(tmp_path: Path, bars: tuple[Bar, ...]) -> None:
    """@doc: knowledge/semantic/design/Data.md#42-저장할-수-있는-봉"""
    store = MinuteBarStore(tmp_path)
    store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 5),)})
    with pytest.raises(MinuteBarError):
        store.replace(Market.KR, DAY, {SAMSUNG: bars})
    assert store.read_day(Market.KR, DAY) == {SAMSUNG: (bar(SAMSUNG, 5),)}


def test_replace_rejects_wrong_instruments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    same_symbol = replace(SAMSUNG, asset_class=AssetClass.ETF)
    for market, bars in (
        (Market.US, {SAMSUNG: ()}),
        (Market.KR, {FUTURE: ()}),
        (Market.KR, {SAMSUNG: (), same_symbol: ()}),
    ):
        with pytest.raises(MinuteBarError):
            store.replace(market, DAY, bars)


def test_unreadable_file_is_an_error_and_is_not_overwritten(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#43-minutebarstore"""
    store = MinuteBarStore(tmp_path)
    path = file_of(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"broken")
    for call in (
        lambda: store.read_day(Market.KR, DAY),
        lambda: store.stored_symbols(Market.KR, DAY),
        lambda: store.replace(Market.KR, DAY, {SAMSUNG: (bar(SAMSUNG, 0),)}),
    ):
        with pytest.raises(StorageError, match="2026-12-15.parquet"):
            call()
    assert path.read_bytes() == b"broken"


def test_file_with_other_columns_is_an_error(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#41-열"""
    path = file_of(tmp_path)
    path.parent.mkdir(parents=True)
    pq.write_table(pa.table({"symbol": ["005930"]}), path)
    with pytest.raises(StorageError, match="unexpected columns"):
        MinuteBarStore(tmp_path).read_day(Market.KR, DAY)
