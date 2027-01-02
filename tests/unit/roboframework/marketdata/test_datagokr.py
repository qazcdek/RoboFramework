"""공공데이터포털 원주가 일봉 구현 roboframework.marketdata.datagokr를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import json
import logging
import traceback
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.datagokr import (
    DataGoKrApiError,
    DataGoKrAuthError,
    DataGoKrDailyPrices,
    DataGoKrDailyPriceSource,
    DataGoKrLimitError,
)
from roboframework.marketdata.http import HttpRequest, HttpResponse

KEY = "abc/DEF+ghi/EXAMPLE0000000000000000000000=="
ENCODED_KEY = quote(KEY, safe="")
DAY = date(2026, 6, 11)
STOCK = "/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"
ETF = "/1160100/GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2"


def _row(symbol: object, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "basDt": "20260611",
        "srtnCd": symbol,
        "itmsNm": "종목",
        "mrktCtg": "KOSDAQ",
        "clpr": "3185",
        "fltRt": ".47",
        "mkp": "3170",
        "hipr": "3205",
        "lopr": "3015",
        "trqu": "493925",
        "lstgStCnt": "1000",
        "stLstgCnt": "2000",
    }
    row.update(overrides)
    return row


def _page(
    rows: object, total: object | None = None, page: object = 1, code: str = "00"
) -> HttpResponse:
    count = len(rows) if isinstance(rows, list) else 1
    return _json(
        {
            "response": {
                "header": {"resultCode": code, "resultMsg": "NORMAL SERVICE."},
                "body": {
                    "numOfRows": 10000,
                    "pageNo": page,
                    "totalCount": count if total is None else total,
                    "items": {"item": rows},
                },
            }
        }
    )


def _body(**fields: object) -> HttpResponse:
    return _json({"response": {"header": {"resultCode": "00"}, "body": fields}})


def _json(payload: object, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(payload).encode())


def _gateway(code: str, message: str, status: int) -> HttpResponse:
    header = {"errMsg": message, "returnAuthMsg": "거부", "returnReasonCode": code}
    return _json({"OpenAPI_ServiceResponse": {"cmmMsgHeader": header}}, status=status)


class FakePortal:
    """경로마다 쪽 순서대로 응답을 주는 가짜 HTTP와 시계.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.sleeps: list[float] = []
        self.pages = {
            STOCK: [_page([_row("900290"), _row("005930", mrktCtg="KOSPI")])],
            ETF: [_page([_row("0000D0")])],
        }
        self.failure: Exception | None = None

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        url = urlsplit(request.url)
        page = int(parse_qs(url.query)["pageNo"][0])
        return self.pages[url.path][page - 1]


@pytest.fixture
def fake() -> FakePortal:
    """가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakePortal()


@pytest.fixture
def source(fake: FakePortal) -> DataGoKrDailyPriceSource:
    """가짜 HTTP와 멈춘 시계를 넣은 공급원.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return DataGoKrDailyPriceSource(
        service_key=KEY, http=fake, monotonic=lambda: 0.0, sleep=fake.sleeps.append
    )


def test_daily_prices_cover_stocks_and_etfs(
    source: DataGoKrDailyPriceSource, fake: FakePortal
) -> None:
    """주식과 ETF를 한 번씩 불러 전종목의 일봉을 종목 코드 순서로 준다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    prices = source.get_daily_prices(DAY)
    assert [(b.instrument.symbol, b.instrument.asset_class) for b in prices.bars] == [
        ("0000D0", AssetClass.ETF),
        ("005930", AssetClass.STOCK),
        ("900290", AssetClass.STOCK),
    ]
    assert prices.bars[2] == Bar(
        instrument=Instrument(market=Market.KR, symbol="900290", asset_class=AssetClass.STOCK),
        interval=BarInterval.DAY,
        start=datetime.combine(DAY, time(0), Market.KR.timezone),
        open=Decimal(3170),
        high=Decimal(3205),
        low=Decimal(3015),
        close=Decimal(3185),
        volume=Decimal(493925),
    )
    assert prices.day == DAY and prices.untraded == () and not prices.is_empty
    assert [urlsplit(r.url).path for r in fake.requests] == [STOCK, ETF]
    for request in fake.requests:
        assert request.method == "GET"
        assert request.url.startswith("https://apis.data.go.kr/")
        assert f"serviceKey={ENCODED_KEY}&" in request.url
        assert parse_qs(urlsplit(request.url).query) == {
            "serviceKey": [KEY],
            "numOfRows": ["10000"],
            "pageNo": ["1"],
            "resultType": ["json"],
            "basDt": ["20260611"],
        }
    assert fake.sleeps == [pytest.approx(0.04)]


def test_listed_shares_cover_untraded_instruments(
    source: DataGoKrDailyPriceSource, fake: FakePortal
) -> None:
    """거래가 없던 종목까지 종목별 상장주식수를 바꿀 수 없는 정수로 준다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    halted = _row(
        "035720", mkp="0", hipr="0", lopr="0", trqu="0", clpr="558000", lstgStCnt="88761861"
    )
    fake.pages[STOCK] = [_page([halted, _row("005930"), _row("000002", mrktCtg="KONEX")])]
    prices = source.get_daily_prices(DAY)
    assert [i.symbol for i in prices.untraded] == ["035720"]
    assert {i.symbol: count for i, count in prices.listed_shares.items()} == {
        "035720": 88761861,
        "005930": 1000,
        "0000D0": 2000,
    }
    assert all(type(count) is int for count in prices.listed_shares.values())
    with pytest.raises(TypeError):
        prices.listed_shares[prices.untraded[0]] = 1  # type: ignore[index]


