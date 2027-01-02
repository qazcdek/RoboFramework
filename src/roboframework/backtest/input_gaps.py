"""시세 밖의 입력마다 기본 종목군에서 값이 빈 비율과 그 까닭을 잰다. 앞으로의 수익률은 계산하지 않는다.

@doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
"""

import os
import statistics
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import batched, groupby

from roboframework.features import FEATURE_WINDOW
from roboframework.features.formula_text import BLOCKED_INPUTS, EXTERNAL_INPUTS
from roboframework.market import Market
from roboframework.storage.flows import FLOW_FIRST_DAY, FlowDataset, FlowProgressLog, FlowStore

from .base_universe import find_base_universes
from .external import EXTERNAL_COLUMNS, MAX_DELAY, require_stored_external
from .market_data import PastMarketData, require_day
from .runner import _UniverseMarketData
from .stored_data import _FIRST_DAY, EarlyData, StoredDailyMarketData, check_early_days, stored_trading_days

# 재는 입력: 막은 것(공매도)을 뺀 시세 밖의 입력. 이름순이다.
# @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
MEASURED_INPUTS = tuple(sorted(EXTERNAL_INPUTS.keys() - BLOCKED_INPUTS.keys()))

_MARKET = Market.KR
# 까닭을 찾을 때 한 번에 읽는 종목 수.
_BATCH = 50


class GapReason(StrEnum):
    """값이 빈 까닭. 위에서부터 먼저 맞는 것 하나다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """

    BEFORE_START = "before_start"
    HALTED = "halted"
    LATE = "late"
    EMPTY_VALUE = "empty_value"
    NOT_COLLECTED = "not_collected"
    NO_ROW_EVER = "no_row_ever"
    MISSING_DAY = "missing_day"


@dataclass(frozen=True, slots=True, kw_only=True)
class GapShare:
    """날마다 잰 빈 비율의 평균과, 까닭마다의 몫. 까닭의 몫을 더하면 비율이다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """

    share: float
    reasons: Mapping[GapReason, float]


@dataclass(frozen=True, slots=True, kw_only=True)
class InputGap:
    """입력 하나의 기간, 해, 날마다의 빈 비율과, 자료에 줄이 한 번도 없던 종목.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """

    total: GapShare
    years: Mapping[int, GapShare]
    days: Mapping[date, float]
    without_any_row: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class InputGaps:
    """잰 날과 종목군의 크기, 입력마다의 빈 비율. 종목군이 없던 날은 재지 않고 따로 적는다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """

    universe_sizes: Mapping[date, int]
    days_without_universe: tuple[date, ...]
    inputs: Mapping[str, InputGap]
    early_data: EarlyData | None
    # 증권그룹을 몰라 시세에서 빠진 주식. 종목군에 들 수 없어 비율에도 없다.
    unknown_groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Blank:
    """값이 빈 자리 하나: 쓰는 날, 종목, 기준일."""

    day: date
    symbol: str
    base: date


