"""세 외부 연결과 투자 모델 명세가 함께 쓰는 공통 시장 타입.

@doc: knowledge/semantic/design/Connectors.md#3-공통-시장-타입
"""

import enum
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo


def require_decimal(value: object, name: str) -> Decimal:
    """값이 유한한 Decimal인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite, got {value}")
    return value


def require_aware(value: object, name: str) -> datetime:
    """값이 시간대가 있는 datetime인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be datetime, got {type(value).__name__}")
    if value.utcoffset() is None:
        raise ValueError(f"{name} must have a time zone")
    return value


def require_text(value: object, name: str) -> str:
    """값이 비지 않고 앞뒤 공백이 없는 문자열인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#31-값-검사-함수
    """
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty without surrounding spaces, got {value!r}")
    return value


def _require_type(value: object, expected: type, name: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{name} must be {expected.__name__}, got {type(value).__name__}")


class Currency(enum.StrEnum):
    """통화.

    @doc: knowledge/semantic/design/Connectors.md#32-시장과-통화
    """

    KRW = "KRW"
    USD = "USD"


class Market(enum.StrEnum):
    """종목이 거래되는 나라 단위 시장.

    @doc: knowledge/semantic/design/Connectors.md#32-시장과-통화
    """

    KR = "KR"
    US = "US"

    @property
    def timezone(self) -> ZoneInfo:
        """시장의 시간대."""
        return ZoneInfo(_MARKET_TIMEZONES[self])

    @property
    def currency(self) -> Currency:
        """시장의 거래 통화."""
        return _MARKET_CURRENCIES[self]


_MARKET_TIMEZONES = {Market.KR: "Asia/Seoul", Market.US: "America/New_York"}
_MARKET_CURRENCIES = {Market.KR: Currency.KRW, Market.US: Currency.USD}


class AssetClass(enum.StrEnum):
    """자산 종류.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """

    STOCK = "stock"
    ETF = "etf"
    OPTION = "option"
    FUTURE = "future"

    @property
    def is_derivative(self) -> bool:
        """옵션과 선물이면 참."""
        return self in (AssetClass.OPTION, AssetClass.FUTURE)


class OptionRight(enum.StrEnum):
    """옵션의 권리.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """

    CALL = "call"
    PUT = "put"


class _CachedHash:
    """해시를 세어 둘 슬롯 하나만 가진 바탕 클래스.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """

    __slots__ = ("_hash_value",)


@dataclass(frozen=True, slots=True, kw_only=True)
class Instrument(_CachedHash):
    """거래할 수 있는 종목 하나의 정체.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """

    market: Market
    symbol: str
    asset_class: AssetClass
    underlying: str | None = None
    expiry: date | None = None
    strike: Decimal | None = None
    right: OptionRight | None = None
    multiplier: Decimal = Decimal(1)

    def __post_init__(self) -> None:
        _require_type(self.market, Market, "market")
        require_text(self.symbol, "symbol")
        _require_type(self.asset_class, AssetClass, "asset_class")
        if self.underlying is not None:
            require_text(self.underlying, "underlying")
        # datetime은 date의 하위 클래스이므로 따로 막아야 만기일에 시각이 섞이지 않는다.
        if self.expiry is not None and (
            not isinstance(self.expiry, date) or isinstance(self.expiry, datetime)
        ):
            raise TypeError(f"expiry must be date, got {type(self.expiry).__name__}")
        if self.strike is not None:
            require_decimal(self.strike, "strike")
        if self.right is not None:
            _require_type(self.right, OptionRight, "right")
        if require_decimal(self.multiplier, "multiplier") <= 0:
            raise ValueError(f"multiplier must be positive, got {self.multiplier}")
        self._check_terms()

    def _check_terms(self) -> None:
        present = {
            "underlying": self.underlying is not None,
            "expiry": self.expiry is not None,
            "strike": self.strike is not None,
            "right": self.right is not None,
        }
        if self.asset_class is AssetClass.OPTION:
            required = {"underlying", "expiry", "strike", "right"}
        elif self.asset_class is AssetClass.FUTURE:
            required = {"underlying", "expiry"}
        else:
            required = set()
            if self.multiplier != 1:
                raise ValueError(f"{self.asset_class} multiplier must be 1")
        for field, is_present in present.items():
            if field in required and not is_present:
                raise ValueError(f"{self.asset_class} requires {field}")
            if field not in required and is_present:
                raise ValueError(f"{self.asset_class} must not have {field}")
        if self.strike is not None and self.strike <= 0:
            raise ValueError(f"strike must be positive, got {self.strike}")

    def __hash__(self) -> int:
        """데이터클래스와 같은 값의 해시를 처음 부를 때 한 번만 센다."""
        try:
            return self._hash_value
        except AttributeError:
            value = hash(
                (
                    self.market,
                    self.symbol,
                    self.asset_class,
                    self.underlying,
                    self.expiry,
                    self.strike,
                    self.right,
                    self.multiplier,
                )
            )
            # 얼린 객체이므로 보통의 대입은 막혀 있다. 필드가 아닌 슬롯에만 쓴다.
            object.__setattr__(self, "_hash_value", value)
            return value

    @property
    def currency(self) -> Currency:
        """종목 시장의 통화."""
        return self.market.currency


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentInfo:
    """시장 데이터가 알려 주는 종목의 설명.

    @doc: knowledge/semantic/design/Connectors.md#33-종목
    """

    instrument: Instrument
    name: str
    lot_size: Decimal = Decimal(1)
    exchange: str | None = None

    def __post_init__(self) -> None:
        _require_type(self.instrument, Instrument, "instrument")
        _require_type(self.name, str, "name")
        if not self.name.strip():
            raise ValueError("name must not be empty")
        if require_decimal(self.lot_size, "lot_size") <= 0:
            raise ValueError(f"lot_size must be positive, got {self.lot_size}")
        if self.exchange is not None:
            require_text(self.exchange, "exchange")


class BarInterval(enum.StrEnum):
    """봉의 주기.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """

    MINUTE_1 = "1m"
    MINUTE_5 = "5m"
    MINUTE_10 = "10m"
    MINUTE_15 = "15m"
    MINUTE_30 = "30m"
    MINUTE_60 = "60m"
    DAY = "1d"

    @property
    def is_intraday(self) -> bool:
        """분봉이면 참."""
        return self is not BarInterval.DAY


@dataclass(frozen=True, slots=True, kw_only=True)
class Bar:
    """한 종목의 한 주기 시세.

    @doc: knowledge/semantic/design/Connectors.md#34-봉
    """

    instrument: Instrument
    interval: BarInterval
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        _require_type(self.instrument, Instrument, "instrument")
        _require_type(self.interval, BarInterval, "interval")
        require_aware(self.start, "start")
        for name in ("open", "high", "low", "close", "volume"):
            if require_decimal(getattr(self, name), name) < 0:
                raise ValueError(f"{name} must not be negative")
        if not (self.low <= min(self.open, self.close) and max(self.open, self.close) <= self.high):
            raise ValueError("prices must satisfy low <= open, close <= high")
        if self.interval is BarInterval.DAY:
            local = self.start.astimezone(self.instrument.market.timezone)
            if local.time() != time(0):
                raise ValueError("daily bar must start at midnight in the market time zone")
