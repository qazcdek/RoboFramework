"""2016년부터 2019년 끝까지의 지수·금리와 종목 일봉을 한 번 채우는 수집기와 그 명령.

@doc: knowledge/semantic/design/Data.md#16-2016년부터-채우기
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import batched
from pathlib import Path
from typing import Protocol

from roboframework.collector.delisted_import import (
    DelistedImportError,
    read_delisted_download,
)
from roboframework.collector.failures import CollectionStopped, FailureGuard
from roboframework.market import Bar, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import KisDailyRecord
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    DailyBarError,
    FailureLog,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    StopLog,
    StopRecord,
    StorageError,
    check_adjusted_days,
)
from roboframework.storage.backfill import (
    BACKFILL_FIRST_DAY,
    BackfillProgressLog,
    BackfillState,
    BackfillStatus,
    BackfillStatusLog,
    DelistedCoverage,
    DelistedFile,
    DelistedList,
    SeriesProgress,
    SymbolProgress,
    merge_backfill,
)
from roboframework.storage.backfill_check import check_backfill
from roboframework.storage.daily_bars import LISTED_SHARES_FROM_YEAR

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
_LAST_DAY = date(LISTED_SHARES_FROM_YEAR - 1, 12, 31)
# 일봉 수집기가 받는 첫날. 그날의 원주가에 있는 종목만 앞쪽 시세가 있을 수 있다.
_LIVE_DAY = date(LISTED_SHARES_FROM_YEAR, 1, 2)
# 겹친 날을 찾으려고 2020-01-02부터 볼 기간. 거래정지가 길어도 대개 이 안에 거래가 있다.
_OVERLAP_SPAN = timedelta(days=31)
# 공급원이 한 번에 부르는 창과 같은 크기(Connectors 6.1.5, 6.1.11, 6.1.12).
_INDEX_WINDOW_DAYS = 50
_RATE_WINDOW_DAYS = 60
_STOCK_WINDOW_DAYS = 100
# 지수 창이 이보다 많은 평일을 담는데 비면 받음으로 적지 않는다. 2016~2019년의 가장 긴
# 휴장(2017-10-02~10-09)이 평일 6일이다.
_MAX_CLOSED_WEEKDAYS = 7
_INDEXES = frozenset({"KOSPI", "KOSPI200"})
_EXIT_FINISHED = 0
_EXIT_STOPPED = 1
_EXIT_UNABLE = 2
_EXIT_OUTSIDE = 3


class IndexHistorySource(Protocol):
    """KOSPI·KOSPI200 종가와 CD 91일 금리를 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일
    """

    def get_kospi_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 KOSPI 종가를 돌려준다."""

    def get_kospi200_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 코스피200 종가를 돌려준다."""

    def get_cd91_rates(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 CD 91일 금리를 값이 있는 날만 돌려준다."""


class StockHistorySource(Protocol):
    """종목마다 수정주가·원주가 일봉과 증권그룹을 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가
    """

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> Sequence[KisDailyRecord]:
        """start 이상 end 미만인 날의 수정주가를 날짜 순서로 돌려준다."""

    def get_raw_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> Sequence[KisDailyRecord]:
        """start 이상 end 미만인 날의 원주가를 날짜 순서로 돌려준다."""

    def get_security_group(self, instrument: Instrument) -> str:
        """증권그룹 두 글자를 돌려준다."""


@dataclass(frozen=True, slots=True)
class BackfillWindow:
    """수집 서비스와 매매를 비켜 채우기가 돌아도 되는 때(한국 시각).

    @doc: knowledge/semantic/design/Data.md#167-도는-때와-이어-받기
    """

    start: time = time(23)
    end: time = time(7)
    weekends: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.start, time) or not isinstance(self.end, time):
            raise TypeError("start and end must be time")
        if self.start == self.end:
            raise ValueError("start and end must differ")

    def allows(self, now: datetime) -> bool:
        """now에 돌아도 되면 참."""
        local = now.astimezone(_MARKET.timezone)
        if self.weekends and local.weekday() >= 5:
            return True
        clock = local.time()
        if self.start < self.end:
            return self.start <= clock < self.end
        return clock >= self.start or clock < self.end


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexBackfillResult:
    """지수와 금리 채우기의 결과.

    @doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일
    """

    added: dict[str, tuple[date, ...]] = field(default_factory=dict)
    finished: bool = False
    mismatched_days: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class StockBackfillResult:
    """종목 채우기의 결과.

    @doc: knowledge/semantic/design/Data.md#164-원주가와-수정주가
    """

    done: tuple[Instrument, ...] = ()
    empty: tuple[Instrument, ...] = ()
    unchecked: tuple[Instrument, ...] = ()
    failed: tuple[Instrument, ...] = ()
    finished: bool = False
    survivors_only: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class _Plan:
    instrument: Instrument
    last: date
    # 폐지 목록에서 온 종목이면 참. 겹쳐 보지 않고 증권그룹을 받는다.
    is_delisted: bool


