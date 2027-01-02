"""가짜 HTTP로 확인하는 FMP 미국 종목 정보와 일봉.

@doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
"""

import json
import logging
import sys
import traceback
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlsplit

import pytest

from roboframework.market import AssetClass, BarInterval, Instrument, InstrumentInfo, Market
from roboframework.marketdata import fmp as fmp_module
from roboframework.marketdata import (
    FailureKind,
    InstrumentNotFoundError,
    MarketDataError,
    UnsupportedRequestError,
)
from roboframework.marketdata.fmp import FmpMarketDataSource
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.secrets import SecretNotFoundError

KEY = "fmp-fixture+secret/A91?"
NEW_YORK = Market.US.timezone
PROFILE = "/stable/profile"
ADJUSTED = "/stable/historical-price-eod/full"
RAW = "/stable/historical-price-eod/non-split-adjusted"
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
SPY = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.ETF)
START = datetime(2026, 3, 6, 5, tzinfo=UTC)
END = datetime(2026, 3, 10, 4, tzinfo=UTC)


def _profile(symbol: str = "AAPL", **values: object) -> dict[str, object]:
    return {
        "symbol": symbol,
        "companyName": "Fixture company",
        "exchange": "NASDAQ",
        "exchangeFullName": "NASDAQ Global Select",
        "currency": "USD",
        "isEtf": False,
        "isFund": False,
        **values,
    }


def _bar(day: str = "2026-03-06", **values: object) -> dict[str, object]:
    return {
        "symbol": "AAPL", "date": day, "open": 146.25, "high": 149.8,
        "low": 145.15, "close": 148.02, "volume": 123_456, **values,
    }


def _response(data: object, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(data).encode())


class _FakeHttp:
    def __init__(self, **responses: HttpResponse | OSError) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        url = urlsplit(request.url)
        assert (url.scheme, url.netloc) == ("https", "financialmodelingprep.com")
        assert request.method == "GET" and request.body is None
        query = parse_qs(url.query)
        assert query.pop("apikey") == [KEY]
        self.calls.append((url.path, query))
        self.requests.append(request)
        if url.path == PROFILE and (symbol := query["symbol"][0]) in self.responses:
            answer = self.responses[symbol]
        else:
            answer = self.responses[url.path]
        if isinstance(answer, OSError):
            raise answer
        return answer


def _source(http: _FakeHttp, symbols: tuple[str, ...] = ()) -> FmpMarketDataSource:
    return FmpMarketDataSource(KEY, symbols=symbols, call_interval=timedelta(0), http=http)


def test_from_env_uses_the_existing_key_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """키가 없으면 요청 전에 거절하고 설정된 키로는 가짜 전송을 부른다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]))
    monkeypatch.setattr(fmp_module, "urllib_http", fake)
    monkeypatch.setenv("ROBOFRAMEWORK_SECRETS_FILE", str(tmp_path / "missing-store"))
    monkeypatch.setenv("ROBOFRAMEWORK_SECRETS_KEY_FILE", str(tmp_path / "missing-key"))
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    with pytest.raises(SecretNotFoundError):
        FmpMarketDataSource.from_env()
    assert not fake.calls

    monkeypatch.setenv("FMP_API_KEY", KEY)
    source = FmpMarketDataSource.from_env(symbols=("AAPL",))
    assert [entry.instrument for entry in source.list_instruments(Market.US)] == [APPLE]
    assert fake.calls == [(PROFILE, {"symbol": ["AAPL"]})]


def test_list_instruments_reads_only_requested_profiles_in_order() -> None:
    """목록은 지정한 종목만 입력 순서대로 읽고 국내 시장은 HTTP 전에 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(
        SPY=_response([_profile("SPY", exchange="NYSE ARCA", isEtf=True, isFund=True)]),
        **{"BRK.B": _response([_profile("BRK.B", country="CA", isActivelyTrading=False)])},
    )
    assert _source(fake).list_instruments(Market.US) == () and not fake.calls
    source = _source(fake, ("SPY", "BRK.B"))
    assert source.markets == frozenset({Market.US})
    assert source.intervals == frozenset({BarInterval.DAY})
    with pytest.raises(UnsupportedRequestError):
        source.list_instruments(Market.KR)
    with pytest.raises(UnsupportedRequestError):
        source.get_bars(APPLE, BarInterval.MINUTE_5, START, END)
    assert not fake.calls
    assert source.list_instruments(Market.US) == (
        InstrumentInfo(instrument=SPY, name="Fixture company", exchange="NYSE ARCA"),
        InstrumentInfo(
            instrument=Instrument(market=Market.US, symbol="BRK.B", asset_class=AssetClass.STOCK),
            name="Fixture company", exchange="NASDAQ",
        ),
    )
    assert fake.calls == [(PROFILE, {"symbol": ["SPY"]}), (PROFILE, {"symbol": ["BRK.B"]})]


