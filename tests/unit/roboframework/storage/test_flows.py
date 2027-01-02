"""시세 밖의 자료 넷의 저장소 시험: 판, 받은 시각, 그때 알던 값, 없음과 0, 파일 나눔, 받은 기간.

@doc: knowledge/semantic/design/Data.md#19-시세-밖의-자료-넷
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage.files import StorageError
from roboframework.storage.flows import (
    FLOW_FIRST_DAY,
    INVESTOR_GROUPS,
    FlowCoverage,
    FlowDataset,
    FlowFetch,
    FlowProgressLog,
    FlowRow,
    FlowStore,
    flow_schema,
    flow_value_names,
    merge_ranges,
)

KR = Market.KR
SHORT = FlowDataset.SHORT_SALE
T1 = datetime(2026, 1, 5, 12, tzinfo=UTC)
T2 = T1 + timedelta(days=1)
T3 = T1 + timedelta(days=2)


def _short(symbol: str, day: date, quantity: int | None, value: int | None = 1) -> FlowRow:
    return FlowRow(
        dataset=SHORT,
        symbol=symbol,
        day=day,
        known_on=day,
        values={"quantity": quantity, "value_krw": value},
    )


def _fetch(symbol: str, rows: list[FlowRow], moment: datetime) -> FlowFetch:
    return FlowFetch(
        dataset=SHORT,
        symbol=symbol,
        start=date(2024, 1, 1),
        end=date(2026, 12, 31),
        rows=tuple(rows),
        received_at=moment,
    )


def _values(table: object, name: str) -> list[object]:
    return table.column(name).to_pylist()  # type: ignore[attr-defined]


def test_columns_of_each_dataset() -> None:
    """@doc: knowledge/semantic/design/Data.md#192-열"""
    assert len(flow_value_names(FlowDataset.INVESTOR)) == 14 * 6
    assert flow_value_names(FlowDataset.INVESTOR)[:3] == (
        "foreign_buy_qty",
        "foreign_sell_qty",
        "foreign_net_qty",
    )
    assert len(INVESTOR_GROUPS) == 14
    assert flow_value_names(SHORT) == ("quantity", "value_krw")
    assert len(flow_value_names(FlowDataset.CREDIT)) == 14
    assert "lending_balance_rate_percent" in flow_value_names(FlowDataset.CREDIT)
    assert flow_value_names(FlowDataset.LOAN) == (
        "new_qty",
        "repaid_qty",
        "balance_qty",
        "balance_value_mil",
    )
    for dataset in FlowDataset:
        names = flow_schema(dataset).names
        assert names[:3] == ["symbol", "day", "known_on"]
        assert names[-2:] == ["received_at", "confirmed_at"]
    assert FLOW_FIRST_DAY == date(2016, 1, 4)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"symbol": "5930"}, ValueError),
        ({"known_on": date(2025, 12, 31)}, ValueError),
        ({"values": {"quantity": 1}}, ValueError),
        ({"values": {"quantity": True, "value_krw": 1}}, TypeError),
        ({"values": {"quantity": 1.5, "value_krw": 1}}, TypeError),
        ({"values": {"quantity": 2**63, "value_krw": 1}}, ValueError),
        ({"day": datetime(2026, 1, 2, tzinfo=UTC)}, TypeError),
    ],
)
def test_rows_are_checked(change: dict[str, object], error: type[Exception]) -> None:
    """@doc: knowledge/semantic/design/Data.md#192-열"""
    fields: dict[str, object] = {
        "dataset": SHORT,
        "symbol": "005930",
        "day": date(2026, 1, 2),
        "known_on": date(2026, 1, 2),
        "values": {"quantity": 1, "value_krw": 2},
    }
    with pytest.raises(error):
        FlowRow(**(fields | change))  # type: ignore[arg-type]


def test_credit_rate_must_fit_eight_places() -> None:
    """@doc: knowledge/semantic/design/Data.md#192-열"""
    values: dict[str, int | Decimal | None] = dict.fromkeys(
        flow_value_names(FlowDataset.CREDIT), None
    )
    day = date(2026, 1, 2)
    values["loan_balance_rate_percent"] = Decimal("0.123456789")
    with pytest.raises(ValueError, match="8 decimal"):
        FlowRow(dataset=FlowDataset.CREDIT, symbol="005930", day=day, known_on=day, values=values)


