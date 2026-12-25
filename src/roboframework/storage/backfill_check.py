"""채우기를 마친 사본 폴더를 진짜 폴더에 합치기 전에 읽기만 하며 점검한다.

@doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
"""

import hashlib
import os
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from roboframework.market import Market
from roboframework.storage.backfill import (
    BackfillProgressLog,
    BackfillState,
    BackfillStatusLog,
    DelistedList,
    SymbolProgress,
    adjusted_basis_differences,
)
from roboframework.storage.daily_bars import LISTED_SHARES_FROM_YEAR
from roboframework.storage.files import StorageError, market_folder
from roboframework.storage.reference_data import IndexCloseStore

# 합치기를 막는 문제. 요약의 blocking도 이 차례다.
# @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
BLOCKING = (
    "no_status",
    "unfinished",
    "no_calendar",
    "days_off_calendar",
    "missing_trading_days",
    "day_mismatch",
    "seam_mismatch",
)
# 가격제한폭(±30%)의 상하한가가 호가 단위로 30%를 조금 넘는 것까지 정상으로 본다.
# @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
JUMP_LIMIT = 0.31
_MOVE = 0.30
# @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
SEAM_TOLERANCE = 0.005
# @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
PROBLEM_LIMIT = 50
# 이음매가 어긋난 종목이 견준 종목의 이 몫을 넘을 때만 합치기를 막는다.
# 합치기(16.12)도 같은 상수로 쓰기 전에 멈춘다.
# @doc: knowledge/semantic/design/Data.md#1612-사본에서-합치기
SEAM_BLOCKING_SHARE = 0.01
_SHARE_CHANGE = 5
_EMPTY_SHARE = 0.5
_EMPTY_MIN_ROWS = 20
_LIQUIDATION_BARS = 10
_LONG_HALT_DAYS = 31
_SEAM_SPAN_END = date(LISTED_SHARES_FROM_YEAR, 1, 31)
_LIVE_DAY = date(LISTED_SHARES_FROM_YEAR, 1, 2)
_LAST_BACKFILL_DAY = date(LISTED_SHARES_FROM_YEAR - 1, 12, 31)
_KINDS = ("daily_raw", "daily_adjusted")
_INDEX = "KOSPI"
_EPOCH = date(1970, 1, 1)
_US_PER_DAY = 86_400_000_000
_KR_OFFSET_US = 9 * 3_600_000_000


@dataclass(frozen=True, slots=True, kw_only=True)
class YearCount:
    """한 해의 거래일과 종목 수.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """

    weekdays: int
    trading_days: int
    closed_weekdays: int
    raw_days: int
    adjusted_days: int
    raw_symbols: int
    adjusted_symbols: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BackfillCheck:
    """점검 결과.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """

    blocking: tuple[str, ...]
    status: dict[str, object] | None
    per_year: dict[int, YearCount]
    counts: dict[str, int]
    problems: dict[str, tuple[str, ...]]
    seam_checked: int = 0
    seam_max_deviation: float | None = None
    later_files: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(slots=True)
class _Bars:
    """종목·날 순서로 늘어놓은 봉. 날은 1970-01-01부터 센 시장 날짜이고 빈 봉의 종가는 None이다."""

    symbols: list[str]
    days: list[int]
    close: list[float | None]
    ex_code: list[str | None] | None
    shares: list[int | None] | None = None

    def groups(self) -> Iterator[tuple[str, int, int]]:
        """(종목, 시작, 끝) 구간을 종목 순서로 낸다."""
        begin = 0
        count = len(self.symbols)
        while begin < count:
            symbol = self.symbols[begin]
            end = begin + 1
            while end < count and self.symbols[end] == symbol:
                end += 1
            yield symbol, begin, end
            begin = end


