"""일봉 읽기를 빠르게 한 길이 옛 길과 비트까지 같은지 보는 무작위 시험.

옛 길(행마다 dict로 바꾸고 Bar를 검사하며 만들던 읽기)을 이 시험 안에 그대로 두고 견준다.

@doc: knowledge/semantic/design/Data.md#184-같은-값인지-보는-시험
"""

import random
import threading
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    RawDailyBarStore,
    StorageError,
    daily_bars,
)

KR = Market.KR
FIRST, LAST = date(2018, 12, 20), date(2021, 1, 10)


def _old_rows(
    folder: Path, schema: object, start: date, end: date, symbols: object
) -> Iterator[tuple[Instrument, date, Bar | None, dict[str, object]]]:
    """빠르게 하기 전의 읽기 그대로."""
    instruments: dict[tuple[str, str], Instrument] = {}
    for path, table in daily_bars._read_years(folder, schema, KR, start, end, symbols):  # type: ignore[arg-type]
        for row in table.to_pylist():
            try:
                key = (row["symbol"], row["asset_class"])
                if key not in instruments:
                    instruments[key] = Instrument(
                        market=KR, symbol=key[0], asset_class=AssetClass(key[1])
                    )
                begin = row["start"].astimezone(KR.timezone)
                if all(row[name] is None for name in ("open", "high", "low", "close", "volume")):
                    bar = None
                else:
                    if row["volume"] is None:
                        raise ValueError("volume is missing")
                    bar = Bar(
                        instrument=instruments[key],
                        interval=BarInterval.DAY,
                        start=begin,
                        volume=Decimal(row["volume"]),
                        **{name: row[name] for name in ("open", "high", "low", "close")},
                    )
            except (TypeError, ValueError) as error:
                raise StorageError(f"{path} has an invalid row: {error}") from error
            yield instruments[key], begin.date(), bar, row


def _group(items: Iterator[tuple[Instrument, object]]) -> dict[Instrument, tuple[object, ...]]:
    groups: dict[Instrument, list[object]] = {}
    for instrument, item in items:
        groups.setdefault(instrument, []).append(item)
    return {instrument: tuple(group) for instrument, group in groups.items()}


def _old_reads(root: Path, start: date, end: date, symbols: object) -> dict[str, object]:
    raw = root / "marketdata" / "daily_raw" / "KR"
    adjusted = root / "marketdata" / "daily_adjusted" / "KR"
    raw_rows = list(_old_rows(raw, daily_bars._raw_schema, start, end, symbols))
    adjusted_rows = list(_old_rows(adjusted, daily_bars._adjusted_schema, start, end, symbols))
    return {
        "raw_bars": _group((i, b) for i, _, b, _ in raw_rows if b is not None),
        "untraded": _group((i, d) for i, d, b, _ in raw_rows if b is None),
        "shares": {
            i: dict(items)  # type: ignore[arg-type]
            for i, items in _group(
                (i, (d, r["listed_shares"]))
                for i, d, _, r in raw_rows
                if r["listed_shares"] is not None
            ).items()
        },
        "adjusted_bars": _group((i, b) for i, _, b, _ in adjusted_rows if b is not None),
        "days": _group(
            (i, AdjustedDay(day=d, bar=b, ex_code=r["ex_code"], split_rate=r["split_rate"]))
            for i, d, b, r in adjusted_rows
        ),
    }


def _new_reads(root: Path, start: date, end: date, symbols: object) -> dict[str, object]:
    raw, adjusted = RawDailyBarStore(root), AdjustedDailyBarStore(root)
    return {
        "raw_bars": raw.read_bars(KR, start, end, symbols),  # type: ignore[arg-type]
        "untraded": raw.read_untraded(KR, start, end, symbols),  # type: ignore[arg-type]
        "shares": raw.read_listed_shares(KR, start, end, symbols),  # type: ignore[arg-type]
        "adjusted_bars": adjusted.read_bars(KR, start, end, symbols),  # type: ignore[arg-type]
        "days": adjusted.read_days(KR, start, end, symbols),  # type: ignore[arg-type]
    }


def _bar(rng: random.Random, instrument: Instrument, day: date) -> Bar:
    close = Decimal(rng.randint(1, 200_000)) + Decimal(rng.randint(0, 9999)).scaleb(-4)
    low = max(close - Decimal(rng.randint(0, 500)), Decimal(0))
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, datetime.min.time(), KR.timezone),
        open=min(max(close + Decimal(rng.randint(-300, 300)), low), close + 600),
        high=close + 600,
        low=low,
        close=close,
        volume=Decimal(rng.randint(0, 10**12)),
    )


