"""합치기 전 점검.

@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
"""

import json
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector.backfill import main
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
)
from roboframework.storage.backfill import (
    BackfillProgressLog,
    BackfillState,
    BackfillStatus,
    BackfillStatusLog,
    DelistedCoverage,
    DelistedEntry,
    DelistedList,
    SymbolProgress,
    merge_backfill,
)
from roboframework.storage.backfill_check import (
    BLOCKING,
    check_backfill,
    seam_result,
)
from roboframework.storage.files import StorageError

KR = Market.KR
NEW = date(2020, 1, 2)
FIRST = date(2019, 10, 1)
LAST = date(2019, 12, 31)
A, B, C = (
    Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK)
    for symbol in ("000001", "000002", "051170")
)
RAW = {A: Decimal(300), B: Decimal(400), C: Decimal(6)}
ADJUSTED = {A: Decimal(100), B: Decimal(200), C: Decimal(5)}
C_LAST = date(2019, 11, 15)


def bar(instrument: Instrument, day: date, price: Decimal) -> Bar:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(), KR.timezone),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal(10),
    )


def weekdays(start: date, end: date) -> list[date]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [day for day in days if day.weekday() < 5]


DAYS = weekdays(FIRST, LAST)
Prices = dict[Instrument, dict[date, Decimal | None]]


def seed_2020(folder: Path, adjusted_a: Decimal = ADJUSTED[A], ex_code: str | None = None) -> None:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    RawDailyBarStore(folder).replace_day(
        KR, NEW, [bar(A, NEW, RAW[A]), bar(B, NEW, RAW[B])], listed_shares={A: 1000, B: 2000}
    )
    AdjustedDailyBarStore(folder).replace(
        KR,
        {
            A: [AdjustedDay(day=NEW, bar=bar(A, NEW, adjusted_a), ex_code=ex_code)],
            B: [AdjustedDay(day=NEW, bar=bar(B, NEW, ADJUSTED[B]))],
        },
    )


def prices(base: dict[Instrument, Decimal]) -> Prices:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return {
        instrument: {day: price for day in DAYS if instrument != C or day <= C_LAST}
        for instrument, price in base.items()
    }


