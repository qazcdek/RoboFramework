"""시세 밖의 자료 넷을 2016년부터 채우고 날마다 더하는 수집기와 그 명령.

@doc: knowledge/semantic/design/Data.md#19-시세-밖의-자료-넷
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from roboframework.collector.failures import CollectionStopped, FailureGuard, storage_failure
from roboframework.collector.windows import split_windows
from roboframework.market import Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.storage import FailureLog, RawDailyBarStore, StopLog, StopRecord
from roboframework.storage.backfill import DelistedList
from roboframework.storage.flows import (
    FLOW_FIRST_DAY,
    INVESTOR_GROUPS,
    FlowDataset,
    FlowFetch,
    FlowProgressLog,
    FlowRow,
    FlowStore,
)

_LOG = logging.getLogger(__name__)

# 채우는 차례. 투자자별 매매를 먼저 채운다.
# @doc: knowledge/semantic/design/Data.md#196-채우기
FLOW_ORDER = (FlowDataset.INVESTOR, FlowDataset.SHORT_SALE, FlowDataset.CREDIT, FlowDataset.LOAN)
# 채우기가 한 번에 묻는 기간(달력 날). 실패하면 이 창만 다시 부른다.
# @doc: knowledge/semantic/design/Data.md#196-채우기
FLOW_WINDOW_DAYS = 730
# 날마다의 수집이 다시 묻는 지난 날(달력 날). 늦게 정해지는 신용과 대차를 다시 받는다.
# @doc: knowledge/semantic/design/Data.md#197-날마다의-수집
RECHECK_DAYS = 14
# 날마다의 수집을 켜는 값의 이름. 비었으면 꺼져 있다.
# @doc: knowledge/semantic/design/Data.md#197-날마다의-수집
FLOW_SETTING = "ROBOFRAMEWORK_DAILY_FLOWS"
# 하루 갱신에서 실패한 종목(NOT_READY 포함)이 이 몫을 넘으면 모으기 시작한 날을 적지 않는다.
# @doc: knowledge/semantic/design/Data.md#197-날마다의-수집
DAILY_SINCE_FAILURE_SHARE = 0.05
# 2020년부터 날마다 모은 원주가의 첫날. 그 앞은 채우기(16절)로 옮긴 것이다.
# @doc: knowledge/semantic/design/Data.md#198-명령
RAW_COLLECTION_FIRST_DAY = date(2020, 1, 2)

_METHODS = {
    FlowDataset.INVESTOR: "get_investor_trades",
    FlowDataset.SHORT_SALE: "get_short_sales",
    FlowDataset.CREDIT: "get_credit_balances",
    FlowDataset.LOAN: "get_loan_trades",
}
_OFF = frozenset({"", "0", "off", "false", "no"})
_ALL = frozenset({"all", "1", "on", "true", "yes"})
_EXIT_FINISHED = 0
_EXIT_STOPPED = 1
_EXIT_UNABLE = 2
_EXIT_WINDOW = 3


class FlowSource(Protocol):
    """시세 밖의 자료 넷을 주는 공급원(Connectors.md 6.1.17).

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """

    def get_investor_trades(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> Sequence[object]:
        """기준일이 start~end인 투자자별 매매."""
        ...

    def get_short_sales(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> Sequence[object]:
        """기준일이 start~end인 공매도."""
        ...

    def get_credit_balances(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> Sequence[object]:
        """매매일이 start~end인 신용 잔고."""
        ...

    def get_loan_trades(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> Sequence[object]:
        """기준일이 start~end인 대차 거래."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowWindow:
    """채우기가 돌아도 되는 때(한국 시각). 밤과 토·일, 준 휴장일에 돈다.

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """

    start: time = time(23)
    end: time = time(6, 30)
    weekends: bool = True
    holidays: frozenset[date] = frozenset()
    # 토·일과 휴장일에도 비켜 가는 때(그날의 수집). 평일 휴장일은 holiday_breaks도 비켜 간다.
    day_off_breaks: tuple[tuple[time, time], ...] = ((time(11, 50), time(15)),)
    holiday_breaks: tuple[tuple[time, time], ...] = ((time(20, 20), time(23)),)

    def __post_init__(self) -> None:
        if not isinstance(self.start, time) or not isinstance(self.end, time):
            raise TypeError("start and end must be time")
        if self.start == self.end:
            raise ValueError("start and end must differ")
        if not all(isinstance(day, date) for day in self.holidays):
            raise TypeError("holidays must hold date")
        for first, last in (*self.day_off_breaks, *self.holiday_breaks):
            if not isinstance(first, time) or not isinstance(last, time) or not first < last:
                raise ValueError("breaks must be (earlier time, later time)")

    def allows(self, now: datetime) -> bool:
        """now에 돌아도 되면 참."""
        local = now.astimezone(Market.KR.timezone)
        clock = local.time()
        weekend = local.weekday() >= 5
        holiday = local.date() in self.holidays
        if holiday or (self.weekends and weekend):
            breaks = self.day_off_breaks + (self.holiday_breaks if holiday and not weekend else ())
            return not any(first <= clock < last for first, last in breaks)
        if self.start < self.end:
            return self.start <= clock < self.end
        return clock >= self.start or clock < self.end


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowTarget:
    """받을 종목 하나와 묻기 시작할 날, 마지막 거래일(상장 중이면 None).

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """

    instrument: Instrument
    first_day: date
    last_trading_day: date | None


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowResult:
    """자료 하나를 채우거나 더한 한 번의 결과.

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """

    dataset: FlowDataset
    done: int = 0
    failed: tuple[str, ...] = ()
    finished: bool = True
    stopped: str | None = None
    windows: int = 0
    added: int = 0
    confirmed: int = 0
    stale: int = 0
    dropped: int = 0
    universe_partial: bool = False
    not_ready: int = 0

    def summary(self) -> dict[str, object]:
        """한 줄 JSON에 넣을 값."""
        return {
            "done": self.done,
            "failed": list(self.failed),
            "finished": self.finished,
            "stopped": self.stopped,
            "windows": self.windows,
            "added": self.added,
            "confirmed": self.confirmed,
            "stale": self.stale,
            "dropped": self.dropped,
            "universe_partial": self.universe_partial,
            "not_ready": self.not_ready,
        }


