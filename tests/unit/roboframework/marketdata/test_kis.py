"""한국투자증권 시장 데이터 구현 roboframework.marketdata.kis를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import io
import json
import logging
import stat
import struct
import traceback
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from roboframework.market import AssetClass, BarInterval, Instrument, Market
from roboframework.marketdata import (
    FailureKind,
    InstrumentNotFoundError,
    MarketDataError,
    UnsupportedRequestError,
)
from roboframework.marketdata.kis import (
    EtfComponent,
    EtfComponents,
    HttpRequest,
    HttpResponse,
    KisApiError,
    KisChangeSign,
    KisDailyRecord,
    KisEnvironment,
    KisIndex,
    KisIndexSeries,
    KisMarketDataSource,
    KisMasterFile,
    KisSession,
    KisTradingStatus,
    change_sign_or_none,
    halted_or_none,
)

KST = Market.KR.timezone
APP_KEY = "PSappkeyEXAMPLE0000000000000000000000"
APP_SECRET = "appsecretEXAMPLE+/0000000000000000000000000000"
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=KST)
TRADING_DAY = date(2026, 12, 15)
RATE_LIMITED = {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}


def _json(payload: object, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(payload).encode())


def _token_payload(token: str = "TOKEN-1") -> dict[str, object]:
    return {
        "access_token": token,
        "access_token_token_expired": "2026-12-17 09:00:00",
        "token_type": "Bearer",
        "expires_in": 86400,
    }


def _session_times() -> list[str]:
    """09:00~15:19 연속 매매 380봉과 15:30 종가 단일가 1봉."""
    start = datetime.combine(TRADING_DAY, time(9, 0))
    times = [(start + timedelta(minutes=i)).strftime("%H%M%S") for i in range(380)]
    return [*times, "153000"]


def _after_market_times() -> list[str]:
    """16:00~19:59 애프터마켓 240봉."""
    start = datetime.combine(TRADING_DAY, time(16, 0))
    return [(start + timedelta(minutes=i)).strftime("%H%M%S") for i in range(240)]


def _minute_row(day: date, hhmmss: str, base: int) -> dict[str, str]:
    return {
        "stck_bsop_date": day.strftime("%Y%m%d"),
        "stck_cntg_hour": hhmmss,
        "stck_prpr": str(base + 5),
        "stck_oprc": str(base),
        "stck_hgpr": str(base + 10),
        "stck_lwpr": str(base - 10),
        "cntg_vol": str(base - 999),
        "acml_tr_pbmn": "1",
    }


def _day_row(day: date, base: int, **overrides: str) -> dict[str, str]:
    row = {
        "stck_bsop_date": day.strftime("%Y%m%d"),
        "stck_oprc": str(base),
        "stck_hgpr": str(base + 100),
        "stck_lwpr": str(base - 100),
        "stck_clpr": str(base + 50),
        "acml_vol": "123456",
        "flng_cls_code": "00",
        "prtt_rate": "0.00",
        "mod_yn": "N",
    }
    row.update(overrides)
    return row


class FakeKis:
    """한국투자증권 API와 마스터 파일 서버를 흉내 내는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.token_responses: list[HttpResponse] = [_json(_token_payload())]
        self.queued: list[HttpResponse] = []
        self.minute_rows: dict[date, list[dict[str, str]]] = {}
        self.day_rows: list[dict[str, str]] = []
        self.masters: dict[str, HttpResponse] = {}
        self.ignore_cursor = False

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        url = urlsplit(request.url)
        if url.hostname == "new.real.download.dws.co.kr":
            return self.masters.get(url.path.rsplit("/", 1)[-1], HttpResponse(status=404, body=b""))
        if url.path == "/oauth2/tokenP":
            return (
                self.token_responses.pop(0)
                if len(self.token_responses) > 1
                else self.token_responses[0]
            )
        if self.queued:
            return self.queued.pop(0)
        params = dict(parse_qsl(url.query, keep_blank_values=True))
        if request.headers["tr_id"] == "FHKST03010230":
            return self._minutes(params)
        return self._days(params)

    def add_minute_day(self, day: date, times: list[str]) -> None:
        self.minute_rows[day] = [_minute_row(day, t, 1000 + i) for i, t in enumerate(times)]

    def api_requests(self, tr_id: str) -> list[dict[str, str]]:
        return [
            dict(parse_qsl(urlsplit(r.url).query, keep_blank_values=True))
            for r in self.requests
            if r.headers.get("tr_id") == tr_id
        ]

    def token_requests(self) -> list[HttpRequest]:
        return [r for r in self.requests if urlsplit(r.url).path == "/oauth2/tokenP"]

    def _minutes(self, params: dict[str, str]) -> HttpResponse:
        day = datetime.strptime(params["FID_INPUT_DATE_1"], "%Y%m%d").date()
        cursor = params["FID_INPUT_HOUR_1"]
        rows = sorted(
            (
                r
                for r in self.minute_rows.get(day, [])
                if self.ignore_cursor or r["stck_cntg_hour"] <= cursor
            ),
            key=lambda r: r["stck_cntg_hour"],
            reverse=True,
        )[:120]
        earlier = [d for d in self.minute_rows if d < day]
        if len(rows) < 120 and earlier:
            previous = sorted(
                self.minute_rows[max(earlier)], key=lambda r: r["stck_cntg_hour"], reverse=True
            )
            rows += previous[: 120 - len(rows)]
        return _json(
            {
                "output1": {"hts_kor_isnm": "삼성전자"},
                "output2": rows,
                "rt_cd": "0",
                "msg_cd": "MCA00000",
            }
        )

    def _days(self, params: dict[str, str]) -> HttpResponse:
        first, last = params["FID_INPUT_DATE_1"], params["FID_INPUT_DATE_2"]
        rows = [
            r
            for r in self.day_rows
            if not r["stck_bsop_date"] or first <= r["stck_bsop_date"] <= last
        ]
        rows.sort(key=lambda r: r["stck_bsop_date"], reverse=True)
        return _json({"output1": {}, "output2": rows[:100], "rt_cd": "0", "msg_cd": "MCA00000"})


class Timer:
    """가짜 시계, 단조 시계, 잠자기.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.now = NOW
        self.ticks = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.ticks

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.ticks += seconds


@pytest.fixture
def fake() -> FakeKis:
    """가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakeKis()


@pytest.fixture
def timer() -> Timer:
    """가짜 시계와 잠자기.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return Timer()


@pytest.fixture
def make_source(fake: FakeKis, timer: Timer, tmp_path: Path) -> Callable[..., KisMarketDataSource]:
    """가짜 HTTP와 시계를 넣어 공급원을 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def make(**overrides: object) -> KisMarketDataSource:
        arguments: dict[str, object] = {
            "app_key": APP_KEY,
            "app_secret": APP_SECRET,
            "token_path": tmp_path / "kis" / "token.json",
            "http": fake,
            "clock": timer.clock,
            "monotonic": timer.monotonic,
            "sleep": timer.sleep,
        }
        arguments.update(overrides)
        return KisMarketDataSource(**arguments)  # type: ignore[arg-type]

    return make


def _day_range(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), KST)
    return start, start + timedelta(days=1)


# 만들기


def test_markets_and_intervals_by_environment(
    make_source: Callable[..., KisMarketDataSource],
) -> None:
    """국내만 다루고, 실전은 1분봉과 일봉, 모의는 일봉만 준다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    live = make_source()
    paper = make_source(environment=KisEnvironment.PAPER)
    assert live.markets == frozenset({Market.KR})
    assert live.intervals == frozenset({BarInterval.MINUTE_1, BarInterval.DAY})
    assert paper.intervals == frozenset({BarInterval.DAY})
    assert live.environment.domain == "https://openapi.koreainvestment.com:9443"
    assert paper.environment.domain == "https://openapivts.koreainvestment.com:29443"


def test_repr_hides_keys(make_source: Callable[..., KisMarketDataSource]) -> None:
    """repr에는 환경만 보이고 키가 나오지 않는다. 요청과 응답의 repr에도 헤더와 본문이 없다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    source = make_source()
    assert repr(source) == "KisMarketDataSource(environment=LIVE)"
    request = HttpRequest(
        method="GET", url="https://x/y", headers={"appkey": APP_KEY}, body=b"secret"
    )
    assert APP_KEY not in repr(request)
    assert "secret" not in repr(HttpResponse(status=200, body=b"secret"))


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"app_key": 123}, TypeError),
        ({"app_key": ""}, ValueError),
        ({"app_secret": f" {APP_SECRET}"}, ValueError),
        ({"token_path": 5}, TypeError),
        ({"environment": "LIVE"}, TypeError),
        ({"call_interval": 0.05}, TypeError),
        ({"call_interval": timedelta(seconds=-1)}, ValueError),
        ({"rate_limit_wait": 1}, TypeError),
        ({"max_rate_limit_retries": True}, TypeError),
        ({"max_rate_limit_retries": -1}, ValueError),
        ({"http": "urllib"}, TypeError),
    ],
)
def test_constructor_rejects_bad_arguments(
    make_source: Callable[..., KisMarketDataSource],
    overrides: dict[str, object],
    error: type[Exception],
) -> None:
    """타입이 틀리면 TypeError, 값이 틀리면 ValueError다. 키 검사 메시지에는 키 값이 없다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    with pytest.raises(error) as raised:
        make_source(**overrides)
    assert APP_SECRET not in str(raised.value)


def test_paper_minute_bars_are_unsupported_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """모의 환경에서 1분봉을 요청하면 HTTP를 부르지 않고 UnsupportedRequestError다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    source = make_source(environment=KisEnvironment.PAPER)
    with pytest.raises(UnsupportedRequestError):
        source.get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert fake.requests == []