def measure_input_gaps(
    data_dir: str | os.PathLike[str],
    start: date,
    end: date,
    *,
    inputs: Sequence[str] = MEASURED_INPUTS,
    accept_survivors_only: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> InputGaps:
    """start부터 end까지 거래일마다 기본 종목군에서 입력이 빈 비율을 잰다. 저장된 자료를 읽기만 한다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    if require_day(start, "start") > require_day(end, "end"):
        raise ValueError(f"start {start} must not be after end {end}")
    names = tuple(sorted(set(inputs)))
    if not names:
        raise ValueError("inputs must have at least one name")
    require_stored_external(data_dir, names)
    tell = on_progress or (lambda _: None)
    data, days = _open(data_dir, start, end, accept_survivors_only)
    tell(f"loaded the prices; measuring {len(days)} days")
    sizes: dict[date, int] = {}
    empty: list[date] = []
    reasons: dict[str, dict[date, Counter[GapReason]]] = {name: {} for name in names}
    unread: dict[str, list[_Blank]] = {name: [] for name in names}
    for year, group in groupby(days, key=lambda day: day.year):
        chunk = list(group)
        universes = find_base_universes(PastMarketData(data, days[-1]), chunk)
        empty += [day for day in chunk if not universes[day]]
        chunk = [day for day in chunk if universes[day]]
        if not chunk:
            tell(f"{year}: no universe on any day")
            continue
        sizes |= {day: len(universes[day]) for day in chunk}
        # 종목군에 든 적이 있는 종목만 읽는다. 날의 목록은 기간 끝까지라 판을 고르는 시각이 검사와 같다.
        members = frozenset().union(*(universes[day] for day in chunk))
        past = PastMarketData(PastMarketData(_UniverseMarketData(data, members), days[-1]), chunk[-1])
        calendar = past.trading_days()
        positions = {day: calendar.index(day) for day in chunk}
        for name in names:
            delay = EXTERNAL_COLUMNS[name].delay
            series = past.daily_series(len(calendar) - max(positions[chunk[0]] - MAX_DELAY, 0), external=[name])
            values = {
                item: dict(zip(one.days, zip(one.closes, one.external[0][1], strict=True), strict=True))
                for item, one in series.items()
            }
            for day, position in positions.items():
                found = reasons[name][day] = Counter()
                for item in universes[day]:
                    if values[item][day][1] is not None:
                        continue
                    base = calendar[position - delay] if position >= delay else None
                    if base is None or base < FLOW_FIRST_DAY:
                        found[GapReason.BEFORE_START] += 1
                    elif values[item].get(base, (None, None))[0] is None:
                        found[GapReason.HALTED] += 1
                    else:
                        unread[name].append(_Blank(day, item.symbol, base))
            tell(f"{year}: {name}")
    if not sizes:
        raise ValueError(f"no day from {days[0]} to {days[-1]} has a universe; the prices before it are too short")
    never = _find_reasons(data_dir, unread, reasons, tell)
    return InputGaps(
        universe_sizes=sizes,
        days_without_universe=tuple(empty),
        inputs={name: _summary(reasons[name], sizes, never[name]) for name in names},
        early_data=data.early_data,
        unknown_groups=tuple(sorted(item.symbol for item in data.unknown_groups)),
    )


def _open(
    data_dir: str | os.PathLike[str], start: date, end: date, accept_survivors_only: bool
) -> tuple[StoredDailyMarketData, list[date]]:
    """기간 앞의 창까지 연 시세와 기간의 거래일. 2020년부터의 기간은 검사처럼 그 앞을 읽지 않는다."""
    is_early = start < _FIRST_DAY
    floor = _FIRST_DAY
    if is_early:
        floor = check_early_days(data_dir, start, accept_survivors_only=accept_survivors_only).backfill_first_day
    stored = stored_trading_days(data_dir, start=floor, end=end)
    position = bisect_left(stored, start)
    if position == len(stored):
        raise ValueError(f"no prices are stored from {start} to {end}")
    first = stored[max(position - (FEATURE_WINDOW - 1 + MAX_DELAY), 0)]
    data = StoredDailyMarketData(
        data_dir, start=first, end=end, early_days=is_early, accept_survivors_only=accept_survivors_only
    )
    return data, list(stored[position:])


def _find_reasons(
    data_dir: str | os.PathLike[str],
    unread: Mapping[str, Sequence[_Blank]],
    reasons: Mapping[str, Mapping[date, Counter[GapReason]]],
    tell: Callable[[str], None],
) -> dict[str, tuple[str, ...]]:
    """거래가 있던 기준일의 빈 자리마다 자료의 줄을 보고 까닭을 센다. 입력마다 줄이 한 번도 없던 종목을 준다."""
    store, log = FlowStore(data_dir), FlowProgressLog(data_dir)
    never: dict[str, set[str]] = {name: set() for name in unread}
    datasets: dict[FlowDataset, list[str]] = {}
    for name in unread:
        datasets.setdefault(EXTERNAL_COLUMNS[name].dataset, []).append(name)
    for dataset, names in datasets.items():
        progress = log.read(_MARKET, dataset)
        columns = sorted({EXTERNAL_COLUMNS[name].column for name in names})
        blanks: dict[str, list[tuple[str, _Blank]]] = {}
        for name in names:
            for blank in unread[name]:
                blanks.setdefault(blank.symbol, []).append((name, blank))
        tell(f"{dataset}: looking up why {sum(map(len, blanks.values()))} values are empty")
        for symbols in batched(sorted(blanks), _BATCH):
            table = store.read_table(_MARKET, dataset, symbols=symbols, columns=columns)
            values = [table[column].to_pylist() for column in columns]
            rows: dict[str, dict[date, dict[str, object]]] = {}
            for symbol, day, *found in zip(table["symbol"].to_pylist(), table["day"].to_pylist(), *values, strict=True):
                rows.setdefault(symbol, {})[day] = dict(zip(columns, found, strict=True))
            for symbol in symbols:
                own = rows.get(symbol, {})
                coverage = progress.coverage(symbol)
                for name, blank in blanks[symbol]:
                    if blank.base in own:
                        has_value = own[blank.base][EXTERNAL_COLUMNS[name].column] is not None
                        reason = GapReason.LATE if has_value else GapReason.EMPTY_VALUE
                    elif coverage is None or not coverage.covers(blank.base):
                        reason = GapReason.NOT_COLLECTED
                    elif not own:
                        reason = GapReason.NO_ROW_EVER
                        never[name].add(symbol)
                    else:
                        reason = GapReason.MISSING_DAY
                    reasons[name][blank.day][reason] += 1
    return {name: tuple(sorted(symbols)) for name, symbols in never.items()}


def _summary(
    found: Mapping[date, Counter[GapReason]], sizes: Mapping[date, int], never: tuple[str, ...]
) -> InputGap:
    def average(days: Iterable[date]) -> GapShare:
        days = list(days)
        return GapShare(
            share=statistics.fmean(found[day].total() / sizes[day] for day in days),
            reasons={reason: statistics.fmean(found[day][reason] / sizes[day] for day in days) for reason in GapReason},
        )

    return InputGap(
        total=average(found),
        years={year: average(days) for year, days in groupby(found, key=lambda day: day.year)},
        days={day: count.total() / sizes[day] for day, count in found.items()},
        without_any_row=never,
    )