def test_encoded_and_decoded_keys_send_the_same_address(fake: FakePortal) -> None:
    """인코딩된 키를 받아도 이중 인코딩하지 않고, 어디에도 키를 보이지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    for key in (KEY, ENCODED_KEY, ENCODED_KEY.replace("%2F", "%2f")):
        DataGoKrDailyPriceSource(service_key=key, http=fake).get_daily_prices(DAY)
    assert len({r.url for r in fake.requests}) == 2
    assert all(f"serviceKey={ENCODED_KEY}&" in r.url for r in fake.requests)
    mixed = ENCODED_KEY.replace("%2F", "%2f")
    fake.failure = OSError(f"{mixed} {KEY} {ENCODED_KEY}")
    with pytest.raises(MarketDataError) as caught:
        DataGoKrDailyPriceSource(service_key=mixed, http=fake).get_daily_prices(DAY)
    assert str(caught.value).endswith("*** *** ***")


def test_all_pages_are_read_and_konex_is_dropped(
    source: DataGoKrDailyPriceSource, fake: FakePortal
) -> None:
    """totalCount에 이를 때까지 받고, 코넥스는 건수를 센 뒤에 뺀다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    fake.pages[STOCK] = [
        _page([_row("000001"), _row("000002", mrktCtg="KONEX")], total="3", page="1"),
        _page([_row("000003")], total="3", page="2"),
    ]
    prices = source.get_daily_prices(DAY)
    assert [b.instrument.symbol for b in prices.bars] == ["000001", "000003", "0000D0"]
    assert len(fake.requests) == 3
    # 한 쪽이 커서 전체 한도를 길게 준다.
    assert {request.total_seconds for request in fake.requests} == {300.0}


def test_numbers_are_read_exactly_from_text_or_json_numbers(
    source: DataGoKrDailyPriceSource, fake: FakePortal
) -> None:
    """JSON 숫자도 float를 거치지 않고 읽고, 한 건인 item 객체도 받는다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    exact = "3170.12345678901234567891"
    text = json.dumps(_row("900290", mkp="OPEN", hipr="9999", basDt=20260611))
    body = (
        '{"response":{"header":{"resultCode":"00"},"body":{"pageNo":1,"totalCount":1,'
        '"items":{"item":' + text.replace('"OPEN"', exact) + "}}}}"
    )
    fake.pages[STOCK] = [HttpResponse(status=200, body=body.encode())]
    bar = next(b for b in source.get_daily_prices(DAY).bars if b.instrument.symbol == "900290")
    assert bar.open == Decimal(exact)


@pytest.mark.parametrize("missing", [0, "0", "", None, "absent"])
def test_untraded_instruments_get_no_bar(
    source: DataGoKrDailyPriceSource, fake: FakePortal, missing: object
) -> None:
    """시가·고가·저가가 없거나 0이면 종가로 채우지 않고 untraded로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    halted = _row("000010", mkp=missing, hipr=missing, lopr=missing, trqu=0)
    if missing == "absent":
        for name in ("mkp", "hipr", "lopr"):
            del halted[name]
    fake.pages[STOCK] = [_page([halted, _row("005930")])]
    prices = source.get_daily_prices(DAY)
    assert [i.symbol for i in prices.untraded] == ["000010"]
    assert "000010" not in {b.instrument.symbol for b in prices.bars}