class _Problems:
    def __init__(self) -> None:
        self.items: dict[str, list[str]] = {}
        self.counts: dict[str, int] = {}

    def add(self, name: str, item: str) -> None:
        self.count(name)
        found = self.items.setdefault(name, [])
        if len(found) < PROBLEM_LIMIT:
            found.append(item)

    def count(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1


def check_backfill(
    source_dir: str | os.PathLike[str] | None,
    target_dir: str | os.PathLike[str],
    market: Market = Market.KR,
) -> BackfillCheck:
    """사본 폴더(source_dir)의 채운 자료와 진짜 폴더의 상장주식수를 점검한다. 어느 폴더에도 쓰지 않는다.

    source_dir가 None이면 진짜 폴더의 상장주식수 검사만 한다.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """
    target = Path(target_dir)
    if not target.is_dir():
        raise StorageError(f"{target} is not a folder")
    problems = _Problems()
    _check_shares(problems, target, market)
    if source_dir is None:
        return BackfillCheck(
            blocking=(),
            status=None,
            per_year={},
            counts=dict(sorted(problems.counts.items())),
            problems={name: tuple(items) for name, items in sorted(problems.items.items())},
        )
    source = Path(source_dir)
    if not source.is_dir():
        raise StorageError(f"{source} is not a folder")
    raw, adjusted, raw_2020, adjusted_2020 = _source_bars(source, market)

    status = BackfillStatusLog(source).read(market)
    has_stocks = bool(raw.days or adjusted.days)
    calendar = set(IndexCloseStore(source).read(market, _INDEX, date(1990, 1, 1), _LAST_BACKFILL_DAY))
    if not has_stocks and not calendar:
        # 경로를 잘못 주었거나 채우기를 돌리지 않았다. 합치기도 거부한다.
        raise StorageError(f"{source} has no backfilled data before {LISTED_SHARES_FROM_YEAR}")
    if has_stocks and status is None:
        problems.add("no_status", "status.json is missing")
    first_day = status.first_day if status is not None else _first_of(raw)

    records = BackfillProgressLog(source).read_symbols(market)
    listed = DelistedList(source).read(market)
    delisted = {entry.symbol: entry.delisted_on for entry in listed.entries} if listed else {}
    _check_progress(problems, raw_2020, records, delisted, first_day)

    if has_stocks and not calendar:
        problems.add(
            "no_calendar",
            f"{_INDEX} closes before {LISTED_SHARES_FROM_YEAR} are missing in {source}; run "
            f"`python -m roboframework.collector.backfill indexes --data-dir {source} "
            "--token-path <token file>` first",
        )
    per_year = _per_year(raw, adjusted, calendar, first_day)
    if calendar:
        _check_calendar(problems, raw, calendar, first_day)

    unchecked = {
        symbol for symbol, record in records.items() if record.state is BackfillState.UNCHECKED
    }
    adjusted_by_symbol = {symbol: (begin, end) for symbol, begin, end in adjusted.groups()}
    raw_by_symbol = {symbol: (begin, end) for symbol, begin, end in raw.groups()}
    _check_empty(problems, raw, raw_by_symbol)
    _check_days(problems, raw, adjusted, raw_by_symbol, adjusted_by_symbol, unchecked)
    _check_jumps(problems, raw, adjusted, raw_by_symbol, adjusted_by_symbol, set(delisted))
    seams = _seams(raw, adjusted, raw_by_symbol, adjusted_by_symbol, raw_2020, adjusted_2020)
    checked, mismatched = len(seams), [seam for seam in seams if seam.mismatched]
    deviation = max((seam.deviation for seam in seams), default=None)
    for seam in mismatched:
        problems.add("seam_mismatch", seam.describe())
    for symbol in sorted(unchecked):
        problems.add("unchecked", symbol)
    # 합치기가 기준이 달라 옮기지 않고 UNCHECKED로 적을 종목(16.12의 3).
    skipped = {seam.symbol for seam in mismatched}
    candidates = [symbol for symbol in adjusted_by_symbol if symbol not in skipped]
    for symbol in adjusted_basis_differences(source, target, candidates, market):
        problems.add("adjusted_basis_differs", symbol)
    later = _later_files(source, target, market)
    for name in later["different"] + later["only_source"] + later["only_target"]:
        problems.add("later_files_differ", name)

    # 이음매는 몇 종목뿐이면 알리기만 한다. 합치기가 그 종목의 2020년 앞을 옮기지 않는다.
    seam_blocks = _seam_blocks(checked, len(mismatched))
    return BackfillCheck(
        blocking=tuple(
            name
            for name in BLOCKING
            if problems.counts.get(name) and (name != "seam_mismatch" or seam_blocks)
        ),
        status=None
        if status is None
        else {
            "first_day": status.first_day.isoformat(),
            "survivors_only": status.survivors_only,
            "delisted_partial": status.delisted_partial,
        },
        per_year=per_year,
        counts=dict(sorted(problems.counts.items())),
        problems={name: tuple(items) for name, items in sorted(problems.items.items())},
        seam_checked=checked,
        seam_max_deviation=None if deviation is None else round(deviation, 6),
        later_files={key: tuple(value) for key, value in later.items()},
    )


def _source_bars(source: Path, market: Market) -> tuple[_Bars, _Bars, _Bars, _Bars]:
    """사본의 2020년 앞 원주가·수정주가와 2020년 첫 달의 원주가·수정주가."""
    raw_folder = market_folder(source, "daily_raw", market)
    adjusted_folder = market_folder(source, "daily_adjusted", market)

    def early(year: int) -> bool:
        return year < LISTED_SHARES_FROM_YEAR

    def first(year: int) -> bool:
        return year == LISTED_SHARES_FROM_YEAR

    last = _ordinal(_SEAM_SPAN_END)
    return (
        _bars(raw_folder, years=early),
        _bars(adjusted_folder, years=early, ex_code=True),
        _bars(raw_folder, years=first, last_day=last),
        _bars(adjusted_folder, years=first, ex_code=True, last_day=last),
    )


def _bars(
    folder: Path,
    *,
    years: Callable[[int], bool],
    ex_code: bool = False,
    shares: bool = False,
    last_day: int | None = None,
) -> _Bars:
    """years가 참인 해 파일들을 종목·날 순서로 읽는다."""
    columns = [
        "symbol",
        "start",
        "close",
        *(["ex_code"] if ex_code else []),
        *(["listed_shares"] if shares else []),
    ]
    tables = [
        _read(path, columns)
        for path in sorted(folder.glob("[0-9][0-9][0-9][0-9].parquet"))
        if years(int(path.stem))
    ]
    if not tables:
        return _Bars([], [], [], [] if ex_code else None, [] if shares else None)
    table = pa.concat_tables(tables)
    micros = pc.cast(table["start"], pa.int64())
    days = pc.divide(pc.add(micros, _KR_OFFSET_US), _US_PER_DAY)
    table = table.append_column("day", days)
    if last_day is not None:
        table = table.filter(pc.less_equal(table["day"], last_day))
    table = table.sort_by([("symbol", "ascending"), ("day", "ascending")])
    return _Bars(
        symbols=table["symbol"].to_pylist(),
        days=table["day"].to_pylist(),
        close=pc.cast(table["close"], pa.float64()).to_pylist(),
        ex_code=table["ex_code"].to_pylist() if ex_code else None,
        shares=table["listed_shares"].to_pylist() if shares else None,
    )


def _read(path: Path, columns: list[str]) -> pa.Table:
    try:
        table = pq.read_table(path, columns=columns)
    except (OSError, pa.ArrowException) as error:
        raise StorageError(f"cannot read {path}: {error}") from error
    # 상장주식수의 null 여부가 해마다 달라도 읽는 열의 모양은 같게 한다.
    return table.cast(pa.schema([table.schema.field(name).with_nullable(True) for name in columns]))


def _ordinal(day: date) -> int:
    return (day - _EPOCH).days


def _date(number: int) -> date:
    return _EPOCH + timedelta(days=number)


def _first_of(bars: _Bars) -> date:
    return _date(min(bars.days)) if bars.days else _LIVE_DAY


def _check_progress(
    problems: _Problems,
    raw_2020: _Bars,
    records: Mapping[str, SymbolProgress],
    delisted: Mapping[str, date],
    first_day: date,
) -> None:
    live_day = _ordinal(_LIVE_DAY)
    live = {symbol for symbol, day in zip(raw_2020.symbols, raw_2020.days, strict=True) if day == live_day}
    if not live:
        return
    wanted = set(live) | {
        symbol
        for symbol, delisted_on in delisted.items()
        if first_day <= delisted_on < _LIVE_DAY and symbol not in live
    }
    for symbol in sorted(wanted):
        record = records.get(symbol)
        if record is None or record.first_day > first_day:
            problems.add("unfinished", symbol)


def _per_year(
    raw: _Bars, adjusted: _Bars, calendar: set[date], first_day: date
) -> dict[int, YearCount]:
    raw_days, adjusted_days = _by_year(raw), _by_year(adjusted)
    years = raw_days.keys() | adjusted_days.keys() | {day.year for day in calendar if day >= first_day}
    result: dict[int, YearCount] = {}
    for year in sorted(years):
        start, end = max(date(year, 1, 1), first_day), date(year, 12, 31)
        weekdays = sum(
            1 for offset in range((end - start).days + 1) if (start + timedelta(offset)).weekday() < 5
        )
        trading = sum(1 for day in calendar if start <= day <= end)
        raw_year = raw_days.get(year, (set(), set()))
        adjusted_year = adjusted_days.get(year, (set(), set()))
        result[year] = YearCount(
            weekdays=weekdays,
            trading_days=trading,
            closed_weekdays=weekdays - trading,
            raw_days=len(raw_year[0]),
            adjusted_days=len(adjusted_year[0]),
            raw_symbols=len(raw_year[1]),
            adjusted_symbols=len(adjusted_year[1]),
        )
    return result


def _by_year(bars: _Bars) -> dict[int, tuple[set[int], set[str]]]:
    """해마다 봉 줄이 있는 날과 종목."""
    year_of = {day: _date(day).year for day in set(bars.days)}
    years: dict[int, tuple[set[int], set[str]]] = {}
    for day, year in year_of.items():
        years.setdefault(year, (set(), set()))[0].add(day)
    for symbol, begin, end in bars.groups():
        for year in {year_of[day] for day in bars.days[begin:end]}:
            years[year][1].add(symbol)
    return years


def _check_calendar(problems: _Problems, raw: _Bars, calendar: set[date], first_day: date) -> None:
    stored = {_date(day) for day in set(raw.days)}
    for day in sorted(stored - calendar):
        problems.add("days_off_calendar", day.isoformat())
    if not stored:
        return
    for day in sorted(day for day in calendar - stored if day >= first_day):
        problems.add("missing_trading_days", day.isoformat())


def _check_empty(problems: _Problems, raw: _Bars, groups: Mapping[str, tuple[int, int]]) -> None:
    for symbol, (begin, end) in groups.items():
        rows = end - begin
        blank = sum(1 for value in raw.close[begin:end] if value is None)
        if rows >= _EMPTY_MIN_ROWS and blank > rows * _EMPTY_SHARE:
            problems.add("mostly_empty", f"{symbol} empty {blank}/{rows}")


def _check_days(
    problems: _Problems,
    raw: _Bars,
    adjusted: _Bars,
    raw_groups: Mapping[str, tuple[int, int]],
    adjusted_groups: Mapping[str, tuple[int, int]],
    unchecked: set[str],
) -> None:
    for symbol in sorted(raw_groups.keys() | adjusted_groups.keys()):
        if symbol in unchecked:
            continue
        ours = _days_of(raw, raw_groups.get(symbol))
        theirs = _days_of(adjusted, adjusted_groups.get(symbol))
        if ours != theirs:
            problems.add(
                "day_mismatch",
                f"{symbol} raw_only {len(ours - theirs)} adjusted_only {len(theirs - ours)}",
            )


def _days_of(bars: _Bars, span: tuple[int, int] | None) -> set[int]:
    return set() if span is None else set(bars.days[span[0] : span[1]])


def _closes_of(bars: _Bars, span: tuple[int, int] | None) -> dict[int, float]:
    if span is None:
        return {}
    begin, end = span
    return {
        day: value
        for day, value in zip(bars.days[begin:end], bars.close[begin:end], strict=True)
        if value is not None
    }


def _check_jumps(
    problems: _Problems,
    raw: _Bars,
    adjusted: _Bars,
    raw_groups: Mapping[str, tuple[int, int]],
    adjusted_groups: Mapping[str, tuple[int, int]],
    delisted: set[str],
) -> None:
    for symbol in sorted(raw_groups):
        begin, end = raw_groups[symbol]
        traded = [
            (day, value)
            for day, value in zip(raw.days[begin:end], raw.close[begin:end], strict=True)
            if value is not None and value > 0
        ]
        adjusted_closes: dict[int, float] | None = None
        for index in range(1, len(traded)):
            (old_day, old), (day, new) = traded[index - 1], traded[index]
            change = new / old - 1
            if abs(change) <= _MOVE:
                continue
            if adjusted_closes is None:
                adjusted_closes = _closes_of(adjusted, adjusted_groups.get(symbol))
            before, after = adjusted_closes.get(old_day), adjusted_closes.get(day)
            moved_adjusted = None if not before or after is None else after / before - 1
            if (
                abs(change) <= JUMP_LIMIT
                and moved_adjusted is not None
                and abs(moved_adjusted) <= JUMP_LIMIT
            ):
                problems.count("jumps_price_limit")
            elif moved_adjusted is not None and abs(moved_adjusted) <= JUMP_LIMIT:
                problems.count("jumps_adjustment")
            elif symbol in delisted and len(traded) - index <= _LIQUIDATION_BARS:
                problems.count("jumps_liquidation")
            elif day - old_day > _LONG_HALT_DAYS:
                problems.count("jumps_long_halt")
            else:
                moved = "none" if not before or after is None else f"{after / before - 1:+.1%}"
                problems.add(
                    "unexplained_jumps",
                    f"{symbol} {_date(day).isoformat()} {change:+.1%} adjusted {moved}",
                )


@dataclass(frozen=True, slots=True)
class _Point:
    day: int
    raw: float
    adjusted: float
    ex_code: str | None

    @property
    def factor(self) -> float:
        return self.adjusted / self.raw


@dataclass(frozen=True, slots=True)
class _Seam:
    symbol: str
    old: _Point
    new: _Point

    @property
    def deviation(self) -> float:
        return abs(self.new.factor / self.old.factor - 1)

    @property
    def mismatched(self) -> bool:
        return self.deviation > _tolerance(self.old, self.new) and not self.new.ex_code

    def describe(self) -> str:
        return (
            f"{self.symbol} {_date(self.old.day).isoformat()}->{_date(self.new.day).isoformat()} "
            f"factor {self.old.factor:.6g}->{self.new.factor:.6g}"
        )


def _tolerance(*points: _Point) -> float:
    """0.5%와, 수정주가·원주가가 1원 다를 때 비율이 바뀌는 폭 가운데 가장 큰 것."""
    steps = [1 / value for point in points for value in (point.raw, point.adjusted) if value > 0]
    return max([SEAM_TOLERANCE, *steps])


@dataclass(frozen=True, slots=True)
class SeamResult:
    """사본의 2020-01-02 이음매를 견준 결과.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """

    checked: int
    mismatched: tuple[str, ...]

    @property
    def blocks(self) -> bool:
        """어긋난 종목이 견준 종목의 SEAM_BLOCKING_SHARE를 넘으면 참이다."""
        return _seam_blocks(self.checked, len(self.mismatched))


def _seam_blocks(checked: int, mismatched: int) -> bool:
    return mismatched > checked * SEAM_BLOCKING_SHARE


def seam_result(source_dir: str | os.PathLike[str], market: Market = Market.KR) -> SeamResult:
    """사본 폴더에서 2020-01-02를 잇는 곳의 수정주가 비율을 견준다.

    @doc: knowledge/semantic/design/Data.md#1613-합치기-전-점검
    """
    raw, adjusted, raw_2020, adjusted_2020 = _source_bars(Path(source_dir), market)
    raw_groups = {symbol: (begin, end) for symbol, begin, end in raw.groups()}
    adjusted_groups = {symbol: (begin, end) for symbol, begin, end in adjusted.groups()}
    seams = _seams(raw, adjusted, raw_groups, adjusted_groups, raw_2020, adjusted_2020)
    return SeamResult(len(seams), tuple(seam.symbol for seam in seams if seam.mismatched))


def _seams(
    raw: _Bars,
    adjusted: _Bars,
    raw_groups: Mapping[str, tuple[int, int]],
    adjusted_groups: Mapping[str, tuple[int, int]],
    raw_2020: _Bars,
    adjusted_2020: _Bars,
) -> list[_Seam]:
    late_raw = {symbol: (begin, end) for symbol, begin, end in raw_2020.groups()}
    late_adjusted = {symbol: (begin, end) for symbol, begin, end in adjusted_2020.groups()}
    seams = []
    symbols = raw_groups.keys() & adjusted_groups.keys() & late_raw.keys() & late_adjusted.keys()
    for symbol in sorted(symbols):
        old = _point(raw, adjusted, raw_groups[symbol], adjusted_groups[symbol], last=True)
        new = _point(raw_2020, adjusted_2020, late_raw[symbol], late_adjusted[symbol], last=False)
        if old is not None and new is not None:
            seams.append(_Seam(symbol, old, new))
    return seams


def _point(
    raw: _Bars,
    adjusted: _Bars,
    raw_span: tuple[int, int],
    adjusted_span: tuple[int, int],
    *,
    last: bool,
) -> _Point | None:
    """원주가와 수정주가의 종가가 모두 있는 마지막(또는 첫) 날."""
    raw_closes = _closes_of(raw, raw_span)
    begin, end = adjusted_span
    indexes = range(end - 1, begin - 1, -1) if last else range(begin, end)
    for index in indexes:
        day, value = adjusted.days[index], adjusted.close[index]
        base = raw_closes.get(day)
        if value is None or not base or not value:
            continue
        ex_code = None if adjusted.ex_code is None else adjusted.ex_code[index]
        return _Point(day, base, value, ex_code)
    return None


def _check_shares(problems: _Problems, folder: Path, market: Market) -> None:
    """상장주식수가 다섯 배 넘게 바뀌었는데 수정주가 ÷ 원주가 비율이 그대로인 곳을 찾는다."""

    def late(year: int) -> bool:
        return year >= LISTED_SHARES_FROM_YEAR

    raw = _bars(market_folder(folder, "daily_raw", market), years=late, shares=True)
    adjusted = _bars(market_folder(folder, "daily_adjusted", market), years=late)
    assert raw.shares is not None
    adjusted_groups = {symbol: (begin, end) for symbol, begin, end in adjusted.groups()}
    found: list[tuple[float, str]] = []
    for symbol, begin, end in raw.groups():
        rows = [
            (raw.days[index], raw.close[index], raw.shares[index])
            for index in range(begin, end)
            if raw.close[index] and raw.shares[index]
        ]
        adjusted_closes: dict[int, float] | None = None
        for index in range(1, len(rows)):
            (old_day, old_close, old_shares), (day, close, shares) = rows[index - 1], rows[index]
            ratio = shares / old_shares  # type: ignore[operator]
            if 1 / _SHARE_CHANGE <= ratio <= _SHARE_CHANGE:
                continue
            # ETF의 설정·환매와 유상증자는 가격이 그대로다. 병합·감자는 가격이 반대로 움직인다.
            moved = close / old_close - 1  # type: ignore[operator]
            if abs(moved) <= JUMP_LIMIT or (moved > 0) == (ratio > 1):
                continue
            if adjusted_closes is None:
                adjusted_closes = _closes_of(adjusted, adjusted_groups.get(symbol))
            old_adjusted, new_adjusted = adjusted_closes.get(old_day), adjusted_closes.get(day)
            if not old_adjusted or not new_adjusted:
                continue
            old = _Point(old_day, old_close, old_adjusted, None)  # type: ignore[arg-type]
            new = _Point(day, close, new_adjusted, None)  # type: ignore[arg-type]
            if abs(new.factor / old.factor - 1) <= _tolerance(old, new):
                found.append(
                    (
                        max(ratio, 1 / ratio),
                        (
                            f"{symbol} {_date(old_day).isoformat()}->{_date(day).isoformat()} "
                            f"shares {old_shares}->{shares} close {old_close:g}->{close:g} "
                            f"adjusted {old_adjusted:g}->{new_adjusted:g}"
                        ),
                    )
                )
    # 앞의 50건만 보이므로 주식 수가 가장 크게 바뀐 것부터 적는다.
    for _, item in sorted(found, key=lambda pair: (-pair[0], pair[1])):
        problems.add("unadjusted_share_change", item)


def _later_files(source: Path, target: Path, market: Market) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"same": [], "different": [], "only_source": [], "only_target": []}
    for kind in _KINDS:
        ours = _year_files(market_folder(source, kind, market))
        theirs = _year_files(market_folder(target, kind, market))
        for year in sorted(ours.keys() | theirs.keys()):
            name = f"{kind}/{year}"
            if year not in theirs:
                result["only_source"].append(name)
            elif year not in ours:
                result["only_target"].append(name)
            elif _digest(ours[year]) == _digest(theirs[year]):
                result["same"].append(name)
            else:
                result["different"].append(name)
    return result


def _year_files(folder: Path) -> dict[int, Path]:
    return {
        int(path.stem): path
        for path in folder.glob("[0-9][0-9][0-9][0-9].parquet")
        if int(path.stem) >= LISTED_SHARES_FROM_YEAR
    }


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
