"""일봉 저장소 테스트.

@doc: knowledge/semantic/design/Data.md#6-일봉-저장소
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    DailyBarError,
    RawDailyBarStore,
    StorageError,
    check_adjusted_days,
    daily_bars,
)

KR = Market.KR
KST = KR.timezone
SAMSUNG = Instrument(market=KR, symbol="005930", asset_class=AssetClass.STOCK)
HYNIX = Instrument(market=KR, symbol="000660", asset_class=AssetClass.STOCK)
KODEX = Instrument(market=KR, symbol="069500", asset_class=AssetClass.ETF)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
D24, D25, D26, D26B = date(2024, 12, 30), date(2025, 6, 2), date(2026, 1, 1), date(2026, 1, 2)
FIRST, LAST = date(2000, 1, 1), date(2030, 12, 31)


def bar(instrument: Instrument, day: date, close: str = "100") -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    price = Decimal(close)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), instrument.market.timezone),
        open=price,
        high=price + 1,
        low=price - 1,
        close=price,
        volume=Decimal(10),
    )


def adjusted(instrument: Instrument, *days: date, close: str = "100") -> list[AdjustedDay]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return [AdjustedDay(day=day, bar=bar(instrument, day, close)) for day in days]


def put(
    store: RawDailyBarStore,
    day: date,
    bars: Sequence[Bar],
    untraded: Sequence[Instrument] = (),
) -> None:
    """상장주식수를 모두 1000으로 두고 하루를 쓴다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    instruments = [*(item.instrument for item in bars), *untraded]
    store.replace_day(KR, day, bars, untraded, listed_shares=dict.fromkeys(instruments, 1000))


def year_file(root: Path, kind: str, year: int) -> Path:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    return root / "marketdata" / kind / "KR" / f"{year}.parquet"


def fail_on_write(monkeypatch: pytest.MonkeyPatch, year: int) -> None:
    """그 연도 파일을 쓸 때 프로세스가 멈춘 것처럼 만든다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    original = daily_bars.write_table

    def write(path: Path, table: pa.Table) -> None:
        if path.stem == str(year):
            raise KeyboardInterrupt
        original(path, table)

    monkeypatch.setattr(daily_bars, "write_table", write)


def test_raw_round_trip_of_many_instruments_over_years(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    for day in (D26, D24, D25):
        put(store, day, [bar(SAMSUNG, day, "70000.1234"), bar(KODEX, day)])
    bars = store.read_bars(KR, D24, D26)
    assert bars == {
        SAMSUNG: tuple(bar(SAMSUNG, day, "70000.1234") for day in (D24, D25, D26)),
        KODEX: tuple(bar(KODEX, day) for day in (D24, D25, D26)),
    }
    assert bars[SAMSUNG][0].start.tzinfo == KST
    assert store.read_bars(KR, D25, D25, ["069500", "999999"]) == {KODEX: (bar(KODEX, D25),)}
    assert store.read_bars(KR, D24, D26, []) == {}
    assert store.stored_days(KR, D25, LAST) == {D25, D26}


def test_raw_file_columns_and_market_year(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#61-열"""
    put(RawDailyBarStore(tmp_path), D26, [bar(SAMSUNG, D26)], [HYNIX])
    table = pq.read_table(year_file(tmp_path, "daily_raw", 2026))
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
        "listed_shares": pa.int64(),
    }
    assert table["symbol"].to_pylist() == ["000660", "005930"]
    assert table["close"].to_pylist() == [None, Decimal(100)]
    assert table["start"][0].as_py() == datetime(2025, 12, 31, 15, 0, tzinfo=UTC)


def test_raw_replace_day_changes_only_that_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    put(store, D26, [bar(SAMSUNG, D26), bar(KODEX, D26)])
    put(store, D26B, [bar(SAMSUNG, D26B)])
    put(store, D26, [bar(SAMSUNG, D26, "200")])
    assert store.read_bars(KR, FIRST, LAST) == {
        SAMSUNG: (bar(SAMSUNG, D26, "200"), bar(SAMSUNG, D26B))
    }


