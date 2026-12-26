"""백테스트의 시세 입력과, 정한 날까지만 보여 주는 시세.

@doc: knowledge/semantic/design/Backtest.md#4-시세-입력
"""

import abc
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from types import MappingProxyType

from roboframework.features import DailySeries
from roboframework.market import Bar, BarInterval, Instrument, Market, require_decimal

from .external import MAX_DELAY, ExternalSource, external_columns
from .history import QuoteHistory

_SETTLED_TIME = time(20, 30)
_MAX_SIMPLE_DENOMINATOR = 10
_MAX_SIMPLE_TERM = 20
# 1,000원 이상에서 호가 단위가 가격에서 차지하는 가장 큰 몫이다.
_TICK_ERROR = Fraction(5, 1000)
# 주식 수는 정확한 정수라 단주만큼만 어긋난다.
_SHARE_ERROR = Fraction(1, 10000)


class LockedDataError(Exception):
    """볼 수 없는 날의 시세를 요청했다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """


class MissingIndexError(Exception):
    """실험이 쓰는 지수의 종가가 시세에 없다.

    @doc: knowledge/semantic/design/Backtest.md#41-dailymarketdata
    """

    def __init__(self, name: str, message: str | None = None) -> None:
        self.name = name
        super().__init__(message or f"no close of the index {name} is available")


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyQuote:
    """한 종목의 하루 원주가 봉과 주식 수 배율.

    @doc: knowledge/semantic/design/Backtest.md#42-dailyquote와-주식-수-배율
    """

    bar: Bar | None
    share_factor: Fraction = Fraction(1)

    def __post_init__(self) -> None:
        if self.bar is not None:
            if not isinstance(self.bar, Bar):
                raise TypeError(f"bar must be Bar, got {type(self.bar).__name__}")
            if self.bar.interval is not BarInterval.DAY:
                raise ValueError(f"bar must be a daily bar, got {self.bar.interval}")
            if self.bar.low <= 0 or self.bar.volume <= 0:
                raise ValueError("a day without trading must have bar=None, not zero values")
        if not isinstance(self.share_factor, Fraction):
            raise TypeError(
                f"share_factor must be Fraction, got {type(self.share_factor).__name__}"
            )
        if self.share_factor <= 0:
            raise ValueError(f"share_factor must be positive, got {self.share_factor}")


# (종목, 종가, 거래량, 시가, 고가, 저가, 배율). DailyMarketData.history_rows가 준다.
HistoryRow = tuple[Instrument, float, float, float, float, float, Fraction]


class DailyMarketData(abc.ABC):
    """일 단위 시세를 주는 추상 클래스.

    @doc: knowledge/semantic/design/Backtest.md#41-dailymarketdata
    """

    @abc.abstractmethod
    def trading_days(self) -> Sequence[date]:
        """시세가 있는 모든 거래일을 이른 날부터 돌려준다."""

    @abc.abstractmethod
    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        """그날의 종목별 시세."""

    @abc.abstractmethod
    def index_close(self, day: date) -> Decimal:
        """그날 비교 지수의 종가."""

    @abc.abstractmethod
    def risk_free_rate(self, day: date) -> Decimal:
        """그날까지 나온 가장 최근의 무위험 수익률(연이율, %)."""

    def named_index_closes(self, name: str, start: date, end: date) -> Mapping[date, Decimal]:
        """지수 name의 날짜별 종가(양 끝 포함). 기본은 어느 지수도 없어 MissingIndexError."""
        raise MissingIndexError(name)

    def external_source(self) -> ExternalSource | None:
        """시세 밖의 입력(투자자별 매매 등)을 읽는 원천. 기본은 없음(None)이다."""
        return None

    def history_rows(self, day: date) -> Sequence[HistoryRow] | None:
        """통계량 입력을 Bar 없이 채울 그날의 행. 기본은 None이고, 그때는 quotes를 읽는다.

        주면 quotes에서 봉이 있는 종목마다 quotes와 같은 차례로 (종목, 종가, 거래량, 시가, 고가,
        저가, 배율)이고, 값은 봉의 값을 float로 바꾼 것과 같아야 한다. 봉이 없는 종목의 배율은 1이어야 한다.
        """
        return None

    def next_listed_day(self, instrument: Instrument, day: date) -> date | None:
        """day 뒤의 거래일 가운데 그 종목에 행이 있는 첫날. 없으면 None. 기본은 뒤의 날의 시세를 차례로 본다."""
        days = self.trading_days()
        for later in days[bisect_right(days, day) :]:
            if instrument in self.quotes(later):
                return later
        return None

    def last_traded_day(self, instrument: Instrument, day: date) -> date | None:
        """day나 그 앞의 거래일 가운데 원주가로 마지막 거래된 날. 없으면 None. 기본은 봉이 있는 날을 찾는다."""
        days = self.trading_days()
        for earlier in reversed(days[: bisect_right(days, day)]):
            quote = self.quotes(earlier).get(instrument)
            if quote is not None and quote.bar is not None:
                return earlier
        return None


