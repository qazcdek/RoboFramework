"""한국투자증권 시장 데이터 구현 roboframework.marketdata.kis를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import io
import json
import logging
import stat
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from roboframework.market import AssetClass, BarInterval, Instrument, Market
from roboframework.marketdata import (
    InstrumentNotFoundError,
    MarketDataError,
    UnsupportedRequestError,
)
from roboframework.marketdata.kis import (
    HttpRequest,
    HttpResponse,
    KisApiError,
    KisDailyRecord,
    KisEnvironment,
    KisIndex,
    KisMarketDataSource,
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
    source = make_source(rate_limit_wait=timedelta(seconds=3), call_interval=timedelta(0))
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
        make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))
    assert "FHKST03010100" in caplog.text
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


def test_unwritable_token_file_raises(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis, tmp_path: Path
) -> None:
    """토큰 파일을 쓰지 못하면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    with pytest.raises(MarketDataError):
        make_source(token_path=blocked).get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))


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
    with pytest.raises(MarketDataError):
        make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))


def test_minute_paging_that_does_not_move_raises(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """서버가 커서를 무시해 같은 봉을 되풀이하면 끝없이 부르지 않고 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#614-1분봉
    """
    fake.add_minute_day(TRADING_DAY, _session_times())
    fake.ignore_cursor = True
    with pytest.raises(MarketDataError):
        make_source().get_bars(SAMSUNG, BarInterval.MINUTE_1, *_day_range(TRADING_DAY))


def test_conflicting_duplicate_bars_raise(
    make_source: Callable[..., KisMarketDataSource], fake: FakeKis
) -> None:
    """같은 시각의 봉이 다른 값으로 두 번 오면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#616-봉-응답의-공통-규칙
    """
    fake.day_rows = [_day_row(TRADING_DAY, 50000), _day_row(TRADING_DAY, 60000)]
    with pytest.raises(MarketDataError):
        make_source().get_bars(SAMSUNG, BarInterval.DAY, *_day_range(TRADING_DAY))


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
        _day_row(split, 10000, prtt_rate="0.20"),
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
        (split, None, Decimal("0.20")),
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
        [_day_row(TRADING_DAY, 10000, prtt_rate="-0.5")],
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
    with pytest.raises(MarketDataError):
        make_source().get_daily_records(SAMSUNG, *_day_range(TRADING_DAY))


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
    "response",
    [
        HttpResponse(status=404, body=b""),
        HttpResponse(status=200, body=b"not a zip"),
        _master_zip("other.mst", ["x"]),
        _master_zip("kospi_code.mst", ["005930   short"]),
    ],
)
def test_broken_master_file_raises(
    make_source: Callable[..., KisMarketDataSource], masters: FakeKis, response: HttpResponse
) -> None:
    """마스터 파일을 받지 못하거나 압축이나 줄 형식이 틀리면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#617-종목-목록
    """
    masters.masters["kospi_code.mst.zip"] = response
    with pytest.raises(MarketDataError):
        make_source().list_instruments(Market.KR)