@dataclass(slots=True)
class _Batch:
    fetches: list[FlowFetch] = field(default_factory=list)
    ranges: dict[str, list[tuple[date, date]]] = field(default_factory=dict)
    symbols: set[str] = field(default_factory=set)


@dataclass(slots=True)
class _Totals:
    done: int = 0
    windows: int = 0
    added: int = 0
    confirmed: int = 0
    stale: int = 0
    dropped: int = 0
    not_ready: int = 0
    failed: list[str] = field(default_factory=list)


def flow_targets(
    data_dir: str | os.PathLike[str], market: Market, first_day: date = FLOW_FIRST_DAY
) -> tuple[tuple[FlowTarget, ...], date | None, bool]:
    """원주가에 있던 종목과 first_day 뒤의 폐지 목록 종목, 원주가의 마지막 날, 폐지 종목이 빠졌을 수 있는지.

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """
    ranges = RawDailyBarStore(data_dir).listed_ranges(market)
    latest = max((last for _, last in ranges.values()), default=None)
    earliest = min((first for first, _ in ranges.values()), default=None)
    found: dict[str, FlowTarget] = {}
    for instrument, (first, last) in ranges.items():
        # 원주가의 첫날에 이미 있던 종목은 그 앞에도 있었을 수 있으므로 first_day부터 묻는다.
        start = first_day if first == earliest else max(first, first_day)
        found[instrument.symbol] = FlowTarget(
            instrument=instrument,
            first_day=start,
            last_trading_day=None if last == latest else last,
        )
    listed = DelistedList(data_dir).read(market)
    for entry in listed.entries if listed is not None else ():
        if entry.delisted_on <= first_day or entry.symbol in found:
            continue
        instrument = Instrument(market=market, symbol=entry.symbol, asset_class=entry.asset_class)
        found[entry.symbol] = FlowTarget(
            instrument=instrument,
            first_day=first_day,
            last_trading_day=entry.delisted_on - timedelta(days=1),
        )
    partial = listed is None or listed.coverage.partial
    return tuple(found[symbol] for symbol in sorted(found)), latest, partial


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowGaps:
    """받은 기간 안에서 원주가에 거래가 있는데 자료의 줄이 없는 날의 수와, 2020년 앞 원주가가 없는 종목.

    @doc: knowledge/semantic/design/Data.md#198-명령
    """

    dataset: FlowDataset
    checked: int
    missing: Mapping[str, int]
    unmigrated: tuple[str, ...]

    def summary(self) -> dict[str, object]:
        """한 줄 JSON에 넣을 값. 빠진 날이 많은 종목부터 적는다."""
        ordered = sorted(self.missing.items(), key=lambda item: (-item[1], item[0]))
        return {
            "dataset": self.dataset.value,
            "checked": self.checked,
            "missing_days": sum(self.missing.values()),
            "missing_symbols": dict(ordered),
            "unmigrated": list(self.unmigrated),
        }


