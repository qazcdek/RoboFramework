"""국내 상장 ETF 모두가 담은 종목을 날마다 받아 쌓는 수집기.

@doc: knowledge/semantic/design/Data.md#123-수집
"""

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from roboframework.collector.failures import CollectionStopped, FailureGuard, failure_reason
from roboframework.market import AssetClass, Instrument, InstrumentInfo, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import EtfComponents
from roboframework.storage import (
    EtfComponentStore,
    EtfHolding,
    EtfSnapshot,
    EtfStatus,
    FailureLog,
    StopLog,
    StopRecord,
)

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
# 줄어든 목록을 견줄 앞 날을 찾는 기간.
_COMPARE_LOOKBACK = timedelta(days=14)


class EtfComponentSource(Protocol):
    """종목 목록과 ETF 구성을 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#123-수집
    """

    def list_instruments(self, market: Market) -> tuple[InstrumentInfo, ...]:
        """시장의 종목 목록을 돌려준다."""

    def get_etf_components(self, instrument: Instrument) -> EtfComponents:
        """ETF가 지금 담은 종목과 비중을 돌려준다."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EtfCollection:
    """구성 받기의 결과. 이번에 물은 ETF만 담고, remaining은 그날 아직 못 받은 것이다.

    @doc: knowledge/semantic/design/Data.md#123-수집
    """

    day: date
    received: tuple[str, ...] = ()
    withheld: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    remaining: tuple[str, ...] = ()


class EtfComponentCollector:
    """오늘의 구성 가운데 없는 것만 받는다. 다 받은 날은 공급원을 부르지 않는다.

    @doc: knowledge/semantic/design/Data.md#123-수집
    """

    def __init__(
        self,
        *,
        source: EtfComponentSource,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        flush_every: int = 100,
    ) -> None:
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        self._source = source
        self._store = EtfComponentStore(data_dir)
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._flush_every = flush_every
        self._guard = FailureGuard(
            collector="etf_component",
            stops=StopLog(data_dir),
            clock=self._clock,
            sleep=sleep,
            on_stop=on_stop,
            failures=FailureLog(data_dir),
        )

    def collect(self) -> EtfCollection:
        """오늘 것을 받는다. ETF 하나 때문에 멈췄으면 나머지를 마친 뒤 알린다."""
        first_stop = self._guard.start_anyway()
        today = self._today()
        pending = self._pending(today)
        asked: dict[str, EtfSnapshot] = {}
        waiting: dict[str, EtfSnapshot] = {}
        has_item_stop = False
        ordered, order_stop = self._guard.in_turn_anyway(pending, lambda item: item)
        first_stop = first_stop or order_stop
        for symbol in ordered:
            try:
                snapshot = self._receive(symbol, today)
            except CollectionStopped as stop:
                if stop.may_be_item:
                    waiting[symbol] = self._failure(stop.reason)
                # 하나는 그 ETF 탓일 수 있지만, 둘째부터는 공급원 전체의 문제로 본다.
                is_one_item = stop.may_be_item and stop.record.kind != FailureKind.INSTRUMENT
                if has_item_stop or not is_one_item:
                    self._flush(today, waiting)
                    raise
                has_item_stop = True
                first_stop = first_stop or stop
                snapshot = waiting[symbol]
            if self._day_of(snapshot) != today:
                # 새 날의 것이다. 새 날의 실행이 목록부터 다시 받는다.
                waiting.pop(symbol, None)
                break
            asked[symbol] = waiting[symbol] = snapshot
            if len(waiting) >= self._flush_every:
                self._flush(today, waiting)
                waiting = {}
        self._flush(today, waiting)
        self._warn_shrunk(today, asked)
        if first_stop is not None:
            raise first_stop
        self._guard.finish()
        return self._result(today, asked)

    def _pending(self, day: date) -> tuple[str, ...]:
        """그날 받을 ETF. 처음이면 상장된 ETF의 목록을 받아 적는다."""
        pending = self._guard.storage(lambda: self._store.pending(_MARKET, day), day=day)
        if pending is not None:
            return pending
        infos = self._guard.call(lambda: self._source.list_instruments(_MARKET), day=day)
        etfs = {
            info.instrument.symbol: info.name
            for info in infos
            if info.instrument.asset_class is AssetClass.ETF
        }
        self._guard.storage(lambda: self._store.start_day(_MARKET, day, etfs), day=day)
        return tuple(sorted(etfs))

    def _receive(self, symbol: str, day: date) -> EtfSnapshot:
        try:
            return self._guard.call(
                lambda: self._fetch(symbol), day=day, symbol=symbol, key=symbol, skippable=True
            )
        except MarketDataError as error:
            return self._failure(failure_reason(error))

    def _fetch(self, symbol: str) -> EtfSnapshot:
        """저장할 수 있는 구성을 돌려준다. 이상한 응답은 그 ETF만의 실패로 바꾼다."""
        instrument = Instrument(symbol=symbol, market=_MARKET, asset_class=AssetClass.ETF)
        try:
            found = self._source.get_etf_components(instrument)
            return EtfSnapshot(
                received_at=self._clock(),
                component_count=found.component_count,
                holdings=tuple(
                    EtfHolding(symbol=item.symbol, name=item.name, weight=item.weight)
                    for item in found.components
                ),
            )
        except MarketDataError as error:
            if error.kind is not FailureKind.MALFORMED:
                raise
            # 형식이 정말 바뀌었으면 잇따라 세 번 나서 멈춘다.
            code = FailureKind.MALFORMED.name
            raise MarketDataError(str(error), kind=FailureKind.INSTRUMENT, code=code) from error
        except ValueError as error:
            code = type(error).__name__
            raise MarketDataError(str(error), kind=FailureKind.INSTRUMENT, code=code) from error

    def _failure(self, reason: str) -> EtfSnapshot:
        return EtfSnapshot(received_at=self._clock(), error=reason)

    def _flush(self, day: date, waiting: dict[str, EtfSnapshot]) -> None:
        # 자정 뒤에 난 실패는 그날의 기록이 아니다.
        ready = {name: item for name, item in waiting.items() if self._day_of(item) == day}
        self._guard.storage(lambda: self._store.add(_MARKET, day, ready), day=day)

    def _warn_shrunk(self, day: date, asked: dict[str, EtfSnapshot]) -> None:
        """앞 날보다 목록이 비거나 절반 아래로 준 ETF를 알린다. 실패해도 예외를 내지 않는다."""
        try:
            days = self._store.stored_days(
                _MARKET, day - _COMPARE_LOOKBACK, day - timedelta(days=1)
            )
            before = self._store.read_day(_MARKET, max(days)) if days else {}
        except Exception as error:
            # 알려 주는 기능이라, 어떤 까닭으로 실패해도 받은 결과를 바꾸지 않는다.
            _LOG.error("cannot compare ETF components with an earlier day: %r", error)
            return
        shrunk = [
            symbol
            for symbol, item in asked.items()
            if item.status is not EtfStatus.FAILED
            and symbol in before
            and len(item.holdings) * 2 < len(before[symbol].holdings)
        ]
        if shrunk:
            _LOG.warning("components shrank on %s: %s", day, ", ".join(shrunk))

    def _result(self, day: date, asked: dict[str, EtfSnapshot]) -> EtfCollection:
        groups: dict[EtfStatus, list[str]] = {status: [] for status in EtfStatus}
        for symbol, snapshot in asked.items():
            groups[snapshot.status].append(symbol)
        remaining = self._guard.storage(lambda: self._store.pending(_MARKET, day), day=day)
        result = EtfCollection(
            day=day,
            received=tuple(groups[EtfStatus.RECEIVED]),
            withheld=tuple(groups[EtfStatus.WITHHELD]),
            failed=tuple(groups[EtfStatus.FAILED]),
            remaining=remaining or (),
        )
        _LOG.info(
            "etf_component %s received=%d withheld=%d failed=%d remaining=%d",
            day,
            len(result.received),
            len(result.withheld),
            len(result.failed),
            len(result.remaining),
        )
        return result

    def _day_of(self, snapshot: EtfSnapshot) -> date:
        return snapshot.received_at.astimezone(_MARKET.timezone).date()

    def _today(self) -> date:
        return self._clock().astimezone(_MARKET.timezone).date()