@pytest.mark.parametrize("status", [200, 404])
def test_empty_or_missing_profile_reports_an_unknown_instrument(status: int) -> None:
    """빈 목록이나 프로필 404를 종목 없음으로 처리한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([], status))
    with pytest.raises(InstrumentNotFoundError) as caught:
        _source(fake).get_instrument(Market.US, "AAPL")
    assert caught.value.kind is FailureKind.INSTRUMENT
    assert fake.calls == [(PROFILE, {"symbol": ["AAPL"]})]


@pytest.mark.parametrize("changes", [{"exchange": "TSX"}, {"currency": "CAD"}, {"isFund": True}])
def test_profile_rejects_other_exchanges_currencies_or_funds(changes: dict[str, object]) -> None:
    """외국 거래소, 비달러 통화, ETF가 아닌 펀드는 어느 일봉 경로에도 넘기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile(**changes)]))
    source = _source(fake)
    with pytest.raises(UnsupportedRequestError):
        source.get_bars(APPLE, BarInterval.DAY, START, END)
    with pytest.raises(UnsupportedRequestError):
        source.get_raw_daily_bars(APPLE, START, END)
    assert fake.calls and all(path == PROFILE for path, _ in fake.calls)


@pytest.mark.parametrize(
    "payload", [[_profile("MSFT")], [_profile(), _profile()], [_profile(isEtf="false")], [_profile(companyName="")]],
)
def test_malformed_profiles_are_not_silently_accepted(payload: list[dict[str, object]]) -> None:
    """다른 코드와 중복, 틀린 필수 필드는 응답 형식 오류다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response(payload))
    with pytest.raises(MarketDataError) as caught:
        _source(fake).get_instrument(Market.US, "AAPL")
    assert caught.value.kind is FailureKind.MALFORMED


def test_bars_check_the_requested_asset_class_before_requesting_prices() -> None:
    """같은 코드라도 요청한 상품 종류가 프로필과 다르면 가격을 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(SPY=_response([_profile("SPY", exchange="NYSEARCA", isEtf=True)]))
    stock = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.STOCK)
    with pytest.raises(UnsupportedRequestError):
        _source(fake).get_bars(stock, BarInterval.DAY, START, END)
    assert fake.calls == [(PROFILE, {"symbol": ["SPY"]})]


def test_adjusted_and_raw_bars_keep_distinct_ohlcv_and_exact_decimals() -> None:
    """엔드포인트마다 가격 필드를 구분하며 소수 값을 그대로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    raw = HttpResponse(status=200, body=(
        b'[{"symbol":"AAPL","date":"2026-03-06","adjOpen":286.123456789012345678,'
        b'"adjHigh":300.50,"adjLow":280.25,"adjClose":294.12,"volume":81021}]'
    ))
    fake = _FakeHttp(AAPL=_response([_profile()]), **{ADJUSTED: _response([_bar()]), RAW: raw})
    source = _source(fake)
    (adjusted,) = source.get_bars(APPLE, BarInterval.DAY, START, END)
    (unadjusted,) = source.get_raw_daily_bars(APPLE, START, END)
    assert (adjusted.open, adjusted.high, adjusted.low, adjusted.close, adjusted.volume) == (
        Decimal("146.25"), Decimal("149.8"), Decimal("145.15"), Decimal("148.02"), Decimal(123_456),
    )
    assert (unadjusted.open, unadjusted.high, unadjusted.low, unadjusted.close, unadjusted.volume) == (
        Decimal("286.123456789012345678"), Decimal("300.50"), Decimal("280.25"),
        Decimal("294.12"), Decimal(81_021),
    )
    assert all(bar.start == START and bar.instrument == APPLE and bar.interval is BarInterval.DAY
               for bar in (adjusted, unadjusted))
    query = {"symbol": ["AAPL"], "from": ["2026-03-06"], "to": ["2026-03-09"]}
    assert [call for call in fake.calls if call[0] != PROFILE] == [(ADJUSTED, query), (RAW, query)]


@pytest.mark.parametrize("endpoint", [ADJUSTED, RAW])
def test_long_history_uses_nonoverlapping_windows(endpoint: str) -> None:
    """두 일봉 경로 모두 요청당 5,000날 뒤의 자료를 다음 요청에서 받는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    first = date(2000, 1, 3)
    next_window = first + timedelta(days=5000)
    last_in_first = next_window - timedelta(days=1)
    fake = _FakeHttp(AAPL=_response([_profile()]))

    def reply(request: HttpRequest) -> HttpResponse:
        url = urlsplit(request.url)
        if url.path == endpoint:
            from_day = parse_qs(url.query)["from"][0]
            row = _bar(from_day, adjOpen=146.25, adjHigh=149.8, adjLow=145.15, adjClose=148.02)
            fake.responses[endpoint] = _response([row])
        return fake(request)

    source = FmpMarketDataSource(KEY, call_interval=timedelta(0), http=reply)
    start = datetime.combine(first, time.min, NEW_YORK)
    end = datetime.combine(next_window + timedelta(days=1), time.min, NEW_YORK)
    if endpoint == RAW:
        bars = source.get_raw_daily_bars(APPLE, start, end)
    else:
        bars = source.get_bars(APPLE, BarInterval.DAY, start, end)
    assert [bar.start.date() for bar in bars] == [first, next_window]
    assert fake.calls == [
        (PROFILE, {"symbol": ["AAPL"]}),
        (endpoint, {"symbol": ["AAPL"], "from": [str(first)], "to": [str(last_in_first)]}),
        (endpoint, {"symbol": ["AAPL"], "from": [str(next_window)], "to": [str(next_window)]}),
    ]