def flow_gaps(
    data_dir: str | os.PathLike[str],
    market: Market,
    dataset: FlowDataset = FlowDataset.INVESTOR,
    *,
    first_day: date = FLOW_FIRST_DAY,
    migrated_from: date = RAW_COLLECTION_FIRST_DAY,
) -> FlowGaps:
    """원주가와 견줘 받은 기간 안의 빠진 날을 종목마다 센다. 공급원을 부르지 않는다.

    원주가의 첫날이 migrated_from(2020년부터 모은 원주가의 첫날)인 종목은 그 앞의 원주가를
    옮기지 않았을 수 있어 unmigrated로 따로 낸다. 채우기는 이 종목들을 그날 새로 상장한 것으로 본다.

    @doc: knowledge/semantic/design/Data.md#198-명령
    """
    dataset = FlowDataset(dataset)
    raw = RawDailyBarStore(data_dir)
    ranges = raw.listed_ranges(market)
    earliest = min((first for first, _ in ranges.values()), default=None)
    unmigrated = tuple(
        sorted(
            instrument.symbol
            for instrument, (first, _) in ranges.items()
            if earliest is not None and earliest < migrated_from and first == migrated_from
        )
    )
    latest = max((last for _, last in ranges.values()), default=None)
    progress = FlowProgressLog(data_dir).read(market, dataset)
    store = FlowStore(data_dir)
    missing: dict[str, int] = {}
    checked = 0
    if latest is None or progress.symbols is None:
        return FlowGaps(dataset=dataset, checked=0, missing={}, unmigrated=unmigrated)
    covered = progress.symbols
    for year in range(first_day.year, latest.year + 1):
        start, end = max(first_day, date(year, 1, 1)), min(latest, date(year, 12, 31))
        if start > end:
            continue
        bars = raw.read_bar_columns(market, start, end, sorted(covered))
        stored = store.read_table(market, dataset, start, end, symbols=sorted(covered), columns=[])
        have = set(zip(stored["symbol"].to_pylist(), stored["day"].to_pylist(), strict=True))
        symbols = [instrument.symbol for instrument in bars.instruments]
        for code, day in zip(bars.instrument.tolist(), bars.day.tolist(), strict=True):
            symbol = symbols[code]
            if not covered[symbol].covers(day):
                continue
            checked += 1
            if (symbol, day) not in have:
                missing[symbol] = missing.get(symbol, 0) + 1
    return FlowGaps(dataset=dataset, checked=checked, missing=missing, unmigrated=unmigrated)


def flow_datasets_setting(text: str | None) -> tuple[FlowDataset, ...]:
    """켜는 값의 글을 자료들로 바꾼다. 비었거나 off면 꺼짐(빈 튜플), all이면 넷 모두다.

    @doc: knowledge/semantic/design/Data.md#197-날마다의-수집
    """
    value = "" if text is None else text.strip().lower()
    if value in _OFF:
        return ()
    if value in _ALL:
        return FLOW_ORDER
    names = {part.strip() for part in value.split(",") if part.strip()}
    known = {dataset.value for dataset in FlowDataset}
    unknown = sorted(names - known)
    if unknown:
        raise ValueError(f"unknown flow datasets {unknown}; use {sorted(known)}, all or off")
    return tuple(dataset for dataset in FLOW_ORDER if dataset.value in names)


