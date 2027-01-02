"""가짜 FMP 응답의 지정 미국 일봉 저장과 실패 뒤 파일 보존.

@doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
"""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from urllib.parse import parse_qs, urlsplit

import pyarrow as pa
import pyarrow.parquet as parquet
import pytest

from roboframework.collector.fmp_daily import collect_fmp_daily
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import MarketDataError
from roboframework.marketdata.fmp import FmpMarketDataSource
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.storage import RawDailyBarStore, StorageError, files
from roboframework.storage.fmp_daily import FmpDailySeries, FmpDailySnapshot, FmpDailyStore

FIRST, LAST = date(2026, 3, 6), date(2026, 3, 9)
CAPTURED = datetime(2026, 3, 10, 4, 1, tzinfo=UTC)
KEY = "fake-fmp-test-key"
PROFILE = "/stable/profile"
RAW = "/stable/historical-price-eod/non-split-adjusted"
ADJUSTED = "/stable/historical-price-eod/full"
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
SPY = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.ETF)
SYMBOLS = ("AAPL", "SPY")


def _bar(instrument: Instrument, day: date, price: str, volume: int) -> Bar:
    value = Decimal(price)
    return Bar(
        instrument=instrument, interval=BarInterval.DAY,
        start=datetime.combine(day, time.min, Market.US.timezone),
        open=value, high=value, low=value, close=value, volume=Decimal(volume),
    )


def _payload(bar: Bar, *, raw: bool) -> bytes:
    prices = ("adjOpen", "adjHigh", "adjLow", "adjClose") if raw else ("open", "high", "low", "close")
    # Decimal을 JSON 수로 보내되 가짜 공급원에서도 float로 한 번 더 반올림하지 않는다.
    cells = ",".join(f'{json.dumps(name)}:{value}' for name, value in zip(
        prices, (bar.open, bar.high, bar.low, bar.close), strict=True,
    ))
    return (
        f'{{"symbol":{json.dumps(bar.instrument.symbol)},"date":"{bar.start.date()}",'
        f'{cells},"volume":{bar.volume}}}'
    ).encode()


class _FakeFmp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []
        self.fail: tuple[str, str] | None = None
        self.series = {
            "AAPL": FmpDailySeries(
                instrument=APPLE,
                raw=(_bar(APPLE, FIRST, "149.12345678", 0), _bar(APPLE, LAST, "150.98765", 41)),
                split_adjusted=(_bar(APPLE, LAST, "75.4938275", 82),),
            ),
            "SPY": FmpDailySeries(
                instrument=SPY,
                raw=(_bar(SPY, LAST, "501.10001", 3),),
                split_adjusted=(),
            ),
        }

    def __call__(self, request: HttpRequest) -> HttpResponse:
        url = urlsplit(request.url)
        assert (request.method, url.scheme, url.hostname, request.body) == (
            "GET", "https", "financialmodelingprep.com", None,
        )
        query = parse_qs(url.query)
        assert query.pop("apikey") == [KEY]
        (symbol,) = query.pop("symbol")
        self.calls.append((url.path, symbol, tuple(query.get("from", ())), tuple(query.get("to", ()))))
        if (url.path, symbol) == self.fail:
            return HttpResponse(status=503, body=b"[]")
        item = self.series[symbol]
        if url.path == PROFILE:
            assert not query
            profile = {
                "symbol": symbol, "companyName": f"Fixture {symbol}", "currency": "USD",
                "exchange": "NASDAQ" if symbol == "AAPL" else "NYSE ARCA",
                "isEtf": symbol == "SPY", "isFund": False,
            }
            return HttpResponse(status=200, body=json.dumps([profile]).encode())
        assert url.path in (RAW, ADJUSTED)
        rows = item.raw if url.path == RAW else item.split_adjusted
        return HttpResponse(
            status=200, body=b"[" + b",".join(_payload(bar, raw=url.path == RAW) for bar in reversed(rows)) + b"]",
        )

    def source(self) -> FmpMarketDataSource:
        return FmpMarketDataSource(KEY, symbols=SYMBOLS, call_interval=timedelta(0), http=self)


