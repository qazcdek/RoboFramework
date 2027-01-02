"""국내 일봉(원주가, 수정주가)과 증권그룹, KOSPI 종가, CD 91일 금리를 받아 쌓는 수집기.

@doc: knowledge/semantic/design/Data.md#9-일봉-수집기
"""

import logging
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import batched
from typing import Protocol

from roboframework.collector.failures import (
    CollectionStopped,
    FailureGuard,
    storage_failure,
)
from roboframework.collector.minute_bars import is_session_settled
from roboframework.collector.windows import call_by_window, split_windows
from roboframework.market import AssetClass, Bar, Instrument, Market, require_aware
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.datagokr import DataGoKrDailyPrices
from roboframework.marketdata.kis import KisDailyRecord
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    AdjustedProgress,
    AdjustedProgressLog,
    CallCountLog,
    DailyBarError,
    FailureLog,
    IndexCloseStore,
    RawDailyBarStore,
    RawDayDiff,
    RawDiffLog,
    RawValueDiff,
    SecurityGroupStore,
    StopLog,
    StopRecord,
    StorageError,
    check_adjusted_days,
)
from roboframework.storage.daily_bars import clear_read_cache

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
_INDEX = "KOSPI"
_KOSPI200 = "KOSPI200"
_RATE = "CD91"
# 늦게 올라온 금리를 채우려고 저장된 마지막 날에서 거슬러 볼 기간.
_RATE_LOOKBACK = timedelta(days=14)
# 원주가 공급원이 주는 첫날.
_FIRST_DAY = date(2020, 1, 2)
_RAW_PUBLISHED_AT = time(13)
_RAW_SOURCE = "data_go_kr"
# 저녁에 임시 원주가를 주는 공급원의 이름.
_PROVISIONAL_SOURCE = "kis"
# 임시 원주가를 받으려고 거슬러 볼 가장 긴 기간(달력 날, 마지막 날 포함).
_PROVISIONAL_LOOKBACK_DAYS = 14
_PRICE_FIELDS = ("open", "high", "low", "close", "volume")
# 하루치는 주식 한 쪽과 ETF 한 쪽이다.
_CALLS_PER_RAW_DAY = 2
# 수정주가를 나눠 부를 달력 날 수. 공급원이 한 번에 부르는 창과 같다.
_ADJUSTED_WINDOW_DAYS = 100
# 지수 종가를 나눠 부를 달력 날 수. 공급원이 한 번에 부르는 창과 같다(Connectors 6.1.11).
_INDEX_WINDOW_DAYS = 50
# 같은 공급원의 다른 조회도 막히는 종류.
_SOURCE_WIDE = frozenset(
    {
        FailureKind.AUTH,
        FailureKind.RATE_LIMIT,
        FailureKind.DAILY_LIMIT,
        FailureKind.TRANSIENT,
    }
)


class RawPriceSource(Protocol):
    """날짜 하나의 전종목 원주가를 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#91-만들기
    """

    def get_daily_prices(self, day: date) -> DataGoKrDailyPrices:
        """하루치 전종목을 돌려준다."""