class FlowCollector:
    """시세 밖의 자료 넷을 2016년부터 채우고, 날마다 최근 날을 다시 받는다.

    @doc: knowledge/semantic/design/Data.md#196-채우기
    """

    def __init__(
        self,
        *,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        flush_every: int = 50,
        market: Market = Market.KR,
    ) -> None:
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        self._data_dir = data_dir
        self._market = market
        self._flush_every = flush_every
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._sleep = sleep
        self._on_stop = on_stop
        self._store = FlowStore(data_dir)
        self._progress = FlowProgressLog(data_dir)
        self._failed: list[str] = []

    @property
    def failed_so_far(self) -> tuple[str, ...]:
        """마지막 실행에서 지금까지 실패한 종목. 멈춤(CollectionStopped) 뒤에도 남는다."""
        return tuple(self._failed)

    def backfill(
        self,
        source: FlowSource,
        dataset: FlowDataset,
        *,
        window: FlowWindow | None = None,
        first_day: date = FLOW_FIRST_DAY,
    ) -> FlowResult:
        """자료 하나를 first_day부터 원주가의 마지막 날까지, 받지 않은 기간만 창마다 받는다."""
        dataset = FlowDataset(dataset)
        guard = self._guard(dataset)
        guard.start()
        targets, latest, partial = guard.storage(
            lambda: flow_targets(self._data_dir, self._market, first_day)
        )
        if latest is None:
            return FlowResult(dataset=dataset, universe_partial=partial)
        progress = guard.storage(lambda: self._progress.read(self._market, dataset))
        asks: list[tuple[FlowTarget, list[tuple[date, date]]]] = []
        for target in targets:
            last = latest if target.last_trading_day is None else target.last_trading_day
            last = min(last, latest)
            if target.first_day > last:
                continue
            coverage = progress.coverage(target.instrument.symbol)
            gaps = (
                ((target.first_day, last),)
                if coverage is None
                else coverage.gaps(target.first_day, last)
            )
            windows = [part for gap in gaps for part in split_windows(*gap, FLOW_WINDOW_DAYS)]
            if windows:
                asks.append((target, windows))
        settled = latest - timedelta(days=RECHECK_DAYS)
        return self._run(source, dataset, guard, asks, window, partial, settled)

    def update(self, source: FlowSource, datasets: Iterable[FlowDataset]) -> list[FlowResult]:
        """원주가의 마지막 날에서 RECHECK_DAYS 앞까지를 자료마다 다시 받는다. 자료 하나가 멈춰도 다음 자료로 간다."""
        results: list[FlowResult] = []
        for dataset in [item for item in FLOW_ORDER if item in {FlowDataset(d) for d in datasets}]:
            guard = self._guard(dataset)
            try:
                guard.start()
                results.append(self._update_one(source, dataset, guard))
            except CollectionStopped as stop:
                _LOG.warning("flow %s stopped: %s", dataset, stop.reason)
                results.append(
                    FlowResult(
                        dataset=dataset,
                        failed=self.failed_so_far,
                        finished=False,
                        stopped=stop.reason,
                    )
                )
        return results

    def _update_one(
        self, source: FlowSource, dataset: FlowDataset, guard: FailureGuard
    ) -> FlowResult:
        ranges = guard.storage(lambda: RawDailyBarStore(self._data_dir).listed_ranges(self._market))
        latest = max((last for _, last in ranges.values()), default=None)
        if latest is None:
            return FlowResult(dataset=dataset)
        since = latest - timedelta(days=RECHECK_DAYS)
        asks: list[tuple[FlowTarget, list[tuple[date, date]]]] = []
        for instrument, (first, last) in sorted(ranges.items(), key=lambda item: item[0].symbol):
            if last < since:
                continue
            start = max(first, since)
            target = FlowTarget(
                instrument=instrument,
                first_day=start,
                last_trading_day=None if last == latest else last,
            )
            asks.append((target, [(start, last)]))
        result = self._run(source, dataset, guard, asks, None, False, since)
        # 실패가 많은 날은 모으기 시작한 날로 적지 않는다. 다음 날의 갱신이 다시 정한다.
        failures = len(result.failed) + result.not_ready
        if result.finished and failures <= DAILY_SINCE_FAILURE_SHARE * len(asks):
            guard.storage(lambda: self._progress.start_daily(self._market, dataset, latest))
        return result

    def _run(
        self,
        source: FlowSource,
        dataset: FlowDataset,
        guard: FailureGuard,
        asks: list[tuple[FlowTarget, list[tuple[date, date]]]],
        window: FlowWindow | None,
        partial: bool,
        settled: date,
    ) -> FlowResult:
        fetch_rows = getattr(source, _METHODS[dataset])
        ordered = guard.in_turn(asks, lambda ask: ask[0].instrument.symbol)
        totals = _Totals()
        self._failed = totals.failed
        batch = _Batch()
        finished = True
        try:
            for target, windows in ordered:
                symbol = target.instrument.symbol
                for start, end in windows:
                    if window is not None and not window.allows(self._clock()):
                        _LOG.info("flow %s reached the end of the window at %s", dataset, symbol)
                        finished = False
                        break
                    try:
                        fetch, dropped = self._fetch(fetch_rows, dataset, guard, target, start, end)
                    except MarketDataError as error:
                        if error.kind is FailureKind.NOT_READY:
                            totals.not_ready += 1
                        else:
                            totals.failed.append(symbol)
                        break
                    totals.windows += 1
                    totals.dropped += dropped
                    batch.fetches.append(fetch)
                    # 마지막 RECHECK_DAYS는 늦게 오는 줄이 있어 받았다고 적지 않고 늘 다시 묻는다.
                    if start <= settled:
                        batch.ranges.setdefault(symbol, []).append((start, min(end, settled)))
                    batch.symbols.add(symbol)
                if not finished:
                    break
                if len(batch.symbols) >= self._flush_every:
                    self._flush(dataset, guard, batch, totals)
                    batch = _Batch()
        finally:
            self._flush(dataset, guard, batch, totals)
        if finished and not totals.failed:
            guard.finish()
        _LOG.info(
            "flow %s done=%d failed=%d windows=%d added=%d confirmed=%d stale=%d finished=%s",
            dataset,
            totals.done,
            len(totals.failed),
            totals.windows,
            totals.added,
            totals.confirmed,
            totals.stale,
            finished,
        )
        return FlowResult(
            dataset=dataset,
            done=totals.done,
            failed=tuple(totals.failed),
            finished=finished,
            windows=totals.windows,
            added=totals.added,
            confirmed=totals.confirmed,
            stale=totals.stale,
            dropped=totals.dropped,
            not_ready=totals.not_ready,
            universe_partial=partial,
        )

    def _fetch(
        self,
        fetch_rows: Callable[..., Sequence[object]],
        dataset: FlowDataset,
        guard: FailureGuard,
        target: FlowTarget,
        start: date,
        end: date,
    ) -> tuple[FlowFetch, int]:
        instrument = target.instrument
        last_trading_day = target.last_trading_day

        def fetch() -> tuple[FlowFetch, int]:
            found = fetch_rows(instrument, start, end, last_trading_day=last_trading_day)
            received_at = self._clock()
            try:
                rows = tuple(flow_row(dataset, item) for item in found)
                # 공급원이 이미 거르지만, 마지막 거래일 뒤의 가짜 줄은 한 번 더 거른다.
                kept = tuple(
                    row for row in rows if last_trading_day is None or row.day <= last_trading_day
                )
                return (
                    FlowFetch(
                        dataset=dataset,
                        symbol=instrument.symbol,
                        start=start,
                        end=end,
                        rows=kept,
                        received_at=received_at,
                    ),
                    len(rows) - len(kept),
                )
            except (ValueError, TypeError) as error:
                raise storage_failure(error) from error

        return guard.call(fetch, symbol=instrument.symbol, key=instrument.symbol, skippable=True)

    def _flush(
        self, dataset: FlowDataset, guard: FailureGuard, batch: _Batch, totals: _Totals
    ) -> None:
        if not batch.fetches:
            return
        result = guard.storage(lambda: self._store.record(self._market, dataset, batch.fetches))
        # 받은 기간은 적은 뒤에 쓴다. 사이에 멈춰도 적지 않은 기간을 받았다고 남기지 않는다.
        fetched_at = max(fetch.received_at for fetch in batch.fetches)
        guard.storage(lambda: self._progress.add(self._market, dataset, batch.ranges, fetched_at))
        totals.done += len(batch.symbols)
        totals.added += result.added
        totals.confirmed += result.confirmed
        totals.stale += result.stale

    def _guard(self, dataset: FlowDataset) -> FailureGuard:
        return FailureGuard(
            collector=f"flow_{dataset.value}",
            stops=StopLog(self._data_dir),
            clock=self._clock,
            sleep=self._sleep,
            on_stop=self._on_stop,
            failures=FailureLog(self._data_dir),
        )


