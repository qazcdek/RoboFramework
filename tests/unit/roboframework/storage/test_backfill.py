"""2016년부터 채우기의 저장 쪽 테스트: 폐지 목록, 표시, 진행, 상장주식수가 빈 연도 파일.

@doc: knowledge/semantic/design/Data.md#16-2016년부터-채우기
"""

import os
import threading
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    DailyBarError,
    IndexCloseStore,
    RawDailyBarStore,
    StorageError,
)
from roboframework.storage.backfill import (
    BACKFILL_FIRST_DAY,
    BackfillProgressLog,
    BackfillState,
    BackfillStatus,
    BackfillStatusLog,
    DelistedCoverage,
    DelistedEntry,
    DelistedList,
    SeriesProgress,
    SymbolProgress,
    read_backfill_status,
)
from roboframework.storage.files import write_lock

KR = Market.KR
A = Instrument(market=KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=KR, symbol="000002", asset_class=AssetClass.STOCK)
OLD, OLDER, NEW = date(2019, 12, 30), date(2016, 1, 4), date(2020, 1, 2)


def make_bar(instrument: Instrument, day: date, price: str) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    value = Decimal(price)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), KR.timezone),
        open=value,
        high=value,
        low=value,
        close=value,
        volume=Decimal(10),
    )