@pytest.mark.parametrize("items", [{"item": []}, {}, "", None])
def test_no_rows_at_all_is_an_empty_day(
    source: DataGoKrDailyPriceSource, fake: FakePortal, items: object
) -> None:
    """둘 다 0건이면 오류가 아니라 빈 결과다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """
    empty = _body(pageNo=1, totalCount=0, items=items)
    fake.pages = {STOCK: [empty], ETF: [empty]}
    assert source.get_daily_prices(DAY).is_empty


@pytest.mark.parametrize("path", [STOCK, ETF])
def test_partly_empty_day_raises(
    source: DataGoKrDailyPriceSource, fake: FakePortal, path: str
) -> None:
    """한쪽만 0건이면 완성된 하루로 보지 않고, 나중에 다시 받도록 NOT_READY로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """
    fake.pages[path] = [_page([])]
    with pytest.raises(MarketDataError, match="incomplete") as caught:
        source.get_daily_prices(DAY)
    assert caught.value.kind is FailureKind.NOT_READY


XML_ERROR = (
    b"<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>LIMITED</errMsg>"
    b"<returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
)


@pytest.mark.parametrize(
    ("response", "error", "code"),
    [
        (_gateway("20", "SERVICE_KEY_IS_NULL", 401), DataGoKrAuthError, "20"),
        (_gateway("30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR", 200), DataGoKrAuthError, "30"),
        (_gateway("31", "DEADLINE_HAS_EXPIRED_ERROR", 403), DataGoKrAuthError, "31"),
        (HttpResponse(status=401, body=b"Unauthorized"), DataGoKrAuthError, None),
        (_gateway("22", "LIMITED", 401), DataGoKrLimitError, "22"),
        (_gateway("23", "LIMITED", 200), DataGoKrLimitError, "23"),
        (HttpResponse(status=200, body=XML_ERROR), DataGoKrLimitError, "22"),
        (HttpResponse(status=429, body=b""), DataGoKrLimitError, None),
        (_gateway("05", "SERVICETIMEOUT_ERROR", 200), DataGoKrApiError, "05"),
        (_page([], code="10"), DataGoKrApiError, "10"),
        (HttpResponse(status=503, body=b"<html>"), DataGoKrApiError, None),
        (_json({"OpenAPI_ServiceResponse": {}}), DataGoKrApiError, None),
    ],
)
def test_service_failures_are_told_apart(
    source: DataGoKrDailyPriceSource,
    fake: FakePortal,
    response: HttpResponse,
    error: type[DataGoKrApiError],
    code: str | None,
) -> None:
    """인증 오류, 한도 초과, 다른 오류를 응답 코드로 가른다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """
    fake.pages[ETF] = [response]
    with pytest.raises(DataGoKrApiError) as caught:
        source.get_daily_prices(DAY)
    assert type(caught.value) is error
    assert caught.value.code == code and caught.value.status == response.status