class PastMarketData(DailyMarketData):
    """정한 날까지만 보여 주고 원본이 준 값을 검사하는 시세.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(self, source: DailyMarketData, last_day: date) -> None:
        if not isinstance(source, DailyMarketData):
            raise TypeError(f"source must be DailyMarketData, got {type(source).__name__}")
        require_day(last_day, "last_day")
        self._source = source
        self._last_day = last_day
        # 이미 검사한 시세를 다시 감쌀 때 날마다 전체를 거듭 검사하지 않는다.
        self._is_checked = isinstance(source, PastMarketData)
        days = tuple(source.trading_days())
        if not self._is_checked:
            require_trading_days(days)
        self._days = days[: bisect_right(days, last_day)]
        if isinstance(source, PastMarketData):
            self._history: QuoteHistory = source._history
            self._origin: object = source._origin
        else:
            self._history = QuoteHistory(self._days, self.quotes, rows=source.history_rows)
            self._origin = object()

    @property
    def last_day(self) -> date:
        """볼 수 있는 마지막 날."""
        return self._last_day

    @property
    def as_of(self) -> datetime:
        """마지막 날의 시세가 정해진 시각."""
        return datetime.combine(self._last_day, _SETTLED_TIME, tzinfo=Market.KR.timezone)

    @property
    def origin(self) -> object:
        """같은 원본에서 나온 시세끼리만 같은 빈 객체."""
        return self._origin

    def trading_days(self) -> tuple[date, ...]:
        """마지막 날까지의 거래일."""
        return self._days

    def daily_series(
        self, count: int | None = None, *, full_bars: bool = False, external: Sequence[str] = ()
    ) -> Mapping[Instrument, DailySeries]:
        """마지막 count거래일(None이면 모든 날)의 종목별 종가, 거래량, 배율.

        full_bars가 참이면 시가·고가·저가도 넣는다. external에 시세 밖의 입력 이름을 주면 늦추고
        주식 수로 맞춘 그 열을 더한다(원본의 external_source가 읽는다).
        """
        if not isinstance(full_bars, bool):
            raise TypeError(f"full_bars must be bool, got {type(full_bars).__name__}")
        if isinstance(external, str):
            raise TypeError("external must be a sequence of input names, not one str")
        names = sorted(set(external))
        first = self._first_position(count)
        series = self._history.series(first, len(self._days), full_bars=full_bars)
        if not names:
            return MappingProxyType(series)
        source = self.external_source()
        if source is None:
            raise ValueError(f"the market data has no source of the external inputs {names}")
        wider = self._history.series(max(first - MAX_DELAY, 0), len(self._days))
        columns = external_columns(source, names, series, wider, self._history.trading_days)
        return MappingProxyType(
            {instrument: item.with_external(columns[instrument]) for instrument, item in series.items()}
        )

    def external_source(self) -> ExternalSource | None:
        """원본의 원천."""
        return self._source.external_source()

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        """그날의 종목별 시세. 마지막 날보다 늦으면 LockedDataError."""
        self._require_visible(day)
        quotes = self._source.quotes(day)
        if self._is_checked:
            return quotes
        if not isinstance(quotes, Mapping):
            raise TypeError(f"quotes must be a mapping, got {type(quotes).__name__}")
        copied = dict(quotes)
        for instrument, quote in copied.items():
            _require_quote(instrument, quote, day)
        return MappingProxyType(copied)

    def next_listed_day(self, instrument: Instrument, day: date) -> date | None:
        """원본이 준 날이 마지막 날보다 늦으면 None. 마지막 날 뒤에 행이 다시 나오는지는 알려 주지 않는다."""
        found = self._source.next_listed_day(instrument, day)
        if found is None or found > self._last_day:
            return None
        return require_day(found, "listed day")

    def last_traded_day(self, instrument: Instrument, day: date) -> date | None:
        """원주가로 마지막 거래된 날. day가 마지막 날보다 늦으면 LockedDataError."""
        self._require_visible(day)
        found = self._source.last_traded_day(instrument, day)
        if found is not None and require_day(found, "traded day") > day:
            raise ValueError(f"the last traded day {found} is after {day}")
        return found

    def risk_free_rate(self, day: date) -> Decimal:
        """그날까지 나온 가장 최근의 연이율(%). 마지막 날보다 늦으면 LockedDataError."""
        self._require_visible(day)
        return require_decimal(self._source.risk_free_rate(day), "risk-free rate")

    def risk_free_rates(self, count: int | None = None) -> Mapping[date, Decimal]:
        """마지막 count거래일(None이면 모든 날)의 거래일별 연이율(%)."""
        days = self._days[self._first_position(count) :]
        return MappingProxyType({day: self.risk_free_rate(day) for day in days})

    def named_index_closes(self, name: str, start: date, end: date) -> Mapping[date, Decimal]:
        """지수 name의 종가. end가 마지막 날보다 늦으면 원본을 부르지 않고 LockedDataError."""
        if not isinstance(name, str) or not name:
            raise TypeError(f"name must be a non-empty str, got {name!r}")
        require_day(start, "start")
        if require_day(end, "end") > self._last_day:
            raise LockedDataError(f"market data after {self._last_day} is locked, got {end}")
        closes = self._source.named_index_closes(name, start, end)
        if not isinstance(closes, Mapping):
            raise TypeError(f"index closes must be a mapping, got {type(closes).__name__}")
        checked = {}
        for day, close in closes.items():
            require_day(day, "index day")
            if not start <= day <= end:
                raise ValueError(f"index {name} close on {day} is outside {start} to {end}")
            if require_decimal(close, f"close of {name}") <= 0:
                raise ValueError(f"index close must be positive, got {close} on {day}")
            checked[day] = close
        return MappingProxyType(dict(sorted(checked.items())))

    def index_closes(
        self, names: Collection[str], count: int | None = None
    ) -> Mapping[str, Mapping[date, Decimal]]:
        """지수마다 마지막 count거래일(None이면 모든 날)의 종가. 마지막 날 뒤는 읽지 않는다."""
        if isinstance(names, str):
            raise TypeError("names must be a collection of index names, not one str")
        start = self._days[self._first_position(count)]
        return MappingProxyType(
            {name: self.named_index_closes(name, start, self._last_day) for name in names}
        )

    def index_close(self, day: date) -> Decimal:
        """그날 비교 지수의 종가. 마지막 날보다 늦으면 LockedDataError."""
        self._require_visible(day)
        close = require_decimal(self._source.index_close(day), "index close")
        if close <= 0:
            raise ValueError(f"index close must be positive, got {close} on {day}")
        return close

    def _first_position(self, count: int | None) -> int:
        """마지막 count거래일이 시작하는 번호."""
        if count is None:
            return 0
        _require_count(count, "count")
        return max(len(self._days) - count, 0)

    def _require_visible(self, day: date) -> None:
        require_day(day, "day")
        if day > self._last_day:
            raise LockedDataError(f"market data after {self._last_day} is locked, got {day}")
        position = bisect_left(self._days, day)
        if position == len(self._days) or self._days[position] != day:
            raise ValueError(f"{day} is not a trading day")


def estimate_share_factor(
    *,
    previous_raw: Decimal,
    previous_adjusted: Decimal,
    previous_shares: int,
    raw: Decimal,
    adjusted: Decimal,
    shares: int,
) -> Fraction:
    """가격 비율로 사건이 있었는지 가리고 상장주식수로 주식 수 배율을 정한다.

    @doc: knowledge/semantic/design/Backtest.md#421-배율-추정
    """
    prices = {
        "previous_raw": previous_raw,
        "previous_adjusted": previous_adjusted,
        "raw": raw,
        "adjusted": adjusted,
    }
    for name, price in prices.items():
        if require_decimal(price, name) <= 0:
            raise ValueError(f"{name} must be positive, got {price}")
    _require_count(previous_shares, "previous_shares")
    _require_count(shares, "shares")
    before = Fraction(previous_adjusted) / Fraction(previous_raw)
    price_ratio = Fraction(adjusted) / Fraction(raw) / before
    share_ratio = Fraction(shares, previous_shares)
    price_error = _TICK_ERROR + 1 / Fraction(previous_adjusted) + 1 / Fraction(adjusted)
    if _difference(price_ratio, Fraction(1)) <= price_error:
        return Fraction(1)
    if _difference(price_ratio, share_ratio) <= price_error:
        return _simplify(share_ratio, _SHARE_ERROR)
    return _simplify(price_ratio, price_error)


def require_day(value: object, name: str) -> date:
    """값이 시각이 없는 date인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    # datetime은 date의 하위 클래스라서 따로 막아야 날짜에 시각이 섞이지 않는다.
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{name} must be date, got {type(value).__name__}")
    return value


