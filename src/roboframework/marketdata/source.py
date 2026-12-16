"""시장 데이터 공급원에 대한 추상 클래스.

@doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import datetime

from roboframework.market import (
    Bar,
    BarInterval,
    Instrument,
    InstrumentInfo,
    Market,
    require_aware,
    require_text,
)


class MarketDataError(Exception):
    """시장 데이터 실패의 기본 예외.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """


class UnsupportedRequestError(MarketDataError):
    """공급원이 다루지 않는 시장이나 봉 주기를 요청했다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """


class InstrumentNotFoundError(MarketDataError):
    """없는 종목을 요청했다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """


class MarketDataSource(ABC):
    """시장 데이터 공급원 하나에 대한 추상 클래스. 구현은 추상 속성과 보호 메서드만 채운다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """

    @property
    @abstractmethod
    def markets(self) -> frozenset[Market]:
        """다루는 시장."""

    @property
    @abstractmethod
    def intervals(self) -> frozenset[BarInterval]:
        """줄 수 있는 봉 주기."""

    def list_instruments(self, market: Market) -> tuple[InstrumentInfo, ...]:
        """시장의 종목 목록을 돌려준다."""
        self._check_market(market)
        infos = tuple(self._list_instruments(market))
        seen: set[Instrument] = set()
        for info in infos:
            if not isinstance(info, InstrumentInfo):
                raise MarketDataError(f"implementation returned {type(info).__name__}")
            if info.instrument.market is not market:
                raise MarketDataError(f"{info.instrument} is not in market {market}")
            if info.instrument in seen:
                raise MarketDataError(f"{info.instrument} is listed twice")
            seen.add(info.instrument)
        return infos

    def get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        """종목 하나의 정보를 돌려준다."""
        self._check_market(market)
        require_text(symbol, "symbol")
        info = self._get_instrument(market, symbol)
        if not isinstance(info, InstrumentInfo):
            raise MarketDataError(f"implementation returned {type(info).__name__}")
        if info.instrument.market is not market or info.instrument.symbol != symbol:
            raise MarketDataError(f"asked for {market}:{symbol}, got {info.instrument}")
        return info

    def get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> tuple[Bar, ...]:
        """start 이상 end 미만에 시작하는 봉을 시각 순서로 돌려준다."""
        self._check_bar_request(instrument, interval, start, end)
        bars = tuple(self._get_bars(instrument, interval, start, end))
        previous: datetime | None = None
        for bar in bars:
            if not isinstance(bar, Bar):
                raise MarketDataError(f"implementation returned {type(bar).__name__}")
            if bar.instrument != instrument or bar.interval is not interval:
                raise MarketDataError(f"bar of {bar.instrument} {bar.interval} was not requested")
            if not start <= bar.start < end:
                raise MarketDataError(f"bar at {bar.start} is outside [{start}, {end})")
            if previous is not None and bar.start <= previous:
                raise MarketDataError(f"bar at {bar.start} is not after {previous}")
            previous = bar.start
        return bars

    def _check_bar_request(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> None:
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        if not isinstance(interval, BarInterval):
            raise TypeError(f"interval must be BarInterval, got {type(interval).__name__}")
        require_aware(start, "start")
        require_aware(end, "end")
        if start >= end:
            raise ValueError(f"start {start} must be before end {end}")
        self._check_market(instrument.market)
        if interval not in self.intervals:
            raise UnsupportedRequestError(f"interval {interval} is not supported")

    def _check_market(self, market: Market) -> None:
        if not isinstance(market, Market):
            raise TypeError(f"market must be Market, got {type(market).__name__}")
        if market not in self.markets:
            raise UnsupportedRequestError(f"market {market} is not supported")

    @abstractmethod
    def _list_instruments(self, market: Market) -> Iterable[InstrumentInfo]:
        """공급원에서 시장의 종목 목록을 받는다."""

    @abstractmethod
    def _get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        """공급원에서 종목 하나를 받는다. 없으면 InstrumentNotFoundError를 낸다."""

    @abstractmethod
    def _get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> Iterable[Bar]:
        """공급원에서 봉을 받는다."""