def test_fetch_rejects_rows_outside_or_twice() -> None:
    """@doc: knowledge/semantic/design/Data.md#194-저장소"""
    day = date(2026, 1, 2)
    with pytest.raises(ValueError, match="outside"):
        FlowFetch(
            dataset=SHORT,
            symbol="005930",
            start=date(2026, 1, 3),
            end=date(2026, 1, 9),
            rows=(_short("005930", day, 1),),
            received_at=T1,
        )
    with pytest.raises(ValueError, match="twice"):
        _fetch("005930", [_short("005930", day, 1), _short("005930", day, 2)], T1)
    with pytest.raises(ValueError, match="came for"):
        _fetch("000660", [_short("005930", day, 1)], T1)


def test_same_value_moves_only_the_last_receipt(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    store = FlowStore(tmp_path)
    day = date(2026, 1, 2)
    first = store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T1)])
    again = store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T2)])
    assert (first.added, first.confirmed) == (1, 0)
    assert (again.added, again.confirmed) == (0, 1)
    history = store.history(KR, SHORT, "005930")
    assert history.num_rows == 1
    assert _values(history, "received_at") == [T1]
    assert _values(history, "confirmed_at") == [T2]


def test_changed_value_keeps_the_earlier_one(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    store = FlowStore(tmp_path)
    day = date(2026, 1, 2)
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T1)])
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 9)], T3)])
    history = store.history(KR, SHORT, "005930")
    assert _values(history, "quantity") == [5, 9]
    assert _values(history, "received_at") == [T1, T3]
    assert _values(store.read_table(KR, SHORT), "quantity") == [9]
    # 지난 어느 때로 읽어도 그때 알던 값이 나온다.
    assert _values(store.read_table(KR, SHORT, as_of=T2), "quantity") == [5]
    assert store.read_table(KR, SHORT, as_of=T1 - timedelta(seconds=1)).num_rows == 0
    # 값이 되돌아가도 새 판이다.
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T3 + timedelta(1))])
    assert _values(store.history(KR, SHORT, "005930"), "quantity") == [5, 9, 5]


def test_fetches_in_one_call_fold_by_receipt_time(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    store = FlowStore(tmp_path)
    day = date(2026, 1, 2)
    result = store.record(
        KR,
        SHORT,
        [
            _fetch("005930", [_short("005930", day, 9)], T3),
            _fetch("005930", [_short("005930", day, 5)], T1),
            _fetch("005930", [_short("005930", day, 5)], T2),
        ],
    )
    assert (result.added, result.confirmed) == (2, 1)
    history = store.history(KR, SHORT, "005930")
    assert _values(history, "quantity") == [5, 9]
    assert _values(history, "confirmed_at") == [T2, T3]


def test_older_news_is_not_written(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    store = FlowStore(tmp_path)
    day = date(2026, 1, 2)
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 9)], T2)])
    result = store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T1)])
    assert (result.added, result.stale) == (0, 1)
    assert _values(store.history(KR, SHORT, "005930"), "quantity") == [9]


def test_a_clock_gone_back_writes_nothing(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#193-판과-받은-시각"""
    store = FlowStore(tmp_path)
    day = date(2026, 1, 2)
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T1)])
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", day, 5)], T3)])
    with pytest.raises(ValueError, match="clock"):
        store.record(
            KR,
            SHORT,
            [
                _fetch("000660", [_short("000660", day, 1)], T2),
                _fetch("005930", [_short("005930", day, 7)], T2),
            ],
        )
    assert store.history(KR, SHORT, "000660").num_rows == 0
    assert _values(store.history(KR, SHORT, "005930"), "quantity") == [5]