def test_raw_failure_does_not_substitute_adjusted_price() -> None:
    """원주가 응답에 adj* 가격이 없으면 다른 엔드포인트로 대체하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]), **{RAW: _response([_bar()])})
    with pytest.raises(MarketDataError) as caught:
        _source(fake).get_raw_daily_bars(APPLE, START, END)
    assert caught.value.kind is FailureKind.MALFORMED
    assert [path for path, _ in fake.calls] == [PROFILE, RAW]


@pytest.mark.parametrize(
    ("before", "after", "end_day", "before_hour", "after_hour"),
    [("2026-03-06", "2026-03-09", 10, 5, 4), ("2026-10-30", "2026-11-02", 3, 4, 5)],
)
def test_descending_dates_are_sorted_using_new_york_midnight(
    before: str, after: str, end_day: int, before_hour: int, after_hour: int,
) -> None:
    """서머타임 경계의 내림차순 응답을 미국 자정의 오름차순으로 반환한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]), **{ADJUSTED: _response([_bar(after), _bar(before)])})
    morning_before = datetime.fromisoformat(before).replace(tzinfo=UTC, hour=before_hour)
    morning_after = datetime.fromisoformat(after).replace(tzinfo=UTC, hour=after_hour)
    end = morning_after.replace(day=end_day)
    bars = _source(fake).get_bars(APPLE, BarInterval.DAY, morning_before, end)
    assert [bar.start.astimezone(UTC) for bar in bars] == [morning_before, morning_after]
    assert [bar.start.astimezone(NEW_YORK).hour for bar in bars] == [0, 0]
    assert fake.calls[-1] == (ADJUSTED, {"symbol": ["AAPL"], "from": [before], "to": [after]})


