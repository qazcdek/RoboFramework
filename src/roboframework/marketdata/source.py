"""시장 데이터 공급원에 대한 추상 클래스.

@doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
"""

import enum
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


class FailureKind(enum.StrEnum):
    """시장 데이터 실패의 종류. 부르는 쪽은 이 값만 보고 처리를 고른다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """

    AUTH = "AUTH"
    RATE_LIMIT = "RATE_LIMIT"
    DAILY_LIMIT = "DAILY_LIMIT"
    TRANSIENT = "TRANSIENT"
    INSTRUMENT = "INSTRUMENT"
    MALFORMED = "MALFORMED"
    STORAGE = "STORAGE"
    NOT_READY = "NOT_READY"
    UNKNOWN = "UNKNOWN"


class MarketDataError(Exception):
    """시장 데이터 실패의 기본 예외. kind는 실패의 종류, code는 공급원의 응답 코드다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """

    _default_kind = FailureKind.UNKNOWN

    def __init__(
        self, *args: object, kind: FailureKind | None = None, code: str | None = None
    ) -> None:
        if kind is not None and not isinstance(kind, FailureKind):
            raise TypeError(f"kind must be FailureKind, got {type(kind).__name__}")
        if code is not None and not isinstance(code, str):
            raise TypeError(f"code must be str or None, got {type(code).__name__}")
        super().__init__(*args)
        self._kind = self._default_kind if kind is None else kind
        self._code = code

    @property
    def kind(self) -> FailureKind:
        """실패의 종류."""
        return self._kind

    @property
    def code(self) -> str | None:
        """공급원의 응답 코드. 없으면 None."""
        return self._code


class UnsupportedRequestError(MarketDataError):
    """공급원이 다루지 않는 시장이나 봉 주기를 요청했다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """


class InstrumentNotFoundError(MarketDataError):
    """없는 종목을 요청했다. 종류는 INSTRUMENT다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """

    _default_kind = FailureKind.INSTRUMENT


def malformed_error(message: str) -> MarketDataError:
    """약속한 형식과 다른 응답이나 결과의 예외를 만든다. 종류는 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    return MarketDataError(message, kind=FailureKind.MALFORMED)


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
                raise malformed_error(f"implementation returned {type(info).__name__}")
            if info.instrument.market is not market:
                raise malformed_error(f"{info.instrument} is not in market {market}")
            if info.instrument in seen:
                raise malformed_error(f"{info.instrument} is listed twice")
            seen.add(info.instrument)
        return infos

    def get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        """종목 하나의 정보를 돌려준다."""
        self._check_market(market)
        require_text(symbol, "symbol")
        info = self._get_instrument(market, symbol)
        if not isinstance(info, InstrumentInfo):
            raise malformed_error(f"implementation returned {type(info).__name__}")
        if info.instrument.market is not market or info.instrument.symbol != symbol:
            raise malformed_error(f"asked for {market}:{symbol}, got {info.instrument}")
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
                raise malformed_error(f"implementation returned {type(bar).__name__}")
            if bar.instrument != instrument or bar.interval is not interval:
                raise malformed_error(f"bar of {bar.instrument} {bar.interval} was not requested")
            if not start <= bar.start < end:
                raise malformed_error(f"bar at {bar.start} is outside [{start}, {end})")
            if previous is not None and bar.start <= previous:
                raise malformed_error(f"bar at {bar.start} is not after {previous}")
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