def test_untraded_is_distinguished_from_absent(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    put(store, D26, [bar(SAMSUNG, D26)], untraded=[HYNIX])
    assert store.read_bars(KR, FIRST, LAST) == {SAMSUNG: (bar(SAMSUNG, D26),)}
    assert store.read_untraded(KR, FIRST, LAST) == {HYNIX: (D26,)}
    assert store.read_untraded(KR, FIRST, LAST, ["005930"]) == {}


def test_listed_shares_show_a_split_across_untraded_days(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    kakao = Instrument(market=KR, symbol="035720", asset_class=AssetClass.STOCK)
    before, halted, after = date(2021, 4, 9), date(2021, 4, 14), date(2021, 4, 15)
    old, new = 88_761_861, 443_809_305
    store.replace_day(KR, after, [bar(kakao, after, "120500")], listed_shares={kakao: new})
    store.replace_day(KR, before, [bar(kakao, before, "558000")], listed_shares={kakao: old})
    store.replace_day(KR, halted, [], [kakao], listed_shares={kakao: old})
    shares = store.read_listed_shares(KR, FIRST, LAST)
    assert shares == {kakao: {before: old, halted: old, after: new}}
    assert list(shares[kakao]) == [before, halted, after]
    assert store.read_listed_shares(KR, after, after, ["035720"]) == {kakao: {after: new}}
    assert store.read_listed_shares(KR, FIRST, LAST, ["005930"]) == {}


@pytest.mark.parametrize(
    ("listed_shares", "error"),
    [
        ({SAMSUNG: 1000}, DailyBarError),
        ({SAMSUNG: 1000, HYNIX: 1000, KODEX: 1000}, DailyBarError),
        ({SAMSUNG: 1000, HYNIX: 0}, DailyBarError),
        ({SAMSUNG: 1000, HYNIX: 2**63}, DailyBarError),
        ({SAMSUNG: 1000, HYNIX: Decimal(1000)}, TypeError),
        ({SAMSUNG: 1000, HYNIX: True}, TypeError),
    ],
)
def test_wrong_listed_shares_are_rejected(
    tmp_path: Path, listed_shares: dict[Instrument, int], error: type[Exception]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#62-저장할-수-있는-값"""
    store = RawDailyBarStore(tmp_path)
    with pytest.raises(error):
        store.replace_day(KR, D26, [bar(SAMSUNG, D26)], [HYNIX], listed_shares=listed_shares)
    assert store.stored_days(KR, FIRST, LAST) == frozenset()


def test_raw_rejects_bad_days_and_keeps_the_stored_one(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#62-저장할-수-있는-값"""
    store = RawDailyBarStore(tmp_path)
    good = bar(SAMSUNG, D26)
    put(store, D26, [good])
    future = Instrument(
        market=KR, symbol="F", asset_class=AssetClass.FUTURE, underlying="K", expiry=LAST
    )
    bad: list[tuple[list[Bar], list[Instrument]]] = [
        ([], []),
        ([good, good], []),
        ([good], [SAMSUNG]),
        ([bar(SAMSUNG, D26B)], []),
        ([replace(good, interval=BarInterval.MINUTE_1)], []),
        ([bar(SAMSUNG, D26, "1.00001")], []),
        ([replace(good, volume=Decimal("0.5"))], []),
        ([], [APPLE]),
        ([], [future]),
    ]
    for bars, untraded in bad:
        with pytest.raises(DailyBarError):
            put(store, D26, bars, untraded)
    assert store.read_bars(KR, FIRST, LAST) == {SAMSUNG: (good,)}


def test_date_arguments_are_checked(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    with pytest.raises(ValueError):
        store.read_bars(KR, D26B, D26)
    with pytest.raises(TypeError):
        store.read_bars(KR, datetime(2026, 1, 1), D26)
    with pytest.raises(TypeError):
        put(store, datetime(2026, 1, 1), [bar(SAMSUNG, D26)])


def test_nothing_stored_reads_as_empty(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#6-일봉-저장소"""
    assert RawDailyBarStore(tmp_path).read_bars(KR, FIRST, LAST) == {}
    assert RawDailyBarStore(tmp_path).stored_days(KR, FIRST, LAST) == frozenset()
    assert AdjustedDailyBarStore(tmp_path).read_days(KR, FIRST, LAST) == {}
    assert AdjustedDailyBarStore(tmp_path).incomplete_symbols(KR) == frozenset()


def test_adjusted_round_trip_keeps_ex_code_and_split_rate(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    days = (
        AdjustedDay(day=D25, bar=bar(SAMSUNG, D25), ex_code="02"),
        AdjustedDay(day=D26, split_rate=Decimal("0.0200000001")),
        AdjustedDay(day=D26B, bar=bar(SAMSUNG, D26B)),
    )
    store.replace(KR, {SAMSUNG: days})
    assert store.read_days(KR, FIRST, LAST) == {SAMSUNG: days}
    assert store.read_bars(KR, FIRST, LAST) == {SAMSUNG: (days[0].bar, days[2].bar)}


def test_replace_leaves_no_old_value_in_any_year(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D24, D25, D26), KODEX: adjusted(KODEX, D24, D26)})
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D25, close="2")})
    for year, symbols in ((2024, ["069500"]), (2025, ["005930"]), (2026, ["069500"])):
        table = pq.read_table(year_file(tmp_path, "daily_adjusted", year))
        assert table["symbol"].to_pylist() == symbols
    assert store.read_days(KR, FIRST, LAST) == {
        KODEX: tuple(adjusted(KODEX, D24, D26)),
        SAMSUNG: tuple(adjusted(SAMSUNG, D25, close="2")),
    }


def test_update_changes_only_the_given_days(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D25, D26), KODEX: adjusted(KODEX, D26)})
    store.update(KR, {SAMSUNG: adjusted(SAMSUNG, D26, D26B, close="2")})
    assert store.read_days(KR, FIRST, LAST) == {
        SAMSUNG: (*adjusted(SAMSUNG, D25), *adjusted(SAMSUNG, D26, D26B, close="2")),
        KODEX: tuple(adjusted(KODEX, D26)),
    }