def test_selected_us_symbols_preserve_both_prices_and_do_not_replace_raw_market_files(tmp_path: Path) -> None:
    """기존 전종목 원주가와 분리해 두 종목의 두 가격 기준, 정밀도, 빈 목록을 보존한다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    raw_market = RawDailyBarStore(tmp_path)
    original = _bar(APPLE, FIRST, "123.4567", 100)
    raw_market.replace_day(Market.US, FIRST, (original,), listed_shares={APPLE: 1000})
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.parquet")}
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    assert store.read(FIRST, LAST, SYMBOLS) is None
    path = collect_fmp_daily(fake.source(), store, SYMBOLS[::-1], FIRST, LAST, at=CAPTURED)
    assert path.is_relative_to(tmp_path / "marketdata" / "fmp_daily" / "US")
    assert path.is_file()
    schema = parquet.read_schema(path)
    metadata = json.loads(schema.metadata[b"roboframework.fmp_daily"])
    assert (metadata["provider"], metadata["market"], metadata["scope"]) == ("fmp", "US", "selected_symbols")
    assert "listed_shares" not in schema.names
    snapshot = store.read(FIRST, LAST, SYMBOLS)
    assert snapshot is not None and snapshot == store.read(FIRST, LAST, SYMBOLS[::-1])
    assert (snapshot.first_day, snapshot.last_day, snapshot.captured_at) == (FIRST, LAST, CAPTURED)
    assert {item.instrument.symbol: item for item in snapshot.series} == fake.series
    (apple,) = [item for item in snapshot.series if item.instrument == APPLE]
    assert apple.raw[0].volume == 0 and apple.raw[0].close == Decimal("149.12345678")
    assert [bar.start.astimezone(UTC).hour for bar in apple.raw] == [5, 4]
    assert [bar.start.astimezone(Market.US.timezone).date() for bar in apple.split_adjusted] == [LAST]
    assert sorted((path, symbol) for path, symbol, _, _ in fake.calls if path != PROFILE) == sorted(
        (path, symbol) for path in (ADJUSTED, RAW) for symbol in SYMBOLS
    )
    assert all((first, last) == ((FIRST.isoformat(),), (LAST.isoformat(),))
               for path, _, first, last in fake.calls if path != PROFILE)
    assert raw_market.read_bars(Market.US, FIRST, LAST) == {APPLE: (original,)}
    assert raw_market.read_listed_shares(Market.US, FIRST, LAST) == {APPLE: {FIRST: 1000}}
    assert before and {path: path.read_bytes() for path in before} == before
    assert store.read(FIRST, LAST, ("AAPL",)) is None
    assert store.read(FIRST, FIRST, SYMBOLS) is None


def test_the_new_york_capture_day_is_not_a_finished_day(tmp_path: Path) -> None:
    """UTC 날짜가 바뀌어도 뉴욕 현지 자정 전이면 그날의 공급원 호출을 막는다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    before_midnight = CAPTURED - timedelta(minutes=2)
    assert before_midnight.date() != LAST and before_midnight.astimezone(Market.US.timezone).date() == LAST
    with pytest.raises(ValueError):
        collect_fmp_daily(fake.source(), store, SYMBOLS, FIRST, LAST, at=before_midnight)
    assert not fake.calls and store.read(FIRST, LAST, SYMBOLS) is None


def test_empty_provider_lists_still_keep_the_requested_symbols(tmp_path: Path) -> None:
    """두 가격 응답이 모두 비어도 요청한 종목과 기간을 남긴다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    fake.series = {name: replace(item, raw=(), split_adjusted=()) for name, item in fake.series.items()}
    store = FmpDailyStore(tmp_path)
    path = collect_fmp_daily(fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED)
    assert parquet.read_metadata(path).num_rows == 0
    snapshot = store.read(FIRST, LAST, SYMBOLS)
    assert snapshot is not None
    assert (snapshot.first_day, snapshot.last_day) == (FIRST, LAST)
    assert {item.instrument.symbol: item for item in snapshot.series} == fake.series


def test_older_or_conflicting_capture_cannot_replace_a_snapshot(tmp_path: Path) -> None:
    """같은 자료의 재시도를 허용하고 시각이나 자료가 어긋난 교체를 거절한다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    newer = FmpDailySnapshot(first_day=FIRST, last_day=LAST, captured_at=CAPTURED, series=tuple(fake.series.values()))
    retried = replace(newer, series=tuple(reversed(newer.series)))
    older = replace(retried, captured_at=CAPTURED - timedelta(seconds=1))
    conflicting = replace(retried, series=(replace(fake.series["SPY"], raw=()), fake.series["AAPL"]))
    path = store.write(newer)
    contents = path.read_bytes()
    assert store.write(retried) == path
    assert path.read_bytes() == contents
    for snapshot in (older, conflicting):
        with pytest.raises(StorageError):
            store.write(snapshot)
    found = store.read(FIRST, LAST, SYMBOLS[::-1])
    assert path.read_bytes() == contents and found is not None
    assert found.captured_at == CAPTURED
    assert {item.instrument.symbol: item for item in found.series} == fake.series