@dataclass(slots=True)
class _Batch:
    raw: dict[Instrument, dict[date, Bar | None]] = field(default_factory=dict)
    adjusted: dict[Instrument, tuple[AdjustedDay, ...]] = field(default_factory=dict)
    # 쓰기 직전에 잠금 안에서 다시 견줄 2020년의 겹친 날.
    overlaps: dict[Instrument, AdjustedDay] = field(default_factory=dict)
    groups: dict[str, str] = field(default_factory=dict)
    progress: dict[str, SymbolProgress] = field(default_factory=dict)


class Backfiller:
    """2016년부터 2019년 끝까지를 2020년부터의 자료를 건드리지 않고 채운다.

    @doc: knowledge/semantic/design/Data.md#163-지수와-cd-91일
    """

    def __init__(
        self,
        *,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        first_day: date = BACKFILL_FIRST_DAY,
        window: BackfillWindow | None = None,
        flush_every: int = 100,
    ) -> None:
        if not isinstance(first_day, date) or isinstance(first_day, datetime):
            raise TypeError(f"first_day must be date, got {type(first_day).__name__}")
        if first_day > _LAST_DAY:
            raise ValueError(f"first_day must not be after {_LAST_DAY}, got {first_day}")
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        self._first_day = first_day
        self._window = window if window is not None else BackfillWindow()
        self._flush_every = flush_every
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._raw_bars = RawDailyBarStore(data_dir)
        self._adjusted_bars = AdjustedDailyBarStore(data_dir)
        self._groups = SecurityGroupStore(data_dir)
        self._index_closes = IndexCloseStore(data_dir)
        self._progress = BackfillProgressLog(data_dir)
        self._status = BackfillStatusLog(data_dir)
        self._delisted = DelistedList(data_dir)
        stops = StopLog(data_dir)
        failures = FailureLog(data_dir)

        def guard(name: str) -> FailureGuard:
            return FailureGuard(
                collector=name,
                stops=stops,
                clock=self._clock,
                sleep=sleep,
                on_stop=on_stop,
                failures=failures,
            )

        self._index_guard = guard("backfill_index")
        self._stock_guard = guard("backfill_stock")

    def backfill_indexes(self, source: IndexHistorySource) -> IndexBackfillResult:
        """KOSPI, KOSPI200 종가와 CD 91일 금리를 첫날부터 2019년 끝까지 채운다."""
        guard = self._index_guard
        guard.start()
        series = (
            ("KOSPI", source.get_kospi_closes, _INDEX_WINDOW_DAYS),
            ("KOSPI200", source.get_kospi200_closes, _INDEX_WINDOW_DAYS),
            ("CD91", source.get_cd91_rates, _RATE_WINDOW_DAYS),
        )
        added: dict[str, tuple[date, ...]] = {}
        finished = True
        for name, fetch, days in series:
            found, is_done = self._backfill_series(guard, name, fetch, days)
            added[name] = found
            if not is_done:
                finished = False
                break
        mismatched: tuple[date, ...] = ()
        if finished:
            guard.finish()
            mismatched = guard.storage(self._mismatched_index_days)
            if mismatched:
                _LOG.warning("KOSPI and KOSPI200 differ on %s", [d.isoformat() for d in mismatched])
        _LOG.info(
            "backfill_index added=%s finished=%s",
            {name: len(days) for name, days in added.items()},
            finished,
        )
        return IndexBackfillResult(added=added, finished=finished, mismatched_days=mismatched)

    def _mismatched_index_days(self) -> tuple[date, ...]:
        """한쪽 지수에만 있는 날을 돌려준다."""
        kospi = self._index_closes.read(_MARKET, "KOSPI", self._first_day, _LAST_DAY)
        kospi200 = self._index_closes.read(_MARKET, "KOSPI200", self._first_day, _LAST_DAY)
        return tuple(sorted(kospi.keys() ^ kospi200.keys()))

    def backfill_stocks(self, source: StockHistorySource) -> StockBackfillResult:
        """종목마다 원주가와 수정주가를 첫날부터 2019년 끝까지 채운다."""
        guard = self._stock_guard
        guard.start()
        if not self._window.allows(self._clock()):
            _LOG.info("backfill_stock is outside the window")
            return StockBackfillResult(survivors_only=self._survivors_only_now(guard))
        live = guard.storage(
            lambda: self._raw_bars.read_listed_shares(_MARKET, _LIVE_DAY, _LIVE_DAY)
        )
        if not live:
            raise ValueError(f"raw prices of {_LIVE_DAY} are needed to choose instruments")
        listed = guard.storage(lambda: self._delisted.read(_MARKET))
        plans = self._plan_stocks(guard, frozenset(live), listed)
        live_symbols = {item.symbol for item in live}
        delisted_symbols = {
            entry.symbol
            for entry in (listed.entries if listed is not None else ())
            if self._first_day <= entry.delisted_on < _LIVE_DAY
            and entry.symbol not in live_symbols
        }
        # 앞쪽 종목 자료를 한 줄이라도 쓰기 전에 표시를 둔다.
        marker = BackfillStatus(first_day=self._first_day, survivors_only=True)
        guard.storage(lambda: self._status.write(_MARKET, marker))
        done: list[Instrument] = []
        empty: list[Instrument] = []
        unchecked: list[Instrument] = []
        failed: list[Instrument] = []
        finished = True
        for plan_batch in batched(plans, self._flush_every):
            overlaps = guard.storage(lambda chosen=plan_batch: self._read_overlaps(chosen))
            batch = _Batch()
            try:
                for plan in plan_batch:
                    if not self._window.allows(self._clock()):
                        _LOG.info("backfill_stock reached the end of the window")
                        finished = False
                        break
                    try:
                        state = self._backfill_one(guard, source, plan, overlaps, batch)
                    except MarketDataError as error:
                        if error.kind is not FailureKind.NOT_READY:
                            failed.append(plan.instrument)
                        continue
                    {
                        BackfillState.DONE: done,
                        BackfillState.EMPTY: empty,
                        BackfillState.UNCHECKED: unchecked,
                    }[state].append(plan.instrument)
            finally:
                changed = self._flush(guard, batch)
            for instrument in sorted(changed, key=lambda item: item.symbol):
                done.remove(instrument)
                unchecked.append(instrument)
            if not finished:
                break
        finished = finished and not failed
        survivors_only = True
        # 2016~2019년을 다 덮지 못했을 수 있는 목록으로는 표시를 지우지 않는다.
        if finished and listed is not None and not listed.coverage.partial:
            records = guard.storage(lambda: self._progress.read_symbols(_MARKET))
            survivors_only = not all(
                symbol in records
                and records[symbol].state is not BackfillState.UNCHECKED
                and records[symbol].first_day <= self._first_day
                for symbol in delisted_symbols
            )
        if listed is not None:
            status = BackfillStatus(
                first_day=self._first_day,
                survivors_only=survivors_only,
                delisted_count=len(listed.entries),
                delisted_sha256=listed.sha256,
                first_delisted_on=listed.coverage.first_delisted_on,
                last_delisted_on=listed.coverage.last_delisted_on,
                delisted_partial=listed.coverage.partial,
            )
        else:
            status = BackfillStatus(first_day=self._first_day, survivors_only=True)
        guard.storage(lambda: self._status.write(_MARKET, status))
        if finished:
            guard.finish()
        result = StockBackfillResult(
            done=tuple(done),
            empty=tuple(empty),
            unchecked=tuple(unchecked),
            failed=tuple(failed),
            finished=finished,
            survivors_only=survivors_only,
        )
        _LOG.info(
            "backfill_stock done=%d empty=%d unchecked=%d failed=%d finished=%s",
            len(done),
            len(empty),
            len(unchecked),
            len(failed),
            finished,
        )
        return result

    def _backfill_series(
        self,
        guard: FailureGuard,
        name: str,
        fetch: Callable[[date, date], dict[date, Decimal]],
        window_days: int,
    ) -> tuple[tuple[date, ...], bool]:
        """이름 하나를 창마다 받아 저장하고 진행을 적는다. 도는 때가 끝나면 거짓을 돌려준다."""
        stored = guard.storage(lambda: self._progress.read_series(_MARKET)).get(name)
        if stored is None or stored.first_day > self._first_day:
            begin = self._first_day
        else:
            begin = stored.through + timedelta(days=1)
        first_day = self._first_day if stored is None else min(stored.first_day, self._first_day)
        added: list[date] = []
        windows = _windows(begin, _LAST_DAY, window_days)
        if name in _INDEXES and windows and _weekdays(*windows[-1]) <= _MAX_CLOSED_WEEKDAYS:
            # 짧은 마지막 창은 빈 답을 가려낼 수 없으므로, 받은 날과 겹치게 앞으로 넓힌다.
            last_start, last_end = windows[-1]
            wide = max(first_day, last_end - timedelta(days=window_days - 1))
            windows[-1] = (min(last_start, wide), last_end)
        for start, end in windows:
            if not self._window.allows(self._clock()):
                _LOG.info("backfill_index reached the end of the window at %s %s", name, start)
                return tuple(added), False
            inside = guard.call(
                lambda first=start, until=end: _closes_in(name, fetch, first, until),
                day=start,
                key=f"{name}:{start.isoformat()}",
            )
            progress = SeriesProgress(first_day=first_day, through=end)

            def write(found: dict[date, Decimal] = inside, record: SeriesProgress = progress) -> None:
                self._index_closes.update(_MARKET, name, found)
                self._progress.update_series(_MARKET, name, record)

            guard.storage(write, day=start, key=f"{name}:{start.isoformat()}")
            # 넓힌 마지막 창이 다시 준 날은 새로 저장한 날로 세지 않는다.
            added += sorted(day for day in inside if day >= begin and day not in added)
        return tuple(added), True

    def _plan_stocks(
        self, guard: FailureGuard, live: frozenset[Instrument], listed: DelistedFile | None
    ) -> list[_Plan]:
        """받을 종목을 고르고, 다시 받지 않아도 되는 종목을 뺀다."""
        records = guard.storage(lambda: self._progress.read_symbols(_MARKET))
        first_days = guard.storage(lambda: self._adjusted_bars.first_days(_MARKET))
        plans = [_Plan(instrument=item, last=_LAST_DAY, is_delisted=False) for item in live]
        live_symbols = {item.symbol for item in live}
        for entry in listed.entries if listed is not None else ():
            if not self._first_day <= entry.delisted_on < _LIVE_DAY:
                continue
            if entry.symbol in live_symbols:
                _LOG.warning(
                    "delisted %s is also listed on %s, it is ignored", entry.symbol, _LIVE_DAY
                )
                continue
            instrument = Instrument(
                market=_MARKET, symbol=entry.symbol, asset_class=entry.asset_class
            )
            last = min(entry.delisted_on, _LAST_DAY)
            plans.append(_Plan(instrument=instrument, last=last, is_delisted=True))
        wanted = [
            plan
            for plan in plans
            if _needs_backfill(
                records.get(plan.instrument.symbol),
                first_days.get(plan.instrument),
                self._first_day,
            )
        ]
        wanted.sort(key=lambda plan: plan.instrument.symbol)
        return guard.in_turn(wanted, lambda plan: plan.instrument.symbol)

    def _read_overlaps(self, plans: Sequence[_Plan]) -> dict[Instrument, AdjustedDay]:
        """2020-01-02에 있던 종목마다 저장된 수정주가의 첫 거래일을 돌려준다."""
        symbols = [plan.instrument.symbol for plan in plans if not plan.is_delisted]
        if not symbols:
            return {}
        days = self._adjusted_bars.read_days(
            _MARKET, _LIVE_DAY, _LIVE_DAY + _OVERLAP_SPAN, symbols
        )
        overlaps: dict[Instrument, AdjustedDay] = {}
        for instrument, items in days.items():
            traded = next((item for item in items if item.bar is not None), None)
            if traded is not None:
                overlaps[instrument] = traded
        return overlaps

    def _backfill_one(
        self,
        guard: FailureGuard,
        source: StockHistorySource,
        plan: _Plan,
        overlaps: Mapping[Instrument, AdjustedDay],
        batch: _Batch,
    ) -> BackfillState:
        """종목 하나를 받아 batch에 넣고 그 결과를 돌려준다."""
        instrument = plan.instrument

        def call[T](fetch: Callable[[], T]) -> T:
            return guard.call(
                fetch,
                day=plan.last,
                symbol=instrument.symbol,
                key=instrument.symbol,
                skippable=True,
            )

        raw = self._fetch(call, source.get_raw_daily_records, instrument, plan.last, False)
        overlap = overlaps.get(instrument)
        adjusted_last = overlap.day if overlap is not None else plan.last
        adjusted = self._fetch(call, source.get_daily_records, instrument, adjusted_last, True)
        raw_days = {item.day: item.bar for item in raw if item.day <= plan.last}
        before = tuple(item for item in adjusted if item.day <= plan.last)
        if plan.is_delisted:
            is_checked = True
        else:
            found = {item.day: item for item in adjusted}
            is_checked = (
                overlap is not None
                and overlap.day in found
                and found[overlap.day].bar == overlap.bar
            )
        if plan.is_delisted and (raw_days or before):
            known = guard.storage(lambda: self._groups.read(_MARKET))
            if instrument.symbol not in known:
                batch.groups[instrument.symbol] = call(
                    lambda: source.get_security_group(instrument)
                )
        if raw_days:
            batch.raw[instrument] = raw_days
        if not raw_days and not before:
            state = BackfillState.EMPTY
        elif is_checked:
            state = BackfillState.DONE
        else:
            state = BackfillState.UNCHECKED
            _LOG.warning(
                "backfill_stock %s has no matching overlap, adjusted is not written",
                instrument.symbol,
            )
        wrote_adjusted = is_checked and bool(before)
        if wrote_adjusted:
            batch.adjusted[instrument] = before
            if overlap is not None and not plan.is_delisted:
                batch.overlaps[instrument] = overlap
        batch.progress[instrument.symbol] = SymbolProgress(
            first_day=self._first_day, state=state, wrote_adjusted=wrote_adjusted
        )
        return state

    def _fetch(
        self,
        call: Callable[[Callable[[], tuple[AdjustedDay, ...]]], tuple[AdjustedDay, ...]],
        fetch: Callable[[Instrument, datetime, datetime], Sequence[KisDailyRecord]],
        instrument: Instrument,
        last: date,
        adjusted: bool,
    ) -> tuple[AdjustedDay, ...]:
        """첫날부터 last까지를 100일 창마다 따로 불러 검사하고 이어 붙인다."""
        days: list[AdjustedDay] = []
        for first, until in _windows(self._first_day, last, _STOCK_WINDOW_DAYS):
            days += call(
                lambda since=first, end=until: _window_days(
                    fetch, instrument, since, end, adjusted
                )
            )
        return tuple(days)

    def _flush(self, guard: FailureGuard, batch: _Batch) -> frozenset[Instrument]:
        """batch를 쓰고, 받는 사이에 2020년 수정주가가 바뀌어 쓰지 않은 종목을 돌려준다."""

        # 진행을 나중에 써야, 사이에 멈춰도 받지 않은 것을 받았다고 남기지 않는다.
        def write() -> frozenset[Instrument]:
            if batch.raw:
                self._raw_bars.update_backfill(_MARKET, batch.raw)
            changed: frozenset[Instrument] = frozenset()
            if batch.adjusted:
                # 매일 수집기가 그사이 replace했으면 겹친 날이 달라져 있다.
                changed = self._adjusted_bars.update_matching(
                    _MARKET, batch.adjusted, batch.overlaps
                )
            for instrument in changed:
                _LOG.warning(
                    "backfill_stock %s changed while fetching, adjusted is not written",
                    instrument.symbol,
                )
                batch.progress[instrument.symbol] = SymbolProgress(
                    first_day=self._first_day, state=BackfillState.UNCHECKED
                )
            self._groups.update(_MARKET, batch.groups)
            self._progress.update_symbols(_MARKET, batch.progress)
            return changed

        return guard.storage(write)

    def _survivors_only_now(self, guard: FailureGuard) -> bool:
        status = guard.storage(lambda: self._status.read(_MARKET))
        return True if status is None else status.survivors_only