def run_daily_flows(
    *,
    data_dir: str | os.PathLike[str],
    source: object,
    datasets: Iterable[FlowDataset],
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    on_stop: Callable[[StopRecord], None] | None = None,
) -> dict[str, object]:
    """날마다의 수집 끝에 부른다. 켠 자료만 더하고, 어떤 실패도 밖으로 내지 않고 결과에 적는다.

    @doc: knowledge/semantic/design/Data.md#197-날마다의-수집
    """
    chosen = tuple(datasets)
    if not chosen:
        return {"enabled": []}
    report: dict[str, object] = {"enabled": [FlowDataset(item).value for item in chosen]}
    try:
        missing = [
            FlowDataset(item).value
            for item in chosen
            if not callable(getattr(source, _METHODS[FlowDataset(item)], None))
        ]
        if missing:
            report["error"] = f"the source cannot fetch {missing}"
            return report
        collector = FlowCollector(data_dir=data_dir, clock=clock, sleep=sleep, on_stop=on_stop)
        results = collector.update(source, chosen)  # type: ignore[arg-type]
        report["results"] = {result.dataset.value: result.summary() for result in results}
    except Exception as error:  # noqa: BLE001 - 이 자료의 실패가 시세 수집과 목표 만들기를 막지 않게 한다.
        _LOG.error("daily flows failed: %s", type(error).__name__)
        report["error"] = type(error).__name__
    return report