def test_derivative_bars_are_unsupported(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """주식과 ETF가 아닌 종목은 HTTP를 부르지 않고 UnsupportedRequestError다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    future = Instrument(
        market=Market.KR,
        symbol="101S3000",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2027, 3, 11),
    )
    with pytest.raises(UnsupportedRequestError):
        make_source().get_bars(future, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert fake.requests == []


# HTTP와 호출 간격


def test_requests_carry_auth_headers(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """토큰 발급은 키를 본문에, 시세 조회는 토큰과 키와 거래 ID를 헤더에 담는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    token_request, query = fake.requests
    assert token_request.method == "POST"
    assert json.loads(token_request.body or b"") == {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
    }
    assert query.method == "GET"
    assert query.url.startswith(
        "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/"
    )
    assert query.headers == {
        "content-type": "application/json; charset=utf-8",
        "authorization": "Bearer TOKEN-1",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST03010100",
        "custtype": "P",
    }


@pytest.mark.parametrize(
    ("environment", "seconds"),
    [(KisEnvironment.LIVE, 0.06), (KisEnvironment.PAPER, 1.1)],
)
def test_default_call_interval_by_environment(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    timer: Timer,
    environment: KisEnvironment,
    seconds: float,
) -> None:
    """간격을 주지 않으면 API 호출 사이를 실전 0.06초, 모의 1.1초 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source(environment=environment)
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert timer.sleeps == [pytest.approx(seconds)]


def test_calls_are_spaced_by_interval(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer
) -> None:
    """API 호출 사이를 설정한 간격만큼 띄운다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source(call_interval=timedelta(seconds=2))
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert timer.sleeps == [pytest.approx(2.0), pytest.approx(2.0)]


def test_rate_limit_waits_and_retries(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer
) -> None:
    """EGW00201이면 기다렸다 같은 요청을 다시 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.queued = [_json(RATE_LIMITED, status=500)]
    source = make_source(
        rate_limit_wait=timedelta(seconds=3),
        max_rate_limit_retries=1,
        call_interval=timedelta(0),
    )
    bars = source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(bars) == 1
    assert timer.sleeps == [3.0]
    first, second = fake.api_requests("FHKST03010100")
    assert first == second


def test_rate_limit_gives_up_after_retries(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """정한 횟수만큼 다시 보내도 EGW00201이면 KisApiError다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.queued = [_json(RATE_LIMITED, status=500) for _ in range(3)]
    with pytest.raises(KisApiError) as raised:
        make_source(max_rate_limit_retries=2).get_bars(
            SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY)
        )
    assert raised.value.code == "EGW00201"
    assert len(fake.api_requests("FHKST03010100")) == 3