def _closes_in(
    name: str, fetch: Callable[[date, date], dict[date, Decimal]], start: date, end: date
) -> dict[date, Decimal]:
    """창 안의 값만 돌려준다. 지수 창이 평일을 많이 담는데 비었으면 받음으로 보지 않는다."""
    values = fetch(start, end)
    inside = {day: value for day, value in values.items() if start <= day <= end}
    if name in _INDEXES and not inside and _weekdays(start, end) > _MAX_CLOSED_WEEKDAYS:
        raise MarketDataError(
            f"{name} has no close from {start} to {end}",
            kind=FailureKind.MALFORMED,
            code="EMPTY_WINDOW",
        )
    return inside


def _weekdays(start: date, end: date) -> int:
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return sum(1 for day in days if day.weekday() < 5)


def _needs_backfill(
    record: SymbolProgress | None, first_stored: date | None, first_day: date
) -> bool:
    if record is None or record.first_day > first_day:
        return True
    if record.state is BackfillState.UNCHECKED:
        return True
    if record.state is BackfillState.EXCLUDED:
        # 합치기가 이음매가 어긋나 일부러 뺐다. 다시 받아도 같은 자료다.
        return False
    # 일봉 수집기의 replace가 2020년 앞의 수정주가를 지웠다.
    is_wiped = first_stored is None or first_stored.year >= LISTED_SHARES_FROM_YEAR
    return record.wrote_adjusted and is_wiped