def flow_row(dataset: FlowDataset, item: Any) -> FlowRow:
    """공급원의 줄(Connectors.md 6.1.17)을 저장소의 행으로 바꾼다.

    @doc: knowledge/semantic/design/Data.md#192-열
    """
    dataset = FlowDataset(dataset)
    values: dict[str, int | Decimal | None] = {}
    if dataset is FlowDataset.CREDIT:
        for side, name in (("loan", "loan"), ("lending", "lending")):
            part = getattr(item, name)
            for value in (
                "new_qty",
                "repaid_qty",
                "balance_qty",
                "new_amount_10k",
                "repaid_amount_10k",
                "balance_amount_10k",
                "balance_rate_percent",
            ):
                values[f"{side}_{value}"] = getattr(part, value)
        day = item.deal_date
        known_on = item.settle_date
    else:
        day = item.date
        known_on = day
        if dataset is FlowDataset.INVESTOR:
            groups = {str(key): flow for key, flow in item.groups.items()}
            if set(groups) != set(INVESTOR_GROUPS):
                raise ValueError(f"investor groups differ: {sorted(groups)}")
            for group in INVESTOR_GROUPS:
                flow = groups[group]
                for value in (
                    "buy_qty",
                    "sell_qty",
                    "net_qty",
                    "buy_value_mil",
                    "sell_value_mil",
                    "net_value_mil",
                ):
                    values[f"{group}_{value}"] = getattr(flow, value)
        elif dataset is FlowDataset.SHORT_SALE:
            values = {
                "quantity": item.quantity,
                "value_krw": item.value_krw,
            }
        else:
            values = {
                name: getattr(item, name)
                for name in ("new_qty", "repaid_qty", "balance_qty", "balance_value_mil")
            }
    return FlowRow(
        dataset=dataset,
        symbol=item.symbol,
        day=day,
        known_on=known_on,
        values=values,
    )


