"""공공데이터포털의 금융위원회 시세정보로 하루치 전종목의 원주가 일봉을 주는 구현.

@doc: knowledge/semantic/design/Connectors.md#62-공공데이터포털-일봉원주가
"""

import json
import logging
import re
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import MappingProxyType

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata.http import (
    LARGE_TOTAL_SECONDS,
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.pacing import CallPacer
from roboframework.marketdata.source import FailureKind, MarketDataError, malformed_error

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_BASE_URL = "https://apis.data.go.kr/1160100"
_PAGE_ROWS = 10_000
_DEFAULT_CALL_INTERVAL = timedelta(milliseconds=40)

_OK_CODE = "00"
_AUTH_CODES = frozenset({"20", "30", "31"})
_LIMIT_CODES = frozenset({"22", "23"})
# 설계의 코드표와 같다. 없는 코드는 UNKNOWN이다.
_FAILURE_KINDS = {
    "01": FailureKind.TRANSIENT,
    "04": FailureKind.TRANSIENT,
    "05": FailureKind.TRANSIENT,
    "20": FailureKind.AUTH,
    "22": FailureKind.DAILY_LIMIT,
    "23": FailureKind.RATE_LIMIT,
    "29": FailureKind.AUTH,
    "30": FailureKind.AUTH,
    "31": FailureKind.AUTH,
}
_USED_MARKETS = frozenset({"KOSPI", "KOSDAQ"})
_SKIPPED_MARKET = "KONEX"

# 디코딩된 키에는 %가 없다.
_DECODED_KEY = re.compile(r"[!-$&-~]+")
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_PRICE = re.compile(r"[0-9]+(\.[0-9]+)?|\.[0-9]+")
_INTEGER = re.compile(r"[0-9]+(\.0+)?")


@dataclass(frozen=True, slots=True, kw_only=True)
class _Endpoint:
    path: str
    asset_class: AssetClass
    has_market: bool
    shares_field: str

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


_ENDPOINTS = (
    _Endpoint(
        path="/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
        asset_class=AssetClass.STOCK,
        has_market=True,
        shares_field="lstgStCnt",
    ),
    _Endpoint(
        path="/GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2",
        asset_class=AssetClass.ETF,
        has_market=False,
        shares_field="stLstgCnt",
    ),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class _KeyedRequest(HttpRequest):
    """주소에 인증키가 있는 요청. 주소를 repr에서 뺀다."""

    url: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Entry:
    instrument: Instrument
    bar: Bar | None
    listed_shares: int


class DataGoKrApiError(MarketDataError):
    """공공데이터포털이 실패를 알렸다. status는 HTTP 상태, code는 응답 코드다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str | None = None,
        kind: FailureKind | None = None,
    ) -> None:
        super().__init__(message, kind=kind, code=code)
        self.status = status


class DataGoKrAuthError(DataGoKrApiError):
    """인증키가 거부되었거나 활용신청이 되어 있지 않다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """


class DataGoKrLimitError(DataGoKrApiError):
    """호출 한도를 넘었다. code가 22면 하루 한도, 23이면 초당 한도다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class DataGoKrDailyPrices:
    """하루치 전종목의 원주가 일봉, 거래가 없어 봉을 만들지 않은 종목, 종목별 상장주식수.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """

    day: date
    bars: tuple[Bar, ...]
    untraded: tuple[Instrument, ...]
    listed_shares: Mapping[Instrument, int] = field(hash=False)

    def __post_init__(self) -> None:
        _require_day(self.day)
        if not isinstance(self.bars, tuple) or not isinstance(self.untraded, tuple):
            raise TypeError("bars and untraded must be tuples")
        start = datetime.combine(self.day, time(0), _KST)
        for bar in self.bars:
            if not isinstance(bar, Bar):
                raise TypeError(f"bars must hold Bar, got {type(bar).__name__}")
            if bar.interval is not BarInterval.DAY or bar.start != start:
                raise ValueError(
                    f"bar of {bar.instrument.symbol} is not the daily bar of {self.day}"
                )
        for instrument in self.untraded:
            if not isinstance(instrument, Instrument):
                raise TypeError(f"untraded must hold Instrument, got {type(instrument).__name__}")
        symbols: set[str] = set()
        for instrument in (*(bar.instrument for bar in self.bars), *self.untraded):
            if instrument.symbol in symbols:
                raise ValueError(f"{instrument.symbol} appears twice")
            symbols.add(instrument.symbol)
        if not isinstance(self.listed_shares, Mapping):
            raise TypeError(
                f"listed_shares must be a mapping, got {type(self.listed_shares).__name__}"
            )
        if set(self.listed_shares) != {bar.instrument for bar in self.bars} | set(self.untraded):
            raise ValueError("listed_shares must cover exactly the instruments of the day")
        for instrument, count in self.listed_shares.items():
            if isinstance(count, bool) or not isinstance(count, int):
                raise TypeError(f"listed_shares must hold int, got {type(count).__name__}")
            if count <= 0:
                raise ValueError(f"listed_shares of {instrument.symbol} must be positive")
        object.__setattr__(self, "listed_shares", MappingProxyType(dict(self.listed_shares)))

    @property
    def is_empty(self) -> bool:
        """종목이 하나도 없는지. 휴장일과 아직 올라오지 않은 날을 가르지 못한다."""
        return not self.bars and not self.untraded


class DataGoKrDailyPriceSource:
    """금융위원회 주식시세·ETF시세 공급원. 날짜 하나의 전종목이 호출 단위다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """

    def __init__(
        self,
        *,
        service_key: str,
        call_interval: timedelta = _DEFAULT_CALL_INTERVAL,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        # 포털은 인코딩된 키도 준다. 주소에 넣을 때 다시 인코딩하므로 먼저 디코딩한다.
        self._service_key = urllib.parse.unquote(require_secret(service_key, "service_key"))
        if _DECODED_KEY.fullmatch(self._service_key) is None:
            raise ValueError(
                "service_key must be printable ASCII without spaces, encoded at most once"
            )
        self._secret_texts = _secret_texts(service_key, self._service_key)
        self._pacer = CallPacer(call_interval, monotonic=monotonic, sleep=sleep)
        self._http = require_callable(http, "http") or urllib_http

    def __repr__(self) -> str:
        return "DataGoKrDailyPriceSource()"

    def get_daily_prices(self, day: date) -> DataGoKrDailyPrices:
        """하루치 KOSPI·KOSDAQ 주식과 ETF 전종목의 원주가 일봉을 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
        """
        _require_day(day)
        day_entries: list[_Entry] = []
        empty: list[str] = []
        for endpoint in _ENDPOINTS:
            entries, total = self._fetch_day(endpoint, day)
            if total == 0:
                empty.append(endpoint.name)
                continue
            if all(entry.bar is None for entry in entries):
                raise malformed_error(f"{endpoint.name} has rows but no traded prices on {day}")
            day_entries += entries
        if empty and len(empty) < len(_ENDPOINTS):
            raise MarketDataError(
                f"prices of {day} are incomplete: no rows from {empty}", kind=FailureKind.NOT_READY
            )
        day_entries.sort(key=lambda entry: entry.instrument.symbol)
        try:
            return DataGoKrDailyPrices(
                day=day,
                bars=tuple(entry.bar for entry in day_entries if entry.bar is not None),
                untraded=tuple(entry.instrument for entry in day_entries if entry.bar is None),
                listed_shares={entry.instrument: entry.listed_shares for entry in day_entries},
            )
        except ValueError as error:
            raise malformed_error(f"prices of {day} are inconsistent: {error}") from None

    def _fetch_day(self, endpoint: _Endpoint, day: date) -> tuple[list[_Entry], int]:
        entries: list[_Entry] = []
        received = 0
        page = 1
        expected: int | None = None
        while expected is None or received < expected:
            body = self._fetch_page(endpoint, day, page)
            problem = None
            try:
                total = _integer_field(body, "totalCount")
                answered = _integer_field(body, "pageNo")
                rows = _page_rows(body)
                if answered != page:
                    raise ValueError(f"asked for page {page}, got {answered}")
                if expected is not None and total != expected:
                    raise ValueError(f"totalCount changed from {expected} to {total}")
                received += len(rows)
                if received > total or (not rows and received < total):
                    raise ValueError(f"received {received} rows of {total}")
                parsed = [_parse_row(row, day, endpoint) for row in rows]
            except ValueError as error:
                problem = self._hide_key(str(error))
            # except 안에서 내면 원인 예외가 __context__로 남는다.
            if problem is not None:
                raise malformed_error(f"{endpoint.name} on {day} page {page}: {problem}")
            entries += [entry for entry in parsed if entry is not None]
            expected = total
            page += 1
        return entries, received

    def _fetch_page(self, endpoint: _Endpoint, day: date, page: int) -> dict[str, object]:
        query = urllib.parse.urlencode(
            {
                "serviceKey": self._service_key,
                "numOfRows": _PAGE_ROWS,
                "pageNo": page,
                "resultType": "json",
                "basDt": day.strftime("%Y%m%d"),
            }
        )
        request = _KeyedRequest(
            method="GET", url=f"{_BASE_URL}{endpoint.path}?{query}", total_seconds=LARGE_TOTAL_SECONDS
        )
        _LOG.debug("%s day=%s page=%d", endpoint.name, day, page)
        self._pacer.wait()
        response = send_request(self._http, request, label=endpoint.name, hide=self._hide_key)
        payload = _decode_json(response.body)
        gateway = _gateway_error(payload, response.body)
        if gateway is not None:
            raise self._api_error(endpoint, response.status, *gateway)
        envelope = _object(_object(payload).get("response"))
        header = _object(envelope.get("header"))
        code = _text(header.get("resultCode"))
        if response.status != 200 or (code is not None and code != _OK_CODE):
            code = None if code == _OK_CODE else code
            raise self._api_error(endpoint, response.status, code, _text(header.get("resultMsg")))
        body = envelope.get("body")
        if code is None or not isinstance(body, dict):
            raise malformed_error(f"{endpoint.name} returned no response header and body")
        return body

    def _api_error(
        self, endpoint: _Endpoint, status: int, code: str | None, message: str | None
    ) -> DataGoKrApiError:
        if code in _AUTH_CODES or (code is None and status == 401):
            error_type = DataGoKrAuthError
        elif code in _LIMIT_CODES or (code is None and status == 429):
            error_type = DataGoKrLimitError
        else:
            error_type = DataGoKrApiError
        details = " ".join(self._hide_key(text) for text in (code, message) if text)
        return error_type(
            f"{endpoint.name} failed: HTTP {status} {details}".rstrip(),
            status=status,
            code=None if code is None else self._hide_key(code),
            kind=(
                http_failure_kind(status)
                if code is None
                else _FAILURE_KINDS.get(code, FailureKind.UNKNOWN)
            ),
        )

    def _hide_key(self, text: str) -> str:
        for secret in self._secret_texts:
            text = text.replace(secret, "***")
        return text


def _secret_texts(given: str, key: str) -> tuple[str, ...]:
    encoded = {urllib.parse.quote(key, safe=""), urllib.parse.quote(key)}
    lowered = {re.sub("%..", lambda match: match[0].lower(), text) for text in encoded}
    # 긴 것부터 가려야 짧은 것이 긴 것의 일부만 지우지 않는다.
    return tuple(sorted({given, key} | encoded | lowered, key=len, reverse=True))


def _decode_json(body: bytes) -> object:
    try:
        return json.loads(body.decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
    except (UnicodeDecodeError, ValueError):
        return None


def _gateway_error(payload: object, body: bytes) -> tuple[str | None, str | None] | None:
    if isinstance(payload, dict):
        if "OpenAPI_ServiceResponse" not in payload:
            return None
        header = _object(_object(payload["OpenAPI_ServiceResponse"]).get("cmmMsgHeader"))
        return _text(header.get("returnReasonCode")), _text(header.get("errMsg"))
    text = body.decode("utf-8", errors="replace")
    code = re.search(r"<returnReasonCode>\s*([0-9]+)\s*</returnReasonCode>", text)
    if code is None:
        return None
    message = re.search(r"<errMsg>([^<]*)</errMsg>", text)
    return code[1], message[1].strip() if message else None


def _page_rows(body: dict[str, object]) -> list[object]:
    items = body.get("items")
    if items is None or items == "":
        return []
    if not isinstance(items, dict):
        raise ValueError(f"items must be an object, got {type(items).__name__}")
    item = items.get("item")
    if item is None or item == "":
        return []
    if isinstance(item, dict):
        return [item]
    if not isinstance(item, list):
        raise ValueError(f"item must be a list or an object, got {type(item).__name__}")
    return item


def _parse_row(row: object, day: date, endpoint: _Endpoint) -> _Entry | None:
    """종목 하나의 하루. 다루지 않는 시장이면 None."""
    if not isinstance(row, dict):
        raise ValueError(f"row must be an object, got {type(row).__name__}")
    symbol = _text(row.get("srtnCd"))
    if symbol is None or _SYMBOL.fullmatch(symbol) is None:
        raise ValueError(f"srtnCd is not a six-character code: {symbol!r}")
    row_day = _text(row.get("basDt"))
    if row_day != day.strftime("%Y%m%d"):
        raise ValueError(f"{symbol} is of another day: {row_day!r}")
    if endpoint.has_market:
        market = _text(row.get("mrktCtg"))
        if market == _SKIPPED_MARKET:
            return None
        if market not in _USED_MARKETS:
            raise ValueError(f"{symbol} is in an unknown market: {market!r}")
    instrument = Instrument(market=Market.KR, symbol=symbol, asset_class=endpoint.asset_class)
    listed_shares = _integer_field(row, endpoint.shares_field)
    if listed_shares <= 0:
        raise ValueError(f"{endpoint.shares_field} of {symbol} must be positive")
    return _Entry(
        instrument=instrument, bar=_parse_bar(row, day, instrument), listed_shares=listed_shares
    )


def _parse_bar(row: dict[str, object], day: date, instrument: Instrument) -> Bar | None:
    """거래가 없던 종목이면 None."""
    symbol = instrument.symbol
    opening, high, low = (_traded_price(row, name, symbol) for name in ("mkp", "hipr", "lopr"))
    if opening is None or high is None or low is None:
        return None
    close = _traded_price(row, "clpr", symbol)
    if close is None:
        raise ValueError(f"{symbol} has an open price but no close price")
    try:
        return Bar(
            instrument=instrument,
            interval=BarInterval.DAY,
            start=datetime.combine(day, time(0), _KST),
            open=opening,
            high=high,
            low=low,
            close=close,
            volume=Decimal(_integer_field(row, "trqu")),
        )
    except ValueError as error:
        raise ValueError(f"{symbol}: {error}") from None


def _traded_price(row: dict[str, object], name: str, symbol: str) -> Decimal | None:
    value = row.get(name)
    if value is None or value == "":
        return None
    text = _text(value)
    if text is None or _PRICE.fullmatch(text) is None:
        raise ValueError(f"{name} of {symbol} is not a price: {value!r}")
    return Decimal(text) or None


def _integer_field(fields: dict[str, object], name: str) -> int:
    text = _text(fields.get(name))
    if text is None or _INTEGER.fullmatch(text) is None:
        raise ValueError(f"{name} is not an integer: {text!r}")
    return int(Decimal(text))


def _object(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    """JSON 문자열이나 숫자를 받은 글자 그대로 돌려준다."""
    if isinstance(value, str | Decimal):
        return str(value).strip() or None
    return None


def _require_day(day: object) -> None:
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"day must be date, got {type(day).__name__}")