def build(
    tmp_path: Path,
    change: Callable[[Prices, Prices, set[date]], None] | None = None,
) -> tuple[Path, Path]:
    """채우기를 마친 사본 폴더와 진짜 폴더. change로 원주가, 수정주가, 달력을 바꾼다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    source, target = tmp_path / "copy", tmp_path / "real"
    seed_2020(source)
    seed_2020(target)
    raw, adjusted, calendar = prices(RAW), prices(ADJUSTED), set(DAYS)
    if change is not None:
        change(raw, adjusted, calendar)
    RawDailyBarStore(source).update_backfill(
        KR,
        {
            item: {day: None if value is None else bar(item, day, value) for day, value in days.items()}
            for item, days in raw.items()
            if days
        },
    )
    AdjustedDailyBarStore(source).update(
        KR,
        {
            item: [
                AdjustedDay(day=day, bar=None if value is None else bar(item, day, value))
                for day, value in sorted(days.items())
            ]
            for item, days in adjusted.items()
            if days
        },
    )
    if calendar:
        IndexCloseStore(source).update(KR, "KOSPI", {day: Decimal(2000) for day in calendar})
    BackfillStatusLog(source).write(KR, BackfillStatus(first_day=FIRST, survivors_only=False))
    BackfillProgressLog(source).update_symbols(
        KR,
        {
            item.symbol: SymbolProgress(first_day=FIRST, state=BackfillState.DONE, wrote_adjusted=True)
            for item in (A, B, C)
        },
    )
    entry = DelistedEntry(symbol=C.symbol, delisted_on=C_LAST + timedelta(days=1))
    DelistedList(source).write(
        KR,
        [entry],
        coverage=DelistedCoverage(
            first_delisted_on=entry.delisted_on, last_delisted_on=entry.delisted_on, partial=False
        ),
        now=datetime(2026, 12, 25),
    )
    return source, target


def test_clean_backfill_passes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    result = check_backfill(source, target)
    assert result.blocking == ()
    assert result.problems == {}
    year = result.per_year[2019]
    assert (year.trading_days, year.closed_weekdays, year.raw_days) == (len(DAYS), 0, len(DAYS))
    assert (year.raw_symbols, year.adjusted_symbols) == (3, 3)
    assert result.seam_checked == 2 and result.seam_max_deviation == 0
    assert result.later_files["same"] == ("daily_raw/2020", "daily_adjusted/2020")
    assert result.status == {
        "first_day": "2019-10-01",
        "survivors_only": False,
        "delisted_partial": False,
    }


def blocked(tmp_path: Path, change: Callable[[Prices, Prices, set[date]], None]) -> set[str]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    source, target = build(tmp_path, change)
    return set(check_backfill(source, target).blocking)


def test_missing_status(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    (source / "marketdata" / "backfill" / "KR" / "status.json").unlink()
    assert check_backfill(source, target).blocking == ("no_status",)


def test_unfinished_instrument(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    (source / "marketdata" / "backfill" / "KR" / "progress.json").unlink()
    BackfillProgressLog(source).update_symbols(
        KR, {A.symbol: SymbolProgress(first_day=FIRST, state=BackfillState.DONE)}
    )
    result = check_backfill(source, target)
    assert result.blocking == ("unfinished",)
    assert result.problems["unfinished"] == ("000002", "051170")


def test_no_calendar(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path, lambda raw, adjusted, calendar: calendar.clear())
    result = check_backfill(source, target)
    assert result.blocking == ("no_calendar",)
    # 지수는 다른 단계로 채운다. 까닭 글에 돌릴 명령이 있다.
    assert "backfill indexes --data-dir" in result.problems["no_calendar"][0]


def test_bars_on_a_closed_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    holiday = date(2019, 10, 3)
    source, target = build(tmp_path, lambda raw, adjusted, calendar: calendar.discard(holiday))
    result = check_backfill(source, target)
    assert result.blocking == ("days_off_calendar",)
    assert result.problems["days_off_calendar"] == ("2019-10-03",)
    assert result.per_year[2019].closed_weekdays == 1


def test_trading_day_without_bars(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    gap = date(2019, 10, 10)

    def drop(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        for days in (*raw.values(), *adjusted.values()):
            days.pop(gap, None)

    source, target = build(tmp_path, drop)
    result = check_backfill(source, target)
    assert result.blocking == ("missing_trading_days",)
    assert result.problems["missing_trading_days"] == ("2019-10-10",)


def test_raw_and_adjusted_days_differ(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(
        tmp_path, lambda raw, adjusted, calendar: adjusted[A].pop(date(2019, 10, 15))
    )
    result = check_backfill(source, target)
    assert result.blocking == ("day_mismatch",)
    assert result.problems["day_mismatch"] == ("000001 raw_only 1 adjusted_only 0",)
    # 수정주가를 쓰지 않은 UNCHECKED 종목은 날이 달라도 막지 않고 따로 알린다.
    BackfillProgressLog(source).update_symbols(
        KR, {A.symbol: SymbolProgress(first_day=FIRST, state=BackfillState.UNCHECKED)}
    )
    result = check_backfill(source, target)
    assert result.blocking == ()
    assert result.problems["unchecked"] == ("000001",)


def test_seam_ratio_differs(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""

    def rebase(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        adjusted[A] = {day: Decimal(150) for day in adjusted[A]}

    source, target = build(tmp_path, rebase)
    result = check_backfill(source, target)
    assert result.blocking == ("seam_mismatch",)
    assert result.problems["seam_mismatch"][0].startswith("000001 2019-12-31->2020-01-02")
    assert result.seam_max_deviation == pytest.approx(1 / 3, abs=1e-6)


def test_seam_with_an_event_on_the_first_day_passes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    # 2020-01-02가 락이 있는 날이면 비율이 바뀌어도 된다.
    AdjustedDailyBarStore(source).replace(
        KR, {A: [AdjustedDay(day=NEW, bar=bar(A, NEW, Decimal(150)), ex_code="01")]}
    )
    AdjustedDailyBarStore(source).update(
        KR, {A: [AdjustedDay(day=day, bar=bar(A, day, ADJUSTED[A])) for day in DAYS]}
    )
    result = check_backfill(source, target)
    assert "seam_mismatch" not in result.blocking
    assert result.seam_max_deviation == pytest.approx(0.5, abs=1e-6)


def test_mostly_empty_instrument_is_listed(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""

    def halt(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        for days in (raw[B], adjusted[B]):
            for day in DAYS[:-10]:
                days[day] = None

    source, target = build(tmp_path, halt)
    result = check_backfill(source, target)
    assert result.blocking == ()
    assert result.problems["mostly_empty"] == (f"000002 empty {len(DAYS) - 10}/{len(DAYS)}",)


def test_big_daily_moves(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    split, odd, halt_end = date(2019, 10, 21), date(2019, 11, 4), date(2019, 12, 16)

    def move(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        for day in DAYS:
            # 액면병합과 분할: 원주가는 두 배가 되었다가 돌아오고, 수정주가는 그대로다.
            if split <= day < odd:
                raw[A][day] = Decimal(600)
            # B는 하루만 뛰고 수정주가도 함께 뛴다: 설명이 없다.
            if day == odd:
                raw[B][day] = Decimal(800)
                adjusted[B][day] = Decimal(400)
            # B는 긴 정지 뒤 다시 거래되며 크게 내린다.
            if date(2019, 11, 11) <= day < halt_end:
                raw[B][day] = None
                adjusted[B][day] = None
            if day >= halt_end:
                raw[B][day] = Decimal(100)
                adjusted[B][day] = Decimal(50)
        # C는 폐지 앞 정리매매로 크게 내린다.
        raw[C][C_LAST] = Decimal(1)
        adjusted[C][C_LAST] = Decimal(Decimal(5) / 6).quantize(Decimal("0.0001"))

    source, target = build(tmp_path, move)
    result = check_backfill(source, target)
    assert result.counts["jumps_adjustment"] == 2
    assert "jumps_price_limit" not in result.counts
    assert result.counts["jumps_liquidation"] == 1
    assert result.counts["jumps_long_halt"] == 1
    assert result.problems["unexplained_jumps"] == (
        "000002 2019-11-04 +100.0% adjusted +100.0%",
        "000002 2019-11-05 -50.0% adjusted -50.0%",
    )
    assert "unexplained_jumps" not in result.blocking


def test_later_files_differ(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    RawDailyBarStore(target).replace_day(
        KR, date(2021, 1, 4), [bar(A, date(2021, 1, 4), RAW[A])], listed_shares={A: 1000}
    )
    AdjustedDailyBarStore(target).update(
        KR, {B: [AdjustedDay(day=NEW, bar=bar(B, NEW, Decimal(201)))]}
    )
    result = check_backfill(source, target)
    assert result.blocking == ()
    assert result.problems["later_files_differ"] == ("daily_adjusted/2020", "daily_raw/2021")
    assert result.later_files["only_target"] == ("daily_raw/2021",)


def run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    code = main(argv)
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    before = sorted(path.stat().st_mtime_ns for path in tmp_path.rglob("*") if path.is_file())
    code, summary = run(["check", "--source-dir", str(source), "--data-dir", str(target)], capsys)
    assert code == 0 and summary["blocking"] == []
    assert summary["per_year"]["2019"]["trading_days"] == len(DAYS)  # type: ignore[index]
    assert summary["seam"] == {"checked": 2, "mismatched": 0, "max_deviation": 0.0}
    # 읽기만 한다.
    assert sorted(path.stat().st_mtime_ns for path in tmp_path.rglob("*") if path.is_file()) == before

    (source / "marketdata" / "backfill" / "KR" / "status.json").unlink()
    code, summary = run(["check", "--source-dir", str(source), "--data-dir", str(target)], capsys)
    assert code == 1 and summary["blocking"] == ["no_status"]

    code, summary = run(
        ["check", "--source-dir", str(tmp_path / "typo"), "--data-dir", str(target)], capsys
    )
    assert code == 2 and "error" in summary
    # --source-dir 없이는 진짜 폴더의 상장주식수만 본다.
    code, summary = run(["check", "--data-dir", str(target)], capsys)
    assert code == 0 and summary["blocking"] == [] and summary["problems"] == {}


def test_blocking_names_are_documented() -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    assert BLOCKING == (
        "no_status",
        "unfinished",
        "no_calendar",
        "days_off_calendar",
        "missing_trading_days",
        "day_mismatch",
        "seam_mismatch",
    )


def test_price_limit_moves_are_normal(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    up, down = date(2019, 10, 21), date(2019, 11, 4)

    def limit(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        for day in DAYS:
            # 상한가: 호가 단위 때문에 +30%를 조금 넘는다. 수정주가도 함께 오른다.
            if up <= day < down:
                raw[B][day] = Decimal(522)
                adjusted[B][day] = Decimal(261)
            # 하한가로 돌아온다(-23%라 셈하지 않음). 그 뒤 원주가만 +30.5%이고 수정주가는 +40%.
            if day >= down:
                raw[B][day] = Decimal(400)
                adjusted[B][day] = Decimal(200)
        raw[B][LAST] = Decimal(522)
        adjusted[B][LAST] = Decimal(280)

    source, target = build(tmp_path, limit)
    result = check_backfill(source, target)
    assert result.counts["jumps_price_limit"] == 1
    assert result.problems["unexplained_jumps"] == ("000002 2019-12-31 +30.5% adjusted +40.0%",)


def put_seams(folder: Path, seams: dict[str, tuple[int, int, int, int]]) -> None:
    """종목마다 (2019-12-30 원주가, 수정주가, 2020-01-02 원주가, 수정주가)를 쓴다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    old = date(2019, 12, 30)
    items = {
        symbol: Instrument(market=KR, symbol=symbol, asset_class=AssetClass.STOCK) for symbol in seams
    }
    RawDailyBarStore(folder).replace_day(
        KR,
        NEW,
        [bar(items[symbol], NEW, Decimal(value[2])) for symbol, value in seams.items()],
        listed_shares={item: 1000 for item in items.values()},
    )
    AdjustedDailyBarStore(folder).replace(
        KR,
        {
            item: [AdjustedDay(day=NEW, bar=bar(item, NEW, Decimal(seams[symbol][3])))]
            for symbol, item in items.items()
        },
    )
    RawDailyBarStore(folder).update_backfill(
        KR, {item: {old: bar(item, old, Decimal(seams[symbol][0]))} for symbol, item in items.items()}
    )
    AdjustedDailyBarStore(folder).update(
        KR,
        {
            item: [AdjustedDay(day=old, bar=bar(item, old, Decimal(seams[symbol][1])))]
            for symbol, item in items.items()
        },
    )