def test_overlapping_writers_keep_the_newest_capture(tmp_path: Path) -> None:
    """같은 요청에 대한 두 쓰기가 겹쳐도 더 새로운 수집만 남는다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    older = FmpDailySnapshot(first_day=FIRST, last_day=LAST, captured_at=CAPTURED, series=tuple(fake.series.values()))
    newer = replace(older, captured_at=CAPTURED + timedelta(minutes=1))
    ready = Barrier(2, timeout=5)

    def write(snapshot: FmpDailySnapshot) -> Path:
        ready.wait()
        return FmpDailyStore(tmp_path).write(snapshot)

    with ThreadPoolExecutor(max_workers=2) as executor:
        older_write = executor.submit(write, older)
        latest_path = executor.submit(write, newer).result(timeout=5)
        try:
            older_path = older_write.result(timeout=5)
        except StorageError:
            pass  # 새 파일을 먼저 썼으면 이전 수집은 거절된다.
        else:
            assert older_path == latest_path
    found = FmpDailyStore(tmp_path).read(FIRST, LAST, SYMBOLS)
    assert found is not None and found.captured_at == newer.captured_at


def test_reader_keeps_one_file_open_during_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """파일을 읽기 시작한 뒤 교체돼도 이전 파일의 스키마와 행만 읽는다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    older = FmpDailySnapshot(first_day=FIRST, last_day=LAST, captured_at=CAPTURED, series=tuple(fake.series.values()))
    newer = replace(older, captured_at=CAPTURED + timedelta(minutes=1),
                    series=tuple(replace(item, raw=(), split_adjusted=()) for item in older.series))
    path = store.write(older)
    replacement = FmpDailyStore(tmp_path / "replacement").write(newer)
    original_open = parquet.ParquetFile

    def open_during_replacement(handle):
        replacement.replace(path)
        return original_open(handle)

    with monkeypatch.context() as patch:
        patch.setattr(parquet, "ParquetFile", open_during_replacement)
        assert store.read(FIRST, LAST, SYMBOLS) == older
    assert store.read(FIRST, LAST, SYMBOLS) == newer


@pytest.mark.parametrize("invalid", ["scope", "basis", "open"])
def test_read_rejects_corrupt_snapshot_metadata_and_rows(tmp_path: Path, invalid: str) -> None:
    """범위 메타데이터나 행이 틀리면 파일이 있는 성공으로 읽지 않는다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    path = collect_fmp_daily(fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED)
    table = parquet.read_table(path)
    if invalid == "scope":
        key = b"roboframework.fmp_daily"
        metadata = dict(table.schema.metadata or {})
        payload = json.loads(metadata[key])
        payload["scope"] = "entire_market"
        metadata[key] = json.dumps(payload).encode()
        table = table.replace_schema_metadata(metadata)
    else:
        index = table.schema.get_field_index(invalid)
        values = table.column(index).to_pylist()
        values[0] = "invalid"
        table = table.set_column(index, table.schema.field(index), pa.array(values, type=pa.string()))
    parquet.write_table(table, path)
    with pytest.raises(StorageError, match="invalid FMP daily snapshot"):
        store.read(FIRST, LAST, SYMBOLS)


@pytest.mark.parametrize("endpoint", [RAW, ADJUSTED])
def test_partial_provider_failure_leaves_the_previous_snapshot(tmp_path: Path, endpoint: str) -> None:
    """원주가 또는 수정주가 한쪽이라도 실패하면 앞의 양쪽 가격 파일을 유지한다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    path = collect_fmp_daily(fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED)
    before = path.read_bytes()
    fake.calls.clear()
    fake.fail = (endpoint, "SPY")
    with pytest.raises(MarketDataError):
        collect_fmp_daily(
            fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED + timedelta(minutes=1),
        )
    assert any((path, symbol) == fake.fail for path, symbol, _, _ in fake.calls)
    assert path.read_bytes() == before
    snapshot = store.read(FIRST, LAST, SYMBOLS)
    assert snapshot is not None and snapshot.captured_at == CAPTURED


def test_failure_syncing_the_temporary_file_keeps_the_previous_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """임시 파일을 쓴 뒤 디스크 쓰기가 실패하면 앞 파일을 보존한다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    fake = _FakeFmp()
    store = FmpDailyStore(tmp_path)
    path = collect_fmp_daily(fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED)
    before = path.read_bytes()
    existing_files = set(path.parent.iterdir())
    attempts: list[int] = []

    def disk_full(descriptor: int) -> None:
        pending = set(path.parent.iterdir()) - existing_files
        assert any(candidate.is_file() and candidate.stat().st_size > 0 for candidate in pending)
        assert path.read_bytes() == before
        attempts.append(descriptor)
        raise OSError("fake disk write failed")

    with monkeypatch.context() as patch:
        patch.setattr(files.os, "fsync", disk_full)
        with pytest.raises((OSError, StorageError)):
            collect_fmp_daily(
                fake.source(), store, SYMBOLS, FIRST, LAST, at=CAPTURED + timedelta(minutes=1),
            )
    assert len(attempts) == 1
    assert path.read_bytes() == before and set(path.parent.iterdir()) == existing_files