def _window_days(
    fetch: Callable[[Instrument, datetime, datetime], Sequence[KisDailyRecord]],
    instrument: Instrument,
    start: date,
    end: date,
    adjusted: bool,
) -> tuple[AdjustedDay, ...]:
    records = fetch(instrument, _midnight(start), _midnight(end + timedelta(days=1)))
    # 원주가 자리에 수정주가가 오거나 그 반대면 이어 붙여도 값이 틀린다.
    wrong = [item.day for item in records if item.adjusted is not adjusted]
    if wrong:
        kind = "adjusted" if adjusted else "raw"
        raise MarketDataError(
            f"{instrument.symbol}: {kind} prices were expected on {wrong[0]}",
            kind=FailureKind.MALFORMED,
            code="WRONG_PRICE_KIND",
        )
    days = tuple(
        AdjustedDay(day=item.day, bar=item.bar, ex_code=item.ex_code, split_rate=item.split_rate)
        for item in records
        if start <= item.day <= end
    )
    try:
        check_adjusted_days(instrument, days)
    except DailyBarError as error:
        raise MarketDataError(
            str(error), kind=FailureKind.INSTRUMENT, code=type(error).__name__
        ) from error
    return days


def _windows(first: date, last: date, days: int) -> list[tuple[date, date]]:
    windows: list[tuple[date, date]] = []
    start = first
    while start <= last:
        end = min(start + timedelta(days=days - 1), last)
        windows.append((start, end))
        start = end + timedelta(days=1)
    return windows


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), _MARKET.timezone)


