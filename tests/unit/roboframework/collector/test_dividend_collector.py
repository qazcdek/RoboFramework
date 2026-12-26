"""배당 채우기와 하루 갱신, 락 구분 견주기, 명령 테스트. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#17-배당-자료
"""

import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector.dividends import (
    DIVIDEND_FIRST_DAY,
    FUTURE_DAYS,
    DividendCollector,
    compare_ex_codes,
    dividend_universe,
    main,
)
from roboframework.collector.failures import CollectionStopped
from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis_dividends import KisDividend, KisDividendKind, KisShareKind
from roboframework.storage import AdjustedDailyBarStore, AdjustedDay, RawDailyBarStore
from roboframework.storage.dividends import (
    DividendProgressLog,
    DividendStatus,
    DividendStore,
)

KR = Market.KR
TODAY = date(2026, 12, 26)
NOW = datetime(2026, 12, 26, 21, tzinfo=KR.timezone)


def _stock(symbol: str) -> Instrument:
    return Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)


def _dividend(
    symbol: str, record: date, cash: str = "1000", pay: date | None = None
) -> KisDividend:
    return KisDividend(
        symbol=symbol,
        name="이름",
        record_date=record,
        kind=KisDividendKind.YEAR_END,
        share_kind=KisShareKind.COMMON,
        share_kind_text="보통",
        cash_per_share=Decimal(cash),
        cash_rate_percent=None,
        face_value=Decimal(100),
        stock_rate_percent=None,
        pay_date=pay if pay is not None or cash == "0" else record + timedelta(days=100),
        stock_pay_date=None,
        odd_pay_date=None,
    )


class _FakeSource:
    def __init__(
        self,
        answers: dict[str, Sequence[KisDividend]],
        failing: frozenset[str] = frozenset(),
        malformed: frozenset[str] = frozenset(),
    ) -> None:
        self.answers = answers
        self.failing = set(failing)
        self.malformed = malformed
        self.calls: list[tuple[str, date, date]] = []

    def get_dividends(
        self, instrument: Instrument, start: date, end: date
    ) -> tuple[KisDividend, ...]:
        self.calls.append((instrument.symbol, start, end))
        if instrument.symbol in self.failing:
            raise MarketDataError("bad symbol", kind=FailureKind.INSTRUMENT, code="X")
        if instrument.symbol in self.malformed:
            raise MarketDataError("bad reply", kind=FailureKind.MALFORMED, code="Y")
        return tuple(
            item
            for item in self.answers.get(instrument.symbol, ())
            if start <= item.record_date <= end
        )


def _put_raw(root: Path, day: date, symbols: Sequence[str]) -> None:
    instruments = [_stock(symbol) for symbol in symbols]
    RawDailyBarStore(root).replace_day(
        KR, day, (), instruments, listed_shares={item: 1000 for item in instruments}
    )


def _collector(root: Path, **options: object) -> DividendCollector:
    return DividendCollector(
        data_dir=root,
        clock=lambda: NOW,
        sleep=lambda _: None,
        **options,  # type: ignore[arg-type]
    )


def _put_delisted(root: Path, lines: str) -> None:
    folder = root / "marketdata" / "delisted" / "KR"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "delisted.csv").write_text("symbol,delisted_on\n" + lines, encoding="utf-8")


def test_universe_takes_raw_and_delisted(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["005930", "005935"])
    _put_raw(tmp_path, TODAY, ["005930"])
    instruments, partial = dividend_universe(tmp_path, KR)
    assert [item.symbol for item in instruments] == ["005930", "005935"]
    assert partial
    _put_delisted(tmp_path, "000060,2019-05-02\n000010,2015-06-01\n")
    instruments, partial = dividend_universe(tmp_path, KR)
    assert [item.symbol for item in instruments] == ["000060", "005930", "005935"]
    # 손으로 쓴 목록은 부분 목록이다(16.5).
    assert partial


def test_backfill_once_per_symbol_and_resume(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["000020", "005930", "005935"])
    answers = {
        "005930": [_dividend("005930", date(2016, 12, 31), "27500")],
        "005935": [_dividend("005935", date(2016, 12, 31), "27550")],
        "000020": [_dividend("000020", date(2016, 12, 31), "0")],
    }
    source = _FakeSource(answers, failing=frozenset({"005935"}))
    result = _collector(tmp_path).backfill(source)
    assert result.done == 2
    assert result.failed == ("005935",)
    end = TODAY + timedelta(days=FUTURE_DAYS)
    assert ("005930", DIVIDEND_FIRST_DAY, end) in source.calls
    assert set(DividendProgressLog(tmp_path).read(KR)) == {"000020", "005930"}
    # 다시 돌리면 실패한 종목만 묻는다.
    source.failing.clear()
    source.calls.clear()
    again = _collector(tmp_path).backfill(source)
    assert [call[0] for call in source.calls] == ["005935"]
    assert (again.done, again.failed) == (1, ())
    # 모두 끝난 뒤 다시 돌려도 같다.
    source.calls.clear()
    before = DividendStore(tmp_path).history(KR, "005930")
    assert _collector(tmp_path).backfill(source).done == 0
    assert source.calls == []
    assert DividendStore(tmp_path).history(KR, "005930") == before
    statuses = {item.row.symbol: item.status for item in DividendStore(tmp_path).read(KR)}
    assert statuses == {
        "000020": DividendStatus.NONE,
        "005930": DividendStatus.DECLARED,
        "005935": DividendStatus.DECLARED,
    }


