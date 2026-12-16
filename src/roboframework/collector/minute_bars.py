"""국내 1분봉을 하루치씩 받아 쌓는 수집기.

@doc: knowledge/semantic/design/Data.md#5-1분봉-수집기
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from roboframework.market import Bar, BarInterval, Instrument, Market, require_aware
from roboframework.marketdata import MarketDataError, MarketDataSource
from roboframework.storage import (
    CollectionLog,
    CollectionRecord,
    CollectionStatus,
    MinuteBarError,
    MinuteBarStore,
    check_minute_bars,
)

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
# 애프터마켓의 마지막 봉이 끝나는 20시에, 공급원에 다 반영될 여유 30분을 더한 시각.
_SETTLED_AT = time(20, 30)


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
        calendar_instruments: Sequence[Instrument],
        clock: Callable[[], datetime] | None = None,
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

    def find_missing(
        self, instruments: Sequence[Instrument], start: date, end: date
    ) -> tuple[MissingDay, ...]:
        """start부터 end까지 장이 끝난 거래일 가운데 받을 종목이 남은 날을 찾는다."""
        _check_instruments(instruments)
        if start > end:
            raise ValueError(f"start {start} must not be after end {end}")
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
                bars = self._minute_bars(instrument, day)
                check_minute_bars(instrument, day, bars)
                # 휴장일과 보관 기간이 지난 날도 빈 결과라, 거래 없음으로 적기 전에 가린다.
                if not bars and not source_has_day:
                    source_has_day = self._source_has_day(day)
                    if not source_has_day:
                        unavailable = True
                        break
                status = CollectionStatus.RECEIVED if bars else CollectionStatus.EMPTY
            except (MarketDataError, MinuteBarError) as error:
                status = CollectionStatus.FAILED
                bars = ()
                error_text = f"{type(error).__name__}: {error}"
                _LOG.warning("%s %s failed: %s", day, instrument.symbol, error_text)
            if bars:
                source_has_day = True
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
        return tuple(
            self.collect_day(missing.instruments, missing.day)
            for missing in self.find_missing(instruments, start, end)
        )

    def _trading_days(self, start: date, end: date) -> list[date]:
        now = self._clock()
        while end >= start and not is_session_settled(end, now):
            end -= timedelta(days=1)
        if end < start:
            return []
        days = {
            bar.start.astimezone(_MARKET.timezone).date()
            for instrument in self._calendar_instruments
            for bar in self._source.get_bars(
                instrument, BarInterval.DAY, _midnight(start), _midnight(end + timedelta(days=1))
            )
        }
        return sorted(days)

    def _pending(self, instruments: Sequence[Instrument], day: date) -> tuple[Instrument, ...]:
        """그날 아직 끝나지 않은 종목을 돌려준다."""
        records = self._log.read(_MARKET, day)
        stored = self._bars.stored_symbols(_MARKET, day)

        def is_done(symbol: str) -> bool:
            record = records.get(symbol)
            if record is None or not record.status.is_done:
                return False
            return record.status is CollectionStatus.EMPTY or symbol in stored

        return tuple(item for item in instruments if not is_done(item.symbol))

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
            self._bars.replace(_MARKET, day, received)
        if records:
            self._log.update(_MARKET, day, records)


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