def _parse_window(text: str) -> tuple[time, time]:
    start, _, end = text.partition("-")
    return time.fromisoformat(start), time.fromisoformat(end)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m roboframework.collector.backfill",
        description="2016년부터 2019년 끝까지의 국내 시세를 채운다(Data.md 16절).",
    )
    parser.add_argument("target", choices=("indexes", "stocks", "merge", "import-delisted", "check"))
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--token-path", type=Path)
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--first-day", type=date.fromisoformat, default=BACKFILL_FIRST_DAY)
    parser.add_argument("--window", type=_parse_window, default=(time(23), time(7)))
    parser.add_argument("--no-weekends", action="store_true")
    parser.add_argument("--call-interval", type=float, default=0.06)
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--no-market-column", action="store_true")
    return parser


class _MissingKey(Exception):
    """비밀 값에 앱키가 없다. 값은 담지 않고 이름만 담는다."""


def _live_source(
    token_path: Path,
    call_interval: float,
    lookup: Callable[[str], str | None] | None = None,
) -> object:
    """실전 앱키를 비밀 값에서 이름으로 읽어 시세 조회만 하는 공급원을 만든다."""
    from roboframework.marketdata.kis import KisEnvironment, KisMarketDataSource
    from roboframework.secrets import SecretNotFoundError, get_secret

    read = lookup if lookup is not None else get_secret

    def named(name: str) -> str:
        try:
            value = read(name)
        except SecretNotFoundError as error:
            raise _MissingKey(name) from error
        if not value:
            raise _MissingKey(name)
        return value

    return KisMarketDataSource(
        app_key=named("KIS_APP_KEY"),
        app_secret=named("KIS_APP_SECRET"),
        token_path=token_path,
        environment=KisEnvironment.LIVE,
        call_interval=timedelta(seconds=call_interval),
    )