def write_delisted(tmp_path: Path, text: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    path = DelistedList(tmp_path).path(KR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_delisted_list_is_read_in_symbol_order(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    assert DelistedList(tmp_path).read(KR) is None
    write_delisted(
        tmp_path,
        "name,symbol,delisted_on,asset_class\n가회사,051170,2018-06-29,\n나,000300,2017-01-02,etf\n",
    )
    listed = DelistedList(tmp_path).read(KR)
    assert listed is not None
    assert listed.entries == (
        DelistedEntry(
            symbol="000300", delisted_on=date(2017, 1, 2), name="나", asset_class=AssetClass.ETF
        ),
        DelistedEntry(symbol="051170", delisted_on=date(2018, 6, 29), name="가회사"),
    )
    assert len(listed.sha256) == 64


@pytest.mark.parametrize(
    "text",
    [
        "symbol,name\n051170,a\n",
        "symbol,delisted_on\n51170,2018-06-29\n",
        "symbol,delisted_on\n051170,2018-13-01\n",
        "symbol,delisted_on\n051170,2018-06-29\n051170,2018-06-30\n",
        "symbol,delisted_on,asset_class\n051170,2018-06-29,bond\n",
    ],
)
def test_wrong_delisted_list_is_refused(tmp_path: Path, text: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    write_delisted(tmp_path, text)
    with pytest.raises(StorageError):
        DelistedList(tmp_path).read(KR)


def test_status_and_progress_round_trip(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    assert read_backfill_status(tmp_path, KR) is None
    status = BackfillStatus(first_day=BACKFILL_FIRST_DAY, survivors_only=True)
    BackfillStatusLog(tmp_path).write(KR, status)
    assert read_backfill_status(tmp_path, KR) == status
    assert status.listed_shares_from == 2020

    log = BackfillProgressLog(tmp_path)
    assert log.read_series(KR) == {} and log.read_symbols(KR) == {}
    log.update_series(KR, "KOSPI", SeriesProgress(first_day=OLDER, through=OLD))
    record = SymbolProgress(first_day=OLDER, state=BackfillState.DONE, wrote_adjusted=True)
    log.update_symbols(KR, {"000001": record})
    log.update_symbols(KR, {})
    assert log.read_series(KR) == {"KOSPI": SeriesProgress(first_day=OLDER, through=OLD)}
    assert log.read_symbols(KR) == {"000001": record}


def test_broken_status_and_progress_stop(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    log = BackfillProgressLog(tmp_path)
    log.update_series(KR, "KOSPI", SeriesProgress(first_day=OLDER, through=OLD))
    folder = tmp_path / "marketdata" / "backfill" / "KR"
    (folder / "progress.json").write_text("{", encoding="utf-8")
    (folder / "status.json").write_text('{"version": 1}', encoding="utf-8")
    with pytest.raises(StorageError):
        log.read_symbols(KR)
    with pytest.raises(StorageError):
        read_backfill_status(tmp_path, KR)
    with pytest.raises(TypeError):
        SymbolProgress(first_day=OLDER, state="done")  # type: ignore[arg-type]


def test_backfill_year_has_empty_listed_shares(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#168-상장주식수가-빈-연도"""
    store = RawDailyBarStore(tmp_path)
    store.replace_day(KR, NEW, [make_bar(A, NEW, "100")], listed_shares={A: 1000})
    store.update_backfill(KR, {A: {OLDER: make_bar(A, OLDER, "50"), OLD: None}})
    store.update_backfill(KR, {B: {OLD: make_bar(B, OLD, "7")}})
    # 같은 날을 다시 주면 바꾼다.
    store.update_backfill(KR, {A: {OLDER: make_bar(A, OLDER, "51"), OLD: None}})

    assert store.read_bars(KR, OLDER, NEW) == {
        A: (make_bar(A, OLDER, "51"), make_bar(A, NEW, "100")),
        B: (make_bar(B, OLD, "7"),),
    }
    assert store.read_untraded(KR, OLDER, NEW) == {A: (OLD,)}
    assert store.read_listed_shares(KR, OLDER, NEW) == {A: {NEW: 1000}}
    assert store.stored_days(KR, OLDER, NEW) == {OLDER, OLD, NEW}
    assert store.listed_ranges(KR) == {A: (OLDER, NEW), B: (OLD, OLD)}
    assert store.listed_ranges(KR, start=NEW) == {A: (NEW, NEW)}


def test_backfill_leaves_2020_files_alone(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    store.replace_day(KR, NEW, [make_bar(A, NEW, "100")], listed_shares={A: 1000})
    path = tmp_path / "marketdata" / "daily_raw" / "KR" / "2020.parquet"
    before = path.read_bytes()
    with pytest.raises(DailyBarError):
        store.update_backfill(KR, {A: {NEW: make_bar(A, NEW, "1")}})
    with pytest.raises(DailyBarError):
        store.update_backfill(KR, {A: {}})
    with pytest.raises(DailyBarError):
        store.update_backfill(KR, {A: {OLD: make_bar(A, OLDER, "1")}})
    store.update_backfill(KR, {A: {OLD: make_bar(A, OLD, "1")}})
    assert path.read_bytes() == before
    # 2019년 파일에 날 하나를 상장주식수와 함께 쓸 수도 있다(빈 값을 허락하는 열).
    store.replace_day(KR, OLDER, [make_bar(B, OLDER, "2")], listed_shares={B: 5})
    assert store.read_listed_shares(KR, OLDER, OLD) == {B: {OLDER: 5}}


def test_adjusted_first_days(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    assert store.first_days(KR) == {}
    store.replace(KR, {A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "1"))]})
    store.update(KR, {A: [AdjustedDay(day=OLD, bar=make_bar(A, OLD, "1"))]})
    store.replace(KR, {B: [AdjustedDay(day=NEW)]})
    assert store.first_days(KR) == {A: OLD, B: NEW}


def _waits_for_lock(folder: Path, write: Callable[[], None]) -> None:
    """다른 쪽이 폴더의 잠금을 잡은 동안 write가 기다리고, 풀린 뒤에 쓰는지 본다.

    @doc: knowledge/semantic/design/Data.md#1-원칙
    """
    done = threading.Event()

    def run() -> None:
        write()
        done.set()

    with write_lock(folder):
        worker = threading.Thread(target=run)
        worker.start()
        assert not done.wait(0.3)
    worker.join(5)
    assert done.is_set()


def test_index_update_waits_for_the_other_writer(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1-원칙"""
    store = IndexCloseStore(tmp_path)
    store.update(KR, "KOSPI", {NEW: Decimal("2200")})
    folder = tmp_path / "marketdata" / "index_daily" / "KR"
    _waits_for_lock(folder, lambda: store.update(KR, "KOSPI", {OLD: Decimal("2100")}))
    assert store.read(KR, "KOSPI", OLD, NEW) == {OLD: Decimal("2100"), NEW: Decimal("2200")}


def test_concurrent_index_writers_keep_both_values(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1-원칙"""
    days = [date(2019, 1, 1) + timedelta(days=offset) for offset in range(40)]

    def write(chosen: list[date]) -> None:
        store = IndexCloseStore(tmp_path)
        for day in chosen:
            store.update(KR, "KOSPI", {day: Decimal("1")})

    workers = [threading.Thread(target=write, args=(days[part::2],)) for part in (0, 1)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert list(IndexCloseStore(tmp_path).read(KR, "KOSPI", days[0], days[-1])) == days


def test_adjusted_and_raw_writes_wait_for_the_other_writer(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1-원칙"""
    adjusted = AdjustedDailyBarStore(tmp_path)
    adjusted.replace(KR, {A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "1"))]})
    _waits_for_lock(
        tmp_path / "marketdata" / "daily_adjusted" / "KR",
        lambda: adjusted.update(KR, {A: [AdjustedDay(day=OLD, bar=make_bar(A, OLD, "1"))]}),
    )
    assert adjusted.first_days(KR) == {A: OLD}
    raw = RawDailyBarStore(tmp_path)
    _waits_for_lock(
        tmp_path / "marketdata" / "daily_raw" / "KR",
        lambda: raw.update_backfill(KR, {A: {OLD: make_bar(A, OLD, "1")}}),
    )
    assert raw.stored_days(KR, OLD, OLD) == {OLD}


def test_lock_gives_up_after_the_timeout(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1-원칙"""
    with write_lock(tmp_path):
        with pytest.raises(StorageError, match="locked by another writer"):
            with write_lock(tmp_path, timeout=0.3):
                pass
    assert "could not lock" in caplog.text
    with write_lock(tmp_path, timeout=0.3):
        pass


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_lock_without_write_permission_says_why(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1-원칙"""
    lock = tmp_path / ".lock"
    lock.touch()
    lock.chmod(0o444)
    try:
        with pytest.raises(StorageError, match="must be writable by this user"):
            with write_lock(tmp_path):
                pass
    finally:
        lock.chmod(0o644)


def test_update_matching_skips_changed_overlaps(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(
        KR,
        {
            A: [AdjustedDay(day=NEW, bar=make_bar(A, NEW, "1"))],
            B: [AdjustedDay(day=NEW, bar=make_bar(B, NEW, "2"))],
        },
    )
    days = {
        A: [AdjustedDay(day=OLD, bar=make_bar(A, OLD, "1"))],
        B: [AdjustedDay(day=OLD, bar=make_bar(B, OLD, "2"))],
    }
    expected = {
        A: AdjustedDay(day=NEW, bar=make_bar(A, NEW, "1")),
        B: AdjustedDay(day=NEW, bar=make_bar(B, NEW, "9")),
    }
    assert store.update_matching(KR, days, expected) == {B}
    assert store.first_days(KR) == {A: OLD, B: NEW}


def test_delisted_list_write(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    listed = DelistedList(tmp_path)
    now = datetime(2026, 12, 25, 9, 30, tzinfo=KR.timezone)
    entries = [
        DelistedEntry(symbol="051170", delisted_on=date(2018, 6, 29), name="예시, 회사"),
        DelistedEntry(symbol="000660", delisted_on=date(2017, 1, 2)),
    ]
    notes = {"051170": {"market": "KOSPI", "reason": "감사의견 거절"}}
    full = DelistedCoverage(
        first_delisted_on=date(2016, 1, 5), last_delisted_on=date(2019, 12, 30), partial=False
    )
    assert listed.write(KR, entries, notes, coverage=full, now=now) is None
    read = listed.read(KR)
    assert read is not None
    assert [entry.symbol for entry in read.entries] == ["000660", "051170"]
    assert read.entries[1].name == "예시, 회사"
    assert read.coverage == full
    first = listed.path(KR).read_bytes()
    with pytest.raises(StorageError, match="already exists"):
        listed.write(KR, entries[:1], coverage=full, now=now)
    assert listed.path(KR).read_bytes() == first
    part = DelistedCoverage(
        first_delisted_on=date(2018, 6, 29),
        last_delisted_on=date(2018, 6, 29),
        partial=True,
        reasons=("no_delisting_in:2016",),
    )
    previous = listed.write(KR, entries[:1], coverage=part, replace=True, now=now)
    assert previous == listed.path(KR).with_name("delisted.20261225T093000.csv")
    assert previous.read_bytes() == first
    assert previous.with_suffix(".json").exists()
    read = listed.read(KR)
    assert read is not None and [entry.symbol for entry in read.entries] == ["051170"]
    assert read.coverage == part


def test_hand_written_or_edited_list_is_partial(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#165-폐지-종목-목록"""
    write_delisted(tmp_path, "symbol,delisted_on\n051170,2018-06-29\n000300,2016-02-01\n")
    read = DelistedList(tmp_path).read(KR)
    assert read is not None
    assert read.coverage == DelistedCoverage(
        first_delisted_on=date(2016, 2, 1),
        last_delisted_on=date(2018, 6, 29),
        partial=True,
        reasons=("no_coverage_record",),
    )
    full = DelistedCoverage(
        first_delisted_on=date(2016, 2, 1), last_delisted_on=date(2018, 6, 29), partial=False
    )
    DelistedList(tmp_path).write(
        KR, read.entries, coverage=full, replace=True, now=datetime(2026, 12, 25)
    )
    # 넣은 뒤에 손으로 고치면 해시가 달라 부분 목록으로 읽는다.
    path = DelistedList(tmp_path).path(KR)
    path.write_text(path.read_text(encoding="utf-8") + "005930,2019-01-02,,stock,,\n")
    read = DelistedList(tmp_path).read(KR)
    assert read is not None and read.coverage.reasons == ("list_changed_after_import",)


def test_status_without_coverage_keys_is_read(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#166-표시와-진행"""
    path = tmp_path / "marketdata" / "backfill" / "KR" / "status.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"version": 1, "first_day": "2016-01-04", "survivors_only": false, '
        '"delisted_count": 3, "delisted_sha256": "ab", "listed_shares_from": 2020}',
        encoding="utf-8",
    )
    status = read_backfill_status(tmp_path, KR)
    # 옛 파일의 지운 표시는 목록을 보지 않고 지운 것이라 참으로 읽는다.
    assert status is not None and status.survivors_only
    assert status.first_delisted_on is None and status.delisted_partial
    path.write_text(
        '{"version": 1, "first_day": "2016-01-04", "survivors_only": true, '
        '"delisted_count": 0, "delisted_sha256": null, "listed_shares_from": 2020}',
        encoding="utf-8",
    )
    status = read_backfill_status(tmp_path, KR)
    assert status is not None and status.survivors_only and not status.delisted_partial
    full = BackfillStatus(
        first_day=BACKFILL_FIRST_DAY,
        survivors_only=False,
        first_delisted_on=date(2016, 1, 5),
        last_delisted_on=date(2019, 12, 30),
    )
    BackfillStatusLog(tmp_path).write(KR, full)
    assert read_backfill_status(tmp_path, KR) == full