def test_market_data_does_not_inherit_paper_account_retries(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer,
) -> None:
    """모의 주소의 시세 조회도 모의 계좌의 원장 제한 재시도를 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.queued = [_json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500)]
    source = make_source(environment=KisEnvironment.PAPER, call_interval=timedelta(0), max_rate_limit_retries=3)
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert raised.value.code == "EGW00215"
    assert len(fake.api_requests("FHKST03010100")) == 1 and timer.sleeps == []


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (_json({"rt_cd": "1", "msg_cd": "OPSQ0001", "msg1": "조회할 자료가 없습니다"}), "OPSQ0001"),
        (HttpResponse(status=502, body=b"<html>bad gateway</html>"), None),
    ],
)
def test_other_failures_raise_kis_api_error(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    response: HttpResponse,
    code: str | None,
) -> None:
    """그 밖의 실패는 응답 코드를 담은 KisApiError(MarketDataError)이고 메시지에 키가 없다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    fake.queued = [response]
    with pytest.raises(KisApiError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert isinstance(raised.value, MarketDataError)
    assert raised.value.code == code
    for secret in (APP_KEY, APP_SECRET, "TOKEN-1"):
        assert secret not in str(raised.value)


def test_logs_hide_keys_and_token(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, caplog: pytest.LogCaptureFixture
) -> None:
    """토큰 발급, 다시 부르기, 조회의 로그에 키와 토큰이 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.queued = [_json(RATE_LIMITED)]
    with caplog.at_level(logging.DEBUG, logger="roboframework.marketdata.kis"):
        make_source(max_rate_limit_retries=1).get_bars(
            SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY)
        )
    assert "FHKST03010100" in caplog.text
    for secret in (APP_KEY, APP_SECRET, "TOKEN-1"):
        assert secret not in caplog.text


def test_rate_limit_is_not_retried_by_default(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer
) -> None:
    """기본으로는 다시 부르지 않고 RATE_LIMIT으로 바로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """
    fake.queued = [_json(RATE_LIMITED, status=500)]
    with pytest.raises(KisApiError) as raised:
        make_source(call_interval=timedelta(0)).get_bars(
            SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY)
        )
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, "EGW00201")
    assert len(fake.api_requests("FHKST03010100")) == 1
    assert timer.sleeps == []


# 에러 종류

CODE_KINDS = {
    FailureKind.AUTH: [
        *("EGW00003", "EGW00004", "EGW00102", "EGW00103", "EGW00104", "EGW00105"),
        *("EGW00121", "EGW00122", "EGW00123", "EGW00205", "EGW00206", "EGW00207", "EGW00304"),
    ],
    FailureKind.RATE_LIMIT: ["EGW00133", "EGW00201", "EGW00215"],
    FailureKind.TRANSIENT: [
        *("EGW00001", "EGW00002", "EGW00202", "EGW00203", "EGW00300", "EGW00301", "EGW00302"),
        *("EGW00316", "OPSQ0001", "OPSQ0010", "OPSQ0011", "OPSQ2003"),
        *("OPSQ3001", "OPSQ3002", "OPSQ3004"),
    ],
    FailureKind.INSTRUMENT: ["KIER2620"],
    FailureKind.UNKNOWN: ["OPSQ0002", "OPSQ1002", "EGW99999"],
}


@pytest.mark.parametrize("status", [200, 403, 500])
@pytest.mark.parametrize(
    ("code", "kind"), [(code, kind) for kind, codes in CODE_KINDS.items() for code in codes]
)
def test_response_codes_decide_the_kind(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    code: str,
    kind: FailureKind,
    status: int,
) -> None:
    """응답 코드가 있으면 HTTP 상태와 관계없이 코드표로 종류를 정하고, 없는 코드는 UNKNOWN이다.

    @doc: knowledge/semantic/design/Connectors.md#한국투자증권-코드표
    """
    source = make_source()
    fake.queued = [_json({"rt_cd": "1", "msg_cd": code, "msg1": "실패"}, status)]
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert (raised.value.kind, raised.value.code) == (kind, code)


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (HttpResponse(status=502, body=b"<html>"), FailureKind.TRANSIENT),
        (HttpResponse(status=403, body=b"<html>"), FailureKind.AUTH),
        (HttpResponse(status=429, body=b""), FailureKind.RATE_LIMIT),
        (HttpResponse(status=404, body=b""), FailureKind.UNKNOWN),
        (HttpResponse(status=200, body=b"<html>"), FailureKind.MALFORMED),
        (_json({"rt_cd": "1"}), FailureKind.MALFORMED),
        (_json({"rt_cd": "1"}, 500), FailureKind.TRANSIENT),
    ],
)
def test_failures_without_code_use_the_status(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    response: HttpResponse,
    kind: FailureKind,
) -> None:
    """응답 코드가 없으면 HTTP 상태로 종류를 정한다. 시세 조회와 토큰 발급이 같다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    source = make_source()
    fake.token_responses = [response]
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert (raised.value.kind, raised.value.code) == (kind, None)
    fake.token_responses = [_json(_token_payload())]
    fake.queued = [response]
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert (raised.value.kind, raised.value.code) == (kind, None)


def test_token_failures_have_kinds(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """토큰 발급의 error_code도 코드표를 따르고, 만료가 없거나 지나치게 큰 토큰 응답은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    for payload, kind in (
        ({"error_code": "EGW00103", "error_description": "x"}, FailureKind.AUTH),
        ({"error_code": "EGW00133", "error_description": "x"}, FailureKind.RATE_LIMIT),
        ({"access_token": "TOKEN-1"}, FailureKind.MALFORMED),
        ({"access_token": "TOKEN-1", "expires_in": 10**12}, FailureKind.MALFORMED),
        ({"access_token": "TOKEN-1", "expires_in": 10**30}, FailureKind.MALFORMED),
        ({"access_token": "TOKEN-1", "expires_in": "9" * 5000}, FailureKind.MALFORMED),
    ):
        fake.token_responses = [_json(payload)]
        with pytest.raises(KisApiError) as raised:
            make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
        assert raised.value.kind is kind


def test_secrets_are_hidden_on_every_failure_path(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """서버의 글과 코드, HTTP 함수의 예외에 키와 토큰이 있어도 예외와 로그에 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    caplog.set_level(logging.DEBUG)
    leak = f"{APP_KEY} {APP_SECRET} TOKEN-1"
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    caught: list[MarketDataError] = []

    def collect(failing: KisMarketDataSource) -> None:
        with pytest.raises(MarketDataError) as raised:
            failing.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
        caught.append(raised.value)

    fake.queued = [_json({"rt_cd": "1", "msg_cd": leak, "msg1": leak})]
    collect(source)
    assert "***" in str(caught[0])
    for error in (OSError(leak), RuntimeError(leak), MarketDataError(leak, code=leak)):

        def fail(request: HttpRequest, error: Exception = error) -> HttpResponse:
            raise error

        collect(make_source(http=fail))
    for error in caught:
        text = "".join(traceback.format_exception(error)) + str(error.code)
        for secret in (APP_KEY, APP_SECRET, "TOKEN-1"):
            assert secret not in text
    assert [error.kind for error in caught] == [
        FailureKind.UNKNOWN,
        FailureKind.TRANSIENT,
        FailureKind.UNKNOWN,
        FailureKind.UNKNOWN,
    ]
    for secret in (APP_KEY, APP_SECRET, "TOKEN-1"):
        assert secret not in caplog.text


# 접근 토큰


def test_token_is_issued_once_and_saved_privately(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path
) -> None:
    """토큰을 한 번 받아 사용자만 읽는 파일에 만료 시각과 함께 두고, 키는 파일에 두지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 1
    path = tmp_path / "kis" / "token.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    saved = json.loads(path.read_text())
    assert saved["access_token"] == "TOKEN-1"
    assert datetime.fromisoformat(saved["expires_at"]) == datetime(2026, 12, 17, 9, 0, tzinfo=KST)
    assert APP_KEY not in path.read_text() and APP_SECRET not in path.read_text()
    assert list(path.parent.iterdir()) == [path]


def test_saved_token_is_reused_by_new_source(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer
) -> None:
    """새로 만든 공급원도 만료 전이면 파일의 토큰을 쓰고 새로 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    timer.now = NOW + timedelta(hours=20)
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 1
    assert fake.requests[-1].headers["authorization"] == "Bearer TOKEN-1"


@pytest.mark.parametrize(
    "later",
    [timedelta(hours=24), timedelta(hours=23, minutes=56)],
)
def test_expiring_token_is_renewed(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, timer: Timer, later: timedelta
) -> None:
    """만료됐거나 만료 5분 전이 지났으면 새로 받아 파일을 바꾼다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.token_responses = [_json(_token_payload("TOKEN-1")), _json(_token_payload("TOKEN-2"))]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    timer.now = NOW + later
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 2
    assert fake.requests[-1].headers["authorization"] == "Bearer TOKEN-2"


def test_token_of_other_key_or_broken_file_is_not_used(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path
) -> None:
    """다른 키의 토큰이나 읽을 수 없는 파일은 쓰지 않고 새로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    make_source(app_key="PSotherKEY").get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 2
    (tmp_path / "kis" / "token.json").write_text("{not json")
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 3


def test_token_expiry_falls_back_to_expires_in(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path
) -> None:
    """만료 일시가 없으면 expires_in 초를 지금 시각에 더한다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.token_responses = [_json({"access_token": "TOKEN-1", "expires_in": 3600})]
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    saved = json.loads((tmp_path / "kis" / "token.json").read_text())
    assert datetime.fromisoformat(saved["expires_at"]) == NOW + timedelta(hours=1)


def test_token_failure_raises_kis_api_error(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """토큰을 받지 못하면 응답의 error_code를 담은 KisApiError이고 메시지에 키가 없다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.token_responses = [
        _json(
            {
                "error_code": "EGW00133",
                "error_description": "접근토큰 발급 잠시 후 다시 시도하세요(1분당 1회)",
            },
            403,
        )
    ]
    with pytest.raises(KisApiError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert raised.value.code == "EGW00133"
    assert APP_KEY not in str(raised.value) and APP_SECRET not in str(raised.value)


def _token_rejected(code: str = "EGW00123") -> HttpResponse:
    return _json({"rt_cd": "1", "msg_cd": code, "msg1": "기간이 만료된 token 입니다."}, 500)


def _sent_tokens(fake: FakeKis) -> list[str]:
    """시세 조회마다 보낸 토큰."""
    return [
        r.headers["authorization"].removeprefix("Bearer ")
        for r in fake.requests
        if "authorization" in r.headers
    ]


@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize("code", ["EGW00121", "EGW00122", "EGW00123"])
def test_rejected_token_is_replaced_once(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    tmp_path: Path,
    code: str,
    from_file: bool,
) -> None:
    """보관한 토큰이 거부되면 한 번 새로 받아 같은 요청을 다시 보내고 새 토큰을 보관한다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.token_responses = [_json(_token_payload("TOKEN-1")), _json(_token_payload("TOKEN-2"))]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    if from_file:
        source = make_source()
    fake.queued = [_token_rejected(code)]
    assert len(source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))) == 1
    assert _sent_tokens(fake) == ["TOKEN-1", "TOKEN-1", "TOKEN-2"]
    assert len(fake.token_requests()) == 2
    rejected, retried = fake.api_requests("FHKST03010100")[1:]
    assert rejected == retried
    saved = json.loads((tmp_path / "kis" / "token.json").read_text())
    assert saved["access_token"] == "TOKEN-2"


@pytest.mark.parametrize("second", ["TOKEN-2", "TOKEN-1"])
def test_rejected_new_token_ends_with_auth(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path, second: str
) -> None:
    """새로 받은 토큰(같은 토큰이 다시 온 때 포함)도 거부되면 AUTH로 끝나고 버린다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.token_responses = [_json(_token_payload("TOKEN-1")), _json(_token_payload(second))]
    source = make_source(max_rate_limit_retries=1)
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    # 초당 한도로 다시 보내는 사이에도 새로 받은 것을 기억한다.
    fake.queued = [_token_rejected(), _json(RATE_LIMITED), *[_token_rejected() for _ in range(5)]]
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert (raised.value.kind, raised.value.code) == (FailureKind.AUTH, "EGW00123")
    assert _sent_tokens(fake) == ["TOKEN-1", "TOKEN-1", second, second]
    assert len(fake.token_requests()) == 2
    assert not (tmp_path / "kis" / "token.json").exists()


def test_first_token_rejected_is_not_replaced(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """이번 조회에서 처음 받은 토큰이 거부되면 다시 받지 않는다. 다음 조회는 새로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.queued = [_token_rejected()]
    source = make_source()
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.AUTH
    assert len(fake.token_requests()) == 1
    assert len(source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))) == 1
    assert len(fake.token_requests()) == 2


def test_failed_replacement_keeps_the_rejected_token_discarded(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """새로 받기가 발급 횟수 초과로 실패하면 RATE_LIMIT이고, 다시 부르면 새로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.token_responses = [
        _json(_token_payload("TOKEN-1")),
        _json({"error_code": "EGW00133", "error_description": "1분당 1회"}, 403),
        _json(_token_payload("TOKEN-2")),
    ]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    fake.queued = [_token_rejected()]
    with pytest.raises(KisApiError) as raised:
        source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, "EGW00133")
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert _sent_tokens(fake) == ["TOKEN-1", "TOKEN-1", "TOKEN-2"]


def test_undeletable_token_file_does_not_stop_the_replacement(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """거부된 토큰의 파일을 지우지 못해도 새 토큰으로 덮어쓰고 계속한다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("no")

    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    fake.token_responses = [_json(_token_payload("TOKEN-1")), _json(_token_payload("TOKEN-2"))]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    fake.queued = [_token_rejected()]
    monkeypatch.setattr(Path, "unlink", refuse)
    assert len(source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))) == 1
    assert _sent_tokens(fake) == ["TOKEN-1", "TOKEN-1", "TOKEN-2"]


def test_other_auth_failures_keep_the_token(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """키, 권한, IP 문제와 코드 없는 403은 토큰을 버리거나 새로 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source()
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    for response in (
        _json({"rt_cd": "1", "msg_cd": "EGW00103"}, 403),
        _json({"rt_cd": "1", "msg_cd": "EGW00207"}, 403),
        HttpResponse(status=403, body=b""),
    ):
        fake.queued = [response]
        with pytest.raises(KisApiError) as raised:
            source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
        assert raised.value.kind is FailureKind.AUTH
    source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert len(fake.token_requests()) == 1


def test_unwritable_token_file_raises(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path
) -> None:
    """토큰 파일을 쓰지 못하면 종류가 STORAGE인 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    with pytest.raises(MarketDataError) as raised:
        make_source(token_path=blocked).get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.STORAGE


# 1분봉


def test_minute_bars_of_a_regular_session_day(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """정규장만 있는 날을 120건씩 시각을 바꿔 4번 불러 모든 봉을 시각 순서로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    fake.add_minute_day(TRADING_DAY - timedelta(days=1), _session_times())
    fake.add_minute_day(TRADING_DAY, _session_times())
    bars = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert len(bars) == 381
    assert bars[0].start == datetime.combine(TRADING_DAY, time(9, 0), KST)
    assert bars[-2].start == datetime.combine(TRADING_DAY, time(15, 19), KST)
    assert bars[-1].start == datetime.combine(TRADING_DAY, time(15, 30), KST)
    calls = fake.api_requests("FHKST03010230")
    assert [c["FID_INPUT_HOUR_1"] for c in calls] == ["235900", "132000", "112000", "092000"]
    assert {c["FID_INPUT_DATE_1"] for c in calls} == {"20261215"}
    assert calls[0] | {"FID_INPUT_HOUR_1": "x"} == {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": "005930",
        "FID_INPUT_DATE_1": "20261215",
        "FID_INPUT_HOUR_1": "x",
        "FID_PW_DATA_INCU_YN": "Y",
        "FID_FAKE_TICK_INCU_YN": "",
    }


def test_minute_bars_include_the_after_market(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """애프터마켓이 있는 날은 19:59 봉까지 빠짐없이 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    times = [*_session_times(), *_after_market_times()]
    fake.add_minute_day(TRADING_DAY - timedelta(days=1), times)
    fake.add_minute_day(TRADING_DAY, times)
    bars = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert [bar.start.strftime("%H%M%S") for bar in bars] == times
    assert len(bars) == 621
    calls = fake.api_requests("FHKST03010230")
    assert [c["FID_INPUT_HOUR_1"] for c in calls] == [
        "235900",
        "175900",
        "155900",
        "132000",
        "112000",
        "092000",
    ]


def test_minute_bar_starts_at_execution_minute(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """체결 시각을 봉의 시작으로 보고 가격과 거래량을 Decimal로 담는다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    fake.add_minute_day(TRADING_DAY, ["100000"])
    (bar,) = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert bar.start == datetime(2026, 12, 15, 10, 0, tzinfo=KST)
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (
        Decimal(1000),
        Decimal(1010),
        Decimal(990),
        Decimal(1005),
        Decimal(1),
    )
    for value in (bar.open, bar.high, bar.low, bar.close, bar.volume):
        assert type(value) is Decimal


def test_minute_bars_across_days_keep_range(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """여러 날에 걸친 범위는 날마다 따로 부르고, 범위 밖과 다른 날의 행은 버린다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    friday, monday = date(2026, 12, 11), date(2026, 12, 14)
    fake.add_minute_day(friday, _session_times())
    fake.add_minute_day(monday, _session_times())
    start = datetime.combine(friday, time(15, 0), KST)
    end = datetime.combine(monday, time(9, 3), KST).astimezone(UTC)
    bars = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, start, end)
    starts = [bar.start for bar in bars]
    assert starts[0] == start
    assert starts[-1] == datetime.combine(monday, time(9, 2), KST)
    assert len(starts) == 20 + 1 + 3
    calls = fake.api_requests("FHKST03010230")
    assert [(c["FID_INPUT_DATE_1"], c["FID_INPUT_HOUR_1"]) for c in calls] == [
        ("20261214", "090200"),
        ("20261213", "235900"),
        ("20261212", "235900"),
        ("20261211", "235900"),
    ]


def test_minute_rows_without_trades_are_skipped(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """가격이 0인 행과 빈 행은 봉을 만들지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.add_minute_day(TRADING_DAY, ["090000", "090100"])
    fake.minute_rows[TRADING_DAY][1]["stck_oprc"] = "0"
    fake.minute_rows[TRADING_DAY].append({"stck_bsop_date": "", "stck_cntg_hour": "000000"})
    bars = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert [bar.start.time() for bar in bars] == [time(9, 0)]


def _inconsistent_minute_rows(fake: FakeKis, volume: str) -> None:
    """세 봉 가운데 둘째 봉의 종가를 고가보다 높게 하고 거래량을 바꾼다."""
    fake.add_minute_day(TRADING_DAY, ["090000", "090100", "090200"])
    fake.minute_rows[TRADING_DAY][1].update(stck_prpr="5000", cntg_vol=volume)


def test_inconsistent_minute_rows_without_volume_are_skipped(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """거래량이 0이고 가격이 서로 맞지 않는 분봉은 빼고 나머지 봉을 준다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    _inconsistent_minute_rows(fake, "0")
    bars = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert [bar.start.time() for bar in bars] == [time(9, 0), time(9, 2)]


@pytest.mark.parametrize("volume", ["1", "-1", "", "없음"])
def test_inconsistent_minute_rows_with_other_volumes_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, volume: str
) -> None:
    """거래량이 0이 아니거나 숫자가 아니면 가격이 맞지 않는 분봉은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    _inconsistent_minute_rows(fake, volume)
    with pytest.raises(MarketDataError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.MALFORMED


def test_consistent_minute_rows_without_volume_stay_bars(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """거래량이 0이어도 가격이 맞는 분봉은 봉으로 준다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.add_minute_day(TRADING_DAY, ["090000"])
    fake.minute_rows[TRADING_DAY][0]["cntg_vol"] = "0"
    (bar,) = make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert bar.volume == 0


def test_old_day_without_data_gives_no_bars(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """서버가 보관하지 않는 날은 빈 응답이므로 봉이 없다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    assert make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY)) == ()
    assert len(fake.api_requests("FHKST03010230")) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("stck_cntg_hour", "100030"),
        ("stck_cntg_hour", "10시"),
        ("stck_hgpr", "980"),
        ("cntg_vol", "many"),
    ],
)
def test_malformed_minute_rows_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, field: str, value: str
) -> None:
    """분 단위가 아닌 시각, 봉 규칙을 어긴 가격, 숫자가 아닌 값은 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.add_minute_day(TRADING_DAY, ["100000"])
    fake.minute_rows[TRADING_DAY][0][field] = value
    with pytest.raises(MarketDataError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.MALFORMED


def test_minute_paging_that_does_not_move_raises(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """서버가 커서를 무시해 같은 봉을 되풀이하면 끝없이 부르지 않고 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    fake.add_minute_day(TRADING_DAY, _session_times())
    fake.ignore_cursor = True
    with pytest.raises(MarketDataError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.MALFORMED


def test_conflicting_duplicate_bars_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """같은 시각의 봉이 다른 값으로 두 번 오면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000), _day_row(TRADING_DAY, 60000)]
    with pytest.raises(MarketDataError) as raised:
        make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.MALFORMED


# 일봉


def test_daily_bars_use_adjusted_prices_in_100_day_windows(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """수정주가로 달력 100일씩 나눠 부르고, 체결 없는 행을 빼고 시각 순서로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#615-일봉수정주가
    """
    first = date(2026, 1, 1)
    days = [
        first + timedelta(days=i) for i in range(349) if (first + timedelta(days=i)).weekday() < 5
    ]
    fake.day_rows = [_day_row(day, 50000 + i) for i, day in enumerate(days)]
    fake.day_rows[5] = _day_row(days[5], 0, stck_oprc="0", stck_hgpr="0", stck_lwpr="0", mod_yn="Y")
    fake.day_rows.append({"stck_bsop_date": ""})
    start = datetime.combine(first, time(0), KST)
    end = datetime.combine(date(2026, 12, 16), time(0), KST)
    bars = make_source().get_bars(SAMSUNG, BarInterval.DAY, start, end)
    assert len(bars) == len(days) - 1
    assert bars[0].start == start and bars[0].close == Decimal(50050)
    assert all(bar.start.time() == time(0) for bar in bars)
    calls = fake.api_requests("FHKST03010100")
    assert [(c["FID_INPUT_DATE_1"], c["FID_INPUT_DATE_2"]) for c in calls] == [
        ("20260101", "20260410"),
        ("20260411", "20260719"),
        ("20260720", "20261027"),
        ("20261028", "20261215"),
    ]
    assert all(c["FID_ORG_ADJ_PRC"] == "0" and c["FID_PERIOD_DIV_CODE"] == "D" for c in calls)
    assert all(
        c["FID_COND_MRKT_DIV_CODE"] == "J" and c["FID_INPUT_ISCD"] == "005930" for c in calls
    )


def test_daily_bars_work_in_paper(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """모의 환경은 모의 도메인으로 일봉을 받는다.

    @doc: knowledge/semantic/design/Connectors.md#615-일봉수정주가
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source(environment=KisEnvironment.PAPER)
    (bar,) = source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert bar.volume == Decimal(123456)
    assert all(
        r.url.startswith("https://openapivts.koreainvestment.com:29443/") for r in fake.requests
    )


# 일봉과 락 구분·분할 비율


def test_daily_records_carry_bars_and_adjustments_in_one_query(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """한 번의 조회로 봉과 락 구분, 분할 비율을 날짜 순서로 준다. 체결 없는 날도 기록이 있다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    halted, split, ex_dividend = date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 14)
    fake.day_rows = [
        _day_row(halted, 0, stck_oprc="0", stck_hgpr="0", stck_lwpr="0", flng_cls_code="01"),
        _day_row(split, 10000, prtt_rate="-74.93"),
        _day_row(ex_dividend, 10100, flng_cls_code="02"),
        _day_row(TRADING_DAY, 10200, flng_cls_code="", prtt_rate=""),
        _day_row(TRADING_DAY, 10200, flng_cls_code="", prtt_rate=""),
        {"stck_bsop_date": ""},
    ]
    start = datetime.combine(halted, time(0), KST)
    end = datetime.combine(TRADING_DAY, time(0), KST) + timedelta(days=1)
    source = make_source()
    records = source.get_daily_records(SAMSUNG, start, end)
    assert [(r.day, r.ex_code, r.split_rate) for r in records] == [
        (halted, "01", None),
        (split, None, Decimal("0.2507")),
        (ex_dividend, "02", None),
        (TRADING_DAY, None, None),
    ]
    assert records[0].bar is None
    assert len(fake.api_requests("FHKST03010100")) == 1
    assert tuple(r.bar for r in records if r.bar) == source.get_bars(
        SAMSUNG, BarInterval.DAY, start, end
    )
    first, second = fake.api_requests("FHKST03010100")
    assert first == second


def test_daily_rows_without_volume_have_no_bar(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """거래가 멈춰 가격이 모두 앞 종가이고 거래량만 0인 날은 봉이 없고 기록은 있다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    halted = date(2026, 12, 14)
    flat = dict.fromkeys(("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"), "7000")
    fake.day_rows = [
        _day_row(halted, 0, **flat, acml_vol="0"),
        _day_row(TRADING_DAY, 7000),
    ]
    start = datetime.combine(halted, time(0), KST)
    end = start + timedelta(days=2)
    source = make_source()
    bars = source.get_bars(SAMSUNG, BarInterval.DAY, start, end)
    assert [bar.start.date() for bar in bars] == [TRADING_DAY]
    records = source.get_daily_records(SAMSUNG, start, end)
    assert [(r.day, r.bar is None) for r in records] == [(halted, True), (TRADING_DAY, False)]


def _inconsistent_day_row(volume: str) -> dict[str, str]:
    """종가가 고가보다 높은 행. 거래량 0으로 실제로 온 적이 있다(0113P0, 2026-12-16)."""
    prices = dict.fromkeys(("stck_oprc", "stck_hgpr", "stck_lwpr"), "103465")
    return _day_row(TRADING_DAY, 0, **prices, stck_clpr="103480", acml_vol=volume)


def test_prices_of_days_without_volume_are_not_checked(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """거래량이 0이면 가격이 서로 맞지 않아도 거래가 없던 날이다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.day_rows = [_inconsistent_day_row("0")]
    source = make_source()
    assert source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY)) == ()
    (record,) = source.get_daily_records(SAMSUNG, *_day_range(TRADING_DAY))
    assert record == KisDailyRecord(day=TRADING_DAY, bar=None, ex_code=None, split_rate=None)


@pytest.mark.parametrize("volume", ["1", "-1", "", "없음"])
def test_inconsistent_prices_with_other_volumes_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, volume: str
) -> None:
    """거래량이 0이 아니거나 숫자가 아니면 가격이 맞지 않는 행은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.day_rows = [_inconsistent_day_row(volume)]
    source = make_source()
    for fetch in (
        lambda: source.get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY)),
        lambda: source.get_daily_records(SAMSUNG, *_day_range(TRADING_DAY)),
    ):
        with pytest.raises(MarketDataError) as raised:
            fetch()
        assert raised.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    ("value", "ratio"),
    [
        ("-0.17", Decimal("0.9983")),
        ("-74.93", Decimal("0.2507")),
        ("-99.99", Decimal("0.0001")),
        ("25.00", Decimal("1.25")),
        ("-0.12345678", Decimal("0.9987654322")),
        ("0.00", None),
        ("", None),
    ],
)
def test_split_rate_is_the_ratio_of_the_base_price(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    value: str,
    ratio: Decimal | None,
) -> None:
    """응답의 백분율 변화를 기준가 ÷ 전일 종가인 비율로 정확히 바꾼다. 0과 빈 값은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = [_day_row(TRADING_DAY, 10000, prtt_rate=value)]
    (record,) = make_source().get_daily_records(SAMSUNG, *_day_range(TRADING_DAY))
    assert record.split_rate == ratio


def test_daily_records_keep_the_half_open_range(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """0시가 start 이상 end 미만인 날만 준다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = [_day_row(date(2026, 12, 14), 10000), _day_row(TRADING_DAY, 10100)]
    start = datetime.combine(date(2026, 12, 14), time(9), KST)
    records = make_source().get_daily_records(SAMSUNG, start, start + timedelta(days=1))
    assert [r.day for r in records] == [TRADING_DAY]


@pytest.mark.parametrize(
    "rows",
    [
        [_day_row(TRADING_DAY, 10000, flng_cls_code="X1")],
        [_day_row(TRADING_DAY, 10000, flng_cls_code="1")],
        [_day_row(TRADING_DAY, 10000, prtt_rate="half")],
        [_day_row(TRADING_DAY, 10000, prtt_rate="-100.00")],
        [_day_row(TRADING_DAY, 10000, prtt_rate="-150.00")],
        [_day_row(TRADING_DAY, 10000, prtt_rate="-0.123456789")],
        [_day_row(TRADING_DAY, 10000, prtt_rate="1E+30")],
        [{k: v for k, v in _day_row(TRADING_DAY, 10000).items() if k != "flng_cls_code"}],
        [{k: v for k, v in _day_row(TRADING_DAY, 10000).items() if k != "prtt_rate"}],
        [_day_row(TRADING_DAY, 10000), _day_row(TRADING_DAY, 10000, flng_cls_code="02")],
    ],
)
def test_malformed_daily_records_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, rows: list[dict[str, str]]
) -> None:
    """락 구분이나 분할 비율의 형식이 틀리거나 같은 날 기록이 다르면 오류다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = rows
    with pytest.raises(MarketDataError) as raised:
        make_source().get_daily_records(SAMSUNG, *_day_range(TRADING_DAY))
    assert raised.value.kind is FailureKind.MALFORMED


def test_daily_records_reject_bad_requests_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """입력 검사는 get_bars와 같고 HTTP를 부르기 전에 한다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    source = make_source()
    start, end = _day_range(TRADING_DAY)
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    future = Instrument(
        market=Market.KR,
        symbol="101W09",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2026, 12, 10),
    )
    with pytest.raises(TypeError):
        source.get_daily_records("005930", start, end)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        source.get_daily_records(SAMSUNG, end, start)
    for instrument in (apple, future):
        with pytest.raises(UnsupportedRequestError):
            source.get_daily_records(instrument, start, end)
    assert fake.requests == []


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"day": NOW}, TypeError),
        ({"bar": "bar"}, TypeError),
        ({"ex_code": 1}, TypeError),
        ({"ex_code": "001"}, ValueError),
        ({"split_rate": 0.5}, TypeError),
        ({"split_rate": Decimal(0)}, ValueError),
    ],
)
def test_daily_record_rejects_bad_values(
    overrides: dict[str, object], error: type[Exception]
) -> None:
    """하루 기록은 만들 때 값을 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    values: dict[str, object] = {
        "day": TRADING_DAY,
        "bar": None,
        "ex_code": None,
        "split_rate": None,
    }
    with pytest.raises(error):
        KisDailyRecord(**(values | overrides))  # type: ignore[arg-type]


def test_daily_record_rejects_bar_of_another_day(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """봉의 날짜가 기록의 날짜와 다르면 오류다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = [_day_row(TRADING_DAY, 10000)]
    (bar,) = make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    with pytest.raises(ValueError):
        KisDailyRecord(day=date(2026, 12, 14), bar=bar, ex_code=None, split_rate=None)