def test_empty_and_zero_stay_apart(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#195-없음과-0"""
    store = FlowStore(tmp_path)
    rows = [
        _short("005930", date(2026, 1, 2), 0, 0),
        _short("005930", date(2026, 1, 5), None, None),
    ]
    store.record(KR, SHORT, [_fetch("005930", rows, T1)])
    table = store.read_table(KR, SHORT)
    assert _values(table, "quantity") == [0, None]
    assert _values(table, "value_krw") == [0, None]
    # 0이 빈값으로 바뀌는 것도 값이 바뀐 것이다.
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", date(2026, 1, 2), None)], T2)])
    assert _values(store.history(KR, SHORT, "005930"), "quantity") == [0, None, None]


def test_files_split_by_year_and_prefix_and_only_touched_ones_change(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#191-폴더와-파일"""
    store = FlowStore(tmp_path)
    old_day, new_day = date(2024, 6, 3), date(2026, 1, 2)
    store.record(
        KR,
        SHORT,
        [
            _fetch("005930", [_short("005930", old_day, 1), _short("005930", new_day, 2)], T1),
            _fetch("000660", [_short("000660", new_day, 3)], T1),
            _fetch("373220", [_short("373220", new_day, 4)], T1),
        ],
    )
    folder = tmp_path / "marketdata" / "flow" / "KR" / "short_sale"
    files = sorted(str(path.relative_to(folder)) for path in folder.rglob("*.parquet"))
    assert files == ["2024/00.parquet", "2026/00.parquet", "2026/37.parquet"]
    untouched = (folder / "2024" / "00.parquet").stat().st_mtime_ns
    other = (folder / "2026" / "37.parquet").stat().st_mtime_ns
    result = store.record(KR, SHORT, [_fetch("005930", [_short("005930", new_day, 5)], T2)])
    assert result.files == 1
    assert (folder / "2024" / "00.parquet").stat().st_mtime_ns == untouched
    assert (folder / "2026" / "37.parquet").stat().st_mtime_ns == other


def test_read_filters_and_columns(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#194-저장소"""
    store = FlowStore(tmp_path)
    days = [date(2025, 12, 30), date(2026, 1, 2), date(2026, 1, 5)]
    store.record(
        KR,
        SHORT,
        [
            _fetch(symbol, [_short(symbol, day, index) for index, day in enumerate(days)], T1)
            for symbol in ("005930", "000660", "373220")
        ],
    )
    table = store.read_table(
        KR, SHORT, date(2026, 1, 1), date(2026, 1, 5), symbols=["373220", "000660"]
    )
    assert _values(table, "symbol") == ["000660", "000660", "373220", "373220"]
    assert _values(table, "day") == days[1:] * 2
    narrow = store.read_table(KR, SHORT, columns=["quantity"])
    assert narrow.column_names == [
        "symbol",
        "day",
        "known_on",
        "quantity",
        "received_at",
        "confirmed_at",
    ]
    assert narrow.num_rows == 9
    with pytest.raises(ValueError, match="no columns"):
        store.read_table(KR, SHORT, columns=["volume"])
    assert store.read_table(KR, FlowDataset.LOAN).num_rows == 0


def test_a_broken_file_fails_loudly(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#194-저장소"""
    store = FlowStore(tmp_path)
    store.record(KR, SHORT, [_fetch("005930", [_short("005930", date(2026, 1, 2), 1)], T1)])
    path = tmp_path / "marketdata" / "flow" / "KR" / "short_sale" / "2026" / "00.parquet"
    path.write_bytes(b"broken")
    with pytest.raises(StorageError):
        store.read_table(KR, SHORT)
    with pytest.raises(StorageError):
        store.record(KR, SHORT, [_fetch("005930", [_short("005930", date(2026, 1, 2), 1)], T2)])


def test_coverage_gaps_and_merging() -> None:
    """@doc: knowledge/semantic/design/Data.md#195-없음과-0"""
    assert merge_ranges(
        [(date(2020, 1, 5), date(2020, 1, 9)), (date(2020, 1, 1), date(2020, 1, 4))]
    ) == ((date(2020, 1, 1), date(2020, 1, 9)),)
    coverage = FlowCoverage(
        ranges=((date(2020, 1, 3), date(2020, 1, 5)), (date(2020, 1, 10), date(2020, 1, 12))),
        fetched_at=T1,
    )
    assert coverage.covers(date(2020, 1, 4))
    assert not coverage.covers(date(2020, 1, 7))
    assert coverage.gaps(date(2020, 1, 1), date(2020, 1, 15)) == (
        (date(2020, 1, 1), date(2020, 1, 2)),
        (date(2020, 1, 6), date(2020, 1, 9)),
        (date(2020, 1, 13), date(2020, 1, 15)),
    )
    assert coverage.gaps(date(2020, 1, 3), date(2020, 1, 5)) == ()
    with pytest.raises(ValueError):
        FlowCoverage(ranges=((date(2020, 1, 3), date(2020, 1, 4)),) * 2, fetched_at=T1)


def test_progress_keeps_ranges_and_the_first_daily_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#195-없음과-0"""
    log = FlowProgressLog(tmp_path)
    assert log.read(KR, SHORT).daily_since is None
    assert log.read(KR, SHORT).coverage("005930") is None
    log.add(KR, SHORT, {"005930": [(date(2016, 1, 4), date(2017, 12, 31))]}, T1)
    log.add(KR, SHORT, {"005930": [(date(2018, 1, 1), date(2019, 12, 31))]}, T2)
    coverage = log.read(KR, SHORT).coverage("005930")
    assert coverage is not None
    assert coverage.ranges == ((date(2016, 1, 4), date(2019, 12, 31)),)
    assert coverage.fetched_at == T2
    assert log.start_daily(KR, SHORT, date(2026, 12, 28)) == date(2026, 12, 28)
    assert log.start_daily(KR, SHORT, date(2026, 12, 29)) == date(2026, 12, 28)
    assert log.read(KR, SHORT).daily_since == date(2026, 12, 28)
    assert log.read(KR, FlowDataset.CREDIT).daily_since is None