def test_adjusted_rejects_bad_values_before_writing(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#62-저장할-수-있는-값"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D26)})
    bad: list[dict[Instrument, list[AdjustedDay]]] = [
        {SAMSUNG: []},
        {SAMSUNG: adjusted(SAMSUNG, D26B, D26)},
        {SAMSUNG: adjusted(SAMSUNG, D26, D26)},
        {SAMSUNG: adjusted(KODEX, D26)},
        {SAMSUNG: [AdjustedDay(day=D26B, bar=bar(SAMSUNG, D26))]},
        {SAMSUNG: [AdjustedDay(day=D26, split_rate=Decimal("1E-11"))]},
        {APPLE: adjusted(APPLE, D26)},
        {KODEX: adjusted(KODEX, D26), SAMSUNG: []},
    ]
    for days in bad:
        for write in (store.replace, store.update):
            with pytest.raises(DailyBarError):
                write(KR, days)
    assert store.incomplete_symbols(KR) == frozenset()
    assert store.read_days(KR, FIRST, LAST) == {SAMSUNG: tuple(adjusted(SAMSUNG, D26))}


def test_adjusted_day_checks_its_fields() -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    for fields in ({"split_rate": Decimal(0)}, {"ex_code": ""}):
        with pytest.raises(ValueError):
            AdjustedDay(day=D26, **fields)
    for fields in ({"split_rate": 0.5}, {"ex_code": 1}, {"bar": "x"}):
        with pytest.raises(TypeError):
            AdjustedDay(day=D26, **fields)


def test_interrupted_replace_is_detected_and_repaired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#65-바꿔-쓰다가-멈췄을-때"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D24, D25, D26), KODEX: adjusted(KODEX, D24, D26)})
    new = {SAMSUNG: adjusted(SAMSUNG, D24, D25, D26, close="2")}
    with monkeypatch.context() as patch:
        fail_on_write(patch, 2025)
        with pytest.raises(KeyboardInterrupt):
            store.replace(KR, new)

    # 다시 켠 뒤에도 섞인 종목만 막히고, 하루를 더하거나 다른 종목을 바꿔도 풀리지 않는다.
    store = AdjustedDailyBarStore(tmp_path)
    store.update(KR, {SAMSUNG: adjusted(SAMSUNG, D26B, close="2")})
    store.replace(KR, {HYNIX: adjusted(HYNIX, D26)})
    assert store.incomplete_symbols(KR) == {"005930"}
    for symbols in (None, ["005930", "069500"]):
        with pytest.raises(StorageError, match="005930"):
            store.read_bars(KR, FIRST, LAST, symbols)
    assert set(store.read_bars(KR, FIRST, LAST, ["069500"])) == {KODEX}

    store.replace(KR, new)
    assert store.incomplete_symbols(KR) == frozenset()
    assert store.read_days(KR, FIRST, LAST, ["005930"]) == {SAMSUNG: tuple(new[SAMSUNG])}


def test_replace_during_a_read_is_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """@doc: knowledge/semantic/design/Data.md#65-바꿔-쓰다가-멈췄을-때"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D25, D26)})
    original = daily_bars.read_table

    def read(path: Path, *args: object, **options: object) -> pa.Table:
        table = original(path, *args, **options)
        if path.stem == "2025":
            monkeypatch.setattr(daily_bars, "read_table", original)
            store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D25, D26, close="2")})
        return table

    monkeypatch.setattr(daily_bars, "read_table", read)
    with pytest.raises(StorageError, match="read again"):
        store.read_bars(KR, FIRST, LAST)
    assert store.read_days(KR, D26, D26) == {SAMSUNG: tuple(adjusted(SAMSUNG, D26, close="2"))}


def test_interrupted_update_is_finished_by_repeating_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#65-바꿔-쓰다가-멈췄을-때"""
    store = AdjustedDailyBarStore(tmp_path)
    days = {SAMSUNG: adjusted(SAMSUNG, D25, D26)}
    with monkeypatch.context() as patch:
        fail_on_write(patch, 2026)
        with pytest.raises(KeyboardInterrupt):
            store.update(KR, days)
    assert store.read_days(KR, FIRST, LAST) == {SAMSUNG: tuple(adjusted(SAMSUNG, D25))}
    store.update(KR, days)
    assert store.read_days(KR, FIRST, LAST) == {SAMSUNG: tuple(days[SAMSUNG])}


def test_unreadable_files_are_errors(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    path = year_file(tmp_path, "daily_raw", 2026)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"broken")
    raw = RawDailyBarStore(tmp_path)
    with pytest.raises(StorageError, match="2026.parquet"):
        raw.read_bars(KR, FIRST, LAST)
    with pytest.raises(StorageError):
        put(raw, D26, [bar(SAMSUNG, D26)])
    assert path.read_bytes() == b"broken"

    store = AdjustedDailyBarStore(tmp_path)
    store.replace(KR, {SAMSUNG: adjusted(SAMSUNG, D26)})
    (tmp_path / "marketdata/daily_adjusted/KR/state.json").write_text("{")
    with pytest.raises(StorageError, match="state.json"):
        store.read_bars(KR, FIRST, LAST)


def test_partly_empty_row_is_an_error(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#61-열"""
    store = RawDailyBarStore(tmp_path)
    put(store, D26, [bar(SAMSUNG, D26)])
    path = year_file(tmp_path, "daily_raw", 2026)
    table = pq.read_table(path)
    for name in ("open", "volume"):
        field = table.schema.field(name)
        index = table.schema.get_field_index(name)
        pq.write_table(table.set_column(index, field, pa.array([None], field.type)), path)
        with pytest.raises(StorageError, match="invalid row"):
            store.read_bars(KR, FIRST, LAST)


def test_listed_ranges_cover_untraded_days_over_years(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#63-원주가"""
    store = RawDailyBarStore(tmp_path)
    assert store.listed_ranges(KR) == {}
    put(store, D24, [bar(SAMSUNG, D24)], [KODEX])
    put(store, D25, [bar(SAMSUNG, D25)])
    put(store, D26, [bar(HYNIX, D26)], [SAMSUNG])
    assert store.listed_ranges(KR) == {
        SAMSUNG: (D24, D26),
        KODEX: (D24, D24),
        HYNIX: (D26, D26),
    }


def test_last_days_tell_the_last_traded_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    store = AdjustedDailyBarStore(tmp_path)
    store.replace(
        KR,
        {
            SAMSUNG: [*adjusted(SAMSUNG, D24, D25), AdjustedDay(day=D26)],
            HYNIX: [AdjustedDay(day=D25)],
        },
    )
    assert store.last_days(KR) == {SAMSUNG: (D26, D25), HYNIX: (D25, None)}


def test_check_adjusted_days_finds_values_that_do_not_fit() -> None:
    """@doc: knowledge/semantic/design/Data.md#64-수정주가"""
    check_adjusted_days(SAMSUNG, adjusted(SAMSUNG, D24, D25))
    wrong = (
        adjusted(SAMSUNG, D25, D24),
        adjusted(HYNIX, D24),
        adjusted(SAMSUNG, D24, close="100.00001"),
        [AdjustedDay(day=D24, split_rate=Decimal("1E-11"))],
    )
    for days in wrong:
        with pytest.raises(DailyBarError):
            check_adjusted_days(SAMSUNG, days)


def test_provisional_day_is_marked_read_as_usual_and_cleared_by_final(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    store = RawDailyBarStore(tmp_path)
    put(store, D26, [bar(SAMSUNG, D26)])
    shares = {SAMSUNG: 1000, HYNIX: 2000}
    store.replace_day(
        KR, D26B, [bar(SAMSUNG, D26B, "110")], [HYNIX], listed_shares=shares,
        provisional_source="kis",
    )
    assert store.provisional_days(KR, FIRST, LAST) == {D26B: "kis"}
    assert store.provisional_days(KR, D26, D26) == {}
    assert store.stored_days(KR, FIRST, LAST) == {D26, D26B}
    assert store.read_bars(KR, D26B, D26B) == {SAMSUNG: (bar(SAMSUNG, D26B, "110"),)}
    assert store.read_untraded(KR, D26B, D26B) == {HYNIX: (D26B,)}
    assert store.listed_ranges(KR)[HYNIX] == (D26B, D26B)

    # 임시 날은 다시 임시로 덮을 수 있다.
    store.replace_day(
        KR, D26B, [bar(SAMSUNG, D26B, "120")], [HYNIX], listed_shares=shares,
        provisional_source="kis",
    )
    assert store.read_bars(KR, D26B, D26B)[SAMSUNG][0].close == Decimal("120")

    put(store, D26B, [bar(SAMSUNG, D26B, "111")])
    assert store.provisional_days(KR, FIRST, LAST) == {}
    assert store.read_bars(KR, D26B, D26B) == {SAMSUNG: (bar(SAMSUNG, D26B, "111"),)}


def test_final_day_is_not_replaced_provisionally(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    store = RawDailyBarStore(tmp_path)
    put(store, D26, [bar(SAMSUNG, D26)])
    with pytest.raises(DailyBarError):
        store.replace_day(
            KR, D26, [bar(SAMSUNG, D26, "90")], listed_shares={SAMSUNG: 1000},
            provisional_source="kis",
        )
    assert store.read_bars(KR, D26, D26) == {SAMSUNG: (bar(SAMSUNG, D26),)}
    assert store.provisional_days(KR, FIRST, LAST) == {}
    for source in ("KIS", "", "../x", 3):
        with pytest.raises(ValueError):
            store.replace_day(
                KR, D26B, [bar(SAMSUNG, D26B)], listed_shares={SAMSUNG: 1000},
                provisional_source=source,
            )
    assert store.stored_days(KR, FIRST, LAST) == {D26}


def test_interrupted_final_write_keeps_the_day_provisional(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    store = RawDailyBarStore(tmp_path)
    store.replace_day(
        KR, D26, [bar(SAMSUNG, D26)], listed_shares={SAMSUNG: 1000}, provisional_source="kis"
    )
    fail_on_write(monkeypatch, 2026)
    with pytest.raises(KeyboardInterrupt):
        put(store, D26, [bar(SAMSUNG, D26, "101")])
    assert store.provisional_days(KR, FIRST, LAST) == {D26: "kis"}
    monkeypatch.undo()
    put(store, D26, [bar(SAMSUNG, D26, "101")])
    assert store.provisional_days(KR, FIRST, LAST) == {}


def test_broken_provisional_file_is_an_error(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    store = RawDailyBarStore(tmp_path)
    path = tmp_path / "marketdata" / "daily_raw" / "KR" / "provisional.json"
    path.parent.mkdir(parents=True)
    for text in ("{", '{"version": 1, "days": {"2026-01-01": "KIS"}}', '{"version": 2}'):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(StorageError):
            store.provisional_days(KR, FIRST, LAST)
        with pytest.raises(StorageError):
            put(store, D26, [bar(SAMSUNG, D26)])
    with pytest.raises(ValueError):
        store.provisional_days(KR, LAST, FIRST)