def _clock_range(text: str) -> tuple[time, time]:
    try:
        first, last = text.split("-")
        return time.fromisoformat(first), time.fromisoformat(last)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"window must look like 23:00-07:00, got {text!r}"
        ) from error


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m roboframework.collector.flows",
        description="투자자별 매매, 공매도, 신용 잔고, 대차 거래를 채우거나 더한다(Data.md 19절).",
    )
    parser.add_argument("target", choices=("backfill", "update", "check"))
    parser.add_argument(
        "--dataset",
        action="append",
        choices=[*(dataset.value for dataset in FlowDataset), "all"],
        help="받을 자료. 여러 번 줄 수 있다. 주지 않으면 넷 모두",
    )
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--token-path", type=Path, help="backfill과 update에 꼭 준다")
    parser.add_argument("--call-interval", type=float, default=0.1)
    parser.add_argument("--window", type=_clock_range, default=(time(23), time(6, 30)))
    parser.add_argument("--no-weekends", action="store_true")
    parser.add_argument("--holiday", action="append", type=date.fromisoformat, default=[])
    parser.add_argument("--first-day", type=date.fromisoformat, default=FLOW_FIRST_DAY)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    source_factory: Callable[[Path, float], object] | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. source_factory, clock, sleep은 시험에서 바꾼다.

    @doc: knowledge/semantic/design/Data.md#198-명령
    """
    from roboframework.collector.backfill import _live_source, _MissingKey

    parser = _parser()
    args = parser.parse_args(argv)
    chosen = args.dataset or (["investor"] if args.target == "check" else ["all"])
    datasets = FLOW_ORDER if "all" in chosen else flow_datasets_setting(",".join(chosen))
    if args.target == "check":
        reports = [
            flow_gaps(args.data_dir, Market.KR, dataset, first_day=args.first_day).summary()
            for dataset in datasets
        ]
        print(json.dumps(reports, ensure_ascii=False))
        return _EXIT_FINISHED
    if args.token_path is None:
        parser.error("--token-path is required for backfill and update")
    factory = source_factory if source_factory is not None else _live_source
    try:
        source = factory(args.token_path, args.call_interval)
    except _MissingKey as missing:
        print(json.dumps({"missing_key": missing.args[0]}))
        return _EXIT_UNABLE
    missing = [
        item.value for item in datasets if not callable(getattr(source, _METHODS[item], None))
    ]
    if missing:
        print(json.dumps({"error": f"the source cannot fetch {missing}"}))
        return _EXIT_UNABLE
    collector = FlowCollector(data_dir=args.data_dir, clock=clock, sleep=sleep)
    summary: dict[str, object] = {}
    if args.target == "update":
        results = collector.update(source, datasets)  # type: ignore[arg-type]
        summary = {result.dataset.value: result.summary() for result in results}
        print(json.dumps(summary, ensure_ascii=False))
        bad = any(result.stopped or result.failed for result in results)
        return _EXIT_STOPPED if bad else _EXIT_FINISHED
    start, end = args.window
    window = FlowWindow(
        start=start, end=end, weekends=not args.no_weekends, holidays=frozenset(args.holiday)
    )
    code = _EXIT_FINISHED
    for dataset in datasets:
        try:
            result = collector.backfill(
                source,  # type: ignore[arg-type]
                dataset,
                window=window,
                first_day=args.first_day,
            )
        except CollectionStopped as stop:
            summary[dataset.value] = {
                "stopped": stop.reason,
                "failed": list(collector.failed_so_far),
            }
            code = _EXIT_STOPPED
            break
        summary[dataset.value] = result.summary()
        if not result.finished:
            code = _EXIT_WINDOW
            break
        if result.failed:
            code = _EXIT_STOPPED
    print(json.dumps(summary, ensure_ascii=False))
    return code


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    sys.exit(main())