def require_trading_days(days: Sequence[date]) -> None:
    """거래일이 이른 날부터 겹치지 않고 늘어나는지 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    for day in days:
        require_day(day, "trading day")
    if any(later <= earlier for earlier, later in pairwise(days)):
        raise ValueError("trading days must be strictly increasing")


def _require_quote(instrument: object, quote: object, day: date) -> None:
    if not isinstance(instrument, Instrument):
        raise TypeError(f"quotes keys must be Instrument, got {type(instrument).__name__}")
    if not isinstance(quote, DailyQuote):
        raise TypeError(f"quotes values must be DailyQuote, got {type(quote).__name__}")
    if quote.bar is None:
        return
    if quote.bar.instrument != instrument:
        raise ValueError(f"bar of {quote.bar.instrument.symbol} is given for {instrument.symbol}")
    bar_day = quote.bar.start.astimezone(instrument.market.timezone).date()
    if bar_day != day:
        raise ValueError(f"bar of {instrument.symbol} is for {bar_day}, not {day}")


def _simplify(ratio: Fraction, error: Fraction) -> Fraction:
    """오차 안에 쉬운 비율이 있으면 그 비율로 바꾼다."""
    if ratio >= 1:
        simple = ratio.limit_denominator(_MAX_SIMPLE_DENOMINATOR)
    else:
        simple = 1 / (1 / ratio).limit_denominator(_MAX_SIMPLE_DENOMINATOR)
    low, high = sorted(simple.as_integer_ratio())
    is_simple = low == 1 or high <= _MAX_SIMPLE_TERM
    return simple if is_simple and _difference(ratio, simple) <= error else ratio


def _difference(one: Fraction, other: Fraction) -> Fraction:
    return max(one / other, other / one) - 1


def _require_count(value: object, name: str) -> None:
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 주식 수로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