def test_stop_keeps_what_was_received(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["000020", "005930", "005935"])
    answers = {"000020": [_dividend("000020", date(2019, 12, 31))]}
    source = _FakeSource(answers, malformed=frozenset({"005930"}))
    with pytest.raises(CollectionStopped):
        _collector(tmp_path, flush_every=10).backfill(source)
    assert set(DividendProgressLog(tmp_path).read(KR)) == {"000020"}
    assert len(DividendStore(tmp_path).history(KR, "000020")) == 1
    source.malformed = frozenset()
    source.calls.clear()
    _collector(tmp_path).backfill(source)
    # 앞서 받은 종목은 다시 묻지 않고, 멈추게 한 종목은 뒤에 묻는다.
    assert [call[0] for call in source.calls] == ["005935", "005930"]


def test_update_asks_only_near_record_dates(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["000020", "005930", "009999"])
    _put_raw(tmp_path, TODAY, ["005930", "000020"])
    store = DividendStore(tmp_path)
    old = datetime(2026, 7, 1, tzinfo=KR.timezone)
    answers = {
        "005930": [_dividend("005930", date(2026, 12, 31), "0")],
        "009999": [_dividend("009999", date(2026, 3, 31), "0")],
    }
    # 폐지된 009999의 '아직 모름'은 다시 받을 목록으로 묻는다.
    first = DividendCollector(data_dir=tmp_path, clock=lambda: old, sleep=lambda _: None)
    first.backfill(_FakeSource(answers))
    assert store.pending(KR) == {"005930": date(2026, 12, 31), "009999": date(2026, 3, 31)}
    source = _FakeSource(answers)
    result = _collector(tmp_path).update(source)
    end = TODAY + timedelta(days=FUTURE_DAYS)
    near = TODAY - timedelta(days=180)
    assert sorted(source.calls) == [
        ("000020", near, end),
        ("005930", near, end),
        ("009999", min(near, date(2026, 3, 31)), end),
    ]
    statuses = {item.row.symbol: item.status for item in store.read(KR)}
    # 2026-03-31 기준일은 오늘 180일이 지나 다시 받았으므로 '없음'이 된다.
    assert statuses == {"005930": DividendStatus.UNKNOWN, "009999": DividendStatus.NONE}
    assert result.pending == 1
    # 하루 갱신은 채우기의 진행을 바꾸지 않는다.
    assert DividendProgressLog(tmp_path).read(KR)["005930"].fetched_at == old


def test_empty_reply_is_not_counted_done(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["005930"])
    source = _FakeSource({"005930": [_dividend("005930", date(2026, 9, 30))]})
    _collector(tmp_path).backfill(source)
    result = _collector(tmp_path).update(_FakeSource({}))
    assert result.empty_replies == ("005930",)
    assert result.done == 0
    assert DividendStore(tmp_path).read(KR)[0].status is DividendStatus.DECLARED


def _put_ex_codes(root: Path, codes: dict[str, dict[date, str | None]]) -> None:
    AdjustedDailyBarStore(root).replace(
        KR,
        {
            _stock(symbol): [
                AdjustedDay(day=day, ex_code=code) for day, code in sorted(days.items())
            ]
            for symbol, days in codes.items()
        },
    )


def test_compare_ex_codes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#176-배당락일"""
    days = [date(2025, 12, 26), date(2025, 12, 29), date(2025, 12, 30), date(2026, 1, 2)]
    for day in days:
        _put_raw(tmp_path, day, ["005930", "000020", "000030"])
    _put_ex_codes(
        tmp_path,
        {
            "005930": {date(2025, 12, 29): "02", date(2025, 12, 30): None},
            "000020": {date(2025, 12, 29): "00", date(2025, 12, 30): None},
            "000030": {date(2025, 12, 26): "05", date(2025, 12, 29): None},
        },
    )
    store = DividendStore(tmp_path)
    record = date(2025, 12, 31)
    source = _FakeSource(
        {
            "005930": [_dividend("005930", record)],
            "000020": [_dividend("000020", record)],
            "000030": [_dividend("000030", record, "0")],
        }
    )
    _collector(tmp_path).backfill(source)
    assert len(store.read(KR)) == 3
    check = compare_ex_codes(tmp_path, KR, date(2025, 1, 1), date(2026, 1, 31))
    assert check.matched == 1
    assert check.mismatched == (("000020", record, date(2025, 12, 29), None),)
    assert check.unexplained == (("000030", date(2025, 12, 26), "05"),)
    assert check.uncovered == 0