def _import_delisted(args: argparse.Namespace, now: datetime) -> int:
    """내려받은 폐지 목록을 읽어 목록 파일로 쓰고 요약을 한 줄 JSON으로 낸다."""
    data_dir: Path = args.data_dir
    replace: bool = args.replace
    dry_run: bool = args.dry_run
    try:
        imported = read_delisted_download(args.files, no_market_column=args.no_market_column)
    except DelistedImportError as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return _EXIT_STOPPED
    summary: dict[str, object] = {
        "files": [
            {
                "name": item.name,
                "format": item.format,
                "encoding": item.encoding,
                "columns": item.columns,
                "read_rows": item.read_rows,
            }
            for item in imported.files
        ],
        "read_rows": imported.read_rows,
        "kept": len(imported.entries),
        "dropped": imported.dropped,
        "per_year": {str(year): count for year, count in imported.per_year.items()},
        "duplicates": [
            {"symbol": item.symbol, "kept": item.kept, "dropped": item.dropped, "reason": item.reason}
            for item in imported.duplicates
        ],
        "warnings": list(imported.warnings),
        "first_delisted_on": None
        if imported.first_delisted_on is None
        else imported.first_delisted_on.isoformat(),
        "last_delisted_on": None
        if imported.last_delisted_on is None
        else imported.last_delisted_on.isoformat(),
        "partial": bool(imported.partial_reasons),
        "partial_reasons": list(imported.partial_reasons),
        "dry_run": dry_run,
        "written": None,
        "previous": None,
    }
    code = _EXIT_FINISHED
    if not dry_run:
        delisted = DelistedList(data_dir)
        if not imported.entries:
            summary["error"] = "남길 줄이 없어 쓰지 않았다"
            code = _EXIT_STOPPED
        elif _blocking(imported.partial_reasons, args.no_market_column) and not args.partial:
            summary["error"] = (
                "2016~2019년을 다 덮지 못했을 수 있는 목록이다(partial_reasons). "
                "기간과 시장을 고쳐 다시 받거나, 알고도 넣으려면 --partial을 더한다. "
                "그러면 살아남은 종목만이라는 표시가 남는다"
            )
            code = _EXIT_STOPPED
        elif delisted.path(_MARKET).exists() and not replace:
            summary["error"] = (
                f"{delisted.path(_MARKET)}가 이미 있다. 바꾸려면 --replace를 더한다(앞의 것은 남긴다)"
            )
            code = _EXIT_STOPPED
        else:
            try:
                coverage = DelistedCoverage(
                    first_delisted_on=imported.first_delisted_on,
                    last_delisted_on=imported.last_delisted_on,
                    partial=bool(imported.partial_reasons),
                    reasons=imported.partial_reasons,
                )
                previous = delisted.write(
                    _MARKET,
                    imported.entries,
                    imported.notes,
                    coverage=coverage,
                    replace=replace,
                    now=now,
                )
            except (StorageError, OSError) as error:
                summary["error"] = str(error)
                code = _EXIT_STOPPED
            else:
                summary["written"] = str(delisted.path(_MARKET))
                summary["previous"] = None if previous is None else str(previous)
    print(json.dumps(summary, ensure_ascii=False))
    return code