# 종목 목록과 지수 구성


def _master_line(
    symbol: str,
    name: str,
    group: str,
    tail_length: int,
    index_column: int,
    flag: str,
    lot: tuple[int, int, str],
) -> str:
    tail = [" "] * tail_length
    tail[0:2] = group
    tail[index_column] = flag
    start, end, text = lot
    tail[start:end] = text.rjust(end - start, "0")
    return f"{symbol:<9}{'KR7' + symbol + '000':<12.12}{name}" + "".join(tail)


def _master_zip(member: str, lines: list[str]) -> HttpResponse:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, "\n".join(lines).encode("cp949") + b"\n")
    return HttpResponse(status=200, body=buffer.getvalue())


def _patched_zip(*, flags: int = 0, method: int = 0) -> HttpResponse:
    """암호 표시나 압축 방식 번호를 바꾼 마스터 파일. 파일 머리와 목차에 같은 값을 쓴다."""
    body = bytearray(_master_zip("kospi_code.mst", ["x"]).body)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = body.index(signature) + offset
        body[start : start + 4] = struct.pack("<HH", flags, method)
    return HttpResponse(status=200, body=bytes(body))


@pytest.fixture
def masters(fake: FakeKis) -> FakeKis:
    """코스피·코스닥 마스터 파일을 둔 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def kospi(symbol: str, name: str, group: str, flag: str, lot: str = "1") -> str:
        return _master_line(symbol, name, group, 227, 18, flag, (50, 55, lot))

    def kosdaq(symbol: str, name: str, group: str, flag: str) -> str:
        return _master_line(symbol, name, group, 221, 35, flag, (45, 50, "1"))

    fake.masters["kospi_code.mst.zip"] = _master_zip(
        "kospi_code.mst",
        [
            kospi("005930", "삼성전자", "ST", "5"),
            kospi("000660", "SK하이닉스", "ST", "5"),
            kospi("005935", "삼성전자우", "ST", "0", lot=""),
            kospi("069500", "KODEX 200", "EF", "0"),
            kospi("Q500001", "어떤ETN", "EN", "0"),
        ],
    )
    fake.masters["kosdaq_code.mst.zip"] = _master_zip(
        "kosdaq_code.mst",
        [
            kosdaq("247540", "에코프로비엠", "ST", "Y"),
            kosdaq("091990", "셀트리온헬스케어", "ST", "N"),
            kosdaq("900110", "외국주권", "FS", "N"),
        ],
    )
    return fake


def test_list_instruments_reads_master_files(
    make_source: Callable[..., KisMarketDataSource], masters: FakeKis
) -> None:
    """코스피·코스닥 마스터 파일에서 주식과 ETF만 키 없이 낸다.

    @doc: knowledge/semantic/design/Connectors.md#617-종목-목록
    """
    infos = make_source().list_instruments(Market.KR)
    by_symbol = {info.instrument.symbol: info for info in infos}
    assert sorted(by_symbol) == ["000660", "005930", "005935", "069500", "091990", "247540"]
    assert by_symbol["005930"].name == "삼성전자"
    assert by_symbol["005930"].exchange == "KOSPI"
    assert by_symbol["069500"].instrument.asset_class is AssetClass.ETF
    assert by_symbol["247540"].exchange == "KOSDAQ"
    assert by_symbol["005935"].lot_size == Decimal(1)
    assert masters.token_requests() == []
    assert all("appkey" not in r.headers for r in masters.requests)


def test_get_instrument_from_master(
    make_source: Callable[..., KisMarketDataSource], masters: FakeKis
) -> None:
    """종목 코드로 찾고, 없으면 InstrumentNotFoundError다.

    @doc: knowledge/semantic/design/Connectors.md#617-종목-목록
    """
    source = make_source()
    assert source.get_instrument(Market.KR, "247540").name == "에코프로비엠"
    with pytest.raises(InstrumentNotFoundError):
        source.get_instrument(Market.KR, "Q500001")


def test_list_index_members(
    make_source: Callable[..., KisMarketDataSource], masters: FakeKis
) -> None:
    """KOSPI200은 섹터 업종 칸이 0이 아닌 종목, KOSDAQ150은 지수 여부가 Y인 종목을 코드 순서로 낸다.

    @doc: knowledge/semantic/design/Connectors.md#618-지수-구성-종목
    """
    source = make_source()
    kospi200 = source.list_index_members(KisIndex.KOSPI200)
    assert [info.instrument.symbol for info in kospi200] == ["000660", "005930"]
    assert [info.instrument.symbol for info in source.list_index_members(KisIndex.KOSDAQ150)] == [
        "247540"
    ]
    with pytest.raises(TypeError):
        source.list_index_members("KOSPI200")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (HttpResponse(status=404, body=b""), FailureKind.UNKNOWN),
        (HttpResponse(status=403, body=b""), FailureKind.UNKNOWN),
        (HttpResponse(status=503, body=b""), FailureKind.TRANSIENT),
        (HttpResponse(status=200, body=b"not a zip"), FailureKind.MALFORMED),
        (_master_zip("other.mst", ["x"]), FailureKind.MALFORMED),
        (_patched_zip(flags=1), FailureKind.MALFORMED),
        (_patched_zip(method=99), FailureKind.MALFORMED),
        (_master_zip("kospi_code.mst", ["005930   short"]), FailureKind.MALFORMED),
        (_master_zip("kospi_code.mst", []), FailureKind.MALFORMED),
    ],
)
def test_broken_master_file_raises(
    make_source: Callable[..., KisMarketDataSource],
    masters: FakeKis,
    response: HttpResponse,
    kind: FailureKind,
) -> None:
    """마스터 파일을 받지 못하거나 압축이나 줄 형식이 틀리면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#617-종목-목록
    """
    masters.masters["kospi_code.mst.zip"] = response
    with pytest.raises(MarketDataError) as raised:
        make_source().list_instruments(Market.KR)
    assert raised.value.kind is kind


def test_master_file_names() -> None:
    """값은 압축 안의 파일 이름이다.

    @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
    """
    assert {file.name: file.value for file in KisMasterFile} == {
        "THEME": "theme_code.mst",
        "SECTOR": "idxcode.mst",
        "KOSPI": "kospi_code.mst",
        "KOSDAQ": "kosdaq_code.mst",
    }


@pytest.mark.parametrize("environment", list(KisEnvironment))
@pytest.mark.parametrize("file", list(KisMasterFile))
def test_download_master_returns_the_server_bytes(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    file: KisMasterFile,
    environment: KisEnvironment,
) -> None:
    """서버가 준 압축 파일을 바이트 그대로 주고, 줄 형식을 보지 않으며, 키와 토큰을 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
    """
    response = _master_zip(file.value, ["001반도체   005930"])
    fake.masters[f"{file.value}.zip"] = response
    assert make_source(environment=environment).download_master(file) == response.body
    (request,) = fake.requests
    assert request.url == f"https://new.real.download.dws.co.kr/common/master/{file.value}.zip"
    assert (request.method, dict(request.headers), request.body) == ("GET", {}, None)


def _corrupted_zip(member: str) -> HttpResponse:
    """목차는 멀쩡하고 내용만 바뀌어 체크섬이 맞지 않는 압축 파일."""
    body = _master_zip(member, ["CONTENT"]).body
    return HttpResponse(status=200, body=body.replace(b"CONTENT", b"CHANGED"))


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (HttpResponse(status=404, body=b""), FailureKind.UNKNOWN),
        (HttpResponse(status=503, body=b""), FailureKind.TRANSIENT),
        (HttpResponse(status=200, body=b""), FailureKind.MALFORMED),
        (HttpResponse(status=200, body=b"<html>"), FailureKind.MALFORMED),
        (
            HttpResponse(status=200, body=_master_zip("theme_code.mst", ["x" * 99]).body[:-30]),
            FailureKind.MALFORMED,
        ),
        (_corrupted_zip("theme_code.mst"), FailureKind.MALFORMED),
        (_master_zip("idxcode.mst", ["x"]), FailureKind.MALFORMED),
        (_master_zip("theme_code.mst", []), FailureKind.MALFORMED),
    ],
)
def test_download_master_failures_have_kinds(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    response: HttpResponse,
    kind: FailureKind,
) -> None:
    """받지 못했거나, 압축이 깨졌거나, 안의 파일이 없거나 비었으면 종류가 있는 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
    """
    fake.masters["theme_code.mst.zip"] = response
    with pytest.raises(MarketDataError) as raised:
        make_source().download_master(KisMasterFile.THEME)
    assert raised.value.kind is kind


def test_download_master_rejects_other_types(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """KisMasterFile이 아니면 HTTP를 부르지 않고 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
    """
    with pytest.raises(TypeError):
        make_source().download_master("theme_code.mst")  # type: ignore[arg-type]
    assert fake.requests == []


# 증권그룹


def _stock_info(output: object) -> HttpResponse:
    return _json({"rt_cd": "0", "msg_cd": "KIOK0530", "msg1": "정상", "output": output})


def test_security_group_is_read_from_stock_info(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """주식기본조회 한 번으로 증권그룹을 준다. 상장폐지된 종목도 된다.

    @doc: knowledge/semantic/design/Connectors.md#6110-증권그룹
    """
    delisted = Instrument(market=Market.KR, symbol="140910", asset_class=AssetClass.STOCK)
    fake.queued = [
        _stock_info({"scty_grp_id_cd": "ST", "lstg_abol_dt": ""}),
        _stock_info({"scty_grp_id_cd": "RT", "lstg_abol_dt": "20260610"}),
    ]
    source = make_source()
    assert source.get_security_group(SAMSUNG) == "ST"
    assert source.get_security_group(delisted) == "RT"
    assert fake.api_requests("CTPF1002R") == [
        {"PRDT_TYPE_CD": "300", "PDNO": "005930"},
        {"PRDT_TYPE_CD": "300", "PDNO": "140910"},
    ]
    assert urlsplit(fake.requests[-1].url).path == (
        "/uapi/domestic-stock/v1/quotations/search-stock-info"
    )


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_stock_info({"scty_grp_id_cd": ""}), FailureKind.INSTRUMENT),
        (_json({"rt_cd": "7", "msg_cd": "KIER2620", "msg1": "틀림"}), FailureKind.INSTRUMENT),
        (_stock_info({}), FailureKind.MALFORMED),
        (_stock_info(None), FailureKind.MALFORMED),
        (_stock_info([]), FailureKind.MALFORMED),
        (_stock_info({"scty_grp_id_cd": 12}), FailureKind.MALFORMED),
        (_stock_info({"scty_grp_id_cd": "S"}), FailureKind.MALFORMED),
        (_stock_info({"scty_grp_id_cd": "STK"}), FailureKind.MALFORMED),
        (_stock_info({"scty_grp_id_cd": "주권"}), FailureKind.MALFORMED),
    ],
)
def test_missing_security_group_raises(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    response: HttpResponse,
    kind: FailureKind,
) -> None:
    """그룹이 없거나 두 글자가 아니면 조용히 넘기지 않고 종류가 있는 예외를 낸다.

    @doc: knowledge/semantic/design/Connectors.md#6110-증권그룹
    """
    fake.queued = [response]
    with pytest.raises(MarketDataError) as raised:
        make_source().get_security_group(SAMSUNG)
    assert raised.value.kind is kind


def test_security_group_rejects_bad_requests_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """모의 환경과 다루지 않는 종목은 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6110-증권그룹
    """
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    future = Instrument(
        market=Market.KR,
        symbol="101W09",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2026, 12, 10),
    )
    with pytest.raises(TypeError):
        make_source().get_security_group("005930")  # type: ignore[arg-type]
    for instrument in (apple, future):
        with pytest.raises(UnsupportedRequestError):
            make_source().get_security_group(instrument)
    with pytest.raises(UnsupportedRequestError):
        make_source(environment=KisEnvironment.PAPER).get_security_group(SAMSUNG)
    assert fake.requests == []


# ETF 구성 종목

KODEX_200 = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)


def _etf_row(symbol: object, weight: object, name: object = "어떤종목") -> dict[str, object]:
    return {
        "stck_shrn_iscd": symbol,
        "hts_kor_isnm": name,
        "etf_cnfg_issu_rlim": weight,
        "etf_vltn_amt": "1000",
    }


def _etf_response(count: object, rows: object) -> HttpResponse:
    return _json(
        {
            "rt_cd": "0",
            "msg_cd": "MCA00000",
            "output1": {"etf_cnfg_issu_cnt": count},
            "output2": rows,
        }
    )


def test_etf_components_are_ordered_by_weight(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """한 번 불러 비중을 0~1로 바꾸고 큰 순서로 준다. 빈 행은 빼고 같은 행은 하나로 둔다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [
        _etf_response(
            "4",
            [
                _etf_row("042700", "9.50", "한미반도체"),
                _etf_row("000660", "25.17", "SK하이닉스"),
                _etf_row("005930", "25.17", "삼성전자"),
                _etf_row("005930", "25.17", "삼성전자"),
                _etf_row("", "", ""),
            ],
        )
    ]
    result = make_source().get_etf_components(KODEX_200)
    assert result == EtfComponents(
        component_count=4,
        components=(
            EtfComponent(symbol="000660", name="SK하이닉스", weight=Decimal("0.2517")),
            EtfComponent(symbol="005930", name="삼성전자", weight=Decimal("0.2517")),
            EtfComponent(symbol="042700", name="한미반도체", weight=Decimal("0.095")),
        ),
    )
    assert not result.components_withheld
    assert (result.missing_count, result.weight_sum) == (1, Decimal("0.5984"))
    assert fake.api_requests("FHKST121600C0") == [
        {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": "069500",
            "FID_COND_SCR_DIV_CODE": "11216",
        }
    ]
    assert (
        urlsplit(fake.requests[-1].url).path
        == "/uapi/etfetn/v1/quotations/inquire-component-stock-price"
    )