def test_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#178-명령"""
    _put_raw(tmp_path, date(2020, 1, 2), ["005930"])
    source = _FakeSource({"005930": [_dividend("005930", date(2019, 12, 31))]})
    args = ["backfill", "--data-dir", str(tmp_path), "--token-path", str(tmp_path / "t")]
    code = main(args, source_factory=lambda _path, _interval: source, clock=lambda: NOW)
    summary = json.loads(capsys.readouterr().out)
    assert code == 0
    assert (summary["done"], summary["added"], summary["failed"]) == (1, 1, [])
    source.failing.add("005930")
    code = main(
        ["update", *args[1:]], source_factory=lambda _path, _interval: source, clock=lambda: NOW
    )
    assert code == 1
    assert json.loads(capsys.readouterr().out)["failed"] == ["005930"]
    code = main(["check-ex", "--data-dir", str(tmp_path)], clock=lambda: NOW)
    assert code == 0
    assert json.loads(capsys.readouterr().out)["uncovered"] == 1
    code = main(args, source_factory=lambda _path, _interval: object(), clock=lambda: NOW)
    assert code == 2


@pytest.mark.parametrize(
    ("cash", "rate", "pay", "stock_pay", "odd_pay"),
    [
        ("0", None, None, None, None),
        ("0", "7.52", None, None, None),
        ("0", "3", date(2026, 4, 20), None, None),
        ("0", None, None, date(2026, 2, 1), date(2026, 2, 1)),
        ("361", "7.2", date(2026, 4, 20), None, None),
    ],
    ids=["zero_or_undecided", "reit_rate_only", "amount_missing", "stock_only", "cash"],
)
def test_rows_keep_the_connector_meanings(
    tmp_path: Path,
    cash: str,
    rate: str | None,
    pay: date | None,
    stock_pay: date | None,
    odd_pay: date | None,
) -> None:
    """@doc: knowledge/semantic/design/Data.md#173-없음과-아직-모름"""
    item = KisDividend(
        symbol="005930",
        name="이름",
        record_date=date(2025, 12, 31),
        kind=None,
        share_kind=None,
        share_kind_text="2우선",
        cash_per_share=Decimal(cash),
        cash_rate_percent=None if rate is None else Decimal(rate),
        face_value=Decimal(5000),
        stock_rate_percent=Decimal(5) if stock_pay is not None else None,
        pay_date=pay,
        stock_pay_date=stock_pay,
        odd_pay_date=odd_pay,
    )
    _put_raw(tmp_path, date(2020, 1, 2), ["005930"])
    _collector(tmp_path).backfill(_FakeSource({"005930": [item]}))
    (stored,) = DividendStore(tmp_path).read(KR)
    row = stored.row
    assert (row.kind, row.share_kind, row.share_kind_text) == (None, None, "2우선")
    assert row.odd_lot_pay_date == odd_pay
    assert row.undetermined == (item.zero_or_undecided and not rate)
    if item.amount_missing:
        assert row.amount_missing
    expected = DividendStatus.NONE if row.undetermined else DividendStatus.DECLARED
    assert stored.status is expected


def test_conflicting_key_fails_only_that_symbol(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    _put_raw(tmp_path, date(2020, 1, 2), ["000020", "005930", "005935"])
    record = date(2019, 12, 31)
    answers = {
        "000020": [_dividend("000020", record)],
        "005930": [_dividend("005930", record, "100"), _dividend("005930", record, "200")],
        "005935": [_dividend("005935", record)],
    }
    result = _collector(tmp_path).backfill(_FakeSource(answers))
    assert result.failed == ("005930",)
    assert result.done == 2
    assert set(DividendProgressLog(tmp_path).read(KR)) == {"000020", "005935"}
    assert DividendStore(tmp_path).history(KR, "005930") == ()


def test_conflicts_do_not_stop_the_run(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신"""
    symbols = ["000010", "000020", "000030", "000040", "000050"]
    _put_raw(tmp_path, date(2020, 1, 2), symbols)
    record = date(2019, 12, 31)
    answers = {
        symbol: [_dividend(symbol, record, "100"), _dividend(symbol, record, "200")]
        for symbol in symbols[:4]
    }
    answers["000050"] = [_dividend("000050", record)]
    # 잇단 넷의 충돌에도 멈추지 않고 끝까지 받는다.
    result = _collector(tmp_path).backfill(_FakeSource(answers))
    assert result.failed == tuple(symbols[:4])
    assert result.done == 1


def test_stop_keeps_the_failed_list_in_the_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#178-명령"""
    _put_raw(tmp_path, date(2020, 1, 2), ["000010", "000020", "000030"])
    record = date(2019, 12, 31)
    answers = {"000010": [_dividend("000010", record, "1"), _dividend("000010", record, "2")]}
    source = _FakeSource(answers, malformed=frozenset({"000020"}))
    args = ["backfill", "--data-dir", str(tmp_path), "--token-path", str(tmp_path / "t")]
    code = main(args, source_factory=lambda _path, _interval: source, clock=lambda: NOW)
    summary = json.loads(capsys.readouterr().out)
    assert code == 1
    assert summary["failed"] == ["000010"]
    assert "stopped" in summary