class KisPriceSource(Protocol):
    """수정주가, 증권그룹, KOSPI·코스피200 종가, CD 91일 금리를 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#91-만들기
    """

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[KisDailyRecord, ...]:
        """start 이상 end 미만인 날의 수정주가를 날짜 순서로 돌려준다."""

    def get_security_group(self, instrument: Instrument) -> str:
        """증권그룹 두 글자를 돌려준다."""

    def get_kospi_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 KOSPI 종가를 돌려준다."""

    def get_kospi200_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 코스피200 종가를 돌려준다."""

    def get_cd91_rates(self, start: date, end: date) -> dict[date, Decimal]:
        """양 끝을 포함한 기간의 CD 91일 금리(연 %)를 값이 있는 날만 돌려준다."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RawResult:
    """원주가 받기의 결과.

    @doc: knowledge/semantic/design/Data.md#92-원주가
    """

    collected: tuple[date, ...] = ()
    empty: tuple[date, ...] = ()
    overwritten: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvisionalResult:
    """저녁의 임시 원주가 받기의 결과. day는 쓴 날이고, 쓰지 않았으면 None이다.

    @doc: knowledge/semantic/design/Data.md#96-저녁의-임시-원주가
    """

    day: date | None = None
    collected: tuple[Instrument, ...] = ()
    absent: tuple[Instrument, ...] = ()
    failed: tuple[Instrument, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupResult:
    """증권그룹 받기의 결과.

    @doc: knowledge/semantic/design/Data.md#93-지수-종가와-증권그룹
    """

    collected: tuple[Instrument, ...] = ()
    failed: tuple[Instrument, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class AdjustedResult:
    """수정주가 받기의 결과. 새 날이 없던 종목은 넣지 않는다.

    @doc: knowledge/semantic/design/Data.md#94-수정주가
    """

    replaced: tuple[Instrument, ...] = ()
    updated: tuple[Instrument, ...] = ()
    empty: tuple[Instrument, ...] = ()
    failed: tuple[Instrument, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyCollection:
    """여섯 단계를 모두 한 결과.

    @doc: knowledge/semantic/design/Data.md#91-만들기
    """

    raw: RawResult
    index_days: tuple[date, ...]
    kospi200_days: tuple[date, ...]
    groups: GroupResult
    adjusted: AdjustedResult
    rate_days: tuple[date, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Plan:
    """종목 하나에서 받을 수정주가."""

    instrument: Instrument
    since: date
    target: date
    raw_last: date
    # 상장주식수의 변화를 여기까지 확인했다고 적는다. 임시 날로는 나아가지 않는다.
    shares_through: date
    is_listed: bool
    # 겹쳐 받기 시작할 날. 전체 기간을 받아야 하면 None.
    overlap_from: date | None
    # 빈 결과를 시세가 없는 종목으로 적어도 되면 참.
    may_be_empty: bool


class _Call(Protocol):
    """종목 하나의 공급원 호출 하나를 실패 처리와 함께 부른다."""

    def __call__[T](self, fetch: Callable[[], T]) -> T:
        """fetch()의 결과를 돌려준다."""


class _Batch:
    """아직 저장하지 않은 수정주가와 진행."""

    def __init__(self) -> None:
        self.replaced: dict[Instrument, tuple[AdjustedDay, ...]] = {}
        self.updated: dict[Instrument, tuple[AdjustedDay, ...]] = {}
        self.progress: dict[str, AdjustedProgress] = {}


def is_raw_day_published(day: date, now: datetime) -> bool:
    """now에 그날의 원주가가 올라와 있을 때가 되었으면 참. 다음 평일 13시가 기준이다.

    @doc: knowledge/semantic/design/Data.md#92-원주가
    """
    require_aware(now, "now")
    following = day + timedelta(days=1)
    while not _is_weekday(following):
        following += timedelta(days=1)
    return now >= datetime.combine(following, _RAW_PUBLISHED_AT, _MARKET.timezone)


class DailyBarCollector:
    """일봉과 백테스트에 필요한 참고 자료를 빠진 것만 받아 쌓는다.

    @doc: knowledge/semantic/design/Data.md#91-만들기
    """

    def __init__(
        self,
        *,
        raw_source: RawPriceSource,
        kis_source: KisPriceSource,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        flush_every: int = 100,
        raw_call_limit: int = 10_000,
    ) -> None:
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        if raw_call_limit < _CALLS_PER_RAW_DAY:
            raise ValueError(
                f"raw_call_limit must be at least {_CALLS_PER_RAW_DAY}, got {raw_call_limit}"
            )
        self._raw_source = raw_source
        self._kis_source = kis_source
        self._raw_bars = RawDailyBarStore(data_dir)
        self._adjusted_bars = AdjustedDailyBarStore(data_dir)
        self._groups = SecurityGroupStore(data_dir)
        self._index_closes = IndexCloseStore(data_dir)
        self._progress = AdjustedProgressLog(data_dir)
        self._calls = CallCountLog(data_dir)
        self._raw_diffs = RawDiffLog(data_dir)
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._flush_every = flush_every
        self._raw_call_limit = raw_call_limit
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

        self._raw_guard = guard("daily_raw")
        self._provisional_guard = guard("daily_raw_kis")
        self._index_guard = guard("index_close")
        self._kospi200_guard = guard("kospi200_close")
        self._rate_guard = guard("interest_rate")
        self._group_guard = guard("security_group")
        self._adjusted_guard = guard("daily_adjusted")

    def collect(self) -> DailyCollection:
        """여섯 단계를 차례로 한다. 멈춘 단계가 있으면 할 수 있는 단계를 마친 뒤 알린다."""
        first_stop: CollectionStopped | None = None
        results: list[object] = []
        steps = (
            self.collect_raw,
            self.collect_index_closes,
            self.collect_kospi200_closes,
            self.collect_security_groups,
            self.collect_adjusted,
            # 다른 API라 혼자 실패할 수 있다. 앞에 두면 나머지 단계를 막는다.
            self.collect_interest_rates,
        )
        try:
            for step in steps:
                try:
                    results.append(step())
                except CollectionStopped as stop:
                    first_stop = first_stop or stop
                    is_kis_blocked = step != self.collect_raw and stop.record.kind in _SOURCE_WIDE
                    if is_kis_blocked or stop.record.kind == FailureKind.STORAGE:
                        break
        finally:
            # 늘 도는 서비스에 읽은 해가 남지 않게 일을 마칠 때 푼다(18.2).
            clear_read_cache()
        if first_stop is not None:
            raise first_stop
        raw, index_days, kospi200_days, groups, adjusted, rate_days = results
        return DailyCollection(
            raw=raw,
            index_days=index_days,
            kospi200_days=kospi200_days,
            groups=groups,
            adjusted=adjusted,
            rate_days=rate_days,
        )

    def collect_raw(self) -> RawResult:
        """올라와 있을 날 가운데 저장하지 않은 평일을 오랜 날부터 받는다."""
        guard = self._raw_guard
        guard.start()
        now = self._clock()
        today = _local_date(now)
        if today < _FIRST_DAY:
            return RawResult()
        stored = guard.storage(lambda: self._raw_bars.stored_days(_MARKET, _FIRST_DAY, today))
        provisional = guard.storage(
            lambda: self._raw_bars.provisional_days(_MARKET, _FIRST_DAY, today)
        )
        final = stored - provisional.keys()
        collected: list[date] = []
        empty: list[date] = []
        overwritten: list[date] = []
        missing = [
            day
            for day in _weekdays(_FIRST_DAY, today)
            if day not in final and is_raw_day_published(day, now)
        ]
        for day in guard.in_turn(missing, date.isoformat):
            key = day.isoformat()
            try:
                prices = guard.call(lambda asked=day: self._fetch_raw(asked), day=day, key=key)
            except MarketDataError:
                # 일부만 올라온 날이다. 빈 날과 같이 다음 실행에서 다시 받는다.
                empty.append(day)
                continue
            if prices.is_empty:
                empty.append(day)
                continue
            if day in provisional:
                guard.storage(
                    lambda found=prices, source=provisional[day]: self._write_raw_diff(
                        found, source
                    ),
                    day=day,
                    key=key,
                )
                overwritten.append(day)
            guard.storage(
                lambda asked=day, found=prices: self._raw_bars.replace_day(
                    _MARKET,
                    asked,
                    found.bars,
                    found.untraded,
                    listed_shares=found.listed_shares,
                ),
                day=day,
                key=key,
            )
            collected.append(day)
        guard.finish()
        _LOG.info(
            "daily_raw collected=%d empty=%d overwritten=%d",
            len(collected),
            len(empty),
            len(overwritten),
        )
        return RawResult(
            collected=tuple(sorted(collected)),
            empty=tuple(sorted(empty)),
            overwritten=tuple(sorted(overwritten)),
        )

    def collect_provisional_raw(self) -> ProvisionalResult:
        """장이 끝난 뒤 가장 최근 거래일의 전종목 원주가를 한국투자증권에서 받아 임시로 쓴다."""
        try:
            return self._collect_provisional_raw()
        finally:
            clear_read_cache()

    def _collect_provisional_raw(self) -> ProvisionalResult:
        guard = self._provisional_guard
        guard.start()
        last = self._last_settled_day()
        stored_last = guard.storage(lambda: self._last_stored_raw_day(last))
        if stored_last is None or stored_last >= last:
            guard.finish()
            return ProvisionalResult()
        first = max(
            stored_last + timedelta(days=1),
            last - timedelta(days=_PROVISIONAL_LOOKBACK_DAYS - 1),
        )
        shares = guard.storage(
            lambda: self._raw_bars.read_listed_shares(_MARKET, stored_last, stored_last)
        )
        universe = {instrument: counts[stored_last] for instrument, counts in shares.items()}
        records: dict[Instrument, tuple[KisDailyRecord, ...]] = {}
        absent: list[Instrument] = []
        failed: list[Instrument] = []
        ordered = sorted(universe, key=lambda item: item.symbol)
        for instrument in guard.in_turn(ordered, lambda item: item.symbol):
            try:
                records[instrument] = guard.call(
                    lambda item=instrument: self._kis_source.get_daily_records(
                        item, _midnight(first), _midnight(last + timedelta(days=1))
                    ),
                    day=last,
                    symbol=instrument.symbol,
                    key=instrument.symbol,
                    skippable=True,
                )
            except MarketDataError as error:
                (absent if error.kind is FailureKind.NOT_READY else failed).append(instrument)
        days = [record.day for found in records.values() for record in found]
        day = max((item for item in days if first <= item <= last), default=None)
        if day is None:
            guard.finish()
            _LOG.info("daily_raw_kis found no trading day from %s to %s", first, last)
            return ProvisionalResult(
                absent=tuple(sorted(absent, key=lambda item: item.symbol)),
                failed=tuple(sorted(failed, key=lambda item: item.symbol)),
            )
        bars: list[Bar] = []
        untraded: list[Instrument] = []
        for instrument, found in records.items():
            record = next((item for item in found if item.day == day), None)
            if record is None:
                absent.append(instrument)
            elif record.bar is None:
                untraded.append(instrument)
            else:
                bars.append(record.bar)
        present = [bar.instrument for bar in bars] + untraded
        if present:
            guard.storage(
                lambda: self._raw_bars.replace_day(
                    _MARKET,
                    day,
                    bars,
                    untraded,
                    listed_shares={item: universe[item] for item in present},
                    provisional_source=_PROVISIONAL_SOURCE,
                ),
                day=day,
            )
        guard.finish()
        _LOG.info(
            "daily_raw_kis day=%s collected=%d absent=%d failed=%d",
            day,
            len(present),
            len(absent),
            len(failed),
        )
        return ProvisionalResult(
            day=day if present else None,
            collected=tuple(sorted(present, key=lambda item: item.symbol)),
            absent=tuple(sorted(absent, key=lambda item: item.symbol)),
            failed=tuple(sorted(failed, key=lambda item: item.symbol)),
        )

    def collect_index_closes(self) -> tuple[date, ...]:
        """빠진 날의 KOSPI 종가를 받아 새로 저장한 날을 돌려준다."""
        return self._collect_closes(
            self._index_guard, _INDEX, self._kis_source.get_kospi_closes, "index_close"
        )

    def collect_kospi200_closes(self) -> tuple[date, ...]:
        """빠진 날의 코스피200 종가를 받아 새로 저장한 날을 돌려준다."""
        return self._collect_closes(
            self._kospi200_guard, _KOSPI200, self._kis_source.get_kospi200_closes, "kospi200_close"
        )

    def _collect_closes(
        self,
        guard: FailureGuard,
        index: str,
        fetch: Callable[[date, date], dict[date, Decimal]],
        name: str,
    ) -> tuple[date, ...]:
        """지수 하나의 빠진 날을 장이 끝난 날까지 받아 index 이름으로 쌓는다."""
        guard.start()
        settled = self._last_settled_day()
        if settled < _FIRST_DAY:
            return ()
        stored = guard.storage(
            lambda: self._index_closes.read(_MARKET, index, _FIRST_DAY, settled)
        )
        raw_days = guard.storage(lambda: self._raw_bars.stored_days(_MARKET, _FIRST_DAY, settled))
        last = max(stored, default=date.min)
        missing = [
            day
            for day in _weekdays(_FIRST_DAY, settled)
            if day not in stored and (day in raw_days or day > last)
        ]
        added: list[date] = []
        windows = [
            window
            for first, last in _runs(missing, stored)
            for window in split_windows(first, last, _INDEX_WINDOW_DAYS)
        ]
        # 실패 기록의 이름은 창의 첫 빠진 날이다. 창의 첫날은 주말일 수 있어, 다음 회차에
        # 창을 다시 나누면 바뀌지만 첫 빠진 날은 그대로다.
        names = {
            (first, last): min((d for d in missing if first <= d <= last), default=first)
            for first, last in windows
        }
        windows = guard.in_turn(windows, lambda window: names[window].isoformat())
        # 첫 빠진 날이 평일 휴장일이면 뒤 창을 받은 다음 회차에 빠진 날에서 빠져 이름이 바뀐다.
        # 지금의 창 이름이 아닌 옛 기록은 받을 것이 없으니 지운다.
        guard.forget_except(day.isoformat() for day in names.values())

        def call(one: Callable[[], dict[date, Decimal]], start: date, end: date) -> dict[date, Decimal]:
            name = names[(start, end)]
            try:
                return guard.call(one, day=name, key=name.isoformat())
            except MarketDataError:
                return {}

        # 창마다 저장해, 뒤 창이 실패해도 받은 창은 다시 부르지 않는다.
        for start, end, closes in call_by_window(windows, fetch, call):
            name = names[(start, end)]
            guard.storage(
                lambda found=closes: self._index_closes.update(_MARKET, index, found),
                day=name,
                key=name.isoformat(),
            )
            added += closes
        absent = sorted(raw_days - stored.keys() - set(added))
        if absent:
            _LOG.warning("%s has no close on trading days %s", name, absent)
        guard.finish()
        _LOG.info("%s collected=%d", name, len(added))
        return tuple(sorted(added))

    def collect_interest_rates(self) -> tuple[date, ...]:
        """빠진 날의 CD 91일 금리를 받아 새로 저장한 날을 돌려준다."""
        guard = self._rate_guard
        guard.start()
        settled = self._last_settled_day()
        if settled < _FIRST_DAY:
            return ()
        stored = guard.storage(lambda: self._index_closes.read(_MARKET, _RATE, _FIRST_DAY, settled))
        trading_days = guard.storage(lambda: self._read_closes(settled))
        last = max(stored, default=_FIRST_DAY - timedelta(days=1))
        missing = [
            day
            for day in _weekdays(max(_FIRST_DAY, last - _RATE_LOOKBACK), settled)
            if day > last or (day in trading_days and day not in stored)
        ]
        added: tuple[date, ...] = ()
        if missing:
            place = {"day": missing[0], "key": missing[0].isoformat()}
            try:
                rates = guard.call(
                    lambda: self._kis_source.get_cd91_rates(missing[0], missing[-1]), **place
                )
            except MarketDataError:
                rates = {}
            guard.storage(lambda: self._index_closes.update(_MARKET, _RATE, rates), **place)
            added = tuple(sorted(rates.keys() - stored.keys()))
        if not added and settled - last > _RATE_LOOKBACK:
            _LOG.warning("interest_rate has no rate after %s", last)
        guard.finish()
        _LOG.info("interest_rate collected=%d", len(added))
        return added

    def collect_security_groups(self) -> GroupResult:
        """증권그룹을 모르는 종목만 받는다."""
        guard = self._group_guard
        guard.start()
        known = guard.storage(lambda: self._groups.read(_MARKET))
        ranges = guard.storage(lambda: self._raw_bars.listed_ranges(_MARKET, start=_FIRST_DAY))
        unknown = [item for item in ranges if item.symbol not in known]
        unknown.sort(key=lambda item: item.symbol)
        unknown = guard.in_turn(unknown, lambda item: item.symbol)
        collected: list[Instrument] = []
        failed: list[Instrument] = []
        for batch in batched(unknown, self._flush_every):
            groups: dict[str, str] = {}
            try:
                for instrument in batch:
                    try:
                        groups[instrument.symbol] = guard.call(
                            lambda item=instrument: self._kis_source.get_security_group(item),
                            symbol=instrument.symbol,
                            key=instrument.symbol,
                            skippable=True,
                        )
                    except MarketDataError as error:
                        if error.kind is not FailureKind.NOT_READY:
                            failed.append(instrument)
                    else:
                        collected.append(instrument)
            finally:
                guard.storage(lambda found=groups: self._groups.update(_MARKET, found))
        guard.finish()
        _LOG.info("security_group collected=%d failed=%d", len(collected), len(failed))
        return GroupResult(collected=tuple(collected), failed=tuple(failed))

    def collect_adjusted(self) -> AdjustedResult:
        """원주가에 나온 모든 종목의 수정주가를 빠진 것만 받는다."""
        guard = self._adjusted_guard
        guard.start()
        plans = guard.in_turn(
            guard.storage(self._plan_adjusted), lambda plan: plan.instrument.symbol
        )
        replaced: list[Instrument] = []
        updated: list[Instrument] = []
        empty: list[Instrument] = []
        failed: list[Instrument] = []
        for plan_batch in batched(plans, self._flush_every):
            stored = guard.storage(lambda chosen=plan_batch: self._read_overlaps(chosen))
            batch = _Batch()
            try:
                for plan in plan_batch:

                    def call[T](fetch: Callable[[], T], chosen: _Plan = plan) -> T:
                        return guard.call(
                            fetch,
                            day=chosen.target,
                            symbol=chosen.instrument.symbol,
                            key=chosen.instrument.symbol,
                            skippable=True,
                        )

                    try:
                        days, is_full = self._fetch_adjusted(
                            plan, stored.get(plan.instrument, {}), call
                        )
                    except MarketDataError as error:
                        if error.kind is not FailureKind.NOT_READY:
                            failed.append(plan.instrument)
                        continue
                    if is_full and not days:
                        empty.append(plan.instrument)
                        if not plan.may_be_empty:
                            continue
                    old_days = stored.get(plan.instrument, {})
                    new_days = days if is_full else _only_new(days, old_days)
                    if new_days:
                        (replaced if is_full else updated).append(plan.instrument)
                        (batch.replaced if is_full else batch.updated)[plan.instrument] = new_days
                    last = max((item.day for item in days), default=plan.target)
                    batch.progress[plan.instrument.symbol] = AdjustedProgress(
                        since=plan.since,
                        through=last if plan.is_listed else plan.target,
                        shares_through=plan.shares_through,
                        is_empty=not days,
                    )
            finally:
                self._flush_adjusted(batch)
        guard.finish()
        result = AdjustedResult(
            replaced=tuple(replaced),
            updated=tuple(updated),
            empty=tuple(empty),
            failed=tuple(failed),
        )
        _LOG.info(
            "daily_adjusted replaced=%d updated=%d empty=%d failed=%d",
            len(replaced),
            len(updated),
            len(empty),
            len(failed),
        )
        return result

    def _fetch_raw(self, day: date) -> DataGoKrDailyPrices:
        today = _local_date(self._clock())
        try:
            used = self._calls.read(_MARKET, _RAW_SOURCE, today)
            if used + _CALLS_PER_RAW_DAY > self._raw_call_limit:
                raise MarketDataError(
                    f"{used} calls were already made on {today}",
                    kind=FailureKind.DAILY_LIMIT,
                    code="CALL_BUDGET",
                )
            # 부르다가 꺼져도 덜 세지 않도록 먼저 적는다.
            self._calls.add(_MARKET, _RAW_SOURCE, today, _CALLS_PER_RAW_DAY)
        except (StorageError, OSError) as error:
            raise storage_failure(error) from error
        return self._raw_source.get_daily_prices(day)

    def _write_raw_diff(self, prices: DataGoKrDailyPrices, source: str) -> None:
        """그날의 임시 값과 받은 확정 값을 견줘 차이를 적는다."""
        day = prices.day
        diff = _raw_diff(
            day,
            source,
            self._raw_bars.read_bars(_MARKET, day, day),
            self._raw_bars.read_listed_shares(_MARKET, day, day),
            prices,
        )
        self._raw_diffs.write(_MARKET, diff)
        _LOG.info(
            "daily_raw %s provisional=%s compared=%d differences=%d only_provisional=%d "
            "only_final=%d",
            day,
            source,
            diff.compared,
            len(diff.differences),
            len(diff.only_provisional),
            len(diff.only_final),
        )

    def _last_stored_raw_day(self, until: date) -> date | None:
        """until까지 저장된 원주가의 마지막 날. 없으면 None이다."""
        if until < _FIRST_DAY:
            return None
        return max(self._raw_bars.stored_days(_MARKET, _FIRST_DAY, until), default=None)

    def _last_settled_day(self) -> date:
        now = self._clock()
        day = _local_date(now)
        return day if is_session_settled(day, now) else day - timedelta(days=1)

    def _read_closes(self, until: date) -> dict[date, Decimal]:
        return self._index_closes.read(_MARKET, _INDEX, _FIRST_DAY, until)

    def _plan_adjusted(self) -> list[_Plan]:
        """더 받을 것이 있는 종목을 찾는다."""
        ranges = self._raw_bars.listed_ranges(_MARKET, start=_FIRST_DAY)
        settled = self._last_settled_day()
        if not ranges or settled < _FIRST_DAY:
            return []
        raw_latest = max(last for _, last in ranges.values())
        latest = max([raw_latest, *self._read_closes(settled)])
        progress = self._progress.read(_MARKET)
        incomplete = self._adjusted_bars.incomplete_symbols(_MARKET)
        stored = self._adjusted_bars.last_days(_MARKET)
        changed = self._changed_shares(ranges, progress, raw_latest)
        shares_limit = self._last_final_raw_day(raw_latest)
        plans: list[_Plan] = []
        checked: dict[str, AdjustedProgress] = {}
        for instrument, (first, raw_last) in ranges.items():
            shares_through = min(raw_last, shares_limit)
            symbol = instrument.symbol
            record = progress.get(symbol)
            is_listed = raw_last == raw_latest
            target = latest if is_listed else raw_last
            is_broken = symbol in incomplete
            is_stored = instrument in stored
            needs_full = (
                record is None
                or is_broken
                or first < record.since
                or instrument in changed
                or not (is_stored or record.is_empty)
            )
            if not needs_full and record.through >= target:
                if record.shares_through < shares_through:
                    checked[symbol] = replace(record, shares_through=shares_through)
                continue
            overlap_from = None if needs_full or not is_stored else stored[instrument][1]
            plans.append(
                _Plan(
                    instrument=instrument,
                    since=first,
                    target=target,
                    raw_last=raw_last,
                    shares_through=shares_through,
                    is_listed=is_listed,
                    overlap_from=overlap_from,
                    may_be_empty=not (is_listed or is_stored or is_broken),
                )
            )
        self._progress.update(_MARKET, checked)
        plans.sort(key=lambda plan: plan.instrument.symbol)
        return plans

    def _last_final_raw_day(self, raw_latest: date) -> date:
        """가장 이른 임시 날 앞의 마지막 확정 날. 임시 날이 없으면 raw_latest다."""
        provisional = self._raw_bars.provisional_days(_MARKET, _FIRST_DAY, raw_latest)
        if not provisional:
            return raw_latest
        earliest = min(provisional)
        if earliest <= _FIRST_DAY:
            return _FIRST_DAY - timedelta(days=1)
        before = self._raw_bars.stored_days(_MARKET, _FIRST_DAY, earliest - timedelta(days=1))
        return max(before, default=_FIRST_DAY - timedelta(days=1))

    def _changed_shares(
        self,
        ranges: Mapping[Instrument, tuple[date, date]],
        progress: Mapping[str, AdjustedProgress],
        raw_latest: date,
    ) -> set[Instrument]:
        """마지막으로 확인한 날 뒤로 상장주식수가 바뀐 주식을 찾는다."""
        waiting: dict[date, list[str]] = {}
        for instrument, (_, raw_last) in ranges.items():
            record = progress.get(instrument.symbol)
            # ETF는 설정과 환매로 거의 날마다 바뀌어 신호가 되지 못한다.
            if record is None or instrument.asset_class is AssetClass.ETF:
                continue
            if record.shares_through < raw_last:
                waiting.setdefault(record.shares_through, []).append(instrument.symbol)
        changed: set[Instrument] = set()
        for checked_day, symbols in waiting.items():
            shares = self._raw_bars.read_listed_shares(_MARKET, checked_day, raw_latest, symbols)
            changed |= {item for item, counts in shares.items() if len(set(counts.values())) > 1}
        return changed

    def _read_overlaps(self, plans: Sequence[_Plan]) -> dict[Instrument, dict[date, AdjustedDay]]:
        """겹쳐 받을 종목마다 저장된 날을 돌려준다."""
        starts = {p.instrument: p.overlap_from for p in plans if p.overlap_from is not None}
        if not starts:
            return {}
        days = self._adjusted_bars.read_days(
            _MARKET,
            min(starts.values()),
            max(plan.target for plan in plans),
            [instrument.symbol for instrument in starts],
        )
        return {
            instrument: {item.day: item for item in items if item.day >= starts[instrument]}
            for instrument, items in days.items()
        }

    def _fetch_adjusted(
        self, plan: _Plan, stored: Mapping[date, AdjustedDay], call: _Call
    ) -> tuple[tuple[AdjustedDay, ...], bool]:
        """받은 날과, 그것이 전체 기간인지를 돌려준다. 공급원은 call로 창마다 부른다."""
        if plan.overlap_from is not None:
            days = self._adjusted_days(plan.instrument, plan.overlap_from, plan.target, call)
            found = {item.day: item for item in days}
            is_same = all(day in found and found[day].bar == old.bar for day, old in stored.items())
            has_event = any(
                item.ex_code is not None or item.split_rate is not None
                for item in _only_new(days, stored)
            )
            if is_same and not has_event:
                return days, False
        return self._adjusted_days(plan.instrument, plan.since, plan.target, call), True

    def _adjusted_days(
        self, instrument: Instrument, start: date, end: date, call: _Call
    ) -> tuple[AdjustedDay, ...]:
        """양 끝을 포함한 기간을 창마다 따로 불러 이어 붙인다. 실패한 창만 다시 부른다."""
        windows = split_windows(start, end, _ADJUSTED_WINDOW_DAYS)
        results = call_by_window(
            windows,
            lambda since, until: self._adjusted_window(instrument, since, until),
            lambda one, _first, _last: call(one),
        )
        return tuple(item for _, _, days in results for item in days)

    def _adjusted_window(
        self, instrument: Instrument, start: date, end: date
    ) -> tuple[AdjustedDay, ...]:
        records = self._kis_source.get_daily_records(
            instrument, _midnight(start), _midnight(end + timedelta(days=1))
        )
        days = tuple(
            AdjustedDay(
                day=record.day,
                bar=record.bar,
                ex_code=record.ex_code,
                split_rate=record.split_rate,
            )
            for record in records
        )
        try:
            check_adjusted_days(instrument, days)
        except DailyBarError as error:
            raise MarketDataError(
                str(error), kind=FailureKind.INSTRUMENT, code=type(error).__name__
            ) from error
        return days

    def _flush_adjusted(self, batch: _Batch) -> None:
        # 진행을 나중에 써야, 사이에 멈춰도 받지 않은 것을 받았다고 남기지 않는다.
        def write() -> None:
            self._adjusted_bars.replace(_MARKET, batch.replaced)
            self._adjusted_bars.update(_MARKET, batch.updated)
            self._progress.update(_MARKET, batch.progress)

        self._adjusted_guard.storage(write)


def _raw_diff(
    day: date,
    source: str,
    bars: Mapping[Instrument, tuple[Bar, ...]],
    shares: Mapping[Instrument, Mapping[date, int]],
    prices: DataGoKrDailyPrices,
) -> RawDayDiff:
    """저장된 임시 값과 받은 확정 값의 차이. 종목은 코드로 맞춘다."""
    old_bars = {item.symbol: found[0] for item, found in bars.items() if found}
    old = {item.symbol for item in shares}
    old_shares = {item.symbol: counts[day] for item, counts in shares.items()}
    new_bars = {bar.instrument.symbol: bar for bar in prices.bars}
    new_shares = {item.symbol: count for item, count in prices.listed_shares.items()}
    new = set(new_shares)
    differences: list[RawValueDiff] = []
    for symbol in sorted(old & new):
        before, after = old_bars.get(symbol), new_bars.get(symbol)
        if (before is None) != (after is None):
            differences.append(
                RawValueDiff(
                    symbol=symbol,
                    field="traded",
                    provisional=str(before is not None).lower(),
                    final=str(after is not None).lower(),
                )
            )
        elif before is not None and after is not None:
            for name in _PRICE_FIELDS:
                if getattr(before, name) != getattr(after, name):
                    differences.append(
                        RawValueDiff(
                            symbol=symbol,
                            field=name,
                            provisional=str(getattr(before, name)),
                            final=str(getattr(after, name)),
                        )
                    )
        if old_shares[symbol] != new_shares[symbol]:
            differences.append(
                RawValueDiff(
                    symbol=symbol,
                    field="listed_shares",
                    provisional=str(old_shares[symbol]),
                    final=str(new_shares[symbol]),
                )
            )
    return RawDayDiff(
        day=day,
        provisional_source=source,
        final_source=_RAW_SOURCE,
        compared=len(old & new),
        only_provisional=tuple(sorted(old - new)),
        only_final=tuple(sorted(new - old)),
        differences=tuple(differences),
    )


def _only_new(
    days: Iterable[AdjustedDay], stored: Mapping[date, AdjustedDay]
) -> tuple[AdjustedDay, ...]:
    return tuple(item for item in days if item.day not in stored)


def _runs(missing: Sequence[date], stored: Iterable[date]) -> list[tuple[date, date]]:
    """사이에 저장된 날이 없는 빠진 날끼리 묶어 첫날과 마지막 날을 돌려준다."""
    runs: list[tuple[date, date]] = []
    marks = sorted([(day, True) for day in missing] + [(day, False) for day in stored])
    is_open = False
    for day, is_missing in marks:
        if is_missing and is_open:
            runs[-1] = (runs[-1][0], day)
        elif is_missing:
            runs.append((day, day))
        is_open = is_missing
    return runs


def _weekdays(start: date, end: date) -> list[date]:
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [day for day in days if _is_weekday(day)]


def _is_weekday(day: date) -> bool:
    return day.weekday() < 5


def _local_date(moment: datetime) -> date:
    return moment.astimezone(_MARKET.timezone).date()


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), _MARKET.timezone)