def test_etf_components_show_that_the_list_is_cut(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """201종목 가운데 30개만 와도 오류가 아니고, 빠진 수와 비중 합으로 알 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [_etf_response("201", [_etf_row(f"{i:06d}", "2.5") for i in range(30)])]
    result = make_source().get_etf_components(KODEX_200)
    assert (result.component_count, len(result.components)) == (201, 30)
    assert (result.missing_count, result.weight_sum) == (171, Decimal("0.75"))


def test_weight_sum_of_a_mixed_etf_does_not_mean_complete(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """해외 종목이 섞인 ETF는 국내 종목끼리 100%로 온다. 빠진 것은 missing_count로 안다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [_etf_response("21", [_etf_row("005930", "100.00", "삼성전자")])]
    result = make_source().get_etf_components(KODEX_200)
    assert len(result.components) == 1
    assert not result.components_withheld
    assert (result.missing_count, result.weight_sum) == (20, Decimal(1))


@pytest.mark.parametrize("count", [31, 0])
def test_etf_without_a_list_is_withheld_not_an_error(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, count: int
) -> None:
    """목록이 비면(해외 주식 ETF) 오류가 아니라 구성을 알 수 없는 값이다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [_etf_response(str(count), [])]
    result = make_source().get_etf_components(KODEX_200)
    assert result == EtfComponents(component_count=count, components=())
    assert result.components_withheld
    assert (result.missing_count, result.weight_sum) == (count, Decimal(0))


@pytest.mark.parametrize(
    "response",
    [
        _json({"rt_cd": "0", "output2": []}),
        _etf_response("", []),
        _etf_response("-1", []),
        _etf_response(None, []),
        _etf_response("1", None),
        _etf_response("1", {}),
        _etf_response("1", ["005930"]),
        _etf_response("1", [{}]),
        _etf_response("1", [_etf_row("005930", "")]),
        _etf_response("1", [_etf_row("005930", "100.01")]),
        _etf_response("1", [_etf_row("005930", "-0.01")]),
        _etf_response("1", [_etf_row("005930", "1", name="")]),
        _etf_response("2", [_etf_row("005930", "1"), _etf_row("005930", "2")]),
    ],
)
def test_malformed_etf_components_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, response: HttpResponse
) -> None:
    """종목 수나 목록이 없거나, 값이 틀리거나, 같은 종목이 다른 값으로 오면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [response]
    with pytest.raises(MarketDataError) as raised:
        make_source().get_etf_components(KODEX_200)
    assert raised.value.kind is FailureKind.MALFORMED


def test_etf_components_fail_like_other_queries(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """응답 코드가 있는 실패는 코드표의 종류다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    fake.queued = [_json(RATE_LIMITED, 500)]
    with pytest.raises(KisApiError) as raised:
        make_source().get_etf_components(KODEX_200)
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, "EGW00201")


def test_etf_components_reject_bad_requests_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """모의 환경, 해외 종목, ETF가 아닌 종목은 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    spy = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.ETF)
    with pytest.raises(TypeError):
        make_source().get_etf_components("069500")  # type: ignore[arg-type]
    for instrument in (spy, SAMSUNG):
        with pytest.raises(UnsupportedRequestError):
            make_source().get_etf_components(instrument)
    with pytest.raises(UnsupportedRequestError):
        make_source(environment=KisEnvironment.PAPER).get_etf_components(KODEX_200)
    assert fake.requests == []


def test_etf_component_values_are_checked() -> None:
    """비중 범위, 종목 수, 순서, 중복을 만들 때 검사한다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """
    small = EtfComponent(symbol="005930", name="삼성전자", weight=Decimal("0.1"))
    large = EtfComponent(symbol="000660", name="SK하이닉스", weight=Decimal("0.2"))
    with pytest.raises(TypeError):
        EtfComponent(symbol="005930", name="삼성전자", weight=0.1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        EtfComponent(symbol="005930", name="삼성전자", weight=Decimal("1.1"))
    for count, components, error in (
        (True, (), TypeError),
        (-1, (), ValueError),
        (1, [small], TypeError),
        (2, (small, large), ValueError),
        (2, (small, small), ValueError),
    ):
        with pytest.raises(error):
            EtfComponents(component_count=count, components=components)  # type: ignore[arg-type]


# 지수 일별 종가

INDEX_CODES = [(KisIndexSeries.KOSPI, "0001"), (KisIndexSeries.KOSPI200, "2001")]
# 실전 키로 부른 종가(reference/api/kis/실제응답확인.md).
CONFIRMED_INDEX_CLOSES = {
    KisIndexSeries.KOSPI: {
        date(2020, 1, 2): "2175.17",
        date(2020, 1, 3): "2176.46",
        date(2020, 1, 6): "2155.07",
    },
    KisIndexSeries.KOSPI200: {
        date(2020, 1, 2): "290.35",
        date(2020, 1, 3): "290.74",
        date(2020, 1, 6): "288.43",
    },
}


def _index_row(day: date, close: str) -> dict[str, str]:
    return {"stck_bsop_date": day.strftime("%Y%m%d"), "bstp_nmix_prpr": close}


def _index_response(rows: object) -> HttpResponse:
    return _json({"rt_cd": "0", "msg_cd": "MCA00000", "output1": {}, "output2": rows})


def _index_closes(
    source: KisMarketDataSource, index: KisIndexSeries, start: date, end: date
) -> dict[date, Decimal]:
    """바로 가기 메서드로 부른다. 바로 가기와 get_index_closes가 같은 결과임은 따로 본다."""
    if index is KisIndexSeries.KOSPI:
        return source.get_kospi_closes(start, end)
    return source.get_kospi200_closes(start, end)


@pytest.mark.parametrize(("index", "code"), INDEX_CODES)
def test_index_closes_over_a_long_range_miss_no_day(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    index: KisIndexSeries,
    code: str,
) -> None:
    """한 번에 최근 50건만 오는 서버에서 2년치를 나눠 불러 모든 거래일을 날짜 순서로 준다.

    지수마다 자기 업종 코드로 부른다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    start, end = date(2025, 1, 2), date(2026, 12, 15)
    every_day = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    expected = {
        day: Decimal(f"{2000 + i}.17") for i, day in enumerate(every_day) if day.weekday() < 5
    }
    outside = (start - timedelta(days=1), end + timedelta(days=1))
    server = expected | dict.fromkeys(outside, Decimal("1.00"))

    def http(request: HttpRequest) -> HttpResponse:
        if request.headers.get("tr_id") != "FHKUP03500100":
            return fake(request)
        fake.requests.append(request)
        params = dict(parse_qsl(urlsplit(request.url).query))
        if params["FID_INPUT_ISCD"] != code:
            return _index_response([])
        rows = [
            _index_row(day, str(close))
            for day, close in sorted(server.items(), reverse=True)
            if params["FID_INPUT_DATE_1"] <= day.strftime("%Y%m%d") <= params["FID_INPUT_DATE_2"]
        ]
        return _index_response(rows[:50])

    closes = _index_closes(make_source(http=http), index, start, end)
    assert len(expected) > 500
    assert closes == expected
    assert list(closes) == sorted(closes)
    assert all(type(close) is Decimal for close in closes.values())
    calls = fake.api_requests("FHKUP03500100")
    assert calls[0] == {
        "FID_COND_MRKT_DIV_CODE": "U",
        "FID_INPUT_ISCD": code,
        "FID_INPUT_DATE_1": "20250102",
        "FID_INPUT_DATE_2": "20250220",
        "FID_PERIOD_DIV_CODE": "D",
    }
    assert calls[-1]["FID_INPUT_DATE_2"] == "20261215"
    assert {call["FID_INPUT_ISCD"] for call in calls} == {code}


@pytest.mark.parametrize(("index", "code"), INDEX_CODES)
def test_confirmed_index_closes_through_both_methods(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    index: KisIndexSeries,
    code: str,
) -> None:
    """실전 키로 확인한 세 날의 종가를 바로 가기와 get_index_closes가 같은 요청으로 똑같이 준다.

    응답은 최근 것부터 온다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    confirmed = CONFIRMED_INDEX_CLOSES[index]
    rows = [_index_row(day, close) for day, close in sorted(confirmed.items(), reverse=True)]
    fake.queued = [_index_response(rows) for _ in range(2)]
    source = make_source()
    expected = {day: Decimal(close) for day, close in confirmed.items()}
    first_day, last_day = min(confirmed), max(confirmed)
    assert index.code == code
    assert _index_closes(source, index, first_day, last_day) == expected
    assert source.get_index_closes(index, first_day, last_day) == expected
    first, second = fake.api_requests("FHKUP03500100")
    assert first == second
    assert first["FID_INPUT_ISCD"] == code


@pytest.mark.parametrize("index", list(KisIndexSeries))
def test_index_closes_skip_blank_and_outside_rows(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, index: KisIndexSeries
) -> None:
    """양 끝 날을 포함하고, 빈 행과 기간 밖의 행은 버린다. 거래일이 없으면 비어 있다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    confirmed = CONFIRMED_INDEX_CLOSES[index]
    rows = [_index_row(day, close) for day, close in sorted(confirmed.items(), reverse=True)]
    rows.append({"stck_bsop_date": ""})
    fake.queued = [_index_response(rows), _index_response([])]
    source = make_source()
    day = date(2020, 1, 3)
    assert _index_closes(source, index, day, day) == {day: Decimal(confirmed[day])}
    assert _index_closes(source, index, date(2020, 1, 4), date(2020, 1, 5)) == {}


@pytest.mark.parametrize("index", list(KisIndexSeries))
@pytest.mark.parametrize(
    "rows",
    [
        None,
        {},
        ["row"],
        [_index_row(TRADING_DAY, "")],
        [_index_row(TRADING_DAY, "0.00")],
        [_index_row(TRADING_DAY, "NaN")],
        [{"stck_bsop_date": "20261215"}],
        [{"stck_bsop_date": "20261215", "bstp_nmix_prpr": 5039.69}],
        [_index_row(TRADING_DAY, "5039.69"), _index_row(TRADING_DAY, "5039.70")],
    ],
)
def test_malformed_index_closes_raise(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    rows: object,
    index: KisIndexSeries,
) -> None:
    """자료가 없거나 종가가 숫자 문자열이 아니거나 같은 날의 값이 다르면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    fake.queued = [_index_response(rows)]
    with pytest.raises(MarketDataError) as raised:
        _index_closes(make_source(), index, TRADING_DAY, TRADING_DAY)
    assert raised.value.kind is FailureKind.MALFORMED


def test_malformed_index_close_names_the_index(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """같은 날의 다른 종가는 어느 지수의 것인지 예외 메시지에 적는다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    rows = [_index_row(TRADING_DAY, "700.10"), _index_row(TRADING_DAY, "700.20")]
    fake.queued = [_index_response(rows)]
    with pytest.raises(MarketDataError, match="KOSPI200"):
        make_source().get_kospi200_closes(TRADING_DAY, TRADING_DAY)


@pytest.mark.parametrize("index", list(KisIndexSeries))
def test_index_closes_reject_bad_requests_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, index: KisIndexSeries
) -> None:
    """날짜가 아니거나 순서가 거꾸로이거나 모의 환경이면 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    source = make_source()
    with pytest.raises(TypeError):
        _index_closes(source, index, NOW, TRADING_DAY)
    with pytest.raises(TypeError):
        _index_closes(source, index, TRADING_DAY, "20261215")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        _index_closes(source, index, TRADING_DAY, TRADING_DAY - timedelta(days=1))
    with pytest.raises(UnsupportedRequestError):
        paper = make_source(environment=KisEnvironment.PAPER)
        _index_closes(paper, index, TRADING_DAY, TRADING_DAY)
    assert fake.requests == []


@pytest.mark.parametrize("index", ["KOSPI200", "2001", KisIndex.KOSPI200, None])
def test_index_closes_reject_an_unknown_index_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, index: object
) -> None:
    """KisIndexSeries가 아닌 지수는 문자열이나 구성 종목용 KisIndex라도 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """
    with pytest.raises(TypeError):
        make_source().get_index_closes(index, TRADING_DAY, TRADING_DAY)  # type: ignore[arg-type]
    assert fake.requests == []


# CD 91일 금리


def _rate_response(rows: object, name: object = "C D (91일)") -> HttpResponse:
    output = {"hts_kor_isnm": name}
    return _json({"rt_cd": "0", "msg_cd": "MCA00000", "output1": output, "output2": rows})


def _rate_row(day: date, rate: object) -> dict[str, object]:
    return {"stck_bsop_date": day.strftime("%Y%m%d"), "ovrs_nmix_prpr": rate}


def test_cd91_rates_over_a_long_range_miss_no_day(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """한 번에 최근 62건만 오는 서버에서 2년치를 60일씩 나눠 불러 모든 날을 날짜 순서로 준다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    start, end = date(2025, 1, 2), date(2026, 12, 15)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    expected = {day: Decimal(f"3.{1000 + i}") for i, day in enumerate(days)}
    server = expected | dict.fromkeys(
        (start - timedelta(days=1), end + timedelta(days=1)), Decimal("9.0000")
    )

    def http(request: HttpRequest) -> HttpResponse:
        if request.headers.get("tr_id") != "FHKST03030100":
            return fake(request)
        fake.requests.append(request)
        params = dict(parse_qsl(urlsplit(request.url).query))
        rows = [
            _rate_row(day, str(rate))
            for day, rate in sorted(server.items(), reverse=True)
            if params["FID_INPUT_DATE_1"] <= day.strftime("%Y%m%d") <= params["FID_INPUT_DATE_2"]
        ]
        return _rate_response(rows[:62])

    rates = make_source(http=http).get_cd91_rates(start, end)
    assert rates == expected
    assert list(rates) == days
    assert all(type(rate) is Decimal for rate in rates.values())
    calls = fake.api_requests("FHKST03030100")
    assert calls[0] == {
        "FID_COND_MRKT_DIV_CODE": "I",
        "FID_INPUT_ISCD": "Y0112",
        "FID_INPUT_DATE_1": "20250102",
        "FID_INPUT_DATE_2": "20250302",
        "FID_PERIOD_DIV_CODE": "D",
    }
    assert calls[-1]["FID_INPUT_DATE_2"] == "20261215"
    assert urlsplit(fake.requests[-1].url).path == (
        "/uapi/overseas-price/v1/quotations/inquire-daily-chartprice"
    )


def test_cd91_rates_may_be_zero_or_negative(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """0과 음수 금리도 그대로 주고, 빈 행과 기간 밖의 행은 버린다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    before = TRADING_DAY - timedelta(days=1)
    fake.queued = [
        _rate_response(
            [
                _rate_row(TRADING_DAY, "-0.1000"),
                _rate_row(before, "0.0000"),
                _rate_row(before - timedelta(days=1), "3.4200"),
                {"stck_bsop_date": ""},
            ]
        )
    ]
    rates = make_source().get_cd91_rates(before, TRADING_DAY)
    assert rates == {before: Decimal("0"), TRADING_DAY: Decimal("-0.1")}


@pytest.mark.parametrize("name", ["C D (91일)", "", None])
def test_cd91_rates_of_a_range_without_values_are_empty(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, name: object
) -> None:
    """값이 없는 기간은 이름이 비어 있어도 빈 결과다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    fake.queued = [_rate_response([], name)]
    assert make_source().get_cd91_rates(TRADING_DAY, TRADING_DAY) == {}


@pytest.mark.parametrize(
    "response",
    [
        _rate_response(None),
        _rate_response([_rate_row(TRADING_DAY, "")]),
        _rate_response([_rate_row(TRADING_DAY, "-")]),
        _rate_response([_rate_row(TRADING_DAY, "NaN")]),
        _rate_response([_rate_row(TRADING_DAY, 3.42)]),
        _rate_response([{"stck_bsop_date": "20261215"}]),
        _rate_response([_rate_row(TRADING_DAY, "3.42"), _rate_row(TRADING_DAY, "3.43")]),
        _rate_response([_rate_row(TRADING_DAY, "3.42")], "C P (91일)"),
        _rate_response([_rate_row(TRADING_DAY, "3.42")], ""),
        _rate_response([_rate_row(TRADING_DAY, "3.42")], None),
        _rate_response([], "콜(1일)"),
    ],
)
def test_malformed_cd91_rates_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, response: HttpResponse
) -> None:
    """빈 값, 숫자가 아닌 값, 같은 날의 다른 값, 다른 금리의 이름은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    fake.queued = [response]
    with pytest.raises(MarketDataError) as raised:
        make_source().get_cd91_rates(TRADING_DAY, TRADING_DAY)
    assert raised.value.kind is FailureKind.MALFORMED


def test_cd91_rates_fail_like_other_queries(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """에러 종류와 다시 부르기는 다른 조회와 같다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    fake.queued = [_json(RATE_LIMITED, 500)]
    with pytest.raises(KisApiError) as raised:
        make_source().get_cd91_rates(TRADING_DAY, TRADING_DAY)
    assert raised.value.kind is FailureKind.RATE_LIMIT
    fake.queued = [_json(RATE_LIMITED, 500), _rate_response([_rate_row(TRADING_DAY, "3.4200")])]
    rates = make_source(max_rate_limit_retries=1).get_cd91_rates(TRADING_DAY, TRADING_DAY)
    assert rates == {TRADING_DAY: Decimal("3.42")}


def test_cd91_rates_reject_bad_requests_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """날짜가 아니거나 순서가 거꾸로이거나 모의 환경이면 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
    """
    source = make_source()
    with pytest.raises(TypeError):
        source.get_cd91_rates(NOW, TRADING_DAY)
    with pytest.raises(ValueError):
        source.get_cd91_rates(TRADING_DAY, TRADING_DAY - timedelta(days=1))
    with pytest.raises(UnsupportedRequestError):
        make_source(environment=KisEnvironment.PAPER).get_cd91_rates(TRADING_DAY, TRADING_DAY)
    assert fake.requests == []


def test_session_call_post_and_continuation(tmp_path: Path, fake: FakeKis) -> None:
    """KisSession은 POST 본문을 JSON으로 보내고 연속 조회 헤더를 주고받으며 다른 방법은 막는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    session = KisSession(
        app_key=APP_KEY,
        app_secret=APP_SECRET,
        token_path=tmp_path / "token.json",
        environment=KisEnvironment.PAPER,
        http=fake,
        clock=lambda: NOW,
        monotonic=lambda: 0.0,
        sleep=lambda seconds: None,
        hidden=("50012345",),
        allowed={("POST", "VTTC0012U", "/order")},
    )
    assert repr(session) == "KisSession(environment=PAPER)"
    assert session.hide("account 50012345 key " + APP_KEY) == "account *** key ***"
    fake.queued = [
        HttpResponse(status=200, body=b'{"rt_cd": "0", "output": {}}', headers={"tr_cont": "M"})
    ]
    reply = session.call("VTTC0012U", "/order", method="POST", body={"A": "1"}, tr_cont="N")
    assert reply.tr_cont == "M"
    request = fake.requests[-1]
    assert request.method == "POST"
    assert request.url == "https://openapivts.koreainvestment.com:29443/order"
    assert json.loads(request.body or b"") == {"A": "1"}
    assert request.headers["tr_cont"] == "N"
    with pytest.raises(ValueError):
        session.call("X", "/x", method="PUT")


# 거래정지와 가격 제한폭


def _chart_summary(**changes: object) -> HttpResponse:
    output1: dict[str, object] = {
        "stck_shrn_iscd": "005930",
        "stck_prpr": "64000",
        "prdy_vrss_sign": "4",
        "stck_prdy_clpr": "91400",
        "stck_mxpr": "118800",
        "stck_llam": "64000",
    }
    output1.update(changes)
    return _json({"rt_cd": "0", "msg_cd": "MCA00000", "output1": output1, "output2": []})


def test_trading_status_reads_halt_and_limits(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """주식기본조회의 거래정지와 기간별시세 output1의 상한가·하한가·부호를 묶어 준다.

    @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
    """
    fake.queued = [_stock_info({"tr_stop_yn": "N", "scty_grp_id_cd": "ST"}), _chart_summary()]
    status = make_source().get_trading_status(SAMSUNG)
    assert status == KisTradingStatus(
        symbol="005930",
        checked_at=NOW,
        halted=False,
        upper_limit=Decimal(118800),
        lower_limit=Decimal(64000),
        previous_close=Decimal(91400),
        change_sign=KisChangeSign.LOWER_LIMIT,
    )
    assert fake.api_requests("CTPF1002R") == [{"PRDT_TYPE_CD": "300", "PDNO": "005930"}]
    (chart,) = fake.api_requests("FHKST03010100")
    assert (chart["FID_INPUT_ISCD"], chart["FID_INPUT_DATE_1"], chart["FID_INPUT_DATE_2"]) == (
        "005930",
        "20261209",
        "20261216",
    )
    tr_ids = {r.headers.get("tr_id") for r in fake.requests} - {None}
    assert tr_ids == {"CTPF1002R", "FHKST03010100"}
    for request in fake.requests:
        assert "/trading/" not in urlsplit(request.url).path


@pytest.mark.parametrize(
    ("stop", "halted"),
    [("Y", True), ("N", False), ("", None), ("X", None), (None, None), (1, None)],
)
def test_trading_status_unknown_halt_is_none(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    stop: object,
    halted: bool | None,
) -> None:
    """거래정지 여부는 Y와 N만 읽고, 비었거나 모르는 값은 정상으로 여기지 않고 None이다.

    @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
    """
    info = {} if stop is None else {"tr_stop_yn": stop}
    fake.queued = [
        _stock_info(info),
        _chart_summary(stck_mxpr="", stck_llam="0", prdy_vrss_sign="9", stck_prdy_clpr=" "),
    ]
    status = make_source().get_trading_status(SAMSUNG)
    assert status.halted is halted
    assert (status.upper_limit, status.lower_limit, status.previous_close) == (None, None, None)
    assert status.change_sign is None


@pytest.mark.parametrize(
    ("responses", "kind"),
    [
        ([_stock_info(None)], FailureKind.MALFORMED),
        ([_stock_info({"tr_stop_yn": "N"}), _json({"rt_cd": "0", "output1": []})], FailureKind.MALFORMED),
        ([_stock_info({"tr_stop_yn": "N"}), _chart_summary(stck_llam="abc")], FailureKind.MALFORMED),
        ([_stock_info({"tr_stop_yn": "N"}), _chart_summary(stck_llam="-1")], FailureKind.MALFORMED),
        ([_json({"rt_cd": "7", "msg_cd": "KIER2620", "msg1": "틀림"})], FailureKind.INSTRUMENT),
    ],
)
def test_trading_status_failures(
    make_source: Callable[..., KisMarketDataSource],
    fake: FakeKis,
    responses: list[HttpResponse],
    kind: FailureKind,
) -> None:
    """응답 오류나 빠진 output, 숫자가 아닌 가격은 반만 주지 않고 종류가 있는 예외다.

    @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
    """
    fake.queued = list(responses)
    with pytest.raises(MarketDataError) as raised:
        make_source().get_trading_status(SAMSUNG)
    assert raised.value.kind is kind
    assert APP_KEY not in str(raised.value) and APP_SECRET not in str(raised.value)


def test_trading_status_rejects_paper_and_bad_instruments_without_http(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """모의 환경, 국내가 아닌 종목, Instrument가 아닌 값은 HTTP를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
    """
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    with pytest.raises(TypeError):
        make_source().get_trading_status("005930")  # type: ignore[arg-type]
    with pytest.raises(UnsupportedRequestError):
        make_source().get_trading_status(apple)
    with pytest.raises(UnsupportedRequestError):
        make_source(environment=KisEnvironment.PAPER).get_trading_status(SAMSUNG)
    assert fake.requests == []


def test_change_sign_and_halt_readers() -> None:
    """부호는 1~5만, 거래정지는 Y/N만 읽고 나머지는 None이다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    assert [change_sign_or_none(c) for c in "12345"] == list(KisChangeSign)
    for bad in ("", "0", "6", " ", None, 4):
        assert change_sign_or_none(bad) is None
    assert (halted_or_none("Y"), halted_or_none(" N ")) == (True, False)
    for bad in ("", "y", "1", None, True):
        assert halted_or_none(bad) is None


def test_raw_daily_records_ask_for_unadjusted_prices_in_windows(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """원주가는 같은 API를 FID_ORG_ADJ_PRC=1로 100일 창마다 부르고, 기록의 adjusted가 거짓이다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    first = date(2016, 1, 4)
    days = [first + timedelta(days=i) for i in range(150) if (first + timedelta(days=i)).weekday() < 5]
    fake.day_rows = [_day_row(day, 1_200_000 + i) for i, day in enumerate(days)]
    fake.day_rows[3] = _day_row(days[3], 1_200_003, flng_cls_code="02", prtt_rate="-0.17")
    start = datetime.combine(first, time(0), KST)
    end = datetime.combine(days[-1], time(0), KST) + timedelta(days=1)
    records = make_source().get_raw_daily_records(SAMSUNG, start, end)
    assert [r.day for r in records] == days
    assert all(r.adjusted is False for r in records)
    assert records[0].bar is not None and records[0].bar.close == Decimal(1_200_050)
    assert (records[3].ex_code, records[3].split_rate) == ("02", Decimal("0.9983"))
    calls = fake.api_requests("FHKST03010100")
    assert [(c["FID_INPUT_DATE_1"], c["FID_INPUT_DATE_2"]) for c in calls] == [
        ("20160104", "20160412"),
        ("20160413", days[-1].strftime("%Y%m%d")),
    ]
    assert all(
        c["FID_ORG_ADJ_PRC"] == "1"
        and c["FID_PERIOD_DIV_CODE"] == "D"
        and c["FID_COND_MRKT_DIV_CODE"] == "J"
        and c["FID_INPUT_ISCD"] == "005930"
        for c in calls
    )


def test_adjusted_daily_records_are_unchanged(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """수정주가 기록은 그대로 FID_ORG_ADJ_PRC=0이고 adjusted가 참이다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000)]
    source = make_source()
    (adjusted,) = source.get_daily_records(SAMSUNG, *_day_range(TRADING_DAY))
    (raw,) = source.get_raw_daily_records(SAMSUNG, *_day_range(TRADING_DAY))
    assert adjusted.adjusted is True and raw.adjusted is False
    assert adjusted.bar == raw.bar and adjusted != raw
    first, second = fake.api_requests("FHKST03010100")
    assert (first["FID_ORG_ADJ_PRC"], second["FID_ORG_ADJ_PRC"]) == ("0", "1")
    assert {k: v for k, v in first.items() if k != "FID_ORG_ADJ_PRC"} == {
        k: v for k, v in second.items() if k != "FID_ORG_ADJ_PRC"
    }


def test_raw_daily_records_of_an_empty_range_are_empty(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """응답에 행이 없거나 날짜가 빈 행만 있으면 빈 튜플이다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    fake.day_rows = [{"stck_bsop_date": ""}]
    assert make_source().get_raw_daily_records(SAMSUNG, *_day_range(date(2017, 3, 2))) == ()


def test_raw_daily_records_fail_like_adjusted_ones(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """입력 검사는 HTTP 전에 하고, 형식이 틀린 행과 API 오류는 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    source = make_source()
    start, end = _day_range(TRADING_DAY)
    with pytest.raises(TypeError):
        source.get_raw_daily_records("005930", start, end)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        source.get_raw_daily_records(SAMSUNG, end, start)
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    with pytest.raises(UnsupportedRequestError):
        source.get_raw_daily_records(apple, start, end)
    assert fake.requests == []

    fake.day_rows = [_day_row(TRADING_DAY, 50000, flng_cls_code="1")]
    with pytest.raises(MarketDataError) as malformed:
        source.get_raw_daily_records(SAMSUNG, start, end)
    assert malformed.value.kind is FailureKind.MALFORMED

    fake.queued = [_json({"rt_cd": "1", "msg_cd": "OPSQ0001", "msg1": "조회할 자료가 없습니다"})]
    with pytest.raises(KisApiError) as failed:
        source.get_raw_daily_records(SAMSUNG, start, end)
    assert failed.value.code == "OPSQ0001"


def test_daily_record_adjusted_must_be_bool() -> None:
    """adjusted는 bool이어야 한다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """
    with pytest.raises(TypeError):
        KisDailyRecord(day=TRADING_DAY, bar=None, ex_code=None, split_rate=None, adjusted=1)  # type: ignore[arg-type]
