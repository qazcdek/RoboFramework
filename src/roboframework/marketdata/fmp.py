"""FMP Stable을 읽는 미국 시장 데이터 연결.

@doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
"""

import json
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from urllib.parse import quote, quote_plus, urlencode

from roboframework.allocation.fx import FxQuote

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, InstrumentInfo, Market
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.pacing import CallPacer
from roboframework.marketdata.source import (
    FailureKind,
    InstrumentNotFoundError,
    MarketDataError,
    MarketDataSource,
    UnsupportedRequestError,
    malformed_error,
)

_BASE = "https://financialmodelingprep.com/stable"
_KEY_NAME = "FMP_API_KEY"
_PROFILE = "profile"
_HISTORY = "historical-price-eod/full"
_RAW_HISTORY = "historical-price-eod/non-split-adjusted"
_QUOTE = "quote"
_USD_KRW_SYMBOL = "USDKRW"
_MAX_DAYS_PER_REQUEST = 5000
_US_EXCHANGES = frozenset({"NASDAQ", "NYSE", "AMEX", "NYSE ARCA", "NYSEARCA", "NYSE AMERICAN"})
_PRICE_FIELDS = ("open", "high", "low", "close")
_RAW_PRICE_FIELDS = ("adjOpen", "adjHigh", "adjLow", "adjClose")
_TICKER = re.compile(r"[A-Z0-9]+(?:[.-][A-Z0-9]+)*")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class FmpMarketDataSource(MarketDataSource):
    """FMP 미국 주식·ETF의 종목 설명과 일봉.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """

    def __init__(
        self,
        api_key: str,
        *,
        symbols: Sequence[str] = (),
        call_interval: timedelta = timedelta(seconds=1),
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._api_key = require_secret(api_key, _KEY_NAME)
        secrets = {self._api_key, quote(self._api_key, safe=""), quote_plus(self._api_key)}
        self._secrets = tuple(sorted(secrets, key=len, reverse=True))
        if not isinstance(symbols, Sequence) or isinstance(symbols, (str, bytes)):
            raise TypeError("symbols must be a sequence of FMP tickers")
        self._symbols = tuple(_ticker(symbol) for symbol in symbols)
        if len(set(self._symbols)) != len(self._symbols):
            raise ValueError("symbols must not repeat")
        self._http = require_callable(http, "http") or urllib_http
        self._pacer = CallPacer(call_interval, monotonic=monotonic, sleep=sleep)

    @classmethod
    def from_env(cls, *, symbols: Sequence[str] = ()) -> "FmpMarketDataSource":
        """키 저장소 또는 환경 변수에서 키를 읽는다."""
        from roboframework.secrets import get_secret

        return cls(get_secret(_KEY_NAME), symbols=symbols)

    @property
    def markets(self) -> frozenset[Market]:
        return frozenset({Market.US})

    @property
    def intervals(self) -> frozenset[BarInterval]:
        return frozenset({BarInterval.DAY})

    def _list_instruments(self, market: Market) -> Iterable[InstrumentInfo]:
        return (self._get_instrument(market, symbol) for symbol in self._symbols)

    def _get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        rows = self._request(_PROFILE, symbol=_ticker(symbol))
        if not rows:
            raise InstrumentNotFoundError("FMP did not return the requested profile")
        if len(rows) != 1 or rows[0].get("symbol") != symbol:
            raise malformed_error("FMP did not return exactly one profile for the requested ticker")
        row = rows[0]
        exchange = row.get("exchange")
        currency = row.get("currency")
        name = row.get("companyName")
        is_etf, is_fund = row.get("isEtf"), row.get("isFund")
        if (
            not isinstance(exchange, str) or not exchange.strip()
            or not isinstance(currency, str) or not currency.strip()
            or not isinstance(name, str) or not name.strip()
            or type(is_etf) is not bool or type(is_fund) is not bool
        ):
            raise malformed_error("FMP profile has invalid listing information")
        exchange = exchange.strip().upper()
        if currency.strip().upper() != market.currency or exchange not in _US_EXCHANGES or (is_fund and not is_etf):
            raise UnsupportedRequestError("FMP ticker is outside the supported US stock and ETF listings")
        asset = AssetClass.ETF if is_etf else AssetClass.STOCK
        return InstrumentInfo(
            instrument=Instrument(market=market, symbol=symbol, asset_class=asset),
            name=name.strip(),
            exchange=exchange,
        )

    def _get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> Iterable[Bar]:
        return self._daily_bars(instrument, start, end, raw=False)

    def get_raw_daily_bars(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[Bar, ...]:
        """액면 분할이나 배당의 조정 전 일봉을 받는다."""
        self._check_bar_request(instrument, BarInterval.DAY, start, end)
        return self._daily_bars(instrument, start, end, raw=True)

    def _daily_bars(
        self, instrument: Instrument, start: datetime, end: datetime, *, raw: bool
    ) -> tuple[Bar, ...]:
        if instrument.asset_class not in (AssetClass.STOCK, AssetClass.ETF):
            raise UnsupportedRequestError("FMP daily bars are only supported for stocks and ETFs")
        _ticker(instrument.symbol)
        zone = instrument.market.timezone
        local_start, local_end = start.astimezone(zone), end.astimezone(zone)
        first, last = local_start.date(), local_end.date()
        if local_start.time() != time.min:
            first += timedelta(days=1)
        if local_end.time() == time.min:
            last -= timedelta(days=1)
        if first > last:
            return ()
        confirmed = self._get_instrument(instrument.market, instrument.symbol).instrument
        if confirmed != instrument:
            raise UnsupportedRequestError("FMP profile has a different instrument type")
        endpoint = _RAW_HISTORY if raw else _HISTORY
        fields = _RAW_PRICE_FIELDS if raw else _PRICE_FIELDS
        bars: dict[date, Bar] = {}
        for offset in range(0, (last - first).days + 1, _MAX_DAYS_PER_REQUEST):
            window_start = first + timedelta(days=offset)
            window_end = window_start + timedelta(days=min((last - window_start).days, _MAX_DAYS_PER_REQUEST - 1))
            query = {"symbol": instrument.symbol, "from": window_start.isoformat(), "to": window_end.isoformat()}
            for row in self._request(endpoint, **query):
                day, bar = _daily_bar(instrument, row, fields)
                if not window_start <= day <= window_end or day in bars:
                    raise malformed_error("FMP daily history contains an out-of-range or repeated date")
                bars[day] = bar
        return tuple(bars[day] for day in sorted(bars))

    def get_usd_krw_quote(self) -> FxQuote:
        """FMP Stable `/stable/quote?symbol=USDKRW`에서 최신 원·달러 기준 환율을 읽는다.

        @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
        """
        rows = self._request(_QUOTE, symbol=_USD_KRW_SYMBOL)
        if len(rows) != 1:
            raise malformed_error("FMP USD/KRW quote must return exactly one row")
        row = rows[0]
        if row.get("symbol") != _USD_KRW_SYMBOL:
            raise malformed_error("FMP USD/KRW quote returned an unexpected symbol")
        try:
            price = _number(row, "price")
            timestamp = row["timestamp"]
            if type(timestamp) is not int or timestamp <= 0:
                raise ValueError("invalid timestamp")
            as_of = datetime.fromtimestamp(timestamp, tz=UTC)
            return FxQuote(krw_per_usd=price, as_of=as_of, source="fmp")
        except (KeyError, ValueError, ArithmeticError, OverflowError, OSError):
            raise malformed_error("FMP USD/KRW quote has invalid price or timestamp") from None

    def _request(self, endpoint: str, **params: str) -> list[dict[str, object]]:
        query = urlencode({**params, "apikey": self._api_key})
        request = HttpRequest(method="GET", url=f"{_BASE}/{endpoint}?{query}")
        self._pacer.wait()
        response = send_request(self._http, request, label="FMP", hide=self._hide)
        if endpoint == _PROFILE and response.status == 404:
            raise InstrumentNotFoundError("FMP did not find the requested profile", code="404")
        if response.status != 200:
            kind = FailureKind.AUTH if response.status == 402 else http_failure_kind(response.status)
            raise MarketDataError(f"FMP returned HTTP {response.status}", kind=kind, code=str(response.status))
        try:
            rows = json.loads(response.body, parse_float=Decimal)
        except (ValueError, ArithmeticError, RecursionError):
            raise malformed_error("FMP returned invalid JSON") from None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise malformed_error("FMP did not return an array of records")
        return rows

    def _hide(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text


def _ticker(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise TypeError("FMP ticker must be a string")
    if not _TICKER.fullmatch(symbol):
        raise ValueError("FMP ticker must use uppercase letters, digits, periods or hyphens")
    return symbol


def _number(row: dict[str, object], field: str) -> Decimal:
    value = row[field]
    if isinstance(value, Decimal):
        return value
    if type(value) is int:
        return Decimal(value)
    raise ValueError("expected an FMP number")


def _daily_bar(
    instrument: Instrument,
    row: dict[str, object],
    fields: tuple[str, str, str, str],
) -> tuple[date, Bar]:
    label = row.get("date")
    if row.get("symbol") != instrument.symbol or not isinstance(label, str) or not _DATE.fullmatch(label):
        raise malformed_error("FMP daily history contains a different ticker or invalid date")
    try:
        day = date.fromisoformat(label)
        opened, high, low, closed = (_number(row, field) for field in fields)
        bar = Bar(
            instrument=instrument,
            interval=BarInterval.DAY,
            start=datetime.combine(day, time.min, instrument.market.timezone),
            open=opened,
            high=high,
            low=low,
            close=closed,
            volume=_number(row, "volume"),
        )
    except (KeyError, ValueError, ArithmeticError):
        raise malformed_error("FMP daily history has invalid date, price or volume") from None
    return day, bar