@pytest.mark.parametrize("status", [200, 403, 500])
@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("01", FailureKind.TRANSIENT),
        ("04", FailureKind.TRANSIENT),
        ("05", FailureKind.TRANSIENT),
        ("10", FailureKind.UNKNOWN),
        ("12", FailureKind.UNKNOWN),
        ("20", FailureKind.AUTH),
        ("22", FailureKind.DAILY_LIMIT),
        ("23", FailureKind.RATE_LIMIT),
        ("29", FailureKind.AUTH),
        ("30", FailureKind.AUTH),
        ("31", FailureKind.AUTH),
        ("98", FailureKind.UNKNOWN),
    ],
)
def test_response_codes_decide_the_kind(
    source: DataGoKrDailyPriceSource, fake: FakePortal, code: str, kind: FailureKind, status: int
) -> None:
    """응답 코드가 있으면 HTTP 상태와 관계없이 코드표로 종류를 정하고, 없는 코드는 UNKNOWN이다.

    @doc: knowledge/semantic/design/Connectors.md#공공데이터포털-코드표
    """
    fake.pages[STOCK] = [_gateway(code, "ERROR", status)]
    with pytest.raises(DataGoKrApiError) as caught:
        source.get_daily_prices(DAY)
    assert (caught.value.kind, caught.value.code) == (kind, code)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, FailureKind.AUTH),
        (429, FailureKind.RATE_LIMIT),
        (404, FailureKind.UNKNOWN),
        (503, FailureKind.TRANSIENT),
    ],
)
def test_failures_without_code_use_the_status(
    source: DataGoKrDailyPriceSource, fake: FakePortal, status: int, kind: FailureKind
) -> None:
    """응답 코드가 없으면 HTTP 상태로 종류를 정한다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    fake.pages[STOCK] = [HttpResponse(status=status, body=b"<html>")]
    with pytest.raises(DataGoKrApiError) as caught:
        source.get_daily_prices(DAY)
    assert (caught.value.kind, caught.value.code) == (kind, None)


@pytest.mark.parametrize(
    "pages",
    [
        [HttpResponse(status=200, body=b"not json")],
        [_json([])],
        [_json({})],
        [_json({"response": {"header": {"resultCode": "00"}}})],
        [_json({"response": {"body": {"pageNo": 1, "totalCount": 0}}})],
        [_body(pageNo=1, items={"item": [_row("005930")]})],
        [_body(pageNo=1, totalCount=1, items=[_row("005930")])],
        [_body(pageNo=1, totalCount=1, items={"item": 3})],
        [_page([_row("005930")], total=0)],
        [_page([_row("005930"), _row("000660")], total=1)],
        [_page([_row("005930")], total=2), _page([], total=2, page=2)],
        [_page([_row("005930")], total=2), _page([_row("000660")], total=3, page=2)],
        [_page([_row("005930")], total=2), _page([_row("005930")], total=2, page=1)],
        [_page([_row("005930")], total=2), _page([_row("005930")], total=2, page=2)],
        [_page(["row"])],
        [_page([_row("KR7005930003")])],
        [_page([_row(5930)])],
        [_page([_row("005930", basDt="20260610")])],
        [_page([_row("005930", mrktCtg="NASDAQ")])],
        [_page([_row("005930", mkp="3,170")])],
        [_page([_row("005930", mkp=True)])],
        [_page([_row("005930", lopr=-1)])],
        [_page([_row("005930", clpr=0)])],
        [_page([_row("005930", clpr=9999)])],
        [_page([_row("005930", trqu=1.5)])],
        [_page([_row("005930", trqu=None)])],
        [_page([_row("005930", mkp=None)])],
        [_page([_row("005930", lstgStCnt=None)])],
        [_page([_row("005930", lstgStCnt="0")])],
        [_page([_row("005930", lstgStCnt="1.5")])],
        [_page([_row("0000D0")])],
    ],
)
def test_malformed_responses_raise_plain_error(
    source: DataGoKrDailyPriceSource, fake: FakePortal, pages: list[HttpResponse]
) -> None:
    """형식이나 건수가 틀린 응답은 DataGoKrApiError가 아닌 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#623-오류와-빈-응답
    """
    fake.pages[STOCK] = pages
    with pytest.raises(MarketDataError) as caught:
        source.get_daily_prices(DAY)
    assert not isinstance(caught.value, DataGoKrApiError)
    assert caught.value.kind is FailureKind.MALFORMED


def test_wrong_day_stops_at_the_first_page(
    source: DataGoKrDailyPriceSource, fake: FakePortal
) -> None:
    """서버가 날짜 조건을 무시하면 첫 쪽에서 멈춘다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    fake.pages[STOCK] = [_page([_row("005930", basDt="20200102")], total=4_265_345)]
    with pytest.raises(MarketDataError, match="another day"):
        source.get_daily_prices(DAY)
    assert len(fake.requests) == 1


@pytest.mark.parametrize("value", ["20260611", datetime(2026, 6, 11)])
def test_bad_days_are_rejected_without_http(
    source: DataGoKrDailyPriceSource, fake: FakePortal, value: object
) -> None:
    """날짜가 아니면 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    with pytest.raises(TypeError):
        source.get_daily_prices(value)  # type: ignore[arg-type]
    assert fake.requests == []


@pytest.mark.parametrize(
    ("key", "error"),
    [
        (123, TypeError),
        ("", ValueError),
        (f"{KEY} ", ValueError),
        (f"{KEY}\nX", ValueError),
        (f"{KEY}키", ValueError),
        (quote(ENCODED_KEY), ValueError),
        (f"{KEY}%", ValueError),
        (f"{ENCODED_KEY}%20", ValueError),
        (f"{ENCODED_KEY}%0A", ValueError),
    ],
)
def test_bad_keys_are_rejected_without_showing_them(key: object, error: type[Exception]) -> None:
    """두 번 인코딩된 키, 깨진 키, 주소에 넣을 수 없는 키는 값을 보이지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    with pytest.raises(error) as caught:
        DataGoKrDailyPriceSource(service_key=key)  # type: ignore[arg-type]
    assert KEY not in str(caught.value) and ENCODED_KEY not in str(caught.value)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"http": "urllib"}, TypeError),
        ({"sleep": 1}, TypeError),
        ({"call_interval": 0.04}, TypeError),
        ({"call_interval": timedelta(seconds=-1)}, ValueError),
    ],
)
def test_constructor_rejects_bad_arguments(
    overrides: dict[str, object], error: type[Exception]
) -> None:
    """나머지 인자의 타입과 값을 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    with pytest.raises(error):
        DataGoKrDailyPriceSource(service_key=KEY, **overrides)  # type: ignore[arg-type]


def _assert_no_key(text: str) -> None:
    for secret in (KEY, ENCODED_KEY, ENCODED_KEY.lower(), quote(KEY)):
        assert secret not in text


def test_key_is_hidden_in_reprs_and_logs(
    source: DataGoKrDailyPriceSource, fake: FakePortal, caplog: pytest.LogCaptureFixture
) -> None:
    """공급원과 요청의 repr, 로그에 인증키나 주소가 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    caplog.set_level(logging.DEBUG)
    source.get_daily_prices(DAY)
    assert caplog.records
    for text in (repr(source), repr(fake.requests), caplog.text):
        _assert_no_key(text)
        assert "serviceKey" not in text