def test_no_local_midnight_avoids_http_and_an_empty_history_is_valid() -> None:
    """자정이 없는 범위는 네트워크 없이 비우며, 가격의 빈 목록을 허용한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]), **{ADJUSTED: _response([])})
    source = _source(fake)
    assert source.get_bars(APPLE, BarInterval.DAY, START + timedelta(hours=1), START + timedelta(hours=2)) == ()
    assert source.get_raw_daily_bars(APPLE, START + timedelta(hours=1), START + timedelta(hours=2)) == ()
    assert not fake.calls
    assert source.get_bars(APPLE, BarInterval.DAY, START + timedelta(hours=1), END + timedelta(seconds=1)) == ()
    query = {"symbol": ["AAPL"], "from": ["2026-03-07"], "to": ["2026-03-10"]}
    assert fake.calls == [(PROFILE, {"symbol": ["AAPL"]}), (ADJUSTED, query)]


@pytest.mark.parametrize(
    "payload", [
        [_bar(), _bar()], [_bar("2026-03-10")], [_bar("2026-03-05")], [_bar(symbol="MSFT")],
        [_bar("not-a-date")], [_bar(low=160)], [_bar(volume=-1)], [_bar(volume=True)],
        {"historical": [_bar()]},
    ],
)
def test_invalid_bars_fail_the_whole_response(payload: object) -> None:
    """중복·범위 밖·다른 종목·잘못된 OHLCV를 오류 없이 버리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]), **{ADJUSTED: _response(payload)})
    with pytest.raises(MarketDataError) as caught:
        _source(fake).get_bars(APPLE, BarInterval.DAY, START, END)
    assert caught.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    ("status", "kind"),
    [(401, FailureKind.AUTH), (402, FailureKind.AUTH), (429, FailureKind.RATE_LIMIT), (503, FailureKind.TRANSIENT)],
)
def test_http_failures_are_classified_once_without_exposing_key(
    status: int, kind: FailureKind, caplog: pytest.LogCaptureFixture,
) -> None:
    """실패 상태를 분류하고 응답 및 키가 예외와 로그에 나타나지 않게 한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    private = "fmp-fixture-provider-body"
    fake = _FakeHttp(AAPL=_response({"Error Message": f"{private}: {KEY}"}, status))
    with caplog.at_level(logging.DEBUG), pytest.raises(MarketDataError) as caught:
        _source(fake).get_instrument(Market.US, "AAPL")
    assert caught.value.kind is kind
    if status == 402:
        assert caught.value.code == "402"
    assert fake.calls == [(PROFILE, {"symbol": ["AAPL"]})]
    rendered = "".join(traceback.format_exception(caught.value)) + caplog.text + repr(fake.requests[0])
    assert KEY not in rendered and private not in rendered


def test_deep_json_is_a_safe_malformed_error() -> None:
    """파서 깊이를 넘는 응답도 본문 없는 형식 오류로 보고한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    depth = sys.getrecursionlimit() + 10
    response = HttpResponse(status=200, body=b"[" * depth + json.dumps(KEY).encode() + b"]" * depth)
    fake = _FakeHttp(AAPL=response)
    with pytest.raises(MarketDataError) as caught:
        _source(fake).get_instrument(Market.US, "AAPL")
    assert caught.value.kind is FailureKind.MALFORMED
    assert KEY not in "".join(traceback.format_exception(caught.value))


def test_redirect_and_transport_error_do_not_send_again() -> None:
    """리다이렉트 대상이나 전송 오류 뒤에는 추가 HTTP 요청을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    redirect = HttpResponse(status=302, body=b"", headers={"location": f"https://example.invalid/{KEY}"})
    escaped_key = quote_plus(KEY)
    for answer, kind in (
        (redirect, FailureKind.UNKNOWN), (TimeoutError(f"{KEY} {escaped_key}"), FailureKind.TRANSIENT),
    ):
        fake = _FakeHttp(AAPL=answer)
        with pytest.raises(MarketDataError) as caught:
            _source(fake).get_instrument(Market.US, "AAPL")
        assert caught.value.kind is kind
        assert fake.calls == [(PROFILE, {"symbol": ["AAPL"]})]
        error = "".join(traceback.format_exception(caught.value))
        assert KEY not in error and escaped_key not in error


def test_profile_and_history_share_the_call_interval() -> None:
    """종목 정보와 가격 조회에 같은 호출 간격을 쓰고 실제로 기다리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    fake = _FakeHttp(AAPL=_response([_profile()]), **{ADJUSTED: _response([_bar()])})
    elapsed = 0.0
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += seconds

    source = FmpMarketDataSource(KEY, http=fake, monotonic=lambda: elapsed, sleep=sleep)
    assert source.get_bars(APPLE, BarInterval.DAY, START, END)
    assert [path for path, _ in fake.calls] == [PROFILE, ADJUSTED]
    assert sleeps == [1.0]


def test_get_usd_krw_quote_parses_decimal_rate_and_rejects_bad_rows() -> None:
    """`/stable/quote?symbol=USDKRW`를 `FxQuote`로 읽고 잘못된 응답은 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#69-fmp-미국-일봉
    """
    good = _FakeHttp(**{"/stable/quote": _response([{"symbol": "USDKRW", "price": 1326.8, "timestamp": 1798799420}])})
    quote = FmpMarketDataSource(KEY, http=good).get_usd_krw_quote()
    assert quote.krw_per_usd == Decimal("1326.8")
    assert quote.source == "fmp"
    assert quote.as_of.utcoffset() is not None

    bad = _FakeHttp(**{"/stable/quote": _response([{"symbol": "EURUSD", "price": 1.1, "timestamp": 1798799420}])})
    with pytest.raises(MarketDataError):
        FmpMarketDataSource(KEY, http=bad).get_usd_krw_quote()