SEAMS = {
    # 002380처럼 정지 중의 락이 빠져 비율이 0.878에서 1로 바뀐다.
    "002380": (1000, 878, 1000, 1000),
    # 096300처럼 값싼 수정주가가 1원 반올림으로 1.5% 바뀐다. 어긋남이 아니다.
    "096300": (357, 68, 357, 67),
    **{f"{number:06d}": (1000, 500, 1000, 500) for number in range(100, 200)},
}


def test_few_seam_mismatches_do_not_block(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = tmp_path / "copy", tmp_path / "real"
    put_seams(source, SEAMS)
    seed_2020(target)
    assert seam_result(source).mismatched == ("002380",) and not seam_result(source).blocks
    result = check_backfill(source, target)
    assert result.seam_checked == len(SEAMS)
    assert result.problems["seam_mismatch"] == ("002380 2019-12-30->2020-01-02 factor 0.878->1",)
    # 102종목 가운데 1종목(1% 아래)이라 알리기만 한다.
    assert "seam_mismatch" not in result.blocking
    # 둘이면 1%를 넘어 막는다.
    put_seams(source, {"002381": (1000, 878, 1000, 1000)})
    assert "seam_mismatch" in check_backfill(source, target).blocking


def test_merge_leaves_out_seam_mismatches(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    source, target = tmp_path / "copy", tmp_path / "real"
    put_seams(source, SEAMS)
    put_seams(target, {symbol: (0, 0, *value[2:]) for symbol, value in SEAMS.items()})
    for item in (target / "marketdata" / "daily_raw").rglob("2019.parquet"):
        item.unlink()
    for item in (target / "marketdata" / "daily_adjusted").rglob("2019.parquet"):
        item.unlink()
    BackfillStatusLog(source).write(KR, BackfillStatus(first_day=FIRST, survivors_only=True))
    BackfillProgressLog(source).update_symbols(
        KR,
        {
            symbol: SymbolProgress(first_day=FIRST, state=BackfillState.DONE, wrote_adjusted=True)
            for symbol in SEAMS
        },
    )
    merged = merge_backfill(source, target)
    assert merged.excluded_symbols == ("002380",)
    assert "002380" not in merged.adjusted_symbols and "096300" in merged.adjusted_symbols
    ranges = {item.symbol: first for item, (first, _) in RawDailyBarStore(target).listed_ranges(KR).items()}
    assert ranges["002380"] == NEW and ranges["096300"] == date(2019, 12, 30)
    firsts = {item.symbol: first for item, first in AdjustedDailyBarStore(target).first_days(KR).items()}
    assert firsts["002380"] == NEW
    record = BackfillProgressLog(target).read_symbols(KR)["002380"]
    assert record.state is BackfillState.EXCLUDED and not record.wrote_adjusted


def put_shares(folder: Path, rows: list[tuple[date, int, int, int]]) -> None:
    """A의 (날, 원주가, 상장주식수, 수정주가)를 2020년 뒤에 쓴다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    store = RawDailyBarStore(folder)
    for day, close, shares, _ in rows:
        store.replace_day(KR, day, [bar(A, day, Decimal(close))], listed_shares={A: shares})
    AdjustedDailyBarStore(folder).replace(
        KR, {A: [AdjustedDay(day=day, bar=bar(A, day, Decimal(value))) for day, _, _, value in rows]}
    )


def test_share_change_without_adjustment(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    before, after = date(2023, 7, 19), date(2026, 2, 9)
    # 052670처럼 긴 정지 중의 병합이 원주가와 수정주가 모두에 빠졌다.
    put_shares(tmp_path, [(before, 2080, 29129064, 2080), (after, 625000, 19419, 625000)])
    result = check_backfill(None, tmp_path)
    assert result.blocking == ()
    assert result.problems["unadjusted_share_change"] == (
        (
            "000001 2023-07-19->2026-02-09 shares 29129064->19419 close 2080->625000 "
            "adjusted 2080->625000"
        ),
    )


def test_share_change_with_adjustment_passes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    before, after = date(2023, 7, 19), date(2023, 7, 20)
    # 수정주가가 병합을 반영했고, 주식 수가 네 배만 바뀐 것은 보지 않는다.
    put_shares(
        tmp_path,
        [
            (before, 2080, 29129064, 2080000),
            (after, 2080000, 29129, 2080000),
            (date(2023, 7, 21), 2000000, 116516, 2000000),
        ],
    )
    assert check_backfill(None, tmp_path).problems == {}


def test_share_change_with_steady_price_is_not_listed(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    # ETF 설정처럼 주식 수가 열 배가 되어도 가격이 그대로이면 병합이 아니다.
    days = [date(2023, 7, 19), date(2023, 7, 20), date(2023, 7, 21)]
    # 주식 수와 같은 방향으로 가격이 움직인 것(셋째 날)도 세지 않는다.
    put_shares(
        tmp_path,
        [
            (days[0], 10000, 1000, 10000),
            (days[1], 10100, 10000, 10100),
            (days[2], 20000, 100000, 20000),
        ],
    )
    assert check_backfill(None, tmp_path).problems == {}


def test_share_changes_are_listed_by_size(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    before, after = date(2023, 7, 19), date(2023, 7, 20)
    other = Instrument(market=KR, symbol="000009", asset_class=AssetClass.STOCK)
    # A는 여섯 배, 000009는 오백 배 병합인데 수정주가에 빠졌다.
    rows = {A: ((1000, 60000), (6000, 10000)), other: ((100, 500000), (50000, 1000))}
    for index, day in enumerate((before, after)):
        RawDailyBarStore(tmp_path).replace_day(
            KR,
            day,
            [bar(item, day, Decimal(value[index][0])) for item, value in rows.items()],
            listed_shares={item: value[index][1] for item, value in rows.items()},
        )
    AdjustedDailyBarStore(tmp_path).replace(
        KR,
        {
            item: [
                AdjustedDay(day=day, bar=bar(item, day, Decimal(value[index][0])))
                for index, day in enumerate((before, after))
            ]
            for item, value in rows.items()
        },
    )
    listed = check_backfill(None, tmp_path).problems["unadjusted_share_change"]
    assert [item.split()[0] for item in listed] == ["000009", "000001"]


def files_under(folder: Path) -> dict[str, bytes]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != ".lock"
    }


def test_merge_stops_before_writing_when_many_seams_break(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""

    def rebase(raw: Prices, adjusted: Prices, calendar: set[date]) -> None:
        adjusted[A] = {day: Decimal(150) for day in adjusted[A]}

    source, target = build(tmp_path, rebase)
    before = files_under(target)
    # 견준 두 종목 가운데 하나(1%를 넘음)가 어긋났다.
    with pytest.raises(StorageError, match="break at 2020-01-02"):
        merge_backfill(source, target)
    assert files_under(target) == before


def test_merge_drops_rows_moved_before_an_exclusion(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기"""
    source, target = tmp_path / "copy", tmp_path / "real"
    put_seams(source, SEAMS)
    # 앞선 합치기가 002380의 2020년 앞을 이미 옮겼다.
    put_seams(target, {symbol: SEAMS[symbol] for symbol in ("002380", "096300")})
    BackfillStatusLog(source).write(KR, BackfillStatus(first_day=FIRST, survivors_only=True))
    merged = merge_backfill(source, target)
    assert merged.excluded_symbols == ("002380",) and merged.dropped_symbols == ("002380",)
    ranges = {item.symbol: first for item, (first, _) in RawDailyBarStore(target).listed_ranges(KR).items()}
    assert ranges["002380"] == NEW and ranges["096300"] == date(2019, 12, 30)
    firsts = {item.symbol: first for item, first in AdjustedDailyBarStore(target).first_days(KR).items()}
    assert firsts["002380"] == NEW and firsts["096300"] == date(2019, 12, 30)
    assert merge_backfill(source, target).dropped_symbols == ()


def test_basis_changed_in_the_real_folder_is_counted(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = build(tmp_path)
    # 진짜 폴더의 A는 그사이 배당락으로 수정 기준이 바뀌었다.
    AdjustedDailyBarStore(target).replace(
        KR, {A: [AdjustedDay(day=NEW, bar=bar(A, NEW, Decimal(110)))]}
    )
    result = check_backfill(source, target)
    assert result.problems["adjusted_basis_differs"] == ("000001",)
    assert result.blocking == ()
    assert merge_backfill(source, target).mismatched_symbols == ("000001",)


def test_check_fails_on_a_copy_without_backfilled_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검"""
    source, target = tmp_path / "copy", tmp_path / "real"
    seed_2020(source)
    seed_2020(target)
    with pytest.raises(StorageError, match="no backfilled data"):
        check_backfill(source, target)
    code, summary = run(["check", "--source-dir", str(source), "--data-dir", str(target)], capsys)
    assert code == 2 and "no backfilled data" in str(summary["error"])
