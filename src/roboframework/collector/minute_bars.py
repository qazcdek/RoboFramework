"""국내 1분봉을 하루치씩 받아 쌓는 수집기.

@doc: knowledge/semantic/design/Data.md#5-1분봉-수집기
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby

from roboframework.collector.failures import (
    CollectionStopped,
    FailureGuard,
    failure_reason,
    in_turn,
)
from roboframework.market import Bar, BarInterval, Instrument, Market, require_aware
from roboframework.marketdata import FailureKind, MarketDataError, MarketDataSource
from roboframework.storage import (
    CollectionLog,
    CollectionRecord,
    CollectionStatus,
    MinuteBarError,
    MinuteBarStore,
    StopLog,
    StopRecord,
    check_minute_bars,
)

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
# 애프터마켓의 마지막 봉이 끝나는 20시에, 공급원에 다 반영될 여유 30분을 더한 시각.
_SETTLED_AT = time(20, 30)
# 하루만 받으라고 해도 최근에 실패한 종목을 알 수 있도록 더 거슬러 볼 기간.
_FAILURE_LOOKBACK = timedelta(days=14)


class SessionNotSettledError(ValueError):
    """아직 장이 끝나지 않은 날을 받으려 했다.

    @doc: knowledge/semantic/design/Data.md#54-하루-받기
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class MissingDay:
    """받을 종목이 남은 거래일.

    @doc: knowledge/semantic/design/Data.md#53-빠진-날-찾기
    """

    day: date
    instruments: tuple[Instrument, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class DayResult:
    """하루 받기의 결과. 이번에 공급원에서 받은 종목만 담는다.

    @doc: knowledge/semantic/design/Data.md#54-하루-받기
    """

    day: date
    received: tuple[Instrument, ...] = ()
    empty: tuple[Instrument, ...] = ()
    failed: tuple[Instrument, ...] = ()
    unavailable: bool = False


def is_session_settled(day: date, now: datetime) -> bool:
    """now에 그날의 국내 장이 끝나 하루치가 다 모였으면 참.

    @doc: knowledge/semantic/design/Data.md#51-장이-끝난-날
    """
    require_aware(now, "now")
    return now >= datetime.combine(day, _SETTLED_AT, _MARKET.timezone)


class MinuteBarCollector:
    """공급원에서 1분봉을 받아 저장소와 수집 기록에 쌓는다.

    @doc: knowledge/semantic/design/Data.md#52-만들기
    """

    def __init__(
        self,
        *,
        source: MarketDataSource,
        bars: MinuteBarStore,
        log: CollectionLog,
        stops: StopLog,
        calendar_instruments: Sequence[Instrument],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        flush_every: int = 100,
    ) -> None:
        if _MARKET not in source.markets:
            raise ValueError(f"source does not support market {_MARKET}")
        for interval in (BarInterval.MINUTE_1, BarInterval.DAY):
            if interval not in source.intervals:
                raise ValueError(f"source does not support interval {interval}")
        if not calendar_instruments:
            raise ValueError("calendar_instruments must not be empty")
        _check_instruments(calendar_instruments)
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        self._source = source
        self._bars = bars
        self._log = log
        self._calendar_instruments = tuple(calendar_instruments)
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._flush_every = flush_every
        self._guard = FailureGuard(
            collector="minute_bars", stops=stops, clock=self._clock, sleep=sleep, on_stop=on_stop
        )

    def find_missing(
        self, instruments: Sequence[Instrument], start: date, end: date
    ) -> tuple[MissingDay, ...]:
        """start부터 end까지 장이 끝난 거래일 가운데 받을 종목이 남은 날을 찾는다."""
        _check_instruments(instruments)
        if start > end:
            raise ValueError(f"start {start} must not be after end {end}")
        self._guard.start()
        missing = []
        for day in self._trading_days(start, end):
            pending = self._pending(instruments, day)
            if pending:
                missing.append(MissingDay(day=day, instruments=pending))
        return tuple(missing)

    def collect_day(self, instruments: Sequence[Instrument], day: date) -> DayResult:
        """그날 아직 끝나지 않은 종목을 받아 저장한다."""
        _check_instruments(instruments)
        if not is_session_settled(day, self._clock()):
            raise SessionNotSettledError(f"the session of {day} is not settled yet")
        self._guard.start()
        pending = self._pending(instruments, day)
        # 전에 저장한 봉은 공급원이 지금도 그날을 준다는 근거가 아니므로 늘 거짓에서 시작한다.
        source_has_day = False
        outcome: dict[CollectionStatus, list[Instrument]] = {s: [] for s in CollectionStatus}
        received: dict[Instrument, Sequence[Bar]] = {}
        records: dict[str, CollectionRecord] = {}
        unavailable = False
        for instrument in pending:
            error_text = None
            bars: Sequence[Bar] = ()
            try:
                bars, source_has_day = self._guard.call(
                    lambda item=instrument, known=source_has_day: self._fetch(item, day, known),
                    day=day,
                    symbol=instrument.symbol,
                    skippable=True,
                )
            except MarketDataError as error:
                if error.kind is FailureKind.NOT_READY:
                    continue
                status = CollectionStatus.FAILED
                error_text = failure_reason(error)
            except CollectionStopped as stop:
                if stop.may_be_item:
                    # 적어 두어야 다음 실행에서 이 종목 앞에서 다시 멈추지 않고 뒤로 미룬다.
                    records[instrument.symbol] = CollectionRecord(
                        status=CollectionStatus.FAILED,
                        collected_at=self._clock(),
                        error=stop.reason,
                    )
                self._flush(day, received, records)
                raise
            else:
                if not source_has_day:
                    unavailable = True
                    break
                status = CollectionStatus.RECEIVED if bars else CollectionStatus.EMPTY
            if bars:
                received[instrument] = bars
            outcome[status].append(instrument)
            records[instrument.symbol] = CollectionRecord(
                status=status,
                collected_at=self._clock(),
                bar_count=len(bars),
                error=error_text,
            )
            if len(records) >= self._flush_every:
                self._flush(day, received, records)
                received, records = {}, {}
        self._flush(day, received, records)
        self._guard.finish()
        result = DayResult(
            day=day,
            received=tuple(outcome[CollectionStatus.RECEIVED]),
            empty=tuple(outcome[CollectionStatus.EMPTY]),
            failed=tuple(outcome[CollectionStatus.FAILED]),
            unavailable=unavailable,
        )
        _LOG.info(
            "%s received=%d empty=%d failed=%d unavailable=%s",
            day,
            len(result.received),
            len(result.empty),
            len(result.failed),
            unavailable,
        )
        return result

    def collect_days(
        self, instruments: Sequence[Instrument], start: date, end: date
    ) -> tuple[DayResult, ...]:
        """빠진 날을 오랜 날부터 받는다. 멈췄으면 다시 불러 이어 받는다."""
        missing_days = self.find_missing(instruments, start, end)
        unresolved = self._unresolved_failures(start, end) if missing_days else {}
        untried: dict[tuple[date, Instrument], datetime | None] = {}
        failed: dict[tuple[date, Instrument], datetime | None] = {}
        for missing in missing_days:
            records = self._read_records(missing.day)
            for item in missing.instruments:
                record = records.get(item.symbol)
                if record is not None and record.status is CollectionStatus.FAILED:
                    failed[missing.day, item] = record.collected_at
                else:
                    # 새 날이라도 풀리지 않은 종목이면, 앞에서 멈추지 않게 실패한 것과 함께 세운다.
                    untried[missing.day, item] = unresolved.get(item.symbol)
        # 차례가 같으면 새 날이 먼저다. 한 날만 늘 실패하는 종목의 다른 날이 밀리지 않는다.
        failed_at = untried | failed
        turns = groupby(in_turn(failed_at, failed_at.get), key=lambda turn: turn[0])
        return tuple(self.collect_day([item for _, item in group], day) for day, group in turns)

    def _unresolved_failures(self, start: date, end: date) -> dict[str, datetime]:
        """마지막 시도가 실패한 종목의 그 시각을 돌려준다. 받을 기간보다 앞의 기록도 본다."""
        latest: dict[str, CollectionRecord] = {}
        day = start - _FAILURE_LOOKBACK
        while day <= end:
            for symbol, record in self._read_records(day).items():
                if symbol not in latest or record.collected_at > latest[symbol].collected_at:
                    latest[symbol] = record
            day += timedelta(days=1)
        return {
            symbol: record.collected_at
            for symbol, record in latest.items()
            if record.status is CollectionStatus.FAILED
        }

    def _trading_days(self, start: date, end: date) -> list[date]:
        now = self._clock()
        while end >= start and not is_session_settled(end, now):
            end -= timedelta(days=1)
        if end < start:
            return []
        after = end + timedelta(days=1)
        days: set[date] = set()
        for instrument in self._calendar_instruments:
            bars = self._guard.call(
                lambda item=instrument: self._source.get_bars(
                    item, BarInterval.DAY, _midnight(start), _midnight(after)
                ),
                symbol=instrument.symbol,
            )
            days.update(bar.start.astimezone(_MARKET.timezone).date() for bar in bars)
        return sorted(days)

    def _pending(self, instruments: Sequence[Instrument], day: date) -> tuple[Instrument, ...]:
        """그날 아직 끝나지 않은 종목을 돌려준다."""
        records = self._read_records(day)
        stored = self._guard.storage(lambda: self._bars.stored_symbols(_MARKET, day), day=day)

        def is_done(symbol: str) -> bool:
            record = records.get(symbol)
            if record is None or not record.status.is_done:
                return False
            return record.status is CollectionStatus.EMPTY or symbol in stored

        return tuple(item for item in instruments if not is_done(item.symbol))

    def _read_records(self, day: date) -> dict[str, CollectionRecord]:
        return self._guard.storage(lambda: self._log.read(_MARKET, day), day=day)

    def _fetch(
        self, instrument: Instrument, day: date, source_has_day: bool
    ) -> tuple[tuple[Bar, ...], bool]:
        """저장할 수 있는 봉과, 공급원이 그날을 주는지를 돌려준다."""
        bars = self._minute_bars(instrument, day)
        try:
            check_minute_bars(instrument, day, bars)
        except MinuteBarError as error:
            raise MarketDataError(
                str(error), kind=FailureKind.INSTRUMENT, code=type(error).__name__
            ) from error
        # 휴장일과 보관 기간이 지난 날도 빈 결과라, 거래 없음으로 적기 전에 가린다.
        return bars, bool(bars) or source_has_day or self._source_has_day(day)

    def _minute_bars(self, instrument: Instrument, day: date) -> tuple[Bar, ...]:
        return self._source.get_bars(
            instrument, BarInterval.MINUTE_1, _midnight(day), _midnight(day + timedelta(days=1))
        )

    def _source_has_day(self, day: date) -> bool:
        return any(self._minute_bars(item, day) for item in self._calendar_instruments)

    def _flush(
        self,
        day: date,
        received: dict[Instrument, Sequence[Bar]],
        records: dict[str, CollectionRecord],
    ) -> None:
        # 봉을 먼저 써야, 사이에 멈춰도 봉 없이 받았다는 기록이 남지 않는다.
        if received:
            self._guard.storage(lambda: self._bars.replace(_MARKET, day, received), day=day)
        if records:
            self._guard.storage(lambda: self._log.update(_MARKET, day, records), day=day)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), _MARKET.timezone)


def _check_instruments(instruments: Sequence[Instrument]) -> None:
    symbols = set()
    for instrument in instruments:
        if instrument.market is not _MARKET or instrument.asset_class.is_derivative:
            raise ValueError(f"{instrument.symbol} is not a {_MARKET} stock or ETF")
        if instrument.symbol in symbols:
            raise ValueError(f"{instrument.symbol} is given twice")
        symbols.add(instrument.symbol)