def _weekdays(first: date, last: date) -> list[date]:
    days, day = [], first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _make(root: Path, seed: int) -> list[Instrument]:
    """정지(빈 봉), 상장과 폐지, 2020년 앞의 빈 상장주식수, 락 구분과 분할 비율, 다시 받은 판."""
    rng = random.Random(seed)
    instruments = [
        Instrument(
            market=KR,
            symbol=f"{index:06d}",
            asset_class=AssetClass.ETF if index % 5 == 0 else AssetClass.STOCK,
        )
        for index in range(rng.randint(3, 9))
    ]
    days = _weekdays(FIRST, LAST)
    spans = {item: sorted(rng.sample(range(len(days)), 2)) for item in instruments}
    raw = RawDailyBarStore(root)
    early: dict[Instrument, dict[date, Bar | None]] = {}
    for position, day in enumerate(days):
        alive = [item for item in instruments if spans[item][0] <= position <= spans[item][1]]
        if not alive:
            continue
        halted = [item for item in alive if rng.random() < 0.15]
        traded = [_bar(rng, item, day) for item in alive if item not in halted]
        if day.year < daily_bars.LISTED_SHARES_FROM_YEAR:
            for item in alive:
                early.setdefault(item, {})[day] = (
                    None if item in halted else next(b for b in traded if b.instrument == item)
                )
            continue
        raw.replace_day(
            KR, day, traded, halted, listed_shares={item: rng.randint(1, 10**9) for item in alive}
        )
    if early:
        raw.update_backfill(KR, early)
    adjusted = AdjustedDailyBarStore(root)
    for version in range(2):
        chosen = instruments if version == 0 else rng.sample(instruments, len(instruments) // 2)
        values: dict[Instrument, list[AdjustedDay]] = {}
        for item in chosen:
            first, last = spans[item]
            values[item] = [
                AdjustedDay(
                    day=day,
                    bar=None if rng.random() < 0.1 else _bar(rng, item, day),
                    ex_code=rng.choice([None, None, "00", "02"]),
                    split_rate=rng.choice([None, Decimal("0.5"), Decimal("2.0000000001")]),
                )
                for day in days[first : last + 1]
            ]
        adjusted.replace(KR, values)
    return instruments


@pytest.mark.parametrize("seed", range(12))
def test_new_reads_are_the_old_reads_bit_for_bit(tmp_path: Path, seed: int) -> None:
    """@doc: knowledge/semantic/design/Data.md#184-같은-값인지-보는-시험"""
    instruments = _make(tmp_path, seed)
    rng = random.Random(seed + 1000)
    symbols_choices = [None, [], [item.symbol for item in rng.sample(instruments, 2)], ["999999"]]
    for symbols in symbols_choices:
        for start, end in [
            (FIRST, LAST),
            (date(2020, 1, 1), date(2020, 1, 1)),  # 빈 날
            (date(2019, 12, 30), date(2020, 1, 3)),  # 해의 경계
            (date(2010, 1, 1), date(2011, 1, 1)),  # 자료가 없는 기간
        ]:
            old = _old_reads(tmp_path, start, end, symbols)
            new = _new_reads(tmp_path, start, end, symbols)
            assert repr(new) == repr(old)
            assert new == old
            for store, key in (
                (RawDailyBarStore(tmp_path), "raw_bars"),
                (AdjustedDailyBarStore(tmp_path), "adjusted_bars"),
            ):
                columns = store.read_bar_columns(KR, start, end, symbols)  # type: ignore[arg-type]
                assert repr(columns.bars()) == repr(old[key])
                assert len(columns.day) == sum(len(v) for v in old[key].values())  # type: ignore[attr-defined]


@pytest.mark.parametrize("seed", range(4))
def test_reading_up_to_a_day_sees_nothing_after_it(tmp_path: Path, seed: int) -> None:
    """@doc: knowledge/semantic/design/Data.md#184-같은-값인지-보는-시험"""
    _make(tmp_path, seed)
    store = RawDailyBarStore(tmp_path)
    whole = store.read_bars(KR, FIRST, LAST)
    cut = date(2020, 3, 2) + timedelta(days=seed * 40)
    upto = store.read_bars(KR, FIRST, cut)
    expected = {
        item: tuple(b for b in bars if b.start.date() <= cut) for item, bars in whole.items()
    }
    assert upto == {item: bars for item, bars in expected.items() if bars}
    columns = store.read_bar_columns(KR, FIRST, cut)
    assert (columns.day <= np.datetime64(cut)).all()


def test_columns_hold_exact_integers(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#183-열로-읽기"""
    _make(tmp_path, 3)
    columns = RawDailyBarStore(tmp_path).read_bar_columns(KR, FIRST, LAST)
    bars = RawDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST)
    flat = [bar for items in bars.values() for bar in items]
    assert columns.close.dtype == np.int64
    assert [Decimal(int(v)).scaleb(-4) for v in columns.close] == [b.close for b in flat]
    assert columns.volume.tolist() == [int(b.volume) for b in flat]
    assert [columns.instruments[i] for i in columns.instrument] == [b.instrument for b in flat]
    assert daily_bars.PRICE_SCALE == 10_000


def _rewrite(root: Path, year: int, change: object) -> None:
    path = root / "marketdata" / "daily_raw" / "KR" / f"{year}.parquet"
    table = pq.read_table(path, partitioning=None)
    pq.write_table(change(table), path)  # type: ignore[operator]


@pytest.mark.parametrize(
    "broken",
    ["low_above_close", "negative", "partly_empty", "not_midnight", "bad_class"],
)
def test_invalid_rows_fail_the_same_way(tmp_path: Path, broken: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#184-같은-값인지-보는-시험"""
    _make(tmp_path, 5)

    def change(table: pa.Table) -> pa.Table:
        rows = table.to_pylist()
        target = next(i for i, row in enumerate(rows) if row["volume"] is not None)
        row = rows[target]
        if broken == "low_above_close":
            row["low"] = row["high"] + 1
        elif broken == "negative":
            row["volume"] = -1
        elif broken == "partly_empty":
            row["close"] = None
        elif broken == "not_midnight":
            row["start"] = row["start"] + timedelta(hours=1)
        else:
            row["asset_class"] = "bond"
        return pa.Table.from_pylist(rows, schema=table.schema)

    _rewrite(tmp_path, 2020, change)
    with pytest.raises(StorageError):
        list(_old_reads(tmp_path, FIRST, LAST, None).values())
    store = RawDailyBarStore(tmp_path)
    with pytest.raises(StorageError):
        store.read_bars(KR, FIRST, LAST)
    with pytest.raises(StorageError):
        store.read_bar_columns(KR, FIRST, LAST)


def test_reading_while_writing_sees_one_whole_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#184-같은-값인지-보는-시험"""
    instruments = _make(tmp_path, 7)
    store = AdjustedDailyBarStore(tmp_path)
    rng = random.Random(7)
    days = _weekdays(date(2020, 1, 1), date(2020, 3, 31))
    versions = [
        {item: [AdjustedDay(day=day, bar=_bar(rng, item, day)) for day in days]}
        for item in instruments[:1]
        for _ in range(2)
    ]
    expected = []
    for values in versions:
        store.replace(KR, values)
        expected.append(repr(store.read_bars(KR, days[0], days[-1], [instruments[0].symbol])))
    stop = threading.Event()

    def write() -> None:
        while not stop.is_set():
            for values in versions:
                store.replace(KR, values)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        for _ in range(40):
            try:
                found = repr(store.read_bars(KR, days[0], days[-1], [instruments[0].symbol]))
            except StorageError:
                continue  # 읽는 사이에 바꿔 썼다고 알린 것. 다시 읽는다(6.5).
            assert found in expected
    finally:
        stop.set()
        writer.join()


def test_partial_year_reads_see_a_replaced_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#182-빠르게-한-것"""
    instruments = _make(tmp_path, 9)
    store = AdjustedDailyBarStore(tmp_path)
    rng = random.Random(9)
    day = date(2020, 6, 1)
    first = store.read_bars(KR, day, day)
    store.update(KR, {instruments[0]: [AdjustedDay(day=day, bar=_bar(rng, instruments[0], day))]})
    second = store.read_bars(KR, day, day)
    assert second != first
    assert second == {
        item: bars
        for item, bars in _old_reads(tmp_path, day, day, None)["adjusted_bars"].items()  # type: ignore[attr-defined]
    }
    daily_bars.clear_read_cache()
    assert store.read_bars(KR, day, day) == second


def test_column_order_follows_the_first_traded_row(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#183-열로-읽기"""
    rng = random.Random(11)
    early, late, halted = (
        Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)
        for symbol in ("000001", "000002", "000003")
    )
    raw = RawDailyBarStore(tmp_path)
    days = _weekdays(date(2020, 12, 28), date(2021, 1, 8))
    for day in days:
        # 000001은 앞 해에 정지만 있고 뒤 해에 거래한다. 000003은 내내 정지다.
        stopped = [halted] if day.year == 2021 else [early, halted]
        traded = [_bar(rng, item, day) for item in (early, late) if item not in stopped]
        shares = {item: 1_000 for item in (early, late, halted)}
        raw.replace_day(KR, day, traded, stopped, listed_shares=shares)
    adjusted = AdjustedDailyBarStore(tmp_path)
    adjusted.replace(
        KR,
        {
            item: [
                AdjustedDay(
                    day=day,
                    bar=None
                    if item is halted or (item is early and day.year == 2020)
                    else _bar(rng, item, day),
                )
                for day in days
            ]
            for item in (early, late, halted)
        },
    )
    for store in (raw, adjusted):
        bars = store.read_bars(KR, days[0], days[-1])
        columns = store.read_bar_columns(KR, days[0], days[-1])
        assert list(bars) == [late, early]
        assert columns.instruments == (late, early)
        assert repr(columns.bars()) == repr(bars)