def _blocking(reasons: Sequence[str], no_market_column: bool) -> list[str]:
    """--partial 없이는 넣지 않을 까닭. 시장 열 없음은 --no-market-column으로 이미 받았다."""
    return [
        reason
        for reason in reasons
        if not (no_market_column and reason.startswith("no_market_column:"))
    ]


def _check(source_dir: Path | None, data_dir: Path) -> int:
    """채운 폴더를 읽기만 하며 점검하고 결과를 한 줄 JSON으로 낸다. 막는 문제가 있으면 1이다."""
    try:
        checked = check_backfill(source_dir, data_dir)
    except (StorageError, ValueError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return _EXIT_UNABLE
    print(
        json.dumps(
            {
                "blocking": list(checked.blocking),
                "status": checked.status,
                "per_year": {
                    str(year): {
                        "weekdays": count.weekdays,
                        "trading_days": count.trading_days,
                        "closed_weekdays": count.closed_weekdays,
                        "raw_days": count.raw_days,
                        "adjusted_days": count.adjusted_days,
                        "raw_symbols": count.raw_symbols,
                        "adjusted_symbols": count.adjusted_symbols,
                    }
                    for year, count in checked.per_year.items()
                },
                "counts": checked.counts,
                "problems": {name: list(items) for name, items in checked.problems.items()},
                "seam": {
                    "checked": checked.seam_checked,
                    "mismatched": checked.counts.get("seam_mismatch", 0),
                    "max_deviation": checked.seam_max_deviation,
                },
                "later_files": {key: list(value) for key, value in checked.later_files.items()},
            },
            ensure_ascii=False,
        )
    )
    return _EXIT_STOPPED if checked.blocking else _EXIT_FINISHED


def _merge(source_dir: Path, data_dir: Path, now: datetime) -> int:
    """사본 폴더의 앞쪽 자료를 운영 폴더로 합치고 결과를 한 줄 JSON으로 낸다."""
    try:
        merged = merge_backfill(source_dir, data_dir, now=now)
    except (StorageError, ValueError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return _EXIT_STOPPED
    print(
        json.dumps(
            {
                "raw_years": list(merged.raw_years),
                "adjusted_years": list(merged.adjusted_years),
                "adjusted_symbols": len(merged.adjusted_symbols),
                "mismatched_symbols": list(merged.mismatched_symbols),
                "excluded_symbols": list(merged.excluded_symbols),
                "dropped_symbols": list(merged.dropped_symbols),
                "delisted_copied": merged.delisted_copied,
                "index_added": merged.index_added,
                "groups_added": list(merged.groups_added),
            },
            ensure_ascii=False,
        )
    )
    return _EXIT_FINISHED


def main(
    argv: Sequence[str] | None = None,
    *,
    source_factory: Callable[[Path, float], object] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. source_factory와 clock은 시험에서 바꾼다.

    @doc: knowledge/semantic/design/Data.md#1610-명령
    """
    parser = _parser()
    args = parser.parse_args(argv)
    now = (clock if clock is not None else lambda: datetime.now(_MARKET.timezone))()
    if args.target == "import-delisted":
        if not args.files:
            parser.error("import-delisted needs the downloaded files")
        return _import_delisted(args, now)
    if args.files:
        parser.error(f"{args.target} takes no files")
    if args.target == "merge":
        if args.source_dir is None:
            parser.error("merge needs --source-dir")
        return _merge(args.source_dir, args.data_dir, now)
    if args.target == "check":
        return _check(args.source_dir, args.data_dir)
    if args.token_path is None:
        parser.error(f"{args.target} needs --token-path")
    start, end = args.window
    backfiller = Backfiller(
        data_dir=args.data_dir,
        first_day=args.first_day,
        window=BackfillWindow(start=start, end=end, weekends=not args.no_weekends),
        clock=clock,
    )
    factory = source_factory if source_factory is not None else _live_source
    try:
        source = factory(args.token_path, args.call_interval)
    except _MissingKey as missing:
        print(json.dumps({"missing_key": missing.args[0]}))
        return _EXIT_UNABLE
    try:
        if args.target == "indexes":
            index_result = backfiller.backfill_indexes(source)  # type: ignore[arg-type]
            summary: dict[str, object] = {
                "added": {name: len(days) for name, days in index_result.added.items()},
                "finished": index_result.finished,
                "mismatched_days": [day.isoformat() for day in index_result.mismatched_days],
            }
            finished = index_result.finished
        else:
            if not callable(getattr(source, "get_raw_daily_records", None)):
                print(json.dumps({"error": "the source has no get_raw_daily_records"}))
                return _EXIT_UNABLE
            try:
                stock_result = backfiller.backfill_stocks(source)  # type: ignore[arg-type]
            except ValueError as error:
                print(json.dumps({"error": str(error)}, ensure_ascii=False))
                return _EXIT_UNABLE
            summary = {
                "done": len(stock_result.done),
                "empty": len(stock_result.empty),
                "unchecked": len(stock_result.unchecked),
                "failed": [item.symbol for item in stock_result.failed],
                "finished": stock_result.finished,
                "survivors_only": stock_result.survivors_only,
            }
            finished = stock_result.finished
            if stock_result.failed:
                print(json.dumps(summary, ensure_ascii=False))
                return _EXIT_STOPPED
    except CollectionStopped as stop:
        print(json.dumps({"stopped": stop.reason}, ensure_ascii=False))
        return _EXIT_STOPPED
    print(json.dumps(summary, ensure_ascii=False))
    return _EXIT_FINISHED if finished else _EXIT_OUTSIDE


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    sys.exit(main())
