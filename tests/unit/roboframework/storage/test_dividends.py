"""배당의 판들과 채우기의 진행, 배당락일 셈 테스트.

@doc: knowledge/semantic/design/Data.md#17-배당-자료
"""

import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from roboframework.market import Market
from roboframework.storage import StorageError
from roboframework.storage.dividends import (
    UNDECIDED_DAYS,
    DividendFetch,
    DividendProgress,
    DividendProgressLog,
    DividendRow,
    DividendStatus,
    DividendStore,
    DividendVersion,
    dividend_status,
    ex_dividend_date,
)

KR = Market.KR
START = date(2016, 1, 1)
END = date(2027, 12, 31)


def _at(day: date, hour: int = 20) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=KR.timezone)


def _row(
    record: date = date(2024, 12, 31),
    cash: str | None = "1000",
    *,
    symbol: str = "005930",
    kind: str | None = "결산",
    share_text: str = "보통",
    rate: str | None = None,
    stock_rate: str | None = None,
    pay: date | None = date(2025, 4, 18),
    stock_pay: date | None = None,
    odd_lot_pay: date | None = None,
) -> DividendRow:
    return DividendRow(
        symbol=symbol,
        name="삼성전자",
        record_date=record,
        kind=kind,
        share_kind="우선" if "우선" in share_text else ("보통" if share_text else None),
        share_kind_text=share_text,
        cash_per_share=None if cash is None else Decimal(cash),
        cash_rate_percent=None if rate is None else Decimal(rate),
        face_value=Decimal(100),
        stock_rate_percent=None if stock_rate is None else Decimal(stock_rate),
        pay_date=pay,
        stock_pay_date=stock_pay,
        odd_lot_pay_date=odd_lot_pay,
    )


def _undecided(record: date = date(2026, 12, 31), **values: object) -> DividendRow:
    return _row(record, "0", pay=None, **values)  # type: ignore[arg-type]


def _fetch(
    rows: tuple[DividendRow, ...],
    received: datetime,
    symbol: str = "005930",
    start: date = START,
    end: date = END,
) -> DividendFetch:
    return DividendFetch(symbol=symbol, start=start, end=end, rows=rows, received_at=received)