def test_key_is_hidden_when_http_fails(source: DataGoKrDailyPriceSource, fake: FakePortal) -> None:
    """HTTP 함수의 예외에 주소가 있어도 메시지를 가리고 원인 예외를 잇지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    fake.failure = OSError(f"cannot open https://example.invalid/?serviceKey={ENCODED_KEY} {KEY}")
    with pytest.raises(MarketDataError) as caught:
        source.get_daily_prices(DAY)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert caught.value.kind is FailureKind.TRANSIENT
    assert "cannot open" in str(caught.value) and "***" in str(caught.value)
    _assert_no_key("".join(traceback.format_exception(caught.value)))


@pytest.mark.parametrize(
    "response",
    [
        _gateway("30", f"bad key {KEY} {ENCODED_KEY}", 401),
        _page([_row(KEY)]),
    ],
)
def test_key_echoed_by_the_server_is_hidden(
    source: DataGoKrDailyPriceSource, fake: FakePortal, response: HttpResponse
) -> None:
    """서버가 되돌려 준 글에 든 인증키를 가린다.

    @doc: knowledge/semantic/design/Connectors.md#621-만들기와-호출-단위
    """
    fake.pages[STOCK] = [response]
    with pytest.raises(MarketDataError) as caught:
        source.get_daily_prices(DAY)
    assert "***" in str(caught.value) and caught.value.__context__ is None
    _assert_no_key(str(caught.value))


def test_daily_prices_reject_inconsistent_values(source: DataGoKrDailyPriceSource) -> None:
    """하루치 결과는 다른 날의 봉, 겹치는 종목, 틀린 타입을 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#622-요청과-응답
    """
    bar = source.get_daily_prices(DAY).bars[0]
    stock = bar.instrument
    good: dict[str, object] = {
        "day": DAY,
        "bars": (bar,),
        "untraded": (),
        "listed_shares": {stock: 1000},
    }
    assert DataGoKrDailyPrices(**good).bars == (bar,)  # type: ignore[arg-type]
    for overrides, error in (
        ({"day": date(2026, 6, 10)}, ValueError),
        ({"untraded": (stock,)}, ValueError),
        ({"bars": [bar]}, TypeError),
        ({"bars": ("x",)}, TypeError),
        ({"untraded": ("x",)}, TypeError),
        ({"listed_shares": [stock]}, TypeError),
        ({"listed_shares": {}}, ValueError),
        ({"bars": ()}, ValueError),
        ({"listed_shares": {stock: 0}}, ValueError),
        ({"listed_shares": {stock: True}}, TypeError),
        ({"listed_shares": {stock: Decimal(1000)}}, TypeError),
    ):
        with pytest.raises(error):
            DataGoKrDailyPrices(**(good | overrides))  # type: ignore[arg-type]


def test_redirect_is_a_failure_not_an_empty_day(source: DataGoKrDailyPriceSource, fake: FakePortal) -> None:
    """3xx는 빈 날이 아니라 실패이고, Location과 키는 글에 없다.

    @doc: knowledge/semantic/design/Connectors.md#62-공공데이터포털-일봉원주가
    """
    redirect = HttpResponse(status=302, body=b"", headers={"location": f"https://x.example/?serviceKey={KEY}"})
    fake.pages[STOCK] = [redirect]
    with pytest.raises(MarketDataError) as raised:
        source.get_daily_prices(DAY)
    assert raised.value.kind is FailureKind.UNKNOWN
    assert "x.example" not in str(raised.value) and KEY not in str(raised.value)
    assert len(fake.requests) == 1