def test_record_and_read_round_trip(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    first = _row(date(2016, 12, 31), "27500")
    second = _row(date(2024, 12, 31), "363.00000001", rate="0.5", share_text="2우선", kind=None)
    result = store.record(KR, [_fetch((first, second), _at(date(2026, 12, 26)))])
    assert (result.added, result.confirmed, result.withdrawn) == (2, 0, 0)
    stored = store.read(KR)
    assert [item.row for item in stored] == [first, second]
    assert all(item.status is DividendStatus.DECLARED for item in stored)
    path = tmp_path / "marketdata" / "dividend" / "KR" / "dividends.parquet"
    assert pq.read_table(path).num_rows == 2
    assert store.read(KR, date(2020, 1, 1)) == stored[1:]
    assert store.read(KR, symbols=["000660"]) == ()


def test_same_values_only_move_the_confirmation(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    store.record(KR, [_fetch((_row(),), _at(date(2025, 1, 2)))])
    result = store.record(KR, [_fetch((_row(),), _at(date(2025, 2, 2)))])
    assert (result.added, result.confirmed) == (0, 1)
    (version,) = store.history(KR, "005930")
    assert version.received_at == _at(date(2025, 1, 2))
    assert version.confirmed_at == _at(date(2025, 2, 2))


def test_changed_values_keep_the_earlier_version(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    record = date(2026, 12, 31)
    store.record(KR, [_fetch((_undecided(record),), _at(date(2026, 12, 26)))])
    decided = _row(record, "370", pay=date(2027, 4, 20))
    store.record(KR, [_fetch((decided,), _at(date(2027, 2, 1)))])
    history = store.history(KR, "005930")
    assert [version.row for version in history] == [_undecided(record), decided]
    # 그날 알 수 있던 값을 되짚는다.
    (before,) = store.read(KR, as_of=_at(date(2027, 1, 15)))
    assert before.row == _undecided(record)
    assert before.status is DividendStatus.UNKNOWN
    (now,) = store.read(KR)
    assert now.row == decided
    assert now.status is DividendStatus.DECLARED
    assert store.read(KR, as_of=_at(date(2026, 12, 1))) == ()


def test_zero_becomes_none_only_when_received_late_enough(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    store = DividendStore(tmp_path)
    record = date(2025, 12, 31)
    store.record(KR, [_fetch((_undecided(record),), _at(date(2026, 1, 5)))])
    (early,) = store.read(KR)
    assert early.status is DividendStatus.UNKNOWN
    assert store.pending(KR) == {"005930": record}
    # 180일이 지났어도 그 뒤에 다시 받기 전에는 아직 모름이다.
    later = record + timedelta(days=UNDECIDED_DAYS)
    store.record(KR, [_fetch((_undecided(record),), _at(later - timedelta(days=1)))])
    assert store.read(KR)[0].status is DividendStatus.UNKNOWN
    store.record(KR, [_fetch((_undecided(record),), _at(later))])
    assert store.read(KR)[0].status is DividendStatus.NONE
    assert store.pending(KR) == {}
    # 그 시각에 알 수 없던 '없음'을 미리 쓰지 않는다.
    assert store.read(KR, as_of=_at(later - timedelta(days=2)))[0].status is (
        DividendStatus.UNKNOWN
    )


def test_old_dividend_received_now_is_none_at_once(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    store = DividendStore(tmp_path)
    store.record(KR, [_fetch((_undecided(date(2017, 12, 31)),), _at(date(2026, 12, 26)))])
    assert store.read(KR)[0].status is DividendStatus.NONE


@pytest.mark.parametrize(
    "values",
    [
        {"stock_rate": "5", "stock_pay": date(2026, 2, 1)},
        {"odd_lot_pay": date(2026, 2, 1)},
        {"rate": "7.52"},
    ],
    ids=["stock_dividend", "odd_lot", "reit_rate_without_amount"],
)
def test_zero_cash_shapes_that_are_decided(tmp_path: Path, values: dict[str, object]) -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    store = DividendStore(tmp_path)
    item = _undecided(date(2025, 12, 31), **values)
    assert not item.undetermined
    store.record(KR, [_fetch((item,), _at(date(2026, 1, 5)))])
    (stored,) = store.read(KR)
    assert stored.status is DividendStatus.DECLARED
    assert stored.row == item
    assert store.pending(KR) == {}


def test_missing_key_is_withdrawn_and_can_come_back(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    kept, gone = _row(date(2024, 12, 31)), _row(date(2025, 6, 30), kind="분기")
    store.record(KR, [_fetch((kept, gone), _at(date(2025, 7, 1)))])
    result = store.record(KR, [_fetch((kept,), _at(date(2025, 7, 2)))])
    assert result.withdrawn == 1
    statuses = {item.row.record_date: item.status for item in store.read(KR)}
    assert statuses[date(2025, 6, 30)] is DividendStatus.WITHDRAWN
    # 기간 밖의 열쇠는 사라졌다고 보지 않는다.
    store.record(KR, [_fetch((), _at(date(2025, 7, 3)), start=date(2026, 1, 1))])
    store.record(KR, [_fetch((kept, gone), _at(date(2025, 7, 4)))])
    assert all(item.status is DividendStatus.DECLARED for item in store.read(KR))
    assert len(store.history(KR, "005930")) == 4


def test_empty_reply_keeps_stored_rows(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    store.record(KR, [_fetch((_row(),), _at(date(2025, 1, 2)))])
    result = store.record(KR, [_fetch((), _at(date(2025, 1, 3)))])
    assert result.empty_replies == ("005930",)
    assert result.withdrawn == 0
    assert store.read(KR)[0].status is DividendStatus.DECLARED


def test_recording_twice_gives_the_same_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    store = DividendStore(tmp_path)
    rows = (_row(date(2023, 12, 31)), _row(date(2024, 12, 31)))
    store.record(KR, [_fetch(rows, _at(date(2025, 1, 2)))])
    store.record(KR, [_fetch(rows, _at(date(2025, 1, 2)))])
    assert len(store.history(KR, "005930")) == 2


def test_fetch_checks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    with pytest.raises(ValueError, match="came for"):
        _fetch((_row(symbol="000660"),), _at(date(2025, 1, 2)))
    with pytest.raises(ValueError, match="outside"):
        _fetch((_row(),), _at(date(2025, 1, 2)), start=date(2025, 1, 1))
    with pytest.raises(ValueError, match="twice"):
        _fetch((_row(cash="1"), _row(cash="2")), _at(date(2025, 1, 2)))
    same = _fetch((_row(), _row()), _at(date(2025, 1, 2)))
    assert DividendStore(tmp_path).record(KR, [same]).added == 1


def test_row_checks() -> None:
    """@doc: knowledge/semantic/design/Data.md#172-판과-열"""
    with pytest.raises(ValueError, match="symbol"):
        _row(symbol="5930")
    with pytest.raises(ValueError, match="kind"):
        _row(kind="특별")
    with pytest.raises(ValueError, match="cash_per_share"):
        _row(cash="-1")
    with pytest.raises(ValueError, match="decimal places"):
        _row(cash="1.000000001")
    with pytest.raises(TypeError, match="record_date"):
        _row(record=datetime(2024, 12, 31))  # type: ignore[arg-type]
    blank = _row(kind=None, share_text="")
    assert blank.share_kind is None
    assert blank.key == ("005930", date(2024, 12, 31), "", "")


def test_status_with_as_of() -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    version = DividendVersion(
        row=_undecided(date(2024, 12, 31)),
        withdrawn=False,
        received_at=_at(date(2025, 1, 2)),
        confirmed_at=_at(date(2026, 1, 2)),
        settled_at=_at(date(2025, 7, 1)),
    )
    assert dividend_status(version) is DividendStatus.NONE
    assert dividend_status(version, _at(date(2025, 3, 1))) is DividendStatus.UNKNOWN
    assert dividend_status(version, _at(date(2025, 7, 1))) is DividendStatus.NONE
    unsettled = replace(version, settled_at=None)
    assert dividend_status(unsettled) is DividendStatus.UNKNOWN
    with pytest.raises(ValueError, match="settled_at"):
        replace(version, settled_at=_at(date(2024, 12, 1)))


def test_broken_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    folder = tmp_path / "marketdata" / "dividend" / "KR"
    folder.mkdir(parents=True)
    (folder / "dividends.parquet").write_bytes(b"broken")
    with pytest.raises(StorageError):
        DividendStore(tmp_path).read(KR)
    (folder / "progress.json").write_text("{", encoding="utf-8")
    with pytest.raises(StorageError):
        DividendProgressLog(tmp_path).read(KR)


def test_progress_round_trip(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#174-저장소"""
    log = DividendProgressLog(tmp_path)
    assert log.read(KR) == {}
    first = DividendProgress(start=START, end=END, fetched_at=_at(date(2026, 12, 26)))
    log.put(KR, {"005930": first})
    log.put(KR, {"000660": first})
    assert set(log.read(KR)) == {"005930", "000660"}
    assert log.read(KR)["005930"] == first


def test_ex_dividend_date() -> None:
    """@doc: knowledge/semantic/design/Data.md#176-배당락일"""
    days = [date(2025, 12, 26), date(2025, 12, 29), date(2025, 12, 30), date(2026, 1, 2)]
    # 12월 31일은 휴장이다. 삼성전자의 2025-12-29가 배당락(02)이었다.
    assert ex_dividend_date(date(2025, 12, 31), days) == date(2025, 12, 29)
    assert ex_dividend_date(date(2025, 12, 30), days) == date(2025, 12, 29)
    assert ex_dividend_date(date(2026, 1, 2), days) == date(2025, 12, 30)
    assert ex_dividend_date(date(2026, 1, 3), days) is None
    assert ex_dividend_date(date(2025, 12, 26), days) is None
    assert ex_dividend_date(date(2025, 12, 31), []) is None


def test_dividends_stay_off_the_price_reading_path() -> None:
    """@doc: knowledge/semantic/design/Data.md#17-배당-자료"""
    from roboframework import storage

    # 참고용으로 저장만 한다(사용자의 결정). 시세 읽기와 모델 쪽에서 보이지 않게 한다.
    names = {"DividendStore", "DividendRow", "DividendStatus", "DividendFetch"}
    assert names.isdisjoint(dir(storage))
    script = (
        "import importlib, sys\n"
        "for name in ('roboframework.backtest', 'roboframework.experiments',"
        " 'roboframework.features', 'roboframework.models'):\n"
        "    importlib.import_module(name)\n"
        "print('roboframework.storage.dividends' in sys.modules)\n"
    )
    found = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert found.stdout.strip() == "False"


def test_as_of_status_does_not_change_with_later_fetches(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    store = DividendStore(tmp_path)
    record = date(2025, 12, 31)
    store.record(KR, [_fetch((_undecided(record),), _at(date(2026, 1, 5)))])
    middle = _at(date(2026, 8, 1))
    assert store.read(KR, as_of=middle)[0].status is DividendStatus.UNKNOWN
    store.record(KR, [_fetch((_undecided(record),), _at(date(2026, 12, 26)))])
    # 나중에 다시 받아도 2026-08-01에 알던 것은 그대로 '아직 모름'이다.
    assert store.read(KR, as_of=middle)[0].status is DividendStatus.UNKNOWN
    assert store.read(KR)[0].status is DividendStatus.NONE
    (version,) = store.history(KR, "005930")
    assert version.settled_at == _at(date(2026, 12, 26))
    assert store.read(KR, as_of=_at(date(2026, 12, 26)))[0].status is DividendStatus.NONE
    # 그 뒤에 또 받아도 처음 180일이 지나 받은 시각은 그대로다.
    store.record(KR, [_fetch((_undecided(record),), _at(date(2027, 1, 5)))])
    assert store.history(KR, "005930")[0].settled_at == _at(date(2026, 12, 26))
